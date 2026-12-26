"""Histórico do Admin sem nomes, também nos registros antigos."""

from django import template
from django.contrib.admin.models import LogEntry

from apps.governance.admin_history import PERSON_APPS, mask_text, rewrite_objects

register = template.Library()


def _is_about_people(entry: LogEntry) -> bool:
    # Sem o tipo, não dá para saber: trata como se fosse uma pessoa.
    return entry.content_type is None or entry.content_type.app_label in PERSON_APPS


@register.filter
def safe_object_name(entry: LogEntry) -> str:
    return (
        mask_text(entry.object_repr) if _is_about_people(entry) else entry.object_repr
    )


@register.filter
def safe_change_message(entry: LogEntry) -> str:
    if not _is_about_people(entry) or not entry.change_message:
        return entry.get_change_message()
    message = rewrite_objects(entry.change_message, mask_text)
    return (
        LogEntry(change_message=message).get_change_message()
        if message
        else "Registro alterado."
    )
