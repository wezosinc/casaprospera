"""Aniversários e presentes: datas, ideias e o que já foi comprado.

Guarda dados de outras pessoas: só o necessário, e nenhum `__str__` mostra nomes.
"""

import uuid

from django.conf import settings
from django.db import models


class GiftDate(models.Model):
    """Aniversário ou outra data. Da família (`family_id`) ou só de alguém (`owner`)."""

    class Kind(models.TextChoices):
        BIRTHDAY = "BIRTHDAY", "Aniversário"
        OTHER = "OTHER", "Outra data"

    class Repeats(models.TextChoices):
        YEARLY = "YEARLY", "Todo ano, no mesmo dia"
        ONCE = "ONCE", "Uma vez só"
        MOTHERS_DAY = "MOTHERS_DAY", "Todo ano, no 2º domingo de maio"
        FATHERS_DAY = "FATHERS_DAY", "Todo ano, no 2º domingo de agosto"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(null=True, blank=True, db_index=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="private_gift_dates",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Pessoas da família que não podem saber desta data.
    hidden_from = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    name = models.CharField(max_length=120)
    relationship = models.CharField(max_length=60, blank=True)
    repeats = models.CharField(max_length=16, choices=Repeats.choices, default=Repeats.YEARLY)
    # Vazios quando a data é um domingo que muda a cada ano.
    day = models.PositiveSmallIntegerField(null=True, blank=True)
    month = models.PositiveSmallIntegerField(null=True, blank=True)
    # Ano em que nasceu (opcional) ou o ano de uma data que acontece uma vez só.
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    planned_amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    # Vazio: vale o prazo geral da pessoa.
    notice_days = models.PositiveSmallIntegerField(null=True, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    # Código da sugestão pronta que originou a data, para não a oferecer de novo.
    suggestion = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Data de presente"
        verbose_name_plural = "Datas de presente"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(family_id__isnull=True, owner__isnull=False)
                | models.Q(family_id__isnull=False, owner__isnull=True),
                name="gift_date_family_or_person",
            )
        ]

    def __str__(self) -> str:
        return f"Data de presente {self.id}"

    @property
    def is_private(self) -> bool:
        return self.owner_id is not None

    @property
    def is_birthday(self) -> bool:
        return self.kind == self.Kind.BIRTHDAY


class Gift(models.Model):
    """Ideia de presente ou presente comprado. Comprado, vale para um ano."""

    class Status(models.TextChoices):
        IDEA = "IDEA", "Ideia"
        BOUGHT = "BOUGHT", "Comprado"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    date = models.ForeignKey(GiftDate, on_delete=models.CASCADE, related_name="gifts")
    # Em datas como o Natal, para quem é: uma das pessoas com aniversário cadastrado.
    person = models.ForeignKey(
        GiftDate, on_delete=models.SET_NULL, null=True, blank=True, related_name="other_gifts"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Surpresa: pessoas da família que não podem saber deste presente.
    hidden_from = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+", blank=True)
    title = models.CharField(max_length=160)
    link = models.CharField(max_length=500, blank=True)
    price = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IDEA)
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    bought_on = models.DateField(null=True, blank=True)
    # Hora em que foi marcado: a última compra diz se ainda falta algo.
    marked_at = models.DateTimeField(null=True, blank=True)
    more_to_buy = models.BooleanField(default=False)
    transaction_id = models.UUIDField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Presente"
        verbose_name_plural = "Presentes"

    def __str__(self) -> str:
        return f"Presente {self.id}"

    @property
    def is_bought(self) -> bool:
        return self.status == self.Status.BOUGHT


class SkippedYear(models.Model):
    """Ano em que não haverá presente nesta data."""

    date = models.ForeignKey(GiftDate, on_delete=models.CASCADE, related_name="skipped")
    year = models.PositiveSmallIntegerField()

    class Meta:
        verbose_name = "Ano sem presente"
        verbose_name_plural = "Anos sem presente"
        constraints = [
            models.UniqueConstraint(fields=["date", "year"], name="unique_gift_skipped_year")
        ]


class DismissedNotice(models.Model):
    """Aviso que uma pessoa dispensou neste ano. Para as outras, ele continua."""

    date = models.ForeignKey(GiftDate, on_delete=models.CASCADE, related_name="dismissed")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    year = models.PositiveSmallIntegerField()

    class Meta:
        verbose_name = "Aviso dispensado"
        verbose_name_plural = "Avisos dispensados"
        constraints = [
            models.UniqueConstraint(
                fields=["date", "user", "year"], name="unique_gift_dismissed_notice"
            )
        ]


class GiftSettings(models.Model):
    """Preferências de cada pessoa. Só ela vê."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="gift_settings"
    )
    notice_days = models.PositiveSmallIntegerField(default=30)
    saved_amount = models.DecimalField(max_digits=15, decimal_places=2, default=0)

    class Meta:
        verbose_name = "Preferência de presentes"
        verbose_name_plural = "Preferências de presentes"
