"""Leitura das chaves dos pseudônimos (ver docs/08-privacidade-lgpd.md)."""

from collections.abc import Mapping

from django.core.exceptions import ImproperlyConfigured

MINIMUM_LENGTH = 32
LOCAL_KEY = "somente-para-desenvolvimento-local"


def _read_version(text: str, name: str) -> int:
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        raise ImproperlyConfigured(
            f"{name}: a versão da chave precisa ser um número inteiro a partir de 1."
        )
    return int(text)


def read_pseudonym_keys(
    env: Mapping[str, str], *, secret_key: str, is_local: bool
) -> tuple[int, dict[int, str]]:
    """Devolve a versão atual e as chaves por versão. As mensagens nunca mostram chaves.

    `is_local` vale para desenvolvimento, testes e demonstração, que só têm dados
    inventados e podem funcionar sem uma chave própria.
    """
    key = env.get("PSEUDONYMIZATION_KEY", "").strip()
    if not key:
        if not is_local:
            raise ImproperlyConfigured(
                "Defina PSEUDONYMIZATION_KEY no ambiente, com uma chave só dela."
            )
        key = LOCAL_KEY
    version = _read_version(
        env.get("PSEUDONYMIZATION_KEY_VERSION", "").strip() or "1",
        "PSEUDONYMIZATION_KEY_VERSION",
    )

    keys = {version: key}
    old_name = "PSEUDONYMIZATION_OLD_KEYS"
    for item in filter(None, map(str.strip, env.get(old_name, "").split(","))):
        number, separator, old_key = item.partition(":")
        old_key = old_key.strip()
        if not separator or not old_key:
            raise ImproperlyConfigured(f"{old_name}: use o formato versão:chave.")
        old_version = _read_version(number.strip(), old_name)
        if old_version in keys:
            raise ImproperlyConfigured(
                f"{old_name}: a versão {old_version} está repetida."
            )
        if old_version > version:
            raise ImproperlyConfigured(
                f"{old_name}: a versão {old_version} é mais nova que a atual ({version})."
            )
        keys[old_version] = old_key

    if len(set(keys.values())) != len(keys):
        raise ImproperlyConfigured(
            f"{old_name}: cada versão precisa de uma chave diferente."
        )
    if secret_key in keys.values():
        raise ImproperlyConfigured(
            "PSEUDONYMIZATION_KEY não pode ser igual à SECRET_KEY."
        )
    if not is_local and len(key) < MINIMUM_LENGTH:
        raise ImproperlyConfigured(
            f"PSEUDONYMIZATION_KEY precisa ter {MINIMUM_LENGTH} caracteres ou mais."
        )
    return version, keys
