"""Remoção de uma conta, sem volta (LGPD)."""

import logging
import uuid
from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import batched
from threading import Thread

from django.apps import apps
from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .admin_history import erase_history_about
from .family_texts import (
    REMOVED_MEMBER,
    TextGroup,
    group_named_texts,
    list_family_texts,
    replace_names,
    sum_keys,
)
from .models import AnonymizationLog, Family, FamilyInvitation, FamilyMember
from .personal_data import RULES, count_records, delete_private_records
from .pseudonyms import USER, pseudonymize_id, token_matches

logger = logging.getLogger(__name__)

ANONYMIZED_EMAIL = "anonimizado@invalid.example"
CONFIRMATION_WORD = "EXCLUIR"
CHANGED = "Algo mudou enquanto você lia. Confira de novo antes de excluir."
BATCH = 1000

# Vínculos sem chave estrangeira: o banco não os limpa sozinho.
SOFT_LINKS = {
    "account_id": "accounts.Account",
    "asset_id": "wealth.Asset",
    "category_id": "catalog.Category",
    "dream_id": "dreams.Dream",
    "goal_id": "wealth.FinancialGoal",
    "shared_family_id": "governance.Family",
    "transaction_id": "ledger.Transaction",
}


class FamilyOutcome(StrEnum):
    """Como fica cada família depois que a pessoa sai."""

    UNCHANGED = "UNCHANGED"
    NEW_ADMIN = "NEW_ADMIN"
    # Só restam visualizadores, que não ganham poderes sozinhos.
    WITHOUT_ADMIN = "WITHOUT_ADMIN"
    # Só restam contas desativadas, que podem voltar: os dados ficam guardados.
    EMPTY = "EMPTY"
    # A pessoa era a última: a família é apagada.
    DELETED = "DELETED"


@dataclass(frozen=True)
class Departure:
    """O que acontece com uma família quando a pessoa sai."""

    member: FamilyMember
    outcome: FamilyOutcome
    # Quem passa a administrar.
    heir: FamilyMember | None = None

    @property
    def confirmation(self) -> str:
        """O que a pessoa confirma: se mudar, ela precisa ver de novo."""
        return f"{self.outcome}:{self.heir.id}" if self.heir else str(self.outcome)


class RemovalChangedError(ValidationError):
    """O que foi confirmado não é mais o que aconteceria."""

    def __init__(self, departures: Collection[Departure] = ()):
        super().__init__(CHANGED, code="removal_changed")
        self.departures = departures


@dataclass(frozen=True)
class NameChoice:
    """O que fazer com os textos da família que têm o nome da pessoa."""

    # Resumo da lista mostrada. Vazio: deixar tudo como está.
    seen: str = ""
    # As linhas escolhidas; None, todas as mostradas.
    keys: frozenset[str] | None = None

    def pick(self, groups: list[TextGroup]) -> list[TextGroup]:
        if not self.seen:
            return []
        if self.keys is None:
            if sum_keys(groups) != self.seen:
                raise RemovalChangedError()
            return groups
        chosen = [group for group in groups if group.key in self.keys]
        if len(chosen) != len(self.keys):
            raise RemovalChangedError()
        return chosen


@dataclass(frozen=True)
class Removal:
    log: AnonymizationLog
    deleted: dict[str, int]
    # Textos que ficaram com a família: (modelo, escritos pela pessoa, com o nome dela).
    kept_texts: list[tuple[str, int, int]]
    families: dict[uuid.UUID, FamilyOutcome]
    replaced_texts: int = 0


def _is_gone(member: FamilyMember) -> bool:
    # O segundo caso é o das remoções feitas antes de `removed_at` existir.
    user = member.user
    return member.removed_at is not None or (
        not user.is_active and user.username.startswith("anon_")
    )


def _plan(member: FamilyMember, people: list[FamilyMember]) -> Departure:
    """Se a pessoa era a última a administrar, passa a vez ao membro mais antigo."""
    others = [p for p in people if p.user_id != member.user_id and not _is_gone(p)]
    active = [p for p in others if p.user.is_active]
    if not others:
        return Departure(member, FamilyOutcome.DELETED)
    if not active:
        return Departure(member, FamilyOutcome.EMPTY)
    if any(p.role == FamilyMember.Role.ADMIN for p in active):
        return Departure(member, FamilyOutcome.UNCHANGED)
    heir = next((p for p in active if p.role == FamilyMember.Role.MEMBER), None)
    if heir is None:
        return Departure(member, FamilyOutcome.WITHOUT_ADMIN)
    if member.role != FamilyMember.Role.ADMIN:
        return Departure(member, FamilyOutcome.UNCHANGED)
    return Departure(member, FamilyOutcome.NEW_ADMIN, heir)


def plan_departures(user_id: int, *, lock: bool = False) -> list[Departure]:
    """O que acontece com cada família da pessoa, da mais antiga à mais nova."""
    family_ids = list(
        FamilyMember.objects.filter(user_id=user_id).values_list("family_id", flat=True)
    )
    members = FamilyMember.objects.filter(family_id__in=family_ids)
    if lock:
        # A família antes dos membros, como ao aceitar um convite. E todos na mesma
        # ordem: duas pessoas saindo juntas não esperam uma pela outra.
        list(
            Family.objects.select_for_update().filter(id__in=family_ids).order_by("id")
        )
        members = members.select_for_update(of=("self",))
    people = defaultdict(list)
    for member in members.select_related("user", "family").order_by(
        "family_id", "created_at", "id"
    ):
        people[member.family_id].append(member)
    plans = [
        _plan(member, group)
        for group in people.values()
        for member in group
        if member.user_id == user_id
    ]
    return sorted(plans, key=lambda plan: (plan.member.created_at, str(plan.member.id)))


def family_querysets(family_id: uuid.UUID) -> list:
    """Tudo o que é da família. O resto sai junto, por estar ligado a isto."""
    accounts = apps.get_model("accounts.Account").objects.filter(family_id=family_id)
    statements = apps.get_model("ledger.CreditCardStatement").objects.filter(
        account_id__in=list(accounts.values_list("id", flat=True))
    )
    return [
        statements,
        *(
            apps.get_model(label).objects.filter(family_id=family_id)
            for label, rule in RULES.items()
            if rule.family == "family_id"
        ),
        Family.objects.filter(id=family_id),
    ]


def _delete_family(family_id: uuid.UUID) -> dict[str, int]:
    """Apaga a família inteira. Quem chama já conferiu que não resta ninguém nela."""
    from apps.daily.models import DailyEntry
    from apps.daily.services import mark_half_moves

    records = count_records(family_querysets(family_id))
    moves = set(
        DailyEntry.objects.filter(
            investment__item__family_id=family_id, move_id__isnull=False
        ).values_list("move_id", flat=True)
    )
    for queryset in family_querysets(family_id):
        queryset.delete()

    # Quem já saiu da família pode ter itens só seus ligados a ela.
    mark_half_moves(moves)
    for model in map(apps.get_model, RULES):
        for link in model._meta.concrete_fields:
            if link.name in SOFT_LINKS and link.null and not link.is_relation:
                for keys in batched(records.get(SOFT_LINKS[link.name], ()), BATCH):
                    model.objects.filter(**{f"{link.name}__in": keys}).update(
                        **{link.name: None}
                    )
    _erase_admin_history(records)
    return {label: len(keys) for label, keys in records.items()}


def _erase_admin_history(records: Mapping[str, Collection]) -> None:
    """Tira os nomes do histórico do Admin sobre estes registros: {modelo: chaves}."""
    targets = {}
    for label, keys in records.items():
        type_id = ContentType.objects.get_for_model(apps.get_model(label)).pk
        entries = LogEntry.objects.filter(content_type_id=type_id)
        found = {str(k) for k in keys} & set(
            entries.values_list("object_id", flat=True)
        )
        if found:
            targets[type_id] = sorted(found)
    erase_history_about(targets)


def _leave_families(plans: list[Departure], now) -> None:
    for plan in plans:
        if plan.heir:
            plan.heir.role = FamilyMember.Role.ADMIN
            plan.heir.save(update_fields=["role"])
        member = plan.member
        member.display_name = REMOVED_MEMBER
        member.role = FamilyMember.Role.VIEWER
        member.last_selected_at = None
        member.removed_at = member.removed_at or now
        member.save()


def _end_sessions(user_id: int) -> int:
    """O dono de cada acesso está dentro dos dados dele: é preciso abrir um por um."""
    keys = [
        session.session_key
        for session in Session.objects.iterator()
        if session.get_decoded().get(SESSION_KEY) == str(user_id)
    ]
    Session.objects.filter(session_key__in=keys).delete()
    return len(keys)


def _find_log(user_id: int) -> AnonymizationLog | None:
    return next(
        (
            log
            for log in AnonymizationLog.objects.order_by("-executed_at").iterator()
            if log.target_user_id == user_id
            or token_matches(log.target_token, USER, user_id)
        ),
        None,
    )


def _addressed_to(user) -> Q:
    addressed = Q(pk__in=[])
    for address in filter(None, (user.email.strip(), user.username.strip())):
        addressed |= Q(email__iexact=address)
    return addressed


def pending_invitations(user):
    """Convites que deixam de valer: os enviados pela pessoa e os enviados para ela."""
    return FamilyInvitation.objects.filter(
        _addressed_to(user) | Q(invited_by=user), accepted_at__isnull=True
    )


@dataclass
class _Counts:
    """Soma o que saiu, por modelo."""

    totals: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def add(self, counts: Mapping[str, int]) -> None:
        for label, total in counts.items():
            if total:
                self.totals[label] += total


@transaction.atomic
def anonymize_user(
    *,
    user_id: int,
    reason: str = AnonymizationLog.Reason.USER_REQUEST,
    confirmed: Mapping[uuid.UUID, str] | None = None,
    delete_empty_families: bool = False,
    names: NameChoice = NameChoice(),
) -> Removal:
    """Remove a conta de uma pessoa, sem volta.

    Apaga o que é só dela e deixa com a família o que é da família, sem o nome. As
    regras de cada modelo estão em `personal_data.py`. Pode ser repetida: também
    completa as remoções feitas por versões anteriores.

    `confirmed` é o que a pessoa leu e aceitou sobre cada família: {id: confirmação de
    `Departure`}. Se algo mudou desde então, nada acontece. Sem ele, uma família em que
    não resta ninguém só é apagada com `delete_empty_families`.
    """
    # Aqui para evitar a importação circular entre os módulos.
    from apps.daily.services import release_moves
    from apps.dreams.services import rename_private_goals

    user = get_user_model().objects.select_for_update().get(id=user_id)
    previous = _find_log(user_id)
    plans = plan_departures(user_id, lock=True)
    if confirmed is not None:
        if {p.member.family_id: p.confirmation for p in plans} != dict(confirmed):
            raise RemovalChangedError(plans)
        delete_empty_families = True
    last = [
        p for p in plans if p.outcome == FamilyOutcome.DELETED and delete_empty_families
    ]
    last_ids = {plan.member.family_id for plan in last}
    staying = [plan for plan in plans if plan not in last]

    texts, replaced = {}, 0
    if previous is None:
        found = list(list_family_texts(user, except_families=last_ids))
        chosen = names.pick(group_named_texts(found))
        replaced = replace_names(user, chosen)
        done = {
            (i.label, i.field, i.object_id) for group in chosen for i in group.items
        }
        for item in found:
            named = (
                item.has_name and (item.label, item.field, item.object_id) not in done
            )
            if item.is_author or named:
                written, with_name = texts.get(item.label, (0, 0))
                texts[item.label] = (written + item.is_author, with_name + named)

    # Enquanto ainda se sabe o que estava ligado a quê.
    received = FamilyInvitation.objects.filter(_addressed_to(user))
    history = {
        user._meta.label: [user_id],
        FamilyMember._meta.label: [plan.member.pk for plan in staying],
        # A página da família no Admin também registra os membros.
        Family._meta.label: [plan.member.family_id for plan in staying],
    }
    rename_private_goals(user_id, REMOVED_MEMBER)
    release_moves(user_id)

    counts = _Counts()
    counts.add({FamilyInvitation._meta.label: pending_invitations(user).delete()[0]})
    for family_id in sorted(last_ids):
        counts.add(_delete_family(family_id))
    counts.add(delete_private_records(user_id))
    counts.add({"sessions.Session": _end_sessions(user_id)})
    deleted = dict(counts.totals)
    received.update(email=ANONYMIZED_EMAIL)
    _leave_families(staying, timezone.now())
    _erase_admin_history(history)

    if previous is None or not user.username.startswith("anon_"):
        user.username = f"anon_{uuid.uuid4().hex[:12]}"
    user.email = ""
    user.first_name = "Conta"
    user.last_name = "removida"
    user.is_active = user.is_staff = user.is_superuser = False
    user.last_login = None
    user.set_unusable_password()
    user.save()
    user.groups.clear()
    user.user_permissions.clear()

    log = previous
    if previous is None or deleted:
        log = AnonymizationLog.objects.create(
            target_token=pseudonymize_id(USER, user_id), reason=reason, counts=deleted
        )
    outcomes = {
        plan.member.family_id: FamilyOutcome.EMPTY
        if plan in staying and plan.outcome == FamilyOutcome.DELETED
        else plan.outcome
        for plan in plans
    }
    return Removal(
        log=log,
        deleted=deleted,
        kept_texts=[(label, *totals) for label, totals in texts.items()],
        families=outcomes,
        replaced_texts=replaced,
    )


def _deliver(message: EmailMessage, user_token: str) -> None:
    try:
        message.send()
    except Exception as exc:
        # O texto da exceção pode conter o endereço: registra só o tipo e o código.
        logger.error(
            "Falha ao enviar o aviso de conta excluída de %s: %s (código %s)",
            user_token,
            type(exc).__name__,
            getattr(exc, "smtp_code", None) or getattr(exc, "errno", None),
        )


def notify_removal(email: str, user_id: int) -> None:
    """Avisa a pessoa, sem detalhes. A conta já foi removida: uma falha não importa.

    Sem servidor de e-mail nada é enviado: a mensagem apareceria, com o endereço, no
    registro do servidor.
    """
    backend = settings.MAILERS["default"]["BACKEND"]
    if not email or backend.endswith((".ReadableConsoleBackend", "dummy.EmailBackend")):
        return
    message = EmailMessage(
        subject="Sua conta foi excluída — CasaPróspera",
        body=(
            "Olá!\n\n"
            "Sua conta no CasaPróspera foi excluída, como pedido nela, em "
            f"{timezone.localtime():%d/%m/%Y às %H:%M}.\n\n"
            "Se não foi você quem pediu, fale com quem cuida do sistema.\n"
        ),
        to=[email],
    )
    # Em segundo plano, para a página não esperar pelo envio.
    Thread(target=_deliver, args=(message, pseudonymize_id(USER, user_id))).start()
