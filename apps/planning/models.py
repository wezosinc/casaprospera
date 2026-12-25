import uuid
from django.conf import settings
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
    """Cofrinho: algo que se quer comprar, com o que já foi guardado para isso.

    Da família (`family_id`) ou só de uma pessoa (`owner`), nunca os dois.
    """

    class Status(models.TextChoices):
        WAITING = "WAITING", "Esperando"
        BOUGHT = "BOUGHT", "Comprado"
        DROPPED = "DROPPED", "Desistiu"

    class Color(models.TextChoices):
        PINK = "PINK", "Rosa"
        GREEN = "GREEN", "Verde"
        BLUE = "BLUE", "Azul"
        PURPLE = "PURPLE", "Roxo"
        AMBER = "AMBER", "Amarelo"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(null=True, blank=True, db_index=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="private_wishes",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    name = models.CharField(max_length=120)
    price = models.DecimalField(max_digits=15, decimal_places=2)
    category_id = models.UUIDField(null=True, blank=True)
    # O dia da criação, para quem não quis esperar.
    wait_until = models.DateField()
    wanted_on = models.DateField(null=True, blank=True)
    color = models.CharField(
        max_length=16, choices=Color.choices, default=Color.PINK, db_default=Color.PINK
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.WAITING)
    decided_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Cofrinho"
        verbose_name_plural = "Cofrinhos"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(family_id__isnull=True, owner__isnull=False)
                | models.Q(family_id__isnull=False, owner__isnull=True),
                name="wish_family_or_person",
            )
        ]

    def __str__(self) -> str:
        # Sem o nome: pode ser só da pessoa.
        return f"Cofrinho {self.id}"

    @property
    def is_private(self) -> bool:
        return self.owner_id is not None

    @property
    def is_open(self) -> bool:
        return self.status == self.Status.WAITING


class WishEntry(models.Model):
    """O que entrou ou saiu do cofrinho. Só anotação: não movimenta contas."""

    class Kind(models.TextChoices):
        IN = "IN", "Guardei"
        OUT = "OUT", "Tirei"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wish = models.ForeignKey(Wish, on_delete=models.CASCADE, related_name="entries")
    date = models.DateField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    note = models.CharField(max_length=200, blank=True)
    transaction_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Registro do cofrinho"
        verbose_name_plural = "Registros dos cofrinhos"

    def __str__(self) -> str:
        return f"Registro {self.id}"

    @property
    def signed_amount(self):
        return self.amount if self.kind == self.Kind.IN else -self.amount


class WishPath(models.Model):
    """Caminho para comparar. As taxas são sempre digitadas pela pessoa."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    wish = models.ForeignKey(Wish, on_delete=models.CASCADE, related_name="paths")
    name = models.CharField(max_length=120)
    rate = models.DecimalField(max_digits=5, decimal_places=2, help_text="% por mês.")
    low_rate = models.DecimalField(max_digits=5, decimal_places=2, help_text="% por mês.")
    loss_percent = models.DecimalField(max_digits=5, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Caminho do cofrinho"
        verbose_name_plural = "Caminhos dos cofrinhos"

    def __str__(self) -> str:
        return f"Caminho {self.id}"
