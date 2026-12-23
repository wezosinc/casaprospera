from decimal import Decimal
import uuid

from django.test import TestCase

from apps.accounts.models import Account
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
