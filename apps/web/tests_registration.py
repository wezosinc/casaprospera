import io
import re
import smtplib
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.utils import timezone

from apps.governance.mail import ReadableConsoleBackend
from apps.governance.models import (
    Family,
    FamilyInvitation,
    FamilyMember,
    PendingRegistration,
)
from apps.governance.services import anonymize_user

EMAIL = "rodrigo@example.com"
PASSWORD = "Girassol-azul-42"
User = get_user_model()


class RegistrationTests(TestCase):
    def register(self, password=PASSWORD, **extra):
        return self.client.post(
            "/app/criar-conta/",
            {
                "first_name": "Rodrigo",
                "last_name": "Silva",
                "email": EMAIL,
                "family_name": "Família Silva",
                "password": password,
                "confirm_password": password,
                **extra,
            },
        )

    def last_link(self):
        return re.search(r"http://testserver(/\S+)", mail.outbox[-1].body).group(1)

    def confirm(self, link, password=PASSWORD):
        return self.client.post(link, {"password": password})

    def resend(self, email=EMAIL):
        return self.client.post("/app/reenviar-confirmacao/", {"email": email})

    def allow_resend(self):
        PendingRegistration.objects.update(
            last_sent_at=timezone.now() - timedelta(seconds=61)
        )

    def assertNothingActivated(self):
        self.assertFalse(User.objects.filter(is_active=True).exists())
        self.assertFalse(Family.objects.exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_password_follows_the_same_rules_as_the_reset(self):
        self.assertContains(
            self.client.get("/app/criar-conta/"), "pelo menos 8 caracteres"
        )
        for password, text in (
            ("Az-9x", "muito curta"),
            ("password", "muito comum"),
            ("8361940275", "inteiramente numérica"),
            ("rodrigo@example", "muito parecida"),
        ):
            with self.subTest(password=password):
                res = self.register(password)
                self.assertContains(res, text)
                self.assertContains(res, 'value="Rodrigo"')
        self.assertFalse(User.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_older_short_passwords_keep_working(self):
        self.register()
        user = User.objects.get()
        user.set_password("abc123")
        user.save()
        self.assertEqual(self.resend().status_code, 200)
        self.allow_resend()
        self.resend()
        self.assertRedirects(
            self.confirm(self.last_link(), "abc123"),
            "/app/",
            fetch_redirect_response=False,
        )
        self.client.logout()
        res = self.client.post("/app/login/", {"username": EMAIL, "password": "abc123"})
        self.assertRedirects(res, "/app/", fetch_redirect_response=False)

    def test_registration_waits_for_confirmation(self):
        res = self.register()
        self.assertContains(res, "Confira seu e-mail")
        self.assertEqual(mail.outbox[0].to, [EMAIL])
        self.assertNothingActivated()

        res = self.client.post(
            "/app/login/", {"username": EMAIL, "password": PASSWORD}
        )
        self.assertContains(res, "Usuário ou senha inválidos")
        self.assertNothingActivated()

    def test_opening_link_and_wrong_password_do_not_activate(self):
        self.register()
        link = self.last_link()
        self.assertContains(self.client.get(link), "Senha escolhida no cadastro")
        self.assertNothingActivated()
        self.assertContains(self.confirm(link, "outra"), "Senha incorreta")
        self.assertNothingActivated()

    def test_confirmation_creates_family_and_logs_in_once(self):
        self.register()
        link = self.last_link()
        self.assertRedirects(self.confirm(link), "/app/")

        member = FamilyMember.objects.get(user__username=EMAIL)
        self.assertTrue(member.user.is_active)
        self.assertEqual(member.role, FamilyMember.Role.ADMIN)
        self.assertEqual(member.family.name, "Família Silva")
        self.assertFalse(PendingRegistration.objects.exists())

        self.assertContains(self.confirm(link), "inválido ou expirou", status_code=400)
        self.assertEqual(Family.objects.count(), 1)

    def test_confirmation_continues_to_a_valid_invitation(self):
        owner = User.objects.create_user("dona@example.com")
        invitation = FamilyInvitation.objects.create(
            family=Family.objects.create(name="Souza"), email=EMAIL, invited_by=owner
        )
        page = f"/app/convite/{invitation.token}/"
        login_page = self.client.get(page, follow=True)
        self.assertContains(login_page, "/app/criar-conta/")
        self.register()
        # Outro navegador: nada do que foi aberto antes é necessário.
        self.client = self.client_class()
        res = self.confirm(self.last_link())
        self.assertRedirects(res, page)
        user = User.objects.get(username=EMAIL)
        self.assertEqual(user.family_memberships.get().family.name, "Família Silva")
        self.assertContains(self.client.post(page, follow=True), "Souza")

    def test_expired_invitation_does_not_interrupt_confirmation(self):
        owner = User.objects.create_user("dona@example.com")
        FamilyInvitation.objects.create(
            family=Family.objects.create(name="Souza"), email=EMAIL, invited_by=owner
        )
        FamilyInvitation.objects.update(
            created_at=timezone.now() - timedelta(days=8)
        )
        self.register()
        self.assertRedirects(self.confirm(self.last_link()), "/app/")

    def test_invalid_and_expired_links(self):
        self.register()
        link = self.last_link()
        for bad in (link[:-2] + "x/", "/app/confirmar/@@/a-b/", "/app/confirmar/OTk5/a-b/"):
            with self.subTest(link=bad):
                self.assertEqual(self.client.get(bad).status_code, 400)
                self.assertEqual(self.confirm(bad).status_code, 400)
        with self.settings(PASSWORD_RESET_TIMEOUT=-1):
            self.assertEqual(self.confirm(link).status_code, 400)
        self.assertNothingActivated()

    def test_new_registration_replaces_pending_one(self):
        self.register("senha-de-outro")
        old_link = self.last_link()
        self.register()
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(self.confirm(old_link, "senha-de-outro").status_code, 400)
        self.assertNothingActivated()
        self.assertRedirects(self.confirm(self.last_link()), "/app/")

    def test_existing_accounts_cannot_be_registered_again(self):
        for active in (True, False):
            with self.subTest(active=active):
                user = User.objects.create_user(EMAIL, EMAIL, "x", is_active=active)
                self.assertContains(self.register(), "Já existe uma conta")
                self.assertEqual(User.objects.get().pk, user.pk)
                user.delete()
        self.assertEqual(mail.outbox, [])

    def test_deactivated_and_anonymized_users_are_never_reactivated(self):
        self.register()
        link = self.last_link()
        self.confirm(link)
        self.client.logout()
        user = User.objects.get()
        User.objects.update(is_active=False)
        mail.outbox.clear()
        self.resend()
        self.assertEqual(self.confirm(link).status_code, 400)

        # Conta ativada manualmente no admin, usada e depois desativada.
        PendingRegistration.objects.create(user=user, family_name="X")
        self.resend()
        self.assertContains(self.register(), "Já existe uma conta")

        anonymize_user(user_id=user.id)
        self.resend()
        self.assertFalse(PendingRegistration.objects.exists())
        self.assertEqual(mail.outbox, [])
        self.assertFalse(User.objects.filter(is_active=True).exists())

    def test_resend_is_throttled_and_does_not_reveal_accounts(self):
        def page(res):
            return re.sub(r'name="csrfmiddlewaretoken" value="\w+"', "", res.text)

        self.register()
        throttled = self.resend()
        self.assertEqual(len(mail.outbox), 1)
        self.allow_resend()
        sent = self.resend(EMAIL.upper())
        self.resend()
        self.assertEqual(len(mail.outbox), 2)
        unknown = self.resend("ninguem@example.com")
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(page(throttled), page(sent))
        self.assertEqual(page(sent), page(unknown))
        self.assertRedirects(self.confirm(self.last_link()), "/app/")

    def test_send_failure_is_reported_without_personal_data_in_log(self):
        failure = smtplib.SMTPRecipientsRefused({EMAIL: (550, b"no")})
        with (
            mock.patch("apps.governance.registration.send_mail", side_effect=failure),
            self.assertLogs("apps.governance.registration", "ERROR") as logs,
        ):
            res = self.register()
            self.assertEqual(self.resend().status_code, 200)
        self.assertContains(res, "não conseguimos enviar")
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn(EMAIL, "".join(logs.output))
        self.assertNotIn("confirmar", "".join(logs.output))

        # A falha não consome o intervalo entre envios.
        self.resend()
        self.assertRedirects(self.confirm(self.last_link()), "/app/")

    def test_console_backend_prints_whole_link(self):
        self.register()
        stream = io.StringIO()
        backend = ReadableConsoleBackend(alias="default", stream=stream)
        backend.send_messages(mail.outbox)
        self.assertIn(f"http://testserver{self.last_link()}\n", stream.getvalue())
