from uuid import UUID

from ninja import Router, Schema

from apps.accounts.services import ensure_accounts_in_family
from apps.catalog.services import ensure_categories_in_family
from apps.governance.services import require_author, require_writer
from .models import ImportRule
from .services import import_csv_statement

router = Router(tags=["Integrations"])


class ImportRuleIn(Schema):
    family_id: UUID
    pattern: str
    category_id: UUID


class ImportRuleOut(Schema):
    id: UUID
    family_id: UUID
    pattern: str
    category_id: UUID
    is_active: bool


class CsvImportIn(Schema):
    family_id: UUID
    account_id: UUID
    created_by_member_id: UUID
    fallback_category_id: UUID
    filename: str
    csv_content: str


class CsvImportOut(Schema):
    id: UUID
    filename: str
    rows_count: int
    skipped_count: int


@router.post("/rules", response={201: ImportRuleOut})
def create_rule(request, payload: ImportRuleIn):
    require_writer(request.user, payload.family_id)
    ensure_categories_in_family(payload.family_id, [payload.category_id])
    rule = ImportRule.objects.create(
        family_id=payload.family_id,
        pattern=payload.pattern,
        category_id=payload.category_id,
    )
    return 201, rule


@router.post("/import/csv", response={201: CsvImportOut})
def import_csv(request, payload: CsvImportIn):
    require_author(request.user, payload.family_id, payload.created_by_member_id)
    ensure_accounts_in_family(payload.family_id, [payload.account_id])
    ensure_categories_in_family(payload.family_id, [payload.fallback_category_id])
    record = import_csv_statement(
        family_id=payload.family_id,
        account_id=payload.account_id,
        created_by_member_id=payload.created_by_member_id,
        fallback_category_id=payload.fallback_category_id,
        filename=payload.filename,
        csv_content=payload.csv_content,
    )
    return 201, record
