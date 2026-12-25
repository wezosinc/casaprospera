import uuid
from decimal import Decimal

from django.db import models


class ImportRule(models.Model):
    """Regra de automação para classificar lançamentos importados pela descrição."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    pattern = models.CharField(
        max_length=120,
        help_text="Trecho da descrição (case-insensitive) para aplicar a regra.",
    )
    category_id = models.UUIDField()
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Regra de Importação"
        verbose_name_plural = "Regras de Importação"

    def __str__(self) -> str:
        return f"'{self.pattern}' -> {self.category_id}"


class BankStatementImport(models.Model):
    """Registro de importação de extrato bancário ou fatura."""

    class SourceType(models.TextChoices):
        CSV = "CSV", "CSV"
        OFX = "OFX", "OFX"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    account_id = models.UUIDField(db_index=True)
    source_type = models.CharField(
        max_length=8, choices=SourceType.choices, default=SourceType.CSV
    )
    filename = models.CharField(max_length=255)
    rows_count = models.PositiveIntegerField(default=0)
    balance_adjustment = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Quanto o saldo inicial da conta mudou para manter o saldo atual.",
    )
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Importação de Extrato"
        verbose_name_plural = "Importações de Extrato"

    def __str__(self) -> str:
        return f"{self.filename} ({self.rows_count} linhas)"
