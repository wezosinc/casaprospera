import uuid
from dataclasses import dataclass
from enum import StrEnum

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.catalog.services import create_suggested_categories

from .admin_history import erase_history_about
from .models import (
    AnonymizationLog,
    Family,
    FamilyInvitation,
    FamilyMember,
)
from .pseudonyms import USER, pseudonymize_id, token_matches

ANONYMIZED_EMAIL = "anonimizado@invalid.example"
REMOVED_MEMBER = "Membro removido"

WRITE_ROLES = frozenset({FamilyMember.Role.ADMIN, FamilyMember.Role.MEMBER})


def can_write(member: FamilyMember) -> bool:
    """Indica se o papel do membro permite alterar dados do núcleo."""
    return member.role in WRITE_ROLES


def can_open_api_docs(user) -> bool:
    """A documentação da API é aberta em desenvolvimento e, fora dele, só da equipe."""
    return settings.DEBUG or (user.is_active and user.is_staff)


@transaction.atomic
def create_family(*, user, name: str, display_name: str) -> Family:
    """Cria a família com o usuário como administrador e as categorias prontas."""
    family = Family.objects.create(name=name)
    FamilyMember.objects.create(
        family=family,
        user=user,
        role=FamilyMember.Role.ADMIN,
        display_name=display_name,
    )
    create_suggested_categories(family.id)
    return family


def list_memberships(user) -> list[FamilyMember]:
    """Vínculos do usuário; o primeiro é o da família atual nas páginas.

    Vale a última família escolhida e, sem escolha, a mais antiga. A ordem é fixa
    para os dados nunca irem, sem aviso, para outra família.
    """
    return list(
        FamilyMember.objects.filter(user=user)
        .select_related("family")
        .order_by(F("last_selected_at").desc(nulls_last=True), "created_at", "id")
    )


def get_current_family(user) -> Family | None:
    """Família cujos dados aparecem nas páginas."""
    memberships = list_memberships(user)
    return memberships[0].family if memberships else None


def select_family(user, family_id: uuid.UUID) -> FamilyMember:
    """Torna atual uma família da qual o usuário participa."""
    member = require_member(user, family_id)
    member.last_selected_at = timezone.now()
    member.save(update_fields=["last_selected_at"])
    return member


def require_member(user, family_id: uuid.UUID) -> FamilyMember:
    """Exige vínculo com a família. Responde 404 para não revelar que ela existe."""
    member = FamilyMember.objects.filter(family_id=family_id, user=user).first()
    if member is None:
        raise Http404("Família não encontrada.")
    return member


def require_writer(user, family_id: uuid.UUID) -> FamilyMember:
    """Exige papel com permissão de escrita (Administrador ou Membro)."""
    member = require_member(user, family_id)
    if not can_write(member):
        raise PermissionDenied("Seu papel neste núcleo permite apenas visualização.")
    return member


def require_admin(user, family_id: uuid.UUID) -> FamilyMember:
    """Exige papel de Administrador na família."""
    member = require_member(user, family_id)
    if member.role != FamilyMember.Role.ADMIN:
        raise PermissionDenied("Apenas administradores do núcleo podem fazer isso.")
    return member


def require_author(user, family_id: uuid.UUID, member_id: uuid.UUID) -> FamilyMember:
    """Exige permissão de escrita e que o autor informado seja o próprio usuário."""
    member = require_writer(user, family_id)
    if member.id != member_id:
        raise ValidationError("O autor do lançamento deve ser o próprio usuário.")
    return member


def ensure_members_in_family(family_id: uuid.UUID, member_ids) -> None:
    """Valida que os membros informados (ignorando nulos) são da família."""
    ids = {member_id for member_id in member_ids if member_id is not None}
    found = FamilyMember.objects.filter(family_id=family_id, id__in=ids).count()
    if found != len(ids):
        raise ValidationError("Membro não encontrado nesta família.")


def validate_role(role: str) -> str:
    """Valida que o papel é um dos previstos."""
    if role not in FamilyMember.Role.values:
        raise ValidationError("Papel inválido.")
    return role


def ensure_invitation_for(user, invitation: FamilyInvitation) -> None:
    """Exige um convite enviado para o e-mail do usuário e dentro da validade."""
    invited = invitation.email.strip().lower()
    if invited not in {user.email.strip().lower(), user.get_username().strip().lower()}:
        raise PermissionDenied("Este convite foi enviado para outro e-mail.")
    if invitation.is_expired:
        raise PermissionDenied(
            "Este convite expirou. Peça um novo a um administrador do núcleo."
        )


def list_invitations_for(user) -> list[FamilyInvitation]:
    """Convites válidos enviados para o usuário, do mais novo ao mais antigo."""
    emails = {user.email.strip().lower(), user.get_username().strip().lower()} - {""}
    invitations = (
        FamilyInvitation.objects.annotate(invited=Lower("email"))
        .filter(invited__in=emails, accepted_at__isnull=True)
        .exclude(family__members__user=user)
        .select_related("family", "invited_by")
        .order_by("-created_at")
    )
    return [invitation for invitation in invitations if not invitation.is_expired]


def create_invitation(
    *, family_id: uuid.UUID, email: str, role: str, invited_by
) -> FamilyInvitation:
    """Convida alguém para a família. A pessoa só entra depois de aceitar."""
    email = (email or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise ValidationError("Informe um e-mail válido.") from exc
    return FamilyInvitation.objects.create(
        family_id=family_id,
        email=email,
        role=validate_role(role),
        invited_by=invited_by,
    )


@transaction.atomic
def cancel_invitation(*, user, invitation_id: uuid.UUID) -> None:
    """Cancela um convite ainda não aceito de uma família que o usuário administra."""
    invitation = get_object_or_404(
        FamilyInvitation.objects.select_for_update(),
        id=invitation_id,
        accepted_at__isnull=True,
    )
    require_admin(user, invitation.family_id)
    invitation.delete()


@transaction.atomic
def accept_invitation(*, user, token: uuid.UUID) -> FamilyMember:
    """Aceita um convite enviado para o próprio usuário e abre a nova família."""
    invitation = get_object_or_404(
        FamilyInvitation.objects.select_for_update(),
        token=token,
        accepted_at__isnull=True,
    )
    ensure_invitation_for(user, invitation)
    member, _ = FamilyMember.objects.get_or_create(
        family_id=invitation.family_id,
        user=user,
        defaults={
            "role": invitation.role,
            "display_name": user.first_name or user.username,
        },
    )
    invitation.accepted_at = timezone.now()
    invitation.save(update_fields=["accepted_at"])
    return select_family(user, member.family_id)


class FamilyOutcome(StrEnum):
    """Como fica cada família depois que a pessoa sai."""

    UNCHANGED = "UNCHANGED"
    NEW_ADMIN = "NEW_ADMIN"
    # Só restam visualizadores, que não ganham poderes sozinhos.
    WITHOUT_ADMIN = "WITHOUT_ADMIN"
    # Os dados ficam guardados, mas ninguém mais entra.
    EMPTY = "EMPTY"


@dataclass(frozen=True)
class Removal:
    log: AnonymizationLog
    deleted: dict[str, int]
    # Textos que ficaram com a família: (modelo, escritos pela pessoa, com o nome dela).
    kept_texts: list[tuple[str, int, int]]
    families: dict[uuid.UUID, FamilyOutcome]


def _leave_family(member: FamilyMember, others: list[FamilyMember]) -> FamilyOutcome:
    """Se a pessoa era a última a administrar, passa a vez ao membro mais antigo."""
    if not others:
        return FamilyOutcome.EMPTY
    if any(other.role == FamilyMember.Role.ADMIN for other in others):
        return FamilyOutcome.UNCHANGED
    heir = next((o for o in others if o.role == FamilyMember.Role.MEMBER), None)
    if heir is None:
        return FamilyOutcome.WITHOUT_ADMIN
    if member.role != FamilyMember.Role.ADMIN:
        return FamilyOutcome.UNCHANGED
    heir.role = FamilyMember.Role.ADMIN
    heir.save(update_fields=["role"])
    return FamilyOutcome.NEW_ADMIN


def _leave_families(user_id: int, now) -> dict[uuid.UUID, FamilyOutcome]:
    outcomes = {}
    families = FamilyMember.objects.filter(user_id=user_id).values("family_id")
    # Todos na mesma ordem: duas pessoas saindo juntas não deixam a família sem ninguém
    # para administrar, nem esperam uma pela outra.
    members = list(
        FamilyMember.objects.select_for_update(of=("self",))
        .filter(family_id__in=families)
        .select_related("user")
        .order_by("family_id", "created_at", "id")
    )
    for member in members:
        if member.user_id != user_id:
            continue
        others = [
            other
            for other in members
            if other.family_id == member.family_id
            and other.user_id != user_id
            and other.user.is_active
            and other.removed_at is None
        ]
        outcomes[member.family_id] = _leave_family(member, others)
        member.display_name = REMOVED_MEMBER
        member.role = FamilyMember.Role.VIEWER
        member.last_selected_at = None
        member.removed_at = member.removed_at or now
        member.save()
    return outcomes


def _end_sessions(user_id: int) -> int:
    """O dono de cada acesso está dentro dos dados dele: é preciso abrir um por um."""
    keys = [
        session.session_key
        for session in Session.objects.iterator()
        if session.get_decoded().get(SESSION_KEY) == str(user_id)
    ]
    Session.objects.filter(session_key__in=keys).delete()
    return len(keys)


def _erase_admin_history(user_id: int) -> None:
    members = FamilyMember.objects.filter(user_id=user_id).values_list("pk", "family_id")
    erase_history_about(
        {
            ContentType.objects.get_for_model(model).pk: [str(pk) for pk in ids]
            for model, ids in (
                (get_user_model(), [user_id]),
                (FamilyMember, [pk for pk, _ in members]),
                # A página da família no Admin também registra os membros.
                (Family, [family_id for _, family_id in members]),
            )
        }
    )


def _find_log(user_id: int) -> AnonymizationLog | None:
    return next(
        (
            log
            for log in AnonymizationLog.objects.order_by("-executed_at").iterator()
            if log.target_user_id == user_id or token_matches(log.target_token, USER, user_id)
        ),
        None,
    )


@transaction.atomic
def anonymize_user(
    *,
    user_id: int,
    reason: str = AnonymizationLog.Reason.USER_REQUEST,
) -> Removal:
    """Remove a conta de uma pessoa, sem volta (LGPD).

    Apaga o que é só dela e deixa com a família o que é da família, sem o nome. As
    regras de cada modelo estão em `personal_data.py`. Pode ser repetida: também
    completa as remoções feitas por versões anteriores.
    """
    # Aqui para evitar a importação circular entre os módulos.
    from apps.daily.services import release_moves
    from apps.dreams.services import rename_private_goals

    from .personal_data import delete_private_records, list_family_texts

    user = get_user_model().objects.select_for_update().get(id=user_id)
    previous = _find_log(user_id)
    texts = {}
    if previous is None:
        for item in list_family_texts(user):
            written, named = texts.get(item.label, (0, 0))
            texts[item.label] = (written + item.is_author, named + item.has_name)

    addressed_to_user = Q(pk__in=[])
    for address in filter(None, (user.email.strip(), user.username.strip())):
        addressed_to_user |= Q(email__iexact=address)
    received = FamilyInvitation.objects.filter(addressed_to_user)
    pending = FamilyInvitation.objects.filter(
        addressed_to_user | Q(invited_by_id=user_id), accepted_at__isnull=True
    )

    # Antes de apagar, enquanto ainda se sabe o que estava ligado a quê.
    rename_private_goals(user_id, REMOVED_MEMBER)
    release_moves(user_id)
    deleted = delete_private_records(user_id)
    deleted["governance.FamilyInvitation"] += pending.delete()[0]
    deleted["sessions.Session"] += _end_sessions(user_id)
    deleted = {label: total for label, total in deleted.items() if total}
    received.update(email=ANONYMIZED_EMAIL)
    families = _leave_families(user_id, timezone.now())
    _erase_admin_history(user_id)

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
    return Removal(
        log=log,
        deleted=deleted,
        kept_texts=[(label, *totals) for label, totals in texts.items()],
        families=families,
    )
