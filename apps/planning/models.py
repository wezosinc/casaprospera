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


class AnnualBill(models.Model):
    """Conta que vem uma vez por ano, como IPVA, IPTU ou seguro."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    saved_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        default=0,
        help_text="Quanto já foi separado; informado à mão.",
    )
    category_id = models.UUIDField(db_index=True)
    next_due = models.DateField(help_text="Primeiro dia do mês do próximo vencimento.")

    class Meta:
        verbose_name = "Conta anual"
        verbose_name_plural = "Contas anuais"

    def __str__(self) -> str:
        return f"{self.name} ({self.next_due:%m/%Y})"


class AnnualBillPayment(models.Model):
    """Lançamento que pagou uma conta anual; fica fora da média mensal."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    bill = models.ForeignKey(AnnualBill, on_delete=models.CASCADE, related_name="payments")
    due_month = models.DateField()
    transaction_id = models.UUIDField(unique=True)

    class Meta:
        verbose_name = "Pagamento de conta anual"
        verbose_name_plural = "Pagamentos de contas anuais"


class Wish(models.Model):
    """Algo que a família quer comprar, com um tempo de espera antes de decidir."""

    class Status(models.TextChoices):
        WAITING = "WAITING", "Esperando"
        BOUGHT = "BOUGHT", "Comprado"
        DROPPED = "DROPPED", "Desistiu"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(db_index=True)
    name = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=15, decimal_places=2)
    category_id = models.UUIDField(null=True, blank=True)
    wait_until = models.DateField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.WAITING)
    decided_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Quero comprar"
        verbose_name_plural = "Quero comprar"

    def __str__(self) -> str:
        return f"{self.name} ({self.price})"
