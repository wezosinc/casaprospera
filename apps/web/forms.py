from django import forms
from django.core.exceptions import ValidationError

from apps.governance.registration import ensure_email_available


class UserRegisterForm(forms.Form):
    first_name = forms.CharField(label="Nome", max_length=150)
    last_name = forms.CharField(label="Sobrenome", max_length=150)
    email = forms.EmailField(label="E-mail (será seu login)")
    family_name = forms.CharField(
        label="Nome do núcleo financeiro",
        max_length=120,
        required=False,
        help_text="Opcional. Padrão: Minhas Finanças",
    )
    password = forms.CharField(label="Senha", widget=forms.PasswordInput, min_length=6)
    confirm_password = forms.CharField(
        label="Confirmar senha", widget=forms.PasswordInput
    )

    def clean_email(self) -> str:
        email = self.cleaned_data["email"].strip().lower()
        ensure_email_available(email)
        return email

    def clean(self):
        cleaned = super().clean()
        pw = cleaned.get("password")
        cpw = cleaned.get("confirm_password")
        if pw and cpw and pw != cpw:
            raise ValidationError("As senhas não coincidem.")
        return cleaned
