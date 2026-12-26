import os
import subprocess
import sys
import tempfile
from datetime import date
from io import StringIO
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.management import CommandError, call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import NoReverseMatch, get_resolver, reverse
from django.utils import timezone

from apps.accounts.models import Account
from apps.catalog.models import Category
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.integrations.models import BankStatementImport
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.services import get_settled_entries_sum
from apps.planning.models import Budget
from apps.wealth.models import FinancialGoal
from apps.web import demo
from apps.web.demo_data import create_demo_data

LOGIN, ENTER = "/app/login/", "/app/demonstracao/"
IMPORT = "/app/lancamentos/importar/"
NOTICE = "não use dados reais. Tudo é apagado de tempos em tempos."
UNAVAILABLE = "Indisponível na demonstração"
URLENCODED = "application/x-www-form-urlencoded"

demo_on = override_settings(
    DEMO=True,
    MIDDLEWARE=[*settings.MIDDLEWARE, "apps.web.demo.DemoMiddleware"],
    SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
)


class BrowserClient(Client):
    """Envia os formulários como o navegador, e não como envio de arquivo."""

    def post(self, path, data=None, content_type=URLENCODED, **extra):
        if content_type == URLENCODED:
            data = urlencode(data or {}, doseq=True)
        return super().post(path, data, content_type=content_type, **extra)


@demo_on
class DemoTestCase(TestCase):
    client_class = BrowserClient

    @classmethod
    def setUpTestData(cls):
        create_demo_data(timezone.localdate())
        cls.family = Family.objects.get()
        cls.user = get_user_model().objects.get(username=demo.DEMO_USERNAME)

    def enter(self):
        return self.client.post(ENTER)

    def new_expense(self, description="Teste"):
        return self.client.post(
            "/app/lancamentos/",
            {
                "family_id": self.family.id,
                "action": "create_tx",
                "tx_type": "EXPENSE",
                "description": description,
                "amount": "10,00",
                "account_id": Account.objects.get(name="Carteira").id,
                "category_id": self.category_id(),
                "competence_date": timezone.localdate().isoformat(),
            },
        )

    def category_id(self):
        return Category.objects.get(name="Farmácia").id


class EnterTests(DemoTestCase):
    def test_public_pages_offer_the_button_and_no_password(self):
        for page in (LOGIN, "/suite/"):
            html = self.client.get(page)
            self.assertContains(html, "Entrar na demonstração")
            self.assertContains(html, NOTICE)
            self.assertNotContains(html, 'type="password"')
            for link in ("criar-conta", "esqueci-senha", "/gestor/", "/plataforma/", "/api/"):
                self.assertNotContains(html, link)

    def test_one_click_opens_the_dashboard_as_ordinary_member(self):
        self.assertRedirects(self.enter(), "/app/")
        self.assertContains(self.client.get("/app/"), "Família Exemplo")
        self.assertFalse(self.user.is_staff or self.user.is_superuser)
        self.assertFalse(self.user.has_usable_password())
        role = FamilyMember.objects.get(user=self.user).role
        self.assertEqual(role, FamilyMember.Role.MEMBER)

    def test_enter_requires_post_and_csrf(self):
        self.assertEqual(self.client.get(ENTER).status_code, 405)
        strict = BrowserClient(enforce_csrf_checks=True)
        self.assertEqual(strict.post(ENTER).status_code, 403)

    def test_visits_do_not_fill_the_database(self):
        self.enter()
        self.assertEqual(Session.objects.count(), 0)

    def test_every_page_has_notice_and_noindex(self):
        self.enter()
        for name in sorted(demo.ALLOWED_PAGES - {"web:app_demo", "web:app_logout", "web:logout"}):
            try:
                url = reverse(name)
            except NoReverseMatch:  # Páginas de um item, cobertas em outros testes.
                continue
            response = self.client.get(url)
            self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow", url)
            if response.status_code == 200:
                self.assertContains(response, NOTICE)
                self.assertContains(response, 'name="robots" content="noindex, nofollow"')

    def test_can_create_edit_and_delete(self):
        self.enter()
        self.new_expense("Lançamento do visitante")
        tx = Transaction.objects.get(description="Lançamento do visitante")
        page = self.client.get(f"/app/lancamentos/{tx.id}/editar/")
        self.assertContains(page, "Lançamento do visitante")
        self.client.post(
            f"/app/lancamentos/{tx.id}/excluir/", {"family_id": self.family.id}
        )
        self.assertFalse(Transaction.objects.filter(id=tx.id).exists())


    def test_my_data_downloads_and_the_account_is_never_deleted(self):
        self.enter()
        done = self.client.post("/app/meus-dados/baixar/")
        self.assertEqual(done["Content-Type"], "application/zip")
        self.assertContains(self.client.get("/app/meus-dados/excluir/"), "Excluir minha conta")
        page = self.client.post(
            "/app/meus-dados/excluir/confirmar/", {"delete": "1", "word": "EXCLUIR"}
        )
        self.assertEqual(page.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        page = self.client.post("/app/meus-dados/excluir/confirmar/")
        self.assertContains(page, "Na demonstração a exclusão não acontece")


class BlockedTests(DemoTestCase):
    BLOCKED = (
        "/admin/",
        "/admin/login/",
        "/admin/password_reset/",
        "/api/docs",
        "/api/openapi.json",
        "/app/criar-conta/",
        "/app/reenviar-confirmacao/",
        "/app/confirmar/MQ/abc/",
        "/app/esqueci-senha/",
        "/app/esqueci-senha/enviado/",
        "/app/senha-nova/MQ/abc/",
        "/app/familia/",
        "/app/familia/trocar/",
        "/app/convite/00000000-0000-4000-8000-000000000000/",
        "/gestor/",
        "/gestor/login/",
        "/plataforma/",
        "/register/",
    )

    def assert_blocked(self, response):
        self.assertContains(response, UNAVAILABLE, status_code=403)

    def test_get_and_post_are_refused_with_a_friendly_page(self):
        for logged in (False, True):
            if logged:
                self.enter()
            for url in self.BLOCKED:
                with self.subTest(url=url, logged=logged):
                    self.assert_blocked(self.client.get(url))
                    self.assert_blocked(self.client.post(url))

    def test_whole_api_is_refused(self):
        self.enter()
        for url in ("/api/ledger/transactions", "/api/governance/families"):
            response = self.client.post(url, "{}", content_type="application/json")
            self.assertIn(response.status_code, (403, 404), url)
        names = [n for n in demo.ALLOWED_PAGES if not n.startswith("web:")]
        self.assertEqual(names, [])

    def test_allowed_pages_exist(self):
        known = set(get_resolver().namespace_dict["web"][1].reverse_dict)
        for name in demo.ALLOWED_PAGES:
            self.assertIn(name.removeprefix("web:"), known)

    def test_login_with_password_is_refused(self):
        user = get_user_model().objects.create_superuser("chefe", password="segredo123")
        self.assert_blocked(
            self.client.post(LOGIN, {"username": user.username, "password": "segredo123"})
        )

    def test_nothing_is_created_and_no_mail_is_sent(self):
        self.enter()
        users = get_user_model().objects.count()
        self.client.post("/app/familia/", {"action": "create_family", "family_name": "X"})
        self.client.post(
            "/app/familia/",
            {"action": "invite_member", "family_id": self.family.id, "email": "a@example.com"},
        )
        self.client.post("/app/criar-conta/", {"email": "a@example.com"})
        self.client.post("/app/esqueci-senha/", {"email": "a@example.com"})
        self.assertEqual(Family.objects.count(), 1)
        self.assertEqual(FamilyInvitation.objects.count(), 0)
        self.assertEqual(get_user_model().objects.count(), users)
        self.assertEqual(mail.outbox, [])

    def test_file_upload_is_refused_on_any_page(self):
        self.enter()
        upload = {"file": StringIO("x"), "action": "send"}
        for url in (IMPORT, "/app/lancamentos/", LOGIN):
            response = Client.post(self.client, url, upload)
            self.assertContains(
                response, "não é possível enviar arquivos", status_code=403
            )
        self.assertNotContains(self.client.get(IMPORT), 'type="file"')


class LimitTests(DemoTestCase):
    def test_limit_refuses_new_records_but_allows_deleting(self):
        self.enter()
        before = Transaction.objects.count()
        limit = demo.MAX_RECORDS
        self.addCleanup(setattr, demo, "MAX_RECORDS", limit)
        demo.MAX_RECORDS = demo.count_records()
        self.assertContains(self.new_expense(), "A demonstração está cheia", status_code=403)
        self.assertEqual(Transaction.objects.count(), before)
        tx = Transaction.objects.filter(statement=None, type="EXPENSE").first()
        self.client.post(
            f"/app/lancamentos/{tx.id}/excluir/", {"family_id": self.family.id}
        )
        self.assertEqual(Transaction.objects.count(), before - 1)
        self.assertRedirects(self.enter(), "/app/")

    def test_initial_data_is_far_from_the_limit(self):
        self.assertLess(demo.count_records(), demo.MAX_RECORDS / 5)


class ExampleImportTests(DemoTestCase):
    def send(self, example):
        self.enter()
        return self.client.post(
            IMPORT, {"family_id": self.family.id, "action": "send", "example": example}
        )

    def test_statement_example_can_be_imported(self):
        page = self.send("account")
        self.assertContains(page, "Padaria do bairro")
        self.client.post(
            IMPORT,
            {
                "family_id": self.family.id,
                "action": "confirm",
                "packed": page.context["packed"],
                "expense_category": self.category_id(),
                "income_category": Category.objects.get(name="Reembolsos").id,
                "balance": "add",
                **{item["name"]: item["selected"] for item in page.context["listed"]},
            },
        )
        self.assertEqual(BankStatementImport.objects.get().rows_count, 4)

    def test_card_example_asks_the_statement(self):
        page = self.send("card")
        self.assertContains(page, "De qual fatura é este arquivo?")
        self.assertEqual(page.context["form"]["purchases"].value(), "positive")

    def test_unknown_example_and_removed_account(self):
        self.assertContains(self.send("outro"), "Escolha um dos arquivos de exemplo.")
        Account.objects.filter(name="Conta da família").update(is_active=False)
        self.assertContains(self.send("account"), "foi removida ou mudou de nome")


class DemoDataTests(TestCase):
    def test_data_makes_sense_on_any_day(self):
        for today in (
            date(2026, 12, 25),
            date(2027, 1, 1),
            date(2027, 3, 31),
            date(2028, 2, 29),
            date(2027, 5, 11),
        ):
            with self.subTest(today=today):
                Family.objects.all().delete()
                get_user_model().objects.all().delete()
                create_demo_data(today)
                family_id = Family.objects.get().id
                mine = Transaction.objects.filter(family_id=family_id)
                settled = mine.filter(status=Transaction.Status.SETTLED)
                pending = mine.filter(status=Transaction.Status.PENDING)
                self.assertGreater(mine.count(), 80)
                self.assertFalse(settled.filter(competence_date__gt=today).exists())
                self.assertTrue(
                    pending.filter(competence_date__gt=today, statement=None).exists()
                )
                self.assertTrue(mine.filter(type=Transaction.Type.TRANSFER).exists())
                self.assertTrue(mine.filter(installment_plan__isnull=False).exists())
                accounts = Account.objects.filter(family_id=family_id)
                for account in accounts.exclude(type=Account.AccountType.CREDIT_CARD):
                    balance = account.initial_balance + get_settled_entries_sum(account.id)
                    self.assertGreater(balance, 0, account.name)
                card = accounts.get(type=Account.AccountType.CREDIT_CARD)
                late = CreditCardStatement.objects.filter(
                    account_id=card.id, due_date__lt=today
                ).exclude(status=CreditCardStatement.Status.PAID)
                self.assertFalse(late.exists())
                self.assertEqual(Budget.objects.filter(family_id=family_id).count(), 10)
                self.assertEqual(FinancialGoal.objects.filter(family_id=family_id).count(), 2)


class DemoOffTests(TestCase):
    def test_system_without_demo_does_not_change(self):
        self.assertFalse(settings.DEMO)
        self.assertNotIn("apps.web.demo.DemoMiddleware", settings.MIDDLEWARE)
        page = self.client.get(LOGIN)
        self.assertContains(page, 'type="password"')
        self.assertContains(page, "Criar conta")
        self.assertNotContains(page, "emonstração")
        self.assertNotIn("X-Robots-Tag", page)
        self.assertNotContains(page, "noindex")
        for url in ("/app/criar-conta/", "/app/esqueci-senha/", "/gestor/login/"):
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_nobody_enters_without_password(self):
        get_user_model().objects.create_user(demo.DEMO_USERNAME)
        self.assertEqual(self.client.post(ENTER).status_code, 404)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_command_refuses_to_run(self):
        with self.assertRaisesMessage(CommandError, "só funciona com DEMO=1"):
            call_command("prepare_demo")


class DemoSettingsTests(SimpleTestCase):
    """Lê as configurações em outro processo, com o ambiente pedido."""

    def run_manage(self, *command, **env):
        base = {k: v for k, v in os.environ.items() if not k.startswith("POSTGRES_")}
        for name in ("DEBUG", "DEMO", "SECRET_KEY", "ALLOWED_HOSTS", "HTTPS", "EMAIL_HOST"):
            base.pop(name, None)
        # Fora da demonstração e com DEBUG desligado, o sistema exige esta chave.
        base["PSEUDONYMIZATION_KEY"] = "somente-para-os-testes-automaticos"
        return subprocess.run(
            [sys.executable, "manage.py", *command],
            cwd=settings.BASE_DIR,
            env={**base, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_dangerous_combinations_do_not_start(self):
        for env, text in (
            ({"DEBUG": "1"}, "DEBUG"),
            ({"POSTGRES_DB": "x"}, "POSTGRES_"),
            ({"POSTGRES_HOST": "x"}, "POSTGRES_"),
            ({"ALLOWED_HOSTS": "*"}, "ALLOWED_HOSTS"),
            ({"ALLOWED_HOSTS": ".run.app"}, "ALLOWED_HOSTS"),
            ({"SECRET_KEY": ""}, "SECRET_KEY"),
        ):
            with self.subTest(env=env):
                result = self.run_manage("check", **{"DEMO": "1", "SECRET_KEY": "x", **env})
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(text, result.stderr)

    def test_postgres_requires_a_password(self):
        result = self.run_manage("check", SECRET_KEY="x", POSTGRES_DB="x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Defina POSTGRES_PASSWORD", result.stderr)

    def test_production_requires_its_own_pseudonym_key(self):
        for key, text in (("", "Defina PSEUDONYMIZATION_KEY"), ("x", "igual à SECRET_KEY")):
            result = self.run_manage("check", SECRET_KEY="x", PSEUDONYMIZATION_KEY=key)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(text, result.stderr)
        # Só lê as configurações: o banco da demonstração pode ainda não existir.
        for env in ({"DEBUG": "1"}, {"DEMO": "1"}):
            self.show(PSEUDONYMIZATION_KEY="", **env)

    def show(self, **env):
        code = (
            "from django.conf import settings as s;"
            "print(s.DEMO, s.DATABASES['default']['NAME'], s.SESSION_COOKIE_SECURE,"
            " s.CSRF_COOKIE_SECURE, s.SECURE_PROXY_SSL_HEADER,"
            " s.MAILERS['default']['BACKEND'])"
        )
        result = self.run_manage("shell", "-v0", "-c", code, SECRET_KEY="x", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_only_the_exact_value_turns_it_on(self):
        for value in ("", "0", "true", "yes", " 1"):
            shown = self.show(DEMO=value)
            self.assertIn("False", shown.split()[0])
            self.assertNotIn("casaprospera-demo", shown)
            self.assertIn("None", shown)

    def test_demo_is_isolated_and_secure(self):
        shown = self.show(DEMO="1", EMAIL_HOST="smtp.example.com")
        self.assertIn("casaprospera-demo", shown)
        self.assertIn("True True ('HTTP_X_FORWARDED_PROTO', 'https')", shown)
        self.assertIn("dummy.EmailBackend", shown)

    def test_each_start_recreates_the_initial_data(self):
        with tempfile.TemporaryDirectory() as folder:
            env = {"DEMO": "1", "SECRET_KEY": "x", "TMPDIR": folder}
            count = "from apps.ledger.models import Transaction as T; print(T.objects.count())"
            found = []
            for _ in range(2):
                result = self.run_manage("prepare_demo", **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                found.append(self.run_manage("shell", "-v0", "-c", count, **env).stdout)
                self.run_manage(
                    "shell",
                    "-v0",
                    "-c",
                    "from apps.ledger.models import Transaction as T; T.objects.all().delete()",
                    **env,
                )
            self.assertGreater(int(found[0]), 80)
            self.assertEqual(found[0], found[1])
            self.assertTrue((Path(folder) / "casaprospera-demo" / "demo.sqlite3").exists())
