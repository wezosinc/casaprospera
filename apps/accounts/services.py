from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError

from .models import Account, CreditCardConfig


@dataclass(frozen=True)
class CreditCardCycle:
    closing_day: int
    due_day: int


def ensure_accounts_in_family(family_id: UUID, account_ids) -> None:
    """Valida que todas as contas informadas pertencem à família."""
    ids = set(account_ids)
    if Account.objects.filter(family_id=family_id, id__in=ids).count() != len(ids):
        raise ValidationError("Conta não encontrada nesta família.")


def get_credit_card_cycle(account_id: UUID) -> CreditCardCycle:
    """Retorna os dias de fechamento e vencimento de um cartão de crédito."""
    try:
        config = CreditCardConfig.objects.select_related("account").get(
            account_id=account_id,
            account__type=Account.AccountType.CREDIT_CARD,
        )
    except CreditCardConfig.DoesNotExist as exc:
        raise ValidationError(
            "Conta não é um cartão de crédito configurado."
        ) from exc

    return CreditCardCycle(closing_day=config.closing_day, due_day=config.due_day)
