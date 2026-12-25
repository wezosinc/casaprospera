import uuid

from django.conf import settings
from django.db import models


class Dream(models.Model):
    """Algo que a pessoa ou a família quer viver, com o ano em que imagina.

    Da família (`family_id`) ou só de uma pessoa (`owner`), nunca os dois. O sonho
    só da pessoa não depende de família: continua com ela se ela sair de uma.
    """

    class Area(models.TextChoices):
        HOME = "HOME", "Casa"
        FAMILY = "FAMILY", "Família"
        CAREER = "CAREER", "Carreira"
        GROWTH = "GROWTH", "Aprender e crescer"
        HEALTH = "HEALTH", "Saúde"
        TRAVEL = "TRAVEL", "Viagens"
        MONEY = "MONEY", "Dinheiro"
        OTHER = "OTHER", "Outro"

    class Color(models.TextChoices):
        GREEN = "GREEN", "Verde"
        BLUE = "BLUE", "Azul"
        PURPLE = "PURPLE", "Roxo"
        PINK = "PINK", "Rosa"
        AMBER = "AMBER", "Amarelo"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family_id = models.UUIDField(null=True, blank=True, db_index=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="dreams",
    )
    title = models.CharField(max_length=120)
    why = models.CharField(max_length=500, blank=True)
    starting_point = models.CharField(max_length=500, blank=True)
    area = models.CharField(max_length=16, choices=Area.choices)
    icon = models.CharField(max_length=16, blank=True)
    color = models.CharField(max_length=16, choices=Color.choices, default=Color.GREEN)
    target_year = models.PositiveSmallIntegerField()
    amount = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    goal_id = models.UUIDField(null=True, blank=True)
    achieved_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Sonho"
        verbose_name_plural = "Sonhos"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(family_id__isnull=True, owner__isnull=False)
                | models.Q(family_id__isnull=False, owner__isnull=True),
                name="dream_family_or_person",
            )
        ]

    def __str__(self) -> str:
        # Sem o título: um sonho só da pessoa não deve aparecer em registros.
        return f"Sonho {self.id}"

    @property
    def is_private(self) -> bool:
        return self.owner_id is not None


class DreamStep(models.Model):
    """Etapa no caminho de um sonho. Segue a visibilidade dele."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    dream = models.ForeignKey(Dream, on_delete=models.CASCADE, related_name="steps")
    name = models.CharField(max_length=120)
    target_year = models.PositiveSmallIntegerField()
    goal_id = models.UUIDField(null=True, blank=True)
    done_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Etapa de sonho"
        verbose_name_plural = "Etapas de sonhos"

    def __str__(self) -> str:
        return f"Etapa {self.id}"


class MomentNote(models.Model):
    """Anotação da pessoa sobre o momento dela; só ela vê, até compartilhar."""

    class Kind(models.TextChoices):
        STRENGTH = "STRENGTH", "Pontos fortes"
        IMPROVE = "IMPROVE", "Pontos a melhorar"
        OPPORTUNITY = "OPPORTUNITY", "Oportunidades"
        RISK = "RISK", "O que pode atrapalhar"
        GROWTH = "GROWTH", "Crescimento pessoal"
        SUPPORT = "SUPPORT", "Apoios"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="moment_notes"
    )
    # Família com quem foi compartilhada; vazio, só a pessoa vê.
    shared_family_id = models.UUIDField(null=True, blank=True, db_index=True)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    text = models.CharField(max_length=300)
    plan = models.CharField(max_length=300, blank=True)
    dream = models.ForeignKey(
        Dream, on_delete=models.SET_NULL, null=True, blank=True, related_name="notes"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Anotação do momento"
        verbose_name_plural = "Anotações do momento"

    def __str__(self) -> str:
        return f"Anotação {self.id}"


class LifeProfile(models.Model):
    """Ano de nascimento, para mostrar a idade na linha da vida da família."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="life_profile"
    )
    birth_year = models.PositiveSmallIntegerField()

    class Meta:
        verbose_name = "Ano de nascimento"
        verbose_name_plural = "Anos de nascimento"
