import csv
import io
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts.models import Account
from apps.ledger.models import Transaction
from apps.ledger.money import parse_amount
from apps.ledger.services import (
    SplitInput,
    build_import_key,
    find_recorded_rows,
    link_to_imported_row,
    record_income_or_expense,
)
from .models import BankStatementImport, ImportRule


def _match_category(
    *, family_id: UUID, description: str, fallback_category_id: UUID
) -> UUID:
    desc_lower = description.lower()
    rules = ImportRule.objects.filter(family_id=family_id, is_active=True)
    for rule in rules:
        if rule.pattern.lower() in desc_lower:
            return rule.category_id
    return fallback_category_id


@transaction.atomic
def import_csv_statement(
    *,
    family_id: UUID,
    account_id: UUID,
    created_by_member_id: UUID,
    fallback_category_id: UUID,
    filename: str,
    csv_content: str,
) -> BankStatementImport:
    """Importa extrato CSV (colunas: date,description,amount) aplicando regras.

    Linhas já registradas na conta são ignoradas. Linhas iguais dentro do mesmo
    arquivo são compras distintas e só entram as que ainda faltam.
    """
    # Trava a conta para que duas importações simultâneas não se dupliquem.
    Account.objects.select_for_update().filter(id=account_id).first()

    reader = csv.DictReader(io.StringIO(csv_content.strip()))
    missing = {"date", "description", "amount"} - set(reader.fieldnames or [])
    if missing:
        raise ValidationError(f"Colunas ausentes no CSV: {', '.join(sorted(missing))}.")

    rows_count = 0
    skipped_count = 0
    already_recorded: dict[str, list[UUID]] = {}

    for row in reader:
        try:
            tx_date = date.fromisoformat((row["date"] or "").strip())
            raw_amount = parse_amount(row["amount"])
        except ValidationError as exc:
            raise ValidationError(f"Linha {reader.line_num}: {exc.messages[0]}") from exc
        except ValueError as exc:
            raise ValidationError(
                f"Linha {reader.line_num}: data inválida, use AAAA-MM-DD."
            ) from exc
        description = (row["description"] or "").strip()

        if raw_amount == Decimal("0.00"):
            continue

        statement_row = {
            "account_id": account_id,
            "competence_date": tx_date,
            "description": description,
            "amount": raw_amount,
        }
        key = build_import_key(**statement_row)
        if key not in already_recorded:
            already_recorded[key] = find_recorded_rows(**statement_row)
        if already_recorded[key]:
            link_to_imported_row(already_recorded[key].pop(), key)
            skipped_count += 1
            continue

        tx_type = (
            Transaction.Type.INCOME
            if raw_amount > Decimal("0.00")
            else Transaction.Type.EXPENSE
        )
        abs_amount = abs(raw_amount)
        category_id = _match_category(
            family_id=family_id,
            description=description,
            fallback_category_id=fallback_category_id,
        )

        record_income_or_expense(
            family_id=family_id,
            tx_type=tx_type,
            account_id=account_id,
            description=description,
            total_amount=abs_amount,
            competence_date=tx_date,
            cash_date=tx_date,
            created_by_member_id=created_by_member_id,
            splits=[SplitInput(category_id=category_id, amount=abs_amount)],
            import_key=key,
        )
        rows_count += 1

    record = BankStatementImport.objects.create(
        family_id=family_id,
        account_id=account_id,
        source_type=BankStatementImport.SourceType.CSV,
        filename=filename,
        rows_count=rows_count,
    )
    # Informado apenas na resposta; não é gravado.
    record.skipped_count = skipped_count
    return record
