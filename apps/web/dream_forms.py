"""Formulários do mapa dos sonhos."""

from uuid import UUID

from django import forms

from apps.dreams.models import Dream, MomentNote
from apps.dreams.services import NEW_GOAL

from .forms import ERRORS, FinanceForm
from .icons import DREAM_ICONS
from .pillar_forms import TokenForm, _optional_money

YEAR_ERRORS = dict.fromkeys(
    ("invalid", "min_value", "max_value"), "Escreva o ano com quatro números."
)
OTHER_YEAR = "outro"


def _text(label, size, *, required=True, placeholder="", rows=0):
    attrs = {"placeholder": placeholder} if placeholder else {}
    widget = forms.Textarea(attrs={**attrs, "rows": rows}) if rows else forms.TextInput(attrs=attrs)
    return forms.CharField(
        label=label, max_length=size, required=required, error_messages=ERRORS, widget=widget
    )


def _year(label, *, required=False):
    return forms.IntegerField(
        label=label,
        required=required,
        min_value=1000,
        max_value=9999,
        error_messages={**ERRORS, **YEAR_ERRORS},
        widget=forms.NumberInput(attrs={"placeholder": "Ex.: 2037"}),
    )


def _goal_field():
    return forms.ChoiceField(
        label="Meta de dinheiro (opcional)",
        required=False,
        error_messages={"invalid_choice": "Meta não encontrada nesta família."},
    )


def _goal_choices(goals, *, can_create, keep=None) -> list:
    choices = [("", "Sem meta de dinheiro")]
    choices += [(str(goal.id), goal.name) for goal in goals]
    if keep and str(keep) not in {value for value, _ in choices}:
        choices.append((str(keep), "Manter a meta de agora"))
    if can_create:
        choices.append((NEW_GOAL, "Criar uma meta com o valor informado"))
    return choices


class DreamForm(TokenForm):
    title = _text("Qual é o sonho?", 120, placeholder="Ex.: Casa com quintal")
    why = _text("Por que ele importa? (opcional)", 500, required=False, rows=2)
    area = forms.ChoiceField(
        label="Área da vida",
        choices=[("", "Escolha a área"), *Dream.Area.choices],
        error_messages={**ERRORS, "invalid_choice": "Escolha a área."},
    )
    horizon = forms.ChoiceField(
        label="Para quando?", error_messages={**ERRORS, "invalid_choice": "Escolha quando."}
    )
    year = _year("Se for outro ano, qual?")
    starting_point = _text("Onde estou hoje (opcional)", 500, required=False, rows=2)
    amount = _optional_money("Valor aproximado, em dinheiro de hoje (R$, opcional)")
    goal = _goal_field()
    scope = forms.ChoiceField(
        label="De quem é este sonho?",
        choices=[("person", "Só meu: ninguém mais vê"), ("family", "Da família: todos veem")],
        initial="person",
    )
    icon = forms.ChoiceField(
        label="Desenho",
        required=False,
        choices=[("", "O da área"), *((key, label) for key, (label, _) in DREAM_ICONS.items())],
    )
    color = forms.ChoiceField(
        label="Cor", choices=Dream.Color.choices, initial=Dream.Color.GREEN
    )

    def __init__(
        self, *args, horizons, goals, can_share, keep_goal=None, fixed_scope=False, **kwargs
    ):
        super().__init__(*args, **kwargs)
        self.fields["horizon"].choices = [
            ("", "Escolha"),
            *((str(year), f"{label} ({year})") for year, label in horizons),
            (OTHER_YEAR, "Outro ano"),
        ]
        self.fields["goal"].choices = _goal_choices(
            goals, can_create=can_share, keep=keep_goal
        )
        if fixed_scope:
            del self.fields["scope"]
        elif not can_share:
            self.fields["scope"].choices = self.fields["scope"].choices[:1]

    def clean(self):
        cleaned = super().clean()
        horizon, year = cleaned.get("horizon"), cleaned.get("year")
        if horizon == OTHER_YEAR and year is None and "year" not in self.errors:
            self.add_error("year", "Escreva o ano.")
        if horizon and horizon != OTHER_YEAR and year is not None and year != int(horizon):
            self.add_error("year", 'Para usar este ano, escolha "Outro ano" acima.')
        if horizon:
            cleaned["target_year"] = year if horizon == OTHER_YEAR else int(horizon)
        return cleaned


class StepForm(TokenForm):
    name = _text("Etapa", 120, placeholder="Ex.: Juntar a entrada")
    year = _year("Ano", required=True)
    goal = _goal_field()
    amount = _optional_money("Valor da meta nova (R$)")

    def __init__(self, *args, goals, can_share, keep_goal=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["goal"].choices = _goal_choices(
            goals, can_create=can_share, keep=keep_goal
        )
        if not can_share:
            del self.fields["amount"]


class NoteForm(TokenForm):
    kind = forms.ChoiceField(
        label="Sobre o quê?",
        choices=[("", "Escolha"), *MomentNote.Kind.choices],
        error_messages={**ERRORS, "invalid_choice": "Escolha uma das opções."},
    )
    text = _text("O que você quer anotar", 300, rows=2)
    plan = _text("O que vou fazer (opcional)", 300, required=False, rows=2)
    dream = forms.ChoiceField(
        label="Ajuda em qual sonho? (opcional)",
        required=False,
        error_messages={"invalid_choice": "Sonho não encontrado."},
    )
    shared = forms.ChoiceField(
        label="Quem pode ver?",
        choices=[("", "Só eu"), ("family", "Minha família também")],
        required=False,
    )

    def __init__(self, *args, dreams, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["dream"].choices = [
            ("", "Nenhum em especial"),
            *((str(dream.id), dream.title) for dream in dreams),
        ]

    def clean_dream(self):
        value = self.cleaned_data["dream"]
        return UUID(value) if value else None


class BirthYearForm(FinanceForm):
    birth_year = forms.IntegerField(
        label="Ano em que você nasceu",
        required=False,
        error_messages=YEAR_ERRORS,
        widget=forms.NumberInput(attrs={"placeholder": "Ex.: 1995"}),
    )
