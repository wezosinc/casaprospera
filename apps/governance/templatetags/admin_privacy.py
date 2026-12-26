"""Histórico do Admin sem nomes, também nos registros antigos."""

import json
import re

from django import template
from django.contrib.admin.models import LogEntry

from apps.governance.pseudonyms import TOKEN, mask_name

register = template.Library()

PERSON_APPS = frozenset({"auth", "governance"})
ALREADY_SAFE = re.compile(rf"{TOKEN.pattern} \([^()@]*(?:@[^()]\*\*\*)?\)")


def _hide(text: str) -> str:
    return text if ALREADY_SAFE.fullmatch(text) else mask_name(text)


def _is_about_people(entry: LogEntry) -> bool:
    # Sem o tipo, não dá para saber: trata como se fosse uma pessoa.
    return entry.content_type is None or entry.content_type.app_label in PERSON_APPS


@register.filter
def safe_object_name(entry: LogEntry) -> str:
    return _hide(entry.object_repr) if _is_about_people(entry) else entry.object_repr


@register.filter
def safe_change_message(entry: LogEntry) -> str:
    if not _is_about_people(entry) or not entry.change_message:
        return entry.get_change_message()
    try:
        messages = json.loads(entry.change_message)
        for message in messages:
            for details in message.values():
                if "object" in details:
                    details["object"] = _hide(details["object"])
    except (ValueError, TypeError, AttributeError):
        return "Registro alterado."
    return LogEntry(change_message=json.dumps(messages)).get_change_message()
