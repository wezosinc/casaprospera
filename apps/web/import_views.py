"""Importação de extrato: enviar o arquivo, conferir cada linha e confirmar."""

from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache

from apps.accounts.models import Account
from apps.accounts.services import list_cash_accounts
from apps.governance.services import get_current_family, require_writer
from apps.integrations.models import BankStatementImport
from apps.integrations.services import (
    AlreadyImportedError,
    Decision,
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
from apps.ledger.models import Transaction
from apps.ledger.money import format_brl
from apps.ledger.services import RowMatch, StatementRow, match_statement_rows

from .forms import ImportColumnsForm, ImportConfirmForm, ImportFileForm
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

    def __init__(self, family, data):
        self.family = family
        self.data = data
        self.accounts = {str(a.id): a for a in list_cash_accounts(family.id)}
        self.account = self.accounts.pop(data["account_id"], None)
        if self.account is None:
            raise ValidationError("Esta conta não está mais disponível.")
        self.rows = [
            StatementRow(date.fromisoformat(day), description, Decimal(amount))
            for day, description, amount in data["rows"]
        ]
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

    def decide(self, post, defaults):
        """Função que lê a escolha enviada para cada linha."""

        def choose(index, match) -> Decision:
            row = self.rows[index]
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

    def context(self, post=None) -> dict:
        """Linhas prontas para exibir, com a escolha já enviada ou a sugerida."""
        matches = match_statement_rows(account_id=self.account.id, rows=self.rows)
        suggestions = suggest_categories(family_id=self.family.id, rows=self.rows)
        found = {
            tx.id: tx
            for tx in Transaction.objects.filter(
                id__in=[m.transaction_id for m in matches if m.transaction_id]
            )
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
    previews = PreviewStore(request, family, "preview")
    texts = PreviewStore(request, family, "columns")
    action = request.POST.get("action") if request.method == "POST" else None
    file_form = ImportFileForm(accounts=accounts)

    def show_file_form(error=None):
        return render(
            request,
            "web/importar.html",
            {
                "family": family,
                "form": file_form,
                "accounts": accounts,
                "categories": _active_categories(family),
                "imports": _recent_imports(family),
                "error": error,
                "max_lines": MAX_LINES,
            },
        )

    def show_preview(preview, form, *, error=None, post=None):
        return render(
            request,
            "web/importar_conferir.html",
            {
                "family": family,
                "form": form,
                "packed": previews.pack(preview.data),
                "error": error,
                **preview.context(post),
            },
        )

    def show_columns(text, account_id, filename, data=None):
        """Pede as colunas; com `data`, já tenta ler o arquivo com as escolhidas."""
        columns = list_columns(text)
        form = ImportColumnsForm(data, columns=columns)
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
        return render(request, "web/importar_colunas.html", context)

    def start_preview(parsed, account_id, filename):
        _check_size(parsed)
        preview = Preview(
            family,
            {
                "id": str(uuid4()),
                "account_id": account_id,
                "filename": filename,
                **_pack_parsed(parsed),
            },
        )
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
        if action == "confirm":
            preview = Preview(family, previews.unpack(request.POST.get("packed", "")))
            form = preview.confirm_form(request.POST)
            if form.is_valid():
                try:
                    return _confirm(request, family, member, preview, form)
                except AlreadyImportedError:
                    raise
                except ValidationError as exc:
                    form.add_error(None, exc)
            form.focus_first_error()
            return show_preview(preview, form, error=form.summary, post=request.POST)

        file_form = ImportFileForm(request.POST, request.FILES, accounts=accounts)
        if not file_form.is_valid():
            file_form.focus_first_error()
            return show_file_form(file_form.summary)
        file = file_form.cleaned_data["file"]
        account_id, filename = file_form.cleaned_data["account_id"], file.name[:255]
        text = _read_upload(file)
        try:
            parsed = parse_statement(text)
        except UnknownColumnsError:
            return show_columns(text, account_id, filename)
        return start_preview(parsed, account_id, filename)
    except ValidationError as exc:
        return show_file_form(" ".join(exc.messages))


def _confirm(request, family, member, preview, form):
    record = import_statement(
        import_id=UUID(preview.data["id"]),
        family_id=family.id,
        account_id=preview.account.id,
        created_by_member_id=member.id,
        filename=preview.data["filename"],
        rows=preview.rows,
        decide=preview.decide(
            request.POST,
            {
                "EXPENSE": form.cleaned_data["expense_category"],
                "INCOME": form.cleaned_data["income_category"],
            },
        ),
        keep_balance=form.cleaned_data["balance"] == "keep",
    )
    refused = len(preview.data["errors"])
    messages.success(
        request,
        f"Importação concluída. Gravados: {record.rows_count}. "
        f"Não importados: {record.skipped_count}. Com erro: {refused}.",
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
        edited = created.filter(version__gt=1).count()
        consequence = (
            "Os lançamentos criados por ela serão apagados e o saldo da conta volta ao "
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
