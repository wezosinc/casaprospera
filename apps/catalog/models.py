import uuid
from django.db import models


class Nature(models.TextChoices):
    FIXED = "FIXED", "Fixo"
    VARIABLE = "VARIABLE", "Variável"
    EVENTUAL = "EVENTUAL", "Eventual"


class Priority(models.TextChoices):
    ESSENTIAL = "ESSENTIAL", "Essencial"
    IMPORTANT = "IMPORTANT", "Importante"
    SUPERFLUOUS = "SUPERFLUOUS", "Supérfluo"


class CategoryGroup(models.Model):
    """Agrupador de categorias (ex.: Moradia, Alimentação, Salários)."""

    class Dimension(models.TextChoices):
        INCOME = "INCOME", "Receita"
        EXPENSE = "EXPENSE", "Despesa"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    dimension = models.CharField(max_length=16, choices=Dimension.choices)

    class Meta:
        verbose_name = "Grupo de Categorias"
        verbose_name_plural = "Grupos de Categorias"
        constraints = [
            models.UniqueConstraint(
                fields=["family_id", "dimension", "name"],
                name="unique_group_name_per_family_dimension",
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.get_dimension_display()})"


class Category(models.Model):
    """Categoria de lançamento com valores padrão para herança automática."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        CategoryGroup,
        on_delete=models.CASCADE,
        related_name="categories",
    )
    name = models.CharField(max_length=120)
    default_nature = models.CharField(
        max_length=16,
        choices=Nature.choices,
        default=Nature.VARIABLE,
    )
    default_priority = models.CharField(
        max_length=16,
        choices=Priority.choices,
        default=Priority.IMPORTANT,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Categoria"
        verbose_name_plural = "Categorias"
        constraints = [
            models.UniqueConstraint(
                fields=["group", "name"],
                name="unique_category_name_per_group",
            )
        ]

    def __str__(self) -> str:
        return f"{self.group.name} > {self.name}"
