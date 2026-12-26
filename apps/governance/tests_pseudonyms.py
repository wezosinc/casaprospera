"""Códigos no lugar de nomes, Admin mascarado e registros sem dados pessoais."""

import logging
import re
import subprocess
import tempfile
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

from django.conf import settings
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ImproperlyConfigured
from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import get_resolver, reverse

from apps.governance.models import (
    AnonymizationLog,
    Family,
    FamilyInvitation,
    FamilyMember,
)
from apps.governance.pseudonyms import (
    mask_email,
    mask_name,
    pseudonymize_id,
    token_matches,
)
from apps.governance.services import anonymize_user
from config.pseudonym_keys import read_pseudonym_keys
from config.safe_logging import SafeFormatter, clean_url

KEY_1, KEY_2 = "a" * 40, "b" * 40
User = get_user_model()


class KeyTests(SimpleTestCase):
    def read(self, is_local=False, **env):
        return read_pseudonym_keys(
            {f"PSEUDONYMIZATION_{k}": v for k, v in env.items()},
            secret_key="s" * 40,
            is_local=is_local,
        )

    def test_versions_start_at_one_and_keep_old_keys(self):
        self.assertEqual(self.read(KEY=KEY_1), (1, {1: KEY_1}))
        self.assertEqual(
            self.read(KEY=KEY_2, KEY_VERSION="2", OLD_KEYS=f"1:{KEY_1}"),
            (2, {2: KEY_2, 1: KEY_1}),
        )

    def test_local_use_works_without_a_key_but_never_with_the_secret_key(self):
        version, keys = self.read(is_local=True)
        self.assertEqual(version, 1)
        self.assertNotIn("s" * 40, keys.values())
        with self.assertRaises(ImproperlyConfigured):
            self.read(is_local=True, KEY="s" * 40)

    def test_wrong_settings_stop_without_showing_keys(self):
        old = f"1:{KEY_1}"
        for env, text in (
            ({}, "Defina PSEUDONYMIZATION_KEY"),
            ({"KEY": "s" * 40}, "igual à SECRET_KEY"),
            ({"KEY": "curta"}, "32 caracteres"),
            ({"KEY": KEY_2, "KEY_VERSION": "dois"}, "número inteiro"),
            ({"KEY": KEY_2, "KEY_VERSION": "0"}, "número inteiro"),
            (
                {"KEY": KEY_2, "KEY_VERSION": "1", "OLD_KEYS": old},
                "versão 1 está repetida",
            ),
            (
                {"KEY": KEY_2, "KEY_VERSION": "3", "OLD_KEYS": f"{old},{old}"},
                "repetida",
            ),
            ({"KEY": KEY_2, "KEY_VERSION": "1", "OLD_KEYS": f"2:{KEY_1}"}, "mais nova"),
            ({"KEY": KEY_1, "KEY_VERSION": "2", "OLD_KEYS": old}, "chave diferente"),
            ({"KEY": KEY_2, "KEY_VERSION": "2", "OLD_KEYS": KEY_1}, "versão:chave"),
            (
                {"KEY": KEY_2, "KEY_VERSION": "2", "OLD_KEYS": f"x:{KEY_1}"},
                "número inteiro",
            ),
            (
                {"KEY": KEY_2, "KEY_VERSION": "2", "OLD_KEYS": f"1:{'s' * 40}"},
                "SECRET_KEY",
            ),
        ):
            with self.subTest(env=env):
                with self.assertRaisesMessage(ImproperlyConfigured, text) as caught:
                    self.read(**env)
                for key in (KEY_1, KEY_2, "s" * 40):
                    self.assertNotIn(key, str(caught.exception))


class TokenTests(SimpleTestCase):
    @override_settings(PSEUDONYM_KEY_VERSION=1, PSEUDONYM_KEYS={1: KEY_1})
    def test_format_and_isolation_by_kind(self):
        token = pseudonymize_id("membro", 42)
        # Valor fixo: se mudar, os códigos já guardados deixam de ser reconhecidos.
        self.assertEqual(token.split("_"), ["membro", "k1", "14da6f1f8aabfaef"])
        self.assertEqual(token, pseudonymize_id("membro", 42))
        self.assertNotEqual(token[-16:], pseudonymize_id("familia", 42)[-16:])

    def test_old_key_only_compares(self):
        with override_settings(PSEUDONYM_KEY_VERSION=1, PSEUDONYM_KEYS={1: KEY_1}):
            old = pseudonymize_id("membro", 42)
        with override_settings(
            PSEUDONYM_KEY_VERSION=2, PSEUDONYM_KEYS={2: KEY_2, 1: KEY_1}
        ):
            self.assertRegex(pseudonymize_id("membro", 42), r"^membro_k2_[0-9a-f]{16}$")
            self.assertTrue(token_matches(old, "membro", 42))
            self.assertFalse(token_matches(old, "membro", 43))
            self.assertFalse(token_matches(old, "familia", 42))
        with override_settings(PSEUDONYM_KEY_VERSION=2, PSEUDONYM_KEYS={2: KEY_2}):
            self.assertFalse(token_matches(old, "membro", 42))

    def test_masks(self):
        self.assertEqual(mask_email("rafael@example.com"), "r***@e***")
        self.assertEqual(mask_name("Rafael Silva"), "R*** S***")


class RemovedAccountTests(TestCase):
    def test_record_has_the_token_and_not_the_number(self):
        user = User.objects.create_user("ana@example.com", "ana@example.com", "x")
        log = anonymize_user(user_id=user.pk).log
        log.refresh_from_db()
        self.assertIsNone(log.target_user_id)
        self.assertTrue(token_matches(log.target_token, "usuario", user.pk))

    def test_the_previous_version_can_still_write(self):
        """Se o sistema voltar à versão anterior, ela não informa o campo novo."""
        table = AnonymizationLog._meta.db_table
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} (id, target_user_id, reason, executed_at) "
                "VALUES ('00000000000000000000000000000001', 7, 'USER_REQUEST', "
                "'2026-01-01 00:00:00+00:00')"
            )
        log = AnonymizationLog.objects.get()
        self.assertEqual((log.target_token, log.target_user_id), ("", 7))
        self.assertIn("user=7", str(log))


class AdminPrivacyTests(TestCase):
    # Palavras que não existem em nenhum outro lugar das páginas.
    PRIVATE = ("zuleica", "quaresma", "zuzu", "taturana", "convidado-secreto")

    @classmethod
    def setUpTestData(cls):
        cls.root = User.objects.create_superuser("chefia", "chefia@example.com", "x")
        cls.person = User.objects.create_user(
            "zuleica@quaresma.example",
            "zuleica@quaresma.example",
            "x",
            first_name="Zuleica",
            last_name="Quaresma",
        )
        cls.family = Family.objects.create(name="Família Taturana")
        cls.member = FamilyMember.objects.create(
            family=cls.family, user=cls.person, display_name="Zuzu Quaresma"
        )
        FamilyInvitation.objects.create(
            family=cls.family,
            email="convidado-secreto@example.com",
            invited_by=cls.person,
        )
        # Registros de antes desta mudança, com os nomes por extenso.
        for user, item, text in (
            (cls.person, cls.family, "Família Taturana"),
            (cls.root, cls.family, "Família Taturana"),
            (cls.root, cls.person, "zuleica@quaresma.example"),
            (cls.root, cls.member, "Zuzu Quaresma (Família Taturana)"),
        ):
            LogEntry.objects.create(
                user=user,
                content_type=ContentType.objects.get_for_model(item),
                object_id=item.pk,
                object_repr=text,
                action_flag=CHANGE,
                change_message='[{"changed": {"name": "Membro", "object": '
                '"Zuzu Quaresma (Família Taturana)", "fields": ["Papel"]}}]',
            )

    def setUp(self):
        self.client.force_login(self.root)

    def url(self, model, page, *args):
        return reverse(
            f"admin:{model._meta.app_label}_{model._meta.model_name}_{page}", args=args
        )

    def assert_private(self, response):
        text = response.content.decode().lower()
        for word in self.PRIVATE:
            self.assertNotIn(word, text)

    def test_no_page_shows_a_name_or_email(self):
        pages = [reverse("admin:index")]
        for item in (self.person, self.family, self.member):
            pages += [
                self.url(type(item), "changelist"),
                self.url(type(item), "add"),
                self.url(type(item), "change", item.pk),
                self.url(type(item), "history", item.pk),
                self.url(type(item), "delete", item.pk),
            ]
        pages.append(reverse("admin:auth_user_password_change", args=[self.person.pk]))
        for page in pages:
            with self.subTest(page=page):
                response = self.client.get(page)
                self.assertEqual(response.status_code, 200)
                self.assert_private(response)

    def test_every_other_admin_list_is_private_too(self):
        from django.contrib import admin

        for model in admin.site._registry:
            with self.subTest(model=model.__name__):
                self.assert_private(self.client.get(self.url(model, "changelist")))
                self.assert_private(self.client.get(self.url(model, "add")))

    def test_search_by_name_email_or_token_shows_only_the_mask(self):
        for model, term, item in (
            (User, "uleica@", self.person),
            (User, pseudonymize_id("usuario", self.person.pk), self.person),
            (Family, "aturana", self.family),
            (FamilyMember, pseudonymize_id("membro", self.member.pk), self.member),
        ):
            with self.subTest(term=term):
                response = self.client.get(self.url(model, "changelist"), {"q": term})
                self.assertEqual(list(response.context["cl"].result_list), [item])
                self.assert_private(response)

    def test_messages_and_new_history_have_no_names(self):
        page = self.url(User, "change", self.person.pk)
        response = self.client.post(page, self.user_data(), follow=True)
        self.assertContains(response, pseudonymize_id("usuario", self.person.pk))
        self.assert_private(response)
        self.assertNotIn("quaresma", LogEntry.objects.first().object_repr)
        page = reverse("admin:auth_user_password_change", args=[self.person.pk])
        self.assert_private(
            self.client.post(page, {"password1": "a", "password2": "b"})
        )

    def user_data(self, **data):
        return {
            "date_joined_0": "01/01/2026",
            "date_joined_1": "10:00:00",
            "is_active": "on",
            **data,
        }

    def names(self):
        self.person.refresh_from_db()
        p = self.person
        return p.username, p.email, p.first_name, p.last_name

    def test_saving_without_corrections_keeps_the_real_values(self):
        before = self.names()
        response = self.client.post(
            self.url(User, "change", self.person.pk), self.user_data(is_staff="on")
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.names(), before)
        self.assertTrue(self.person.is_staff)

    def test_superuser_corrects_the_email_and_the_login(self):
        page = self.url(User, "change", self.person.pk)
        self.client.post(
            page, self.user_data(new_email="Nova@Example.com", new_first_name="Lia")
        )
        self.assertEqual(
            self.names(), ("nova@example.com", "nova@example.com", "Lia", "Quaresma")
        )
        # Uma conta da equipe, que não entra com o e-mail, mantém o login.
        page = self.url(User, "change", self.root.pk)
        self.client.post(
            page,
            self.user_data(new_email="b@example.com", is_staff="on", is_superuser="on"),
        )
        self.root.refresh_from_db()
        self.assertEqual(
            (self.root.username, self.root.email), ("chefia", "b@example.com")
        )

    def test_masked_or_repeated_values_are_refused(self):
        before = self.names()
        page = self.url(User, "change", self.person.pk)
        for data in (
            {"new_email": "z***@q***"},
            {"new_first_name": "Z***"},
            {"new_email": "CHEFIA@example.com"},
        ):
            with self.subTest(data=data):
                response = self.client.post(page, self.user_data(**data))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.names(), before)

    def test_family_and_member_names(self):
        data = {
            "new_name": "",
            "members-TOTAL_FORMS": 2,
            "members-INITIAL_FORMS": 1,
            "members-0-id": self.member.pk,
            "members-0-family": self.family.pk,
            "members-0-user": self.person.pk,
            "members-0-role": "VIEWER",
            "members-0-new_display_name": "",
            "members-1-family": self.family.pk,
            "members-1-user": self.root.pk,
            "members-1-role": "MEMBER",
            "members-1-new_display_name": "Pessoa Nova",
        }
        page = self.url(Family, "change", self.family.pk)
        self.assertEqual(self.client.post(page, data).status_code, 302)
        self.family.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual(self.family.name, "Família Taturana")
        self.assertEqual(
            (self.member.display_name, self.member.role), ("Zuzu Quaresma", "VIEWER")
        )
        self.assertTrue(self.family.members.filter(display_name="Pessoa Nova").exists())
        self.assertNotIn("Pessoa", LogEntry.objects.first().change_message)
        self.assertIn("membro_k1_", LogEntry.objects.first().get_change_message())

    def test_a_new_family_needs_a_name(self):
        data = {"new_name": "", "members-TOTAL_FORMS": 0, "members-INITIAL_FORMS": 0}
        page = self.url(Family, "add")
        self.assertEqual(self.client.post(page, data).status_code, 200)
        self.assertEqual(
            self.client.post(page, {**data, "new_name": "Nova"}).status_code, 302
        )
        self.assertTrue(Family.objects.filter(name="Nova").exists())

    def test_staff_who_is_not_superuser_cannot_correct(self):
        staff = User.objects.create_user("equipe", password="x", is_staff=True)
        for codename in ("change_user", "view_family"):
            staff.user_permissions.add(Permission.objects.get(codename=codename))
        self.client.force_login(staff)
        before = self.names()
        page = self.url(User, "change", self.person.pk)
        self.assert_private(self.client.get(page))
        response = self.client.post(page, self.user_data(new_email="outra@example.com"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.names(), before)
        # Quem só pode ver recebe a página sem campos.
        response = self.client.get(self.url(Family, "change", self.family.pk))
        self.assertEqual(response.status_code, 200)
        self.assert_private(response)

    def test_the_family_screens_still_show_the_names(self):
        self.client.force_login(self.person)
        response = self.client.get("/app/familia/")
        self.assertContains(response, "Família Taturana")
        self.assertContains(response, "zuleica@quaresma.example")
        self.assertContains(self.client.get("/gestor/"), "Família Taturana")


class SafeLogTests(TestCase):
    def format(self, message="Falhou", *args):
        import sys

        record = logging.LogRecord(
            "x", logging.ERROR, "x", 1, message, args, sys.exc_info()
        )
        # Como se outro formatador já tivesse escrito o erro completo.
        record.exc_text = "zuleica@example.com"
        return SafeFormatter().format(record)

    def test_every_secret_link_is_hidden(self):
        found = 0
        for route, *_ in self.routes(get_resolver()):
            if "token>" in route:
                found += 1
                url = "/" + re.sub(r"<[^>]+>", "c0d1g0", route)
                self.assertNotIn("c0d1g0", clean_url(url))
                self.assertNotIn("c0d1g0", self.format("Erro em %s", url))
        self.assertGreaterEqual(found, 3)

    def routes(self, resolver, prefix=""):
        for item in resolver.url_patterns:
            route = prefix + str(item.pattern)
            if hasattr(item, "url_patterns"):
                yield from self.routes(item, route)
            else:
                yield (route,)

    def test_searches_are_hidden_and_common_addresses_are_not(self):
        self.assertEqual(
            clean_url("/admin/auth/user/?q=zuleica"), "/admin/auth/user/?[...]"
        )
        self.assertEqual(clean_url("/app/lancamentos/"), "/app/lancamentos/")

    def test_error_details_have_the_place_and_not_the_data(self):
        # Em variáveis, porque o registro mostra as linhas do programa.
        email, name = "zuleica@example.com", "Zuleica Quaresma"
        User.objects.create_user(email)
        try:
            with transaction.atomic():
                User.objects.create_user(email)
        except IntegrityError as exc:
            try:
                raise ValueError(name) from exc
            except ValueError:
                text = self.format("Erro de %s", email)
        self.assertNotIn("uleica", text)
        self.assertIn("Erro de [e-mail]", text)
        self.assertIn("IntegrityError", text)
        self.assertIn("ValueError", text)
        self.assertIn("tests_pseudonyms.py", text)

    def test_gunicorn_access_line(self):
        logger_class = import_module("config.gunicorn_logger").SafeLogger
        logger = logger_class.__new__(logger_class)
        now = SimpleNamespace(seconds=0, microseconds=1)
        response = SimpleNamespace(status="200 OK", sent=1, headers=[])
        environ = {
            "REQUEST_METHOD": "GET",
            "RAW_URI": "/app/convite/c0d1g0/?q=zuleica",
            "SERVER_PROTOCOL": "HTTP/1.1",
            "PATH_INFO": "/app/convite/c0d1g0/",
            "QUERY_STRING": "q=zuleica",
            "HTTP_REFERER": "http://localhost/app/senha-nova/MQ/c0d1g0/?q=zuleica",
        }
        atoms = logger.atoms(response, SimpleNamespace(headers=[]), environ, now)
        self.assertEqual(atoms["r"], "GET /app/convite/[código]?[...] HTTP/1.1")
        self.assertNotRegex(str(atoms), "c0d1g0|zuleica")


class PrepareKeyTests(SimpleTestCase):
    """A parte de scripts/preparar_deploy.sh que cuida da chave."""

    def prepare(self, content):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        script = (
            Path(settings.BASE_DIR) / "scripts" / "preparar_deploy.sh"
        ).read_text()
        # Só as funções: as chamadas ficam no fim do arquivo.
        functions = script[: script.index("\nwarn_wrong_names\n")]
        env_file = Path(folder.name) / "ambiente"
        env_file.write_text(content)
        result = subprocess.run(
            ["bash", "-c", f"{functions}\nprepare_pseudonym_key"],
            env={
                "ENV_FILE": str(env_file),
                "HOME": folder.name,
                "PATH": "/usr/bin:/bin",
            },
            capture_output=True,
            text=True,
            check=False,
        )
        return result, env_file.read_text()

    def test_creates_once_and_never_prints(self):
        result, content = self.prepare("SECRET_KEY=abc")
        self.assertEqual(result.returncode, 0, result.stderr)
        key = re.fullmatch(r"SECRET_KEY=abc\nPSEUDONYMIZATION_KEY=(\S{64})\n", content)[
            1
        ]
        self.assertNotIn(key, result.stdout + result.stderr)
        result, again = self.prepare(content)
        self.assertEqual((result.returncode, again), (0, content))

    def test_stops_instead_of_guessing(self):
        for content in (
            f"SECRET_KEY={KEY_1}\nPSEUDONYMIZATION_KEY={KEY_1}\n",
            "SECRET_KEY=abc\nPSEUDONYMIZATION_KEY=curta\n",
            "SECRET_KEY=abc\nPSEUDONYMIZATION_KEY_VERSION=2\n",
            f"SECRET_KEY=abc\nPSEUDONYMIZATION_OLD_KEYS=1:{KEY_1}\n",
        ):
            with self.subTest(content=content):
                result, after = self.prepare(content)
                self.assertEqual((result.returncode, after), (1, content))
                self.assertNotIn(KEY_1, result.stdout + result.stderr)
