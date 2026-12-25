from datetime import date
from decimal import Decimal
from uuid import UUID

from ninja import Router, Schema

from apps.catalog.services import ensure_categories_in_family
from apps.governance.services import require_member, require_writer
from .services import get_budget_vs_actual, upsert_budget

router = Router(tags=["Planning"])


class BudgetIn(Schema):
    family_id: UUID
    reference_month: date
    category_id: UUID
    planned_amount: Decimal


class BudgetOut(Schema):
    id: UUID
    family_id: UUID
    reference_month: date
    category_id: UUID
    planned_amount: Decimal


class BudgetVsActualItemOut(Schema):
    category_id: UUID
    planned_amount: Decimal
    actual_amount: Decimal
    remaining_amount: Decimal


@router.post("/budgets", response={201: BudgetOut})
def create_or_update_budget(request, payload: BudgetIn):
    require_writer(request.user, payload.family_id)
    ensure_categories_in_family(payload.family_id, [payload.category_id])
    budget = upsert_budget(
        family_id=payload.family_id,
        reference_month=payload.reference_month,
        category_id=payload.category_id,
        planned_amount=payload.planned_amount,
    )
    return 201, budget


@router.get("/budgets/vs-actual", response=list[BudgetVsActualItemOut])
def budget_vs_actual(request, family_id: UUID, reference_month: date):
    """Visão Orçamentária: Previsto × Realizado no mês."""
    require_member(request.user, family_id)
    return get_budget_vs_actual(
        family_id=family_id,
        reference_month=reference_month,
    )
