"""Leitura do arquivo CSV de um extrato bancário."""

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError

from apps.ledger.money import parse_amount
from apps.ledger.services import StatementRow

DELIMITERS = ";,\t"
# O cabeçalho pode vir depois de linhas com o nome do banco, a agência e o período.
HEADER_SEARCH = 40

DATE_NAMES = {
    "date", "data", "data lancamento", "data do lancamento", "data mov",
    "data movimento", "data movimentacao", "data transacao", "data da transacao",
    "data compra", "data de compra", "data da compra",
}
DESCRIPTION_NAMES = {
    "description", "descricao", "historico", "lancamento", "lancamentos",
    "detalhes", "titulo", "memo", "estabelecimento",
}
AMOUNT_NAMES = {
    "amount", "valor", "quantia", "valor da transacao", "valor em r", "valor em reais",
}
CREDIT_NAMES = {"credito", "creditos", "entrada", "entradas", "valor credito"}
DEBIT_NAMES = {"debito", "debitos", "saida", "saidas", "valor debito"}
# Só em faturas: em um extrato, "date,title,amount" teria os sinais trocados.
CARD_DESCRIPTION_NAMES = DESCRIPTION_NAMES | {"title"}
INSTALLMENT_NAMES = {"parcela", "parcelas", "tipo"}
MARKER_NAMES = {"d c", "c d", "dc", "natureza", "tipo", "tipo lancamento"}

_BALANCE = re.compile(
    r"saldo(anterior|inicial|final|total|atual|parcial|disponivel|bloqueado|dodia"
    r"|emconta(corrente)?)?\d*|total(da)?fatura"
)


@dataclass(frozen=True)
class Columns:
    """Posição de cada informação na linha."""

    date: int
    description: tuple[int, ...]
    amount: int | None = None
    credit: int | None = None
    debit: int | None = None
    marker: int | None = None
    installment: int | None = None


@dataclass
class ParsedStatement:
    rows: list[StatementRow] = field(default_factory=list)
    lines: list[int] = field(default_factory=list)
    errors: list[tuple[int, str]] = field(default_factory=list)
    # Linhas de saldo ou sem valor, que não são lançamentos.
    ignored: int = 0


class UnknownColumnsError(ValidationError):
    def __init__(self):
        super().__init__(
            "Não encontrei no arquivo as colunas de data, descrição e valor."
        )


def decode_statement(content: bytes) -> str:
    """Texto do arquivo, em UTF-8 (com ou sem BOM) ou Windows-1252."""
    if b"\0" in content or content.startswith((b"PK", b"%PDF")):
        raise ValidationError(
            "Este arquivo não é um CSV. No site do banco, exporte o extrato em CSV."
        )
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def plain_text(text: str) -> str:
    """Só letras e números, sem acentos nem maiúsculas: "Valor (R$)" vira "valor"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold().replace("(r$)", " "))
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(re.findall(r"[a-z0-9]+", plain))


def _read_table(text: str, delimiter: str) -> list[tuple[int, list[str]]]:
    """Linhas não vazias, com o número de cada uma no arquivo."""
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        return [
            (reader.line_num, [" ".join(cell.splitlines()).strip() for cell in cells])
            for cells in reader
            if any(cell.strip() for cell in cells)
        ]
    except csv.Error as exc:
        raise ValidationError("Não consegui ler este arquivo como CSV.") from exc


def _find_columns(header: list[str], is_card: bool) -> Columns | None:
    names = [plain_text(cell) for cell in header]

    def first(options):
        return next((i for i, name in enumerate(names) if name in options), None)

    day = first(DATE_NAMES)
    options = CARD_DESCRIPTION_NAMES if is_card else DESCRIPTION_NAMES
    description = tuple(i for i, name in enumerate(names) if name in options)
    amount, credit, debit = map(first, (AMOUNT_NAMES, CREDIT_NAMES, DEBIT_NAMES))
    has_amount = amount is not None or (credit is not None and debit is not None)
    if day is None or not description or not has_amount:
        return None
    if amount is not None:
        columns = Columns(day, description, amount=amount, marker=first(MARKER_NAMES))
    else:
        columns = Columns(day, description, credit=credit, debit=debit)
    return replace(columns, installment=first(INSTALLMENT_NAMES)) if is_card else columns


def _read_date(raw: str) -> date:
    # Alguns bancos juntam a hora, como "01/12/2026 10:30" ou "2026-12-01T10:30".
    text = re.split(r"[ T]", raw, maxsplit=1)[0]
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y"):
        try:
            day = datetime.strptime(text, pattern).date()
        except ValueError:
            continue
        if 2000 <= day.year < 2100:
            return day
    raise ValidationError(
        f"data inválida: {raw or 'vazia'}. Use dia/mês/ano ou AAAA-MM-DD."
    )


def _read_amount(raw: str) -> Decimal:
    """Valor com sinal; aceita também "123,45 D" e "123,45 C"."""
    text = raw.upper().replace("−", "-").replace("R$", "").strip()
    is_debit = text.endswith("D")
    amount = parse_amount(text.rstrip("DC").strip())
    return -abs(amount) if is_debit else amount


def _row_amount(cell, columns: Columns) -> Decimal | None:
    """Valor da linha; None se ela não tem valor."""
    if columns.amount is not None:
        raw = cell(columns.amount)
        if not raw:
            return None
        amount = _read_amount(raw)
        if amount > 0 and plain_text(cell(columns.marker)) in {"d", "debito", "saida"}:
            return -amount
        return amount
    credit, debit = cell(columns.credit), cell(columns.debit)
    if not credit and not debit:
        return None
    return abs(_read_amount(credit or "0,00")) - abs(_read_amount(debit or "0,00"))


def _read_rows(table, columns: Columns) -> ParsedStatement:
    parsed = ParsedStatement()
    for line, cells in table:

        def cell(index, cells=cells):
            return cells[index] if index is not None and index < len(cells) else ""

        description = " ".join(filter(None, map(cell, columns.description)))
        if _BALANCE.fullmatch(plain_text(description).replace(" ", "")):
            parsed.ignored += 1
            continue
        try:
            amount = _row_amount(cell, columns)
            if amount is None and not cell(columns.date):
                parsed.ignored += 1
                continue
            day = _read_date(cell(columns.date))
            if amount is None:
                raise ValidationError("sem valor.")
        except ValidationError as exc:
            parsed.errors.append((line, exc.messages[0]))
            continue
        if amount == 0:
            parsed.ignored += 1
            continue
        number = re.search(r"(\d+)\s*(?:/|de)\s*(\d+)", cell(columns.installment))
        suffix = f" ({int(number[1])}/{int(number[2])})" if number else ""
        if suffix and re.search(rf"\b0?{number[1]}\s*(/|de)\s*0?{number[2]}\b", description):
            suffix = ""
        description = description[: 255 - len(suffix)] + suffix
        parsed.rows.append(StatementRow(day, description, amount))
        parsed.lines.append(line)
    return parsed


def parse_statement(text: str, *, is_card: bool = False) -> ParsedStatement:
    """Lê o extrato ou a fatura, encontrando sozinho o separador e as colunas."""
    for delimiter in DELIMITERS:
        table = _read_table(text, delimiter)
        for index, (_, cells) in enumerate(table[:HEADER_SEARCH]):
            columns = _find_columns(cells, is_card)
            if columns:
                return _read_rows(table[index + 1 :], columns)
    raise UnknownColumnsError()


def _guess_table(text: str) -> list[tuple[int, list[str]]]:
    """Tabela com o separador que mais forma colunas, a partir da linha mais larga."""
    tables = [_read_table(text, delimiter) for delimiter in DELIMITERS]
    table = max(tables, key=lambda t: sum(len(c) >= 3 for _, c in t[:HEADER_SEARCH]))
    width = max((len(cells) for _, cells in table), default=0)
    if width < 3:
        raise UnknownColumnsError()
    start = next(i for i, (_, cells) in enumerate(table) if len(cells) == width)
    return table[start:]


def list_columns(text: str) -> list[str]:
    """Nome e exemplo de cada coluna, para a pessoa dizer o que é cada uma."""
    table = _guess_table(text)
    header = table[0][1]
    sample = table[1][1] if len(table) > 1 else []
    return [
        name[:40] + (f" (ex.: {sample[i][:40]})" if i < len(sample) and sample[i] else "")
        for i, name in enumerate(header)
    ]


def parse_with_columns(text: str, columns: Columns) -> ParsedStatement:
    """Lê o extrato com as colunas que a pessoa indicou."""
    table = _guess_table(text)
    first = table[0][1]
    # A primeira linha é o cabeçalho, a menos que já traga uma data.
    has_header = columns.date >= len(first) or not re.match(r"\d", first[columns.date])
    return _read_rows(table[1:] if has_header else table, columns)
