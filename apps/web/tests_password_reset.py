import re
from datetime import datetime, timedelta
from smtplib import SMTPRecipientsRefused
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase

from apps.governance.login_limit import TOO_MANY_ATTEMPTS
from apps.governance.models import LoginAttempt, PendingRegistration
from apps.governance.password_reset import reset_token

REQUEST, SENT, LOGIN = (
    "/app/esqueci-senha/",
    "/app/esqueci-senha/enviado/",
    "/app/login/",
)
NEW = "Girassol-azul-42"


class ImmediateThread:
    """Executa na hora o envio que, no uso real, acontece em segundo plano."""

    def __init__(self, target, args):
        self.start = lambda: target(*args)


class PasswordResetTests(TestCase):
    def setUp(self):
        patcher = mock.patch(
            "apps.governance.password_reset.Thread", new=ImmediateThread
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = self.create("ana@example.com")

    def create(self, username, **extra):
        data = {"email": "ana@example.com", "password": "antiga-123", **extra}
        return get_user_model().objects.create_user(username, **data)

    def ask(self, email="ana@example.com", **extra):
        return self.client.post(REQUEST, {"email": email}, **extra)

    def link(self, index=-1):
        return re.search(r"http://testserver(\S+)", mail.outbox[index].body)[1]

    def change(self, link, first=NEW, second=NEW):
        page = self.client.get(link, follow=True)
        data = {"new_password1": first, "new_password2": second}
        return self.client.post(page.request["PATH_INFO"], data)

    def test_logins_offer_the_link(self):
        for url in (LOGIN, "/gestor/login/"):
            self.assertContains(self.client.get(url), f'href="{REQUEST}"')
        self.assertContains(self.client.get("/admin/login/"), "/admin/password_reset/")
        self.assertRedirects(self.client.get("/admin/password_reset/"), REQUEST)

    def test_whole_path(self):
        other = self.client_class()
        other.force_login(self.user)
        self.assertRedirects(self.ask(" ANA@example.com "), SENT)
        [message] = mail.outbox
        self.assertEqual(message.to, ["ana@example.com"])
        self.assertIn("senha nova", message.subject)
        self.assertIn("vale por 1 hora", message.body)

        link = self.link()
        res = self.client.get(link)
        # O código sai do endereço antes de a página abrir.
        self.assertNotIn(link.split("/")[-2], res.url)
        self.assertEqual(self.client.get(res.url)["Referrer-Policy"], "same-origin")

        res = self.change(link)
        self.assertRedirects(res, LOGIN, fetch_redirect_response=False)
        self.assertContains(self.client.get(LOGIN), "Senha trocada")
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(other.get("/app/").status_code, 302)
        self.assertFalse(self.client.login(username=self.user.username, password="antiga-123"))
        self.assertTrue(self.client.login(username=self.user.username, password=NEW))

        used = self.client.get(link)
        self.assertContains(used, "já foi usado ou venceu")
        self.assertContains(used, f'href="{REQUEST}"')

    def test_same_answer_when_no_email_is_sent(self):
        self.create("parada@example.com", email="parada@example.com", is_active=False)
        pending = self.create("nova@example.com", email="nova@example.com")
        pending.is_active = False
        pending.save()
        PendingRegistration.objects.create(user=pending, family_name="X")
        for email in ("ninguem@example.com", "parada@example.com", "nova@example.com"):
            with self.subTest(email=email):
                self.assertRedirects(self.ask(email), SENT)
        self.assertEqual(mail.outbox, [])
        self.assertContains(self.ask("texto"), "Informe um e-mail válido")

    def test_link_lasts_one_hour_and_registration_link_is_unchanged(self):
        token = reset_token.make_token(self.user)
        for minutes, valid in ((59, True), (61, False)):
            moment = datetime.now() + timedelta(minutes=minutes)
            with mock.patch.object(type(reset_token), "_now", return_value=moment):
                self.assertEqual(reset_token.check_token(self.user, token), valid)
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 3 * 24 * 3600)

    def test_link_dies_when_the_account_is_disabled(self):
        self.ask()
        get_user_model().objects.update(is_active=False)
        self.assertContains(self.client.get(self.link()), "já foi usado ou venceu")

    def test_password_rules_are_the_configured_ones_in_portuguese(self):
        self.ask()
        link = self.link()
        for first, second, text in (
            ("abc", "abc", "pelo menos 8 caracteres"),
            ("password", "password", "muito comum"),
            (NEW, "Outra-senha-77", "não correspondem"),
        ):
            with self.subTest(text=text):
                self.assertContains(self.change(link, first, second), text)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("antiga-123"))

    def test_at_most_three_emails_per_account(self):
        self.create("outra", email="outra@example.com")
        for _ in range(5):
            self.assertRedirects(self.ask(), SENT)
        self.assertEqual(len(mail.outbox), 3)
        self.ask("outra@example.com")
        self.assertEqual(len(mail.outbox), 4)
        LoginAttempt.objects.update(expires_at=datetime(2026, 1, 1).astimezone())
        self.ask()
        self.assertEqual(len(mail.outbox), 5)

    def test_accounts_with_the_same_email_get_separate_links(self):
        second = self.create("ana2", email="Ana@Example.com")
        self.ask()
        self.assertEqual(len(mail.outbox), 2)
        index = next(i for i, m in enumerate(mail.outbox) if "Usuário: ana2" in m.body)
        self.change(self.link(index))
        second.refresh_from_db()
        self.user.refresh_from_db()
        self.assertTrue(second.check_password(NEW))
        self.assertTrue(self.user.check_password("antiga-123"))

    def test_changing_the_password_ends_the_pause(self):
        def login(password):
            data = {"username": "ana@example.com", "password": password}
            return self.client.post(LOGIN, data)

        for _ in range(5):
            login("x")
        LoginAttempt.objects.filter(failures=5).update(failures=50)
        self.assertContains(login("antiga-123"), TOO_MANY_ATTEMPTS)
        self.ask()
        self.change(self.link())
        self.assertEqual(login(NEW).status_code, 302)

    def test_forged_host_never_reaches_the_email(self):
        with self.settings(ALLOWED_HOSTS=["testserver"]):
            res = self.ask(HTTP_HOST="mau.example")
            self.assertEqual(res.status_code, 400)
            self.assertEqual(mail.outbox, [])
            self.ask(HTTP_X_FORWARDED_HOST="mau.example")
        self.assertNotIn("mau.example", mail.outbox[0].body)

    def test_sending_failure_is_silent_and_logged_without_the_address(self):
        error = SMTPRecipientsRefused({"ana@example.com": (550, b"ana@example.com")})
        with (
            mock.patch("django.core.mail.EmailMessage.send", side_effect=error),
            self.assertLogs("apps.governance.password_reset", "ERROR") as logs,
        ):
            self.assertRedirects(self.ask(), SENT)
        text = "".join(logs.output)
        self.assertIn("SMTPRecipientsRefused", text)
        self.assertNotIn("ana@example.com", text)
        self.assertNotIn("senha-nova/", text)
