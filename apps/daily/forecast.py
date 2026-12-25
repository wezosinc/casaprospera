"""Em que mês o planejado chega ao preço, só com os números que a pessoa digitou.

O aporte entra no começo do mês. O retorno ao mês entra no fim de cada mês, sobre
tudo o que há, e continua depois do último aporte. O retorno "no total" não vira
taxa mensal: entra só no fim do último aporte.

Arredondamento: a conta segue sem arredondar, e cada valor mostrado ou comparado com
o preço é arredondado para o centavo mais próximo, como em uma calculadora.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, ROUND_UP, Decimal
from urllib.parse import urlencode

from apps.ledger.services import add_months

from .models import DailyItem

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_MONTHS = 600
MAX_INSTALLMENTS = 120
# O que cabe no campo do total.
MAX_TOTAL = Decimal(10) ** 12
PaysWith = DailyItem.PaysWith


def round_cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


def count_months(start: date, end: date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month


def split_total(total: Decimal, count: int, monthly: Decimal | None = None) -> list[Decimal]:
    """Partes iguais, com os centavos no último; ou o valor por mês e o resto no último."""
    part = monthly or (total / count).quantize(CENT, ROUND_DOWN)
    return [part] * (count - 1) + [total - part * (count - 1)]


@dataclass(frozen=True)
class PlannedRow:
    number: int
    date: date
    amount: Decimal
    # Aporte além do plano, que só existe para quem escolheu continuar aportando.
    is_loose: bool = False


@dataclass(frozen=True)
class ForecastMonth:
    number: int
    month: date
    label: str
    applied: Decimal
    after: Decimal
    gain: Decimal
    end: Decimal


@dataclass(frozen=True)
class Forecast:
    months: list[ForecastMonth]
    price: Decimal
    reached: bool
    # Logo depois do aporte, ou no fim do mês, depois do retorno.
    at_start: bool
    # O que conta para o preço nesse momento: tudo ou só o lucro.
    amount: Decimal
    value: Decimal
    applied: Decimal
    before: Decimal

    @property
    def last(self) -> ForecastMonth:
        return self.months[-1]

    @property
    def stays(self) -> Decimal:
        """O que continua investido depois de pagar."""
        return self.value - self.price

    @property
    def missing(self) -> Decimal:
        return self.price - self.amount

    @property
    def missing_before(self) -> Decimal:
        return self.price - self.before


def run_forecast(
    price: Decimal,
    first: date,
    rows,
    *,
    only_gain: bool,
    monthly: Decimal = ZERO,
    total_gain: Decimal = ZERO,
    extra: Decimal = ZERO,
    value: Decimal = ZERO,
    gain: Decimal = ZERO,
    skip_return: bool = False,
    last_number: int = 0,
    until: int = 1,
) -> Forecast:
    """Para no primeiro momento em que dá para comprar, ou no limite de meses.

    `extra` é o aporte de cada mês depois do plano. `value` e `gain` são o que já
    existe hoje. `skip_return` deixa de fora o retorno do primeiro mês. `until` é o
    mês em que o retorno no total entra, se for depois do último aporte que falta.
    """
    planned, labels = defaultdict(lambda: ZERO), defaultdict(list)
    for row in rows:
        number = count_months(first, row.date) + 1
        planned[number] += row.amount
        labels[number].append(f"M{row.number}")
    last = max(until, *planned) if planned else until
    next_label = max((row.number for row in rows), default=last_number)
    extra = extra if monthly else ZERO
    limit = last
    if monthly:
        limit = max(MAX_INSTALLMENTS if extra else MAX_MONTHS, last)
    # O que não é lucro: o que já havia e cada aporte novo.
    base, applied = round_cents(value) - gain, ZERO

    def get_amount():
        return round_cents(value) - (base if only_gain else ZERO)

    months, moment, before, amount = [], None, ZERO, get_amount()
    for number in range(1, limit + 1):
        put, label = planned.get(number, ZERO), " e ".join(labels.get(number, ()))
        if number > last and extra:
            next_label += 1
            put, label = extra, f"M{next_label}"
        value, base, applied = value + put, base + put, applied + put
        before, amount = amount, get_amount()
        after = round_cents(value)
        if amount >= price:
            moment = (True, amount, after)
        if not (skip_return and number == 1):
            value += value * monthly / 100
        if number == last:
            value += total_gain
        end = round_cents(value)
        if moment is None:
            before, amount = amount, get_amount()
            if amount >= price:
                moment = (False, amount, end)
        months.append(
            ForecastMonth(
                number, add_months(first, number - 1), label, put, after, end - after, end
            )
        )
        if moment or (number >= last and not extra and value <= 0):
            break
    at_start, amount, value = moment or (False, amount, round_cents(value))
    return Forecast(months, price, moment is not None, at_start, amount, value, applied, before)


@dataclass(frozen=True)
class Way:
    """Uma das formas de pagar a compra, para a pessoa comparar."""

    code: str
    label: str
    is_chosen: bool
    forecast: Forecast


@dataclass(frozen=True)
class WayOut:
    """Uma mudança no plano que chega ao preço, já calculada com os números da pessoa."""

    code: str
    changes: dict
    forecast: Forecast

    @property
    def query(self) -> str:
        """Abre o formulário com a mudança preenchida, sem gravar."""
        return urlencode(
            {k: str(v).replace(".", ",") if k == "planned_total" else v for k, v in self.changes.items()}
        )


@dataclass(frozen=True)
class Calculation:
    ways: list[Way]
    # Só quando o plano não chega ao preço.
    ways_out: list[WayOut]
    # Para comparar: só guardando, sem retorno.
    plain: Forecast
    is_monthly: bool

    @property
    def chosen(self) -> Way:
        return next(way for way in self.ways if way.is_chosen)


def get_extra(item: DailyItem) -> Decimal:
    """Quanto vai por mês para quem continua aportando depois do plano."""
    return split_total(item.planned_total, item.planned_count, item.planned_monthly)[0]


def forecast_way(item: DailyItem, rows, code: str, *, rate: Decimal | None) -> Forecast:
    """`rate` é o retorno digitado; sem ele, conta só os aportes."""
    goes_on = code == PaysWith.RESULT_MORE
    rows = [row for row in rows if goes_on or not row.is_loose]
    rate = rate or ZERO
    is_monthly = item.return_period == DailyItem.ReturnPeriod.MONTH
    total = sum((row.amount for row in rows), ZERO)
    return run_forecast(
        item.price,
        min(row.date for row in rows).replace(day=1),
        rows,
        only_gain=code != PaysWith.ALL,
        monthly=rate if is_monthly else ZERO,
        total_gain=ZERO if is_monthly else round_cents(total * rate / 100),
        extra=get_extra(item) if goes_on else ZERO,
    )


PLAN_FIELDS = (
    "price", "planned_total", "planned_monthly", "planned_count", "planned_from",
    "expected_return", "return_period", "pays_with",
)  # fmt: skip


def find_ways_out(item: DailyItem, run, *, can_raise: bool) -> list[WayOut]:
    """Mudanças que, sozinhas, fazem o plano chegar ao preço.

    Usa só o que a pessoa digitou: nunca sugere um retorno. `run` refaz a conta com
    o plano mudado. A data desejada não entra, porque não muda a conta.
    """
    is_monthly = item.return_period == DailyItem.ReturnPeriod.MONTH
    options = []
    if item.expected_return and not is_monthly:
        options.append(("MONTH", {"return_period": DailyItem.ReturnPeriod.MONTH.value}))
    if item.pays_with != PaysWith.ALL:
        options.append(("ALL", {"pays_with": PaysWith.ALL.value}))
    if item.expected_return and is_monthly and item.pays_with == PaysWith.RESULT:
        options.append(("MORE", {"pays_with": PaysWith.RESULT_MORE.value}))
    if can_raise and (total := _get_needed_total(item)):
        options.append(("TOTAL", {"planned_total": total}))
    found = []
    for code, changes in options:
        values = {name: getattr(item, name) for name in PLAN_FIELDS}
        forecast = run(DailyItem(**{**values, **changes}))
        if forecast.reached:
            found.append(WayOut(code, changes, forecast))
    return found


def _get_needed_total(item: DailyItem) -> Decimal | None:
    """Quanto investir para chegar ao preço no fim do plano, com o mesmo retorno no total."""
    rate = item.expected_return or ZERO
    if rate and item.return_period == DailyItem.ReturnPeriod.MONTH:
        return None
    part = rate / 100 + (1 if item.pays_with == PaysWith.ALL else 0)
    if not part:
        return None
    total = (item.price / part).quantize(CENT, ROUND_UP)
    if total <= item.planned_total or total > MAX_TOTAL:
        return None
    return total


def list_planned_rows(item: DailyItem) -> list[PlannedRow]:
    """Os aportes como o plano digitado os cria, um por mês."""
    count = item.planned_count
    if item.planned_monthly:
        count = -int(-item.planned_total // item.planned_monthly)
    amounts = split_total(item.planned_total, count, item.planned_monthly)
    return [
        PlannedRow(number, add_months(item.planned_from, number - 1), amount)
        for number, amount in enumerate(amounts, start=1)
    ]


def _find_plan_ways_out(item: DailyItem, rows) -> list[WayOut]:
    def run(changed):
        its_rows = rows
        if changed.planned_total != item.planned_total:
            its_rows = list_planned_rows(changed)
        return forecast_way(changed, its_rows, changed.pays_with, rate=changed.expected_return)

    monthly = item.planned_monthly
    needed = _get_needed_total(item)
    fits = not (monthly and needed) or needed <= monthly * MAX_INSTALLMENTS
    return find_ways_out(item, run, can_raise=fits)


def calculate(item: DailyItem, rows) -> Calculation:
    rate = item.expected_return
    is_monthly = bool(rate) and item.return_period == DailyItem.ReturnPeriod.MONTH
    ways = [
        Way(
            code,
            PaysWith(code).label,
            code == item.pays_with,
            forecast_way(item, rows, code, rate=rate),
        )
        for code in PaysWith.values
        # Sem retorno ao mês, continuar aportando não diz quando o lucro chega.
        if is_monthly or code != PaysWith.RESULT_MORE or code == item.pays_with
    ]
    is_reached = next(way for way in ways if way.is_chosen).forecast.reached
    return Calculation(
        ways=ways,
        ways_out=[] if is_reached else _find_plan_ways_out(item, rows),
        plain=forecast_way(item, rows, PaysWith.ALL, rate=None),
        is_monthly=is_monthly,
    )


@dataclass(frozen=True)
class RealForecast:
    forecast: Forecast
    # Meses a mais (ou a menos) que o plano; None se um dos dois não chega.
    delay: int | None
    late: list[str]
    # Retorno no total que ainda não foi lançado.
    coming_gain: Decimal

    @property
    def early(self) -> int:
        return -(self.delay or 0)


def forecast_real(
    item: DailyItem, plan_rows, open_rows, late, plan: Forecast,
    *, value, gain, skip_return, today: date,
) -> RealForecast:  # fmt: skip
    """Do saldo de hoje em diante, com os aportes que faltam. Os atrasados não contam.

    O retorno no total é o do plano menos o lucro já lançado, no fim do mês do último
    aporte. Depois desse mês, só vale o que foi lançado.
    """
    is_monthly = item.return_period == DailyItem.ReturnPeriod.MONTH
    until = count_months(today, max(row.date for row in plan_rows)) + 1
    coming = ZERO
    if not is_monthly and until >= 1:
        total = sum((row.amount for row in plan_rows), ZERO) - sum(
            (row.amount for row in late), ZERO
        )
        expected = round_cents(total * (item.expected_return or ZERO) / 100)
        coming = max(expected - max(gain, ZERO), ZERO)
    goes_on = item.pays_with == PaysWith.RESULT_MORE
    forecast = run_forecast(
        item.price,
        today.replace(day=1),
        open_rows,
        only_gain=item.pays_with != PaysWith.ALL,
        monthly=(item.expected_return or ZERO) if is_monthly else ZERO,
        total_gain=coming,
        until=until if coming else 1,
        extra=get_extra(item) if goes_on else ZERO,
        value=value,
        gain=gain,
        skip_return=skip_return,
        last_number=max(row.number for row in plan_rows),
    )
    delay = None
    if forecast.reached and plan.reached:
        delay = count_months(plan.last.month, forecast.last.month)
    return RealForecast(forecast, delay, [f"M{row.number}" for row in late], coming)
