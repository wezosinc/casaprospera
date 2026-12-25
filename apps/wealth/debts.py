"""Dívidas: quando acabam, quanto custam de juros e o efeito de pagar mais por mês.

As contas são estimativas pela tabela mais comum: a cada mês somam-se os juros
sobre o saldo, arredondados em centavos, e desconta-se a parcela.
"""

from calendar import monthrange
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_UP, Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Max

from apps.accounts.models import Account
from apps.ledger.models import Transaction
from apps.ledger.money import to_cents
from apps.ledger.services import add_months

from .models import DebtPayment, Liability

ZERO = Decimal("0.00")
MAX_MONTHS = 1200
# Saldo que só cresce: para antes de passar do que o cálculo comporta.
MAX_BALANCE = Decimal(10) ** 14
HIGHEST_RATE, SMALLEST_BALANCE = "juros", "saldo"


def get_monthly_rate(debt: Liability) -> Decimal | None:
    """Taxa por mês, como fração; None quando a pessoa não sabe a taxa."""
    rate = debt.interest_rate / 100
    if debt.rate_period == Liability.RatePeriod.YEAR:
        return (1 + rate) ** (Decimal(1) / 12) - 1
    # Dívidas criadas antes do período: a taxa era sempre por mês.
    if debt.rate_period == Liability.RatePeriod.MONTH or rate:
        return rate
    return None


def iterate_payments(balance: Decimal, rate: Decimal, installment: Decimal) -> Iterator[Decimal]:
    """Pagamentos mês a mês até quitar; a última parcela pode ser menor."""
    while 0 < balance < MAX_BALANCE:
        balance += to_cents(balance * rate)
        paid = min(installment, balance)
        balance -= paid
        yield paid


@dataclass(frozen=True)
class DebtOutlook:
    """O que dá para saber de uma dívida com os dados informados."""

    debt: Liability
    monthly_rate: Decimal | None
    first_month: date
    months: int | None = None
    interest: Decimal | None = None
    # Parcela que não cobre os juros do mês: a dívida nunca acaba.
    never_ends: bool = False
    first_interest: Decimal = ZERO
    # Sem a taxa: quantas parcelas faltariam se não houvesse juros.
    at_least: int | None = None
    differs_from_contract: bool = False

    @property
    def end(self) -> date | None:
        return add_months(self.first_month, self.months - 1) if self.months else None


def _get_first_month(debt: Liability, today: date) -> date:
    """Mês da próxima parcela: o atual, se ela ainda vence e não foi paga."""
    this_month = today.replace(day=1)
    last_payment = getattr(debt, "last_payment", None)
    if debt.due_day and not (last_payment and last_payment >= this_month):
        if min(debt.due_day, monthrange(today.year, today.month)[1]) >= today.day:
            return this_month
    return add_months(this_month, 1)


def get_outlook(debt: Liability, today: date) -> DebtOutlook:
    rate = get_monthly_rate(debt)
    balance, installment = debt.outstanding_balance, debt.installment_amount
    remaining = debt.remaining_installments
    data = {"debt": debt, "monthly_rate": rate, "first_month": _get_first_month(debt, today)}
    if not installment or balance <= 0:
        return DebtOutlook(**data)
    if rate is None:
        if remaining is None:
            at_least = int((balance / installment).to_integral_value(rounding=ROUND_UP))
            return DebtOutlook(**data, at_least=at_least)
        interest = installment * remaining - balance
        return DebtOutlook(
            **data,
            months=remaining,
            interest=max(interest, ZERO),
            differs_from_contract=interest < 0,
        )
    first_interest = to_cents(balance * rate)
    if installment <= first_interest:
        return DebtOutlook(**data, never_ends=True, first_interest=first_interest)
    months, paid = 0, ZERO
    for payment in iterate_payments(balance, rate, installment):
        months, paid = months + 1, paid + payment
        if months > MAX_MONTHS:
            return DebtOutlook(**data, never_ends=True, first_interest=first_interest)
    return DebtOutlook(
        **data,
        months=months,
        interest=paid - balance,
        differs_from_contract=remaining is not None and abs(remaining - months) > 1,
    )


def list_installments(debt: Liability, today: date, last: date) -> dict[date, Decimal]:
    """Parcelas de cada mês até `last`, pela estimativa ou pelo número informado."""
    outlook = get_outlook(debt, today)
    if not debt.installment_amount or debt.outstanding_balance <= 0:
        return {}
    if outlook.monthly_rate is None:
        count = outlook.months or outlook.at_least
        payments = iter([debt.installment_amount] * count)
    else:
        payments = iterate_payments(
            debt.outstanding_balance, outlook.monthly_rate, debt.installment_amount
        )
    found, month = {}, outlook.first_month
    while month <= last and (payment := next(payments, None)) is not None:
        found[month] = payment
        month = add_months(month, 1)
    return found


@dataclass(frozen=True)
class PayoffPlan:
    """Resultado de pagar todas as dívidas; `months` é None se alguma não acaba."""

    months: int | None
    interest: Decimal | None
    # (nome, meses até quitar), na ordem em que recebem o valor extra.
    steps: list[tuple[str, int]]


NEVER = PayoffPlan(None, None, [])


def can_simulate(debt: Liability) -> bool:
    return bool(debt.installment_amount) and get_monthly_rate(debt) is not None


def get_current_plan(debts: list[Liability], today: date) -> PayoffPlan:
    """Cada dívida com a sua parcela, sem valor extra."""
    outlooks = [get_outlook(debt, today) for debt in debts]
    if any(outlook.never_ends for outlook in outlooks):
        return NEVER
    return PayoffPlan(
        months=max((o.months for o in outlooks), default=0),
        interest=sum((o.interest for o in outlooks), ZERO),
        steps=[(o.debt.name, o.months) for o in outlooks],
    )


def sort_debts(debts: list[Liability], order: str) -> list[Liability]:
    if order == SMALLEST_BALANCE:
        return sorted(debts, key=lambda d: (d.outstanding_balance, d.name))
    return sorted(
        debts,
        key=lambda d: (-(get_monthly_rate(d) or 0), d.outstanding_balance, d.name),
    )


def simulate_plan(debts: list[Liability], extra: Decimal, order: str) -> PayoffPlan:
    """Paga o mesmo total todo mês: o extra, e a parcela do que já acabou, vão na ordem."""
    debts = sort_debts(debts, order)
    rates = [get_monthly_rate(debt) for debt in debts]
    balances = [debt.outstanding_balance for debt in debts]
    budget = extra + sum((debt.installment_amount for debt in debts), ZERO)
    interest, ends = ZERO, [0] * len(debts)
    for month in range(1, MAX_MONTHS + 1):
        left = budget
        for index, debt in enumerate(debts):
            added = to_cents(balances[index] * rates[index])
            paid = min(debt.installment_amount, balances[index] + added)
            balances[index] += added - paid
            interest += added
            left -= paid
        for index in range(len(debts)):
            paid = min(left, balances[index])
            balances[index] -= paid
            left -= paid
            if not balances[index] and not ends[index]:
                ends[index] = month
        if not any(balances):
            steps = [(debt.name, end) for debt, end in zip(debts, ends, strict=True)]
            return PayoffPlan(month, interest, steps)
        if max(balances) >= MAX_BALANCE:
            break
    return NEVER


def list_debts(family_id: UUID):
    """Dívidas em aberto, com a data do último pagamento registrado."""
    return (
        Liability.objects.filter(
            family_id=family_id, settled_on__isnull=True, outstanding_balance__gt=0
        )
        .annotate(last_payment=Max("payments__date"))
        .order_by("name", "id")
    )


def has_credit_card(family_id: UUID) -> bool:
    return Account.objects.filter(
        family_id=family_id, type=Account.AccountType.CREDIT_CARD, is_active=True
    ).exists()


def save_debt(debt: Liability, today: date) -> Liability:
    """Valida e grava. O saldo é informado, não movimenta contas."""
    if debt.outstanding_balance <= 0:
        raise ValidationError("O saldo deve ser maior que zero.")
    if debt.tracking == Liability.Tracking.CARD and not has_credit_card(debt.family_id):
        raise ValidationError("Não há cartão cadastrado nesta família.")
    before = Liability.objects.filter(id=debt.id).values_list(
        "outstanding_balance", flat=True
    ).first()
    if before is None:
        debt.registered_on = today
    if before != debt.outstanding_balance:
        debt.balance_date = today
    debt.original_amount = max(debt.original_amount or ZERO, debt.outstanding_balance)
    debt.settled_on = None
    debt.save()
    return debt


def estimate_balance(debt: Liability, day: date, amount: Decimal) -> Decimal:
    """Saldo depois do pagamento, com os juros dos dias desde o último saldo."""
    balance = debt.outstanding_balance
    rate = get_monthly_rate(debt)
    if rate and debt.balance_date and day > debt.balance_date:
        months = Decimal((day - debt.balance_date).days) / 30
        balance = to_cents(balance * (1 + rate) ** months)
    return max(balance - amount, ZERO)


def list_payment_options(debt: Liability, today: date):
    """Despesas recentes que ainda não foram ligadas a uma dívida da família."""
    linked = DebtPayment.objects.filter(
        debt__family_id=debt.family_id, transaction_id__isnull=False
    )
    return (
        Transaction.objects.filter(
            family_id=debt.family_id,
            type=Transaction.Type.EXPENSE,
            competence_date__gte=add_months(today, -2),
            competence_date__lte=today,
        )
        .exclude(id__in=linked.values("transaction_id"))
        .order_by("-competence_date", "-created_at", "id")[:40]
    )


@transaction.atomic
def register_payment(
    *,
    payment_id: UUID,
    family_id: UUID,
    debt_id: UUID,
    day: date,
    today: date,
    amount: Decimal | None = None,
    new_balance: Decimal | None = None,
    settled: bool = False,
    transaction_id: UUID | None = None,
) -> Liability | None:
    """Atualiza o saldo. Retorna None se este formulário já tinha sido enviado.

    Nenhum lançamento é criado nem alterado.
    """
    debt = Liability.objects.select_for_update().get(id=debt_id, family_id=family_id)
    if DebtPayment.objects.filter(id=payment_id, debt=debt).exists():
        return None
    if day > today:
        raise ValidationError("Use uma data até hoje.")
    if debt.balance_date and day < debt.balance_date:
        raise ValidationError(
            f"O saldo já é de {debt.balance_date:%d/%m/%Y}. Um pagamento anterior a essa "
            "data já deve estar nele."
        )
    if transaction_id:
        linked = Transaction.objects.filter(
            id=transaction_id, family_id=family_id, type=Transaction.Type.EXPENSE
        ).first()
        if linked is None:
            raise ValidationError("Lançamento não encontrado nesta família.")
        if DebtPayment.objects.filter(transaction_id=transaction_id).exists():
            raise ValidationError("Este lançamento já foi ligado a uma dívida.")
        amount = amount or linked.total_amount
    if amount is None and new_balance is None and not settled:
        raise ValidationError("Informe quanto pagou ou o novo saldo.")
    if settled:
        balance = ZERO
    elif new_balance is not None:
        balance = new_balance
    else:
        balance = estimate_balance(debt, day, amount)
    DebtPayment.objects.create(
        id=payment_id,
        debt=debt,
        date=day,
        amount=amount,
        balance_after=balance,
        transaction_id=transaction_id,
    )
    debt.outstanding_balance, debt.balance_date = balance, day
    # Só um pagamento gasta uma parcela; corrigir o saldo, não.
    if amount and debt.remaining_installments and balance:
        debt.remaining_installments = max(debt.remaining_installments - 1, 1)
    debt.settled_on = None if balance else day
    debt.save()
    return debt
