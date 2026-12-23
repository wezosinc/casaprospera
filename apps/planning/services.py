from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.db.models import Sum

from apps.ledger.models import Transaction, TransactionSplit
from .models import Budget


@dataclass(frozen=True)
class BudgetVsActualItem:
    category_id: UUID
    planned_amount: Decimal
    actual_amount: Decimal
    remaining_amount: Decimal


def upsert_budget(
    *,
    family_id: UUID,
    reference_month: date,
    category_id: UUID,
    planned_amount: Decimal,
) -> Budget:
    """Cria ou atualiza o orçamento mensal de uma categoria."""
    normalized_month = date(reference_month.year, reference_month.month, 1)
    budget, _ = Budget.objects.update_or_create(
        family_id=family_id,
        reference_month=normalized_month,
        category_id=category_id,
        defaults={"planned_amount": planned_amount},
    )
    return budget


def get_budget_vs_actual(
    *, family_id: UUID, reference_month: date
) -> list[BudgetVsActualItem]:
    """Visão Orçamentária: compara Previsto × Realizado por categoria no mês."""
    normalized_month = date(reference_month.year, reference_month.month, 1)
    budgets = Budget.objects.filter(
        family_id=family_id,
        reference_month=normalized_month,
    )

    actuals_qs = (
        TransactionSplit.objects.filter(
            transaction__family_id=family_id,
            transaction__type=Transaction.Type.EXPENSE,
            transaction__competence_date__year=normalized_month.year,
            transaction__competence_date__month=normalized_month.month,
        )
        .values("category_id")
        .annotate(total=Sum("amount"))
    )
    actuals_map = {row["category_id"]: row["total"] for row in actuals_qs}

    items = []
    for b in budgets:
        actual = actuals_map.get(b.category_id, Decimal("0.00"))
        items.append(
            BudgetVsActualItem(
                category_id=b.category_id,
                planned_amount=b.planned_amount,
                actual_amount=actual,
                remaining_amount=b.planned_amount - actual,
            )
        )
    return items
