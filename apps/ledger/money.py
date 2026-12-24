import re
from decimal import Decimal

from django.core.exceptions import ValidationError

_BRAZILIAN = re.compile(r"[+-]?(\d+|\d{1,3}(\.\d{3})+)(,\d{1,2})?")
_PLAIN = re.compile(r"[+-]?(\d+|\d{1,3}(,\d{3})+)(\.\d{1,2})?")
_AMBIGUOUS = re.compile(r"[+-]?\d{1,3}[.,]\d{3}")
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
