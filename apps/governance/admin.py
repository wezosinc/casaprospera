import copy

from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import UserChangeForm
from django.db.models import Q
from django.template.response import TemplateResponse
from django.utils.html import escape

from .forms import AdminLoginForm
from .models import Family, FamilyMember
from .pseudonyms import (
    FAMILY,
    MEMBER,
    TOKEN,
    USER,
    mask_email,
    mask_login,
    mask_name,
    pseudonymize_id,
    token_matches,
)

User = get_user_model()

admin.site.login_form = AdminLoginForm


class CorrectionForm(forms.ModelForm):
    """Corrige um nome ou e-mail sem mostrar o atual.

    O campo de verdade não faz parte do formulário, então o texto mascarado nunca é
    gravado no lugar dele: vazio mantém o que está guardado.
    """

    # Campo de correção -> campo do modelo
    corrections: dict[str, str] = {}
    required_on_add: tuple[str, ...] = ()
    can_correct = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        is_new = self.instance._state.adding
        for name in self.corrections:
            field = self.fields[name]
            field.required = is_new and name in self.required_on_add
            # O Django ignora o que for enviado em um campo desligado.
            field.disabled = not is_new and not self.can_correct
            if not is_new:
                field.help_text = (
                    "Deixe vazio para manter o atual."
                    if self.can_correct
                    else "Só um superusuário pode corrigir."
                )

    def clean(self):
        cleaned = super().clean()
        for name, attribute in self.corrections.items():
            value = cleaned.get(name)
            if not value:
                continue
            if "***" in value:
                self.add_error(name, "Escreva o texto completo, sem asteriscos.")
            else:
                setattr(self.instance, attribute, value)
        return cleaned


class MemberForm(CorrectionForm):
    new_display_name = forms.CharField(label="Nome novo", max_length=120)
    corrections = {"new_display_name": "display_name"}
    required_on_add = ("new_display_name",)


class FamilyForm(CorrectionForm):
    new_name = forms.CharField(label="Nome novo", max_length=120)
    corrections = {"new_name": "name"}
    required_on_add = ("new_name",)


class UserForm(CorrectionForm, UserChangeForm):
    new_email = forms.EmailField(label="E-mail novo", max_length=150)
    new_first_name = forms.CharField(label="Nome novo", max_length=150)
    new_last_name = forms.CharField(label="Sobrenome novo", max_length=150)
    corrections = {
        "new_email": "email",
        "new_first_name": "first_name",
        "new_last_name": "last_name",
    }

    def clean_new_email(self):
        email = self.cleaned_data["new_email"].lower()
        in_use = User.objects.filter(Q(username__iexact=email) | Q(email__iexact=email))
        if email and in_use.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Já existe uma conta com este e-mail.")
        return email

    def clean(self):
        # Nas contas criadas pelo cadastro, a pessoa entra com o e-mail.
        email_is_login = "@" in self.instance.username
        cleaned = super().clean()
        if cleaned.get("new_email") and email_is_login:
            self.instance.username = cleaned["new_email"]
        return cleaned


class PrivateAdminMixin:
    """Mostra código e máscara, e aceita o código na busca."""

    token_kind = ""

    @admin.display(description="Código")
    def token(self, obj):
        if obj is None or obj._state.adding:
            return "-"
        return pseudonymize_id(self.token_kind, obj.pk)

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        if issubclass(form, CorrectionForm):
            form.can_correct = request.user.is_superuser
        return form

    def get_search_results(self, request, queryset, search_term):
        term = search_term.strip()
        if not TOKEN.fullmatch(term):
            return super().get_search_results(request, queryset, search_term)
        # O código não pode ser desfeito: é calculado para cada registro e comparado.
        found = [
            pk
            for pk in queryset.order_by().values_list("pk", flat=True)
            if token_matches(term, self.token_kind, pk)
        ]
        return queryset.filter(pk__in=found), False


class FamilyMemberInline(admin.TabularInline):
    model = FamilyMember
    form = MemberForm
    extra = 1
    fields = ("masked_name", "new_display_name", "user", "role")
    readonly_fields = ("masked_name",)

    @admin.display(description="Nome")
    def masked_name(self, obj):
        return mask_name(obj.display_name) if obj and obj.display_name else "-"

    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)
        formset.form.can_correct = request.user.is_superuser
        return formset


@admin.register(Family)
class FamilyAdmin(PrivateAdminMixin, admin.ModelAdmin):
    token_kind = FAMILY
    form = FamilyForm
    list_display = ("token", "masked_name", "created_at")
    search_fields = ("name",)
    fields = ("token", "masked_name", "new_name")
    readonly_fields = ("token", "masked_name")
    inlines = [FamilyMemberInline]

    @admin.display(description="Nome")
    def masked_name(self, obj):
        return mask_name(obj.name) if obj and obj.name else "-"


@admin.register(FamilyMember)
class FamilyMemberAdmin(PrivateAdminMixin, admin.ModelAdmin):
    token_kind = MEMBER
    form = MemberForm
    list_display = ("token", "masked_name", "family", "user", "role", "created_at")
    list_filter = ("role", "family")
    list_select_related = ("family", "user")
    search_fields = ("display_name", "user__username")
    fields = (
        "token",
        "masked_name",
        "new_display_name",
        "family",
        "user",
        "role",
        "last_selected_at",
    )
    readonly_fields = ("token", "masked_name")

    @admin.display(description="Nome")
    def masked_name(self, obj):
        return mask_name(obj.display_name) if obj and obj.display_name else "-"


# Importar o Admin de usuários do Django já o registrou.
admin.site.unregister(User)


@admin.register(User)
class PrivateUserAdmin(PrivateAdminMixin, UserAdmin):
    token_kind = USER
    form = UserForm
    list_display = (
        "token",
        "masked_login",
        "masked_email",
        "masked_name",
        "is_active",
        "is_staff",
        "last_login",
    )
    ordering = ("pk",)
    readonly_fields = ("token", "masked_login", "masked_email", "masked_name")
    fieldsets = (
        (None, {"fields": (*readonly_fields, "password")}),
        (
            "Corrigir dados",
            {
                "fields": ("new_email", "new_first_name", "new_last_name"),
                "description": "Se a pessoa entra com o e-mail, o login muda junto.",
            },
        ),
        *UserAdmin.fieldsets[2:],
    )

    @admin.display(description="Usuário")
    def masked_login(self, obj):
        return mask_login(obj.get_username())

    @admin.display(description="E-mail")
    def masked_email(self, obj):
        return mask_email(obj.email) if obj.email else "-"

    @admin.display(description="Nome")
    def masked_name(self, obj):
        return mask_name(obj.get_full_name()) if obj.get_full_name() else "-"

    def user_change_password(self, request, id, form_url=""):
        response = super().user_change_password(request, id, form_url)
        if isinstance(response, TemplateResponse):
            # A página do Django escreve o login no título e em um campo escondido.
            user = response.context_data["original"]
            shown = copy.copy(user)
            shown.username = mask_login(user.get_username())
            response.context_data["original"] = shown
            response.context_data["title"] = f"Trocar a senha: {escape(user)}"
        return response
