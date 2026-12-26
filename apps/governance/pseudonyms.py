"""Códigos e máscaras no lugar de nomes e e-mails (docs/08-privacidade-lgpd.md)."""

import hashlib
import hmac
import re

from django.conf import settings

# Tipos usados nos códigos: mudar um deles muda todos os códigos daquele tipo.
USER, MEMBER, FAMILY = "usuario", "membro", "familia"

TOKEN = re.compile(r"([a-z]+)_k([1-9][0-9]*)_([0-9a-f]{16})")


def _build_token(kind: str, identifier: object, version: int) -> str:
    key = settings.PSEUDONYM_KEYS[version].encode()
    digest = hmac.new(key, f"{kind}:{identifier}".encode(), hashlib.sha256).hexdigest()
    return f"{kind}_k{version}_{digest[:16]}"


def pseudonymize_id(kind: str, identifier: object) -> str:
    """Código que identifica alguém sem mostrar quem é, sempre com a chave atual."""
    return _build_token(kind, identifier, settings.PSEUDONYM_KEY_VERSION)


def token_matches(token: str, kind: str, identifier: object) -> bool:
    """Compara com um código guardado, que pode ser de uma chave anterior."""
    found = TOKEN.fullmatch(token)
    if not found or found[1] != kind or int(found[2]) not in settings.PSEUDONYM_KEYS:
        return False
    return hmac.compare_digest(token, _build_token(kind, identifier, int(found[2])))


def mask_email(email: str) -> str:
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain[:1]}***"


def mask_name(name: str) -> str:
    parts = (name or "").strip().split()
    if not parts:
        return "***"
    return " ".join(f"{p[:1]}***" for p in parts)


def mask_login(username: str) -> str:
    """O usuário costuma ser o e-mail, mas contas da equipe podem ter outro nome."""
    return mask_email(username) if "@" in username else mask_name(username)


def describe_user(user) -> str:
    return f"{pseudonymize_id(USER, user.pk)} ({mask_login(user.get_username())})"


def describe_member(member) -> str:
    return f"{pseudonymize_id(MEMBER, member.pk)} ({mask_name(member.display_name)})"


def describe_family(family) -> str:
    return f"{pseudonymize_id(FAMILY, family.pk)} ({mask_name(family.name)})"
