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
    import_id = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        editable=False,
        help_text="Importação de extrato que criou o lançamento.",
    )
    version = models.PositiveIntegerField(
        default=1,
        editable=False,
        help_text="Aumenta a cada mudança, para uma edição não desfazer outra.",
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

    @property
    def is_installment(self) -> bool:
        """Parcela de uma compra dividida em duas ou mais vezes."""
        return (
            self.installment_plan is not None
            and self.installment_plan.total_installments > 1
        )

    @property
    def editable_fields(self) -> frozenset[str]:
        """Campos que podem mudar sem desfazer faturas, parcelas ou rateios."""
        fields = {"description"}
        if self.type == self.Type.TRANSFER:
            return frozenset(fields)
        has_one_split = self.splits.count() == 1
        if self.type == self.Type.EXPENSE and has_one_split:
            fields.add("own_need")
        if not self.can_be_deleted:
            return frozenset(fields)
        if self.statement_id is None:
            fields.add("competence_date")
            if has_one_split:
                fields |= {"tx_type", "account_id", "category_id", "amount"}
            return frozenset(fields)
        if has_one_split:
            fields.add("category_id")
        if not self.is_installment:
            fields.add("competence_date")
            if has_one_split:
                fields.add("amount")
        return frozenset(fields)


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
    own_need = models.CharField(
        max_length=16,
        choices=[("ESSENTIAL", "Preciso"), ("SUPERFLUOUS", "Quero")],
        blank=True,
        default="",
        # O padrão também no banco: uma versão anterior grava sem conhecer o campo.
        db_default="",
        help_text="Só quando a pessoa marca este gasto; vazio usa a marca da categoria.",
    )

    class Meta:
        verbose_name = "Rateio de Lançamento"
        verbose_name_plural = "Rateios de Lançamento"


class TransactionChange(models.Model):
    """Edição de um lançamento, com os valores de antes e depois."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    transaction = models.ForeignKey(
        Transaction,
        on_delete=models.CASCADE,
        related_name="changes",
    )
    # Só o identificador: o nome continua no cadastro e some com a anonimização.
    member_id = models.UUIDField()
    items = models.JSONField(help_text='Lista de {"field", "old", "new"}.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Alteração de Lançamento"
        verbose_name_plural = "Alterações de Lançamento"
        ordering = ["-created_at", "id"]


class BalanceCheck(models.Model):
    """Saldo real de uma conta em um dia, para comparar com o do sistema."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    account_id = models.UUIDField()
    date = models.DateField()
    bank_balance = models.DecimalField(max_digits=15, decimal_places=2)
    created_by_member_id = models.UUIDField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Conferência de saldo"
        verbose_name_plural = "Conferências de saldo"
        constraints = [
            models.UniqueConstraint(
                fields=["account_id", "date"], name="one_balance_check_per_day"
            )
        ]

    def __str__(self) -> str:
        return f"{self.date:%d/%m/%Y}: {self.bank_balance}"
