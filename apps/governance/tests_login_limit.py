import re
from datetime import timedelta
from threading import Thread
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import connection
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.utils import timezone

from apps.governance.login_limit import (
    PAUSE,
    TOO_MANY_ATTEMPTS,
    PasswordAttempt,
    TooManyAttemptsError,
)
from apps.governance.models import LoginAttempt

APP, MANAGER, ADMIN = "/app/login/", "/gestor/login/", "/admin/login/"
WRONG = "Usuário ou senha inválidos."


class LoginLimitTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            "ana@example.com", "ana@example.com", "certa-123"
        )

    def login(self, password="errada", *, url=APP, username="ana@example.com", ip="1"):
        return self.client.post(
            url,
            {"username": username, "password": password},
            REMOTE_ADDR=f"10.0.0.{ip}",
        )

    def later(self, delta):
        moment = timezone.now() + delta
        return mock.patch(
            "apps.governance.login_limit.timezone.now", return_value=moment
        )

    def test_every_login_pauses_after_five_errors(self):
        for url in (APP, MANAGER, ADMIN):
            with self.subTest(url=url):
                LoginAttempt.objects.all().delete()
                for _ in range(5):
                    self.assertNotContains(self.login(url=url), TOO_MANY_ATTEMPTS)
                res = self.login("certa-123", url=url)
                self.assertContains(res, TOO_MANY_ATTEMPTS)
                self.assertNotContains(res, WRONG)
                self.assertNotIn("_auth_user_id", self.client.session)

    def test_logins_share_the_count(self):
        for url in (APP, MANAGER, ADMIN, APP, ADMIN):
            self.login(url=url)
        self.assertContains(self.login("certa-123", url=MANAGER), TOO_MANY_ATTEMPTS)

    def test_unknown_user_gets_the_same_answers(self):
        def answers(username):
            pages = [self.login(username=username) for _ in range(6)]
            return [page.context["form"].non_field_errors() for page in pages]

        self.assertEqual(answers("ninguem@example.com"), answers("ana@example.com"))

    def test_case_and_spaces_do_not_open_a_new_count(self):
        for name in (" ana@example.com ", "ANA@example.com", "Ana@Example.com"):
            self.login(username=name)
        self.login()
        self.login()
        self.assertContains(self.login("certa-123"), TOO_MANY_ATTEMPTS)

    def test_pause_ends_by_itself_and_is_not_extended(self):
        for _ in range(5):
            self.login()
        with self.later(PAUSE - timedelta(minutes=1)):
            self.assertContains(self.login(), TOO_MANY_ATTEMPTS)
        with self.later(PAUSE + timedelta(seconds=1)):
            self.assertRedirects(
                self.login("certa-123"), "/app/", fetch_redirect_response=False
            )

    def test_right_password_resets_only_the_address_count(self):
        for _ in range(4):
            self.login()
        self.assertEqual(self.login("certa-123").status_code, 302)
        self.assertEqual(LoginAttempt.objects.get().failures, 4)
        self.client.logout()
        for _ in range(4):
            self.assertContains(self.login(), WRONG)
        self.assertEqual(self.login("certa-123").status_code, 302)

    def test_right_password_without_admin_access_is_not_an_error(self):
        get_user_model().objects.update(is_staff=False)
        for _ in range(7):
            res = self.login("certa-123", url=ADMIN)
            self.assertNotContains(res, TOO_MANY_ATTEMPTS)
        self.assertEqual(LoginAttempt.objects.get().failures, 0)

    def test_other_address_is_paused_only_after_fifty_errors(self):
        for number in range(49):
            self.login(ip=number // 5)
        self.assertEqual(self.login("certa-123", ip="99").status_code, 302)
        self.client.logout()
        self.assertContains(self.login(ip="98"), WRONG)
        self.assertContains(self.login("certa-123", ip="99"), TOO_MANY_ATTEMPTS)
        # Outros usuários não são afetados, nem no mesmo endereço.
        self.assertContains(self.login(username="outra@example.com"), WRONG)

    def test_forwarded_header_is_ignored(self):
        for number in range(5):
            self.client.post(
                APP,
                {"username": "ana@example.com", "password": "x"},
                REMOTE_ADDR="10.0.0.1",
                HTTP_X_FORWARDED_FOR=f"8.8.8.{number}",
            )
        self.assertContains(self.login(), TOO_MANY_ATTEMPTS)

    def test_signed_in_person_is_not_affected(self):
        self.client.force_login(self.user)
        other = self.client_class()
        for _ in range(6):
            res = other.post(APP, {"username": "ana@example.com", "password": "x"})
        self.assertContains(res, TOO_MANY_ATTEMPTS)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_only_codes_are_stored_and_expired_ones_are_removed(self):
        self.login()
        stored = str(list(LoginAttempt.objects.values_list("key", flat=True)))
        self.assertNotIn("ana", stored)
        self.assertNotIn("10.0.0", stored)
        with self.later(PAUSE + timedelta(seconds=1)):
            self.login(username="outra@example.com")
        self.assertEqual(LoginAttempt.objects.count(), 2)

    def test_blank_password_is_not_counted(self):
        self.login("")
        self.assertFalse(LoginAttempt.objects.exists())


class ConfirmationLimitTests(TestCase):
    def test_confirmation_password_is_limited_with_the_login(self):
        self.client.post(
            "/app/criar-conta/",
            {
                "first_name": "Bia",
                "last_name": "Lima",
                "email": "bia@example.com",
                "password": "segredo-forte-9",
                "confirm_password": "segredo-forte-9",
            },
        )
        link = re.search(r"http://testserver(\S+)", mail.outbox[0].body)[1]
        for _ in range(4):
            res = self.client.post(link, {"password": "errada"})
            self.assertContains(res, "Senha incorreta")
        self.client.post(APP, {"username": "bia@example.com", "password": "x"})
        res = self.client.post(link, {"password": "segredo-forte-9"})
        self.assertContains(res, TOO_MANY_ATTEMPTS)
        user = get_user_model().objects.get()
        self.assertFalse(user.is_active)

        LoginAttempt.objects.update(expires_at=timezone.now())
        res = self.client.post(link, {"password": "segredo-forte-9"})
        self.assertRedirects(res, "/app/", fetch_redirect_response=False)
        self.assertEqual(LoginAttempt.objects.get().failures, 0)


class SimultaneousAttemptsTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_simultaneous_attempts_never_pass_the_limit(self):
        results = []

        def attempt():
            try:
                PasswordAttempt(username="ana", address="10.0.0.1")
                results.append("conferida")
            except TooManyAttemptsError:
                results.append("recusada")
            finally:
                connection.close()

        threads = [Thread(target=attempt) for _ in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("conferida"), 5)
        self.assertEqual(results.count("recusada"), 15)
