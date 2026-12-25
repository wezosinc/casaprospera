import re
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError

_BRAZILIAN = re.compile(r"[+-]?(\d+|\d{1,3}(\.\d{3})+)(,\d{1,2})?")
_PLAIN = re.compile(r"[+-]?(\d+|\d{1,3}(,\d{3})+)(\.\d{1,2})?")
_AMBIGUOUS = re.compile(r"[+-]?\d{1,3}[.,]\d{3}")
_CENT = Decimal("0.01")
_LIMIT = Decimal(10) ** 13  # DecimalField(max_digits=15, decimal_places=2)


def parse_amount(raw: str) -> Decimal:
    """Converte "1.234,56", "1234,56" ou "1234.56" em Decimal.

    "1.234" é recusado: pode ser mil duzentos e trinta e quatro ou 1,234.
    """
    text = "".join((raw or "").replace("R$", "").split())
    if _AMBIGUOUS.fullmatch(text):
        raise ValidationError(f"Valor ambíguo: {raw}. Informe os centavos, ex.: 1.234,00.")
    if _BRAZILIAN.fullmatch(text):
        amount = Decimal(text.replace(".", "").replace(",", "."))
    elif _PLAIN.fullmatch(text):
        amount = Decimal(text.replace(",", ""))
    else:
        raise ValidationError(f"Valor inválido: {raw}. Use o formato 1.234,56.")
    if abs(amount) >= _LIMIT:
        raise ValidationError("Valor acima do limite permitido.")
    return amount


def to_cents(value: Decimal | None) -> Decimal:
    """Arredonda para centavos; None vale zero.

    No SQLite a soma de decimais passa por ponto flutuante e pode trazer casas a mais.
    """
    return (value or Decimal(0)).quantize(_CENT, rounding=ROUND_HALF_UP)


def format_amount(value: Decimal) -> str:
    """Formata como "1.234,56", o mesmo formato aceito nos formulários."""
    return f"{value:,.2f}".translate(str.maketrans(",.", ".,"))


def format_brl(value: Decimal | None) -> str:
    """Formata como "R$ 1.234,56" ("−R$ 1.234,56" se negativo); None vira "—"."""
    if value is None:
        return "—"
    amount = to_cents(Decimal(value))
    text = format_amount(abs(amount))
    # O sinal de menos (não o hífen) e o espaço fixo evitam quebra de linha no meio.
    return f"{'\u2212' if amount < 0 else ''}R$\u00a0{text}"
