"""Formulários dos cofrinhos."""

from decimal import Decimal
from uuid import UUID

from django import forms

from apps.planning.models import Wish, WishEntry
from apps.planning.wishes import MAX_DAYS, MAX_MONTHS

from .dream_forms import _text
from .forms import ERRORS, DayField, FinanceForm, ParsedField
from .pillar_forms import (
    CATEGORY_ERRORS,
    TokenForm,
    _category_choices,
    _money_field,
    _optional_number,
    _parse_rate,
)

CHOOSE = {**ERRORS, "invalid_choice": "Escolha uma das opções."}


class WishForm(TokenForm):
    name = _text("Para comprar o quê", 120, placeholder="Ex.: Fone de ouvido")
    price = _money_field("Quanto custa (R$)")
    wanted_on = DayField(label="Para quando (opcional)", required=False)
    months = _optional_number("Ou em quantos meses", 1, MAX_MONTHS)
    category_id = forms.ChoiceField(
        label="Categoria (opcional)", required=False, error_messages=CATEGORY_ERRORS
    )
    days = _optional_number("Esperar quantos dias para decidir (opcional)", 1, MAX_DAYS)
    scope = forms.ChoiceField(
        label="Quem vê",
        choices=[("person", "Só eu"), ("family", "A família também")],
        error_messages=CHOOSE,
    )
    color = forms.ChoiceField(label="Cor", choices=Wish.Color.choices, error_messages=CHOOSE)

    def __init__(
        self, *args, categories, can_share, can_hide=True, editing=False, **kwargs
    ):
        super().__init__(*args, **kwargs)
        self.fields["days"].error_messages.update(
            dict.fromkeys(
                ("invalid", "min_value", "max_value"), f"Escolha de 1 a {MAX_DAYS} dias."
            )
        )
        self.fields["category_id"].choices = _category_choices(categories, "Sem categoria")
        if editing:
            del self.fields["days"]
        scope = self.fields["scope"]
        if not can_share:
            scope.choices = scope.choices[:1]
        elif not can_hide:
            scope.choices = scope.choices[1:]

    def clean_category_id(self):
        value = self.cleaned_data["category_id"]
        return UUID(value) if value else None


class WaitForm(FinanceForm):
    days = _optional_number("Esperar mais quantos dias", 1, MAX_DAYS)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["days"]
        field.required = True
        field.error_messages.update(
            dict.fromkeys(
                ("required", "invalid", "min_value", "max_value"),
                f"Escolha de 1 a {MAX_DAYS} dias.",
            )
        )


class WishEntryForm(TokenForm):
    kind = forms.ChoiceField(
        label="O que fiz", choices=WishEntry.Kind.choices, error_messages=CHOOSE
    )
    amount = _money_field("Valor (R$)")
    date = DayField(label="Data")
    note = _text("Anotação (opcional)", 200, required=False)
    transaction_id = forms.TypedChoiceField(
        label="Lançamento que já existe (opcional)",
        required=False,
        coerce=UUID,
        empty_value=None,
        error_messages={"invalid_choice": "Lançamento não encontrado. Escolha de novo."},
    )

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["transaction_id"].choices = [("", "Não ligar"), *options]


def _rate_field(label, placeholder):
    return ParsedField(
        label=label,
        parser=_parse_rate,
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": placeholder}),
    )


class WishPathForm(TokenForm):
    """Nenhuma taxa vem preenchida: todas são digitadas pela pessoa."""

    name = _text("Nome do caminho", 120, placeholder="O nome que você quiser")
    rate = _rate_field("Quanto espero que renda por mês (%)", "Você escolhe")
    low_rate = _rate_field("E se render menos: quanto por mês (%)", "Pode ser 0")
    loss_percent = _rate_field("E se cair: quanto eu perderia (%)", "De 0 a 100")

    def clean(self):
        data = super().clean()
        rate, low, loss = (data.get(k) for k in ("rate", "low_rate", "loss_percent"))
        if rate is not None and not 0 < rate <= 100:
            self.add_error("rate", "Use mais que 0 e até 100.")
        elif rate is not None and low is not None and low >= rate:
            self.add_error("low_rate", "Use um número menor que o esperado.")
        if loss is not None and not Decimal(0) < loss <= 100:
            self.add_error("loss_percent", "Use mais que 0 e até 100.")
        return data
