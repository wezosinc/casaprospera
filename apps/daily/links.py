"""O que o resto do sistema lê do quadro do dia a dia: só estas duas funções.

Tirar o quadro é tirar as chamadas a elas (patrimônio e linha da vida).
"""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.db.models import Q

from .models import DailyInvestment, DailyItem


def get_balance_on(entries, day: date) -> Decimal:
    return sum((e.signed_amount for e in entries if e.date <= day), Decimal("0.00"))


def list_family_entries(family_id: UUID, active_accounts: Iterable[UUID]) -> list[list]:
    """Lançamentos do que entra no patrimônio da família, por investimento.

    Ficam fora: os itens só de uma pessoa, os investimentos que a família já
    cadastrou e o dinheiro que já está no saldo de uma conta ativa.
    """
    investments = (
        DailyInvestment.objects.filter(item__family_id=family_id, asset_id__isnull=True)
        .exclude(account_id__isnull=False, account_id__in=list(active_accounts))
        .prefetch_related("entries")
    )
    return [list(investment.entries.all()) for investment in investments]


def list_bought(user, family_id: UUID):
    """O que esta pessoa pode ver que já foi comprado, para a linha da vida."""
    return DailyItem.objects.filter(
        Q(family_id=family_id) | Q(owner=user), bought_on__isnull=False
    )
