import hashlib
import hmac
import os
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from .models import AnonymizationLog, FamilyInvitation, FamilyMember


def pseudonymize_id(entity_type: str, identifier: object) -> str:
    """Gera token determinístico HMAC-SHA256 para logs e analytics sem expor PII."""
    key = os.environ.get("PSEUDONYMIZATION_KEY", settings.SECRET_KEY).encode("utf-8")
    msg = f"{entity_type}:{identifier}".encode("utf-8")
    digest = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return f"{entity_type}_{digest[:16]}"


def mask_email(email: str) -> str:
    """Pseudonimização de e-mail para logs e visões de terceiros."""
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain[:1]}***"


def mask_name(name: str) -> str:
    """Pseudonimização de nome para visões de terceiros."""
    parts = (name or "").strip().split()
    if not parts:
        return "***"
    return " ".join(f"{p[:1]}***" for p in parts)


@transaction.atomic
def anonymize_user(
    *,
    user_id: int,
    reason: str = AnonymizationLog.Reason.USER_REQUEST,
) -> AnonymizationLog:
    """Anonimiza irreversivelmente um usuário (LGPD) preservando a integridade contábil."""
    User = get_user_model()
    user = User.objects.select_for_update().get(id=user_id)

    user.is_active = False
    user.username = f"anon_{uuid.uuid4().hex[:12]}"
    user.email = ""
    user.first_name = "Usuário"
    user.last_name = "Anonimizado"
    user.set_unusable_password()
    user.save()

    FamilyMember.objects.filter(user_id=user_id).update(
        display_name="Membro Anonimizado"
    )
    FamilyInvitation.objects.filter(
        invited_by_id=user_id, accepted_at__isnull=True
    ).delete()

    return AnonymizationLog.objects.create(
        target_user_id=user_id,
        reason=reason,
    )
