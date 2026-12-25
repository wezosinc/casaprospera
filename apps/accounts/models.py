import uuid
from decimal import Decimal
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class Account(models.Model):
    """Conta financeira ou cartão de crédito (individual ou compartilhado)."""

    class AccountType(models.TextChoices):
        CHECKING = "CHECKING", "Conta Corrente"
        SAVINGS = "SAVINGS", "Poupança"
        WALLET = "WALLET", "Carteira / Dinheiro"
        CREDIT_CARD = "CREDIT_CARD", "Cartão de Crédito"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    owner_member_id = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Nulo indica conta compartilhada da família.",
    )
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=16, choices=AccountType.choices)
    initial_balance = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Conta"
        verbose_name_plural = "Contas"

    def __str__(self) -> str:
        return f"{self.name} ({self.get_type_display()})"


class CreditCardConfig(models.Model):
    """Configuração de ciclo de fatura e limite para contas do tipo Cartão de Crédito."""

    account = models.OneToOneField(
        Account,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="credit_card_config",
    )
    closing_day = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(31)]
    )
    due_day = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(31)]
    )
    limit_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=Decimal("0.00"),
    )

    class Meta:
        verbose_name = "Configuração de Cartão"
        verbose_name_plural = "Configurações de Cartão"

    def __str__(self) -> str:
        return f"Cartão {self.account.name} (fecha {self.closing_day}, vence {self.due_day})"
