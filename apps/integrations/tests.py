from datetime import date
from decimal import Decimal
import uuid

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.catalog.models import Category, CategoryGroup
from apps.integrations.models import ImportRule
from apps.integrations.services import import_csv_statement
from apps.ledger.models import Transaction
from apps.ledger.services import (
    SplitInput,
    get_settled_entries_sum,
    record_income_or_expense,
)


class IntegrationsTests(TestCase):
    def test_import_csv_applies_rules_and_creates_transactions(self):
        family_id = uuid.uuid4()
        member_id = uuid.uuid4()
        account_id = uuid.uuid4()

        grp = CategoryGroup.objects.create(
            family_id=family_id,
            name="Geral",
            dimension=CategoryGroup.Dimension.EXPENSE,
        )
        cat_market = Category.objects.create(group=grp, name="Supermercado")
        cat_other = Category.objects.create(group=grp, name="Outros")

        ImportRule.objects.create(
            family_id=family_id,
            pattern="carrefour",
            category_id=cat_market.id,
        )

        csv_data = (
            "date,description,amount\n"
            "2026-12-01,Salário Empresa,5000.00\n"
            "2026-12-05,Compra Carrefour,-420.50\n"
        )

        imp = import_csv_statement(
            family_id=family_id,
            account_id=account_id,
            created_by_member_id=member_id,
            fallback_category_id=cat_other.id,
            filename="extrato_dez.csv",
            csv_content=csv_data,
        )

        self.assertEqual(imp.rows_count, 2)
        self.assertEqual(
            get_settled_entries_sum(account_id), Decimal("4579.50")
        )
        expense_tx = Transaction.objects.get(description="Compra Carrefour")
        self.assertEqual(expense_tx.splits.first().category_id, cat_market.id)


class CsvDuplicatesTests(TestCase):
    def setUp(self):
        self.family_id = uuid.uuid4()
        self.account_id = uuid.uuid4()
        group = CategoryGroup.objects.create(
            family_id=self.family_id, name="Geral", dimension="EXPENSE"
        )
        self.category = Category.objects.create(group=group, name="Outros")

    def run_import(self, *rows, header="date,description,amount"):
        return import_csv_statement(
            family_id=self.family_id,
            account_id=self.account_id,
            created_by_member_id=uuid.uuid4(),
            fallback_category_id=self.category.id,
            filename="extrato.csv",
            csv_content="\n".join([header, *rows]),
        )

    def test_reimport_skips_existing_but_keeps_equal_rows_of_same_file(self):
        coffee = "2026-12-01,Café,-5.00"
        first = self.run_import(coffee, coffee)
        self.assertEqual((first.rows_count, first.skipped_count), (2, 0))

        again = self.run_import(coffee, coffee)
        self.assertEqual((again.rows_count, again.skipped_count), (0, 2))

        # Extrato mais novo que se sobrepõe ao anterior
        newer = self.run_import(coffee, coffee, coffee, "2026-12-02,Pão,-3.00")
        self.assertEqual((newer.rows_count, newer.skipped_count), (2, 2))
        self.assertEqual(get_settled_entries_sum(self.account_id), Decimal("-18.00"))

    def test_brazilian_amount(self):
        self.run_import('2026-12-01,Aluguel,"-1.234,56"')
        self.assertEqual(
            get_settled_entries_sum(self.account_id), Decimal("-1234.56")
        )

    def test_invalid_file_imports_nothing(self):
        good = "2026-12-01,Café,-5.00"
        with self.assertRaisesMessage(ValidationError, "Linha 3"):
            self.run_import(good, "2026-12-01,x,abc")
        with self.assertRaisesMessage(ValidationError, "data inválida"):
            self.run_import(good, "12/25/2026,x,-1.00")
        with self.assertRaisesMessage(ValidationError, "Não encontrei"):
            self.run_import(good, header="date,description,x")
        self.assertFalse(Transaction.objects.exists())

    def test_edited_rows_are_still_recognized(self):
        coffee, bread = "2026-12-01,Café,-5.00", "2026-12-02,Pão,-3.00"
        self.run_import(coffee)
        # Simula uma edição que deixa o café igual a outra linha do extrato.
        edited = Transaction.objects.get()
        edited.entries.update(amount="-3.00")
        Transaction.objects.update(
            description="Pão", total_amount="3.00", competence_date="2026-12-02"
        )
        again = self.run_import(coffee, bread)
        self.assertEqual((again.rows_count, again.skipped_count), (1, 1))
        again = self.run_import(coffee, bread)
        self.assertEqual((again.rows_count, again.skipped_count), (0, 2))

    def test_manual_transaction_matched_once_stays_linked(self):
        record_income_or_expense(
            family_id=self.family_id,
            tx_type="EXPENSE",
            account_id=self.account_id,
            description="Café",
            total_amount=Decimal("5.00"),
            competence_date=date(2026, 12, 1),
            created_by_member_id=uuid.uuid4(),
            splits=[SplitInput(self.category.id, Decimal("5.00"))],
        )
        coffee = "2026-12-01,Café,-5.00"
        self.assertEqual(self.run_import(coffee).skipped_count, 1)
        Transaction.objects.update(description="Café da manhã")
        self.assertEqual(self.run_import(coffee).rows_count, 0)
