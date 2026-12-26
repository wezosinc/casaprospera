"""Meus dados: o arquivo para baixar e a exclusão da conta pelas páginas."""

import csv
import io
import json
import re
import zipfile
from decimal import Decimal
from unittest.mock import patch

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import mail
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from apps.dreams.models import Dream, MomentNote
from apps.gifts.models import Gift
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.governance.personal_data import RULES
from apps.governance.removal import anonymize_user
from apps.governance.tests_removal import DAY, DeletedFamilyTests, RemovalTestCase, Role
from apps.ledger.models import Transaction
from apps.wealth.models import FinancialGoal

from .personal_export import LEFT_OUT, LINKS, MEMBER_LINKS, NAMES, TABLES, _to_cell
from .tests_password_reset import ImmediateThread

URL = "/app/meus-dados/"
DOWNLOAD = f"{URL}baixar/"
DELETE = f"{URL}excluir/"
NAMES_URL = f"{DELETE}nomes/"
CONFIRM = f"{DELETE}confirmar/"


class ExportRuleTests(SimpleTestCase):
    """Falha quando surge um modelo ou campo que ninguém decidiu se entra no arquivo."""

    def test_every_model_and_field_is_decided(self):
        tables = {table.label: table for table in TABLES}
        self.assertEqual(len(tables), len(TABLES))
        self.assertEqual({*tables, *LEFT_OUT}, set(RULES))
        self.assertFalse(tables.keys() & LEFT_OUT.keys())
        for label, table in tables.items():
            meta = apps.get_model(label)._meta
            fields = {f.name for f in (*meta.concrete_fields, *meta.many_to_many)}
            with self.subTest(label):
                self.assertEqual({*table.columns.values(), *table.omitted}, fields)

    def test_every_link_has_a_name_to_show(self):
        known = {
            *LINKS,
            *MEMBER_LINKS,
            "family_id",
            "shared_family_id",
            "transaction_id",
        }
        for table in TABLES:
            meta = apps.get_model(table.label)._meta
            for name in table.columns.values():
                field = meta.get_field(name)
                if name.endswith("_id"):
                    self.assertIn(name, known, table.label)
                elif field.is_relation:
                    target = field.related_model._meta.label
                    self.assertIn(target, {*NAMES, "auth.User", "ledger.Transaction"})

    def test_cells(self):
        for value, expected in (
            (None, ""),
            (True, "sim"),
            (Decimal("-1234.50"), "-1234,50"),
            (DAY, "10/12/2026"),
            ("Luz", "Luz"),
            ("=1+1", "'=1+1"),
            ("  @SUM(A1)", "'  @SUM(A1)"),
            ("-10", "'-10"),
            ("\t=1", "'\t=1"),
            ("＝1", "'＝1"),
            ("a=b", "a=b"),
        ):
            with self.subTest(value):
                self.assertEqual(_to_cell(value), expected)


class DownloadTests(RemovalTestCase):
    fill_family = DeletedFamilyTests.fill_family

    def download(self, user, password="x"):
        self.client.force_login(user)
        return self.client.post(DOWNLOAD, {"password": password})

    def open(self, user):
        response = self.download(user)
        self.assertEqual(response.status_code, 200)
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        self.assertIsNone(archive.testzip())
        return archive, json.loads(archive.read("dados.json"))

    def test_has_everything_the_person_owns(self):
        self.fill_family()
        self.preferences(self.ana, self.own(self.ana)[3])
        archive, data = self.open(self.ana)
        self.assertEqual(
            {table.title for table in TABLES} - data.keys(), set(), "assunto sem linhas"
        )
        self.assertEqual(data["Minha conta"][0]["E-mail"], "ana@example.com")
        self.assertEqual(data["Lançamentos"][0]["Valor"], "150.00")
        self.assertEqual(data["Lançamentos"][0]["Lançado por"], "Ana")
        self.assertEqual({row["Só eu"] for row in data["Sonhos"]}, {True, False})
        text = archive.read("planilhas/Lançamentos.csv").decode("utf-8-sig")
        [row] = csv.DictReader(io.StringIO(text), delimiter=";")
        self.assertEqual((row["Valor"], row["Data"]), ("150,00", "10/12/2026"))
        self.assertIn("LEIA-ME.txt", archive.namelist())

    def test_never_has_secrets_nor_what_is_private_to_others(self):
        self.fill_family()
        dream = self.own(self.bia)[0]
        Dream.objects.filter(pk=dream.pk).update(title="Segredo da Bia")
        MomentNote.objects.create(
            owner=self.bia,
            kind="STRENGTH",
            text="Intimidade",
            shared_family_id=self.home.id,
        )
        shared = self.own(self.bia, self.home)[3]
        surprise = Gift.objects.create(
            date=shared, title="Surpresa", created_by=self.bia
        )
        surprise.hidden_from.add(self.ana)
        invitation = FamilyInvitation.objects.create(
            family=self.home, email="y@example.com", invited_by=self.bia
        )
        elsewhere = Family.objects.create(name="Vizinhos")
        self.join(elsewhere, self.bia)
        FinancialGoal.objects.create(
            family_id=elsewhere.id, name="Alheia", target_amount=1
        )

        archive, _ = self.open(self.ana)
        content = "".join(archive.read(name).decode() for name in archive.namelist())
        self.ana.refresh_from_db()
        for secret in (
            "Segredo da Bia",
            "Intimidade",
            "Surpresa",
            "Vizinhos",
            "Alheia",
            "y@example.com",
            str(invitation.token),
            self.ana.password,
            self.client.session.session_key,
        ):
            self.assertNotIn(secret, content)
        # Quem criou a surpresa a encontra no próprio arquivo.
        self.assertIn("Surpresa", str(self.open(self.bia)[1]))

    def test_formulas_do_not_run(self):
        self.spend(self.member, '=HYPERLINK("http://x.example")')
        archive, data = self.open(self.ana)
        text = archive.read("planilhas/Lançamentos.csv").decode("utf-8-sig")
        [row] = csv.DictReader(io.StringIO(text), delimiter=";")
        self.assertTrue(row["Descrição"].startswith("'="))
        self.assertTrue(data["Lançamentos"][0]["Descrição"].startswith("="))

    def test_asks_the_password_and_limits_attempts(self):
        response = self.download(self.ana, "errada")
        self.assertContains(response, "Senha incorreta.", status_code=400)
        for _ in range(4):
            self.download(self.ana, "errada")
        self.assertContains(
            self.download(self.ana), "Muitas tentativas", status_code=400
        )

    def test_is_not_cached_and_the_name_says_nothing(self):
        response = self.download(self.ana)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertRegex(
            response["Content-Disposition"],
            r'filename="meus-dados-\d{4}-\d\d-\d\d\.zip"',
        )

    def test_needs_a_signed_in_post(self):
        self.assertEqual(self.client.post(DOWNLOAD).status_code, 302)
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(DOWNLOAD).status_code, 405)

    def test_works_without_a_family(self):
        nina = self.person("Nina")
        self.client.force_login(nina)
        self.assertEqual(self.client.get(URL).status_code, 200)
        self.assertEqual(self.client.get(DELETE).status_code, 200)
        self.assertEqual(set(self.open(nina)[1]), {"Minha conta"})

    def test_number_of_queries_does_not_grow(self):
        self.fill_family()
        self.client.force_login(self.ana)

        def count():
            with CaptureQueriesContext(connection) as found:
                self.client.post(DOWNLOAD, {"password": "x"})
            return len(found)

        first = count()
        for number in range(5):
            self.spend(self.member, f"Gasto {number}")
            self.own(self.ana)
        self.assertEqual(count(), first)


class DeletePagesTests(RemovalTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.ana)

    def fields(self, page) -> dict:
        """Os campos escondidos da última página, como o navegador os enviaria."""
        html = page.content.decode()
        found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html)
        return dict(found)

    def confirm(self, page, **extra):
        data = {"password": "x", "word": "excluir", "delete": "1", **extra}
        return self.client.post(CONFIRM, {**self.fields(page), **data})

    def is_active(self):
        self.ana.refresh_from_db()
        return self.ana.is_active

    def test_menu_has_the_link(self):
        self.assertContains(self.client.get("/app/"), f'href="{URL}"')

    def test_says_what_goes_what_stays_and_who_takes_over(self):
        self.own(self.ana)
        self.spend(self.member, "Luz")
        page = self.client.get(DELETE)
        self.assertContains(page, "1 sonho")
        self.assertContains(page, "1 lançamento")
        self.assertContains(page, "Bia passa a administrar")
        self.assertTrue(self.is_active())
        page = self.client.post(CONFIRM)
        self.assertContains(page, "Bia passa a administrar")
        self.assertTrue(self.is_active())

    def test_the_word_family_is_not_repeated(self):
        self.assertContains(self.client.get(DELETE), "<h3>Família Casa</h3>")
        Family.objects.update(name="Família Silva")
        self.assertContains(self.client.get(DELETE), "<h3>Família Silva</h3>")

    def test_only_viewers_left(self):
        FamilyMember.objects.filter(pk=self.other.pk).update(role=Role.VIEWER)
        self.assertContains(self.client.get(DELETE), "Só restam pessoas que visualizam")

    def test_deletes_ends_the_session_and_tells_by_email(self):
        with patch("apps.governance.removal.Thread", new=ImmediateThread):
            done = self.confirm(self.client.post(CONFIRM))
        self.assertContains(done, "Sua conta foi excluída")
        self.assertFalse(self.is_active())
        self.assertEqual(self.client.get("/app/").status_code, 302)
        [message] = mail.outbox
        self.assertEqual(message.to, ["ana@example.com"])
        self.assertNotIn("Casa ", message.body)

    def test_mail_failure_does_not_matter(self):
        with (
            patch("apps.governance.removal.Thread", new=ImmediateThread),
            patch(
                "django.core.mail.EmailMessage.send",
                side_effect=OSError("ana@example.com"),
            ),
            self.assertLogs("apps.governance.removal") as logs,
        ):
            done = self.confirm(self.client.post(CONFIRM))
        self.assertEqual(done.status_code, 200)
        self.assertFalse(self.is_active())
        self.assertNotIn("ana@", str(logs.output))

    def test_without_a_mail_server_nothing_is_printed(self):
        backend = {
            "default": {"BACKEND": "apps.governance.mail.ReadableConsoleBackend"}
        }
        with (
            override_settings(MAILERS=backend),
            patch("apps.governance.removal.Thread") as thread,
        ):
            self.confirm(self.client.post(CONFIRM))
        thread.assert_not_called()

    def test_password_and_word_are_required(self):
        page = self.client.post(CONFIRM)
        for wrong, text in (
            ({"password": "y"}, "Senha incorreta."),
            ({"word": "sim"}, "Escreva EXCLUIR para continuar."),
        ):
            response = self.confirm(page, **wrong)
            self.assertContains(response, text, status_code=400)
        self.assertTrue(self.is_active())
        # A página com o erro continua valendo.
        self.assertContains(self.confirm(response), "Sua conta foi excluída")

    def test_opening_pages_never_deletes(self):
        self.client.get(DELETE)
        self.assertRedirects(self.client.get(NAMES_URL), DELETE)
        self.assertEqual(self.client.get(CONFIRM).status_code, 405)
        self.assertTrue(self.is_active())

    def test_change_of_heir_asks_again(self):
        page = self.client.post(CONFIRM)
        FamilyMember.objects.filter(pk=self.other.pk).update(role=Role.VIEWER)
        response = self.confirm(page)
        self.assertRedirects(response, DELETE, fetch_redirect_response=False)
        self.assertContains(self.client.get(DELETE), "Algo mudou")
        self.assertTrue(self.is_active())

    def test_last_person_confirms_the_family_apart(self):
        self.other.delete()
        self.spend(self.member, "Luz da Ana")
        page = self.client.get(DELETE)
        self.assertContains(page, "A família inteira será apagada")
        # O texto some com a família: não há o que escolher.
        self.assertNotContains(page, NAMES_URL)
        page = self.client.post(CONFIRM)
        self.assertContains(page, "1 lançamento")
        response = self.confirm(page)
        self.assertContains(response, "Confirme também", status_code=400)
        self.assertTrue(self.is_active())
        done = self.confirm(page, **{f"last_{self.home.id}": "on"})
        self.assertContains(done, "Sua conta foi excluída")
        self.assertFalse(Family.objects.exists() or Transaction.objects.exists())

    def test_two_families_with_different_ends(self):
        alone = Family.objects.create(name="Só minha")
        self.join(alone, self.ana, Role.ADMIN)
        page = self.confirm(self.client.post(CONFIRM), **{f"last_{alone.id}": "on"})
        self.assertContains(page, "Sua conta foi excluída")
        self.assertEqual(list(Family.objects.all()), [self.home])

    def test_names_all_some_or_none(self):
        for mode, expected in (
            ("keep", {"Luz da Ana", "Mesada Ana"}),
            ("all", {"Luz da Membro removido", "Mesada Membro removido"}),
            ("some", {"Luz da Membro removido", "Mesada Ana"}),
        ):
            with self.subTest(mode):
                Family.objects.all().delete()
                Transaction.objects.all().delete()
                get_user_model().objects.all().delete()
                self.setUp()
                self.spend(self.member, "Luz da Ana")
                self.spend(self.other, "Mesada Ana")
                self.assertContains(self.client.get(DELETE), NAMES_URL)
                page = self.client.get(NAMES_URL)
                self.assertContains(page, "Escritos por outra pessoa")
                self.assertContains(page, "Mesada Membro removido")
                first = page.context["sections"][0]["rows"][0]
                self.assertEqual(first["text"], "Luz da Ana")
                data = {**self.fields(page), "names": mode, "keys": [first["key"]]}
                page = self.client.post(CONFIRM, data)
                self.assertContains(self.confirm(page), "Sua conta foi excluída")
                self.assertEqual(
                    set(Transaction.objects.values_list("description", flat=True)),
                    expected,
                )

    def test_a_goal_named_by_the_system_is_not_a_choice(self):
        self.own(self.ana)
        self.assertNotContains(self.client.get(DELETE), NAMES_URL)
        self.confirm(self.client.post(CONFIRM))
        self.assertEqual(
            FinancialGoal.objects.get().name, "Meta pessoal de Membro removido"
        )

    def test_a_new_text_asks_again(self):
        self.spend(self.other, "Mesada Ana")
        page = self.client.get(NAMES_URL)
        page = self.client.post(CONFIRM, {**self.fields(page), "names": "all"})
        self.spend(self.other, "Escola da Ana")
        self.assertEqual(self.confirm(page).status_code, 302)
        self.assertTrue(self.is_active())

    def test_a_surprise_is_not_counted_nor_listed(self):
        gift_date = self.own(self.bia, self.home)[3]
        secret = Gift.objects.create(date=gift_date, title="Relógio para Ana")
        secret.hidden_from.add(self.ana)
        page = self.client.get(DELETE)
        self.assertContains(page, "1 presente ou ideia")
        self.assertNotContains(page, NAMES_URL)
        self.assertRedirects(self.client.get(NAMES_URL), DELETE)

    def test_warns_the_last_person_with_admin_access(self):
        self.assertNotContains(self.client.get(DELETE), "acesso total ao Admin")
        get_user_model().objects.filter(pk=self.ana.pk).update(
            is_superuser=True, is_staff=True
        )
        self.assertContains(self.client.get(DELETE), "acesso total ao Admin")

    def test_names_are_escaped(self):
        self.spend(self.other, "<b>Ana</b>")
        self.assertContains(self.client.get(NAMES_URL), "&lt;b&gt;Ana&lt;/b&gt;")

    def test_pages_are_closed_to_who_is_out(self):
        anonymize_user(user_id=self.ana.pk)
        for url in (URL, DELETE, NAMES_URL):
            self.assertEqual(self.client.get(url).status_code, 302)
