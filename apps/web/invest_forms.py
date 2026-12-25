"""Formulários de investimentos e outros bens."""

from uuid import UUID

from django import forms

from apps.wealth.models import Asset, AssetMovement

from .forms import ERRORS, DayField
from .pillar_forms import TokenForm, _money_field, _optional_money


def _text(label, size, *, required=False, placeholder=""):
    return forms.CharField(
        label=label,
        max_length=size,
        required=required,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": placeholder} if placeholder else {}),
    )


class InvestmentForm(TokenForm):
    name = _text("Nome", 120, required=True, placeholder="Ex.: Tesouro da reserva")
    kind = forms.ChoiceField(
        label="Tipo",
        choices=[("", "Escolha o tipo"), *Asset.InvestmentKind.choices],
        error_messages={**ERRORS, "invalid_choice": "Escolha o tipo."},
    )
    institution = _text("Onde está (opcional)", 120, placeholder="Banco ou corretora")
    applied_on = DayField(label="Quando aplicou")
    applied = _optional_money("Quanto aplicou nesse dia (R$)")
    value = _optional_money("Quanto vale hoje (R$)", zero=True)
    liquidity = forms.ChoiceField(
        label="Dá para resgatar rápido?",
        required=False,
        choices=[("", "Não sei"), *Asset.Liquidity.choices],
        error_messages={"invalid_choice": "Escolha uma das opções."},
    )
    available_from = DayField(label="A partir de quando (se houver data)", required=False)
    purpose = forms.ChoiceField(
        label="Para que serve? (opcional)",
        required=False,
        error_messages={"invalid_choice": "Meta ou sonho não encontrado nesta família."},
    )
    account_id = forms.ChoiceField(
        label="Este dinheiro já está em uma conta cadastrada?",
        required=False,
        error_messages={"invalid_choice": "Conta não encontrada nesta família."},
    )
    code = _text("Código do investimento (opcional)", 40)

    def __init__(self, *args, accounts, goals, dreams, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account_id"].choices = [
            ("", "Não: somar ao patrimônio"),
            *((str(a.id), f"Sim, em {a.name}: não somar de novo") for a in accounts),
        ]
        self.fields["purpose"].choices = [
            ("", "Nada em especial"),
            *((f"goal:{goal.id}", f"Meta: {goal.name}") for goal in goals),
            *((f"dream:{dream.id}", f"Sonho: {dream.title}") for dream in dreams),
        ]
        if editing:
            for name in ("applied_on", "applied", "value"):
                del self.fields[name]

    def clean(self):
        cleaned = super().clean()
        if "value" in self.fields and not self.errors:
            if cleaned["applied"] is None and cleaned["value"] is None:
                self.add_error("applied", "Informe quanto aplicou ou quanto vale hoje.")
        is_date = cleaned.get("liquidity") == Asset.Liquidity.DATE
        if is_date and not cleaned.get("available_from") and "available_from" not in self.errors:
            self.add_error("available_from", "Informe a data.")
        if not is_date:
            cleaned["available_from"] = None
        return cleaned

    def clean_account_id(self):
        value = self.cleaned_data["account_id"]
        return UUID(value) if value else None


class GoodForm(TokenForm):
    name = _text("Nome", 120, required=True, placeholder="Ex.: Carro da família")
    type = forms.ChoiceField(
        label="Tipo",
        choices=[
            ("", "Escolha o tipo"),
            *(c for c in Asset.AssetType.choices if c[0] != Asset.AssetType.INVESTMENT),
        ],
        error_messages={**ERRORS, "invalid_choice": "Escolha o tipo."},
    )
    value = _money_field("Quanto vale, mais ou menos (R$)")
    value_on = DayField(label="Valor de que dia")

    def __init__(self, *args, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if editing:
            del self.fields["value"], self.fields["value_on"]


class AssetValueForm(TokenForm):
    value = _optional_money("Quanto vale (R$)", zero=True)
    day = DayField(label="Valor de que dia")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["value"].required = True


class AssetMovementForm(TokenForm):
    kind = forms.ChoiceField(
        label="O que aconteceu",
        choices=[("", "Escolha"), *AssetMovement.Kind.choices],
        error_messages={**ERRORS, "invalid_choice": "Escolha uma das opções."},
    )
    day = DayField(label="Data")
    amount = _optional_money("Valor (R$)")
    transaction_id = forms.ChoiceField(
        label="Lançamento que já existe (opcional)",
        required=False,
        error_messages={"invalid_choice": "Lançamento não encontrado. Escolha de novo."},
    )
    closed = forms.BooleanField(label="Resgatei tudo", required=False)

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["transaction_id"].choices = [("", "Não ligar"), *options]
        del self.fields["closed"].widget.attrs["class"]

    def clean_transaction_id(self):
        value = self.cleaned_data["transaction_id"]
        return UUID(value) if value else None
