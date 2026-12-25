"""Formulários do quadro do dia a dia."""

from uuid import UUID

from django import forms

from apps.daily.models import DailyEntry, DailyItem

from .dream_forms import _text
from .forms import ERRORS, DayField
from .icons import DREAM_ICONS
from .pillar_forms import TokenForm, _money_field, _optional_money

NEW_VALUE = "VALUE"
CHOOSE = {**ERRORS, "invalid_choice": "Escolha uma das opções."}


class DailyItemForm(TokenForm):
    name = _text("O que eu quero", 120, placeholder="Ex.: Espelho para a sala")
    price = _money_field("Quanto custa (R$)")
    investment = _text("Onde estou investindo", 120, placeholder="Ex.: Pool de cripto")
    wanted_on = DayField(label="Para quando (opcional)", required=False)
    scope = forms.ChoiceField(
        label="Quem vê",
        choices=[("person", "Só eu"), ("family", "A família também")],
        error_messages=CHOOSE,
    )
    icon = forms.ChoiceField(
        label="Desenho",
        choices=[(key, label) for key, (label, _) in DREAM_ICONS.items()],
        initial="sacola",
        error_messages=CHOOSE,
    )
    color = forms.ChoiceField(
        label="Cor", choices=DailyItem.Color.choices, error_messages=CHOOSE
    )

    def __init__(self, *args, can_share, can_hide=True, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if editing:
            del self.fields["investment"]
        scope = self.fields["scope"]
        if not can_share:
            scope.choices = scope.choices[:1]
        elif not can_hide:
            scope.choices = scope.choices[1:]


def _uuid_choice(label):
    return forms.TypedChoiceField(
        label=label,
        required=False,
        coerce=UUID,
        empty_value=None,
        error_messages={"invalid_choice": "Opção não encontrada nesta família."},
    )


class DailyInvestmentForm(TokenForm):
    name = _text("Nome", 120, placeholder="Ex.: Price action de bitcoin")
    place = _text("Onde está (opcional)", 120, required=False, placeholder="Ex.: Corretora")
    note = _text("Anotação (opcional)", 300, required=False)
    account_id = _uuid_choice("Este dinheiro já está em uma conta cadastrada?")
    asset_id = _uuid_choice("Usar um investimento que a família já cadastrou?")

    def __init__(self, *args, accounts, assets, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["account_id"].choices = [
            ("", "Não"),
            *((str(a.id), f"Sim, em {a.name}: não somar de novo") for a in accounts),
        ]
        self.fields["asset_id"].choices = [
            ("", "Não: vou lançar aqui"),
            *((str(a.id), a.name) for a in assets),
        ]


class DailyEntryForm(TokenForm):
    """Lançamento rápido. Um tipo a mais só pergunta o total e calcula a diferença."""

    kind = forms.ChoiceField(
        label="O que aconteceu", choices=DailyEntry.Kind.choices, error_messages=CHOOSE
    )
    amount = _optional_money("Valor (R$)", zero=True)
    investment_id = forms.TypedChoiceField(
        label="Em qual investimento", coerce=UUID, error_messages=CHOOSE
    )
    date = DayField(label="Data")
    note = _text("Anotação (opcional)", 200, required=False)

    def __init__(self, *args, investments, editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["amount"].required = True
        if not editing:
            self.fields["kind"].choices = [
                ("", "Escolha"),
                *DailyEntry.Kind.choices,
                (NEW_VALUE, "Atualizar: tenho agora no total"),
            ]
        # Com um investimento só, não há o que escolher.
        self.only = investments[0].id if len(investments) == 1 else None
        if self.only:
            del self.fields["investment_id"]
        else:
            self.fields["investment_id"].choices = [(str(i.id), i.name) for i in investments]

    def clean(self):
        data = super().clean()
        if self.only:
            data["investment_id"] = self.only
        return data


class DailyPurchaseForm(TokenForm):
    day = DayField(label="Quando comprei")
    used = _optional_money("Quanto usei do que estava investido (R$)", zero=True)
    transaction_id = _uuid_choice("Despesa já lançada (opcional)")

    def __init__(self, *args, expenses, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["used"].required = True
        self.fields["transaction_id"].choices = [("", "Não ligar"), *expenses]
