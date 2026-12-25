from datetime import date
from decimal import Decimal
from uuid import UUID

from ninja import Router, Schema

from apps.governance.services import require_member, require_writer
from .models import Asset, FinancialGoal, InsurancePolicy, Liability
from .services import get_net_worth_summary, save_goal

router = Router(tags=["Wealth"])


class AssetIn(Schema):
    family_id: UUID
    name: str
    type: str
    current_value: Decimal


class AssetOut(Schema):
    id: UUID
    name: str
    type: str
    current_value: Decimal


class LiabilityIn(Schema):
    family_id: UUID
    name: str
    type: str
    original_amount: Decimal
    outstanding_balance: Decimal
    interest_rate: Decimal = Decimal("0.00")


class LiabilityOut(Schema):
    id: UUID
    name: str
    type: str
    outstanding_balance: Decimal
    interest_rate: Decimal


class GoalIn(Schema):
    family_id: UUID
    name: str
    target_amount: Decimal
    current_amount: Decimal = Decimal("0.00")
    target_date: date | None = None


class GoalOut(Schema):
    id: UUID
    name: str
    target_amount: Decimal
    current_amount: Decimal
    target_date: date | None


class PolicyIn(Schema):
    family_id: UUID
    name: str
    type: str
    coverage_amount: Decimal
    monthly_premium: Decimal
    expiration_date: date | None = None


class PolicyOut(Schema):
    id: UUID
    name: str
    type: str
    coverage_amount: Decimal
    monthly_premium: Decimal


class NetWorthOut(Schema):
    family_id: UUID
    cash_balance: Decimal
    assets_total: Decimal
    total_assets: Decimal
    credit_card_debt: Decimal
    total_liabilities: Decimal
    net_worth: Decimal


@router.post("/assets", response={201: AssetOut})
def create_asset(request, payload: AssetIn):
    require_writer(request.user, payload.family_id)
    return 201, Asset.objects.create(**payload.dict())


@router.post("/liabilities", response={201: LiabilityOut})
def create_liability(request, payload: LiabilityIn):
    require_writer(request.user, payload.family_id)
    return 201, Liability.objects.create(**payload.dict())


@router.post("/goals", response={201: GoalOut})
def create_goal(request, payload: GoalIn):
    require_writer(request.user, payload.family_id)
    return 201, save_goal(FinancialGoal(**payload.dict()))


@router.post("/policies", response={201: PolicyOut})
def create_policy(request, payload: PolicyIn):
    require_writer(request.user, payload.family_id)
    return 201, InsurancePolicy.objects.create(**payload.dict())


@router.get("/net-worth", response=NetWorthOut)
def net_worth(request, family_id: UUID):
    """Visão Patrimonial: patrimônio líquido consolidado."""
    require_member(request.user, family_id)
    return get_net_worth_summary(family_id=family_id)
