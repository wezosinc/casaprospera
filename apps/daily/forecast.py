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
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from apps.ledger.services import add_months

from .models import DailyItem

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_MONTHS = 600
MAX_INSTALLMENTS = 120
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
) -> Forecast:
    """Para no primeiro momento em que dá para comprar, ou no limite de meses.

    `extra` é o aporte de cada mês depois do plano. `value` e `gain` são o que já
    existe hoje. `skip_return` deixa de fora o retorno do primeiro mês.
    """
    planned, labels = defaultdict(lambda: ZERO), defaultdict(list)
    for row in rows:
        number = count_months(first, row.date) + 1
        planned[number] += row.amount
        labels[number].append(f"M{row.number}")
    last = max(planned, default=1)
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
class Calculation:
    ways: list[Way]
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


def calculate(item: DailyItem, rows) -> Calculation:
    rate = item.expected_return
    is_monthly = bool(rate) and item.return_period == DailyItem.ReturnPeriod.MONTH
    return Calculation(
        ways=[
            Way(
                code,
                PaysWith(code).label,
                code == item.pays_with,
                forecast_way(item, rows, code, rate=rate),
            )
            for code in PaysWith.values
            # Sem retorno ao mês, continuar aportando não diz quando o lucro chega.
            if is_monthly or code != PaysWith.RESULT_MORE or code == item.pays_with
        ],
        plain=forecast_way(item, rows, PaysWith.ALL, rate=None),
        is_monthly=is_monthly,
    )


@dataclass(frozen=True)
class RealForecast:
    forecast: Forecast
    # Meses a mais (ou a menos) que o plano; None se um dos dois não chega.
    delay: int | None
    late: list[str]

    @property
    def early(self) -> int:
        return -(self.delay or 0)


def forecast_real(
    item: DailyItem, rows, late, plan: Forecast, *, value, gain, skip_return, last_number, today: date
) -> RealForecast:
    """Do saldo de hoje em diante, com os aportes que faltam. Os atrasados não contam."""
    is_monthly = item.return_period == DailyItem.ReturnPeriod.MONTH
    goes_on = item.pays_with == PaysWith.RESULT_MORE
    forecast = run_forecast(
        item.price,
        today.replace(day=1),
        rows,
        only_gain=item.pays_with != PaysWith.ALL,
        monthly=(item.expected_return or ZERO) if is_monthly else ZERO,
        extra=get_extra(item) if goes_on else ZERO,
        value=value,
        gain=gain,
        skip_return=skip_return,
        last_number=last_number,
    )
    delay = None
    if forecast.reached and plan.reached:
        delay = count_months(plan.last.month, forecast.last.month)
    return RealForecast(forecast, delay, [f"M{row.number}" for row in late])
