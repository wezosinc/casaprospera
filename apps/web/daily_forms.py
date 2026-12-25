"""Formulários da Zona de combate."""

from uuid import UUID

from django import forms
from django.utils import timezone

from apps.daily.models import DailyEntry, DailyItem
from apps.daily.services import MAX_AGE, MAX_INSTALLMENTS, NEEDS_MONTHLY, count_installments

from .dream_forms import _text
from .forms import ERRORS, DayField, ParsedField
from .icons import DREAM_ICONS
from .pillar_forms import (
    TokenForm,
    _money_field,
    _optional_money,
    _optional_number,
    _parse_blank_or,
    _parse_rate,
)

NEW_VALUE = "VALUE"
OTHER_PLACE = "outro"
MOVED = (DailyEntry.Kind.MOVED_OUT, DailyEntry.Kind.MOVED_IN)
TYPED_KINDS = [choice for choice in DailyEntry.Kind.choices if choice[0] not in MOVED]
CHOOSE = {**ERRORS, "invalid_choice": "Escolha uma das opções."}


def _name_with_scope(item) -> str:
    return f"{item.name} ({'só eu vejo' if item.is_private else 'da família'})"


class DailyItemForm(TokenForm):
    name = _text("O que eu quero", 120, placeholder="Ex.: Espelho para a sala")
    price = _money_field("Quanto custa (R$)")
    investment = _text("Onde estou investindo", 120, placeholder="Ex.: Pool de cripto")
    planned_total = _optional_money("Quanto vou investir no total (R$)")
    planned_monthly = _optional_money("Quanto por mês (R$)")
    planned_count = _optional_number("Ou em quantos aportes mensais", 1, MAX_INSTALLMENTS)
    planned_from = DayField(label="Primeiro aporte em", required=False)
    expected_return = ParsedField(
        label="Esperando um retorno de (%)",
        required=False,
        parser=_parse_blank_or(_parse_rate),
        widget=forms.TextInput(attrs={"inputmode": "decimal", "placeholder": "Você escolhe"}),
    )
    return_period = forms.ChoiceField(
        label="Esse retorno é",
        required=False,
        choices=[
            (DailyItem.ReturnPeriod.MONTH, "ao mês (rende todo mês)"),
            (DailyItem.ReturnPeriod.TOTAL, "no total (uma vez só, no plano inteiro)"),
        ],
        initial=DailyItem.ReturnPeriod.MONTH,
        error_messages=CHOOSE,
    )
    pays_with = forms.ChoiceField(
        label="O que vai pagar a compra",
        required=False,
        choices=DailyItem.PaysWith.choices,
        error_messages=CHOOSE,
    )
    next_item = forms.ChoiceField(
        label="Quando terminar, redirecionar para", required=False, error_messages=CHOOSE
    )
    next_goal = _text("Se for outro destino, qual", 120, required=False)
    wanted_on = DayField(label="Quero comprar até (opcional)", required=False)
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

    def __init__(
        self, *args, can_share, others=(), keep="", can_hide=True, editing=False, **kwargs
    ):
        super().__init__(*args, **kwargs)
        self.fields["next_item"].choices = [
            ("", "Ainda não decidi"),
            *((str(item.id), _name_with_scope(item)) for item in others),
            *([(keep, "Manter o de agora")] if keep else []),
            (OTHER_PLACE, "Outro destino (escrever)"),
        ]
        if editing:
            del self.fields["investment"]
        scope = self.fields["scope"]
        if not can_share:
            scope.choices = scope.choices[:1]
        elif not can_hide:
            scope.choices = scope.choices[1:]

    def clean(self):
        """O planejamento é opcional, mas o total e os aportes andam juntos."""
        data = super().clean()
        data["return_period"] = data.get("return_period") or DailyItem.ReturnPeriod.TOTAL
        data["pays_with"] = data.get("pays_with") or DailyItem.PaysWith.ALL
        if {"planned_total", "planned_monthly", "planned_count"} <= set(data):
            self._work_out_plan(data)
        total = data.get("planned_total")
        start = data.get("planned_from")
        if start and abs(start - timezone.localdate()) > MAX_AGE:
            self.add_error("planned_from", "Confira o ano da data.")
        if data.get("expected_return") is not None and "planned_total" in data and not total:
            self.add_error("planned_total", "Informe quanto vai investir.")
        if (
            data["pays_with"] == DailyItem.PaysWith.RESULT_MORE
            and "expected_return" in data
            and (
                not data["expected_return"]
                or data["return_period"] != DailyItem.ReturnPeriod.MONTH
            )
        ):
            self.add_error("return_period", NEEDS_MONTHLY)
        target = data.get("next_item")
        if target == OTHER_PLACE:
            data["next_item"] = None
            if not data.get("next_goal"):
                self.add_error("next_goal", "Escreva o destino.")
        elif "next_item" in data:
            data["next_item"], data["next_goal"] = UUID(target) if target else None, ""
        return data


    def _work_out_plan(self, data) -> None:
        """De total, valor por mês e número de aportes, dois bastam."""
        total, monthly, count = (
            data[name] for name in ("planned_total", "planned_monthly", "planned_count")
        )
        if not (total or monthly or count):
            return
        if monthly and count and not total:
            data["planned_total"] = total = monthly * count
        if not total:
            self.add_error("planned_total", "Informe o total.")
        elif not (monthly or count):
            self.add_error("planned_count", "Em quantos aportes, ou quanto por mês?")
        elif monthly:
            needed = count_installments(total, monthly)
            if count and count != needed:
                self.add_error(
                    "planned_count",
                    f"Com esse valor por mês seriam {needed}. Deixe um dos dois em branco.",
                )
            elif needed > MAX_INSTALLMENTS:
                self.add_error("planned_monthly", f"Daria mais de {MAX_INSTALLMENTS} aportes.")
            data["planned_count"] = needed
        if not data.get("planned_from"):
            data["planned_from"] = timezone.localdate()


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
        label="O que aconteceu", choices=TYPED_KINDS, error_messages=CHOOSE
    )
    amount = _optional_money("Valor (R$)", zero=True)
    investment_id = forms.TypedChoiceField(
        label="Em qual investimento", coerce=UUID, error_messages=CHOOSE
    )
    date = DayField(label="Data")
    installment_id = _uuid_choice("Se coloquei, qual aporte do plano")
    note = _text("Anotação (opcional)", 200, required=False)

    def __init__(self, *args, investments, installments=(), editing=False, **kwargs):
        super().__init__(*args, **kwargs)
        if installments:
            self.fields["installment_id"].choices = [
                ("", "Fora do plano"),
                *((str(row.id), f"M{row.number}, {row.date:%d/%m/%Y}") for row in installments),
            ]
        else:
            del self.fields["installment_id"]
        self.fields["amount"].required = True
        if not editing:
            self.fields["kind"].choices = [
                ("", "Escolha"),
                *TYPED_KINDS,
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


class DailyInstallmentForm(TokenForm):
    date = DayField(label="Quando")
    amount = _money_field("Quanto (R$)")


class DailyMoveForm(TokenForm):
    amount = _money_field("Quanto vou redirecionar (R$)")
    target = forms.ChoiceField(label="Para onde", error_messages=CHOOSE)
    name = _text("Se for outro destino, qual", 120, required=False)
    day = DayField(label="Data")

    def __init__(self, *args, targets, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["target"].choices = [
            ("", "Escolha"),
            *((str(item.id), _name_with_scope(item)) for item in targets),
            (OTHER_PLACE, "Outro destino (escrever)"),
        ]

    def clean(self):
        data = super().clean()
        if data.get("target") == OTHER_PLACE and not data.get("name"):
            self.add_error("name", "Escreva o destino.")
        return data
