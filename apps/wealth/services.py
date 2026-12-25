from dataclasses import dataclass
from datetime import date
from decimal import ROUND_UP, Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db.models import Sum
from django.utils import timezone

from apps.accounts.models import Account
from apps.daily.links import get_balance_on, list_family_entries
from apps.ledger.money import to_cents
from apps.ledger.services import get_settled_entries_sum, get_unsettled_entries_sum
from .models import Asset, FinancialGoal, Liability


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
    accounts = list(Account.objects.filter(family_id=family_id, is_active=True))
    for acc in accounts:
        cash_balance += acc.initial_balance + get_settled_entries_sum(acc.id)
        if acc.type == Account.AccountType.CREDIT_CARD:
            credit_card_debt -= get_unsettled_entries_sum(acc.id)

    assets_total = to_cents(
        Asset.objects.filter(family_id=family_id)
        # O que já está no saldo de uma conta conta por ela.
        .exclude(account_id__isnull=False, account_id__in=[acc.id for acc in accounts])
        .aggregate(total=Sum("current_value"))["total"]
    )

    today = timezone.localdate()
    assets_total += sum(
        get_balance_on(entries, today)
        for entries in list_family_entries(family_id, [acc.id for acc in accounts])
    )

    liabilities_total = to_cents(
        # A dívida que já está nas faturas do cartão conta por elas.
        Liability.objects.filter(family_id=family_id)
        .exclude(tracking=Liability.Tracking.CARD)
        .aggregate(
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


def save_goal(goal: FinancialGoal) -> FinancialGoal:
    """Valida e grava uma meta. O valor guardado é informado, não movimenta contas."""
    if goal.target_amount <= 0:
        raise ValidationError("O valor da meta deve ser maior que zero.")
    if goal.current_amount < 0:
        raise ValidationError("O valor já guardado não pode ser negativo.")
    if goal.current_amount < goal.target_amount:
        goal.reached_on = None
    elif goal.reached_on is None:
        goal.reached_on = timezone.localdate()
    goal.save()
    return goal


@dataclass(frozen=True)
class GoalProgress:
    goal: FinancialGoal
    percent: int
    remaining: Decimal
    is_late: bool
    # Quanto falta por mês até a data; None sem data, vencida ou já alcançada.
    monthly_amount: Decimal | None


def get_goal_progress(goal: FinancialGoal, today: date) -> GoalProgress:
    remaining = max(goal.target_amount - goal.current_amount, Decimal("0.00"))
    is_late = bool(remaining and goal.target_date and goal.target_date < today)
    monthly_amount = None
    if remaining and goal.target_date and not is_late:
        months = (goal.target_date.year - today.year) * 12
        months += goal.target_date.month - today.month
        # Para cima, para a soma dos meses chegar à meta.
        monthly_amount = (remaining / max(months, 1)).quantize(
            Decimal("0.01"), rounding=ROUND_UP
        )
    percent = 100
    if remaining:
        percent = int(goal.current_amount * 100 / goal.target_amount)
    return GoalProgress(goal, percent, remaining, is_late, monthly_amount)
