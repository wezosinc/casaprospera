import calendar
import hashlib
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_DOWN
from enum import StrEnum
from typing import Sequence
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q, QuerySet, Sum

from apps.accounts.services import CreditCardCycle, get_credit_card_cycle
from apps.catalog.services import get_category_defaults
from .money import parse_amount, to_cents
from .models import (
    CreditCardStatement,
    InstallmentPlan,
    Transaction,
    TransactionChange,
    TransactionEntry,
    TransactionSplit,
)


@dataclass(frozen=True)
class SplitInput:
    category_id: UUID
    amount: Decimal
    responsible_member_id: UUID | None = None
    nature: str | None = None
    priority: str | None = None


def _get_own_need(split: SplitInput) -> str:
    """Uma prioridade informada no próprio gasto vale mais que a da categoria."""
    is_marked = split.priority in (
        TransactionSplit.Priority.ESSENTIAL,
        TransactionSplit.Priority.SUPERFLUOUS,
    )
    return split.priority if is_marked else ""


def _validate_positive_amount(amount: Decimal, label: str = "Valor") -> None:
    if amount <= Decimal("0.00"):
        raise ValidationError(f"{label} deve ser maior que zero.")


@transaction.atomic
def record_income_or_expense(
    *,
    family_id: UUID,
    tx_type: str,
    account_id: UUID,
    description: str,
    total_amount: Decimal,
    competence_date: date,
    created_by_member_id: UUID,
    splits: Sequence[SplitInput],
    cash_date: date | None = None,
    status: str = Transaction.Status.SETTLED,
    payment_method: str = Transaction.PaymentMethod.PIX,
    import_key: str = "",
    import_id: UUID | None = None,
) -> Transaction:
    """Registra uma receita ou despesa com partidas e rateio (com herança)."""
    if tx_type not in (Transaction.Type.INCOME, Transaction.Type.EXPENSE):
        raise ValidationError("Tipo inválido para esta operação.")

    _validate_positive_amount(total_amount, "Valor total")

    if not splits:
        raise ValidationError("Informe ao menos um rateio/categoria.")

    splits_sum = sum((s.amount for s in splits), Decimal("0.00"))
    if splits_sum != total_amount:
        raise ValidationError(
            f"Soma dos rateios ({splits_sum}) difere do total ({total_amount})."
        )

    tx = Transaction.objects.create(
        family_id=family_id,
        type=tx_type,
        description=description,
        total_amount=total_amount,
        competence_date=competence_date,
        cash_date=cash_date if cash_date is not None else competence_date,
        status=status,
        payment_method=payment_method,
        import_key=import_key,
        import_id=import_id,
        created_by_member_id=created_by_member_id,
    )

    entry_amount = (
        total_amount if tx_type == Transaction.Type.INCOME else -total_amount
    )
    TransactionEntry.objects.create(
        transaction=tx,
        account_id=account_id,
        amount=entry_amount,
    )

    split_objs = []
    for s in splits:
        _validate_positive_amount(s.amount, "Valor do rateio")
        defaults = (
            get_category_defaults(s.category_id)
            if (s.nature is None or s.priority is None)
            else None
        )
        split_objs.append(
            TransactionSplit(
                transaction=tx,
                category_id=s.category_id,
                responsible_member_id=s.responsible_member_id,
                amount=s.amount,
                nature=s.nature or defaults.nature,
                priority=s.priority or defaults.priority,
                own_need=_get_own_need(s),
            )
        )
    TransactionSplit.objects.bulk_create(split_objs)

    return tx


@transaction.atomic
def record_transfer(
    *,
    family_id: UUID,
    from_account_id: UUID,
    to_account_id: UUID,
    description: str,
    amount: Decimal,
    competence_date: date,
    created_by_member_id: UUID,
    cash_date: date | None = None,
    status: str = Transaction.Status.SETTLED,
    transaction_id: UUID | None = None,
    import_id: UUID | None = None,
) -> Transaction:
    """Registra uma transferência entre contas com partidas dobradas (soma = 0)."""
    _validate_positive_amount(amount, "Valor da transferência")

    if from_account_id == to_account_id:
        raise ValidationError("Conta de origem e destino devem ser diferentes.")

    tx = Transaction.objects.create(
        id=transaction_id or uuid4(),
        family_id=family_id,
        type=Transaction.Type.TRANSFER,
        description=description,
        total_amount=amount,
        competence_date=competence_date,
        cash_date=cash_date if cash_date is not None else competence_date,
        status=status,
        payment_method=Transaction.PaymentMethod.TRANSFER,
        import_id=import_id,
        created_by_member_id=created_by_member_id,
    )

    TransactionEntry.objects.bulk_create(
        [
            TransactionEntry(
                transaction=tx,
                account_id=from_account_id,
                amount=-amount,
            ),
            TransactionEntry(
                transaction=tx,
                account_id=to_account_id,
                amount=amount,
            ),
        ]
    )

    return tx


class FormAlreadyUsedError(ValidationError):
    """O mesmo formulário foi enviado de novo, com outros dados."""

    def __init__(self):
        super().__init__(
            "Este formulário já registrou outra transferência. Se esta é uma nova, "
            "confira os dados e envie outra vez."
        )


def record_transfer_once(
    *,
    transaction_id: UUID,
    family_id: UUID,
    from_account_id: UUID,
    to_account_id: UUID,
    description: str,
    amount: Decimal,
    competence_date: date,
    created_by_member_id: UUID,
) -> bool:
    """Registra a transferência uma vez só, mesmo com clique duplo ou reenvio.

    O id nasce com o formulário: o segundo envio encontra o primeiro já gravado.
    Retorna False se ela já estava registrada.
    """
    try:
        with transaction.atomic():
            record_transfer(
                transaction_id=transaction_id,
                family_id=family_id,
                from_account_id=from_account_id,
                to_account_id=to_account_id,
                description=description,
                amount=amount,
                competence_date=competence_date,
                created_by_member_id=created_by_member_id,
            )
        return True
    except IntegrityError as exc:
        same = Transaction.objects.filter(
            id=transaction_id,
            family_id=family_id,
            type=Transaction.Type.TRANSFER,
            description=description,
            competence_date=competence_date,
        ).first()
        sent = {(from_account_id, -amount), (to_account_id, amount)}
        if same is None or sent != set(same.entries.values_list("account_id", "amount")):
            raise FormAlreadyUsedError() from exc
        return False


def get_settled_entries_sum(account_id: UUID) -> Decimal:
    """Retorna a soma das partidas liquidadas de uma conta."""
    agg = TransactionEntry.objects.filter(
        account_id=account_id,
        transaction__status=Transaction.Status.SETTLED,
    ).aggregate(total=Sum("amount"))
    return to_cents(agg["total"])


def get_unsettled_entries_sum(account_id: UUID) -> Decimal:
    """Retorna a soma das partidas já assumidas e ainda não liquidadas de uma conta."""
    agg = TransactionEntry.objects.filter(
        account_id=account_id,
        transaction__status__in=[
            Transaction.Status.PENDING,
            Transaction.Status.OVERDUE,
        ],
    ).aggregate(total=Sum("amount"))
    return to_cents(agg["total"])


def build_import_key(
    *, account_id: UUID, competence_date: date, description: str, amount: Decimal
) -> str:
    """Identidade de uma linha de extrato (valor com sinal)."""
    text = f"{account_id}|{competence_date.isoformat()}|{amount:.2f}|{description}"
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class StatementRow:
    """Linha de um extrato; valor positivo entra na conta e negativo sai."""

    day: date
    description: str
    amount: Decimal
    # Só em faturas: a data no sistema, se for outra, e a parcela (número, total).
    recorded_on: date | None = None
    installment: tuple[int, int] | None = None

    @property
    def competence_date(self) -> date:
        return self.recorded_on or self.day


@dataclass(frozen=True)
class RowMatch:
    """O que já existe no sistema para uma linha do extrato."""

    class Kind(StrEnum):
        NEW = "new"
        RECORDED = "recorded"
        TRANSFER = "transfer"
        SIMILAR = "similar"

    kind: Kind = Kind.NEW
    transaction_id: UUID | None = None


# O banco pode registrar um lançamento alguns dias depois da data informada à mão.
MATCH_DAYS = 3
# O dia de uma parcela varia mais, mas o número dela já evita trocar uma por outra.
INSTALLMENT_MATCH_DAYS = 31
_INSTALLMENT_SUFFIX = re.compile(r"\((\d+)/(\d+)\)$")


def _get_installment(tx: Transaction) -> tuple[int, int] | None:
    """Número e total de uma parcela; None se a descrição não diz mais o número."""
    if not tx.is_installment:
        return None
    found = _INSTALLMENT_SUFFIX.search(tx.description)
    return (int(found[1]), int(found[2])) if found else None


def _find_installment(row: StatementRow, options, used) -> Transaction | None:
    """Parcela já registrada que corresponde à linha, mesmo com centavos diferentes."""
    if row.installment is None or row.amount > 0:
        return None
    # O banco pode pôr os centavos que sobram da divisão em outra parcela.
    tolerance = Decimal("0.01") * row.installment[1]

    def distance(tx):
        return abs(tx.competence_date - row.competence_date)

    same = [
        tx
        for tx in options
        if tx.id not in used
        and _get_installment(tx) == row.installment
        and abs(tx.total_amount + row.amount) <= tolerance
        and distance(tx) <= timedelta(days=INSTALLMENT_MATCH_DAYS)
    ]
    return min(same, key=distance, default=None)


def match_statement_rows(
    *, account_id: UUID, rows: Sequence[StatementRow]
) -> list[RowMatch]:
    """Procura cada linha do extrato entre os lançamentos da conta.

    RECORDED é certeza: a linha já foi importada (mesmo que editada depois) ou há um
    lançamento idêntico. TRANSFER e SIMILAR têm o mesmo valor em data próxima. Cada
    lançamento corresponde a uma só linha: compras iguais no mesmo dia são distintas.
    """
    if not rows:
        return []
    keys = [
        build_import_key(
            account_id=account_id,
            competence_date=row.day,
            description=row.description,
            amount=row.amount,
        )
        for row in rows
    ]
    by_key = defaultdict(list)
    for tx_id, key in Transaction.objects.filter(import_key__in=set(keys)).values_list(
        "id", "import_key"
    ):
        by_key[key].append(tx_id)

    margin = timedelta(days=MATCH_DAYS)
    has_installments = any(row.installment for row in rows)
    reach = timedelta(days=INSTALLMENT_MATCH_DAYS) if has_installments else margin
    days = [row.competence_date for row in rows]
    identical = defaultdict(list)
    near = defaultdict(list)
    installments = []
    entries = TransactionEntry.objects.filter(
        account_id=account_id,
        transaction__competence_date__range=(min(days) - reach, max(days) + reach),
    ).select_related("transaction__installment_plan")
    for entry in entries.order_by("transaction__created_at", "id"):
        tx = entry.transaction
        is_transfer = tx.type == Transaction.Type.TRANSFER
        # Transferência não guarda a linha: ela pode aparecer no extrato das duas contas.
        if is_transfer or not tx.import_key:
            near[is_transfer, entry.amount].append(tx)
            if not is_transfer:
                identical[tx.competence_date, tx.description, entry.amount].append(tx.id)
                if tx.is_installment:
                    installments.append(tx)

    matches = [RowMatch()] * len(rows)
    used = set()
    for index, (row, key) in enumerate(zip(rows, keys)):
        same = identical[row.competence_date, row.description, row.amount]
        found = by_key[key] or same
        if found:
            matches[index] = RowMatch(RowMatch.Kind.RECORDED, found.pop())
            used.add(matches[index].transaction_id)

    for index, row in enumerate(rows):
        if matches[index].kind != RowMatch.Kind.NEW:
            continue
        installment = _find_installment(row, installments, used)
        if installment:
            matches[index] = RowMatch(RowMatch.Kind.SIMILAR, installment.id)
            used.add(installment.id)

    for is_transfer, kind in (
        (True, RowMatch.Kind.TRANSFER),
        (False, RowMatch.Kind.SIMILAR),
    ):
        for index, row in enumerate(rows):
            if matches[index].kind != RowMatch.Kind.NEW:
                continue
            day = row.competence_date
            options = [
                tx
                for tx in near[is_transfer, row.amount]
                if tx.id not in used
                and abs(tx.competence_date - day) <= margin
                # Outra parcela da mesma compra não é a mesma linha.
                and _get_installment(tx) in (None, row.installment or _get_installment(tx))
            ]
            if options:
                closest = min(options, key=lambda tx: abs(tx.competence_date - day))
                matches[index] = RowMatch(kind, closest.id)
                used.add(closest.id)
    return matches


def link_to_imported_row(transaction_id: UUID, import_key: str) -> None:
    """Marca que um lançamento já existente corresponde a uma linha de extrato."""
    Transaction.objects.filter(id=transaction_id, import_key="").update(
        import_key=import_key
    )


PAID_STATEMENT_MESSAGE = (
    "Este lançamento faz parte de uma fatura paga e não pode ser excluído."
)


class EditConflictError(ValidationError):
    """O lançamento mudou depois que a pessoa abriu o formulário."""

    def __init__(self):
        super().__init__(
            "Este lançamento mudou depois que você abriu a página. Nada foi salvo. "
            "Confira os valores atuais e edite de novo."
        )


def _lock_transaction(family_id: UUID, transaction_id: UUID) -> Transaction:
    """Trava o lançamento e, antes dele, a fatura: a mesma ordem do pagamento."""
    family_transactions = Transaction.objects.filter(family_id=family_id)
    statement_id = family_transactions.values_list("statement_id", flat=True).get(
        id=transaction_id
    )
    if statement_id is not None:
        CreditCardStatement.objects.select_for_update().get(id=statement_id)
    tx = family_transactions.select_for_update().get(id=transaction_id)
    if tx.statement_id != statement_id:
        # Mudou de fatura entre a leitura e a trava.
        raise EditConflictError()
    return tx


@transaction.atomic
def delete_transaction(*, family_id: UUID, transaction_id: UUID) -> None:
    """Exclui um lançamento, exceto os que já fazem parte de uma fatura paga."""
    tx = _lock_transaction(family_id, transaction_id)
    if not tx.can_be_deleted:
        raise ValidationError(PAID_STATEMENT_MESSAGE)
    tx.delete()


def get_editable_values(tx: Transaction) -> dict:
    """Valores atuais dos campos que podem ser editados neste lançamento."""
    values = {
        "tx_type": tx.type,
        "description": tx.description,
        "competence_date": tx.competence_date,
        "amount": tx.total_amount,
    }
    fields = tx.editable_fields
    if "account_id" in fields:
        values["account_id"] = tx.entries.get().account_id
    if "category_id" in fields:
        values["category_id"] = tx.splits.get().category_id
    if "own_need" in fields:
        values["own_need"] = tx.splits.get().own_need
    return {name: value for name, value in values.items() if name in fields}


@transaction.atomic
def update_transaction(
    *,
    family_id: UUID,
    transaction_id: UUID,
    version: int,
    member_id: UUID,
    values: dict,
) -> bool:
    """Edita um lançamento e guarda o que mudou. Retorna False se nada mudou.

    `values` usa os nomes de `Transaction.editable_fields`. A `version` é a que a
    pessoa viu: se o lançamento mudou desde então, nada é salvo.
    """
    tx = _lock_transaction(family_id, transaction_id)
    if tx.version != version:
        raise EditConflictError()
    current = get_editable_values(tx)
    if not values.keys() <= current.keys():
        raise ValidationError("Este campo não pode ser alterado neste lançamento.")
    changed = {name: new for name, new in values.items() if new != current[name]}
    if not changed:
        return False

    if "amount" in changed:
        _validate_positive_amount(changed["amount"])
    if changed.get("tx_type", tx.type) not in (
        Transaction.Type.INCOME,
        Transaction.Type.EXPENSE,
        tx.type,
    ):
        raise ValidationError("Tipo inválido para esta operação.")

    tx.description = changed.get("description", tx.description)
    tx.type = changed.get("tx_type", tx.type)
    tx.total_amount = changed.get("amount", tx.total_amount)
    if "competence_date" in changed:
        _change_date(tx, changed["competence_date"])
    tx.version += 1
    tx.save()

    if changed.keys() & {"tx_type", "amount", "account_id"}:
        entry = tx.entries.get()
        income = tx.type == Transaction.Type.INCOME
        entry.amount = tx.total_amount if income else -tx.total_amount
        entry.account_id = changed.get("account_id", entry.account_id)
        entry.save(update_fields=["amount", "account_id"])
    if changed.keys() & {"category_id", "amount", "own_need"}:
        split = tx.splits.get()
        split.own_need = changed.get("own_need", split.own_need)
        split.amount = tx.total_amount
        if "category_id" in changed:
            defaults = get_category_defaults(changed["category_id"])
            split.category_id = changed["category_id"]
            split.nature = defaults.nature
            split.priority = defaults.priority
        split.save()
    if "amount" in changed and tx.installment_plan is not None:
        tx.installment_plan.total_amount = tx.total_amount
        tx.installment_plan.save(update_fields=["total_amount"])

    TransactionChange.objects.create(
        transaction=tx,
        member_id=member_id,
        items=[
            {"field": name, "old": str(current[name]), "new": str(new)}
            for name, new in changed.items()
        ],
    )
    return True


def _change_date(tx: Transaction, day: date) -> None:
    """Muda a data e o que depende dela: o caixa ou a fatura da compra."""
    if tx.cash_date == tx.competence_date:
        tx.cash_date = day
    tx.competence_date = day
    # A compra importada fica na fatura do arquivo, que é a que o banco cobrou.
    if tx.statement_id is None or tx.import_id is not None:
        return
    statement = get_or_create_statement_for_date(
        account_id=tx.statement.account_id, purchase_date=day
    )
    if statement.id != tx.statement_id:
        _reopen_if_paid(statement)
        tx.statement = statement


def _plain(text: str) -> str:
    """Texto sem acentos nem diferença de maiúsculas, para comparar na busca."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _as_amount(text: str) -> Decimal | None:
    try:
        return parse_amount(text)
    except ValidationError:
        return None


def search_transactions(
    *,
    family_id: UUID,
    text: str = "",
    tx_type: str = "",
    is_open: bool | None = None,
    account_id: UUID | str = "",
    category_id: UUID | str = "",
    start: date | None = None,
    end: date | None = None,
) -> QuerySet[Transaction]:
    """Lançamentos da família que atendem a todos os filtros informados.

    O texto é procurado na descrição, sem exigir acentos, ou no valor exato.
    """
    found = Transaction.objects.filter(family_id=family_id)
    if tx_type:
        found = found.filter(type=tx_type)
    if is_open is not None:
        settled = Q(status=Transaction.Status.SETTLED)
        found = found.filter(~settled if is_open else settled)
    if account_id:
        entries = TransactionEntry.objects.filter(account_id=account_id)
        found = found.filter(id__in=entries.values("transaction_id"))
    if category_id:
        splits = TransactionSplit.objects.filter(category_id=category_id)
        found = found.filter(id__in=splits.values("transaction_id"))
    if start:
        found = found.filter(competence_date__gte=start)
    if end:
        found = found.filter(competence_date__lte=end)
    if text:
        # A comparação sem acentos é feita aqui para valer igual nos dois bancos.
        wanted = _plain(text)
        descriptions = found.order_by().values_list("description", flat=True).distinct()
        matches = Q(description__in=[d for d in descriptions if wanted in _plain(d)])
        amount = _as_amount(text)
        if amount is not None:
            matches |= Q(total_amount=amount)
        found = found.filter(matches)
    return found


def sum_by_type(transactions: QuerySet[Transaction], tx_type: str) -> Decimal:
    """Soma, em centavos exatos, os lançamentos de um tipo."""
    return to_cents(
        transactions.filter(type=tx_type).aggregate(total=Sum("total_amount"))["total"]
    )


def add_months(base_date: date, months: int) -> date:
    month = base_date.month - 1 + months
    year = base_date.year + month // 12
    month = month % 12 + 1
    day = min(base_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _clamp_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def get_statement_month(day: date, cycle: CreditCardCycle) -> date:
    """Primeiro dia do mês da fatura em que cai uma compra feita neste dia."""
    month = day.replace(day=1)
    return month if day.day <= cycle.closing_day else add_months(month, 1)


def get_statement_dates(month: date, cycle: CreditCardCycle) -> tuple[date, date]:
    """Fechamento e vencimento da fatura de um mês."""
    due_month = month if cycle.due_day > cycle.closing_day else add_months(month, 1)
    return (
        _clamp_day(month.year, month.month, cycle.closing_day),
        _clamp_day(due_month.year, due_month.month, cycle.due_day),
    )


def _get_or_create_statement(account_id: UUID, month: date) -> CreditCardStatement:
    closing_date, due_date = get_statement_dates(month, get_credit_card_cycle(account_id))
    statement, _ = CreditCardStatement.objects.get_or_create(
        account_id=account_id,
        reference_month=month,
        defaults={
            "closing_date": closing_date,
            "due_date": due_date,
            "status": CreditCardStatement.Status.OPEN,
        },
    )
    return statement


def get_or_create_statement_for_date(
    *, account_id: UUID, purchase_date: date
) -> CreditCardStatement:
    """Obtém ou cria a fatura correspondente à data da compra."""
    cycle = get_credit_card_cycle(account_id)
    return _get_or_create_statement(account_id, get_statement_month(purchase_date, cycle))


class StatementPaidError(ValidationError):
    def __init__(self, month: date):
        super().__init__(
            f"A fatura {month:%m/%Y} já está paga no sistema e não recebe importação. "
            "Confira se o mês é este. Se faltou uma compra, registre-a em Lançamentos."
        )


def lock_unpaid_statement(*, account_id: UUID, month: date) -> CreditCardStatement:
    """Obtém ou cria a fatura do mês e a trava; recusa uma que já foi paga."""
    statement = CreditCardStatement.objects.select_for_update().get(
        id=_get_or_create_statement(account_id, month).id
    )
    if statement.status == CreditCardStatement.Status.PAID:
        raise StatementPaidError(month)
    return statement


def get_statement_total(*, account_id: UUID, month: date) -> Decimal:
    """Soma das compras de uma fatura, pagas ou não; zero se ela não existe."""
    purchases = Transaction.objects.filter(
        statement__account_id=account_id, statement__reference_month=month
    ).exclude(type=Transaction.Type.TRANSFER)
    return to_cents(purchases.aggregate(total=Sum("total_amount"))["total"])


@transaction.atomic
def record_statement_purchase(
    *,
    family_id: UUID,
    statement: CreditCardStatement,
    description: str,
    amount: Decimal,
    competence_date: date,
    category_id: UUID,
    created_by_member_id: UUID,
    import_key: str,
    import_id: UUID,
) -> Transaction:
    """Registra uma compra na fatura indicada, mesmo que a data leve a outra."""
    tx = record_income_or_expense(
        family_id=family_id,
        tx_type=Transaction.Type.EXPENSE,
        account_id=statement.account_id,
        description=description,
        total_amount=amount,
        competence_date=competence_date,
        created_by_member_id=created_by_member_id,
        splits=[SplitInput(category_id=category_id, amount=amount)],
        status=Transaction.Status.PENDING,
        payment_method=Transaction.PaymentMethod.CREDIT,
        import_key=import_key,
        import_id=import_id,
    )
    tx.statement = statement
    tx.cash_date = None
    tx.save(update_fields=["statement", "cash_date"])
    return tx


def _reopen_if_paid(statement: CreditCardStatement) -> None:
    """Reabre para pagamento uma fatura paga que recebeu uma compra esquecida."""
    # A trava evita que um pagamento simultâneo deixe a nova compra de fora.
    locked = CreditCardStatement.objects.select_for_update().get(id=statement.id)
    if locked.status == CreditCardStatement.Status.PAID:
        locked.status = CreditCardStatement.Status.CLOSED
        locked.save(update_fields=["status"])


@transaction.atomic
def record_credit_card_installment_purchase(
    *,
    family_id: UUID,
    card_account_id: UUID,
    description: str,
    total_amount: Decimal,
    total_installments: int,
    purchase_date: date,
    created_by_member_id: UUID,
    splits: Sequence[SplitInput],
) -> InstallmentPlan:
    """Registra compra parcelada no cartão, alocando cada parcela na sua fatura."""
    _validate_positive_amount(total_amount, "Valor total")
    if total_installments < 1:
        raise ValidationError("Número de parcelas deve ser pelo menos 1.")
    if not splits:
        raise ValidationError("Informe ao menos um rateio/categoria.")

    splits_sum = sum((s.amount for s in splits), Decimal("0.00"))
    if splits_sum != total_amount:
        raise ValidationError(
            f"Soma dos rateios ({splits_sum}) difere do total ({total_amount})."
        )

    plan = InstallmentPlan.objects.create(
        family_id=family_id,
        description=description,
        total_installments=total_installments,
        total_amount=total_amount,
    )

    base_installment = (total_amount / total_installments).quantize(
        Decimal("0.01"), rounding=ROUND_DOWN
    )
    if base_installment <= Decimal("0.00"):
        raise ValidationError("O valor é baixo demais para esse número de parcelas.")
    remainder = total_amount - (base_installment * total_installments)

    for idx in range(total_installments):
        inst_amount = base_installment + (remainder if idx == 0 else Decimal("0.00"))
        inst_date = add_months(purchase_date, idx)
        statement = get_or_create_statement_for_date(
            account_id=card_account_id,
            purchase_date=inst_date,
        )
        _reopen_if_paid(statement)

        tx = Transaction.objects.create(
            family_id=family_id,
            type=Transaction.Type.EXPENSE,
            description=f"{description} ({idx + 1}/{total_installments})",
            total_amount=inst_amount,
            competence_date=inst_date,
            cash_date=None,
            status=Transaction.Status.PENDING,
            payment_method=Transaction.PaymentMethod.CREDIT,
            installment_plan=plan,
            statement=statement,
            created_by_member_id=created_by_member_id,
        )

        TransactionEntry.objects.create(
            transaction=tx,
            account_id=card_account_id,
            amount=-inst_amount,
        )

        # Rateia proporcionalmente na parcela (simplificado: 1ª categoria absorve eventual centavo)
        ratio = inst_amount / total_amount
        allocated = Decimal("0.00")
        split_objs = []
        for s_idx, s in enumerate(splits):
            defaults = (
                get_category_defaults(s.category_id)
                if (s.nature is None or s.priority is None)
                else None
            )
            if s_idx == len(splits) - 1:
                s_amount = inst_amount - allocated
            else:
                s_amount = (s.amount * ratio).quantize(
                    Decimal("0.01"), rounding=ROUND_DOWN
                )
                allocated += s_amount

            split_objs.append(
                TransactionSplit(
                    transaction=tx,
                    category_id=s.category_id,
                    responsible_member_id=s.responsible_member_id,
                    amount=s_amount,
                    nature=s.nature or defaults.nature,
                    priority=s.priority or defaults.priority,
                    own_need=_get_own_need(s),
                )
            )
        TransactionSplit.objects.bulk_create(split_objs)

    return plan


def list_open_statements(account_ids) -> list[CreditCardStatement]:
    """Faturas com valor em aberto (`open_amount`), da que vence antes à última."""
    return list(
        CreditCardStatement.objects.filter(account_id__in=account_ids)
        .annotate(
            open_amount=Sum(
                "transactions__total_amount",
                filter=~Q(transactions__status=Transaction.Status.SETTLED),
            )
        )
        .filter(open_amount__gt=0)
        .order_by("due_date", "id")
    )


@transaction.atomic
def pay_credit_card_statement(
    *,
    family_id: UUID,
    statement_id: UUID,
    from_account_id: UUID,
    payment_date: date,
    created_by_member_id: UUID,
) -> Transaction:
    """Paga o valor em aberto da fatura via transferência (sem duplicar despesa)."""
    statement = CreditCardStatement.objects.select_for_update().get(id=statement_id)
    unpaid = statement.transactions.exclude(status=Transaction.Status.SETTLED)
    total = to_cents(unpaid.aggregate(total=Sum("total_amount"))["total"])
    if total <= Decimal("0.00"):
        if statement.status == CreditCardStatement.Status.PAID:
            raise ValidationError("Esta fatura já foi paga.")
        raise ValidationError("Fatura sem valor a pagar.")

    transfer_tx = record_transfer(
        family_id=family_id,
        from_account_id=from_account_id,
        to_account_id=statement.account_id,
        description=f"Pagamento fatura {statement.reference_month:%Y-%m}",
        amount=total,
        competence_date=payment_date,
        cash_date=payment_date,
        created_by_member_id=created_by_member_id,
    )
    transfer_tx.statement = statement
    transfer_tx.save(update_fields=["statement"])

    statement.status = CreditCardStatement.Status.PAID
    statement.save(update_fields=["status"])
    unpaid.update(
        status=Transaction.Status.SETTLED,
        cash_date=payment_date,
        version=F("version") + 1,
    )

    return transfer_tx
