"""Registros técnicos sem e-mails, sem códigos de links e sem dados nos erros."""

import logging
import re
import traceback

EMAIL = re.compile(
    r"[\w.!#$&'*+/=?^`{|}~-]+(?:@|%40)[\w-]+(?:\.[\w-]+)+", re.IGNORECASE
)
# Quem tem o endereço completo de uma destas páginas pode usar o link.
SECRET_LINK = re.compile(
    r"((?:/|%2F)(?:convite|confirmar|senha-nova)(?:/|%2F))[^\s\"'<>?&#]+", re.IGNORECASE
)


def clean_text(text: str) -> str:
    return EMAIL.sub("[e-mail]", SECRET_LINK.sub(r"\1[código]", text))


def clean_url(url: str) -> str:
    """Tira também a consulta (?...), que pode ter o que foi digitado em uma busca."""
    path, separator, _ = url.partition("?")
    return clean_text(path) + ("?[...]" if separator else "")


def _describe(error: BaseException) -> str:
    # O texto do erro pode ter qualquer dado digitado; o tipo e a regra violada, não.
    details = [f"{type(error).__module__}.{type(error).__qualname__}"]
    diagnostic = getattr(error, "diag", None)
    for label, value in (
        ("código", getattr(error, "sqlstate", None)),
        ("regra", getattr(diagnostic, "constraint_name", None)),
    ):
        if value:
            details.append(f"{label} {value}")
    return ", ".join(details) + " [texto omitido]"


class SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Outro formatador pode ter guardado no registro o erro com o texto completo.
        saved, record.exc_text = record.exc_text, None
        try:
            return clean_text(super().format(record))
        finally:
            record.exc_text = saved

    def formatException(self, exc_info) -> str:
        parts, seen = [], set()
        error = exc_info[1]
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            frames = "".join(traceback.format_tb(error.__traceback__))
            parts.append(
                f"Traceback (most recent call last):\n{frames}{_describe(error)}"
            )
            error = error.__cause__ or (
                None if error.__suppress_context__ else error.__context__
            )
        # Como no Python, a causa vem antes.
        return "\n\nQue levou a:\n\n".join(reversed(parts))
