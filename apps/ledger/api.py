from datetime import date
from decimal import Decimal
from uuid import UUID

from django.db.models import Sum
from django.shortcuts import get_object_or_404
from ninja import Router, Schema

from apps.accounts.models import Account
from apps.accounts.services import ensure_accounts_in_family, ensure_cash_accounts
from apps.catalog.services import ensure_categories_in_family
from apps.governance.services import (
    ensure_members_in_family,
    require_author,
    require_member,
)
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.services import (
    SplitInput,
    get_settled_entries_sum,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
    record_income_or_expense,
    record_transfer,
)

router = Router(tags=["Ledger"])


class SplitIn(Schema):
    category_id: UUID
    amount: Decimal
    responsible_member_id: UUID | None = None
    nature: str | None = None
    priority: str | None = None


class TransactionIn(Schema):
    family_id: UUID
    type: str
    account_id: UUID
    description: str
    total_amount: Decimal
    competence_date: date
    created_by_member_id: UUID
    splits: list[SplitIn]
    cash_date: date | None = None
    status: str = Transaction.Status.SETTLED
    payment_method: str = Transaction.PaymentMethod.PIX


class TransactionOut(Schema):
    id: UUID
    type: str
    description: str
    total_amount: Decimal
    competence_date: date
    cash_date: date | None
    status: str


class TransferIn(Schema):
    family_id: UUID
    from_account_id: UUID
    to_account_id: UUID
    description: str
    amount: Decimal
    competence_date: date
    created_by_member_id: UUID
    cash_date: date | None = None


class InstallmentPurchaseIn(Schema):
    family_id: UUID
    card_account_id: UUID
    description: str
    total_amount: Decimal
    total_installments: int
    purchase_date: date
    created_by_member_id: UUID
    splits: list[SplitIn]


class InstallmentPlanOut(Schema):
    id: UUID
    description: str
    total_installments: int
    total_amount: Decimal


class PayStatementIn(Schema):
    family_id: UUID
    from_account_id: UUID
    payment_date: date
    created_by_member_id: UUID


class AccountBalanceOut(Schema):
    account_id: UUID
    settled_entries_sum: Decimal


class CashFlowOut(Schema):
    family_id: UUID
    start_date: date
    end_date: date
    total_income: Decimal
    total_expense: Decimal
    net_flow: Decimal


class CommitmentItemOut(Schema):
    id: UUID
    description: str
    total_amount: Decimal
    competence_date: date
    status: str


class CommitmentsOut(Schema):
    family_id: UUID
    pending_total: Decimal
    items: list[CommitmentItemOut]


@router.post("/transactions", response={201: TransactionOut})
def create_transaction(request, payload: TransactionIn):
    require_author(request.user, payload.family_id, payload.created_by_member_id)
    ensure_accounts_in_family(payload.family_id, [payload.account_id])
    ensure_categories_in_family(payload.family_id, [s.category_id for s in payload.splits])
    ensure_members_in_family(
        payload.family_id, [s.responsible_member_id for s in payload.splits]
    )
    tx = record_income_or_expense(
        family_id=payload.family_id,
        tx_type=payload.type,
        account_id=payload.account_id,
        description=payload.description,
        total_amount=payload.total_amount,
        competence_date=payload.competence_date,
        created_by_member_id=payload.created_by_member_id,
        splits=[
            SplitInput(
                category_id=s.category_id,
                amount=s.amount,
                responsible_member_id=s.responsible_member_id,
                nature=s.nature,
                priority=s.priority,
            )
            for s in payload.splits
        ],
        cash_date=payload.cash_date,
        status=payload.status,
        payment_method=payload.payment_method,
    )
    return 201, tx


@router.post("/transfers", response={201: TransactionOut})
def create_transfer(request, payload: TransferIn):
    require_author(request.user, payload.family_id, payload.created_by_member_id)
    ensure_cash_accounts(
        payload.family_id, [payload.from_account_id, payload.to_account_id]
    )
    tx = record_transfer(
        family_id=payload.family_id,
        from_account_id=payload.from_account_id,
        to_account_id=payload.to_account_id,
        description=payload.description,
        amount=payload.amount,
        competence_date=payload.competence_date,
        created_by_member_id=payload.created_by_member_id,
        cash_date=payload.cash_date,
    )
    return 201, tx


@router.post("/credit-card/installments", response={201: InstallmentPlanOut})
def create_installment_purchase(request, payload: InstallmentPurchaseIn):
    require_author(request.user, payload.family_id, payload.created_by_member_id)
    ensure_accounts_in_family(payload.family_id, [payload.card_account_id])
    ensure_categories_in_family(payload.family_id, [s.category_id for s in payload.splits])
    ensure_members_in_family(
        payload.family_id, [s.responsible_member_id for s in payload.splits]
    )
    plan = record_credit_card_installment_purchase(
        family_id=payload.family_id,
        card_account_id=payload.card_account_id,
        description=payload.description,
        total_amount=payload.total_amount,
        total_installments=payload.total_installments,
        purchase_date=payload.purchase_date,
        created_by_member_id=payload.created_by_member_id,
        splits=[
            SplitInput(
                category_id=s.category_id,
                amount=s.amount,
                responsible_member_id=s.responsible_member_id,
                nature=s.nature,
                priority=s.priority,
            )
            for s in payload.splits
        ],
    )
    return 201, plan


@router.post(
    "/credit-card/statements/{statement_id}/pay",
    response={200: TransactionOut},
)
def pay_statement(request, statement_id: UUID, payload: PayStatementIn):
    require_author(request.user, payload.family_id, payload.created_by_member_id)
    statement = get_object_or_404(CreditCardStatement, id=statement_id)
    ensure_accounts_in_family(
        payload.family_id, [payload.from_account_id, statement.account_id]
    )
    tx = pay_credit_card_statement(
        family_id=payload.family_id,
        statement_id=statement_id,
        from_account_id=payload.from_account_id,
        payment_date=payload.payment_date,
        created_by_member_id=payload.created_by_member_id,
    )
    return 200, tx


@router.get("/accounts/{account_id}/balance", response=AccountBalanceOut)
def get_account_balance(request, account_id: UUID):
    account = get_object_or_404(Account, id=account_id)
    require_member(request.user, account.family_id)
    return AccountBalanceOut(
        account_id=account_id,
        settled_entries_sum=get_settled_entries_sum(account_id),
    )


@router.get("/cash-flow", response=CashFlowOut)
def cash_flow(request, family_id: UUID, start_date: date, end_date: date):
    """Visão de Fluxo Financeiro: receitas, despesas e resultado líquido no período."""
    require_member(request.user, family_id)
    qs = Transaction.objects.filter(
        family_id=family_id,
        status=Transaction.Status.SETTLED,
        cash_date__range=(start_date, end_date),
    )
    income = qs.filter(type=Transaction.Type.INCOME).aggregate(
        total=Sum("total_amount")
    )["total"] or Decimal("0.00")
    expense = qs.filter(type=Transaction.Type.EXPENSE).aggregate(
        total=Sum("total_amount")
    )["total"] or Decimal("0.00")

    return CashFlowOut(
        family_id=family_id,
        start_date=start_date,
        end_date=end_date,
        total_income=income,
        total_expense=expense,
        net_flow=income - expense,
    )


@router.get("/commitments", response=CommitmentsOut)
def commitments(request, family_id: UUID):
    """Visão de Compromissos: despesas futuras pendentes ou previstas."""
    require_member(request.user, family_id)
    qs = Transaction.objects.filter(
        family_id=family_id,
        type=Transaction.Type.EXPENSE,
        status__in=[Transaction.Status.PENDING, Transaction.Status.PLANNED],
    ).order_by("competence_date")

    total = qs.aggregate(total=Sum("total_amount"))["total"] or Decimal("0.00")
    return CommitmentsOut(
        family_id=family_id,
        pending_total=total,
        items=list(qs),
    )
