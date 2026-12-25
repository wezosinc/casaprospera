"""Resumo do mês: o que entrou, saiu e sobrou, comparado com os meses anteriores."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.db.models import Min, Sum
from django.db.models.functions import TruncMonth

from apps.accounts.models import Account
from apps.ledger.models import Transaction, TransactionEntry
from apps.ledger.money import to_cents
from apps.ledger.services import add_months
from apps.wealth.models import FinancialGoal, Liability

from .services import BudgetVsActualItem, get_budget_vs_actual, get_expenses_by_category

ZERO = Decimal("0.00")
COMPARED_MONTHS = 3
TOP_CHANGES = 5


@dataclass(frozen=True)
class MonthTotals:
    income: Decimal = ZERO
    expense: Decimal = ZERO

    @property
    def left(self) -> Decimal:
        return self.income - self.expense


@dataclass(frozen=True)
class CategoryChange:
    category_id: UUID
    before: Decimal
    now: Decimal

    @property
    def difference(self) -> Decimal:
        return self.now - self.before


@dataclass(frozen=True)
class MonthSummary:
    month: date
    is_complete: bool
    totals: MonthTotals
    # None quando a família ainda não tinha lançamentos.
    previous: MonthTotals | None
    average: MonthTotals | None
    average_months: int
    changes: list[CategoryChange]
    exceeded: list[BudgetVsActualItem]
    is_within_budget: bool
    goals_reached: list[FinancialGoal]
    debts_settled: list[Liability]


def get_totals_by_month(family_id: UUID, first: date, last: date) -> dict[date, MonthTotals]:
    """Receitas e despesas pela data de cada lançamento, pagas ou não.

    Transferências e pagamentos de fatura não contam.
    """
    rows = (
        Transaction.objects.filter(
            family_id=family_id,
            type__in=[Transaction.Type.INCOME, Transaction.Type.EXPENSE],
            competence_date__gte=first,
            competence_date__lt=add_months(last, 1),
        )
        .annotate(month=TruncMonth("competence_date"))
        .values("month", "type")
        .annotate(total=Sum("total_amount"))
        .order_by()
    )
    amounts = {(row["month"], row["type"]): to_cents(row["total"]) for row in rows}
    return {
        month: MonthTotals(
            income=amounts.get((month, Transaction.Type.INCOME), ZERO),
            expense=amounts.get((month, Transaction.Type.EXPENSE), ZERO),
        )
        for month in {month for month, _ in amounts}
    }


def _get_average(totals: list[MonthTotals]) -> MonthTotals | None:
    if not totals:
        return None
    return MonthTotals(
        income=to_cents(sum((t.income for t in totals), ZERO) / len(totals)),
        expense=to_cents(sum((t.expense for t in totals), ZERO) / len(totals)),
    )


def get_past_average(
    family_id: UUID, month: date
) -> tuple[MonthTotals | None, int]:
    """Média dos meses completos antes de `month`, e quantos meses ela usou."""
    past = _get_past_totals(family_id, month.replace(day=1))
    return _get_average(past), len(past)


def _get_past_totals(family_id: UUID, month: date) -> list[MonthTotals]:
    """Até três meses anteriores, do mais novo ao mais antigo."""
    before = [add_months(month, -back) for back in range(1, COMPARED_MONTHS + 1)]
    totals = get_totals_by_month(family_id, before[-1], before[0])
    first = Transaction.objects.filter(
        family_id=family_id, type__in=[Transaction.Type.INCOME, Transaction.Type.EXPENSE]
    ).aggregate(first=Min("competence_date"))["first"]
    # Um mês sem nada, depois do primeiro lançamento, conta como zero.
    return [
        totals.get(m, MonthTotals()) for m in before if first and m >= first.replace(day=1)
    ]


def get_month_summary(family_id: UUID, month: date, today: date) -> MonthSummary:
    month = month.replace(day=1)
    totals = get_totals_by_month(family_id, month, month)
    past = _get_past_totals(family_id, month)
    now, last = (
        get_expenses_by_category(family_id, m) for m in (month, add_months(month, -1))
    )
    changes = [
        CategoryChange(category_id, last.get(category_id, ZERO), now.get(category_id, ZERO))
        for category_id in (now.keys() | last.keys() if past else ())
    ]
    changes = [change for change in changes if change.difference]
    budgets = get_budget_vs_actual(family_id=family_id, reference_month=month)
    exceeded = [item for item in budgets if item.remaining_amount < 0]
    is_complete = month < today.replace(day=1)
    return MonthSummary(
        month=month,
        is_complete=is_complete,
        totals=totals.get(month, MonthTotals()),
        previous=past[0] if past else None,
        average=_get_average(past),
        average_months=len(past),
        changes=sorted(changes, key=lambda c: (-abs(c.difference), str(c.category_id)))[
            :TOP_CHANGES
        ],
        exceeded=sorted(exceeded, key=lambda item: item.remaining_amount),
        is_within_budget=is_complete and bool(budgets) and not exceeded,
        goals_reached=list(
            FinancialGoal.objects.filter(
                family_id=family_id,
                reached_on__gte=month,
                reached_on__lt=add_months(month, 1),
            ).order_by("name")
        ),
        debts_settled=list(
            Liability.objects.filter(
                family_id=family_id, settled_on__gte=month, settled_on__lt=add_months(month, 1)
            ).order_by("name")
        ),
    )


@dataclass(frozen=True)
class MonthDestination:
    """Para onde foi o que sobrou no mês."""

    month: date
    left: Decimal
    saved: Decimal

    @property
    def kept(self) -> Decimal:
        return self.left - self.saved


def get_month_destination(family_id: UUID, month: date) -> MonthDestination:
    """Guardado é o que foi para a poupança por transferência, menos o que voltou."""
    totals = get_totals_by_month(family_id, month, month).get(month, MonthTotals())
    savings = Account.objects.filter(family_id=family_id, type=Account.AccountType.SAVINGS)
    saved = TransactionEntry.objects.filter(
        account_id__in=savings.values("id"),
        transaction__type=Transaction.Type.TRANSFER,
        transaction__competence_date__gte=month,
        transaction__competence_date__lt=add_months(month, 1),
    ).aggregate(total=Sum("amount"))["total"]
    return MonthDestination(month=month, left=totals.left, saved=to_cents(saved))
