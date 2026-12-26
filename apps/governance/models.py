import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from .pseudonyms import describe_family, describe_member, mask_email


class Family(models.Model):
    """Núcleo familiar ou espaço de gestão financeira (pessoal/familiar)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Família"
        verbose_name_plural = "Famílias"

    def __str__(self) -> str:
        # Aparece no Admin e nos registros: as telas da família usam o nome.
        return describe_family(self)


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
    last_selected_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Última vez em que a pessoa escolheu esta família nas páginas.",
    )
    removed_at = models.DateTimeField(
        null=True, blank=True, help_text="A conta foi removida; o membro fica sem nome."
    )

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
        return describe_member(self)


class FamilyInvitation(models.Model):
    """Convite para participar de um núcleo financeiro."""

    VALIDITY = timedelta(days=7)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    family = models.ForeignKey(
        Family,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    email = models.EmailField()
    role = models.CharField(
        max_length=16,
        choices=FamilyMember.Role.choices,
        default=FamilyMember.Role.MEMBER,
    )
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sent_family_invitations",
    )
    accepted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Convite de Núcleo"
        verbose_name_plural = "Convites de Núcleo"

    def __str__(self) -> str:
        return f"Convite {mask_email(self.email)} -> {self.family}"

    @property
    def expires_at(self):
        return self.created_at + self.VALIDITY

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at


class PendingRegistration(models.Model):
    """Cadastro cujo e-mail nunca foi confirmado.

    É o que diferencia um cadastro novo de uma conta desativada ou anonimizada,
    que não pode ser reativada pelo link de confirmação.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="pending_registration",
    )
    family_name = models.CharField(max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Cadastro Pendente"
        verbose_name_plural = "Cadastros Pendentes"

    def __str__(self) -> str:
        return f"Cadastro pendente user={self.user_id}"


class LoginAttempt(models.Model):
    """Contagem de senhas erradas e de pedidos de senha nova, sem usuário nem IP."""

    key = models.CharField(max_length=64, unique=True)
    failures = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        verbose_name = "Tentativa de Login"
        verbose_name_plural = "Tentativas de Login"


class AnonymizationLog(models.Model):
    """Registro de auditoria de anonimização irreversível (LGPD), sem PII."""

    class Reason(models.TextChoices):
        USER_REQUEST = "USER_REQUEST", "Solicitação do titular (LGPD)"
        RETENTION_POLICY = "RETENTION_POLICY", "Fim do prazo de retenção"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Só nos registros anteriores ao código; os novos não guardam o número da conta.
    target_user_id = models.IntegerField(null=True, blank=True, db_index=True)
    # O padrão no banco permite voltar à versão anterior, que não conhece este campo.
    target_token = models.CharField(
        max_length=64, blank=True, default="", db_default="", db_index=True
    )
    reason = models.CharField(
        max_length=24,
        choices=Reason.choices,
        default=Reason.USER_REQUEST,
    )
    # Quantos registros saíram, por modelo. Sem nomes nem textos.
    counts = models.JSONField(null=True, blank=True)
    executed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Log de Anonimização"
        verbose_name_plural = "Logs de Anonimização"

    def __str__(self) -> str:
        target = self.target_token or f"user={self.target_user_id}"
        return f"Anonimização {target} ({self.reason})"
