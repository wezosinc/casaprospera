"""Formulários de aniversários e presentes."""

from datetime import date
from uuid import UUID

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator

from apps.gifts.models import GiftDate
from apps.gifts.services import MAX_NOTICE_DAYS

from .dream_forms import _text
from .forms import ERRORS, DayField, FinanceForm
from .pillar_forms import MONTH_NAMES, TokenForm, _money_field, _optional_money, _optional_number

CHOOSE = {**ERRORS, "invalid_choice": "Escolha uma das opções."}
FIXED = (GiftDate.Repeats.YEARLY, GiftDate.Repeats.ONCE)


def _notice_field(label, *, required=False):
    field = _optional_number(label, 0, MAX_NOTICE_DAYS)
    field.required = required
    field.error_messages["required"] = ERRORS["required"]
    return field


def _checkbox(label):
    return forms.BooleanField(label=label, required=False)


class HiddenFromMixin:
    """Quem da família não pode saber. `members` vazio tira o campo."""

    def _add_hidden_from(self, members, label):
        if not members:
            return
        self.fields["hidden_from"] = forms.TypedMultipleChoiceField(
            label=label,
            required=False,
            coerce=int,
            choices=[(m.user_id, m.display_name or m.user.first_name) for m in members],
            widget=forms.CheckboxSelectMultiple,
            error_messages={"invalid_choice": "Escolha pessoas desta família."},
        )


class GiftDateForm(HiddenFromMixin, TokenForm):
    name = _text("Quem faz aniversário", 120, placeholder="Ex.: Vó Lúcia")
    relationship = _text(
        "O que é sua (opcional)", 60, required=False, placeholder="Ex.: avó, amigo, professora"
    )
    repeats = forms.ChoiceField(
        label="Quando acontece", choices=GiftDate.Repeats.choices, error_messages=CHOOSE
    )
    day = _optional_number("Dia", 1, 31)
    month = forms.TypedChoiceField(
        label="Mês",
        required=False,
        coerce=int,
        empty_value=None,
        choices=[("", "Escolha o mês"), *enumerate(MONTH_NAMES, 1)],
        error_messages=CHOOSE,
    )
    year = forms.IntegerField(
        label="Ano em que nasceu (opcional)",
        required=False,
        min_value=1900,
        max_value=2200,
        error_messages=dict.fromkeys(
            ("invalid", "min_value", "max_value"), "Escreva o ano com quatro números."
        ),
    )
    planned_amount = _optional_money("Quanto pretendo gastar (R$, opcional)", zero=True)
    notice_days = _notice_field("Avisar quantos dias antes (opcional)")
    scope = forms.ChoiceField(
        label="Quem vê",
        choices=[("person", "Só eu"), ("family", "A família também")],
        error_messages=CHOOSE,
    )
    notes = _text("Anotações (opcional)", 500, required=False, rows=2)

    def __init__(self, *args, kind, today, can_share, members=(), is_shared=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = today
        self.is_birthday = kind == GiftDate.Kind.BIRTHDAY
        if self.is_birthday:
            del self.fields["repeats"]
        else:
            del self.fields["relationship"]
            self.fields["name"].label = "Qual é a data"
            self.fields["name"].widget.attrs["placeholder"] = "Ex.: Casamento da Bia"
            self.fields["year"].label = "Ano (só se acontece uma vez)"
        scope = self.fields["scope"]
        if is_shared:
            scope.choices = scope.choices[1:]
        elif not can_share:
            scope.choices = scope.choices[:1]
        if is_shared or can_share:
            self._add_hidden_from(members, "Se a família vê, esconder de")

    def clean(self):
        data = super().clean()
        repeats = GiftDate.Repeats.YEARLY if self.is_birthday else data.get("repeats")
        data["repeats"] = repeats
        if data.get("scope") != "family":
            data["hidden_from"] = []
        if repeats and repeats not in FIXED:
            data.update(day=None, month=None, year=None)
            return data
        for name in ("day", "month"):
            if name in data and data[name] is None:
                self.add_error(name, ERRORS["required"])
        if data.get("day") and data.get("month") and "year" in data:
            self._check_day(data)
        return data

    def _check_day(self, data) -> None:
        once = data["repeats"] == GiftDate.Repeats.ONCE
        if once and not data["year"]:
            self.add_error("year", "Informe o ano desta data.")
            return
        # Um ano bissexto aceita 29/02 de quem não informou o ano.
        year = data["year"] if once or (self.is_birthday and data["year"]) else 2000
        try:
            day = date(year, data["month"], data["day"])
        except ValueError:
            self.add_error("day", "Este dia não existe nesse mês.")
            return
        if self.is_birthday and data["year"] and day > self.today:
            self.add_error("year", "O ano de nascimento está no futuro.")
        elif once and day < self.today:
            self.add_error("year", "Essa data já passou.")
        elif not self.is_birthday and not once:
            data["year"] = None


def _parse_link(value: str) -> str:
    if value:
        try:
            URLValidator(schemes=["http", "https"])(value)
        except ValidationError as exc:
            raise ValidationError("Cole o endereço inteiro, começando com https://.") from exc
    return value


class _GiftForm(HiddenFromMixin, TokenForm):
    def _set_people(self, people):
        if people:
            self.fields["person_id"].choices = [("", "Não informar"), *people]
        else:
            del self.fields["person_id"]


def _person_field():
    return forms.TypedChoiceField(
        label="Para quem (opcional)",
        required=False,
        coerce=UUID,
        empty_value=None,
        error_messages=CHOOSE,
    )


class GiftIdeaForm(_GiftForm):
    title = _text("Qual é a ideia", 160, placeholder="Ex.: Livro de receitas")
    person_id = _person_field()
    price = _optional_money("Quanto custa (R$, opcional)")
    link = _text("Endereço da loja (opcional)", 500, required=False, placeholder="https://")

    def __init__(self, *args, people=(), members=(), **kwargs):
        super().__init__(*args, **kwargs)
        self._set_people(people)
        if settings.DEMO:
            # A demonstração é aberta a todos: nada de endereços deixados por visitantes.
            del self.fields["link"]
        self._add_hidden_from(members, "É surpresa? Esconder de")

    def clean_link(self):
        return _parse_link(self.cleaned_data["link"])


class GiftPurchaseForm(_GiftForm):
    title = _text("O que comprei", 160)
    person_id = _person_field()
    amount = _money_field("Quanto paguei (R$)")
    bought_on = DayField(label="Quando comprei")
    year = forms.TypedChoiceField(label="Para qual ano", coerce=int, error_messages=CHOOSE)
    more_to_buy = _checkbox("Ainda falta comprar algo para esta data")
    transaction_id = forms.TypedChoiceField(
        label="Ligar a uma despesa já lançada (opcional)",
        required=False,
        coerce=UUID,
        empty_value=None,
        error_messages={"invalid_choice": "Despesa não encontrada nesta família."},
    )
    aware = _checkbox("Se ligar: sei que a despesa aparece em Lançamentos para toda a família")

    def __init__(self, *args, years, expenses, people=(), members=(), **kwargs):
        super().__init__(*args, **kwargs)
        self._set_people(people)
        self.fields["year"].choices = [(year, year) for year in years]
        if expenses:
            self.fields["transaction_id"].choices = [("", "Não ligar"), *expenses]
        else:
            del self.fields["transaction_id"], self.fields["aware"]
        self._add_hidden_from(members, "É surpresa? Esconder de")


class GiftSettingsForm(FinanceForm):
    notice_days = _notice_field("Avisar quantos dias antes", required=True)
    saved_amount = _money_field("Quanto já separei para presentes (R$)", required=False)
