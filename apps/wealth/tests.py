from datetime import date
from decimal import Decimal
import uuid

from django.test import TestCase

from apps.accounts.models import Account, CreditCardConfig
from apps.catalog.models import Category, CategoryGroup
from apps.ledger.services import (
    SplitInput,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
)
from apps.wealth.models import Asset, Liability
from apps.wealth.services import get_net_worth_summary


class WealthTests(TestCase):
    def test_net_worth_calculation(self):
        family_id = uuid.uuid4()
        Account.objects.create(
            family_id=family_id,
            name="Conta Corrente",
            type=Account.AccountType.CHECKING,
            initial_balance=Decimal("10000.00"),
        )
        Asset.objects.create(
            family_id=family_id,
            name="Apartamento",
            type=Asset.AssetType.REAL_ESTATE,
            current_value=Decimal("400000.00"),
        )
        Liability.objects.create(
            family_id=family_id,
            name="Financiamento",
            type=Liability.LiabilityType.MORTGAGE,
            original_amount=Decimal("300000.00"),
            outstanding_balance=Decimal("250000.00"),
        )

        summary = get_net_worth_summary(family_id=family_id)
        self.assertEqual(summary.cash_balance, Decimal("10000.00"))
        self.assertEqual(summary.assets_total, Decimal("400000.00"))
        self.assertEqual(summary.total_assets, Decimal("410000.00"))
        self.assertEqual(summary.total_liabilities, Decimal("250000.00"))
        self.assertEqual(summary.net_worth, Decimal("160000.00"))

    def test_unpaid_card_purchase_reduces_net_worth_once(self):
        family_id, member_id = uuid.uuid4(), uuid.uuid4()
        checking = Account.objects.create(
            family_id=family_id, name="Conta", type="CHECKING", initial_balance=1000
        )
        card = Account.objects.create(
            family_id=family_id, name="Cartão", type="CREDIT_CARD"
        )
        CreditCardConfig.objects.create(account=card, closing_day=10, due_day=17)
        group = CategoryGroup.objects.create(
            family_id=family_id, name="G", dimension="EXPENSE"
        )
        category = Category.objects.create(group=group, name="C")
        plan = record_credit_card_installment_purchase(
            family_id=family_id,
            card_account_id=card.id,
            description="Compra",
            total_amount=Decimal("300.00"),
            total_installments=3,
            purchase_date=date(2026, 12, 5),
            created_by_member_id=member_id,
            splits=[SplitInput(category.id, Decimal("300.00"))],
        )
        before = get_net_worth_summary(family_id=family_id)
        self.assertEqual(before.credit_card_debt, Decimal("300.00"))
        self.assertEqual(before.net_worth, Decimal("700.00"))

        pay_credit_card_statement(
            family_id=family_id,
            statement_id=plan.transactions.earliest("competence_date").statement_id,
            from_account_id=checking.id,
            payment_date=date(2026, 12, 17),
            created_by_member_id=member_id,
        )
        after = get_net_worth_summary(family_id=family_id)
        self.assertEqual(after.credit_card_debt, Decimal("200.00"))
        self.assertEqual(after.net_worth, Decimal("700.00"))
