from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router, Schema

from apps.governance.services import require_member, require_writer

from .models import Category, CategoryGroup, Nature, Priority

router = Router(tags=["Catalog"])


class CategoryGroupIn(Schema):
    family_id: UUID
    name: str
    dimension: str


class CategoryGroupOut(Schema):
    id: UUID
    family_id: UUID
    name: str
    dimension: str


class CategoryIn(Schema):
    group_id: UUID
    name: str
    default_nature: str = Nature.VARIABLE
    default_priority: str = Priority.IMPORTANT


class CategoryOut(Schema):
    id: UUID
    group_id: UUID
    name: str
    default_nature: str
    default_priority: str
    is_active: bool


@router.post("/groups", response={201: CategoryGroupOut})
def create_group(request, payload: CategoryGroupIn):
    require_writer(request.user, payload.family_id)
    # Famílias novas já nascem com grupos: repetir o nome devolve o existente.
    group, _ = CategoryGroup.objects.get_or_create(
        family_id=payload.family_id,
        name=payload.name,
        dimension=payload.dimension,
    )
    return 201, group


@router.get("/groups", response=list[CategoryGroupOut])
def list_groups(request, family_id: UUID):
    require_member(request.user, family_id)
    return CategoryGroup.objects.filter(family_id=family_id)


@router.post("/categories", response={201: CategoryOut})
def create_category(request, payload: CategoryIn):
    group = get_object_or_404(CategoryGroup, id=payload.group_id)
    require_writer(request.user, group.family_id)
    # Em categoria que já existe, só muda o que foi informado no pedido.
    informed = payload.dict(exclude_unset=True, exclude={"group_id", "name"})
    category, _ = Category.objects.update_or_create(
        group=group,
        name=payload.name,
        defaults={**informed, "is_active": True},
        create_defaults=payload.dict(include={"default_nature", "default_priority"}),
    )
    return 201, category


@router.get("/categories", response=list[CategoryOut])
def list_categories(request, family_id: UUID):
    require_member(request.user, family_id)
    return Category.objects.filter(group__family_id=family_id, is_active=True)
