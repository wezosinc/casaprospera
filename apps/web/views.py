from datetime import date
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import render

from apps.accounts.models import Account
from apps.governance.models import Family
from apps.ledger.models import Transaction
from apps.ledger.services import get_settled_entries_sum
from apps.planning.services import get_budget_vs_actual
from apps.wealth.models import FinancialGoal
from apps.wealth.services import get_net_worth_summary


def suite_hub(request):
    """Entry Hub público de roteamento por perfil."""
    return render(request, "web/suite.html")


@login_required(login_url="/admin/login/")
def dashboard(request):
    """Dashboard principal com as 6 visões gerenciais do weFinanceiro."""
    families = Family.objects.filter(members__user=request.user).distinct()
    selected_family = families.first()

    context = {
        "families": families,
        "family": selected_family,
        "today": date.today(),
    }

    if selected_family:
        today = date.today()
        month_start = date(today.year, today.month, 1)

        # 1. Visão de Caixa
        accounts_data = []
        cash_total = Decimal("0.00")
        for acc in Account.objects.filter(family_id=selected_family.id, is_active=True):
            bal = acc.initial_balance + get_settled_entries_sum(acc.id)
            cash_total += bal
            accounts_data.append({"name": acc.name, "type": acc.get_type_display(), "balance": bal})

        # 2. Visão de Fluxo Financeiro (mês atual)
        month_qs = Transaction.objects.filter(
            family_id=selected_family.id,
            status=Transaction.Status.SETTLED,
            cash_date__gte=month_start,
            cash_date__lte=today,
        )
        income = month_qs.filter(type=Transaction.Type.INCOME).aggregate(
            total=Sum("total_amount")
        )["total"] or Decimal("0.00")
        expense = month_qs.filter(type=Transaction.Type.EXPENSE).aggregate(
            total=Sum("total_amount")
        )["total"] or Decimal("0.00")

        # 3. Visão de Compromissos
        pending_total = Transaction.objects.filter(
            family_id=selected_family.id,
            type=Transaction.Type.EXPENSE,
            status__in=[Transaction.Status.PENDING, Transaction.Status.PLANNED],
        ).aggregate(total=Sum("total_amount"))["total"] or Decimal("0.00")

        # 4. Visão Orçamentária
        budgets = get_budget_vs_actual(
            family_id=selected_family.id,
            reference_month=month_start,
        )

        # 5. Visão Patrimonial
        net_worth = get_net_worth_summary(family_id=selected_family.id)

        # 6. Visão Estratégica (Metas)
        goals = FinancialGoal.objects.filter(family_id=selected_family.id)

        context.update(
            {
                "accounts_data": accounts_data,
                "cash_total": cash_total,
                "month_income": income,
                "month_expense": expense,
                "month_net": income - expense,
                "pending_total": pending_total,
                "budgets": budgets,
                "net_worth": net_worth,
                "goals": goals,
            }
        )

    return render(request, "web/dashboard.html", context)
