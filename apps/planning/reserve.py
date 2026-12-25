"""Reserva de emergência: uma meta medida em meses de custo de vida."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.wealth.models import FinancialGoal
from apps.wealth.services import save_goal

from .cost import get_cost_of_living

NAME = "Reserva de emergência"
MAX_MONTHS = 60


@dataclass(frozen=True)
class ReserveProgress:
    goal: FinancialGoal
    # Meses de custo de vida já guardados, com uma casa; None sem custo de vida.
    covered: Decimal | None
    missing: Decimal


def get_reserve(family_id: UUID) -> FinancialGoal | None:
    return FinancialGoal.objects.filter(
        family_id=family_id, reserve_months__isnull=False
    ).first()


def apply_cost(goal: FinancialGoal, monthly_cost: Decimal) -> FinancialGoal:
    """Atualiza o valor da reserva com o custo de vida de hoje, sem gravar."""
    if goal.reserve_months and monthly_cost > 0:
        goal.target_amount = monthly_cost * goal.reserve_months
    return goal


def list_goals(family_id: UUID, today: date) -> list[FinancialGoal]:
    """Metas da família, com a reserva calculada pelo custo de vida de hoje."""
    goals = list(FinancialGoal.objects.filter(family_id=family_id).order_by("name", "id"))
    if any(goal.reserve_months for goal in goals):
        monthly_cost = get_cost_of_living(family_id, today).total
        for goal in goals:
            apply_cost(goal, monthly_cost)
    return goals


def get_reserve_progress(goal: FinancialGoal, monthly_cost: Decimal) -> ReserveProgress:
    apply_cost(goal, monthly_cost)
    covered = None
    if monthly_cost > 0:
        # Para baixo, para não prometer um mês que ainda não está completo.
        covered = Decimal(int(goal.current_amount * 10 / monthly_cost)) / 10
    missing = max(goal.target_amount - goal.current_amount, Decimal("0.00"))
    return ReserveProgress(goal, covered, missing)


def save_reserve(
    *,
    family_id: UUID,
    months: int,
    monthly_cost: Decimal,
    current_amount: Decimal | None = None,
    goal_id: UUID | None = None,
) -> FinancialGoal:
    """Cria ou altera a reserva da família; pode aproveitar uma meta que já existe."""
    if not 1 <= months <= MAX_MONTHS:
        raise ValidationError(f"Escolha de 1 a {MAX_MONTHS} meses.")
    goal = get_reserve(family_id)
    if goal is None:
        if monthly_cost <= 0:
            raise ValidationError("A reserva depende do custo de vida, que ainda é zero.")
        if goal_id:
            goal = FinancialGoal.objects.filter(id=goal_id, family_id=family_id).first()
            if goal is None:
                raise ValidationError("Meta não encontrada nesta família.")
        else:
            goal = FinancialGoal(family_id=family_id, name=NAME)
    goal.reserve_months = months
    if current_amount is not None:
        goal.current_amount = current_amount
    apply_cost(goal, monthly_cost)
    try:
        with transaction.atomic():
            return save_goal(goal)
    except IntegrityError as exc:
        raise ValidationError("A família já tem uma reserva. Abra a página de novo.") from exc
