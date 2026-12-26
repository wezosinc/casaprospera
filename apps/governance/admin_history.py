"""Histórico do Admin sem nomes."""

import json
import re

from django.contrib.admin.models import LogEntry

from .pseudonyms import TOKEN, mask_name

PERSON_APPS = frozenset({"auth", "governance"})
ALREADY_SAFE = re.compile(rf"({TOKEN.pattern}) \([^()@]*(?:@[^()]\*\*\*)?\)")


def mask_text(text: str) -> str:
    return text if ALREADY_SAFE.fullmatch(text) else mask_name(text)


def erase_text(text: str) -> str:
    """Só o código, sem nem as iniciais."""
    found = ALREADY_SAFE.fullmatch(text)
    return found[1] if found else "***"


def rewrite_objects(change_message: str, rewrite) -> str:
    """Aplica `rewrite` aos nomes dentro da mensagem do Admin; vazio se não a entender."""
    try:
        messages = json.loads(change_message)
        for message in messages:
            for details in message.values():
                if "object" in details:
                    details["object"] = rewrite(details["object"])
    except (ValueError, TypeError, AttributeError):
        return ""
    return json.dumps(messages)


def erase_history_about(targets: dict[int, list[str]]) -> None:
    """Tira os nomes dos registros sobre estes objetos: {id do tipo: [ids]}."""
    for content_type_id, object_ids in targets.items():
        entries = LogEntry.objects.filter(
            content_type_id=content_type_id, object_id__in=object_ids
        )
        for entry in entries.iterator():
            message = entry.change_message
            LogEntry.objects.filter(pk=entry.pk).update(
                object_repr=erase_text(entry.object_repr),
                change_message=rewrite_objects(message, erase_text) if message else "",
            )
