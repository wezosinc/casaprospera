"""Formulários das páginas dos quatro pilares."""

from uuid import UUID

from django import forms

from apps.planning.reserve import MAX_MONTHS

from .forms import (
    ERRORS,
    MONEY_ATTRS,
    FinanceForm,
    ParsedField,
    _parse_not_negative,
    _parse_positive,
)

MONTH_NAMES = (
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto",
    "Setembro", "Outubro", "Novembro", "Dezembro",
)  # fmt: skip
CATEGORY_ERRORS = {
    **ERRORS,
    "invalid_choice": "Categoria de despesa não encontrada nesta família.",
}


def _money_field(label, *, required=True):
    return ParsedField(
        label=label,
        parser=_parse_positive if required else _parse_not_negative,
        required=required,
        widget=forms.TextInput(
            attrs=MONEY_ATTRS if required else {**MONEY_ATTRS, "placeholder": "0,00"}
        ),
    )


def _category_choices(categories, empty="Escolha uma categoria") -> list:
    return [("", empty), *((str(c.id), f"{c.group.name} > {c.name}") for c in categories)]


class ReserveForm(FinanceForm):
    goal_id = forms.ChoiceField(
        label="Usar uma meta que já existe?",
        required=False,
        error_messages={"invalid_choice": "Meta não encontrada nesta família."},
    )
    months = forms.IntegerField(
        label="Quantos meses a família quer guardar",
        min_value=1,
        max_value=MAX_MONTHS,
        error_messages={
            "required": "Escolha quantos meses.",
            "invalid": "Use um número inteiro.",
            "min_value": "Escolha pelo menos 1 mês.",
            "max_value": f"Escolha no máximo {MAX_MONTHS} meses.",
        },
        widget=forms.NumberInput(attrs={"min": 1, "max": MAX_MONTHS}),
    )
    current_amount = _money_field("Quanto já está guardado (R$)", required=False)

    def __init__(self, *args, goals=(), **kwargs):
        super().__init__(*args, **kwargs)
        if goals:
            self.fields["goal_id"].choices = [
                ("", "Não, criar uma nova"),
                *((str(goal.id), goal.name) for goal in goals),
            ]
        else:
            del self.fields["goal_id"]

    def clean(self):
        cleaned = super().clean()
        # Ao aproveitar uma meta, o campo vazio mantém o valor que ela já tem.
        if cleaned.get("goal_id") and not self.data.get("current_amount"):
            cleaned["current_amount"] = None
        return cleaned


class AnnualBillForm(FinanceForm):
    name = forms.CharField(
        label="Nome",
        max_length=120,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: IPVA, IPTU, seguro do carro"}),
    )
    amount = _money_field("Valor esperado (R$)")
    month = forms.TypedChoiceField(
        label="Mês em que vence",
        coerce=int,
        choices=[("", "Escolha o mês"), *enumerate(MONTH_NAMES, 1)],
        error_messages={**ERRORS, "invalid_choice": "Escolha o mês."},
    )
    category_id = forms.ChoiceField(label="Categoria", error_messages=CATEGORY_ERRORS)
    saved_amount = _money_field("Quanto já separou (R$)", required=False)

    def __init__(self, *args, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category_id"].choices = _category_choices(categories)

    def clean_category_id(self):
        return UUID(self.cleaned_data["category_id"])


class AnnualPaymentForm(FinanceForm):
    """Marca a conta deste ano como paga; `due` evita marcar duas vezes."""

    due = forms.DateField(label="Vencimento", widget=forms.HiddenInput)
    transactions = forms.MultipleChoiceField(
        label="Qual lançamento pagou esta conta?",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        error_messages={"invalid_choice": "Lançamento não encontrado. Escolha de novo."},
    )
    next_amount = _money_field("Valor esperado para o ano que vem (R$)")

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["transactions"].choices = options
        del self.fields["transactions"].widget.attrs["class"]

    def clean_transactions(self):
        return [UUID(value) for value in self.cleaned_data["transactions"]]
