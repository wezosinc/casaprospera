from datetime import date
from decimal import Decimal
import uuid

from django.test import TestCase

from apps.catalog.models import Category, CategoryGroup
from apps.ledger.models import Transaction
from apps.ledger.services import SplitInput, record_income_or_expense
from apps.planning.services import get_budget_vs_actual, upsert_budget


class PlanningTests(TestCase):
    def test_budget_vs_actual(self):
        family_id = uuid.uuid4()
        member_id = uuid.uuid4()
        account_id = uuid.uuid4()

        grp = CategoryGroup.objects.create(
            family_id=family_id,
            name="Alimentação",
            dimension=CategoryGroup.Dimension.EXPENSE,
        )
        cat = Category.objects.create(group=grp, name="Supermercado")

        upsert_budget(
            family_id=family_id,
            reference_month=date(2026, 12, 15),
            category_id=cat.id,
            planned_amount=Decimal("1000.00"),
        )

        record_income_or_expense(
            family_id=family_id,
            tx_type=Transaction.Type.EXPENSE,
            account_id=account_id,
            description="Compra do mês",
            total_amount=Decimal("350.00"),
            competence_date=date(2026, 12, 10),
            created_by_member_id=member_id,
            splits=[SplitInput(category_id=cat.id, amount=Decimal("350.00"))],
        )

        report = get_budget_vs_actual(
            family_id=family_id,
            reference_month=date(2026, 12, 1),
        )
        self.assertEqual(len(report), 1)
        self.assertEqual(report[0].planned_amount, Decimal("1000.00"))
        self.assertEqual(report[0].actual_amount, Decimal("350.00"))
        self.assertEqual(report[0].remaining_amount, Decimal("650.00"))
