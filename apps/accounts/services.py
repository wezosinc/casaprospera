from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet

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


def list_cash_accounts(family_id: UUID) -> QuerySet[Account]:
    """Contas ativas que guardam dinheiro: todas, menos os cartões de crédito."""
    return Account.objects.filter(family_id=family_id, is_active=True).exclude(
        type=Account.AccountType.CREDIT_CARD
    )


def list_configured_cards(family_id: UUID) -> QuerySet[Account]:
    """Cartões ativos com os dias de fechamento e vencimento já informados."""
    return Account.objects.filter(
        family_id=family_id,
        is_active=True,
        type=Account.AccountType.CREDIT_CARD,
        credit_card_config__isnull=False,
    )


def ensure_cash_accounts(family_id: UUID, account_ids) -> None:
    """Valida que as contas são da família, estão ativas e não são cartões."""
    ids = set(account_ids)
    if list_cash_accounts(family_id).filter(id__in=ids).count() != len(ids):
        raise ValidationError("Escolha uma conta ativa da família que não seja cartão.")


def parse_day(raw: str | None, label: str) -> int:
    """Converte o dia do mês informado no formulário."""
    text = (raw or "").strip()
    if not text.isdecimal() or not 1 <= int(text) <= 31:
        raise ValidationError(f"{label} deve ser um número de 1 a 31.")
    return int(text)


@transaction.atomic
def configure_credit_card(
    *, account: Account, closing_day: int, due_day: int, limit_amount: Decimal
) -> CreditCardConfig:
    """Define fechamento, vencimento e limite de um cartão ainda não configurado."""
    account = Account.objects.select_for_update().get(id=account.id)
    if account.type != Account.AccountType.CREDIT_CARD:
        raise ValidationError("Esta conta não é um cartão de crédito.")
    if CreditCardConfig.objects.filter(account=account).exists():
        raise ValidationError("Este cartão já está configurado.")
    if limit_amount < 0:
        raise ValidationError("O limite não pode ser negativo.")
    return CreditCardConfig.objects.create(
        account=account,
        closing_day=closing_day,
        due_day=due_day,
        limit_amount=limit_amount,
    )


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
