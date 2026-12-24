from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.db.models import Sum

from apps.accounts.models import Account
from apps.ledger.money import to_cents
from apps.ledger.services import get_settled_entries_sum, get_unsettled_entries_sum
from .models import Asset, Liability


@dataclass(frozen=True)
class NetWorthSummary:
    family_id: UUID
    cash_balance: Decimal
    assets_total: Decimal
    total_assets: Decimal
    credit_card_debt: Decimal
    total_liabilities: Decimal
    net_worth: Decimal


def get_net_worth_summary(*, family_id: UUID) -> NetWorthSummary:
    """Visão Patrimonial: consolida caixa + ativos - passivos (inclui faturas a pagar)."""
    cash_balance = Decimal("0.00")
    credit_card_debt = Decimal("0.00")
    for acc in Account.objects.filter(family_id=family_id, is_active=True):
        cash_balance += acc.initial_balance + get_settled_entries_sum(acc.id)
        if acc.type == Account.AccountType.CREDIT_CARD:
            credit_card_debt -= get_unsettled_entries_sum(acc.id)

    assets_total = to_cents(
        Asset.objects.filter(family_id=family_id).aggregate(
            total=Sum("current_value")
        )["total"]
    )

    liabilities_total = to_cents(
        Liability.objects.filter(family_id=family_id).aggregate(
            total=Sum("outstanding_balance")
        )["total"]
    )

    total_assets = cash_balance + assets_total
    total_liabilities = liabilities_total + credit_card_debt
    return NetWorthSummary(
        family_id=family_id,
        cash_balance=cash_balance,
        assets_total=assets_total,
        total_assets=total_assets,
        credit_card_debt=credit_card_debt,
        total_liabilities=total_liabilities,
        net_worth=total_assets - total_liabilities,
    )
