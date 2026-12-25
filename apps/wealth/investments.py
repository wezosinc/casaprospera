"""Investimentos e outros bens: valor em cada data, movimentos e resultado.

Nada aqui movimenta contas nem cria lançamentos: tudo é informado pela pessoa.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.ledger.models import Transaction
from apps.ledger.services import add_months

from .models import Asset, AssetMovement, AssetValue

ZERO = Decimal("0.00")
# Abaixo disto o ganho seria dividido por quase nada, e o percentual enganaria.
MIN_AVERAGE_SHARE = Decimal("0.1")
Kind = AssetMovement.Kind


@dataclass(frozen=True)
class AssetResult:
    """Ganho do começo até o último valor informado."""

    start: date
    end: date
    # Já estava lá quando foi cadastrado, sem depósito informado.
    opening: Decimal
    applied: Decimal
    redeemed: Decimal
    income: Decimal
    gain: Decimal
    percent: Decimal | None


def list_values(asset: Asset) -> list[AssetValue]:
    """Valores do mais antigo ao mais novo.

    Um bem criado sem histórico (pela API) vale o que tem gravado, desde aquele dia.
    """
    values = sorted(asset.values.all(), key=lambda value: value.date)
    if values or asset.movements.all():
        return values
    day = timezone.localtime(asset.updated_at).date()
    return [
        AssetValue(
            asset=asset, date=day, value=asset.current_value, recorded_at=asset.updated_at
        )
    ]


def _comes_after(movement: AssetMovement, value: AssetValue) -> bool:
    """O valor de um dia já inclui os movimentos que estavam registrados nele."""
    return (movement.date, movement.created_at) > (value.date, value.recorded_at)


def get_value_on(asset: Asset, day: date) -> Decimal | None:
    """Último valor informado, mais o que entrou e menos o que saiu depois dele.

    None antes do primeiro registro.
    """
    values = [value for value in list_values(asset) if value.date <= day]
    movements = [item for item in asset.movements.all() if item.date <= day]
    if not values and not movements:
        return None
    total = ZERO
    if values:
        total = values[-1].value
        movements = [item for item in movements if _comes_after(item, values[-1])]
    for item in movements:
        if item.kind == Kind.APPLIED:
            total += item.amount
        elif item.kind == Kind.REDEEMED:
            total -= item.amount
    return max(total, ZERO)


def get_average_return(
    gain: Decimal, flows: list[tuple[date, Decimal]], start: date, end: date
) -> Decimal | None:
    """Percentual do ganho sobre o valor médio aplicado (Dietz modificado).

    `flows` são as entradas (positivas) e saídas (negativas), com o dia. None se não
    passou nenhum dia ou se ficou pouco dinheiro na maior parte do tempo.
    """
    days = (end - start).days
    invested = sum((value for _, value in flows if value > 0), ZERO)
    if days <= 0 or not invested:
        return None
    average = sum((v * (Decimal((end - day).days) / days) for day, v in flows), ZERO)
    if average < invested * MIN_AVERAGE_SHARE:
        return None
    return (gain * 100 / average).quantize(Decimal("0.01"), ROUND_HALF_UP)


def get_result(asset: Asset) -> AssetResult | None:
    """Ganho em reais e percentual pelo valor médio aplicado (Dietz modificado).

    ganho = valor final + resgates + rendimentos recebidos − depósitos − valor inicial
    percentual = ganho ÷ (valor inicial + cada depósito ou saída × parte do tempo
    que ficou, ou deixou de ficar, aplicado)

    None enquanto não há um valor informado depois do começo.
    """
    values = list_values(asset)
    if not values:
        return None
    last = values[-1]
    flows = [item for item in asset.movements.all() if not _comes_after(item, last)]
    if any(item.kind == Kind.APPLIED and not _comes_after(item, values[0]) for item in flows):
        opening, start = ZERO, min(item.date for item in flows)
    else:
        # Sem depósito informado até o primeiro valor: conta a partir dele.
        opening, start = values[0].value, values[0].date
        flows = [item for item in flows if _comes_after(item, values[0])]
    if last.date <= start:
        return None
    totals = dict.fromkeys(Kind.values, ZERO)
    signed = [(start, opening)]
    for item in flows:
        totals[item.kind] += item.amount
        signed.append((item.date, item.amount if item.kind == Kind.APPLIED else -item.amount))
    invested = opening + totals[Kind.APPLIED]
    gain = last.value + totals[Kind.REDEEMED] + totals[Kind.INCOME] - invested
    return AssetResult(
        start=start,
        end=last.date,
        opening=opening,
        applied=totals[Kind.APPLIED],
        redeemed=totals[Kind.REDEEMED],
        income=totals[Kind.INCOME],
        gain=gain,
        percent=get_average_return(gain, signed, start, last.date),
    )


def list_assets(family_id: UUID):
    return (
        Asset.objects.filter(family_id=family_id)
        .prefetch_related("values", "movements")
        .order_by("name", "id")
    )


def _refresh(asset: Asset, today: date) -> None:
    fresh = Asset.objects.prefetch_related("values", "movements").get(id=asset.id)
    asset.current_value = get_value_on(fresh, today) or ZERO
    asset.save(update_fields=["current_value", "updated_at"])


def _lock(asset_id: UUID, family_id: UUID) -> Asset:
    return Asset.objects.select_for_update().get(id=asset_id, family_id=family_id)


def _check_day(day: date, today: date) -> None:
    if day > today:
        raise ValidationError("Use uma data até hoje.")


def _put_value(asset: Asset, day: date, value: Decimal) -> None:
    if value < 0:
        raise ValidationError("O valor não pode ser negativo.")
    if not asset.values.exists() and not asset.movements.exists() and asset.current_value:
        # Guarda o ponto de partida de um bem que ainda não tinha histórico.
        first = timezone.localtime(asset.updated_at).date()
        if first < day:
            AssetValue.objects.create(asset=asset, date=first, value=asset.current_value)
    AssetValue.objects.update_or_create(asset=asset, date=day, defaults={"value": value})


@transaction.atomic
def create_asset(
    asset: Asset,
    *,
    today: date,
    applied: Decimal | None = None,
    applied_on: date | None = None,
    value: Decimal | None = None,
    value_on: date | None = None,
) -> Asset:
    """Cadastra com o primeiro depósito, o valor de um dia, ou os dois."""
    if applied is None and value is None:
        raise ValidationError("Informe quanto aplicou ou quanto vale hoje.")
    applied_on, value_on = applied_on or today, value_on or today
    _check_day(applied_on, today)
    _check_day(value_on, today)
    asset.current_value = ZERO
    try:
        with transaction.atomic():
            asset.save(force_insert=True)
    except IntegrityError as exc:
        raise ValidationError("Este envio já foi feito. Abra a página de novo.") from exc
    if applied is not None:
        AssetMovement.objects.create(
            asset=asset, date=applied_on, kind=Kind.APPLIED, amount=applied
        )
    if value is not None:
        AssetValue.objects.create(asset=asset, date=value_on, value=value)
    _refresh(asset, today)
    return asset


@transaction.atomic
def record_value(
    *, asset_id: UUID, family_id: UUID, day: date, value: Decimal, today: date
) -> Asset:
    """Guarda o valor do dia; informar o mesmo dia outra vez troca o valor."""
    _check_day(day, today)
    asset = _lock(asset_id, family_id)
    _put_value(asset, day, value)
    _refresh(asset, today)
    return asset


def list_movement_options(family_id: UUID, today: date):
    """Lançamentos do último ano que ainda não foram ligados a um investimento."""
    linked = AssetMovement.objects.filter(
        asset__family_id=family_id, transaction_id__isnull=False
    )
    return (
        Transaction.objects.filter(
            family_id=family_id,
            statement__isnull=True,
            competence_date__gte=add_months(today, -12),
            competence_date__lte=today,
        )
        .exclude(id__in=linked.values("transaction_id"))
        .order_by("-competence_date", "-created_at", "id")[:60]
    )


@transaction.atomic
def record_movement(
    *,
    movement_id: UUID,
    asset_id: UUID,
    family_id: UUID,
    kind: str,
    day: date,
    today: date,
    amount: Decimal | None = None,
    transaction_id: UUID | None = None,
    closed: bool = False,
) -> Asset | None:
    """Registra o movimento. None se este formulário já tinha sido enviado."""
    asset = _lock(asset_id, family_id)
    if asset.movements.filter(id=movement_id).exists():
        return None
    _check_day(day, today)
    if closed and kind != Kind.REDEEMED:
        raise ValidationError('"Resgatei tudo" vale só para resgates.')
    if transaction_id:
        linked = Transaction.objects.filter(id=transaction_id, family_id=family_id).first()
        if linked is None:
            raise ValidationError("Lançamento não encontrado nesta família.")
        if AssetMovement.objects.filter(transaction_id=transaction_id).exists():
            raise ValidationError("Este lançamento já foi ligado a um investimento.")
        amount = amount or linked.total_amount
    if not amount:
        raise ValidationError("Informe o valor ou escolha o lançamento.")
    if not asset.values.exists() and not asset.movements.exists():
        _put_value(asset, timezone.localtime(asset.updated_at).date(), asset.current_value)
    try:
        with transaction.atomic():
            AssetMovement.objects.create(
                id=movement_id,
                asset=asset,
                date=day,
                kind=kind,
                amount=amount,
                transaction_id=transaction_id,
            )
    except IntegrityError as exc:
        raise ValidationError("Este envio já foi feito. Abra a página de novo.") from exc
    if closed:
        _put_value(asset, day, ZERO)
    _refresh(asset, today)
    return asset


@transaction.atomic
def delete_record(record: AssetMovement | AssetValue, today: date) -> None:
    """Exclui um movimento ou valor e refaz o valor de hoje."""
    asset = Asset.objects.select_for_update().get(id=record.asset_id)
    if asset.values.count() + asset.movements.count() <= 1:
        raise ValidationError("É o único registro. Para apagar tudo, exclua o cadastro.")
    record.delete()
    _refresh(asset, today)


@dataclass(frozen=True)
class AssetView:
    asset: Asset
    value: Decimal
    result: AssetResult | None
    last_value: AssetValue | None
    # Há movimentos depois do último valor informado: o valor de hoje é uma conta.
    is_estimate: bool

    @property
    def can_redeem_now(self) -> bool:
        return self.asset.can_redeem_on(timezone.localdate())


def describe_asset(asset: Asset, today: date) -> AssetView:
    values = list_values(asset)
    last = values[-1] if values else None
    return AssetView(
        asset=asset,
        value=get_value_on(asset, today) or ZERO,
        result=get_result(asset),
        last_value=last,
        is_estimate=last is not None
        and any(
            _comes_after(item, last) and item.kind != Kind.INCOME
            for item in asset.movements.all()
        ),
    )


@dataclass(frozen=True)
class Share:
    label: str
    value: Decimal
    percent: Decimal


def _divide(pairs) -> list[Share]:
    totals = defaultdict(lambda: ZERO)
    for label, value in pairs:
        totals[label] += value
    whole = sum(totals.values())
    if not whole:
        return []
    return [
        Share(label, value, (value * 100 / whole).quantize(Decimal("0.01"), ROUND_HALF_UP))
        for label, value in sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))
    ]


@dataclass(frozen=True)
class Portfolio:
    open: list[AssetView]
    closed: list[AssetView]
    total: Decimal
    gain: Decimal | None
    by_kind: list[Share]
    by_liquidity: list[Share]


def get_portfolio(family_id: UUID, today: date) -> Portfolio:
    views = [
        describe_asset(asset, today)
        for asset in list_assets(family_id).filter(type=Asset.AssetType.INVESTMENT)
    ]
    current = [view for view in views if view.value]
    gains = [view.result.gain for view in views if view.result]

    def describe_liquidity(asset: Asset) -> str:
        if asset.can_redeem_on(today):
            return "Dá para resgatar rápido"
        return "Só a partir de uma data" if asset.liquidity else "Prazo não informado"

    return Portfolio(
        open=current,
        closed=[view for view in views if not view.value],
        total=sum((view.value for view in current), ZERO),
        gain=sum(gains, ZERO) if gains else None,
        by_kind=_divide((view.asset.kind_label, view.value) for view in current),
        by_liquidity=_divide((describe_liquidity(view.asset), view.value) for view in current),
    )


def get_linked_total(family_id: UUID, *, dream_id: UUID | None = None, goal_ids=()) -> Decimal:
    """Soma dos investimentos ligados. Cada um tem um destino só, e entra uma vez."""
    goal_ids = {goal_id for goal_id in goal_ids if goal_id}
    return sum(
        (
            asset.current_value
            for asset in Asset.objects.filter(family_id=family_id)
            if asset.goal_id in goal_ids or (dream_id and asset.dream_id == dream_id)
        ),
        ZERO,
    )
