from decimal import Decimal
import uuid

from django.test import TestCase

from apps.catalog.models import Category, CategoryGroup
from apps.integrations.models import ImportRule
from apps.integrations.services import import_csv_statement
from apps.ledger.models import Transaction
from apps.ledger.services import get_settled_entries_sum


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
