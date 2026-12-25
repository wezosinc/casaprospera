"""Zona de combate: o que se quer comprar e o investimento acompanhado à mão.

Módulo à parte: nada aqui é usado por outro módulo, a não ser por `links.py`.
"""

import uuid

from django.conf import settings
from django.db import models


class DailyItem(models.Model):
    """Algo que se quer comprar. Da família (`family_id`) ou só de alguém (`owner`)."""

    class Color(models.TextChoices):
        GREEN = "GREEN", "Verde"
        BLUE = "BLUE", "Azul"
        PURPLE = "PURPLE", "Roxo"
        PINK = "PINK", "Rosa"
        AMBER = "AMBER", "Amarelo"

    class ReturnPeriod(models.TextChoices):
        TOTAL = "TOTAL", "no total"
        MONTH = "MONTH", "ao mês"

    class PaysWith(models.TextChoices):
        ALL = "ALL", "Tudo o que eu tiver investido"
        RESULT = "RESULT", "Só o lucro, parando nos aportes do plano"
        RESULT_MORE = "RESULT_MORE", "Só o lucro, continuando a aportar"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(null=True, blank=True, db_index=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="daily_items",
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
    wanted_on = models.DateField(null=True, blank=True)
    # Planejamento, todo digitado pela pessoa: total dividido em aportes mensais.
    planned_total = models.DecimalField(
        max_digits=15, decimal_places=2, null=True, blank=True
    )
    planned_count = models.PositiveSmallIntegerField(null=True, blank=True)
    planned_monthly = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Se a pessoa disse quanto por mês; o último aporte leva o resto.",
    )
    planned_from = models.DateField(null=True, blank=True, help_text="Mês do primeiro aporte.")
    expected_return = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True, help_text="Em %."
    )
    return_period = models.CharField(
        max_length=16,
        choices=ReturnPeriod.choices,
        default=ReturnPeriod.TOTAL,
        db_default=ReturnPeriod.TOTAL,
    )
    pays_with = models.CharField(
        max_length=16, choices=PaysWith.choices, default=PaysWith.ALL, db_default=PaysWith.ALL
    )
    # Para onde o investimento vai no fim: outro objetivo ou um destino escrito.
    next_item = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    next_goal = models.CharField(max_length=120, blank=True, default="", db_default="")
    closed_on = models.DateField(null=True, blank=True, help_text="Encerrado sem comprar.")
    icon = models.CharField(max_length=16, default="sacola")
    color = models.CharField(max_length=16, choices=Color.choices, default=Color.GREEN)
    bought_on = models.DateField(null=True, blank=True)
    used_amount = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Quanto do que estava investido foi usado na compra.",
    )
    transaction_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Item da Zona de combate"
        verbose_name_plural = "Itens da Zona de combate"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(family_id__isnull=True, owner__isnull=False)
                | models.Q(family_id__isnull=False, owner__isnull=True),
                name="daily_item_family_or_person",
            )
        ]

    def __str__(self) -> str:
        # Sem o nome: pode ser só da pessoa.
        return f"Item {self.id}"

    @property
    def is_private(self) -> bool:
        return self.owner_id is not None

    @property
    def finished_on(self):
        return self.bought_on or self.closed_on


class DailyInstallment(models.Model):
    """Aporte planejado: M1, M2, M3… Fica feito quando há um lançamento ligado a ele."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(DailyItem, on_delete=models.CASCADE, related_name="installments")
    number = models.PositiveSmallIntegerField()
    date = models.DateField()
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    is_extra = models.BooleanField(
        default=False, db_default=False, help_text="Depois do plano, até o lucro pagar."
    )

    class Meta:
        verbose_name = "Aporte planejado da Zona de combate"
        verbose_name_plural = "Aportes planejados da Zona de combate"
        ordering = ("number",)
        constraints = [
            models.UniqueConstraint(
                fields=("item", "number"), name="daily_installment_once_per_item"
            )
        ]

    def __str__(self) -> str:
        return f"Aporte {self.id}"


class DailyInvestment(models.Model):
    """Onde está o dinheiro de um item, com o nome que a pessoa quiser."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(DailyItem, on_delete=models.CASCADE, related_name="investments")
    name = models.CharField(max_length=120)
    place = models.CharField(max_length=120, blank=True)
    note = models.CharField(max_length=300, blank=True)
    account_id = models.UUIDField(
        null=True, blank=True, help_text="Conta que já tem este dinheiro no saldo."
    )
    asset_id = models.UUIDField(
        null=True, blank=True, help_text="Investimento da família, no lugar de lançar aqui."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Investimento da Zona de combate"
        verbose_name_plural = "Investimentos da Zona de combate"
        ordering = ("created_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("item", "asset_id"), name="daily_asset_once_per_item"
            )
        ]

    def __str__(self) -> str:
        return f"Investimento {self.id}"


class DailyEntry(models.Model):
    """Lançamento manual. Não movimenta contas."""

    class Kind(models.TextChoices):
        # Para criar outro tipo: aqui e o sinal dele em SIGNS.
        APPLIED = "APPLIED", "Coloquei"
        GAIN = "GAIN", "Ganhei"
        LOSS = "LOSS", "Perdi"
        FEE = "FEE", "Paguei taxa"
        WITHDRAWN = "WITHDRAWN", "Retirei"
        # Só o botão "Redirecionar" cria estes dois.
        MOVED_OUT = "MOVED_OUT", "Redirecionado para"
        MOVED_IN = "MOVED_IN", "Redirecionado de"

    # O que cada tipo faz com o total.
    SIGNS = {
        Kind.APPLIED: 1,
        Kind.GAIN: 1,
        Kind.LOSS: -1,
        Kind.FEE: -1,
        Kind.WITHDRAWN: -1,
        Kind.MOVED_OUT: -1,
        Kind.MOVED_IN: 1,
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    investment = models.ForeignKey(
        DailyInvestment, on_delete=models.CASCADE, related_name="entries"
    )
    date = models.DateField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    note = models.CharField(max_length=200, blank=True)
    new_value = models.DecimalField(
        max_digits=15,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Total informado, quando o ganho ou a perda saiu da diferença.",
    )
    is_purchase = models.BooleanField(default=False)
    installment = models.OneToOneField(
        DailyInstallment,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="entry",
    )
    move_id = models.UUIDField(
        null=True, blank=True, db_index=True, help_text="Une a saída e a entrada do redirecionado."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Lançamento da Zona de combate"
        verbose_name_plural = "Lançamentos da Zona de combate"

    def __str__(self) -> str:
        return f"Lançamento {self.id}"

    @property
    def signed_amount(self):
        return self.SIGNS[self.kind] * self.amount
