from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.forms import AuthenticationForm

from .login_limit import PasswordAttempt


class LimitedLoginMixin:
    """Conta a tentativa antes de conferir a senha."""

    def clean(self):
        username = self.cleaned_data.get("username")
        if username and self.cleaned_data.get("password"):
            self.attempt = PasswordAttempt(self.request, username)
        return super().clean()

    def confirm_login_allowed(self, user):
        # O Django só chega aqui quando a senha está certa.
        self.attempt.succeeded()
        super().confirm_login_allowed(user)


class LoginForm(LimitedLoginMixin, AuthenticationForm):
    """Login dos portais."""

    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Usuário ou senha inválidos.",
    }


class AdminLoginForm(LimitedLoginMixin, AdminAuthenticationForm):
    """Login da administração do Django."""
