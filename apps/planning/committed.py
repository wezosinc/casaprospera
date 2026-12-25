"""Renda comprometida: quanto dos próximos meses já tem destino."""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth

from apps.ledger.models import Transaction
from apps.ledger.money import to_cents
from apps.ledger.services import add_months
from apps.wealth.debts import list_debts, list_installments
from apps.wealth.models import Liability

from .summary import get_past_average

ZERO = Decimal("0.00")
MONTHS = 6


@dataclass(frozen=True)
class CommittedMonth:
    month: date
    card: Decimal
    debts: Decimal
    others: Decimal
    # Previsão digitada em Aniversários e presentes, ainda sem lançamento.
    gifts: Decimal
    income: Decimal

    @property
    def total(self) -> Decimal:
        return self.card + self.debts + self.others + self.gifts

    @property
    def percent(self) -> int | None:
        if not self.income:
            return None
        share = self.total * 100 / self.income
        return int(share.to_integral_value(rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class CommittedIncome:
    # Média dos últimos meses completos; zero quando não há receita para comparar.
    income: Decimal
    income_months: int
    months: list[CommittedMonth]
    # Dívidas sem parcela informada: não dá para somar.
    without_installment: list[str]


def get_committed_income(
    family_id: UUID, today: date, *, gifts: dict[date, Decimal] | None = None
) -> CommittedIncome:
    """Parcelas do cartão, parcelas de dívidas e outras despesas futuras já lançadas.

    Vale a data de cada parcela, como no orçamento. Dívida cujas parcelas já estão
    nas faturas ou em Lançamentos não é somada de novo. `gifts` é o previsto para
    presentes em cada mês, do ponto de vista de quem abre a página.
    """
    months = [add_months(today.replace(day=1), ahead) for ahead in range(1, MONTHS + 1)]
    average, income_months = get_past_average(family_id, today)
    income = average.income if average else ZERO
    rows = (
        Transaction.objects.filter(
            family_id=family_id,
            type=Transaction.Type.EXPENSE,
            competence_date__gte=months[0],
            competence_date__lt=add_months(months[-1], 1),
        )
        .exclude(status=Transaction.Status.SETTLED)
        .annotate(month=TruncMonth("competence_date"))
        .values("month")
        .annotate(
            total=Sum("total_amount"),
            card=Sum("total_amount", filter=Q(installment_plan__total_installments__gt=1)),
        )
        .order_by()
    )
    posted = {row["month"]: (to_cents(row["card"]), to_cents(row["total"])) for row in rows}
    debts = list(list_debts(family_id).filter(tracking=Liability.Tracking.NONE))
    installments = [list_installments(debt, today, months[-1]) for debt in debts]
    result = []
    for month in months:
        card, total = posted.get(month, (ZERO, ZERO))
        owed = sum((by_month.get(month, ZERO) for by_month in installments), ZERO)
        planned = (gifts or {}).get(month, ZERO)
        result.append(CommittedMonth(month, card, owed, total - card, planned, income))
    return CommittedIncome(
        income=income,
        income_months=income_months,
        months=result,
        without_installment=[debt.name for debt in debts if not debt.installment_amount],
    )
