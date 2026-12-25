"""Contas anuais: quanto separar por mês até o vencimento."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_UP, Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum

from apps.ledger.models import Transaction
from apps.ledger.money import to_cents
from apps.ledger.services import add_months

from .models import AnnualBill, AnnualBillPayment

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class AnnualBillPlan:
    bill: AnnualBill
    missing: Decimal
    months_left: int
    monthly_amount: Decimal
    is_late: bool


def get_next_due(month: int, today: date) -> date:
    """Próxima vez em que esse mês chega, contando o atual."""
    year = today.year + (month < today.month)
    return date(year, month, 1)


def get_plan(bill: AnnualBill, today: date) -> AnnualBillPlan:
    missing = max(bill.amount - bill.saved_amount, ZERO)
    distance = (bill.next_due.year - today.year) * 12 + bill.next_due.month - today.month
    # O mês atual conta e o do vencimento não: o dinheiro já precisa estar pronto.
    months_left = max(distance, 1)
    monthly = (missing / months_left).quantize(Decimal("0.01"), rounding=ROUND_UP)
    return AnnualBillPlan(bill, missing, months_left, monthly, distance < 0)


def get_monthly_share(family_id: UUID) -> Decimal:
    """Um doze avos do total das contas anuais, a parte delas no custo de vida."""
    total = AnnualBill.objects.filter(family_id=family_id).aggregate(total=Sum("amount"))
    return to_cents((total["total"] or ZERO) / 12)


def save_bill(bill: AnnualBill) -> AnnualBill:
    if bill.amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    if bill.saved_amount < 0:
        raise ValidationError("O valor já separado não pode ser negativo.")
    bill.save()
    return bill


def list_payment_options(bill: AnnualBill, today: date):
    """Despesas de perto do vencimento que ainda não pagaram outra conta anual."""
    linked = AnnualBillPayment.objects.filter(bill__family_id=bill.family_id)
    start = min(bill.next_due, today) - timedelta(days=90)
    options = (
        Transaction.objects.filter(
            family_id=bill.family_id,
            type=Transaction.Type.EXPENSE,
            competence_date__gte=start,
        )
        .exclude(id__in=linked.values("transaction_id"))
        .prefetch_related("splits")
        .order_by("-competence_date", "-created_at", "id")
    )
    same_category = {bill.category_id}
    return sorted(
        options[:200],
        key=lambda tx: same_category.isdisjoint(s.category_id for s in tx.splits.all()),
    )[:40]


@transaction.atomic
def pay_bill(
    bill: AnnualBill, *, due: date, transaction_ids: list[UUID], next_amount: Decimal
) -> bool:
    """Marca a conta como paga e prepara a do ano seguinte.

    Retorna False se o vencimento `due` já tinha sido marcado, como em um clique
    repetido. Nenhum lançamento é criado.
    """
    if next_amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    moved = AnnualBill.objects.filter(id=bill.id, next_due=due).update(
        next_due=add_months(due, 12), amount=next_amount, saved_amount=ZERO
    )
    if not moved:
        return False
    own = Transaction.objects.filter(
        family_id=bill.family_id, type=Transaction.Type.EXPENSE, id__in=transaction_ids
    )
    if own.count() != len(set(transaction_ids)):
        raise ValidationError("Lançamento não encontrado nesta família.")
    try:
        with transaction.atomic():
            AnnualBillPayment.objects.bulk_create(
                AnnualBillPayment(bill=bill, due_month=due, transaction_id=tx.id) for tx in own
            )
    except IntegrityError as exc:
        raise ValidationError("Um destes lançamentos já pagou outra conta anual.") from exc
    return True
