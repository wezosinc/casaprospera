import uuid
from django.conf import settings
from django.db import models


class Family(models.Model):
    """Núcleo familiar ou espaço de gestão financeira (pessoal/familiar)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Família"
        verbose_name_plural = "Famílias"

    def __str__(self) -> str:
        return self.name


class FamilyMember(models.Model):
    """Vínculo de um usuário a uma família com papel de governança."""

    class Role(models.TextChoices):
        ADMIN = "ADMIN", "Administrador"
        MEMBER = "MEMBER", "Membro"
        VIEWER = "VIEWER", "Visualizador"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family = models.ForeignKey(
        Family,
        on_delete=models.CASCADE,
        related_name="members",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="family_memberships",
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    display_name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Membro da Família"
        verbose_name_plural = "Membros da Família"
        constraints = [
            models.UniqueConstraint(
                fields=["family", "user"],
                name="unique_user_per_family",
            )
        ]

    def __str__(self) -> str:
        return f"{self.display_name} ({self.family.name})"
