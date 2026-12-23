import csv
import io
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.db import transaction

from apps.ledger.models import Transaction
from apps.ledger.services import SplitInput, record_income_or_expense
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
    """Importa extrato CSV (colunas: date,description,amount) aplicando regras."""
    reader = csv.DictReader(io.StringIO(csv_content.strip()))
    rows_count = 0

    for row in reader:
        tx_date = date.fromisoformat(row["date"].strip())
        description = row["description"].strip()
        raw_amount = Decimal(row["amount"].strip())

        if raw_amount == Decimal("0.00"):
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
        )
        rows_count += 1

    return BankStatementImport.objects.create(
        family_id=family_id,
        account_id=account_id,
        source_type=BankStatementImport.SourceType.CSV,
        filename=filename,
        rows_count=rows_count,
    )
