"""Lista "quero comprar": esperar alguns dias antes de decidir."""

from datetime import date, timedelta
from uuid import UUID

from django.core.exceptions import ValidationError

from .models import Wish

MAX_DAYS = 365


def _get_wait_until(days: int, today: date) -> date:
    if not 1 <= days <= MAX_DAYS:
        raise ValidationError(f"Escolha de 1 a {MAX_DAYS} dias.")
    return today + timedelta(days=days)


def add_wish(*, wish_id: UUID, family_id: UUID, days: int, today: date, **data) -> bool:
    """Guarda o desejo. Retorna False se este formulário já tinha sido enviado."""
    if data["price"] <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    wait_until = _get_wait_until(days, today)
    wish, created = Wish.objects.get_or_create(
        id=wish_id, defaults={"family_id": family_id, "wait_until": wait_until, **data}
    )
    if wish.family_id != family_id:
        raise ValidationError("Este formulário já foi usado. Abra a página de novo.")
    return created


def _waiting(family_id: UUID, wish_id: UUID):
    return Wish.objects.filter(
        id=wish_id, family_id=family_id, status=Wish.Status.WAITING
    )


def wait_longer(*, family_id: UUID, wish_id: UUID, days: int, today: date) -> bool:
    return bool(
        _waiting(family_id, wish_id).update(wait_until=_get_wait_until(days, today))
    )


def decide(*, family_id: UUID, wish_id: UUID, status: str, today: date) -> bool:
    """Marca como comprado ou desistência, só uma vez."""
    return bool(_waiting(family_id, wish_id).update(status=status, decided_on=today))
