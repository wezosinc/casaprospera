from django import forms
from django.core.exceptions import ValidationError

from apps.accounts.models import Account
from apps.accounts.services import parse_day
from apps.catalog.models import CategoryGroup
from apps.governance.registration import ensure_email_available
from apps.ledger.models import Transaction
from apps.ledger.money import parse_amount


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


ERRORS = {
    "required": "Preencha este campo.",
    "max_length": "Use no máximo %(limit_value)d caracteres.",
}
MONEY_ATTRS = {"inputmode": "decimal", "placeholder": "Ex.: 1.234,56"}
DAY_WIDGET = {"min": 1, "max": 31}


def _parse_optional_amount(raw):
    return parse_amount(raw or "0,00")


def _parse_installments(raw) -> int:
    text = raw or "1"
    if not text.isdecimal() or not 1 <= int(text) <= 120:
        raise ValidationError("O número de parcelas deve ser de 1 a 120.")
    return int(text)


class ParsedField(forms.CharField):
    """Texto convertido por uma função que levanta ValidationError se for inválido."""

    def __init__(self, *, parser, **kwargs):
        super().__init__(error_messages=ERRORS, **kwargs)
        self.parser = parser

    def clean(self, value):
        return self.parser(super().clean(value))


class DayField(forms.DateField):
    """Data no formato do campo nativo do navegador."""

    def __init__(self, **kwargs):
        super().__init__(
            widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            input_formats=["%Y-%m-%d"],
            error_messages={"required": "Data inválida.", "invalid": "Data inválida."},
            **kwargs,
        )


class FinanceForm(forms.Form):
    """Base dos formulários financeiros, com o visual do sistema."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "c-input"

    @property
    def summary(self) -> str:
        """Resumo dos erros para o topo da página."""
        if not self.errors:
            return ""
        labels = [str(self.fields[name].label) for name in self.errors if name in self.fields]
        parts = list(self.non_field_errors())
        if labels:
            parts.append(f"Nada foi salvo. Corrija: {', '.join(labels)}.")
        return " ".join(parts)

    def focus_first_error(self) -> None:
        for name in self.fields:
            if name in self.errors:
                self.fields[name].widget.attrs["autofocus"] = True
                return


class CardConfigForm(FinanceForm):
    closing_day = forms.CharField(
        label="Dia de fechamento", widget=forms.NumberInput(attrs=DAY_WIDGET)
    )
    due_day = forms.CharField(
        label="Dia de vencimento", widget=forms.NumberInput(attrs=DAY_WIDGET)
    )
    limit_amount = forms.CharField(
        label="Limite (R$, opcional)",
        required=False,
        widget=forms.TextInput(attrs={**MONEY_ATTRS, "placeholder": "Ex.: 5.000,00"}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A própria leitura do dia explica o que falta.
        for name in ("closing_day", "due_day"):
            self.fields[name].required = False
            self.fields[name].widget.attrs["required"] = self.days_required

    days_required = True

    def is_card(self, cleaned) -> bool:
        return True

    def clean(self):
        cleaned = super().clean()
        if not self.is_card(cleaned):
            return cleaned
        for name, parser in (
            ("closing_day", lambda raw: parse_day(raw, "Dia de fechamento")),
            ("due_day", lambda raw: parse_day(raw, "Dia de vencimento")),
            ("limit_amount", _parse_optional_amount),
        ):
            try:
                cleaned[name] = parser(cleaned.get(name))
            except ValidationError as exc:
                self.add_error(name, exc)
        if (cleaned.get("limit_amount") or 0) < 0:
            self.add_error("limit_amount", "O limite não pode ser negativo.")
        return cleaned


class AccountForm(CardConfigForm):
    days_required = False
    field_order = ["name", "type", "initial_balance"]

    name = forms.CharField(
        label="Nome",
        max_length=Account._meta.get_field("name").max_length,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Nubank, Carteira"}),
    )
    type = forms.ChoiceField(
        label="Tipo",
        choices=[
            ("CHECKING", "Conta Corrente"),
            ("SAVINGS", "Poupança"),
            ("WALLET", "Carteira / Dinheiro"),
            ("CREDIT_CARD", "Cartão de Crédito"),
        ],
        error_messages={**ERRORS, "invalid_choice": "Tipo de conta inválido."},
    )
    initial_balance = ParsedField(
        label="Quanto há nela hoje? (R$)",
        required=False,
        initial="0,00",
        parser=_parse_optional_amount,
        widget=forms.TextInput(attrs=MONEY_ATTRS),
    )

    def is_card(self, cleaned) -> bool:
        return cleaned.get("type") == Account.AccountType.CREDIT_CARD


class StatementPaymentForm(FinanceForm):
    from_account_id = forms.ChoiceField(
        label="Conta que paga",
        error_messages=dict.fromkeys(
            ("required", "invalid_choice"),
            "Escolha uma conta ativa da família que não seja cartão.",
        ),
    )
    payment_date = DayField(label="Data do pagamento")

    def __init__(self, *args, accounts, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["from_account_id"].choices = [(str(a.id), a.name) for a in accounts]


class GroupForm(FinanceForm):
    name = forms.CharField(
        label="Nome do grupo",
        max_length=120,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Moradia, Salários"}),
    )
    dimension = forms.ChoiceField(
        label="Dimensão",
        choices=[("EXPENSE", "Despesa"), ("INCOME", "Receita")],
        error_messages={**ERRORS, "invalid_choice": "Dimensão inválida."},
    )


class CategoryForm(FinanceForm):
    group_id = forms.ChoiceField(
        label="Grupo",
        error_messages={**ERRORS, "invalid_choice": "Grupo não encontrado nesta família."},
    )
    name = forms.CharField(
        label="Nome da categoria",
        max_length=120,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Aluguel, Supermercado"}),
    )

    def __init__(self, *args, groups, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["group_id"].choices = [
            (str(g.id), f"{g.name} ({g.get_dimension_display()})") for g in groups
        ]


class TransactionForm(FinanceForm):
    tx_type = forms.ChoiceField(
        label="Tipo",
        choices=[("EXPENSE", "Despesa"), ("INCOME", "Receita")],
        error_messages={**ERRORS, "invalid_choice": "Tipo inválido."},
    )
    account_id = forms.ChoiceField(
        label="Conta",
        error_messages={**ERRORS, "invalid_choice": "Conta não encontrada nesta família."},
    )
    category_id = forms.ChoiceField(
        label="Categoria",
        error_messages={
            **ERRORS,
            "invalid_choice": "Categoria não encontrada nesta família.",
        },
    )
    amount = ParsedField(
        label="Valor (R$)", parser=parse_amount, widget=forms.TextInput(attrs=MONEY_ATTRS)
    )
    description = forms.CharField(
        label="Descrição",
        # Sobra espaço para o sufixo das parcelas, como " (12/120)".
        max_length=240,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Supermercado"}),
    )
    competence_date = DayField(label="Data")
    installments = ParsedField(
        label="Parcelas (só para despesa no cartão)",
        required=False,
        initial="1",
        parser=_parse_installments,
        widget=forms.NumberInput(attrs={"min": 1, "max": 120}),
    )

    def __init__(self, *args, accounts, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.accounts = {str(a.id): a for a in accounts}
        self.fields["account_id"].choices = [(k, a.name) for k, a in self.accounts.items()]
        self.categories = {str(c.id): c for c in categories}
        by_dimension = {
            dimension: [
                (key, f"{c.group.name} > {c.name}")
                for key, c in self.categories.items()
                if c.group.dimension == dimension
            ]
            for dimension in CategoryGroup.Dimension.values
        }
        # Os nomes dos grupos também são usados em static/web/js/lancamentos.js.
        self.fields["category_id"].choices = [
            ("", "Escolha uma categoria"),
            ("Despesas", by_dimension[CategoryGroup.Dimension.EXPENSE]),
            ("Receitas", by_dimension[CategoryGroup.Dimension.INCOME]),
        ]

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise ValidationError("O valor deve ser maior que zero.")
        return amount

    def clean(self):
        cleaned = super().clean()
        tx_type = cleaned.get("tx_type")
        category = self.categories.get(cleaned.get("category_id"))
        if tx_type and category and category.group.dimension != tx_type:
            belongs, wanted = (
                ("receita", "despesa")
                if tx_type == Transaction.Type.EXPENSE
                else ("despesa", "receita")
            )
            self.add_error(
                "category_id",
                f"A categoria '{category.name}' é de {belongs}. "
                f"Escolha uma categoria de {wanted}.",
            )
        account = self.accounts.get(cleaned.get("account_id"))
        cleaned["is_card_purchase"] = (
            account is not None
            and account.type == Account.AccountType.CREDIT_CARD
            and tx_type == Transaction.Type.EXPENSE
        )
        if cleaned["is_card_purchase"] and not hasattr(account, "credit_card_config"):
            self.add_error(
                "account_id",
                f"O cartão '{account.name}' ainda não tem os dias de fechamento e "
                "vencimento. Informe-os na página Contas e lance a compra de novo.",
            )
        return cleaned
