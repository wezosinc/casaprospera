"""Troca de senha por link enviado ao e-mail ("Esqueci minha senha")."""

import logging
from datetime import timedelta
from threading import Thread

from django.contrib.auth.forms import PasswordResetForm
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.mail import EmailMessage
from django.template.loader import render_to_string
from django.utils.http import base36_to_int

from .login_limit import TooManyAttemptsError, build_key, count_attempt
from .pseudonyms import USER, pseudonymize_id

logger = logging.getLogger(__name__)

LINK_VALIDITY = timedelta(hours=1)
EMAILS_PER_HOUR = 3


class ResetTokenGenerator(PasswordResetTokenGenerator):
    """Link de uso único, com prazo menor que o da confirmação de cadastro.

    PASSWORD_RESET_TIMEOUT vale para os dois; por isso o prazo fica aqui.
    """

    key_salt = "apps.governance.password_reset.ResetTokenGenerator"

    def _make_hash_value(self, user, timestamp):
        return f"{super()._make_hash_value(user, timestamp)}{user.is_active}"

    def check_token(self, user, token):
        if not super().check_token(user, token):
            return False
        created = base36_to_int(token.split("-")[0])
        age = self._num_seconds(self._now()) - created
        return age <= LINK_VALIDITY.total_seconds()


reset_token = ResetTokenGenerator()


def _deliver(message: EmailMessage, user_token: str) -> None:
    try:
        message.send()
    except Exception as exc:
        # O texto da exceção pode conter o endereço: registra só o tipo e o código.
        logger.error(
            "Falha ao enviar link de senha de %s: %s (código %s)",
            user_token,
            type(exc).__name__,
            getattr(exc, "smtp_code", None) or getattr(exc, "errno", None),
        )


class ResetRequestForm(PasswordResetForm):
    """Envia o link às contas ativas do e-mail, sem revelar se elas existem."""

    def send_mail(
        self, subject_template_name, email_template_name, context, from_email, to_email,
        html_email_template_name=None,
    ):
        key = build_key("reset", str(context["user"].pk))
        try:
            count_attempt({key: EMAILS_PER_HOUR}, period=timedelta(hours=1))
        except TooManyAttemptsError:
            return
        message = EmailMessage(
            subject=render_to_string(subject_template_name, context).strip(),
            body=render_to_string(email_template_name, context),
            from_email=from_email,
            to=[to_email],
        )
        user_token = pseudonymize_id(USER, context["user"].pk)
        # Em segundo plano, para a demora do envio não revelar que a conta existe.
        Thread(target=_deliver, args=(message, user_token)).start()
