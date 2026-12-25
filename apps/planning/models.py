import uuid
from django.db import models


class Budget(models.Model):
    """Orçamento mensal por categoria (Previsto)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    reference_month = models.DateField(help_text="Primeiro dia do mês de referência.")
    category_id = models.UUIDField(db_index=True)
    planned_amount = models.DecimalField(max_digits=15, decimal_places=2)

    class Meta:
        verbose_name = "Orçamento"
        verbose_name_plural = "Orçamentos"
        constraints = [
            models.UniqueConstraint(
                fields=["family_id", "reference_month", "category_id"],
                name="unique_budget_per_family_month_category",
            )
        ]

    def __str__(self) -> str:
        return f"Orçamento {self.reference_month:%Y-%m} ({self.planned_amount})"
