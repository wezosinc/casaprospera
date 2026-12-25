"""Painel da família: poucos números, em palavras simples.

Só entra o que é da família: nada do que é só de uma pessoa é contado aqui.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from apps.accounts.services import list_cash_accounts
from apps.ledger.bank_check import get_last_checks
from apps.ledger.money import format_brl
from apps.ledger.services import add_months
from apps.planning.cost import get_cost_of_living
from apps.planning.reserve import get_reserve, get_reserve_progress
from apps.planning.services import get_budget_vs_actual
from apps.wealth.debts import list_debts

from .models import Dream, DreamStep

BUDGET_MONTHS = 3
CHECK_DAYS = 30


@dataclass(frozen=True)
class Indicator:
    label: str
    # Vazio quando ainda não há dados.
    value: str
    how: str
    url: str


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _get_reserve(family_id: UUID, today: date) -> str:
    goal = get_reserve(family_id)
    if goal is None:
        return ""
    covered = get_reserve_progress(goal, get_cost_of_living(family_id, today).total).covered
    if covered is None:
        return ""
    return f"{covered:.1f}".removesuffix(".0").replace(".", ",") + f" de {goal.reserve_months} meses"


def _get_debts(family_id: UUID) -> str:
    debts = list(list_debts(family_id))
    return format_brl(sum(debt.outstanding_balance for debt in debts)) if debts else ""


def _get_months_within_budget(family_id: UUID, today: date) -> str:
    this_month = today.replace(day=1)
    planned = within = 0
    for back in range(1, BUDGET_MONTHS + 1):
        items = get_budget_vs_actual(
            family_id=family_id, reference_month=add_months(this_month, -back)
        )
        if items:
            planned += 1
            within += all(item.remaining_amount >= 0 for item in items)
    return f"{within} de {_plural(planned, 'mês', 'meses')}" if planned else ""


def _get_checked_accounts(family_id: UUID, today: date) -> str:
    accounts = {account.id for account in list_cash_accounts(family_id)}
    checks = get_last_checks(family_id)
    if not accounts or not checks:
        return ""
    since = today - timedelta(days=CHECK_DAYS)
    recent = sum(1 for key, check in checks.items() if key in accounts and check.date >= since)
    return f"{recent} de {_plural(len(accounts), 'conta', 'contas')}"


def get_panel(family_id: UUID, today: date) -> list[tuple[str, list[Indicator]]]:
    dreams = Dream.objects.filter(family_id=family_id)
    has_dreams = dreams.exists()
    achieved = dreams.filter(achieved_on__isnull=False).count()
    steps = DreamStep.objects.filter(dream__family_id=family_id)
    growing = dreams.filter(area__in=[Dream.Area.CAREER, Dream.Area.GROWTH])
    done = steps.filter(done_on__year=today.year).count()
    return [
        (
            "Nosso dinheiro",
            [
                Indicator(
                    "Reserva de emergência",
                    _get_reserve(family_id, today),
                    "Valor guardado dividido pelo custo de vida de um mês.",
                    "web:app_reserve",
                ),
                Indicator(
                    "Dívidas em aberto",
                    _get_debts(family_id),
                    "Soma dos saldos cadastrados em Dívidas.",
                    "web:app_debts",
                ),
            ],
        ),
        (
            "Nossa vida",
            [
                Indicator(
                    "Sonhos a caminho",
                    str(dreams.count() - achieved) if has_dreams else "",
                    "Sonhos da família que ainda não foram realizados.",
                    "web:app_dreams",
                ),
                Indicator(
                    "Sonhos realizados",
                    str(achieved) if has_dreams else "",
                    "Sonhos da família marcados como realizados.",
                    "web:app_lifeline",
                ),
            ],
        ),
        (
            "Nossa rotina",
            [
                Indicator(
                    "Meses dentro do orçamento",
                    _get_months_within_budget(family_id, today),
                    "Dos 3 últimos meses completos, só os que tiveram orçamento.",
                    "web:app_summary",
                ),
                Indicator(
                    "Contas conferidas com o banco",
                    _get_checked_accounts(family_id, today),
                    "Contas conferidas nos últimos 30 dias, sem contar cartões.",
                    "web:app_bank_check",
                ),
            ],
        ),
        (
            "Nosso crescimento",
            [
                Indicator(
                    "Carreira e aprendizado",
                    _plural(
                        growing.filter(achieved_on__isnull=True).count(),
                        "sonho a caminho",
                        "sonhos a caminho",
                    )
                    if growing.exists()
                    else "",
                    "Sonhos da família nas áreas Carreira e Aprender e crescer.",
                    "web:app_dreams",
                ),
                Indicator(
                    "Etapas cumpridas neste ano",
                    str(done) if steps.exists() else "",
                    "Etapas dos sonhos da família marcadas como cumpridas no ano.",
                    "web:app_lifeline",
                ),
            ],
        ),
    ]
