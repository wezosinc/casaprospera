import hashlib
import hmac
import os
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.catalog.services import create_suggested_categories
from .models import (
    AnonymizationLog,
    Family,
    FamilyInvitation,
    FamilyMember,
    PendingRegistration,
)

ANONYMIZED_EMAIL = "anonimizado@invalid.example"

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


def pseudonymize_id(entity_type: str, identifier: object) -> str:
    """Gera token determinístico HMAC-SHA256 para logs e analytics sem expor PII."""
    key = os.environ.get("PSEUDONYMIZATION_KEY", settings.SECRET_KEY).encode("utf-8")
    msg = f"{entity_type}:{identifier}".encode("utf-8")
    digest = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return f"{entity_type}_{digest[:16]}"


def mask_email(email: str) -> str:
    """Pseudonimização de e-mail para logs e visões de terceiros."""
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain[:1]}***"


def mask_name(name: str) -> str:
    """Pseudonimização de nome para visões de terceiros."""
    parts = (name or "").strip().split()
    if not parts:
        return "***"
    return " ".join(f"{p[:1]}***" for p in parts)


@transaction.atomic
def anonymize_user(
    *,
    user_id: int,
    reason: str = AnonymizationLog.Reason.USER_REQUEST,
) -> AnonymizationLog:
    """Anonimiza irreversivelmente um usuário (LGPD) preservando a integridade contábil."""
    User = get_user_model()
    user = User.objects.select_for_update().get(id=user_id)
    addressed_to_user = Q(pk__in=[])
    for address in filter(None, (user.email.strip(), user.username.strip())):
        addressed_to_user |= Q(email__iexact=address)

    user.is_active = False
    user.username = f"anon_{uuid.uuid4().hex[:12]}"
    user.email = ""
    user.first_name = "Usuário"
    user.last_name = "Anonimizado"
    user.set_unusable_password()
    user.save()

    FamilyMember.objects.filter(user_id=user_id).update(
        display_name="Membro Anonimizado"
    )
    FamilyInvitation.objects.filter(
        invited_by_id=user_id, accepted_at__isnull=True
    ).delete()
    received = FamilyInvitation.objects.filter(addressed_to_user)
    received.filter(accepted_at__isnull=True).delete()
    received.update(email=ANONYMIZED_EMAIL)

    PendingRegistration.objects.filter(user_id=user_id).delete()
    # Aqui para evitar a importação circular entre os módulos.
    from apps.gifts.services import erase_personal_data

    erase_personal_data(user_id)

    return AnonymizationLog.objects.create(
        target_user_id=user_id,
        reason=reason,
    )
