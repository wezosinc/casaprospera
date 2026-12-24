import uuid
from django.db import models


class InstallmentPlan(models.Model):
    """Agrupa compras parceladas em múltiplas transações futuras."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    description = models.CharField(max_length=255)
    total_installments = models.PositiveSmallIntegerField()
    total_amount = models.DecimalField(max_digits=15, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Parcelamento"
        verbose_name_plural = "Parcelamentos"

    def __str__(self) -> str:
        return f"{self.description} ({self.total_installments}x)"


class CreditCardStatement(models.Model):
    """Fatura mensal de um cartão de crédito."""

    class Status(models.TextChoices):
        OPEN = "OPEN", "Aberta"
        CLOSED = "CLOSED", "Fechada"
        PAID = "PAID", "Paga"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account_id = models.UUIDField(db_index=True)
    reference_month = models.DateField(help_text="Primeiro dia do mês de referência.")
    closing_date = models.DateField()
    due_date = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.OPEN)

    class Meta:
        verbose_name = "Fatura de Cartão"
        verbose_name_plural = "Faturas de Cartão"
        constraints = [
            models.UniqueConstraint(
                fields=["account_id", "reference_month"],
                name="unique_statement_per_card_month",
            )
        ]

    def __str__(self) -> str:
        return f"Fatura {self.reference_month:%Y-%m} ({self.get_status_display()})"


class Transaction(models.Model):
    """Fato financeiro (receita, despesa ou transferência)."""

    class Type(models.TextChoices):
        INCOME = "INCOME", "Receita"
        EXPENSE = "EXPENSE", "Despesa"
        TRANSFER = "TRANSFER", "Transferência"

    class Status(models.TextChoices):
        PLANNED = "PLANNED", "Previsto"
        PENDING = "PENDING", "Pendente"
        SETTLED = "SETTLED", "Liquidado"
        OVERDUE = "OVERDUE", "Atrasado"

    class PaymentMethod(models.TextChoices):
        PIX = "PIX", "Pix"
        DEBIT = "DEBIT", "Débito"
        CREDIT = "CREDIT", "Crédito"
        CASH = "CASH", "Dinheiro"
        BOLETO = "BOLETO", "Boleto"
        TRANSFER = "TRANSFER", "Transferência"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    type = models.CharField(max_length=16, choices=Type.choices)
    description = models.CharField(max_length=255)
    total_amount = models.DecimalField(max_digits=15, decimal_places=2)
    competence_date = models.DateField(db_index=True)
    cash_date = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.SETTLED,
    )
    payment_method = models.CharField(
        max_length=16,
        choices=PaymentMethod.choices,
        default=PaymentMethod.PIX,
    )
    installment_plan = models.ForeignKey(
        InstallmentPlan,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transactions",
    )
    statement = models.ForeignKey(
        CreditCardStatement,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="transactions",
    )
    import_key = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_index=True,
        editable=False,
        help_text="Identifica a linha do extrato, mesmo depois de uma edição.",
    )
    created_by_member_id = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Lançamento"
        verbose_name_plural = "Lançamentos"

    def __str__(self) -> str:
        return f"{self.description} ({self.total_amount})"

    @property
    def can_be_deleted(self) -> bool:
        """Pagamento de fatura e compra já paga não podem ser excluídos."""
        return self.statement_id is None or self.status != self.Status.SETTLED


class TransactionEntry(models.Model):
    """Partida contábil invisível vinculando o lançamento a uma conta."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    transaction = models.ForeignKey(
        Transaction,
        on_delete=models.CASCADE,
        related_name="entries",
    )
    account_id = models.UUIDField(db_index=True)
    amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        help_text="Positivo = entrada na conta; Negativo = saída da conta.",
    )

    class Meta:
        verbose_name = "Partida de Lançamento"
        verbose_name_plural = "Partidas de Lançamento"


class TransactionSplit(models.Model):
    """Rateio do lançamento por categoria e/ou responsável."""

    class Nature(models.TextChoices):
        FIXED = "FIXED", "Fixo"
        VARIABLE = "VARIABLE", "Variável"
        EVENTUAL = "EVENTUAL", "Eventual"

    class Priority(models.TextChoices):
        ESSENTIAL = "ESSENTIAL", "Essencial"
        IMPORTANT = "IMPORTANT", "Importante"
        SUPERFLUOUS = "SUPERFLUOUS", "Supérfluo"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    transaction = models.ForeignKey(
        Transaction,
        on_delete=models.CASCADE,
        related_name="splits",
    )
    category_id = models.UUIDField(db_index=True)
    responsible_member_id = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Nulo indica responsabilidade compartilhada.",
    )
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    nature = models.CharField(
        max_length=16,
        choices=Nature.choices,
        default=Nature.VARIABLE,
    )
    priority = models.CharField(
        max_length=16,
        choices=Priority.choices,
        default=Priority.IMPORTANT,
    )

    class Meta:
        verbose_name = "Rateio de Lançamento"
        verbose_name_plural = "Rateios de Lançamento"
