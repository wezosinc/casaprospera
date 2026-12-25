from django import template

from apps.ledger.money import format_brl

register = template.Library()
register.filter("brl", format_brl)


@register.filter
def comma(value) -> str:
    """Número com vírgula, sem casas à toa: 1,5 ou 3."""
    text = f"{value:.1f}"
    return text.removesuffix(".0").replace(".", ",")
