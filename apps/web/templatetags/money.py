from django import template

from apps.ledger.money import format_brl

register = template.Library()
register.filter("brl", format_brl)


@register.filter
def comma(value) -> str:
    """Número com vírgula, sem casas à toa: 1,5 ou 3."""
    text = f"{value:.1f}"
    return text.removesuffix(".0").replace(".", ",")


@register.filter
def get(mapping, key):
    """Valor de um dicionário por uma chave que está em outra variável."""
    return mapping.get(key)


@register.filter
def signed_brl(value) -> str:
    """Valor com o sinal sempre à mostra, para diferenças."""
    return f"+{format_brl(value)}" if value > 0 else format_brl(value)


@register.filter
def abs_brl(value) -> str:
    return format_brl(abs(value))


@register.filter
def rate(value) -> str:
    """Taxa em fração como porcentagem: 0,0199 vira 1,99%."""
    return percent(value * 100)


@register.filter
def percent(value) -> str:
    return f"{value:.2f}%".replace(".", ",")
