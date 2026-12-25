from decimal import Decimal
from uuid import UUID

from ninja import Router, Schema

from apps.governance.services import (
    ensure_members_in_family,
    require_member,
    require_writer,
)
from apps.ledger.services import get_settled_entries_sum
from .models import Account, CreditCardConfig

router = Router(tags=["Accounts"])


class CreditCardConfigIn(Schema):
    closing_day: int
    due_day: int
    limit_amount: Decimal = Decimal("0.00")


class AccountIn(Schema):
    family_id: UUID
    name: str
    type: str
    initial_balance: Decimal = Decimal("0.00")
    owner_member_id: UUID | None = None
    credit_card_config: CreditCardConfigIn | None = None


class AccountOut(Schema):
    id: UUID
    family_id: UUID
    owner_member_id: UUID | None
    name: str
    type: str
    initial_balance: Decimal
    is_active: bool


class AccountCashItemOut(Schema):
    account_id: UUID
    name: str
    type: str
    initial_balance: Decimal
    settled_entries_sum: Decimal
    current_balance: Decimal


class CashOverviewOut(Schema):
    family_id: UUID
    total_balance: Decimal
    accounts: list[AccountCashItemOut]


@router.post("/", response={201: AccountOut})
def create_account(request, payload: AccountIn):
    require_writer(request.user, payload.family_id)
    ensure_members_in_family(payload.family_id, [payload.owner_member_id])
    account = Account.objects.create(
        family_id=payload.family_id,
        owner_member_id=payload.owner_member_id,
        name=payload.name,
        type=payload.type,
        initial_balance=payload.initial_balance,
    )
    if (
        payload.type == Account.AccountType.CREDIT_CARD
        and payload.credit_card_config is not None
    ):
        CreditCardConfig.objects.create(
            account=account,
            closing_day=payload.credit_card_config.closing_day,
            due_day=payload.credit_card_config.due_day,
            limit_amount=payload.credit_card_config.limit_amount,
        )
    return 201, account


@router.get("/", response=list[AccountOut])
def list_accounts(request, family_id: UUID):
    require_member(request.user, family_id)
    return Account.objects.filter(family_id=family_id, is_active=True)


@router.get("/cash-overview", response=CashOverviewOut)
def cash_overview(request, family_id: UUID):
    """Visão de Caixa: saldo atual por conta e saldo consolidado da família."""
    require_member(request.user, family_id)
    accounts = Account.objects.filter(family_id=family_id, is_active=True)
    items = []
    total = Decimal("0.00")

    for acc in accounts:
        moved = get_settled_entries_sum(acc.id)
        current = acc.initial_balance + moved
        total += current
        items.append(
            AccountCashItemOut(
                account_id=acc.id,
                name=acc.name,
                type=acc.type,
                initial_balance=acc.initial_balance,
                settled_entries_sum=moved,
                current_balance=current,
            )
        )

    return CashOverviewOut(
        family_id=family_id,
        total_balance=total,
        accounts=items,
    )
