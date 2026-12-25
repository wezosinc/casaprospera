"""Importação de extrato ou fatura: enviar o arquivo, conferir cada linha e confirmar."""

from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from apps.accounts.models import Account
from apps.accounts.services import (
    get_credit_card_cycle,
    list_cash_accounts,
    list_configured_cards,
)
from apps.governance.services import get_current_family, require_writer
from apps.integrations.card_file import (
    are_purchases_positive,
    get_last_month,
    is_payment,
    prepare_card_rows,
    suggest_statement_month,
)
from apps.integrations.models import BankStatementImport
from apps.integrations.services import (
    AlreadyImportedError,
    Decision,
    ensure_can_undo,
    import_statement,
    suggest_categories,
    undo_import,
)
from apps.integrations.statement_file import (
    UnknownColumnsError,
    decode_statement,
    list_columns,
    parse_statement,
    parse_with_columns,
)
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.money import format_brl
from apps.ledger.services import (
    RowMatch,
    StatementPaidError,
    StatementRow,
    add_months,
    get_statement_dates,
    get_statement_total,
    match_statement_rows,
)

from .demo_data import get_example_file
from .forms import (
    ImportCardConfirmForm,
    ImportColumnsForm,
    ImportConfirmForm,
    ImportFileForm,
    ImportStatementForm,
)
from .views import (
    STALE_FORM,
    _active_categories,
    _balance,
    _is_stale_form,
    _removal_view,
    _transactions_page,
)

MAX_LINES = 500
RECENT_IMPORTS = 10
# Faturas oferecidas antes da sugerida e depois da última possível.
MONTHS_BEFORE, MONTHS_AFTER = 12, 2
EXPIRED = "A conferência expirou ou não é mais válida. Envie o arquivo de novo."


class PreviewStore:
    """Dados da conferência, guardados na própria página e assinados.

    O extrato não fica no servidor. A assinatura impede mudar os dados e só vale para
    a mesma pessoa e família, por tempo limitado.
    """

    MAX_AGE = 2 * 60 * 60

    def __init__(self, request, family, step):
        self.salt = f"import:{step}:{request.user.pk}:{family.id}"

    def pack(self, data: dict) -> str:
        return signing.dumps(data, salt=self.salt, compress=True)

    def unpack(self, text: str) -> dict:
        try:
            return signing.loads(text, salt=self.salt, max_age=self.MAX_AGE)
        except signing.BadSignature as exc:
            raise ValidationError(EXPIRED) from exc


def _pack_parsed(parsed) -> dict:
    return {
        "rows": [
            (row.day.isoformat(), row.description, str(row.amount))
            for row in parsed.rows
        ],
        "lines": parsed.lines,
        "errors": parsed.errors,
        "ignored": parsed.ignored,
    }


def _unpack_rows(data) -> list[StatementRow]:
    return [
        StatementRow(date.fromisoformat(day), description, Decimal(amount))
        for day, description, amount in data["rows"]
    ]


def _check_size(parsed) -> None:
    if len(parsed.rows) + len(parsed.errors) > MAX_LINES:
        raise ValidationError(
            f"O arquivo tem mais de {MAX_LINES} lançamentos. Exporte um período menor "
            "no site do banco e importe em partes."
        )
    if not parsed.rows and not parsed.errors:
        raise ValidationError("Não há lançamentos neste arquivo.")


class Preview:
    """Conferência de um extrato: o que cada linha é e o que pode ser feito com ela."""

    template = "web/importar_conferir.html"

    def __init__(self, family, data):
        self.family = family
        self.data = data
        # Contas para onde uma linha pode ser transferência.
        self.accounts = {str(a.id): a for a in list_cash_accounts(family.id)}
        self.account = self.accounts.pop(data["account_id"], None)
        if self.account is None:
            raise ValidationError("Esta conta não está mais disponível.")
        self.rows = _unpack_rows(data)
        self.categories = {str(c.id): c for c in _active_categories(family)}

    def categories_of(self, dimension) -> list[tuple[str, str]]:
        return sorted(
            (
                (key, f"{c.group.name} > {c.name}")
                for key, c in self.categories.items()
                if c.group.dimension == dimension
            ),
            key=lambda choice: choice[1].lower(),
        )

    def confirm_form(self, data=None) -> ImportConfirmForm:
        return ImportConfirmForm(
            data,
            expense_categories=self.categories_of("EXPENSE"),
            income_categories=self.categories_of("INCOME"),
            balance=format_brl(_balance(self.account)),
        )

    def import_options(self, form) -> dict:
        """O que muda na gravação conforme as respostas do formulário."""
        return {
            "defaults": {
                "EXPENSE": form.cleaned_data["expense_category"],
                "INCOME": form.cleaned_data["income_category"],
            },
            "keep_balance": form.cleaned_data["balance"] == "keep",
        }

    def set_aside(self, item) -> bool:
        """Separa uma linha que não pode ser importada."""
        return False

    def decide(self, post, defaults):
        """Função que lê a escolha enviada para cada linha."""

        def choose(index, match) -> Decision:
            row = self.rows[index]
            if self.set_aside({"row": row}):
                return Decision(Decision.Action.SKIP)
            choice = post.get(f"row_{index}")
            kind = "INCOME" if row.amount > 0 else "EXPENSE"
            if choice in (Decision.Action.SKIP, Decision.Action.SAME):
                return Decision(Decision.Action(choice))
            if choice == "":
                choice = defaults[kind]
                if not choice:
                    name = "income_category" if kind == "INCOME" else "expense_category"
                    raise ValidationError({name: "Escolha uma categoria."})
            category = self.categories.get(choice)
            if category and category.group.dimension == kind:
                return Decision(Decision.Action.RECORD, category.id)
            prefix, _, account_id = (choice or "").partition(":")
            if prefix == "transfer" and account_id in self.accounts:
                return Decision(
                    Decision.Action.TRANSFER, self.accounts[account_id].id
                )
            raise ValidationError(
                f"Linha {self.data['lines'][index]}: escolha o que fazer com ela."
            )

        return choose

    def context(self, post=None, **_) -> dict:
        """Linhas prontas para exibir, com a escolha já enviada ou a sugerida."""
        matches = match_statement_rows(account_id=self.account.id, rows=self.rows)
        suggestions = suggest_categories(family_id=self.family.id, rows=self.rows)
        found = {
            tx.id: tx
            for tx in Transaction.objects.filter(
                id__in=[m.transaction_id for m in matches if m.transaction_id]
            ).select_related("statement")
        }
        choices = {kind: self.categories_of(kind) for kind in ("EXPENSE", "INCOME")}
        listed, recorded = [], []
        totals = {"EXPENSE": Decimal("0.00"), "INCOME": Decimal("0.00")}
        for index, (row, match) in enumerate(zip(self.rows, matches)):
            kind = "INCOME" if row.amount > 0 else "EXPENSE"
            item = {
                "name": f"row_{index}",
                "row": row,
                "kind": kind,
                "match": match.kind.value,
                "found": found.get(match.transaction_id),
            }
            if match.kind == RowMatch.Kind.RECORDED:
                recorded.append(item)
                continue
            if self.set_aside(item):
                continue
            is_new = match.kind == RowMatch.Kind.NEW
            if is_new:
                totals[kind] += abs(row.amount)
            options = [] if is_new else [("same", "Já está lançado: não importar")]
            suggested = str(suggestions[index] or "")
            if suggested:
                label = dict(choices[kind])[suggested]
                options.append((suggested, f"{label} (sugestão)"))
            options += [("", "Usar a categoria padrão"), ("skip", "Não importar")]
            side = "de" if kind == "INCOME" else "para"
            transfers = [
                (f"transfer:{key}", f"Transferência {side} {account.name}")
                for key, account in self.accounts.items()
            ]
            item["selected"] = (post or {}).get(item["name"], options[0][0])
            item["options"] = options
            item["transfers"] = transfers
            item["categories"] = [c for c in choices[kind] if c[0] != suggested]
            listed.append(item)
        return {
            "account": self.account,
            "filename": self.data["filename"],
            "listed": listed,
            "recorded": recorded,
            "errors": self.data["errors"],
            "ignored": self.data["ignored"],
            "doubtful": sum(item["match"] != "new" for item in listed),
            "new_count": sum(item["match"] == "new" for item in listed),
            "income": totals["INCOME"],
            "expense": totals["EXPENSE"],
            "first_day": min((row.day for row in self.rows), default=None),
            "last_day": max((row.day for row in self.rows), default=None),
        }


class CardPreview(Preview):
    """Conferência de uma fatura: só as compras entram, todas na fatura escolhida."""

    template = "web/importar_conferir_fatura.html"

    def __init__(self, family, data):
        self.family = family
        self.data = data
        self.accounts = {}
        self.account = _find_card(family, data["account_id"])
        if self.account is None:
            raise ValidationError("Este cartão não está mais disponível.")
        self.month = date.fromisoformat(data["month"])
        cycle = get_credit_card_cycle(self.account.id)
        self.closing_date, self.due_date = get_statement_dates(self.month, cycle)
        self.rows = prepare_card_rows(
            _unpack_rows(data),
            purchases_positive=data["purchases"] == "positive",
            closing_date=self.closing_date,
        )
        self.categories = {str(c.id): c for c in _active_categories(family)}
        self.refunded = sum(
            (row.amount for row in self.rows if row.amount > 0 and not is_payment(row)),
            Decimal("0.00"),
        )

    def confirm_form(self, data=None) -> ImportCardConfirmForm:
        return ImportCardConfirmForm(data, expense_categories=self.categories_of("EXPENSE"))

    def import_options(self, form) -> dict:
        return {
            "defaults": {"EXPENSE": form.cleaned_data["expense_category"]},
            "statement_month": self.month,
        }

    def set_aside(self, item) -> bool:
        return item["row"].amount > 0

    def compare(self, total, bank_total) -> dict:
        """A fatura do sistema ao lado da do banco."""
        expected = total - self.refunded
        difference = None if bank_total is None else bank_total - expected
        return {"total": total, "expected": expected, "difference": difference}

    def context(self, post=None, bank_total=None) -> dict:
        context = super().context(post)
        matches = match_statement_rows(account_id=self.account.id, rows=self.rows)
        credits = [
            {"row": row, "is_recorded": match.kind != RowMatch.Kind.NEW}
            for row, match in zip(self.rows, matches)
            if row.amount > 0
        ]
        chosen = sum(
            (
                -item["row"].amount
                for item in context["listed"]
                if item["selected"] not in (Decision.Action.SKIP, Decision.Action.SAME)
            ),
            Decimal("0.00"),
        )
        for item in context["listed"] + context["recorded"]:
            found = item["found"]
            if found and found.statement and found.statement.reference_month != self.month:
                item["other_month"] = found.statement.reference_month
        before = get_statement_total(account_id=self.account.id, month=self.month)
        return {
            **context,
            "recorded": [i for i in context["recorded"] if i["row"].amount < 0],
            "payments": [c for c in credits if is_payment(c["row"])],
            "refunds": [c for c in credits if not is_payment(c["row"])],
            "refunded": self.refunded,
            "month": self.month,
            "due_date": self.due_date,
            "purchases_positive": self.data["purchases"] == "positive",
            "chosen": chosen,
            "before": before,
            **self.compare(before + chosen, bank_total),
        }


def _find_card(family, account_id):
    return list_configured_cards(family.id).filter(id=account_id).first()


def _open_preview(family, data) -> Preview:
    return CardPreview(family, data) if "month" in data else Preview(family, data)


def _statement_form(card, rows, data=None, initial=None) -> ImportStatementForm:
    """Pergunta a fatura e os sinais, já com o que o arquivo sugere."""
    cycle = get_credit_card_cycle(card.id)
    suggested = suggest_statement_month(rows, cycle)
    paid = set(
        CreditCardStatement.objects.filter(
            account_id=card.id, status=CreditCardStatement.Status.PAID
        ).values_list("reference_month", flat=True)
    )
    months = []
    month = add_months(suggested, -MONTHS_BEFORE)
    last = add_months(get_last_month(rows, cycle), MONTHS_AFTER)
    while month <= last:
        _, due_date = get_statement_dates(month, cycle)
        label = f"{month:%m/%Y}, vence em {due_date:%d/%m/%Y}"
        months.append((month.isoformat(), label + (" (já paga)" if month in paid else "")))
        month = add_months(month, 1)
    samples = {}
    for name, is_sample in (
        ("positive", lambda row: row.amount > 0),
        ("negative", lambda row: row.amount < 0),
    ):
        found = [row for row in rows if is_sample(row)]
        row = next((row for row in found if not is_payment(row)), found[0] if found else None)
        samples[name] = (
            f" (ex.: {row.description[:30]}, {format_brl(row.amount)})" if row else " (nenhum)"
        )
    guess = {True: "positive", False: "negative", None: ""}[are_purchases_positive(rows)]
    return ImportStatementForm(
        data,
        initial=initial or {"month": suggested.isoformat(), "purchases": guess},
        months=months,
        samples=samples,
    )


def _read_upload(file) -> str:
    if not file.name.lower().endswith((".csv", ".txt")):
        raise ValidationError(
            "Envie um arquivo CSV. No site do banco, exporte o extrato em CSV."
        )
    return decode_statement(file.read())


@never_cache
@login_required(login_url="/app/login/")
def import_view(request):
    """Etapas da importação, todas neste endereço."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_writer(request.user, family.id)
    accounts = list_cash_accounts(family.id).order_by("name")
    cards = list_configured_cards(family.id).order_by("name")
    previews = PreviewStore(request, family, "preview")
    texts = PreviewStore(request, family, "columns")
    card_files = PreviewStore(request, family, "statement")
    action = request.POST.get("action") if request.method == "POST" else None
    file_form = ImportFileForm(accounts=accounts, cards=cards)

    def show_file_form(error=None):
        return render(
            request,
            "web/importar.html",
            {
                "family": family,
                "form": file_form,
                "accounts": accounts or cards,
                "categories": _active_categories(family),
                "imports": _recent_imports(family),
                "error": error,
                "max_lines": MAX_LINES,
            },
        )

    def show_preview(preview, form, *, error=None, **context):
        return render(
            request,
            preview.template,
            {
                "family": family,
                "form": form,
                "packed": previews.pack(preview.data),
                "error": error,
                **preview.context(**context),
            },
        )

    def show_columns(text, account_id, filename, data=None):
        """Pede as colunas; com `data`, já tenta ler o arquivo com as escolhidas."""
        columns = list_columns(text)
        is_card = _find_card(family, account_id) is not None
        form = ImportColumnsForm(data, columns=columns, is_card=is_card)
        error = None
        if form.is_bound:
            if form.is_valid():
                parsed = parse_with_columns(text, form.columns)
                return start_preview(parsed, account_id, filename)
            form.focus_first_error()
            error = form.summary
        packed = texts.pack(
            {"text": text, "account_id": account_id, "filename": filename}
        )
        context = {"family": family, "form": form, "packed": packed, "error": error}
        context["is_card"] = is_card
        return render(request, "web/importar_colunas.html", context)

    def show_statement(data, post=None, initial=None):
        """Pergunta de qual fatura é o arquivo; com `post`, já abre a conferência."""
        card = _find_card(family, data["account_id"])
        if card is None:
            raise ValidationError("Este cartão não está mais disponível.")
        rows = _unpack_rows(data)
        form = _statement_form(card, rows, post, initial)
        error = None
        if form.is_bound:
            if form.is_valid():
                month = date.fromisoformat(form.cleaned_data["month"])
                if not CreditCardStatement.objects.filter(
                    account_id=card.id,
                    reference_month=month,
                    status=CreditCardStatement.Status.PAID,
                ).exists():
                    preview = CardPreview(family, {**data, **form.cleaned_data})
                    return show_preview(preview, preview.confirm_form())
                form.add_error("month", StatementPaidError(month))
            form.focus_first_error()
            error = form.summary
        context = {
            "family": family,
            "card": card,
            "form": form,
            "packed": card_files.pack(data),
            "filename": data["filename"],
            "error": error,
            "is_unsure": are_purchases_positive(rows) is None,
        }
        return render(request, "web/importar_fatura.html", context)

    def start_preview(parsed, account_id, filename):
        _check_size(parsed)
        data = {
            "id": str(uuid4()),
            "account_id": account_id,
            "filename": filename,
            **_pack_parsed(parsed),
        }
        if parsed.rows and _find_card(family, account_id):
            return show_statement(data)
        preview = Preview(family, data)
        return show_preview(preview, preview.confirm_form())

    if action is None:
        return show_file_form()
    if _is_stale_form(request, family):
        return show_file_form(STALE_FORM)

    try:
        if action == "columns":
            sent = texts.unpack(request.POST.get("packed", ""))
            return show_columns(
                sent["text"], sent["account_id"], sent["filename"], request.POST
            )
        if action == "statement":
            return show_statement(
                card_files.unpack(request.POST.get("packed", "")), request.POST
            )
        if action in ("change", "review", "confirm"):
            data = previews.unpack(request.POST.get("packed", ""))
            preview = _open_preview(family, data)
            if action == "change" and "month" in data:
                kept = {name: data.pop(name) for name in ("month", "purchases")}
                return show_statement(data, initial=kept)
            form = preview.confirm_form(request.POST)
            if action == "review" and form.is_valid():
                bank_total = form.cleaned_data.get("bank_total")
                return show_preview(
                    preview, form, post=request.POST, bank_total=bank_total
                )
            if action == "confirm" and form.is_valid():
                try:
                    return _confirm(request, family, member, preview, form)
                except AlreadyImportedError:
                    raise
                except ValidationError as exc:
                    form.add_error(None, exc)
            form.focus_first_error()
            return show_preview(preview, form, error=form.summary, post=request.POST)

        if settings.DEMO:
            account, filename, text = get_example_file(
                family.id, request.POST.get("example"), timezone.localdate()
            )
            is_card = account.type == Account.AccountType.CREDIT_CARD
            parsed = parse_statement(text, is_card=is_card)
            return start_preview(parsed, str(account.id), filename)

        file_form = ImportFileForm(
            request.POST, request.FILES, accounts=accounts, cards=cards
        )
        if not file_form.is_valid():
            file_form.focus_first_error()
            return show_file_form(file_form.summary)
        file = file_form.cleaned_data["file"]
        account_id, filename = file_form.cleaned_data["account_id"], file.name[:255]
        text = _read_upload(file)
        try:
            is_card = _find_card(family, account_id) is not None
            parsed = parse_statement(text, is_card=is_card)
        except UnknownColumnsError:
            return show_columns(text, account_id, filename)
        return start_preview(parsed, account_id, filename)
    except ValidationError as exc:
        return show_file_form(" ".join(exc.messages))


def _confirm(request, family, member, preview, form):
    options = preview.import_options(form)
    record = import_statement(
        import_id=UUID(preview.data["id"]),
        family_id=family.id,
        account_id=preview.account.id,
        created_by_member_id=member.id,
        filename=preview.data["filename"],
        rows=preview.rows,
        decide=preview.decide(request.POST, options.pop("defaults")),
        **options,
    )
    refused = len(preview.data["errors"])
    messages.success(
        request,
        f"Importação concluída. Gravados: {record.rows_count}. "
        f"Não importados: {record.skipped_count}. Com erro: {refused}.",
    )
    if form.cleaned_data.get("bank_total") is not None:
        total = get_statement_total(account_id=preview.account.id, month=preview.month)
        difference = preview.compare(total, form.cleaned_data["bank_total"])["difference"]
        if difference:
            messages.warning(
                request,
                f"A fatura do banco e a do sistema diferem em {format_brl(abs(difference))}, "
                "já descontados os estornos do arquivo.",
            )
    return redirect("web:app_import_detail", import_id=record.id)


def _recent_imports(family) -> list[BankStatementImport]:
    records = list(
        BankStatementImport.objects.filter(family_id=family.id).order_by(
            "-imported_at"
        )[:RECENT_IMPORTS]
    )
    names = dict(Account.objects.filter(family_id=family.id).values_list("id", "name"))
    for record in records:
        record.account_name = names.get(record.account_id, "")
    return records


@login_required(login_url="/app/login/")
def import_detail_view(request, import_id):
    """Lançamentos criados por uma importação."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    require_writer(request.user, family.id)
    record = get_object_or_404(BankStatementImport, id=import_id, family_id=family.id)
    account = get_object_or_404(Account, id=record.account_id, family_id=family.id)
    created = Transaction.objects.filter(family_id=family.id, import_id=record.id)
    statement = CreditCardStatement.objects.filter(transactions__in=created).first()
    page = _transactions_page(
        family,
        created.order_by("-competence_date", "created_at", "id"),
        request.GET.get("pagina"),
    )
    return render(
        request,
        "web/importacao.html",
        {
            "family": family,
            "record": record,
            "account": account,
            "balance": _balance(account),
            "statement": statement,
            "statement_total": statement
            and get_statement_total(
                account_id=account.id, month=statement.reference_month
            ),
            "is_card": account.type == Account.AccountType.CREDIT_CARD,
            "transactions": page,
            "can_write": True,
        },
    )


@login_required(login_url="/app/login/")
def undo_import_view(request, import_id):
    """Confirma e desfaz uma importação inteira."""

    def describe(record):
        created = Transaction.objects.filter(
            family_id=record.family_id, import_id=record.id
        )
        count = created.count()
        if not count and not record.balance_adjustment:
            raise ValidationError("Não há mais lançamentos desta importação.")
        ensure_can_undo(created)
        is_card = Account.objects.filter(
            id=record.account_id, type=Account.AccountType.CREDIT_CARD
        ).exists()
        restored = "o total da fatura" if is_card else "o saldo da conta"
        edited = created.filter(version__gt=1).count()
        consequence = (
            f"Os lançamentos criados por ela serão apagados e {restored} volta ao "
            "que era antes. Não é possível recuperar depois, mas você pode importar o "
            "arquivo de novo."
        )
        if edited:
            consequence += f" Inclui os que você já editou: {edited}."
        return {
            "title": "Desfazer importação",
            "details": [
                ("Arquivo", record.filename),
                ("Lançamentos", count),
            ],
            "consequence": consequence,
            "submit_label": "Desfazer importação",
        }

    def remove(family, record):
        count = undo_import(family_id=family.id, import_id=record.id)
        return f"Importação desfeita. Lançamentos apagados: {count}."

    return _removal_view(
        request,
        list_url="web:app_import",
        load=lambda family: get_object_or_404(
            BankStatementImport, id=import_id, family_id=family.id
        ),
        describe=describe,
        remove=remove,
    )
