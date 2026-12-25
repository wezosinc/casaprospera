"""Datas de presente: quem vê o quê, quando é a próxima e quanto juntar.

Toda leitura passa por `load_dates`, que já deixa de fora o que a pessoa não pode
saber. Listas, avisos e totais saem dela: para quem está de fora de uma surpresa, a
conta é a mesma de quando o presente não existe.
"""

from calendar import isleap
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_UP, Decimal
from functools import cached_property
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from apps.governance.models import FamilyMember
from apps.governance.services import can_write
from apps.ledger.models import Transaction
from apps.ledger.services import add_months

from .models import DismissedNotice, Gift, GiftDate, GiftSettings, SkippedYear

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
MAX_NOTICE_DAYS = 365
Repeats = GiftDate.Repeats
READ_ONLY = "Seu papel neste núcleo permite apenas visualização."
OPEN_TO_ALL = (
    "A despesa aparece em Lançamentos para toda a família. "
    "Marque que você sabe disso ou deixe sem ligar."
)


@dataclass(frozen=True)
class Suggestion:
    code: str
    name: str
    when: str
    repeats: str = Repeats.YEARLY
    day: int | None = None
    month: int | None = None


SUGGESTIONS = (
    Suggestion("NATAL", "Natal", "25/12", day=25, month=12),
    Suggestion("MAES", "Dia das Mães", "2º domingo de maio", Repeats.MOTHERS_DAY),
    Suggestion("NAMORADOS", "Dia dos Namorados", "12/06", day=12, month=6),
    Suggestion("PAIS", "Dia dos Pais", "2º domingo de agosto", Repeats.FATHERS_DAY),
    Suggestion("CRIANCAS", "Dia das Crianças", "12/10", day=12, month=10),
)


# Quando é


def _get_second_sunday(year: int, month: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7)


def get_day_in(item: GiftDate, year: int) -> date:
    """O dia desta data em um ano. 29/02 vira 28/02 nos anos sem esse dia."""
    if item.repeats == Repeats.MOTHERS_DAY:
        return _get_second_sunday(year, 5)
    if item.repeats == Repeats.FATHERS_DAY:
        return _get_second_sunday(year, 8)
    is_missing = item.day == 29 and item.month == 2 and not isleap(year)
    return date(year, item.month, 28 if is_missing else item.day)


def get_next_day(item: GiftDate, today: date) -> date | None:
    """A próxima vez, contando hoje; None se era uma vez só e já passou."""
    if item.repeats == Repeats.ONCE:
        day = get_day_in(item, item.year)
        return day if day >= today else None
    day = get_day_in(item, today.year)
    return day if day >= today else get_day_in(item, today.year + 1)


# Quem vê e quem altera


def visible_dates(user, family_id: UUID):
    return GiftDate.objects.filter(Q(family_id=family_id) | Q(owner=user)).exclude(
        hidden_from=user
    )


def visible_gifts(user, family_id: UUID):
    """Presentes que esta pessoa pode saber que existem."""
    return Gift.objects.filter(date__in=visible_dates(user, family_id)).exclude(hidden_from=user)


def can_change(item: GiftDate, user, member: FamilyMember) -> bool:
    if item.is_private:
        return item.owner_id == user.id
    return item.family_id == member.family_id and can_write(member)


def require_change(item: GiftDate, user, member: FamilyMember) -> None:
    if not can_change(item, user, member):
        raise PermissionDenied(READ_ONLY)


def list_other_members(user, family_id: UUID):
    return (
        FamilyMember.objects.filter(family_id=family_id)
        .exclude(user=user)
        .select_related("user")
        .order_by("display_name", "id")
    )


# O que mostrar


@dataclass(frozen=True)
class DateView:
    item: GiftDate
    today: date
    can_change: bool
    # Só os presentes que esta pessoa pode ver.
    gifts: list[Gift]
    skipped_years: frozenset
    dismissed_years: frozenset
    default_notice: int

    @cached_property
    def day(self) -> date | None:
        return get_next_day(self.item, self.today)

    @property
    def days_left(self) -> int | None:
        return (self.day - self.today).days if self.day else None

    @property
    def age(self) -> int | None:
        """Quantos anos faz, só se o ano de nascimento foi informado."""
        if self.item.is_birthday and self.item.year and self.day:
            return self.day.year - self.item.year
        return None

    @property
    def is_leap_day(self) -> bool:
        return (self.item.day, self.item.month) == (29, 2)

    @property
    def ideas(self) -> list[Gift]:
        return [gift for gift in self.gifts if not gift.is_bought]

    @property
    def bought(self) -> list[Gift]:
        """Comprados para a próxima vez, do marcado por último ao primeiro."""
        found = [g for g in self.gifts if g.is_bought and self.day and g.year == self.day.year]
        return sorted(found, key=lambda gift: gift.marked_at, reverse=True)

    @property
    def spent(self) -> Decimal:
        return sum((gift.amount for gift in self.bought), ZERO)

    @property
    def is_done(self) -> bool:
        """Comprado, a não ser que a última compra diga que ainda falta algo."""
        return bool(self.bought) and not self.bought[0].more_to_buy

    @property
    def is_skipped(self) -> bool:
        return bool(self.day and self.day.year in self.skipped_years and not self.bought)

    @property
    def remaining(self) -> Decimal:
        """O que ainda se prevê gastar: o planejado menos o que já foi comprado."""
        if not self.day or self.is_done or self.is_skipped:
            return ZERO
        return max((self.item.planned_amount or ZERO) - self.spent, ZERO)

    @property
    def state(self) -> str:
        if self.is_done:
            return "Comprado"
        if self.bought:
            return "Comprado em parte"
        if self.is_skipped:
            return "Sem presente este ano"
        return "Com ideia" if self.ideas else "Sem ideia"

    @property
    def needs_notice(self) -> bool:
        if self.day is None or self.is_done or self.is_skipped:
            return False
        limit = self.item.notice_days
        limit = self.default_notice if limit is None else limit
        return self.days_left <= limit and self.day.year not in self.dismissed_years


def get_settings(user) -> GiftSettings:
    return GiftSettings.objects.filter(user=user).first() or GiftSettings(user=user)


def load_dates(
    user, member: FamilyMember, today: date, *, only: UUID | None = None
) -> list[DateView]:
    """As datas que a pessoa pode ver, da mais próxima à mais distante."""
    family_id = member.family_id
    found = visible_dates(user, family_id)
    if only:
        found = found.filter(id=only)
    found = found.prefetch_related(
        Prefetch(
            "gifts",
            queryset=Gift.objects.exclude(hidden_from=user).order_by("created_at", "id"),
            to_attr="seen_gifts",
        ),
        "skipped",
        Prefetch(
            "dismissed", queryset=DismissedNotice.objects.filter(user=user), to_attr="my_dismissed"
        ),
    )
    default_notice = get_settings(user).notice_days
    views = [
        DateView(
            item,
            today,
            can_change(item, user, member),
            item.seen_gifts,
            frozenset(row.year for row in item.skipped.all()),
            frozenset(row.year for row in item.my_dismissed),
            default_notice,
        )
        for item in found
    ]
    return sorted(views, key=lambda view: (view.day or date.max, view.item.name.lower()))


# Quanto juntar


@dataclass(frozen=True)
class SavingRow:
    view: DateView
    # Tudo o que precisa estar guardado até esta data, com as anteriores.
    needed: Decimal
    months: int


@dataclass(frozen=True)
class SavingPlan:
    total: Decimal
    monthly: Decimal
    # A data que define o valor por mês.
    tightest: DateView | None
    rows: list[SavingRow]
    without_amount: list[DateView]
    by_month: dict = field(default_factory=dict)


def get_saving_plan(views: list[DateView], saved: Decimal, today: date) -> SavingPlan:
    """O mesmo valor todo mês, a partir deste, que deixa tudo pronto a tempo.

    Para cada data: o que falta juntar até ela ÷ meses até ela. Vale o maior
    resultado. Dividir o total por 12 deixaria faltar para as datas próximas. O mês
    atual conta e o da data não: o dinheiro já precisa estar pronto.
    """
    last = add_months(today, 12)
    coming = [view for view in views if view.day and view.day < last]
    rows, by_month, needed = [], {}, ZERO
    monthly, tightest = ZERO, None
    for view in coming:
        if not view.remaining:
            continue
        needed += view.remaining
        month = view.day.replace(day=1)
        by_month[month] = by_month.get(month, ZERO) + view.remaining
        months = max((month.year - today.year) * 12 + month.month - today.month, 1)
        rows.append(SavingRow(view, needed, months))
        share = (max(needed - saved, ZERO) / months).quantize(CENT, ROUND_UP)
        if share > monthly:
            monthly, tightest = share, view
    without = [
        view
        for view in coming
        if view.item.planned_amount is None and not (view.is_done or view.is_skipped)
    ]
    return SavingPlan(needed, monthly, tightest, rows, without, by_month)


# Gravar


def save_new(record) -> None:
    """O id de um registro novo vem do formulário: nunca grava por cima de outro."""
    try:
        with transaction.atomic():
            record.save(force_insert=record._state.adding)
    except IntegrityError as exc:
        raise ValidationError("Este envio já foi feito. Abra a página de novo.") from exc


def _set_hidden(record, family_id: UUID, chosen, user) -> None:
    """Troca só quem está na família agora; quem já saiu continua sem ver."""
    members = set(
        FamilyMember.objects.filter(family_id=family_id).values_list("user_id", flat=True)
    )
    if not set(chosen) <= members - {user.id}:
        raise ValidationError("Escolha pessoas desta família.")
    gone = set(record.hidden_from.values_list("id", flat=True)) - members
    record.hidden_from.set({*chosen, *gone})


@transaction.atomic
def save_date(item: GiftDate, *, shared: bool, hidden_from=(), user, member) -> None:
    """Grava a data. Mostrada à família, não volta a ser só de uma pessoa.

    Voltar atrás esconderia presentes de outras pessoas, e avisar disso revelaria uma
    surpresa. Quem mudar de ideia pode esconder a data de alguém ou excluí-la.
    """
    if item._state.adding:
        item.created_by, item.owner = user, user
    if shared and item.is_private:
        if not can_write(member):
            raise PermissionDenied(READ_ONLY)
        item.family_id, item.owner = member.family_id, None
    elif not shared and not item.is_private:
        raise ValidationError("Esta data já é da família e não volta a ser só sua.")
    save_new(item)
    if not item.is_private:
        _set_hidden(item, item.family_id, hidden_from, user)


def add_suggestion(code: str, token: UUID, *, user, member) -> GiftDate | None:
    """Cria a data sugerida, só para a pessoa. None se ela já tem essa data."""
    chosen = next((one for one in SUGGESTIONS if one.code == code), None)
    if chosen is None:
        raise ValidationError("Escolha uma das sugestões.")
    if visible_dates(user, member.family_id).filter(suggestion=code).exists():
        return None
    item = GiftDate(
        id=token, kind=GiftDate.Kind.OTHER, name=chosen.name, repeats=chosen.repeats,
        day=chosen.day, month=chosen.month, suggestion=code,
    )  # fmt: skip
    save_date(item, shared=False, user=user, member=member)
    return item


@transaction.atomic
def remove_date(item: GiftDate, user) -> None:
    """Exclui a data. Se há presentes que a pessoa não vê, a data só sai da lista dela.

    Apagar levaria junto a surpresa de outra pessoa, e recusar a revelaria.
    """
    item = GiftDate.objects.select_for_update().get(id=item.id)
    if item.gifts.filter(hidden_from=user).exists():
        item.hidden_from.add(user)
    else:
        item.delete()


@transaction.atomic
def save_gift(gift: Gift, *, hidden_from=(), user) -> None:
    if gift._state.adding:
        gift.created_by = user
    save_new(gift)
    if not gift.date.is_private:
        _set_hidden(gift, gift.date.family_id, hidden_from, user)


def is_secret(item: GiftDate, hidden_from) -> bool:
    return item.is_private or bool(hidden_from) or item.hidden_from.exists()


@transaction.atomic
def buy_gift(gift: Gift, *, data: dict, user, member: FamilyMember, today: date) -> bool:
    """Marca como comprado. False se já estava, como em um clique repetido."""
    hidden_from = data.get("hidden_from") or []
    if not gift._state.adding:
        current = Gift.objects.select_for_update().get(id=gift.id)
        if current.is_bought:
            return False
    if data["bought_on"] > today:
        raise ValidationError("Use uma data de compra até hoje.")
    if tx_id := data.get("transaction_id"):
        own = Transaction.objects.filter(
            id=tx_id, family_id=member.family_id, type=Transaction.Type.EXPENSE
        )
        if not own.exists():
            raise ValidationError("Despesa não encontrada nesta família.")
        if is_secret(gift.date, hidden_from) and not data.get("aware"):
            raise ValidationError(OPEN_TO_ALL)
    for name in ("title", "amount", "bought_on", "year", "more_to_buy", "transaction_id"):
        setattr(gift, name, data[name])
    if "person_id" in data:
        gift.person_id = data["person_id"]
    gift.status, gift.marked_at = Gift.Status.BOUGHT, timezone.now()
    save_gift(gift, hidden_from=hidden_from, user=user)
    return True


def undo_purchase(gift: Gift) -> bool:
    """Volta a ser ideia. A despesa ligada, se houver, continua em Lançamentos."""
    return bool(
        Gift.objects.filter(id=gift.id, status=Gift.Status.BOUGHT).update(
            status=Gift.Status.IDEA, year=None, amount=None, bought_on=None,
            marked_at=None, more_to_buy=False, transaction_id=None,
        )
    )  # fmt: skip


def skip_year(item: GiftDate, year: int, *, skip: bool) -> None:
    if skip:
        SkippedYear.objects.get_or_create(date=item, year=year)
    else:
        SkippedYear.objects.filter(date=item, year=year).delete()


def dismiss_notice(item: GiftDate, user, year: int) -> None:
    DismissedNotice.objects.get_or_create(date=item, user=user, year=year)


def erase_personal_data(user_id: int) -> None:
    """Apaga o que é só desta pessoa. O que é da família fica com a família."""
    GiftDate.objects.filter(owner_id=user_id).delete()
    GiftSettings.objects.filter(user_id=user_id).delete()
    DismissedNotice.objects.filter(user_id=user_id).delete()
