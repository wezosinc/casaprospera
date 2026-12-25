"""Comparação de caminhos para uma compra, só com as taxas que a pessoa digitou.

Os depósitos entram no fim de cada mês. Impostos e taxas não entram na conta.
Nada aqui sugere taxa, caminho ou investimento.
"""

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal

from .models import WishPath

CENT = Decimal("0.01")


@dataclass(frozen=True)
class Outcome:
    """Como terminaria: quanto haveria para a compra e quanto faltaria."""

    label: str
    value: Decimal
    missing: Decimal
    # O que sobra aplicado, no caminho em que só o rendimento paga.
    capital: Decimal | None = None


@dataclass(frozen=True)
class PathView:
    path: WishPath
    monthly: Decimal
    capital: Decimal
    saving_outcomes: list[Outcome]
    capital_outcomes: list[Outcome]


def _grow(rate: Decimal, months: int) -> Decimal:
    """Quanto 1 real rende, além dele mesmo, nesse tempo."""
    return (1 + rate / 100) ** months - 1


def _sum_deposits(amount: Decimal, rate: Decimal, months: int) -> Decimal:
    if not rate:
        return amount * months
    return amount * _grow(rate, months) / (rate / 100)


def get_simple_monthly(target: Decimal, months: int) -> Decimal:
    return (target / months).quantize(CENT, ROUND_UP)


def compare_path(path: WishPath, target: Decimal, months: int) -> PathView:
    """Quanto guardar por mês, ou ter aplicado, e as três situações de cada um."""
    # Para cima: com um centavo a menos não chegaria ao valor.
    monthly = (target / _sum_deposits(Decimal(1), path.rate, months)).quantize(CENT, ROUND_UP)
    capital = (target / _grow(path.rate, months)).quantize(CENT, ROUND_UP)
    kept = 1 - path.loss_percent / 100

    def outcome(label, value, rest=None):
        value = min(value.quantize(CENT, ROUND_DOWN), target)
        return Outcome(label, value, target - value, rest and rest.quantize(CENT, ROUND_DOWN))

    expected, low, loss = "Como esperado", "Rendendo menos", "Com perda"
    return PathView(
        path=path,
        monthly=monthly,
        capital=capital,
        saving_outcomes=[
            outcome(expected, _sum_deposits(monthly, path.rate, months)),
            outcome(low, _sum_deposits(monthly, path.low_rate, months)),
            outcome(loss, target * kept),
        ],
        capital_outcomes=[
            outcome(expected, capital * _grow(path.rate, months), capital),
            outcome(low, capital * _grow(path.low_rate, months), capital),
            outcome(loss, Decimal(0), capital * kept),
        ],
    )
