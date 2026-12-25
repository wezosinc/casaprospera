"""Cofrinhos: juntar para uma compra, com o tempo de espera do antigo "quero comprar".

O que está no cofrinho é só anotado: não movimenta contas nem soma no patrimônio.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_UP, Decimal
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from apps.governance.models import FamilyMember
from apps.governance.services import can_write
from apps.ledger.money import format_brl
from apps.ledger.services import add_months

from .models import Wish, WishEntry

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_DAYS = 365
MAX_MONTHS = 600
MAX_AGE = timedelta(days=366 * 50)
READ_ONLY = "Seu papel neste núcleo permite apenas visualização."


# Quem vê e quem altera


def visible_wishes(user, family_id: UUID):
    """Cofrinhos da família e os que são só desta pessoa. Toda leitura passa por aqui."""
    entries = WishEntry.objects.order_by("-date", "-created_at")
    return Wish.objects.filter(Q(family_id=family_id) | Q(owner=user)).prefetch_related(
        Prefetch("entries", queryset=entries)
    )


def can_change_wish(wish: Wish, user, member: FamilyMember) -> bool:
    if wish.is_private:
        return wish.owner_id == user.id
    return wish.family_id == member.family_id and can_write(member)


def require_wish_change(wish: Wish, user, member: FamilyMember) -> None:
    if not can_change_wish(wish, user, member):
        raise PermissionDenied(READ_ONLY)


def can_hide_wish(wish: Wish, user) -> bool:
    """Só quem criou pode voltar a deixar o cofrinho só para si."""
    return wish.is_private or (wish.created_by_id == user.id)


def save_wish(wish: Wish, *, shared: bool, user, member: FamilyMember) -> None:
    if wish._state.adding:
        wish.created_by, wish.owner = user, user
    if shared and wish.is_private:
        if not can_write(member):
            raise PermissionDenied(READ_ONLY)
        wish.family_id, wish.owner = member.family_id, None
    elif not shared and not wish.is_private:
        if not can_hide_wish(wish, user):
            raise PermissionDenied("Só quem criou pode deixar de mostrar à família.")
        wish.family_id, wish.owner = None, user
    save_new(wish)


def save_new(record) -> None:
    """O id de um registro novo vem do formulário: nunca grava por cima de outro."""
    try:
        with transaction.atomic():
            record.save(force_insert=record._state.adding)
    except IntegrityError as exc:
        raise ValidationError("Este envio já foi feito. Abra a página de novo.") from exc


# Esperar e decidir


def get_wait_until(days: int, today: date) -> date:
    if not 1 <= days <= MAX_DAYS:
        raise ValidationError(f"Escolha de 1 a {MAX_DAYS} dias.")
    return today + timedelta(days=days)


def _waiting(wish: Wish):
    return Wish.objects.filter(id=wish.id, status=Wish.Status.WAITING)


def wait_longer(wish: Wish, days: int, today: date) -> bool:
    return bool(_waiting(wish).update(wait_until=get_wait_until(days, today)))


def decide(wish: Wish, status: str, today: date) -> bool:
    """Marca como comprado ou desistência, só uma vez."""
    return bool(_waiting(wish).update(status=status, decided_on=today))


def reopen(wish: Wish) -> None:
    Wish.objects.filter(id=wish.id).update(status=Wish.Status.WAITING, decided_on=None)


# Guardar


def count_months(today: date, day: date) -> int:
    """Meses até a data; menos de um conta como um."""
    return max((day.year - today.year) * 12 + day.month - today.month, 1)


@dataclass(frozen=True)
class WishView:
    wish: Wish
    today: date
    can_change: bool

    @property
    def saved(self) -> Decimal:
        return sum((entry.signed_amount for entry in self.wish.entries.all()), ZERO)

    @property
    def missing(self) -> Decimal:
        return max(self.wish.price - self.saved, ZERO)

    @property
    def percent(self) -> int:
        return min(int(self.saved * 100 / self.wish.price), 100)

    @property
    def fill(self) -> dict:
        """Altura do enchimento no desenho, que vai de 14 a 50."""
        height = Decimal(36 * self.percent) / 100
        return {"y": f"{50 - height:.2f}", "height": f"{height:.2f}"}

    @property
    def months(self) -> int | None:
        day = self.wish.wanted_on
        return count_months(self.today, day) if day and day >= self.today else None

    @property
    def is_late(self) -> bool:
        return bool(self.missing and self.wish.wanted_on and not self.months)

    @property
    def monthly(self) -> Decimal | None:
        """Quanto guardar por mês. Para cima, para a soma chegar ao preço."""
        if not self.missing or not self.months:
            return None
        return (self.missing / self.months).quantize(CENT, ROUND_UP)

    @property
    def is_waiting(self) -> bool:
        return self.wish.wait_until > self.today

    @property
    def is_time_to_decide(self) -> bool:
        """O prazo que a pessoa escolheu para pensar já passou."""
        created = timezone.localtime(self.wish.created_at).date()
        return not self.is_waiting and self.wish.wait_until > created


def describe_wishes(wishes, *, user, member: FamilyMember, today: date) -> list[WishView]:
    return [WishView(wish, today, can_change_wish(wish, user, member)) for wish in wishes]


def _check_entries(wish: Wish, today: date) -> None:
    """Em nenhum dia pode sair mais do que havia."""
    saved = ZERO
    for entry in wish.entries.order_by("date", "created_at"):
        if entry.date > today:
            raise ValidationError("Use uma data até hoje.")
        if entry.date < today - MAX_AGE:
            raise ValidationError("Confira o ano da data.")
        if saved + entry.signed_amount < 0:
            raise ValidationError(
                f"Em {entry.date:%d/%m/%Y} havia {format_brl(saved)} no cofrinho. "
                "Confira o valor e a data."
            )
        saved += entry.signed_amount


@transaction.atomic
def save_entry(entry: WishEntry, today: date) -> bool:
    """Grava um registro novo ou alterado. False se o envio é repetido."""
    wish = Wish.objects.select_for_update().get(id=entry.wish_id)
    if entry._state.adding and wish.entries.filter(id=entry.id).exists():
        return False
    if entry.amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    if (
        entry.transaction_id
        and wish.entries.exclude(id=entry.id)
        .filter(transaction_id=entry.transaction_id)
        .exists()
    ):
        raise ValidationError("Este lançamento já está neste cofrinho.")
    save_new(entry)
    _check_entries(wish, today)
    return True


@transaction.atomic
def delete_entry(entry: WishEntry, today: date) -> None:
    wish = Wish.objects.select_for_update().get(id=entry.wish_id)
    entry.delete()
    _check_entries(wish, today)


def get_wanted_on(day: date | None, months: int | None, today: date) -> date | None:
    """A data, digitada ou contada em meses a partir de hoje."""
    if day and months:
        raise ValidationError("Escolha a data ou os meses, não os dois.")
    return add_months(today, months) if months else day
