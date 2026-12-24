"""Limite de tentativas de senha, por usuário e endereço (IP) e por usuário.

A contagem fica no banco, para valer em todos os processos do servidor, e guarda
só códigos (HMAC) no lugar do usuário e do IP.
"""

import unicodedata
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import LoginAttempt

PAUSE = timedelta(minutes=15)
LIMIT_PER_ADDRESS = 5
LIMIT_PER_USER = 50
PURGE_BATCH = 100
TOO_MANY_ATTEMPTS = "Muitas tentativas. Tente de novo em 15 minutos."


class TooManyAttemptsError(ValidationError):
    """Há erros demais: a senha nem chega a ser conferida."""

    def __init__(self):
        super().__init__(TOO_MANY_ATTEMPTS, code="too_many_attempts")


def _key(*parts: str) -> str:
    # O tamanho de cada parte impede que combinações diferentes se confundam.
    text = "".join(f"{len(part)}:{part}" for part in parts)
    return salted_hmac("governance.login_limit", text, algorithm="sha256").hexdigest()


class PasswordAttempt:
    """Uma tentativa de senha, contada como erro até `succeeded` ser chamado.

    Contar antes de conferir a senha impede que pedidos simultâneos passem do limite.
    Durante a pausa nada é contado, para que ela não se prolongue.
    """

    def __init__(self, *, username: str, address: str):
        user = unicodedata.normalize("NFKC", username).strip().casefold()
        self.address_key = _key("address", user, address)
        self.user_key = _key("user", user)
        self._count()

    @transaction.atomic
    def _count(self) -> None:
        now = timezone.now()
        limits = {self.address_key: LIMIT_PER_ADDRESS, self.user_key: LIMIT_PER_USER}
        # Cria ou trava as duas contagens, sempre na mesma ordem.
        LoginAttempt.objects.bulk_create(
            [LoginAttempt(key=key, expires_at=now) for key in sorted(limits)],
            update_conflicts=True,
            unique_fields=["key"],
            update_fields=["key"],
        )
        counters = list(LoginAttempt.objects.filter(key__in=limits))
        for counter in counters:
            if counter.expires_at <= now:
                counter.failures = 0
            if counter.failures >= limits[counter.key]:
                raise TooManyAttemptsError()
        for counter in counters:
            counter.failures += 1
            counter.expires_at = now + PAUSE
            counter.save(update_fields=["failures", "expires_at"])

        # Limpa as vencidas aos poucos, sem esperar pelas que estão em uso.
        expired = LoginAttempt.objects.filter(expires_at__lte=now)
        keys = list(
            expired.select_for_update(skip_locked=True).values_list("key", flat=True)[
                :PURGE_BATCH
            ]
        )
        LoginAttempt.objects.filter(key__in=keys).delete()

    def succeeded(self) -> None:
        """Senha certa: zera a contagem do endereço e desconta só esta do total."""
        LoginAttempt.objects.filter(key=self.address_key).delete()
        LoginAttempt.objects.filter(key=self.user_key, failures__gt=0).update(
            failures=F("failures") - 1
        )


def start_attempt(request, username: str) -> PasswordAttempt:
    """Conta a tentativa ou levanta TooManyAttemptsError."""
    # X-Forwarded-For não é usado: qualquer pessoa pode inventar esse valor.
    address = request.META.get("REMOTE_ADDR", "") if request else ""
    return PasswordAttempt(username=username, address=address)
