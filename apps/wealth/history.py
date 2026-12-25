"""Patrimônio mês a mês: o que a família tem, menos o que deve, no fim de cada mês."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from django.db.models import Min, Sum
from django.db.models.functions import Coalesce, TruncMonth
from django.utils import timezone

from apps.accounts.models import Account
from apps.daily.links import get_balance_on, list_family_entries
from apps.ledger.models import InstallmentPlan, Transaction, TransactionEntry
from apps.ledger.money import to_cents
from apps.ledger.services import add_months

from .investments import get_value_on, list_assets
from .models import Liability
from .services import get_net_worth_summary

ZERO = Decimal("0.00")


@dataclass(frozen=True)
class NetWorthMonth:
    month: date
    owned: Decimal
    owed: Decimal
    change: Decimal | None

    @property
    def net(self) -> Decimal:
        return self.owned - self.owed


class _Accounts:
    """Saldo das contas ativas: saldo inicial mais o que foi pago até o dia."""

    def __init__(self, accounts):
        self.by_month = defaultdict(lambda: ZERO)
        self.started = {}
        entries = (
            TransactionEntry.objects.filter(
                account_id__in=[account.id for account in accounts],
                transaction__status=Transaction.Status.SETTLED,
            )
            .annotate(
                month=TruncMonth(
                    Coalesce("transaction__cash_date", "transaction__competence_date")
                )
            )
            .values("account_id", "month")
            .annotate(total=Sum("amount"))
            .order_by()
        )
        first = {}
        for row in entries:
            self.by_month[row["month"]] += to_cents(row["total"])
            first[row["account_id"]] = min(
                row["month"], first.get(row["account_id"], row["month"])
            )
        for account in accounts:
            created = timezone.localtime(account.created_at).date().replace(day=1)
            month = min(created, first.get(account.id, created))
            self.by_month[month] += account.initial_balance
            self.started[account.id] = month

    def on(self, month: date) -> Decimal:
        return sum((v for key, v in self.by_month.items() if key <= month), ZERO)


class _Cards:
    """Compras no cartão ainda não pagas em cada dia, contadas desde a compra."""

    def __init__(self, accounts):
        cards = [a.id for a in accounts if a.type == Account.AccountType.CREDIT_CARD]
        bought = dict(
            InstallmentPlan.objects.filter(transactions__entries__account_id__in=cards)
            .annotate(first=Min("transactions__competence_date"))
            .values_list("id", "first")
        )
        self.items = [
            (bought.get(plan, day), paid if status == Transaction.Status.SETTLED else None, amount)
            for plan, day, paid, status, amount in TransactionEntry.objects.filter(
                account_id__in=cards, transaction__statement__isnull=False
            )
            .exclude(transaction__type=Transaction.Type.TRANSFER)
            .values_list(
                "transaction__installment_plan_id",
                "transaction__competence_date",
                "transaction__cash_date",
                "transaction__status",
                "amount",
            )
        ]

    def on(self, day: date) -> Decimal:
        return -sum(
            (
                amount
                for bought, paid, amount in self.items
                if bought <= day and (paid is None or paid > day)
            ),
            ZERO,
        )


def _get_debt_start(debt: Liability) -> date:
    known = [payment.date for payment in debt.payments.all()]
    known += [day for day in (debt.registered_on, debt.balance_date) if day]
    return min(known, default=timezone.localtime(debt.updated_at).date())


def _get_debt_on(debt: Liability, day: date) -> Decimal:
    if day < _get_debt_start(debt):
        return ZERO
    payments = sorted(debt.payments.all(), key=lambda item: (item.date, item.created_at))
    done = [payment for payment in payments if payment.date <= day]
    if len(done) == len(payments):
        return debt.outstanding_balance
    return done[-1].balance_after if done else debt.original_amount


def get_net_worth_history(family_id: UUID, today: date) -> list[NetWorthMonth]:
    """Do primeiro mês com dados até hoje. O último valor é o do resumo atual.

    Bens, investimentos e dívidas entram na data do primeiro registro.
    """
    accounts = list(Account.objects.filter(family_id=family_id, is_active=True))
    active = {account.id for account in accounts}
    assets = [a for a in list_assets(family_id) if a.account_id not in active]
    daily = list_family_entries(family_id, active)
    debts = list(
        Liability.objects.filter(family_id=family_id)
        .exclude(tracking=Liability.Tracking.CARD)
        .prefetch_related("payments")
    )
    cash, cards = _Accounts(accounts), _Cards(accounts)
    starts = [*cash.started.values(), *(_get_debt_start(debt) for debt in debts)]
    for asset in assets:
        dates = [item.date for item in (*asset.values.all(), *asset.movements.all())]
        starts.append(min(dates, default=timezone.localtime(asset.updated_at).date()))
    starts += [entry.date for entries in daily for entry in entries]
    if not starts:
        return []
    this_month = today.replace(day=1)
    month = min(min(starts).replace(day=1), this_month)
    history = []
    while month <= this_month:
        if month == this_month:
            summary = get_net_worth_summary(family_id=family_id)
            owned, owed = summary.total_assets, summary.total_liabilities
        else:
            day = add_months(month, 1) - timedelta(days=1)
            owned = cash.on(month) + sum((get_value_on(a, day) or ZERO for a in assets), ZERO)
            owned += sum((get_balance_on(entries, day) for entries in daily), ZERO)
            owed = cards.on(day) + sum((_get_debt_on(debt, day) for debt in debts), ZERO)
        change = owned - owed - history[-1].net if history else None
        history.append(NetWorthMonth(month, owned, owed, change))
        month = add_months(month, 1)
    return history
