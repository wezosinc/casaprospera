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


def build_key(*parts: str) -> str:
    # O tamanho de cada parte impede que combinações diferentes se confundam.
    text = "".join(f"{len(part)}:{part}" for part in parts)
    return salted_hmac("governance.login_limit", text, algorithm="sha256").hexdigest()


@transaction.atomic
def count_attempt(limits: dict[str, int], *, period: timedelta) -> None:
    """Soma uma tentativa em cada chave ou levanta TooManyAttemptsError.

    Quando um limite já foi atingido nada é contado, para a pausa não se prolongar.
    """
    now = timezone.now()
    # Cria ou trava as contagens, sempre na mesma ordem.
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
        counter.expires_at = now + period
        counter.save(update_fields=["failures", "expires_at"])

    # Limpa as vencidas aos poucos, sem esperar pelas que estão em uso.
    expired = LoginAttempt.objects.filter(expires_at__lte=now)
    keys = list(
        expired.select_for_update(skip_locked=True).values_list("key", flat=True)[
            :PURGE_BATCH
        ]
    )
    LoginAttempt.objects.filter(key__in=keys).delete()


def _login_keys(request, username: str) -> tuple[str, str]:
    """Chaves do usuário neste endereço e do usuário em qualquer endereço."""
    user = unicodedata.normalize("NFKC", username).strip().casefold()
    # X-Forwarded-For não é usado: qualquer pessoa pode inventar esse valor.
    address = request.META.get("REMOTE_ADDR", "") if request else ""
    return build_key("address", user, address), build_key("user", user)


class PasswordAttempt:
    """Uma tentativa de senha, contada como erro até `succeeded` ser chamado.

    Contar antes de conferir a senha impede que pedidos simultâneos passem do limite.
    """

    def __init__(self, request, username: str):
        self.address_key, self.user_key = _login_keys(request, username)
        count_attempt(
            {self.address_key: LIMIT_PER_ADDRESS, self.user_key: LIMIT_PER_USER},
            period=PAUSE,
        )

    def succeeded(self) -> None:
        """Senha certa: zera a contagem do endereço e desconta só esta do total."""
        LoginAttempt.objects.filter(key=self.address_key).delete()
        LoginAttempt.objects.filter(key=self.user_key, failures__gt=0).update(
            failures=F("failures") - 1
        )


def confirm_password(request, password: str) -> None:
    """Pede de novo a senha de quem já entrou, com o mesmo limite do login."""
    attempt = PasswordAttempt(request, request.user.get_username())
    if not request.user.check_password(password):
        raise ValidationError("Senha incorreta.", code="wrong_password")
    attempt.succeeded()


def clear_pause(request, username: str) -> None:
    """Libera o login do usuário a partir deste endereço, depois de trocar a senha."""
    LoginAttempt.objects.filter(key__in=_login_keys(request, username)).delete()
