"""Contas e regras do quadro do dia a dia.

Só soma o que a pessoa lançou: não prevê, não recomenda e não movimenta contas.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from apps.governance.models import FamilyMember
from apps.governance.services import can_write
from apps.ledger.money import format_brl
from apps.wealth.investments import AssetView, describe_asset, get_average_return, list_assets

from .links import get_balance_on
from .models import DailyEntry, DailyInvestment, DailyItem

ZERO = Decimal("0.00")
MAX_AGE = timedelta(days=366 * 50)
Kind = DailyEntry.Kind
READ_ONLY = "Seu papel neste núcleo permite apenas visualização."


# Quem vê e quem altera


def visible_items(user, family_id: UUID):
    """Itens da família e os que são só desta pessoa. Toda leitura passa por aqui."""
    return (
        DailyItem.objects.filter(Q(family_id=family_id) | Q(owner=user))
        .prefetch_related("investments__entries")
        .order_by("created_at", "id")
    )


def can_change(item: DailyItem, user, member: FamilyMember) -> bool:
    if item.is_private:
        return item.owner_id == user.id
    return item.family_id == member.family_id and can_write(member)


def require_change(item: DailyItem, user, member: FamilyMember) -> None:
    if not can_change(item, user, member):
        raise PermissionDenied(READ_ONLY)


def can_hide(item: DailyItem, user) -> bool:
    """Só quem criou pode voltar a deixar o item só para si."""
    return item.is_private or item.created_by_id == user.id


@transaction.atomic
def save_item(item: DailyItem, *, shared: bool, user, member: FamilyMember) -> None:
    if item._state.adding:
        item.created_by, item.owner = user, user
    if shared and item.is_private:
        if not can_write(member):
            raise PermissionDenied(READ_ONLY)
        item.family_id, item.owner = member.family_id, None
        # Um investimento de outra família não vai junto.
        own = list_assets(member.family_id).order_by().values("id")
        item.investments.filter(asset_id__isnull=False).exclude(asset_id__in=own).update(
            asset_id=None
        )
    elif not shared and not item.is_private:
        if not can_hide(item, user):
            raise PermissionDenied("Só quem criou o item pode deixar de mostrá-lo à família.")
        item.family_id, item.owner = None, user
    save_new(item)


def save_new(record) -> None:
    """O id de um registro novo vem do formulário: nunca grava por cima de outro."""
    try:
        with transaction.atomic():
            record.save(force_insert=record._state.adding)
    except IntegrityError as exc:
        raise ValidationError("Este envio já foi feito. Abra a página de novo.") from exc


@transaction.atomic
def save_investment(investment: DailyInvestment) -> None:
    if investment.asset_id:
        if investment.entries.exists():
            raise ValidationError(
                "Este já tem lançamentos aqui. Para usar um investimento da família, "
                "adicione outro."
            )
        others = investment.item.investments.exclude(id=investment.id)
        if others.filter(asset_id=investment.asset_id).exists():
            raise ValidationError("Este investimento da família já está neste item.")
    save_new(investment)


# Contas


def _sort(entries) -> list[DailyEntry]:
    return sorted(entries, key=lambda entry: (entry.date, entry.created_at))


@dataclass(frozen=True)
class Totals:
    applied: Decimal
    withdrawn: Decimal
    gain: Decimal
    loss: Decimal
    fee: Decimal
    # Sobre o valor médio que ficou aplicado, como na página de investimentos.
    percent: Decimal | None

    @property
    def result(self) -> Decimal:
        return self.gain - self.loss - self.fee

    @property
    def value(self) -> Decimal:
        return self.applied - self.withdrawn + self.result


def sum_entries(entries) -> Totals:
    entries = _sort(entries)
    totals = dict.fromkeys(Kind.values, ZERO)
    for entry in entries:
        totals[entry.kind] += entry.amount
    percent = None
    if entries:
        percent = get_average_return(
            totals[Kind.GAIN] - totals[Kind.LOSS] - totals[Kind.FEE],
            [
                (entry.date, entry.signed_amount)
                for entry in entries
                if entry.kind in (Kind.APPLIED, Kind.WITHDRAWN)
            ],
            entries[0].date,
            entries[-1].date,
        )
    return Totals(
        applied=totals[Kind.APPLIED],
        withdrawn=totals[Kind.WITHDRAWN],
        gain=totals[Kind.GAIN],
        loss=totals[Kind.LOSS],
        fee=totals[Kind.FEE],
        percent=percent,
    )


@dataclass(frozen=True)
class InvestmentView:
    investment: DailyInvestment
    totals: Totals
    # Investimento da família ligado, se a pessoa ainda pode vê-lo.
    asset: AssetView | None

    @property
    def value(self) -> Decimal:
        return self.asset.value if self.asset else self.totals.value


@dataclass(frozen=True)
class MonthView:
    month: date
    applied: Decimal
    withdrawn: Decimal
    result: Decimal
    value: Decimal


@dataclass(frozen=True)
class ItemView:
    item: DailyItem
    investments: list[InvestmentView]
    # Só o que foi lançado aqui, sem os investimentos ligados.
    totals: Totals
    entries: list[DailyEntry]
    can_change: bool

    @property
    def value(self) -> Decimal:
        return sum((view.value for view in self.investments), ZERO)

    @property
    def missing(self) -> Decimal:
        return max(self.item.price - self.value, ZERO)

    @property
    def percent(self) -> int:
        return max(min(int(self.value * 100 / self.item.price), 100), 0)

    @property
    def open_investments(self) -> list[DailyInvestment]:
        """Os que recebem lançamentos aqui."""
        return [v.investment for v in self.investments if not v.investment.asset_id]


def describe_items(items, *, user, member: FamilyMember, today: date) -> list[ItemView]:
    items = list(items)
    linked = {i.asset_id for item in items for i in item.investments.all() if i.asset_id}
    # O valor de um investimento só aparece para quem está na família dele.
    assets = {
        asset.id: describe_asset(asset, today)
        for asset in (list_assets(member.family_id).filter(id__in=linked) if linked else ())
    }
    views = []
    for item in items:
        investments, entries = [], []
        for investment in item.investments.all():
            own = list(investment.entries.all())
            for entry in own:
                entry.investment = investment
            entries += own
            investments.append(
                InvestmentView(investment, sum_entries(own), assets.get(investment.asset_id))
            )
        views.append(
            ItemView(
                item=item,
                investments=investments,
                totals=sum_entries(entries),
                entries=_sort(entries)[::-1],
                can_change=can_change(item, user, member),
            )
        )
    return views


def list_months(entries) -> list[MonthView]:
    """Os meses com lançamentos, do mais novo ao mais antigo."""
    by_month = defaultdict(list)
    for entry in entries:
        by_month[entry.date.replace(day=1)].append(entry)
    value, months = ZERO, []
    for month in sorted(by_month):
        totals = sum_entries(by_month[month])
        value += totals.value
        months.append(MonthView(month, totals.applied, totals.withdrawn, totals.result, value))
    return months[::-1]


# Lançamentos


def _lock(investment_id: UUID) -> DailyInvestment:
    investment = DailyInvestment.objects.select_for_update().get(id=investment_id)
    if investment.asset_id:
        raise ValidationError("Este investimento é da família: lance em Investimentos.")
    return investment


def check_day(day: date, today: date) -> None:
    if day > today:
        raise ValidationError("Use uma data até hoje.")
    if day < today - MAX_AGE:
        raise ValidationError("Confira o ano da data.")


def _check_balance(investment: DailyInvestment) -> None:
    """Em nenhum momento pode sair mais do que havia. Perder tudo pode."""
    balance = ZERO
    for entry in _sort(investment.entries.all()):
        before = balance
        balance += entry.signed_amount
        if balance < 0:
            raise ValidationError(
                f"Em {entry.date:%d/%m/%Y} havia {format_brl(before)} em "
                f"{investment.name}, e sairiam {format_brl(entry.amount)}. Confira o valor "
                "e a data, ou lance antes o que colocou ou ganhou."
            )


@transaction.atomic
def save_entry(entry: DailyEntry, today: date) -> bool:
    """Grava um lançamento novo ou alterado. False se o envio é repetido."""
    investment = _lock(entry.investment_id)
    is_new = entry._state.adding
    if is_new and investment.entries.filter(id=entry.id).exists():
        return False
    check_day(entry.date, today)
    if entry.amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    if not is_new:
        # Um valor corrigido à mão deixa de ser a diferença calculada.
        entry.new_value = None
    save_new(entry)
    _check_balance(investment)
    return True


@transaction.atomic
def delete_entry(entry: DailyEntry) -> None:
    investment = _lock(entry.investment_id)
    entry.delete()
    _check_balance(investment)


@transaction.atomic
def delete_investment(investment: DailyInvestment) -> None:
    if investment.entries.filter(is_purchase=True).exists():
        raise ValidationError("Ele foi usado na compra. Antes, desfaça a compra.")
    investment.delete()


def get_difference(investment: DailyInvestment, value: Decimal, day: date) -> Decimal:
    """Quanto o total mudou, sem contar o que foi colocado ou retirado."""
    return value - get_balance_on(investment.entries.all(), day)


@transaction.atomic
def update_value(entry: DailyEntry, *, expected: Decimal, today: date) -> bool:
    """Lança como ganho ou perda a diferença até `entry.new_value`.

    False se a diferença não é mais a que a pessoa viu (`expected`).
    """
    investment = _lock(entry.investment_id)
    if investment.entries.filter(id=entry.id).exists():
        return True
    difference = get_difference(investment, entry.new_value, entry.date)
    if not difference or difference != expected:
        return False
    entry.kind = Kind.GAIN if difference > 0 else Kind.LOSS
    entry.amount = abs(difference)
    return save_entry(entry, today)


# Compra


@transaction.atomic
def buy_item(
    item_id: UUID,
    *,
    day: date,
    used: Decimal,
    linked_value: Decimal,
    today: date,
    transaction_id: UUID | None = None,
) -> bool:
    """Marca como comprado e retira o que foi usado. False se já estava comprado.

    `linked_value` é o que há nos investimentos da família ligados: o que sair de lá
    é só anotado, porque a retirada deles é lançada em Investimentos.
    """
    item = DailyItem.objects.select_for_update().get(id=item_id)
    if item.bought_on:
        return False
    check_day(day, today)
    left = used
    for investment in item.investments.select_for_update().filter(asset_id__isnull=True):
        part = min(left, get_balance_on(investment.entries.all(), day))
        if part > 0:
            DailyEntry.objects.create(
                investment=investment,
                date=day,
                kind=Kind.WITHDRAWN,
                amount=part,
                is_purchase=True,
            )
            _check_balance(investment)
            left -= part
    if left > linked_value:
        raise ValidationError(
            f"Nessa data havia {format_brl(used - left + linked_value)} para usar. "
            "O que pagou com outro dinheiro não entra aqui."
        )
    item.bought_on, item.used_amount, item.transaction_id = day, used, transaction_id
    item.save(update_fields=["bought_on", "used_amount", "transaction_id"])
    return True


@transaction.atomic
def undo_purchase(item_id: UUID) -> None:
    """Volta para o quadro, sem as retiradas que a compra lançou."""
    item = DailyItem.objects.select_for_update().get(id=item_id)
    DailyEntry.objects.filter(investment__item=item, is_purchase=True).delete()
    item.bought_on = item.used_amount = item.transaction_id = None
    item.save(update_fields=["bought_on", "used_amount", "transaction_id"])
