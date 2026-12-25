"""Formulários das páginas dos quatro pilares."""

import re
from decimal import Decimal
from uuid import UUID, uuid4

from django import forms
from django.core.exceptions import ValidationError

from apps.ledger.money import parse_amount, to_cents
from apps.planning.reserve import MAX_MONTHS
from apps.planning.wishes import MAX_DAYS
from apps.wealth.models import Liability

from .forms import (
    CASH_ACCOUNT_ERRORS,
    ERRORS,
    MONEY_ATTRS,
    DayField,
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


class TokenForm(FinanceForm):
    """`token` identifica o formulário: um clique repetido não cria outro item."""

    token = forms.UUIDField(label="Formulário", required=False, widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["token"].initial = uuid4

    def clean_token(self):
        return self.cleaned_data["token"] or uuid4()


class AnnualBillForm(TokenForm):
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


class DaysField(forms.IntegerField):
    def __init__(self, **kwargs):
        limits = f"Escolha de 1 a {MAX_DAYS} dias."
        super().__init__(
            min_value=1,
            max_value=MAX_DAYS,
            error_messages=dict.fromkeys(
                ("required", "invalid", "min_value", "max_value"), limits
            ),
            widget=forms.NumberInput(attrs={"min": 1, "max": MAX_DAYS}),
            **kwargs,
        )


class WishForm(TokenForm):
    name = forms.CharField(
        label="O que é",
        max_length=120,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Fone de ouvido"}),
    )
    price = _money_field("Quanto custa (R$)")
    category_id = forms.ChoiceField(
        label="Categoria (opcional)", required=False, error_messages=CATEGORY_ERRORS
    )
    days = DaysField(label="Quantos dias quer esperar")

    def __init__(self, *args, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category_id"].choices = _category_choices(categories, "Sem categoria")

    def clean_category_id(self):
        value = self.cleaned_data["category_id"]
        return UUID(value) if value else None


class WaitForm(FinanceForm):
    days = DaysField(label="Esperar mais quantos dias")


class BankCheckForm(FinanceForm):
    account_id = forms.ChoiceField(label="Conta", error_messages=CASH_ACCOUNT_ERRORS)
    bank_balance = ParsedField(
        label="Saldo no banco (R$)",
        parser=parse_amount,
        widget=forms.TextInput(attrs=MONEY_ATTRS),
    )
    date = DayField(label="Data desse saldo")

    def __init__(self, *args, accounts, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account_id"].choices = [
            ("", "Escolha uma conta"),
            *((str(a.id), a.name) for a in accounts),
        ]


def _parse_blank_or(parser):
    """Campo opcional em que o vazio é diferente de zero."""
    return lambda raw: parser(raw) if raw else None


def _parse_rate(raw) -> Decimal:
    text = raw.replace("%", "").replace(" ", "")
    if not re.fullmatch(r"\d{1,3}([.,]\d{1,2})?", text):
        raise ValidationError("Use um número como 1,99, com até duas casas.")
    return Decimal(text.replace(",", "."))


def _optional_money(label, *, zero=False):
    return ParsedField(
        label=label,
        required=False,
        parser=_parse_blank_or(_parse_not_negative if zero else _parse_positive),
        widget=forms.TextInput(attrs=MONEY_ATTRS),
    )


def _optional_number(label, low, high):
    message = f"Use um número de {low} a {high}."
    return forms.IntegerField(
        label=label,
        required=False,
        min_value=low,
        max_value=high,
        error_messages=dict.fromkeys(("invalid", "min_value", "max_value"), message),
        widget=forms.NumberInput(attrs={"min": low, "max": high}),
    )


class DebtForm(TokenForm):
    name = forms.CharField(
        label="Nome",
        max_length=120,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Financiamento do carro"}),
    )
    type = forms.ChoiceField(
        label="Tipo",
        choices=[("", "Escolha o tipo"), *Liability.LiabilityType.choices],
        error_messages={**ERRORS, "invalid_choice": "Escolha o tipo."},
    )
    outstanding_balance = _money_field("Quanto deve hoje (R$)")
    installment_amount = _optional_money("Valor da parcela por mês (R$, opcional)")
    interest_rate = ParsedField(
        label="Taxa de juros (%, opcional)",
        required=False,
        parser=_parse_blank_or(_parse_rate),
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "Ex.: 1,99"}),
    )
    rate_period = forms.ChoiceField(
        label="A taxa é",
        required=False,
        choices=[("", "Não sei a taxa"), *Liability.RatePeriod.choices],
        error_messages={"invalid_choice": "Escolha ao mês ou ao ano."},
    )
    due_day = _optional_number("Dia do vencimento (opcional)", 1, 31)
    remaining_installments = _optional_number("Quantas parcelas faltam (opcional)", 1, 600)
    tracking = forms.ChoiceField(
        label="As parcelas já aparecem no sistema?",
        required=False,
        choices=Liability.Tracking.choices,
        error_messages={"invalid_choice": "Escolha uma das opções."},
    )

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        rate, period = cleaned["interest_rate"], cleaned["rate_period"]
        if rate is not None and not period:
            self.add_error("rate_period", "Diga se a taxa é ao mês ou ao ano.")
        if rate is None and period:
            self.add_error("interest_rate", "Informe a taxa ou escolha que não sabe.")
        cleaned["interest_rate"] = rate or Decimal("0.00")
        return cleaned


class DebtPaymentForm(TokenForm):
    date = DayField(label="Data")
    amount = _optional_money("Quanto pagou (R$)")
    new_balance = _optional_money("Novo saldo, se o banco informou (R$)", zero=True)
    transaction_id = forms.ChoiceField(
        label="Lançamento deste pagamento (opcional)",
        required=False,
        error_messages={"invalid_choice": "Lançamento não encontrado. Escolha de novo."},
    )
    settled = forms.BooleanField(label="A dívida foi quitada", required=False)

    def __init__(self, *args, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["transaction_id"].choices = [("", "Não ligar"), *options]
        del self.fields["settled"].widget.attrs["class"]

    def clean_transaction_id(self):
        value = self.cleaned_data["transaction_id"]
        return UUID(value) if value else None


class HourValueForm(FinanceForm):
    """A hora, direto ou calculada pelo mês. Só o valor da hora é guardado."""

    hour_amount = _optional_money("Quanto ganha por hora (R$)")
    month_amount = _optional_money("Ou quanto ganha por mês (R$)")
    month_hours = _optional_number("E quantas horas trabalha por mês", 1, 744)

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        amount = cleaned["hour_amount"]
        if amount is None and cleaned["month_amount"] and cleaned["month_hours"]:
            amount = to_cents(cleaned["month_amount"] / cleaned["month_hours"])
        if not amount:
            raise ValidationError("Informe o valor da hora, ou o do mês e as horas.")
        cleaned["amount"] = amount
        return cleaned
