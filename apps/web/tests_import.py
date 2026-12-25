import re
import uuid
from datetime import date
from decimal import Decimal
from html import unescape
from unittest import mock

from django.core import signing
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.accounts.models import Account
from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import Family, FamilyMember
from apps.integrations.models import BankStatementImport, ImportRule
from apps.ledger.models import Transaction
from apps.ledger.services import record_transfer
from apps.web.tests_cards import ACCOUNTS, TRANSACTIONS, CardTestCase
from apps.web.views import _balance

IMPORT = f"{TRANSACTIONS}importar/"
HEADER = "Data;Histórico;Valor\n"


class ImportTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.savings = self.account(self.family, "Reserva", "SAVINGS")
        income = CategoryGroup.objects.create(
            family_id=self.family.id, name="R", dimension="INCOME"
        )
        self.salary = Category.objects.create(group=income, name="Salário")
        self.member = FamilyMember.objects.get(user=self.user)

    def send(self, content, account=None, name="extrato.csv", **extra):
        if isinstance(content, str):
            content = content.encode()
        data = {
            "action": "send",
            "account_id": str((account or self.checking).id),
            "file": SimpleUploadedFile(name, content),
            **extra,
        }
        return self.client.post(IMPORT, data)

    def confirm(self, page, packed=None, **changes):
        """Envia a conferência como ela está na página, com as mudanças pedidas."""
        data = {
            "action": "confirm",
            "packed": packed or self.packed(page),
            "expense_category": str(self.category.id),
            "income_category": str(self.salary.id),
            "balance": "add",
            **{item["name"]: item["selected"] for item in page.context["listed"]},
            **changes,
        }
        return self.client.post(IMPORT, data)

    def packed(self, page):
        return unescape(re.search(r'name="packed" value="([^"]+)"', page.text)[1])

    def run_import(self, content, account=None, **changes):
        return self.confirm(self.send(content, account), **changes)

    def rows(self, page):
        return [
            (row["row"].day.isoformat(), row["row"].description, row["row"].amount)
            for row in page.context["listed"]
        ]

    def balance(self, account):
        account.refresh_from_db()
        return _balance(account)


class FormatTests(ImportTestCase):
    def test_accepted_formats_read_the_same_rows(self):
        expected = [
            ("2026-12-01", "Padaria São João", Decimal("-1234.56")),
            ("2026-12-02", "Salário", Decimal("5000.00")),
        ]
        semicolon = (
            "Data;Descrição;Valor (R$)\n"
            "01/12/2026;Padaria São João;-1.234,56\n02/12/2026;Salário;R$ 5.000,00\n"
        )
        for name, content in {
            "utf-8": semicolon.encode(),
            "bom": semicolon.encode("utf-8-sig"),
            "windows": semicolon.replace("\n", "\r\n").encode("cp1252"),
            "comma": (
                "date,description,amount\n"
                "2026-12-01,Padaria São João,-1234.56\n2026-12-02,Salário,5000.00\n"
            ),
            "quoted": (
                'DATA,"HISTORICO",VALOR\n'
                '01/12/2026,Padaria São João,"-1.234,56"\n02/12/26,Salário,"5.000,00"\n'
            ),
            "tab": semicolon.replace(";", "\t"),
            "sides": (
                "Data;Lançamento;Crédito;Débito\n"
                "01/12/2026;Padaria São João;;1.234,56\n02/12/2026;Salário;5.000,00;\n"
            ),
            "letters": (
                "Data;Histórico;Valor\n01/12/2026;Padaria São João;1.234,56 D\n"
                "02/12/2026;Salário;5.000,00 C\n"
            ),
            "marker": (
                "Data;Histórico;Valor;D/C\n01/12/2026;Padaria São João;1.234,56;D\n"
                "02/12/2026;Salário;5.000,00;C\n"
            ),
            "preamble": (
                "Banco Inventado\nPeríodo: dezembro\n\nData;Histórico;Valor;Saldo\n"
                "30/11/2026;SALDO ANTERIOR;;100,00\n"
                "01/12/2026 10:30;Padaria São João;-1.234,56;0\n"
                "02/12/2026;Salário;5.000,00;0\n;S A L D O;;0\n"
            ),
        }.items():
            with self.subTest(format=name):
                page = self.send(content)
                self.assertEqual(self.rows(page), expected)
                self.assertEqual(page.context["errors"], [])
        self.assertFalse(Transaction.objects.exists())

    def test_person_maps_unknown_columns(self):
        content = "Quando;O que;Quanto\n01/12/2026;Café;-5,00\n02/12/2026;Pão;-3,00\n"
        page = self.send(content)
        self.assertContains(page, "O que é cada coluna?")
        self.assertContains(page, "Quando (ex.: 01/12/2026)")
        sent = {"action": "columns", "packed": self.packed(page)}
        res = self.client.post(IMPORT, {**sent, "date": "0", "description": "1"})
        self.assertContains(res, "Escolha a coluna do valor")
        chosen = {"date": "0", "description": "1", "amount": "2"}
        page = self.client.post(IMPORT, {**sent, **chosen})
        self.assertEqual([row[1] for row in self.rows(page)], ["Café", "Pão"])
        self.confirm(page)
        self.assertEqual(Transaction.objects.count(), 2)

    def test_lines_with_errors_are_refused_with_the_reason(self):
        page = self.send(
            HEADER + "12/25/2026;Mês primeiro;-1,00\n01/12/2026;Café;abc\n"
            "02/12/2026;Sem valor;\n03/12/2026;Bom;-2,00\n"
        )
        self.assertEqual([line for line, _ in page.context["errors"]], [2, 3, 4])
        self.assertContains(page, "data inválida: 12/25/2026")
        self.assertContains(self.confirm(page), "Gravados: 1")

    def test_files_that_cannot_be_read(self):
        many = HEADER + "01/12/2026;x;-1,00\n" * 501
        for change, text in (
            ({"content": b"PK\x03\x04", "name": "a.csv"}, "não é um CSV"),
            ({"content": HEADER, "name": "a.pdf"}, "Envie um arquivo CSV"),
            ({"content": b""}, "O arquivo está vazio"),
            ({"content": b"x" * (1024 * 1024 + 1)}, "passa de 1 MB"),
            ({"content": many}, "mais de 500 lançamentos"),
            ({"content": HEADER}, "Não há lançamentos"),
            ({"content": "só um texto"}, "Não encontrei no arquivo"),
        ):
            with self.subTest(text=text):
                self.assertContains(self.send(**change), text)


class ConfirmTests(ImportTestCase):
    def test_nothing_is_saved_before_confirming(self):
        page = self.send(HEADER + "01/12/2026;<b>Café</b>;-5,00\n02/12/2026;Pix;9,00\n")
        self.assertContains(page, "&lt;b&gt;Café")
        self.assertNotContains(page, "<b>Café")
        self.assertContains(page, "Entradas R$ 9,00 · Saídas R$ 5,00")
        self.assertFalse(BankStatementImport.objects.exists())
        res = self.confirm(page)
        self.assertContains(res, "Gravados: 2. Não importados: 0. Com erro: 0.")
        self.assertEqual(self.balance(self.checking), 1004)
        self.assertContains(self.client.get(IMPORT), "extrato.csv")

    def test_choices_for_each_line(self):
        res = self.run_import(
            HEADER + "01/12/2026;A;-1,00\n02/12/2026;B;-2,00\n03/12/2026;Guardar;-50,00\n",
            row_0="skip",
            row_2=f"transfer:{self.savings.id}",
        )
        self.assertContains(res, "Gravados: 2. Não importados: 1.")
        self.assertEqual(self.balance(self.checking), 948)
        self.assertEqual(self.balance(self.savings), 50)
        self.assertEqual(Transaction.objects.get(description="Guardar").type, "TRANSFER")

    def test_invalid_choices_save_nothing_and_are_kept(self):
        group = CategoryGroup.objects.create(
            family_id=uuid.uuid4(), name="X", dimension="EXPENSE"
        )
        foreign = Category.objects.create(group=group, name="Alheia")
        alien = self.account(Family.objects.create(name="Outra"), "Alheia", "CHECKING")
        page = self.send(HEADER + "01/12/2026;A;-1,00\n02/12/2026;B;-2,00\n")
        for change, text in (
            ({"expense_category": ""}, "Escolha uma categoria."),
            ({"balance": ""}, "Escolha uma opção."),
            ({"row_1": str(foreign.id)}, "Linha 3: escolha"),
            ({"row_1": str(self.salary.id)}, "Linha 3: escolha"),
            ({"row_1": f"transfer:{alien.id}"}, "Linha 3: escolha"),
            ({"row_1": f"transfer:{self.card.id}"}, "Linha 3: escolha"),
            ({"row_1": "same"}, "mudaram durante a conferência"),
        ):
            with self.subTest(change=change):
                res = self.confirm(page, row_0="skip", **change)
                self.assertContains(res, text)
                self.assertEqual(res.context["listed"][0]["selected"], "skip")
                self.assertFalse(Transaction.objects.exists())
                self.assertFalse(BankStatementImport.objects.exists())

    def test_tampered_expired_or_foreign_preview_is_refused(self):
        page = self.send(HEADER + "01/12/2026;A;-1,00\n")
        packed = self.packed(page)
        self.assertContains(self.confirm(page, packed="x" + packed), "expirou")
        future = signing.time.time() + 2 * 60 * 60 + 5
        with mock.patch("django.core.signing.time.time", return_value=future):
            self.assertContains(self.confirm(page), "expirou")
        other = self.add_member(self.family, "outra", FamilyMember.Role.ADMIN)
        self.client.force_login(other)
        self.assertContains(self.confirm(page), "expirou")
        self.assertFalse(Transaction.objects.exists())

    def test_double_submission_imports_once(self):
        page = self.send(HEADER + "01/12/2026;Guardar;-50,00\n")
        choice = {"row_0": f"transfer:{self.savings.id}"}
        self.confirm(page, **choice)
        self.assertContains(self.confirm(page, **choice), "já foi feita")
        self.assertEqual(Transaction.objects.count(), 1)

    def test_balance_can_be_kept(self):
        self.run_import(HEADER + "01/12/2026;A;-100,00\n", balance="keep")
        self.assertEqual(self.balance(self.checking), 1000)
        self.client.post(f"{IMPORT}{BankStatementImport.objects.get().id}/desfazer/")
        self.assertEqual(self.balance(self.checking), 1000)
        self.assertEqual(self.checking.initial_balance, 1000)

    def test_suggestions_come_from_rules_and_history(self):
        food = Category.objects.create(group=self.category.group, name="Comida")
        ImportRule.objects.create(
            family_id=self.family.id, pattern="padaria", category_id=food.id
        )
        # Regra de despesa não vale para uma entrada.
        self.run_import(HEADER + "01/12/2026;Uber;-9,00\n", row_0=str(food.id))
        page = self.send(
            HEADER + "09/12/2026;PADARIA X;-1,00\n09/12/2026;Uber;-7,00\n"
            "09/12/2026;Padaria devolveu;3,00\n"
        )
        chosen = [item["selected"] for item in page.context["listed"]]
        self.assertEqual(chosen, [str(food.id), str(food.id), ""])


class DuplicateTests(ImportTestCase):
    def test_overlapping_file_and_equal_lines(self):
        coffee = "01/12/2026;Café;-5,00\n"
        self.run_import(HEADER + coffee + coffee)
        self.assertEqual(Transaction.objects.count(), 2)
        Transaction.objects.filter(id=Transaction.objects.first().id).update(
            description="Café da manhã", version=2
        )
        page = self.send(HEADER + coffee * 3 + "02/12/2026;Pão;-3,00\n")
        self.assertEqual(len(page.context["recorded"]), 2)
        self.assertEqual(len(page.context["listed"]), 2)
        self.confirm(page)
        self.assertEqual(Transaction.objects.count(), 4)
        page = self.send(HEADER + coffee * 3)
        self.assertContains(page, "Não há lançamentos novos")

    def test_hand_typed_transaction_is_doubtful_and_then_remembered(self):
        self.buy(self.checking, amount="42,00", description="Mercado")
        line = HEADER + "07/12/2026;COMPRA CARTAO MERCADO;-42,00\n"
        page = self.send(line)
        [item] = page.context["listed"]
        self.assertEqual((item["match"], item["selected"]), ("similar", "same"))
        self.assertContains(page, 'Parece o lançamento "Mercado" de 05/12/2026')
        self.assertContains(self.confirm(page), "Gravados: 0. Não importados: 1.")
        self.assertEqual(len(self.send(line).context["recorded"]), 1)
        self.assertEqual(Transaction.objects.count(), 1)

        # Quatro dias de diferença já é outro lançamento.
        page = self.send(HEADER + "09/12/2026;MERCADO;-42,00\n")
        self.assertEqual(page.context["listed"][0]["match"], "new")

    def test_transfer_is_recognized_in_both_statements(self):
        record_transfer(
            family_id=self.family.id,
            from_account_id=self.checking.id,
            to_account_id=self.savings.id,
            description="Guardar",
            amount=Decimal("50"),
            competence_date=date(2026, 12, 5),
            created_by_member_id=self.member.id,
        )
        out, back = "06/12/2026;PIX ENVIADO;-50,00\n", "06/12/2026;PIX;50,00\n"
        for account, line in ((self.checking, out), (self.savings, back)) * 2:
            page = self.send(HEADER + line, account)
            [item] = page.context["listed"]
            self.assertEqual((item["match"], item["selected"]), ("transfer", "same"))
            self.confirm(page)
        self.assertEqual(Transaction.objects.count(), 1)
        # No sentido contrário não é a mesma transferência.
        page = self.send(HEADER + back, self.checking)
        self.assertEqual(page.context["listed"][0]["match"], "new")

    def test_api_ignores_transfers_and_refuses_cards(self):
        self.run_import(
            HEADER + "05/12/2026;Guardar;-50,00\n", row_0=f"transfer:{self.savings.id}"
        )
        payload = {
            "family_id": str(self.family.id),
            "created_by_member_id": str(self.member.id),
            "fallback_category_id": str(self.category.id),
            "filename": "x.csv",
            "csv_content": "date,description,amount\n2026-12-05,PIX,50.00\n",
        }
        for account, status in ((self.savings, 201), (self.card, 400)):
            res = self.client.post(
                "/api/integrations/import/csv",
                {**payload, "account_id": str(account.id)},
                content_type="application/json",
            )
            self.assertEqual(res.status_code, status, res.content)
        self.assertEqual(Transaction.objects.count(), 1)


class UndoAndAccessTests(ImportTestCase):
    def test_undo_removes_only_what_it_created(self):
        self.buy(self.checking, amount="42,00", description="Mercado")
        self.run_import(
            HEADER + "05/12/2026;MERCADO;-42,00\n06/12/2026;A;-10,00\n"
            "06/12/2026;Guardar;-50,00\n",
            row_2=f"transfer:{self.savings.id}",
        )
        Transaction.objects.filter(description="A").update(version=2)
        url = f"{IMPORT}{BankStatementImport.objects.get().id}/desfazer/"
        self.assertContains(self.client.get(url), "Inclui os que você já editou: 1.")
        self.assertEqual(Transaction.objects.count(), 3)
        self.assertContains(self.client.post(url), "Lançamentos apagados: 2.")
        self.assertEqual(Transaction.objects.get().description, "Mercado")
        self.assertEqual(self.balance(self.checking), 958)
        self.assertEqual(self.balance(self.savings), 0)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_unconfigured_card_and_foreign_accounts_are_refused(self):
        foreign = self.account(Family.objects.create(name="Outra"), "Alheia", "CHECKING")
        for account in (self.account(self.family, "Novo", "CREDIT_CARD"), foreign):
            res = self.send(HEADER + "01/12/2026;A;-1,00\n", account)
            self.assertContains(res, "conta ativa da família")

    def test_viewer_and_other_families(self):
        page = self.send(HEADER + "01/12/2026;A;-1,00\n")
        self.confirm(page)
        record = BankStatementImport.objects.get()
        urls = [f"{IMPORT}{record.id}/", f"{IMPORT}{record.id}/desfazer/"]
        BankStatementImport.objects.update(family_id=uuid.uuid4())
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(urls[1]).status_code, 404)
        BankStatementImport.objects.update(family_id=self.family.id)
        self.assertContains(self.confirm(page, family_id="outra"), "outra aba")

        viewer = self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get(ACCOUNTS), IMPORT)
        for url in (IMPORT, *urls):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(Transaction.objects.count(), 1)

    def test_page_explains_what_is_missing(self):
        Category.objects.update(is_active=False)
        self.assertContains(self.client.get(IMPORT), "escolha primeiro as categorias")
        Account.objects.update(is_active=False)
        self.assertContains(self.client.get(IMPORT), "adicione primeiro uma conta")
