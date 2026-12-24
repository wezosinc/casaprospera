"""Cadastro público com confirmação de e-mail."""

import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_decode, urlsafe_base64_encode

from .models import Family, FamilyMember, PendingRegistration

logger = logging.getLogger(__name__)

RESEND_INTERVAL = timedelta(seconds=60)
EMAIL_IN_USE = "Já existe uma conta cadastrada com este e-mail."
INVALID_LINK = "Este link de confirmação é inválido ou expirou."


class RegistrationTokenGenerator(PasswordResetTokenGenerator):
    """Token do link de confirmação; deixa de valer quando a conta é ativada."""

    key_salt = "apps.governance.registration.RegistrationTokenGenerator"

    def _make_hash_value(self, user, timestamp):
        return f"{super()._make_hash_value(user, timestamp)}{user.is_active}"


registration_token = RegistrationTokenGenerator()


class InvalidLinkError(ValidationError):
    """Link inválido, expirado, já usado ou de uma conta que não está pendente."""

    def __init__(self):
        super().__init__(INVALID_LINK)


def _pending_users():
    """Usuários que nunca confirmaram o e-mail nem acessaram o sistema."""
    return get_user_model().objects.filter(
        pending_registration__isnull=False,
        is_active=False,
        last_login__isnull=True,
    )


def ensure_email_available(email: str) -> None:
    """Recusa e-mail de conta existente; cadastro pendente pode ser refeito."""
    in_use = get_user_model().objects.filter(username=email)
    if in_use.exclude(pk__in=_pending_users()).exists():
        raise ValidationError(EMAIL_IN_USE)


def register_pending_user(
    *, email: str, password: str, first_name: str, last_name: str, family_name: str
):
    """Cria o usuário inativo, substituindo um cadastro pendente do mesmo e-mail."""
    try:
        with transaction.atomic():
            # Trava o cadastro anterior para não apagar uma conta recém-confirmada.
            previous = (
                _pending_users()
                .select_for_update(of=("self",))
                .filter(username=email)
                .first()
            )
            if previous is not None:
                previous.delete()
            ensure_email_available(email)
            user = get_user_model().objects.create_user(
                username=email,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                is_active=False,
            )
            PendingRegistration.objects.create(
                user=user, family_name=family_name or "Minhas Finanças"
            )
    except IntegrityError as exc:
        raise ValidationError(EMAIL_IN_USE) from exc
    return user


def send_confirmation(user, build_link) -> bool:
    """Envia o link de confirmação. Retorna False se o envio falhar.

    `build_link(uidb64, token)` devolve o endereço absoluto da confirmação.
    """
    link = build_link(
        urlsafe_base64_encode(force_bytes(user.pk)), registration_token.make_token(user)
    )
    pending = PendingRegistration.objects.filter(user_id=user.pk)
    pending.update(last_sent_at=timezone.now())
    try:
        send_mail(
            subject="Confirme seu e-mail — CasaPróspera",
            message=(
                "Olá!\n\n"
                "Para ativar sua conta no CasaPróspera, abra o link abaixo e informe "
                "a senha escolhida no cadastro:\n\n"
                f"{link}\n\n"
                "Se você não criou esta conta, ignore esta mensagem.\n"
            ),
            from_email=None,
            recipient_list=[user.email],
        )
    except OSError as exc:
        # O texto da exceção pode conter o endereço: registra só o tipo e o código.
        logger.error(
            "Falha ao enviar confirmação de cadastro: %s (código %s)",
            type(exc).__name__,
            getattr(exc, "smtp_code", None) or exc.errno,
        )
        # Libera uma nova tentativa imediata pela página de reenvio.
        pending.update(last_sent_at=None)
        return False
    return True


def resend_confirmation(email: str, build_link) -> None:
    """Reenvia o link apenas a cadastros pendentes, no máximo uma vez por minuto."""
    user = _pending_users().filter(username=email).first()
    if user is None:
        return
    now = timezone.now()
    # O UPDATE condicional garante um único envio entre pedidos simultâneos.
    claimed = PendingRegistration.objects.filter(
        Q(last_sent_at__isnull=True) | Q(last_sent_at__lte=now - RESEND_INTERVAL),
        user_id=user.pk,
    ).update(last_sent_at=now)
    if claimed:
        send_confirmation(user, build_link)


def get_user_for_link(uidb64: str, token: str, *, lock: bool = False):
    """Retorna o usuário pendente do link ou levanta InvalidLinkError."""
    users = _pending_users()
    if lock:
        users = users.select_for_update(of=("self",))
    try:
        user = users.filter(pk=int(urlsafe_base64_decode(uidb64))).first()
    except (ValueError, OverflowError) as exc:
        raise InvalidLinkError() from exc
    if user is None or not registration_token.check_token(user, token):
        raise InvalidLinkError()
    return user


@transaction.atomic
def confirm_registration(*, uidb64: str, token: str, password: str):
    """Ativa a conta e cria seu núcleo, exigindo a senha escolhida no cadastro.

    Sem a senha, o dono do e-mail poderia ativar uma conta criada por outra pessoa.
    """
    user = get_user_for_link(uidb64, token, lock=True)
    if not user.check_password(password):
        raise ValidationError("Senha incorreta. Use a senha escolhida no cadastro.")

    pending = user.pending_registration
    family = Family.objects.create(name=pending.family_name)
    FamilyMember.objects.create(
        family=family,
        user=user,
        role=FamilyMember.Role.ADMIN,
        display_name=user.first_name,
    )
    pending.delete()
    user.is_active = True
    user.save(update_fields=["is_active"])
    return user
