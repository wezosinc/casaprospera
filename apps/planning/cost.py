"""Custo de vida: quanto a família precisa por mês, em média."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.db.models import Min, Sum

from apps.catalog.models import Category, Nature, Priority
from apps.ledger.models import Transaction, TransactionSplit
from apps.ledger.money import to_cents
from apps.ledger.services import add_months

from .annual import get_monthly_share
from .models import AnnualBillPayment

RECENT_MONTHS = 3
ZERO = Decimal("0.00")

FIXED, NEEDED, WANTED, UNMARKED = "fixed", "needed", "wanted", "unmarked"


def classify(own_need: str, category: Category | None) -> str:
    """A marca do próprio gasto vale mais que a da categoria.

    A categoria é lida como está hoje: mudar a marca dela vale também para os
    meses anteriores, sem alterar nenhum lançamento.
    """
    if own_need == Priority.SUPERFLUOUS:
        return WANTED
    if category is not None and category.default_nature == Nature.FIXED:
        return FIXED
    need = own_need or (category.default_priority if category else "")
    return {Priority.ESSENTIAL: NEEDED, Priority.SUPERFLUOUS: WANTED}.get(need, UNMARKED)


def list_full_months(family_id: UUID, today: date, limit: int = RECENT_MONTHS) -> list[date]:
    """Últimos meses completos, a partir do primeiro com despesa na família."""
    this_month = today.replace(day=1)
    first = Transaction.objects.filter(
        family_id=family_id, type=Transaction.Type.EXPENSE
    ).aggregate(first=Min("competence_date"))["first"]
    if first is None:
        return []
    months = [add_months(this_month, -back) for back in range(limit, 0, -1)]
    return [month for month in months if month >= first.replace(day=1)]


@dataclass(frozen=True)
class CostOfLiving:
    months: list[date]
    fixed: Decimal = ZERO
    needed: Decimal = ZERO
    annual: Decimal = ZERO
    wanted: Decimal = ZERO
    unmarked: Decimal = ZERO
    # Média mensal por categoria, em cada parte, da maior para a menor.
    categories: dict[str, list[tuple[str, Decimal]]] = field(default_factory=dict)

    @property
    def total(self) -> Decimal:
        return self.fixed + self.needed + self.annual


def get_cost_of_living(family_id: UUID, today: date) -> CostOfLiving:
    """Média mensal das despesas fixas e das variáveis marcadas como "preciso".

    Transferências e pagamentos de fatura não entram: no cartão contam as compras,
    e cada parcela conta no seu mês. As contas anuais entram divididas por doze, e
    por isso os lançamentos que as pagaram ficam fora da média.
    """
    months = list_full_months(family_id, today)
    if not months:
        return CostOfLiving(months=[])
    rows = (
        TransactionSplit.objects.filter(
            transaction__family_id=family_id,
            transaction__type=Transaction.Type.EXPENSE,
            transaction__competence_date__gte=months[0],
            transaction__competence_date__lt=today.replace(day=1),
        )
        .exclude(
            transaction_id__in=AnnualBillPayment.objects.filter(
                bill__family_id=family_id
            ).values("transaction_id")
        )
        .values("category_id", "own_need")
        .annotate(total=Sum("amount"))
    )
    categories = {c.id: c for c in Category.objects.filter(group__family_id=family_id)}
    sums = defaultdict(lambda: defaultdict(lambda: ZERO))
    for row in rows:
        category = categories.get(row["category_id"])
        name = category.name if category else "Categoria removida"
        sums[classify(row["own_need"], category)][name] += row["total"]
    average = {
        part: to_cents(sum(by_name.values(), ZERO) / len(months))
        for part, by_name in sums.items()
    }
    return CostOfLiving(
        months=months,
        categories={
            part: sorted(
                ((name, to_cents(total / len(months))) for name, total in by_name.items()),
                key=lambda item: (-item[1], item[0]),
            )
            for part, by_name in sums.items()
        },
        annual=get_monthly_share(family_id),
        **average,
    )
