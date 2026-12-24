from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db.models import Sum

from apps.catalog.models import Category, CategoryGroup
from apps.ledger.models import Transaction, TransactionSplit
from apps.ledger.money import to_cents
from .models import Budget


@dataclass(frozen=True)
class BudgetVsActualItem:
    budget_id: UUID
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
    if planned_amount <= 0:
        raise ValidationError("O valor do orçamento deve ser maior que zero.")
    if Category.objects.filter(
        id=category_id, group__dimension=CategoryGroup.Dimension.INCOME
    ).exists():
        raise ValidationError("O orçamento é só para categorias de despesa.")
    normalized_month = date(reference_month.year, reference_month.month, 1)
    budget, _ = Budget.objects.update_or_create(
        family_id=family_id,
        reference_month=normalized_month,
        category_id=category_id,
        defaults={"planned_amount": planned_amount},
    )
    return budget


def get_expenses_by_category(family_id: UUID, month: date) -> dict[UUID, Decimal]:
    """Despesas com data no mês, pagas ou não, por categoria.

    No cartão vale a data da compra e, nas parceladas, a data de cada parcela.
    """
    rows = (
        TransactionSplit.objects.filter(
            transaction__family_id=family_id,
            transaction__type=Transaction.Type.EXPENSE,
            transaction__competence_date__year=month.year,
            transaction__competence_date__month=month.month,
        )
        .values("category_id")
        .annotate(total=Sum("amount"))
    )
    return {row["category_id"]: to_cents(row["total"]) for row in rows}


def get_budget_vs_actual(
    *, family_id: UUID, reference_month: date
) -> list[BudgetVsActualItem]:
    """Visão Orçamentária: compara Previsto × Realizado por categoria no mês."""
    normalized_month = date(reference_month.year, reference_month.month, 1)
    budgets = Budget.objects.filter(
        family_id=family_id,
        reference_month=normalized_month,
    )

    actuals_map = get_expenses_by_category(family_id, normalized_month)

    items = []
    for b in budgets:
        actual = actuals_map.get(b.category_id, Decimal("0.00"))
        items.append(
            BudgetVsActualItem(
                budget_id=b.id,
                category_id=b.category_id,
                planned_amount=b.planned_amount,
                actual_amount=actual,
                remaining_amount=b.planned_amount - actual,
            )
        )
    return items


def _missing_from_previous_month(family_id: UUID, reference_month: date):
    """Orçamentos do mês anterior cujas categorias ainda não têm um neste mês."""
    month = reference_month.replace(day=1)
    previous = (month - timedelta(days=1)).replace(day=1)
    family_budgets = Budget.objects.filter(family_id=family_id)
    active = Category.objects.filter(group__family_id=family_id, is_active=True)
    return family_budgets.filter(
        reference_month=previous, category_id__in=active.values("id")
    ).exclude(
        category_id__in=family_budgets.filter(reference_month=month).values(
            "category_id"
        )
    )


def can_copy_budgets(*, family_id: UUID, reference_month: date) -> bool:
    return _missing_from_previous_month(family_id, reference_month).exists()


def copy_previous_budgets(*, family_id: UUID, reference_month: date) -> int:
    """Copia do mês anterior o que falta neste, sem mudar o que já foi definido."""
    copies = [
        Budget(
            family_id=family_id,
            reference_month=reference_month.replace(day=1),
            category_id=budget.category_id,
            planned_amount=budget.planned_amount,
        )
        for budget in _missing_from_previous_month(family_id, reference_month)
    ]
    # Um clique repetido não duplica nem dá erro.
    Budget.objects.bulk_create(copies, ignore_conflicts=True)
    return len(copies)
