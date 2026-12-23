from dataclasses import dataclass
from uuid import UUID

from .models import Category


@dataclass(frozen=True)
class CategoryDefaults:
    nature: str
    priority: str


def get_category_defaults(category_id: UUID) -> CategoryDefaults:
    """Retorna natureza e prioridade padrão de uma categoria para herança."""
    category = Category.objects.only("default_nature", "default_priority").get(
        id=category_id
    )
    return CategoryDefaults(
        nature=category.default_nature,
        priority=category.default_priority,
    )
