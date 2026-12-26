from uuid import UUID

from django.contrib.auth import logout
from django.shortcuts import get_object_or_404
from ninja import Router, Schema

from .models import Family, FamilyMember
from .personal_data import name_of
from .services import (
    anonymize_user,
    create_invitation,
    require_admin,
)
from .services import create_family as create_family_service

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


@router.post("/me/anonymize", response={200: dict})
def anonymize_me(request):
    """Solicitação LGPD: remove a conta do usuário autenticado, sem volta.

    Responde o que foi apagado e quantos textos ficaram com a família, sem mostrá-los.
    """
    removal = anonymize_user(user_id=request.user.id)
    logout(request)
    return 200, {
        "status": "anonymized",
        "log_id": str(removal.log.id),
        "deleted": [
            {"kind": name_of(label), "count": total} for label, total in removal.deleted.items()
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
