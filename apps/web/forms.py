from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import (
    password_validators_help_texts,
    validate_password,
)
from django.core.exceptions import ValidationError
from django.utils import translation

from apps.accounts.models import Account
from apps.accounts.services import parse_day
from apps.catalog.models import CategoryGroup, Nature
from apps.catalog.services import NATURE_CHOICES, NEED_CHOICES, CategoryMark
from apps.governance.registration import ensure_email_available
from apps.ledger.models import Transaction
from apps.integrations.statement_file import Columns
from apps.ledger.money import format_amount, format_brl, parse_amount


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
    password = forms.CharField(label="Senha", widget=forms.PasswordInput)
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
        if pw:
            self.check_password_rules(pw)
        if pw and cpw and pw != cpw:
            raise ValidationError("As senhas não coincidem.")
        return cleaned

    def check_password_rules(self, password: str) -> None:
        """As mesmas regras da troca de senha, comparando a senha com os dados da pessoa."""
        user = get_user_model()(
            username=self.cleaned_data.get("email", ""),
            email=self.cleaned_data.get("email", ""),
            first_name=self.cleaned_data.get("first_name", ""),
            last_name=self.cleaned_data.get("last_name", ""),
        )
        # Os textos das regras são do próprio Django.
        with translation.override("pt-br"):
            try:
                validate_password(password, user)
            except ValidationError as exc:
                self.add_error("password", exc.messages)

    @property
    def password_rules(self) -> list[str]:
        with translation.override("pt-br"):
            return [str(text) for text in password_validators_help_texts()]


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


def _parse_positive(raw) -> Decimal:
    amount = parse_amount(raw)
    if amount <= 0:
        raise ValidationError("O valor deve ser maior que zero.")
    return amount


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


CASH_ACCOUNT_ERRORS = dict.fromkeys(
    ("required", "invalid_choice"),
    "Escolha uma conta ativa da família que não seja cartão.",
)


class StatementPaymentForm(FinanceForm):
    from_account_id = forms.ChoiceField(
        label="Conta que paga",
        error_messages=CASH_ACCOUNT_ERRORS,
    )
    payment_date = DayField(label="Data do pagamento")

    def __init__(self, *args, accounts, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["from_account_id"].choices = [(str(a.id), a.name) for a in accounts]


class TransferForm(FinanceForm):
    """Transferência entre contas; `token` identifica este formulário."""

    token = forms.UUIDField(label="Formulário", widget=forms.HiddenInput)
    from_account_id = forms.ChoiceField(label="De", error_messages=CASH_ACCOUNT_ERRORS)
    to_account_id = forms.ChoiceField(label="Para", error_messages=CASH_ACCOUNT_ERRORS)
    amount = ParsedField(
        label="Valor (R$)",
        parser=_parse_positive,
        widget=forms.TextInput(attrs=MONEY_ATTRS),
    )
    competence_date = DayField(label="Data")
    description = forms.CharField(
        label="Descrição (opcional)",
        required=False,
        max_length=255,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Reserva do mês"}),
    )

    def __init__(self, *args, accounts, **kwargs):
        super().__init__(*args, **kwargs)
        choices = [
            ("", "Escolha uma conta"),
            *(
                (str(a.id), f"{a.name} (saldo {format_brl(a.current_balance)})")
                for a in accounts
            ),
        ]
        self.fields["from_account_id"].choices = choices
        self.fields["to_account_id"].choices = choices

    def clean_description(self):
        return self.cleaned_data["description"] or "Transferência"

    def clean(self):
        cleaned = super().clean()
        source = cleaned.get("from_account_id")
        if source and source == cleaned.get("to_account_id"):
            self.add_error("to_account_id", "Escolha uma conta diferente da de saída.")
        return cleaned

    def renew_token(self) -> None:
        """Permite enviar de novo depois de um formulário já usado."""
        self.data = {**self.data.dict(), "token": str(uuid4())}


class ImportFileForm(FinanceForm):
    MAX_SIZE = 1024 * 1024

    account_id = forms.ChoiceField(
        label="Conta ou cartão",
        error_messages={
            **ERRORS,
            "invalid_choice": "Escolha uma conta ativa da família ou um cartão configurado.",
        },
    )
    file = forms.FileField(
        label="Arquivo CSV",
        error_messages={
            "required": "Escolha um arquivo.",
            "invalid": "Escolha um arquivo.",
            "missing": "Escolha um arquivo.",
            "empty": "O arquivo está vazio.",
        },
        widget=forms.FileInput(attrs={"accept": ".csv,.txt,text/csv"}),
    )

    def __init__(self, *args, accounts, cards, **kwargs):
        super().__init__(*args, **kwargs)
        groups = (("Extrato de conta", accounts), ("Fatura de cartão", cards))
        self.fields["account_id"].choices = [
            ("", "Escolha uma opção"),
            *((label, [(str(a.id), a.name) for a in items]) for label, items in groups if items),
        ]

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file.size > self.MAX_SIZE:
            raise ValidationError("O arquivo passa de 1 MB. Exporte um período menor.")
        return file


class ImportColumnsForm(FinanceForm):
    """O que é cada coluna, quando o cabeçalho não é reconhecido."""

    date = forms.ChoiceField(label="Data", error_messages=ERRORS)
    description = forms.ChoiceField(label="Descrição", error_messages=ERRORS)
    amount = forms.ChoiceField(label="Valor (com sinal)", required=False)
    credit = forms.ChoiceField(label="Ou: entradas", required=False)
    debit = forms.ChoiceField(label="e saídas", required=False)
    installment = forms.ChoiceField(label="Parcela, se houver", required=False)

    def __init__(self, *args, columns, is_card, **kwargs):
        super().__init__(*args, **kwargs)
        if is_card:
            self.fields["amount"].label = "Valor em reais"
            self.fields["credit"].label = "Ou: créditos"
            self.fields["debit"].label = "e compras"
        else:
            del self.fields["installment"]
        choices = [("", "Escolha a coluna"), *((str(i), c) for i, c in enumerate(columns))]
        for field in self.fields.values():
            field.choices = choices

    def clean(self):
        cleaned = super().clean()
        has_sides = cleaned.get("credit") and cleaned.get("debit")
        if not cleaned.get("amount") and not has_sides:
            self.add_error("amount", "Escolha a coluna do valor, ou as duas de baixo.")
        chosen = [value for value in cleaned.values() if value]
        if len(chosen) != len(set(chosen)):
            self.add_error(None, "Cada coluna só pode ser usada uma vez.")
        return cleaned

    @property
    def columns(self) -> Columns:
        chosen = {k: int(v) for k, v in self.cleaned_data.items() if v}
        return Columns(**{**chosen, "description": (chosen["description"],)})


class ImportStatementForm(FinanceForm):
    """De qual fatura é o arquivo e o que os sinais dele querem dizer."""

    month = forms.ChoiceField(
        label="Fatura",
        error_messages={"required": "Escolha a fatura.", "invalid_choice": "Escolha a fatura."},
    )
    purchases = forms.ChoiceField(
        label="No arquivo, as compras são os valores",
        error_messages={
            "required": "Escolha uma opção.",
            "invalid_choice": "Escolha uma opção.",
        },
    )

    def __init__(self, *args, months, samples, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["month"].choices = [("", "Escolha a fatura"), *months]
        self.fields["purchases"].choices = [
            ("", "Escolha uma opção"),
            ("positive", f"positivos{samples['positive']}"),
            ("negative", f"negativos{samples['negative']}"),
        ]


class ImportConfirmForm(FinanceForm):
    expense_category = forms.ChoiceField(
        label="Categoria padrão das despesas", required=False
    )
    income_category = forms.ChoiceField(
        label="Categoria padrão das receitas", required=False
    )
    balance = forms.ChoiceField(
        label="O saldo da conta já inclui estes lançamentos?",
        error_messages={"required": "Escolha uma opção."},
    )

    def __init__(self, *args, expense_categories, income_categories, balance, **kwargs):
        super().__init__(*args, **kwargs)
        empty = ("", "Escolha uma categoria")
        self.fields["expense_category"].choices = [empty, *expense_categories]
        self.fields["income_category"].choices = [empty, *income_categories]
        self.fields["balance"].choices = [
            ("", "Escolha uma opção"),
            ("add", f"Não: somar os importados ao saldo atual ({balance})"),
            ("keep", f"Sim: manter o saldo em {balance}"),
        ]


class ImportCardConfirmForm(FinanceForm):
    expense_category = forms.ChoiceField(
        label="Categoria padrão das compras", required=False
    )
    bank_total = ParsedField(
        parser=_parse_optional_amount,
        label="Total da fatura no banco (opcional)",
        required=False,
        widget=forms.TextInput(
            attrs={"inputmode": "decimal", "placeholder": "Ex.: 1.234,56"}
        ),
    )

    def __init__(self, *args, expense_categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["expense_category"].choices = [
            ("", "Escolha uma categoria"),
            *expense_categories,
        ]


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
    nature = forms.ChoiceField(label="Fixa ou variável", required=False, choices=NATURE_CHOICES)
    need = forms.ChoiceField(label="Preciso ou quero", required=False, choices=NEED_CHOICES)

    def __init__(self, *args, groups, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["group_id"].choices = [
            (str(g.id), f"{g.name} ({g.get_dimension_display()})") for g in groups
        ]


class CategoryMarksForm(FinanceForm):
    """Marca várias categorias de despesa de uma vez."""

    def __init__(self, *args, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.categories = list(categories)
        for category in self.categories:
            is_fixed = category.default_nature == Nature.FIXED
            for prefix, label, choices, initial in (
                ("nature", "tipo", NATURE_CHOICES, Nature.FIXED if is_fixed else Nature.VARIABLE),
                ("need", "preciso ou quero", NEED_CHOICES, category.default_priority),
            ):
                self.fields[f"{prefix}_{category.id}"] = forms.ChoiceField(
                    label=f"{category.name}: {label}",
                    choices=choices,
                    initial=initial,
                    error_messages=dict.fromkeys(
                        ("required", "invalid_choice"), "Escolha uma opção."
                    ),
                    widget=forms.Select(attrs={"class": "c-input"}),
                )

    @property
    def rows(self) -> list[dict]:
        return [
            {
                "category": category,
                "nature": self[f"nature_{category.id}"],
                "need": self[f"need_{category.id}"],
            }
            for category in self.categories
        ]

    @property
    def marks(self) -> dict:
        return {
            category.id: CategoryMark(
                is_fixed=self.cleaned_data[f"nature_{category.id}"] == Nature.FIXED,
                need=self.cleaned_data[f"need_{category.id}"],
            )
            for category in self.categories
        }


def _parse_not_negative(raw) -> Decimal:
    amount = _parse_optional_amount(raw)
    if amount < 0:
        raise ValidationError("O valor não pode ser negativo.")
    return amount


class BudgetForm(FinanceForm):
    """Quanto a família pretende gastar em uma categoria no mês."""

    category_id = forms.ChoiceField(
        label="Categoria",
        error_messages={
            **ERRORS,
            "invalid_choice": "Categoria de despesa não encontrada nesta família.",
        },
    )
    planned_amount = ParsedField(
        label="Valor do mês (R$)",
        parser=_parse_positive,
        widget=forms.TextInput(attrs=MONEY_ATTRS),
    )

    def __init__(self, *args, categories, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category_id"].choices = [
            ("", "Escolha uma categoria"),
            *((str(c.id), f"{c.group.name} > {c.name}") for c in categories),
        ]


class GoalForm(FinanceForm):
    """Objetivo da família. O valor guardado é informado à mão."""

    name = forms.CharField(
        label="Nome",
        max_length=120,
        error_messages=ERRORS,
        widget=forms.TextInput(attrs={"placeholder": "Ex.: Reserva de emergência"}),
    )
    target_amount = ParsedField(
        label="Quanto quer juntar (R$)",
        parser=_parse_positive,
        widget=forms.TextInput(attrs=MONEY_ATTRS),
    )
    current_amount = ParsedField(
        label="Quanto já tem (R$)",
        parser=_parse_not_negative,
        required=False,
        widget=forms.TextInput(attrs={**MONEY_ATTRS, "placeholder": "0,00"}),
    )
    target_date = DayField(label="Até quando (opcional)", required=False)


def _month_start(day: date, offset: int) -> date:
    """Primeiro dia do mês, `offset` meses depois (ou antes) de `day`."""
    months = day.year * 12 + day.month - 1 + offset
    return date(months // 12, months % 12 + 1, 1)


def _choice_label(choices, value: str) -> str:
    """Texto da opção escolhida, mesmo dentro de um grupo."""
    for key, label in choices:
        if isinstance(label, (list, tuple)):
            found = _choice_label(label, value)
            if found:
                return found
        elif key == value:
            return label
    return ""


def _category_groups(categories, *, mark_removed: bool = False) -> list:
    """Categorias separadas por tipo, para usar em um campo de escolha."""
    # Os nomes dos grupos também são usados em static/web/js/lancamentos.js.
    return [
        (
            label,
            [
                (
                    str(c.id),
                    f"{c.group.name} > {c.name}"
                    + (" (removida)" if mark_removed and not c.is_active else ""),
                )
                for c in categories
                if c.group.dimension == dimension
            ],
        )
        for label, dimension in (
            ("Despesas", CategoryGroup.Dimension.EXPENSE),
            ("Receitas", CategoryGroup.Dimension.INCOME),
        )
    ]


class TransactionFilterForm(FinanceForm):
    """Busca da lista de lançamentos; todos os campos são opcionais."""

    q = forms.CharField(
        label="Buscar por descrição ou valor",
        required=False,
        max_length=255,
        error_messages=ERRORS,
        widget=forms.TextInput(
            attrs={"type": "search", "placeholder": "Ex.: farmácia ou 120,50"}
        ),
    )
    periodo = forms.ChoiceField(
        label="Período",
        required=False,
        choices=[
            ("", "Todo o período"),
            ("este-mes", "Este mês"),
            ("mes-passado", "Mês passado"),
            ("3-meses", "Últimos 3 meses"),
            ("datas", "Entre datas"),
        ],
        error_messages={"invalid_choice": "Período inválido."},
    )
    tipo = forms.ChoiceField(
        label="Tipo",
        required=False,
        choices=[("", "Todos"), *Transaction.Type.choices],
        error_messages={"invalid_choice": "Tipo inválido."},
    )
    situacao = forms.ChoiceField(
        label="Situação",
        required=False,
        choices=[("", "Todas"), ("paga", "Pago"), ("aberta", "Em aberto")],
        error_messages={"invalid_choice": "Situação inválida."},
    )
    conta = forms.ChoiceField(
        label="Conta",
        required=False,
        error_messages={"invalid_choice": "Conta não encontrada nesta família."},
    )
    categoria = forms.ChoiceField(
        label="Categoria",
        required=False,
        error_messages={"invalid_choice": "Categoria não encontrada nesta família."},
    )
    de = DayField(label="De", required=False)
    ate = DayField(label="Até", required=False)

    def __init__(self, *args, accounts, categories, today, **kwargs):
        super().__init__(*args, **kwargs)
        self.today = today
        self.fields["conta"].choices = [
            ("", "Todas"),
            *(
                (str(a.id), a.name if a.is_active else f"{a.name} (removida)")
                for a in accounts
            ),
        ]
        self.fields["categoria"].choices = [("", "Todas"), *_category_groups(categories, mark_removed=True)]

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("de"), cleaned.get("ate")
        period = cleaned.get("periodo")
        if period and period != "datas":
            if start or end:
                self.add_error(
                    "periodo", 'Para usar as datas, escolha o período "Entre datas".'
                )
            first, last = {
                "este-mes": (0, 0),
                "mes-passado": (-1, -1),
                "3-meses": (-2, 0),
            }[period]
            cleaned["de"] = _month_start(self.today, first)
            cleaned["ate"] = _month_start(self.today, last + 1) - timedelta(days=1)
        elif start and end and start > end:
            self.add_error("ate", "A data final deve ser igual ou depois da inicial.")
        return cleaned

    @property
    def is_active(self) -> bool:
        return any(self.data.get(name) for name in self.fields)

    @property
    def has_details(self) -> bool:
        """Algum filtro fora da barra principal: a área extra já abre aberta."""
        main = ("q", "periodo")
        return any(self.data.get(name) for name in self.fields if name not in main)

    @property
    def active_labels(self) -> list[str]:
        """Filtros em uso, como a pessoa os escolheu."""
        labels = []
        for name, field in self.fields.items():
            value = self.data.get(name)
            if not value or name in self.errors:
                continue
            if name == "q":
                text = f'"{value}"'
            elif isinstance(field, forms.DateField):
                text = f"{field.clean(value):%d/%m/%Y}"
            else:
                text = _choice_label(field.choices, value)
            labels.append(f"{field.label}: {text}" if name != "q" else text)
        return labels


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
        self.fields["category_id"].choices = [
            ("", "Escolha uma categoria"),
            *_category_groups(categories),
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
        if cleaned["is_card_purchase"]:
            self.check_card_purchase(account)
        return cleaned

    def check_card_purchase(self, account) -> None:
        if not hasattr(account, "credit_card_config"):
            self.add_error(
                "account_id",
                f"O cartão '{account.name}' ainda não tem os dias de fechamento e "
                "vencimento. Informe-os na página Contas e lance a compra de novo.",
            )


class TransactionEditForm(TransactionForm):
    """Os mesmos campos do lançamento, só com os que podem mudar neste caso."""

    own_need = forms.ChoiceField(
        label="Este gasto foi",
        required=False,
        choices=[
            ("", "Como a categoria"),
            ("ESSENTIAL", "Preciso"),
            ("SUPERFLUOUS", "Quero"),
        ],
        error_messages={"invalid_choice": "Escolha uma opção."},
    )

    def __init__(self, *args, current: dict, **kwargs):
        initial = {**current, **kwargs.pop("initial", {})}
        if "amount" in current:
            initial["amount"] = format_amount(current["amount"])
        super().__init__(*args, initial=initial, **kwargs)
        self.current = current
        for name in self.fields.keys() - current.keys():
            del self.fields[name]

    def check_card_purchase(self, account) -> None:
        was_purchase = self.current.get("tx_type") == Transaction.Type.EXPENSE
        if not (was_purchase and account.id == self.current.get("account_id")):
            self.add_error(
                "account_id",
                "Para passar uma despesa para o cartão, exclua este lançamento e "
                "registre a compra de novo.",
            )

    @property
    def values(self) -> dict:
        """Valores validados, com os tipos usados pelo serviço."""
        return {
            name: UUID(value) if name in ("account_id", "category_id") else value
            for name, value in self.cleaned_data.items()
            if name in self.fields
        }
