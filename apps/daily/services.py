"""Contas e regras da Zona de combate.

Só soma o que a pessoa lançou: não prevê, não recomenda e não movimenta contas.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_UP, Decimal
from functools import cached_property
from uuid import UUID, uuid5

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q

from apps.governance.models import FamilyMember
from apps.governance.services import can_write
from apps.ledger.money import format_brl
from apps.ledger.services import add_months
from apps.wealth.investments import (
    AssetView,
    describe_asset,
    get_average_return,
    list_assets,
)

from .forecast import (
    MAX_INSTALLMENTS,
    ZERO,
    Calculation,
    Forecast,
    PaysWith,
    PlannedRow,
    RealForecast,
    WayOut,
    calculate,
    count_months,
    find_ways_out,
    forecast_real,
    forecast_way,
    get_extra,
    round_cents,
    split_total,
)
from .links import get_balance_on
from .models import DailyEntry, DailyInstallment, DailyInvestment, DailyItem

# Acima disso o número não ajuda ninguém, e nem cabe na conta.
MAX_EXPECTED = Decimal(10) ** 13
NEEDS_MONTHLY = "Para continuar aportando até o lucro pagar, informe o retorno ao mês."
MAX_AGE = timedelta(days=366 * 50)
Kind = DailyEntry.Kind
READ_ONLY = "Seu papel neste núcleo permite apenas visualização."


# Quem vê e quem altera


def visible_items(user, family_id: UUID):
    """Itens da família e os que são só desta pessoa. Toda leitura passa por aqui."""
    return (
        DailyItem.objects.filter(Q(family_id=family_id) | Q(owner=user))
        .select_related("next_item")
        .prefetch_related("installments__entry", "investments__entries__installment")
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
    # Veio de outro objetivo ou foi para outro destino: nem ganho, nem dinheiro novo.
    moved_in: Decimal
    moved_out: Decimal
    # Sobre o valor médio que ficou aplicado, como na página de investimentos.
    percent: Decimal | None

    @property
    def result(self) -> Decimal:
        return self.gain - self.loss - self.fee

    @property
    def value(self) -> Decimal:
        moved = self.moved_in - self.moved_out
        return self.applied - self.withdrawn + moved + self.result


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
                if entry.kind not in (Kind.GAIN, Kind.LOSS, Kind.FEE)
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
        moved_in=totals[Kind.MOVED_IN],
        moved_out=totals[Kind.MOVED_OUT],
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
    moved: Decimal
    value: Decimal


@dataclass(frozen=True)
class InstallmentView:
    installment: DailyInstallment
    entry: DailyEntry | None
    today: date

    @property
    def status(self) -> str:
        if self.entry:
            return "feito"
        return "atrasado" if self.installment.date < self.today else "a fazer"


@dataclass(frozen=True)
class PlanView:
    """O que a pessoa planejou, ao lado do que já fez."""

    item: DailyItem
    installments: list[InstallmentView]
    applied: Decimal

    @property
    def total(self) -> Decimal:
        return sum((view.installment.amount for view in self.installments), ZERO)

    @property
    def rows(self) -> list[PlannedRow]:
        return [
            PlannedRow(
                view.installment.number,
                view.installment.date,
                view.installment.amount,
                is_loose=view.installment.is_extra and not view.entry,
            )
            for view in self.installments
        ]

    @property
    def extra_amount(self) -> Decimal:
        return get_extra(self.item)

    @cached_property
    def calculation(self) -> Calculation:
        return calculate(self.item, self.rows)

    @property
    def done_count(self) -> int:
        return sum(1 for view in self.installments if view.entry)

    @property
    def expected_gain(self) -> Decimal | None:
        """Só aplica o percentual que a pessoa digitou ao que ela planejou.

        Ao mês: cada aporte entra no começo do mês e rende até o fim do mês do
        último, com rendimento sobre rendimento.
        """
        rate = self.item.expected_return
        if rate is None:
            return None
        if self.item.return_period == DailyItem.ReturnPeriod.TOTAL:
            gain = self.total * rate / 100
        else:
            rows = [view.installment for view in self.installments]
            last = max(row.date for row in rows)
            gain = sum(
                (
                    row.amount * ((1 + rate / 100) ** (count_months(row.date, last) + 1) - 1)
                    for row in rows
                ),
                ZERO,
            )
        return round_cents(gain) if gain < MAX_EXPECTED else None


def get_plan(item: DailyItem, totals: Totals, today: date) -> PlanView | None:
    rows = list(item.installments.all())
    if not item.planned_total or not rows:
        return None
    views = [InstallmentView(row, getattr(row, "entry", None), today) for row in rows]
    return PlanView(item, views, totals.applied)


@transaction.atomic
def update_plan(item: DailyItem) -> None:
    """Refaz os aportes que faltam. Os já feitos nunca mudam.

    A soma do que foi planejado é sempre o total; o valor real fica no lançamento.
    """
    list(item.investments.select_for_update())
    rows = list(item.installments.select_related("entry").order_by("number"))
    done = [row for row in rows if hasattr(row, "entry")]
    item.installments.exclude(id__in=[row.id for row in done]).delete()
    if not item.planned_total:
        # Sem plano, os lançamentos continuam como lançamentos comuns.
        item.installments.all().delete()
        return
    base = [row for row in done if not row.is_extra]
    left = item.planned_total - sum((row.amount for row in base), ZERO)
    count = item.planned_count - len(base)
    if item.planned_monthly and left > 0:
        count = count_installments(left, item.planned_monthly)
        item.planned_count = len(base) + count
        item.save(update_fields=["planned_count"])
    if count < 0 or left < 0 or (count > 0) != (left > 0):
        raise ValidationError(
            f"Aportes já feitos: {len(base)}, com "
            f"{format_brl(item.planned_total - left)} planejados. O total e o número de "
            "aportes precisam incluir esses e o que falta."
        )
    if not count:
        return
    if item.planned_count > MAX_INSTALLMENTS:
        raise ValidationError(f"O plano vai até {MAX_INSTALLMENTS} aportes.")
    if left * 100 < count:
        raise ValidationError("Dá menos de um centavo por aporte.")
    used = {row.number for row in done}
    numbers = [n for n in range(1, count + len(done) + 1) if n not in used]
    DailyInstallment.objects.bulk_create(
        DailyInstallment(
            item=item,
            number=number,
            date=add_months(item.planned_from, number - 1),
            amount=amount,
        )
        for number, amount in zip(
            numbers, split_total(left, count, item.planned_monthly), strict=False
        )
    )


def count_installments(total: Decimal, monthly: Decimal) -> int:
    return int((total / monthly).to_integral_value(ROUND_UP))


@transaction.atomic
def update_extras(item: DailyItem) -> None:
    """Os aportes além do plano só existem para quem escolheu continuar aportando."""
    if not item.planned_total:
        return
    rows = list(item.installments.select_related("entry"))
    loose = [row for row in rows if row.is_extra and not hasattr(row, "entry")]
    kept = [row for row in rows if row not in loose]
    wanted, last = 0, max(row.date for row in kept)
    if item.pays_with == PaysWith.RESULT_MORE:
        if not item.expected_return or item.return_period != DailyItem.ReturnPeriod.MONTH:
            raise ValidationError(NEEDS_MONTHLY)
        planned = [PlannedRow(row.number, row.date, row.amount) for row in kept]
        forecast = forecast_way(item, planned, item.pays_with, rate=item.expected_return)
        if not forecast.reached:
            raise ValidationError(
                f"Com esse retorno, o lucro não paga a compra em {MAX_INSTALLMENTS} aportes."
            )
        wanted = max(count_months(last, forecast.last.month), 0)
    if len(loose) == wanted:
        return
    item.installments.filter(id__in=[row.id for row in loose]).delete()
    number, amount = max(row.number for row in kept), get_extra(item)
    DailyInstallment.objects.bulk_create(
        DailyInstallment(
            item=item,
            number=number + step,
            date=add_months(last, step),
            amount=amount,
            is_extra=True,
        )
        for step in range(1, wanted + 1)
    )


@transaction.atomic
def choose_way(item_id: UUID, code: str) -> DailyItem:
    """A pessoa escolhe como vai pagar, e o plano acompanha."""
    item = DailyItem.objects.select_for_update().get(id=item_id)
    if code not in PaysWith.values:
        raise ValidationError("Escolha uma das opções.")
    item.pays_with = code
    item.save(update_fields=["pays_with"])
    update_extras(item)
    return item


@transaction.atomic
def save_installment(row: DailyInstallment, today: date) -> None:
    """Muda a data ou o valor de um aporte que falta. O total do plano acompanha."""
    item = DailyItem.objects.select_for_update().get(id=row.item_id)
    if DailyEntry.objects.filter(installment=row).exists():
        raise ValidationError("Este aporte já foi feito. Altere o lançamento dele.")
    if row.amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    if abs(row.date - today) > MAX_AGE:
        raise ValidationError("Confira o ano da data.")
    row.save()
    rows = item.installments.filter(is_extra=False)
    item.planned_total = sum((r.amount for r in rows), ZERO)
    # Os valores deixam de ser iguais: refazer o plano seria perder o ajuste.
    item.planned_monthly = None
    item.save(update_fields=["planned_total", "planned_monthly"])


@dataclass(frozen=True)
class Outlook:
    """Mês previsto (None se não chega ao preço) e se é a tempo da data desejada."""

    month: date | None
    number: int | None
    fits: bool | None
    # Para explicar a conta quando não chega, e o que mudaria isso.
    forecast: Forecast
    ways_out: list[WayOut]
    is_real: bool


@dataclass(frozen=True)
class ItemView:
    item: DailyItem
    investments: list[InvestmentView]
    # Só o que foi lançado aqui, sem os investimentos ligados.
    totals: Totals
    entries: list[DailyEntry]
    can_change: bool
    plan: PlanView | None
    # Destino no fim, com o nome só se esta pessoa pode ver o outro objetivo.
    next_name: str
    today: date

    @property
    def value(self) -> Decimal:
        return sum((view.value for view in self.investments), ZERO)

    @property
    def own_value(self) -> Decimal:
        """O que pode ser redirecionado aqui, sem os investimentos ligados."""
        return self.totals.value

    @property
    def counted(self) -> Decimal:
        """O que conta para a compra: tudo ou só o ganho, como a pessoa escolheu."""
        if self.item.pays_with == PaysWith.ALL:
            return self.value
        return min(max(self.profit, ZERO), self.value)

    @property
    def profit(self) -> Decimal:
        """O lucro até agora, com o dos investimentos ligados. Pode ser negativo."""
        linked = (v.asset.result.gain for v in self.investments if v.asset and v.asset.result)
        return self.totals.result + sum(linked, ZERO)

    @property
    def loss(self) -> Decimal:
        return max(-self.profit, ZERO)

    @property
    def invested(self) -> Decimal:
        """O dinheiro da própria pessoa que está aqui, sem o lucro."""
        return max(self.value - self.profit, ZERO)

    @cached_property
    def outlook(self) -> Outlook | None:
        """A previsão ao lado da data que a pessoa quer. Sem plano, não há previsão.

        Vale o que já foi lançado; sem lançamentos, vale o plano.
        """
        if not self.plan or self.item.finished_on or not self.missing:
            return None
        chosen = self.plan.calculation.chosen.forecast
        forecast = self.real.forecast if self.real else chosen
        if not forecast.reached:
            ways_out = self.plan.calculation.ways_out
            if self.real:
                ways_out = find_ways_out(
                    self.item, lambda item: self._run_real(item).forecast, can_raise=False
                )
            return Outlook(None, None, None, forecast, ways_out, bool(self.real))
        month, dates = forecast.last.month, [row.date for row in self.plan.rows]
        # Logo depois de um aporte vale o dia dele; senão, o fim do mês.
        day = add_months(month, 1) - timedelta(days=1)
        if forecast.at_start:
            day = max((d for d in dates if d.replace(day=1) == month), default=day)
        return Outlook(
            month,
            count_months(min(dates), month) + 1,
            day <= self.item.wanted_on if self.item.wanted_on else None,
            forecast,
            [],
            bool(self.real),
        )

    @cached_property
    def real(self) -> RealForecast | None:
        """Quando daria para comprar, do que foi lançado até hoje em diante."""
        if not self.plan or not self.entries or not self.missing or self.item.finished_on:
            return None
        return self._run_real(self.item)

    def _run_real(self, item: DailyItem) -> RealForecast:
        """`item` é este ou uma cópia com o plano mudado, para comparar."""
        open_rows = [view for view in self.plan.installments if not view.entry]
        late = [view.installment for view in open_rows if view.status == "atrasado"]
        this_month = self.today.replace(day=1)
        return forecast_real(
            item,
            self.plan.rows,
            [view.installment for view in open_rows if view.installment not in late],
            late,
            self.plan.calculation.chosen.forecast,
            value=self.value,
            gain=self.profit,
            # Quem já lançou o resultado deste mês não o conta duas vezes.
            skip_return=any(
                entry.date >= this_month and entry.kind in (Kind.GAIN, Kind.LOSS)
                for entry in self.entries
            ),
            today=self.today,
        )

    @property
    def missing(self) -> Decimal:
        """Se só o lucro paga, um prejuízo também precisa ser recuperado."""
        if self.item.pays_with != PaysWith.ALL and self.profit < 0:
            return self.item.price - self.profit
        return max(self.item.price - self.counted, ZERO)

    @property
    def percent(self) -> int:
        return max(min(int(self.counted * 100 / self.item.price), 100), 0)

    @property
    def open_investments(self) -> list[DailyInvestment]:
        """Os que recebem lançamentos aqui."""
        return [v.investment for v in self.investments if not v.investment.asset_id]


HIDDEN = "outro objetivo"
REMOVED_GOAL = "um objetivo de conta removida"


def _list_seen_names(items, user, family_id: UUID) -> dict:
    """Nome dos objetivos ligados a estes, só dos que esta pessoa pode ver.

    A chave é o id do objetivo ou, em um redirecionado, (move_id, id do lançamento).
    """
    visible = Q(family_id=family_id) | Q(owner=user)
    nexts = {item.next_item_id for item in items if item.next_item_id}
    names = dict(DailyItem.objects.filter(visible, id__in=nexts).values_list("id", "name"))
    moved = [
        entry
        for item in items
        for investment in item.investments.all()
        for entry in investment.entries.all()
        if entry.move_id
    ]
    if moved:
        others = DailyEntry.objects.filter(
            Q(investment__item__family_id=family_id) | Q(investment__item__owner=user),
            move_id__in={entry.move_id for entry in moved},
        ).values_list("move_id", "kind", "investment__item__name")
        found = {(move_id, kind): name for move_id, kind, name in others}
        for entry in moved:
            other = Kind.MOVED_IN if entry.kind == Kind.MOVED_OUT else Kind.MOVED_OUT
            if name := found.get((entry.move_id, other)):
                names[entry.move_id, entry.id] = name
    return names


def describe_items(items, *, user, member: FamilyMember, today: date) -> list[ItemView]:
    items = list(items)
    linked = {i.asset_id for item in items for i in item.investments.all() if i.asset_id}
    # O valor de um investimento só aparece para quem está na família dele.
    assets = {
        asset.id: describe_asset(asset, today)
        for asset in (list_assets(member.family_id).filter(id__in=linked) if linked else ())
    }
    seen = _list_seen_names(items, user, member.family_id)
    views = []
    for item in items:
        investments, entries = [], []
        for investment in item.investments.all():
            own = list(investment.entries.all())
            for entry in own:
                entry.investment = investment
                entry.move_name = entry.note or seen.get((entry.move_id, entry.id), HIDDEN)
            entries += own
            investments.append(
                InvestmentView(investment, sum_entries(own), assets.get(investment.asset_id))
            )
        totals = sum_entries(entries)
        next_name = item.next_goal
        if item.next_item_id:
            next_name = seen.get(item.next_item_id, HIDDEN)
        views.append(
            ItemView(
                item=item,
                investments=investments,
                totals=totals,
                entries=_sort(entries)[::-1],
                can_change=can_change(item, user, member),
                plan=get_plan(item, totals, today),
                next_name=next_name,
                today=today,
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
        months.append(
            MonthView(
                month,
                totals.applied,
                totals.withdrawn,
                totals.result,
                totals.moved_in - totals.moved_out,
                value,
            )
        )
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
    if entry.kind != Kind.APPLIED:
        entry.installment = None
    if entry.installment and (
        entry.installment.item_id != investment.item_id
        or DailyEntry.objects.filter(installment=entry.installment).exclude(id=entry.id).exists()
    ):
        raise ValidationError("Este aporte já está feito. Escolha outro ou fora do plano.")
    if not is_new:
        # Um valor corrigido à mão deixa de ser a diferença calculada.
        entry.new_value = None
    save_new(entry)
    _check_balance(investment)
    return True


@transaction.atomic
def delete_entry(entry: DailyEntry, *, user, member: FamilyMember) -> None:
    if entry.move_id:
        undo_move(entry.move_id, user=user, member=member)
        return
    investment = _lock(entry.investment_id)
    entry.delete()
    _check_balance(investment)


@transaction.atomic
def delete_investment(investment: DailyInvestment) -> None:
    if investment.entries.filter(is_purchase=True).exists():
        raise ValidationError("Ele foi usado na compra. Antes, desfaça a compra.")
    if investment.entries.filter(move_id__isnull=False).exists():
        raise ValidationError("Ele tem dinheiro redirecionado. Antes, exclua esse lançamento.")
    investment.delete()


@transaction.atomic
def delete_item(item: DailyItem) -> None:
    if DailyEntry.objects.filter(investment__item=item, move_id__isnull=False).exists():
        raise ValidationError(
            "Este objetivo tem dinheiro redirecionado. Antes, exclua esse lançamento."
        )
    item.delete()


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
    item.closed_on = None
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
    item.save(update_fields=["bought_on", "closed_on", "used_amount", "transaction_id"])
    return True


@transaction.atomic
def reopen_item(item_id: UUID) -> None:
    """Desfaz a compra, com as retiradas que ela lançou, ou o encerramento."""
    item = DailyItem.objects.select_for_update().get(id=item_id)
    DailyEntry.objects.filter(investment__item=item, is_purchase=True).delete()
    item.bought_on = item.closed_on = item.used_amount = item.transaction_id = None
    item.save(update_fields=["bought_on", "closed_on", "used_amount", "transaction_id"])


# Terminar e redirecionar


@transaction.atomic
def close_item(item_id: UUID, today: date) -> None:
    """Encerra sem comprar. Repetir não muda a data."""
    DailyItem.objects.filter(id=item_id, bought_on=None, closed_on=None).update(closed_on=today)


def _get_created_id(move_id: UUID, source_id: UUID) -> UUID:
    """O id diz que o investimento nasceu deste redirecionamento, para desfazer."""
    return uuid5(move_id, f"{source_id}:novo")


@transaction.atomic
def move_money(
    move_id: UUID,
    *,
    source: DailyItem,
    target: DailyItem | None,
    name: str = "",
    amount: Decimal,
    day: date,
    today: date,
) -> bool:
    """Leva o que ficou investido para outro objetivo, ou só anota o destino escrito.

    Sai de cada investimento, na ordem, e entra em um de mesmo nome no outro
    objetivo. Não é ganho, perda nem dinheiro novo. False se o envio é repetido.
    O que era só da pessoa entra no da família sem o nome que tinha.
    """
    # Sempre na mesma ordem, para dois redirecionados cruzados não travarem.
    ids = {source.id, target.id} if target else {source.id}
    list(DailyItem.objects.select_for_update().filter(id__in=ids).order_by("id"))
    if DailyEntry.objects.filter(move_id=move_id).exists():
        return False
    if target and source.id == target.id:
        raise ValidationError("Escolha outro objetivo.")
    if amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    check_day(day, today)
    left = amount
    for investment in source.investments.select_for_update().filter(asset_id__isnull=True):
        part = min(left, get_balance_on(investment.entries.all(), day))
        if part <= 0:
            continue
        sides = [(investment, Kind.MOVED_OUT)]
        if target:
            hide = source.is_private and not target.is_private
            title = "Investimento redirecionado" if hide else investment.name
            # Para o patrimônio não mudar, continua dentro da mesma conta.
            same = {"name": title, "asset_id": None, "account_id": investment.account_id}
            place = target.investments.filter(**same).first()
            if place is None:
                place = target.investments.create(
                    id=_get_created_id(move_id, investment.id),
                    place="" if hide else investment.place,
                    **same,
                )
            sides.append((place, Kind.MOVED_IN))
        for where, kind in sides:
            DailyEntry.objects.create(
                id=uuid5(move_id, f"{investment.id}:{kind}"),
                investment=where,
                date=day,
                kind=kind,
                amount=part,
                # O nome do outro objetivo não é guardado: só aparece a quem pode vê-lo.
                note="" if target else name,
                move_id=move_id,
            )
        _check_balance(investment)
        left -= part
    if left > 0:
        raise ValidationError(f"Nessa data havia {format_brl(amount - left)} para redirecionar.")
    return True


@transaction.atomic
def undo_move(move_id: UUID, *, user, member: FamilyMember) -> None:
    """Desfaz os dois lados juntos, se o dinheiro ainda estiver no outro objetivo."""
    touched = list(
        DailyInvestment.objects.select_for_update(of=("self",))
        .filter(id__in=DailyEntry.objects.filter(move_id=move_id).values("investment_id"))
        .select_related("item")
        .order_by("id")
    )
    if not all(can_change(investment.item, user, member) for investment in touched):
        raise ValidationError("Só quem pode alterar os dois objetivos desfaz este lançamento.")
    DailyEntry.objects.filter(move_id=move_id).delete()
    created = {_get_created_id(move_id, investment.id) for investment in touched}
    for investment in touched:
        _check_balance(investment)
        if investment.id in created and not investment.entries.exists():
            investment.delete()


def release_moves(user_id: int) -> None:
    """Prepara a remoção de uma conta: os objetivos só dela vão ser apagados.

    O dinheiro redirecionado entre eles e os da família não é desfeito, porque isso
    mudaria o patrimônio da família. O lado da família fica, dizendo o que houve.
    """
    moves = DailyEntry.objects.filter(
        investment__item__owner_id=user_id, move_id__isnull=False
    )
    DailyEntry.objects.filter(
        move_id__in=list(moves.values_list("move_id", flat=True)),
        investment__item__owner__isnull=True,
        note="",
    ).update(note=REMOVED_GOAL)


def mark_half_moves(move_ids) -> None:
    """Uma família foi apagada: diz o que houve nos lados que ficaram."""
    DailyEntry.objects.filter(move_id__in=list(move_ids), note="").update(note=REMOVED_GOAL)


def is_half_move(entry: DailyEntry) -> bool:
    """O outro lado foi apagado junto com a conta de alguém."""
    return (
        entry.move_id is not None
        and not DailyEntry.objects.filter(move_id=entry.move_id)
        .exclude(kind=entry.kind)
        .exists()
    )
