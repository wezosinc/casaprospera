from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F

from apps.accounts.models import Account
from apps.catalog.models import Category
from apps.ledger.models import Transaction, TransactionSplit
from apps.ledger.services import (
    RowMatch,
    SplitInput,
    StatementRow,
    build_import_key,
    delete_transaction,
    link_to_imported_row,
    lock_unpaid_statement,
    match_statement_rows,
    record_income_or_expense,
    record_statement_purchase,
    record_transfer,
)
from .models import BankStatementImport, ImportRule
from .statement_file import parse_statement


@dataclass(frozen=True)
class Decision:
    """O que fazer com uma linha que ainda não está registrada."""

    class Action(StrEnum):
        SKIP = "skip"
        # É o mesmo lançamento encontrado na conta: não grava outro.
        SAME = "same"
        RECORD = "record"
        TRANSFER = "transfer"

    action: Action
    # Categoria do lançamento ou a outra conta da transferência.
    target_id: UUID | None = None


class AlreadyImportedError(ValidationError):
    def __init__(self):
        super().__init__("Esta importação já foi feita. Nada foi gravado de novo.")


def _row_type(row: StatementRow) -> str:
    return Transaction.Type.INCOME if row.amount > 0 else Transaction.Type.EXPENSE


def suggest_categories(
    *, family_id: UUID, rows: Sequence[StatementRow]
) -> list[UUID | None]:
    """Categoria de cada linha: a da regra ou a da última vez que ela apareceu.

    Só sugere categorias ativas da família e do mesmo tipo (receita ou despesa).
    """
    dimensions = dict(
        Category.objects.filter(group__family_id=family_id, is_active=True).values_list(
            "id", "group__dimension"
        )
    )
    rules = [
        (rule.pattern.lower(), rule.category_id)
        for rule in ImportRule.objects.filter(family_id=family_id, is_active=True)
    ]
    history = {
        (split.transaction.description, split.transaction.type): split.category_id
        for split in TransactionSplit.objects.filter(
            transaction__family_id=family_id,
            transaction__description__in={row.description for row in rows},
        )
        .select_related("transaction")
        .order_by("transaction__competence_date", "transaction__created_at")
    }

    def suggest(row):
        tx_type = _row_type(row)
        text = row.description.lower()
        options = [category for pattern, category in rules if pattern in text]
        options.append(history.get((row.description, tx_type)))
        return next((c for c in options if dimensions.get(c) == tx_type), None)

    return [suggest(row) for row in rows]


@transaction.atomic
def import_statement(
    *,
    family_id: UUID,
    account_id: UUID,
    created_by_member_id: UUID,
    filename: str,
    rows: Sequence[StatementRow],
    decide: Callable[[int, RowMatch], Decision],
    import_id: UUID | None = None,
    keep_balance: bool = False,
    statement_month: date | None = None,
) -> BankStatementImport:
    """Grava as linhas de um extrato, todas ou nenhuma.

    `decide` recebe a posição da linha e o que foi encontrado para ela; não é chamada
    para as que já estão registradas. O `import_id` nasce com a conferência, para a
    mesma não ser gravada duas vezes. Com `keep_balance`, o saldo atual da conta não
    muda: ele já incluía estes lançamentos.

    Com `statement_month`, as linhas são da fatura de um cartão: todas entram nela, e
    pagamentos e estornos (valores positivos) nunca são gravados.
    """
    # Trava a conta para que duas importações simultâneas não se dupliquem.
    Account.objects.select_for_update().filter(id=account_id).first()
    try:
        with transaction.atomic():
            record = BankStatementImport.objects.create(
                id=import_id or uuid4(),
                family_id=family_id,
                account_id=account_id,
                source_type=BankStatementImport.SourceType.CSV,
                filename=filename[:255],
            )
    except IntegrityError as exc:
        raise AlreadyImportedError() from exc

    statement = None
    if statement_month is not None:
        statement = lock_unpaid_statement(account_id=account_id, month=statement_month)

    net = Decimal("0.00")
    skipped_count = 0
    matches = match_statement_rows(account_id=account_id, rows=rows)
    for index, (row, match) in enumerate(zip(rows, matches)):
        if match.kind == RowMatch.Kind.RECORDED:
            decision = Decision(Decision.Action.SAME)
        else:
            decision = decide(index, match)
        key = build_import_key(
            account_id=account_id,
            competence_date=row.day,
            description=row.description,
            amount=row.amount,
        )
        if decision.action == Decision.Action.SAME:
            if match.transaction_id is None:
                raise ValidationError(
                    "Os lançamentos da conta mudaram durante a conferência. Nada foi "
                    "gravado. Confira de novo."
                )
            if match.kind != RowMatch.Kind.TRANSFER:
                link_to_imported_row(match.transaction_id, key)
        if decision.action in (Decision.Action.SAME, Decision.Action.SKIP):
            skipped_count += 1
            continue

        common = {
            "family_id": family_id,
            "description": row.description or "Sem descrição",
            "competence_date": row.competence_date,
            "created_by_member_id": created_by_member_id,
            "import_id": record.id,
        }
        amount = abs(row.amount)
        if statement is not None:
            if row.amount > 0 or decision.action != Decision.Action.RECORD:
                raise ValidationError("Em uma fatura, só as compras são importadas.")
            record_statement_purchase(
                statement=statement,
                amount=amount,
                category_id=decision.target_id,
                import_key=key,
                **common,
            )
        elif decision.action == Decision.Action.TRANSFER:
            sides = (account_id, decision.target_id)
            source, target = sides if row.amount < 0 else reversed(sides)
            record_transfer(
                from_account_id=source, to_account_id=target, amount=amount, **common
            )
        else:
            record_income_or_expense(
                tx_type=_row_type(row),
                account_id=account_id,
                total_amount=amount,
                splits=[SplitInput(category_id=decision.target_id, amount=amount)],
                import_key=key,
                **common,
            )
        record.rows_count += 1
        net += row.amount

    if keep_balance:
        record.balance_adjustment = -net
        _shift_initial_balance(account_id, -net)
    record.save(update_fields=["rows_count", "balance_adjustment"])
    # Informado apenas na resposta; não é gravado.
    record.skipped_count = skipped_count
    return record


def _shift_initial_balance(account_id: UUID, amount: Decimal) -> None:
    Account.objects.filter(id=account_id).update(
        initial_balance=F("initial_balance") + amount
    )


def import_csv_statement(
    *,
    family_id: UUID,
    account_id: UUID,
    created_by_member_id: UUID,
    fallback_category_id: UUID,
    filename: str,
    csv_content: str,
) -> BankStatementImport:
    """Importa um extrato CSV sem conferência; qualquer linha inválida recusa tudo.

    Linhas já registradas e as que correspondem a uma transferência são ignoradas.
    """
    parsed = parse_statement(csv_content)
    if parsed.errors:
        line, reason = parsed.errors[0]
        raise ValidationError(f"Linha {line}: {reason}")
    suggestions = suggest_categories(family_id=family_id, rows=parsed.rows)

    def decide(index, match):
        if match.kind == RowMatch.Kind.TRANSFER:
            return Decision(Decision.Action.SAME)
        category_id = suggestions[index] or fallback_category_id
        return Decision(Decision.Action.RECORD, category_id)

    return import_statement(
        family_id=family_id,
        account_id=account_id,
        created_by_member_id=created_by_member_id,
        filename=filename,
        rows=parsed.rows,
        decide=decide,
    )


def ensure_can_undo(created) -> None:
    """Recusa desfazer uma importação com compras de uma fatura já paga."""
    if any(not tx.can_be_deleted for tx in created):
        raise ValidationError(
            "A fatura desta importação já foi paga, por isso ela não pode ser desfeita."
        )


@transaction.atomic
def undo_import(*, family_id: UUID, import_id: UUID) -> int:
    """Exclui o que a importação criou e devolve o saldo ao que era antes dela."""
    record = BankStatementImport.objects.select_for_update().get(
        id=import_id, family_id=family_id
    )
    created = Transaction.objects.filter(family_id=family_id, import_id=import_id)
    ensure_can_undo(created)
    ids = list(created.order_by("id").values_list("id", flat=True))
    for transaction_id in ids:
        delete_transaction(family_id=family_id, transaction_id=transaction_id)
    _shift_initial_balance(record.account_id, -record.balance_adjustment)
    record.delete()
    return len(ids)
