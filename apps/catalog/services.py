from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError

from .models import Category


@dataclass(frozen=True)
class CategoryDefaults:
    nature: str
    priority: str


def ensure_categories_in_family(family_id: UUID, category_ids) -> None:
    """Valida que todas as categorias informadas pertencem à família."""
    ids = set(category_ids)
    found = Category.objects.filter(group__family_id=family_id, id__in=ids).count()
    if found != len(ids):
        raise ValidationError("Categoria não encontrada nesta família.")


def get_category_defaults(category_id: UUID) -> CategoryDefaults:
    """Retorna natureza e prioridade padrão de uma categoria para herança."""
    category = Category.objects.only("default_nature", "default_priority").get(
        id=category_id
    )
    return CategoryDefaults(
        nature=category.default_nature,
        priority=category.default_priority,
    )
