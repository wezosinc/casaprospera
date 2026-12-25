"""O que só existe em faturas de cartão: sinais, pagamentos, parcelas e fatura."""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from apps.accounts.services import CreditCardCycle
from apps.ledger.services import StatementRow, add_months, get_statement_month
from .statement_file import plain_text

# "3/10" ou "(3/10)" no fim da descrição, ou "Parcela 3 de 10" em qualquer parte.
_INSTALLMENT = re.compile(
    r"\bparc(?:ela)?\.?\s*(\d{1,2})\s*(?:/|de)\s*(\d{1,2})\b"
    r"|(?<![\d/])\(?(\d{1,2})/(\d{1,2})\)?\s*$",
    re.IGNORECASE,
)
_PAYMENT = re.compile(r"\b(pagamentos?|pagto|pgto)\b")
_REVERSAL = re.compile(r"\b(estorno|cancelamento|devolucao|reembolso)\b")
# Textos que só um pagamento da fatura tem, seja qual for o sinal.
_CLEAR_PAYMENT = re.compile(
    r"pagamento|.*\b(pagamento|pagto|pgto) (recebido|efetuado|(d[ae] )?fatura)\b.*"
    r"|inclusao de pagamento"
)
# Proporção de linhas com o mesmo sinal para concluir que são as compras.
_CLEAR_MAJORITY = 0.8


def read_installment(text: str) -> tuple[int, int] | None:
    """Número da parcela e total de parcelas escritos no texto."""
    found = _INSTALLMENT.search(text)
    if not found:
        return None
    number, total = (int(value) for value in found.groups() if value)
    return (number, total) if 1 <= number <= total and total > 1 else None


def is_payment(row: StatementRow) -> bool:
    """Se um crédito da fatura é o pagamento da anterior, e não um estorno."""
    text = plain_text(row.description)
    return bool(_PAYMENT.search(text)) and not _REVERSAL.search(text)


def are_purchases_positive(rows: Sequence[StatementRow]) -> bool | None:
    """Se as compras são os valores positivos do arquivo; None se houver dúvida."""
    payments = {
        row.amount > 0
        for row in rows
        if _CLEAR_PAYMENT.fullmatch(plain_text(row.description))
    }
    others = [
        row.amount > 0
        for row in rows
        if not _CLEAR_PAYMENT.fullmatch(plain_text(row.description))
    ]
    share = sum(others) / len(others) if others else None
    majority = None
    if share is not None and share >= _CLEAR_MAJORITY:
        majority = True
    elif share is not None and share <= 1 - _CLEAR_MAJORITY:
        majority = False
    if not payments:
        return majority
    if len(payments) > 1:
        return None
    by_payment = not payments.pop()
    return by_payment if majority in (None, by_payment) else None


def suggest_statement_month(rows: Sequence[StatementRow], cycle: CreditCardCycle) -> date:
    """Fatura em que caem mais linhas, pelo dia de fechamento.

    Deixa de fora pagamentos e parcelas, que podem trazer datas de outros meses.
    """
    usual = [
        row
        for row in rows
        if not is_payment(row) and (read_installment(row.description) or (1, 1))[0] == 1
    ]
    months = Counter(get_statement_month(row.day, cycle) for row in usual or rows)
    return max(months, key=lambda month: (months[month], month))


def get_last_month(rows: Sequence[StatementRow], cycle: CreditCardCycle) -> date:
    """Última fatura possível, se as datas das parcelas forem as da compra."""
    return max(
        get_statement_month(
            add_months(row.day, (read_installment(row.description) or (1, 1))[0] - 1),
            cycle,
        )
        for row in rows
    )


def prepare_card_rows(
    rows: Sequence[StatementRow], *, purchases_positive: bool, closing_date: date
) -> list[StatementRow]:
    """Linhas com o sinal da conta (compra negativa) e a data usada no sistema."""
    return [
        replace(
            row,
            amount=-row.amount if purchases_positive else row.amount,
            installment=(installment := read_installment(row.description)),
            recorded_on=_installment_day(row.day, installment, closing_date),
        )
        for row in rows
    ]


def _installment_day(
    day: date, installment: tuple[int, int] | None, closing_date: date
) -> date:
    """Data da parcela, igual à das compras parceladas feitas no sistema.

    Lá, a parcela 3 fica dois meses depois da compra. O arquivo pode trazer a data da
    compra em todas as parcelas ou já a do mês: vale a mais próxima do fechamento.
    """
    if installment is None:
        return day
    options = (day, add_months(day, installment[0] - 1))
    return min(options, key=lambda option: abs(option - closing_date))
