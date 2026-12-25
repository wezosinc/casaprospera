import uuid
from decimal import Decimal
from django.db import models


class Asset(models.Model):
    """Bens, direitos e investimentos (Ativos)."""

    class AssetType(models.TextChoices):
        REAL_ESTATE = "REAL_ESTATE", "Imóvel"
        VEHICLE = "VEHICLE", "Veículo"
        INVESTMENT = "INVESTMENT", "Investimento"
        BUSINESS = "BUSINESS", "Participação em Negócio"
        OTHER = "OTHER", "Outro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=16, choices=AssetType.choices)
    current_value = models.DecimalField(max_digits=15, decimal_places=2)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ativo"
        verbose_name_plural = "Ativos"

    def __str__(self) -> str:
        return f"{self.name} ({self.current_value})"


class Liability(models.Model):
    """Dívidas estruturadas e financiamentos (Passivos)."""

    class LiabilityType(models.TextChoices):
        MORTGAGE = "MORTGAGE", "Financiamento Imobiliário"
        LOAN = "LOAN", "Empréstimo"
        VEHICLE = "VEHICLE", "Financiamento de veículo"
        CARD = "CARD", "Cartão ou fatura parcelada"
        OTHER = "OTHER", "Outro"

    class RatePeriod(models.TextChoices):
        MONTH = "MONTH", "% ao mês"
        YEAR = "YEAR", "% ao ano"

    class Tracking(models.TextChoices):
        """Onde as parcelas já aparecem, para o sistema não contar duas vezes."""

        NONE = "", "Não, só aqui"
        CARD = "CARD", "Sim, nas faturas do cartão cadastrado"
        POSTED = "POSTED", "Sim, já estão em Lançamentos"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=16, choices=LiabilityType.choices)
    original_amount = models.DecimalField(max_digits=15, decimal_places=2)
    outstanding_balance = models.DecimalField(max_digits=15, decimal_places=2)
    interest_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Taxa de juros (%), no período indicado.",
    )
    rate_period = models.CharField(
        max_length=8,
        choices=RatePeriod.choices,
        blank=True,
        default="",
        db_default="",
        help_text="Vazio com taxa zero: a pessoa não sabe a taxa.",
    )
    installment_amount = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    due_day = models.PositiveSmallIntegerField(null=True, blank=True)
    remaining_installments = models.PositiveSmallIntegerField(null=True, blank=True)
    tracking = models.CharField(
        max_length=8, choices=Tracking.choices, blank=True, default="", db_default=""
    )
    balance_date = models.DateField(
        null=True, blank=True, help_text="Dia a que o saldo devedor se refere."
    )
    settled_on = models.DateField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Passivo"
        verbose_name_plural = "Passivos"

    def __str__(self) -> str:
        return f"{self.name} (saldo devedor: {self.outstanding_balance})"


class DebtPayment(models.Model):
    """Pagamento ou correção de saldo de uma dívida. Não movimenta contas."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    debt = models.ForeignKey(Liability, on_delete=models.CASCADE, related_name="payments")
    date = models.DateField()
    amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    balance_after = models.DecimalField(max_digits=15, decimal_places=2)
    transaction_id = models.UUIDField(null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Pagamento de dívida"
        verbose_name_plural = "Pagamentos de dívidas"


class FinancialGoal(models.Model):
    """Objetivos financeiros e reserva de emergência."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    target_amount = models.DecimalField(max_digits=15, decimal_places=2)
    current_amount = models.DecimalField(
        max_digits=15, decimal_places=2, default=Decimal("0.00")
    )
    target_date = models.DateField(null=True, blank=True)
    reserve_months = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Só na reserva de emergência: meses de custo de vida.",
    )
    reached_on = models.DateField(
        null=True, blank=True, help_text="Dia em que a meta foi alcançada."
    )

    class Meta:
        verbose_name = "Objetivo Financeiro"
        verbose_name_plural = "Objetivos Financeiros"
        constraints = [
            models.UniqueConstraint(
                fields=["family_id"],
                condition=models.Q(reserve_months__isnull=False),
                name="one_reserve_per_family",
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.current_amount}/{self.target_amount})"


class InsurancePolicy(models.Model):
    """Apólices de seguro e proteção patrimonial."""

    class PolicyType(models.TextChoices):
        LIFE = "LIFE", "Vida"
        HOME = "HOME", "Residencial"
        AUTO = "AUTO", "Automóvel"
        HEALTH = "HEALTH", "Saúde"
        OTHER = "OTHER", "Outro"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    type = models.CharField(max_length=16, choices=PolicyType.choices)
    coverage_amount = models.DecimalField(max_digits=15, decimal_places=2)
    monthly_premium = models.DecimalField(max_digits=15, decimal_places=2)
    expiration_date = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = "Apólice de Seguro"
        verbose_name_plural = "Apólices de Seguro"

    def __str__(self) -> str:
        return f"{self.name} ({self.get_type_display()})"
