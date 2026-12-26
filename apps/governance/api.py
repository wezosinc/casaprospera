from uuid import UUID

from django.contrib.auth import logout
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from ninja import Router, Schema

from .login_limit import confirm_password
from .models import Family, FamilyMember
from .personal_data import name_of
from .removal import (
    CONFIRMATION_WORD,
    RemovalChangedError,
    anonymize_user,
    notify_removal,
)
from .services import create_family as create_family_service
from .services import create_invitation, require_admin

router = Router(tags=["Governance"])


class FamilyIn(Schema):
    name: str
    owner_display_name: str


class FamilyOut(Schema):
    id: UUID
    name: str


class InvitationIn(Schema):
    email: str
    role: str = FamilyMember.Role.MEMBER


class InvitationOut(Schema):
    id: UUID
    family_id: UUID
    email: str
    role: str
    token: UUID


class RemovalIn(Schema):
    password: str
    # A palavra EXCLUIR.
    confirmation: str
    # O que acontece com cada família, como veio na resposta 409: {id: confirmation}.
    families: dict[UUID, str] = {}


class MemberOut(Schema):
    id: UUID
    family_id: UUID
    user_id: int
    display_name: str
    role: str


@router.post("/families", response={201: FamilyOut})
def create_family(request, payload: FamilyIn):
    """Cria a família já com as categorias prontas."""
    return 201, create_family_service(
        user=request.user, name=payload.name, display_name=payload.owner_display_name
    )


@router.get("/families", response=list[FamilyOut])
def list_families(request):
    return Family.objects.filter(members__user=request.user).distinct()


@router.post("/families/{family_id}/members", response={201: InvitationOut})
def invite_member(request, family_id: UUID, payload: InvitationIn):
    """Convida por e-mail; ninguém entra na família sem aceitar o convite."""
    require_admin(request.user, family_id)
    return 201, create_invitation(
        family_id=family_id,
        email=payload.email,
        role=payload.role,
        invited_by=request.user,
    )


@router.get("/families/{family_id}/members", response=list[MemberOut])
def list_members(request, family_id: UUID):
    family = get_object_or_404(Family, id=family_id, members__user=request.user)
    return family.members.all()


@router.post("/me/anonymize", response={200: dict, 409: dict})
def anonymize_me(request, payload: RemovalIn):
    """Solicitação LGPD: remove a conta do usuário autenticado, sem volta.

    Pede o mesmo que a tela: a senha, a palavra e a confirmação do que acontece com cada
    família. Se ela faltar ou não valer mais, responde 409 com a situação de agora e não
    muda nada. DELETED quer dizer que a família inteira será apagada.

    Responde o que foi apagado e quantos textos ficaram com a família, sem mostrá-los.
    """
    user = request.user
    if payload.confirmation.strip().upper() != CONFIRMATION_WORD:
        raise ValidationError(f"Informe {CONFIRMATION_WORD} em confirmation.")
    confirm_password(request, payload.password)
    email = user.email
    try:
        removal = anonymize_user(user_id=user.id, confirmed=payload.families)
    except RemovalChangedError as exc:
        return 409, {
            "detail": "Confirme o que acontece com cada família.",
            "families": [
                {
                    "id": str(plan.member.family_id),
                    "name": plan.member.family.name,
                    "outcome": plan.outcome,
                    "new_admin": plan.heir.display_name if plan.heir else None,
                    "confirmation": plan.confirmation,
                }
                for plan in exc.departures
            ],
        }
    logout(request)
    notify_removal(email, user.id)
    return 200, {
        "status": "anonymized",
        "log_id": str(removal.log.id),
        "deleted": [
            {"kind": name_of(label), "count": total}
            for label, total in removal.deleted.items()
        ],
        "kept_family_texts": [
            {"kind": name_of(label), "written_by_you": written, "with_your_name": named}
            for label, written, named in removal.kept_texts
        ],
        "families": [
            {"id": str(family_id), "outcome": outcome}
            for family_id, outcome in removal.families.items()
        ],
    }
