from django import template

from apps.ledger.money import format_brl

register = template.Library()
register.filter("brl", format_brl)
