from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Category, CategoryGroup, Nature, Priority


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


_FIXED, _VARIABLE, _EVENTUAL = Nature.FIXED, Nature.VARIABLE, Nature.EVENTUAL
_ESSENTIAL, _IMPORTANT = Priority.ESSENTIAL, Priority.IMPORTANT
_SUPERFLUOUS = Priority.SUPERFLUOUS

# (dimensão, grupo): [(categoria, natureza padrão, prioridade padrão)]
SUGGESTED_CATEGORIES = {
    ("EXPENSE", "Moradia"): [
        ("Aluguel ou financiamento", _FIXED, _ESSENTIAL),
        ("Condomínio", _FIXED, _ESSENTIAL),
        ("Energia elétrica", _VARIABLE, _ESSENTIAL),
        ("Água", _VARIABLE, _ESSENTIAL),
        ("Gás", _VARIABLE, _ESSENTIAL),
        ("Internet e telefone", _FIXED, _IMPORTANT),
    ],
    ("EXPENSE", "Alimentação"): [
        ("Supermercado", _VARIABLE, _ESSENTIAL),
        ("Restaurantes e delivery", _VARIABLE, _SUPERFLUOUS),
    ],
    ("EXPENSE", "Transporte"): [
        ("Combustível", _VARIABLE, _IMPORTANT),
        ("Transporte público e apps", _VARIABLE, _IMPORTANT),
        ("Manutenção do veículo", _EVENTUAL, _IMPORTANT),
    ],
    ("EXPENSE", "Saúde"): [
        ("Plano de saúde", _FIXED, _ESSENTIAL),
        ("Farmácia", _VARIABLE, _ESSENTIAL),
        ("Consultas e exames", _EVENTUAL, _ESSENTIAL),
    ],
    ("EXPENSE", "Educação"): [("Escola e cursos", _FIXED, _IMPORTANT)],
    ("EXPENSE", "Lazer"): [
        ("Passeios e viagens", _EVENTUAL, _SUPERFLUOUS),
        ("Assinaturas", _FIXED, _SUPERFLUOUS),
    ],
    ("EXPENSE", "Pessoal"): [
        ("Roupas", _EVENTUAL, _IMPORTANT),
        ("Cuidados pessoais", _VARIABLE, _IMPORTANT),
    ],
    ("EXPENSE", "Outros"): [
        ("Impostos e taxas", _EVENTUAL, _ESSENTIAL),
        ("Outras despesas", _EVENTUAL, _IMPORTANT),
    ],
    ("INCOME", "Trabalho"): [
        ("Salário", _FIXED, _ESSENTIAL),
        ("Serviços e extras", _VARIABLE, _IMPORTANT),
    ],
    ("INCOME", "Outras receitas"): [
        ("Rendimentos", _VARIABLE, _IMPORTANT),
        ("Reembolsos", _EVENTUAL, _IMPORTANT),
        ("Outras", _EVENTUAL, _IMPORTANT),
    ],
}


@transaction.atomic
def create_suggested_categories(family_id: UUID) -> int:
    """Cria as categorias prontas para uma família que ainda não tem nenhuma.

    Categorias removidas com o mesmo nome voltam para as listas.
    """
    if Category.objects.filter(group__family_id=family_id, is_active=True).exists():
        raise ValidationError("Sua família já tem categorias. Nada foi alterado.")
    count = 0
    for (dimension, group_name), categories in SUGGESTED_CATEGORIES.items():
        group, _ = CategoryGroup.objects.get_or_create(
            family_id=family_id, dimension=dimension, name=group_name
        )
        for name, nature, priority in categories:
            Category.objects.update_or_create(
                group=group,
                name=name,
                defaults={"is_active": True},
                create_defaults={
                    "default_nature": nature,
                    "default_priority": priority,
                },
            )
            count += 1
    return count
