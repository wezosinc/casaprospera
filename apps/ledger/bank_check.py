"""Conferência com o banco: compara o saldo real com o do sistema em um dia."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db.models import DateField, Sum
from django.db.models.functions import Coalesce

from apps.accounts.models import Account
from apps.accounts.services import ensure_cash_accounts

from .models import BalanceCheck, Transaction, TransactionEntry
from .money import to_cents

# Sem conferência anterior, mostra os lançamentos destes últimos dias.
DEFAULT_DAYS = 30
LIST_LIMIT = 40


@dataclass(frozen=True)
class CheckResult:
    check: BalanceCheck
    account: Account
    system_balance: Decimal
    # Partidas da conta que ajudam a achar a diferença.
    same_amount: list[TransactionEntry]
    pending: list[TransactionEntry]
    after: list[TransactionEntry]
    recent: list[TransactionEntry]
    recent_since: date

    @property
    def difference(self) -> Decimal:
        """Positiva quando o banco tem mais dinheiro que o sistema."""
        return self.check.bank_balance - self.system_balance


def save_check(
    *, family_id: UUID, account_id: UUID, day: date, bank_balance: Decimal, member_id: UUID, today: date
) -> BalanceCheck:
    """Guarda o saldo do dia; conferir o mesmo dia outra vez troca o valor."""
    ensure_cash_accounts(family_id, [account_id])
    if day > today:
        raise ValidationError("Use uma data até hoje.")
    check, _ = BalanceCheck.objects.update_or_create(
        account_id=account_id,
        date=day,
        defaults={
            "family_id": family_id,
            "bank_balance": bank_balance,
            "created_by_member_id": member_id,
        },
    )
    return check


def _entries(account_id: UUID):
    return (
        TransactionEntry.objects.filter(account_id=account_id)
        .annotate(
            day=Coalesce(
                "transaction__cash_date",
                "transaction__competence_date",
                output_field=DateField(),
            )
        )
        .select_related("transaction")
        .order_by("-day", "-transaction__created_at", "id")
    )


def get_result(check: BalanceCheck) -> CheckResult:
    """Calcula a diferença com os lançamentos de agora, e não com os do dia da conferência."""
    account = Account.objects.get(id=check.account_id)
    entries = _entries(account.id)
    settled = entries.filter(transaction__status=Transaction.Status.SETTLED)
    until = settled.filter(day__lte=check.date)
    system = account.initial_balance + to_cents(until.aggregate(total=Sum("amount"))["total"])
    difference = check.bank_balance - system
    previous = (
        BalanceCheck.objects.filter(account_id=account.id, date__lt=check.date)
        .order_by("-date")
        .first()
    )
    since = previous.date if previous else check.date - timedelta(days=DEFAULT_DAYS)
    helpful = bool(difference)
    return CheckResult(
        check=check,
        account=account,
        system_balance=system,
        same_amount=list(entries.filter(amount__in=[difference, -difference])[:10])
        if helpful
        else [],
        pending=list(
            entries.exclude(transaction__status=Transaction.Status.SETTLED).filter(
                day__lte=check.date
            )[:LIST_LIMIT]
        )
        if helpful
        else [],
        after=list(settled.filter(day__gt=check.date)[:LIST_LIMIT]) if helpful else [],
        recent=list(until.filter(day__gte=since)[:LIST_LIMIT]) if helpful else [],
        recent_since=since,
    )


def get_last_checks(family_id: UUID) -> dict[UUID, BalanceCheck]:
    """A conferência mais recente de cada conta."""
    checks = BalanceCheck.objects.filter(family_id=family_id).order_by("date")
    return {check.account_id: check for check in checks}
