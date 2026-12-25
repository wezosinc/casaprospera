"""Páginas dos quatro pilares: planejar, controlar, analisar e investir."""

from functools import partial, wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from apps.catalog.models import Category, CategoryGroup
from apps.governance.services import (
    can_write,
    get_current_family,
    require_member,
    require_writer,
)
from apps.ledger.money import format_amount, format_brl
from apps.planning.annual import (
    get_next_due,
    get_plan,
    list_payment_options,
    pay_bill,
    save_bill,
)
from apps.planning.cost import FIXED, NEEDED, UNMARKED, WANTED, get_cost_of_living
from apps.planning.models import AnnualBill
from apps.planning.reserve import get_reserve, get_reserve_progress, save_reserve
from apps.wealth.models import FinancialGoal

from .pillar_forms import AnnualBillForm, AnnualPaymentForm, ReserveForm
from .views import (
    STALE_FORM,
    _build_form,
    _celebrate,
    _is_stale_form,
    _removal_view,
    _save_form,
)


def family_page(view):
    """Abre a página na família atual; quem não tem família vai criar a sua."""

    @wraps(view)
    @login_required(login_url="/app/login/")
    def wrapper(request, *args, **kwargs):
        family = get_current_family(request.user)
        if not family:
            return redirect("web:app_family")
        member = require_member(request.user, family.id)
        return view(request, family, member, *args, **kwargs)

    return wrapper


@family_page
def cost_of_living_view(request, family, member):
    """Quanto a casa precisa por mês, e o que fica fora dessa conta."""
    cost = get_cost_of_living(family.id, timezone.localdate())
    parts = [
        {"label": label, "rows": cost.categories[part]}
        for part, label in (
            (FIXED, "Contas fixas"),
            (NEEDED, "Variáveis: preciso"),
            (WANTED, "Quero"),
            (UNMARKED, "Ainda não marcado"),
        )
        if part in cost.categories
    ]
    return render(
        request,
        "web/custo_de_vida.html",
        {
            "family": family,
            "can_write": can_write(member),
            "cost": cost,
            "parts": parts,
        },
    )


def _expense_categories(family, keep=None):
    """Categorias de despesa ativas, e a que o item já usa, mesmo removida."""
    return (
        Category.objects.filter(
            Q(is_active=True) | Q(id=keep),
            group__family_id=family.id,
            group__dimension=CategoryGroup.Dimension.EXPENSE,
        )
        .select_related("group")
        .order_by("group__name", "name")
    )


def _submit(request, family, form, save, *, stale) -> str | None:
    """Salva o formulário enviado. Retorna None se deu certo, ou o erro."""
    if stale:
        return STALE_FORM
    require_writer(request.user, family.id)
    if form.is_bound and _save_form(request, form, save):
        return None
    return form.summary


@family_page
def reserve_view(request, family, member):
    """Reserva de emergência, em meses de custo de vida."""
    cost = get_cost_of_living(family.id, timezone.localdate())
    goal = get_reserve(family.id)

    def save(data):
        saved = save_reserve(family_id=family.id, monthly_cost=cost.total, **data)
        return f"Reserva salva.{_celebrate(saved)}"

    options = {"goals": []}
    if goal:
        options["initial"] = {
            "months": goal.reserve_months,
            "current_amount": format_amount(goal.current_amount),
        }
    else:
        options["goals"] = FinancialGoal.objects.filter(family_id=family.id).order_by("name")
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(request, ReserveForm, "save_reserve", stale=stale, **options)
    error = None
    if request.method == "POST":
        error = _submit(request, family, form, save, stale=stale)
        if error is None:
            return redirect("web:app_reserve")
    return render(
        request,
        "web/reserva.html",
        {
            "family": family,
            "can_write": can_write(member),
            "cost": cost,
            "progress": get_reserve_progress(goal, cost.total) if goal else None,
            "form": form,
            "error": error,
        },
    )


def _save_annual_bill(family, bill, data) -> str:
    today = timezone.localdate()
    is_new = bill is None
    bill = bill or AnnualBill(family_id=family.id)
    month = data["month"]
    # Mudar outros dados não tira do lugar uma conta que ainda está atrasada.
    if is_new or month != bill.next_due.month:
        bill.next_due = get_next_due(month, today)
    bill.name = data["name"]
    bill.amount = data["amount"]
    bill.saved_amount = data["saved_amount"]
    bill.category_id = data["category_id"]
    save_bill(bill)
    return f"Conta anual '{bill.name}' {'adicionada' if is_new else 'alterada'}."


@family_page
def annual_bills_view(request, family, member):
    """Contas anuais e quanto separar por mês para cada uma."""
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        AnnualBillForm,
        "create_bill",
        stale=stale,
        categories=_expense_categories(family),
    )
    error = None
    if request.method == "POST":
        error = _submit(
            request, family, form, partial(_save_annual_bill, family, None), stale=stale
        )
        if error is None:
            return redirect("web:app_annual_bills")
    bills = AnnualBill.objects.filter(family_id=family.id).order_by("next_due", "name", "id")
    plans = [get_plan(bill, today) for bill in bills]
    return render(
        request,
        "web/contas_anuais.html",
        {
            "family": family,
            "can_write": can_write(member),
            "plans": plans,
            "monthly_total": sum(plan.monthly_amount for plan in plans),
            "year_total": sum(plan.bill.amount for plan in plans),
            "form": form,
            "error": error,
        },
    )


def _get_bill(family, bill_id) -> AnnualBill:
    return get_object_or_404(AnnualBill, id=bill_id, family_id=family.id)


@family_page
def edit_annual_bill_view(request, family, member, bill_id):
    require_writer(request.user, family.id)
    bill = _get_bill(family, bill_id)
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        AnnualBillForm,
        "edit_bill",
        stale=stale,
        categories=_expense_categories(family, keep=bill.category_id),
        initial={
            "name": bill.name,
            "amount": format_amount(bill.amount),
            "saved_amount": format_amount(bill.saved_amount),
            "month": bill.next_due.month,
            "category_id": bill.category_id,
        },
    )
    error = None
    if request.method == "POST":
        error = _submit(
            request, family, form, partial(_save_annual_bill, family, bill), stale=stale
        )
        if error is None:
            return redirect("web:app_annual_bills")
    return render(
        request,
        "web/conta_anual_editar.html",
        {"family": family, "form": form, "error": error},
    )


@family_page
def pay_annual_bill_view(request, family, member, bill_id):
    """Liga a conta ao lançamento que a pagou e prepara a do ano seguinte."""
    require_writer(request.user, family.id)
    bill = _get_bill(family, bill_id)
    today = timezone.localdate()
    options = [
        (
            str(tx.id),
            f"{tx.competence_date:%d/%m/%Y} · {tx.description} · {format_brl(tx.total_amount)}",
        )
        for tx in list_payment_options(bill, today)
    ]
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        AnnualPaymentForm,
        "pay_bill",
        stale=stale,
        options=options,
        initial={"due": bill.next_due.isoformat(), "next_amount": format_amount(bill.amount)},
    )

    def save(data):
        done = pay_bill(
            bill,
            due=data["due"],
            transaction_ids=data["transactions"],
            next_amount=data["next_amount"],
        )
        if not done:
            return f"'{bill.name}' já estava marcada como paga."
        return f"'{bill.name}' paga. A do ano que vem já está preparada."

    error = None
    if request.method == "POST":
        if not stale and request.POST.get("due") != bill.next_due.isoformat():
            messages.info(request, f"'{bill.name}' já estava marcada como paga.")
            return redirect("web:app_annual_bills")
        error = _submit(request, family, form, save, stale=stale)
        if error is None:
            return redirect("web:app_annual_bills")
    return render(
        request,
        "web/conta_anual_pagar.html",
        {"family": family, "bill": bill, "form": form, "error": error},
    )


@login_required(login_url="/app/login/")
def delete_annual_bill_view(request, bill_id):
    def remove(family, bill):
        bill.delete()
        return f"Conta anual '{bill.name}' excluída."

    return _removal_view(
        request,
        list_url="web:app_annual_bills",
        load=lambda family: _get_bill(family, bill_id),
        describe=lambda bill: {
            "title": "Excluir conta anual",
            "details": [
                ("Nome", bill.name),
                ("Valor esperado", format_brl(bill.amount)),
                ("Próximo vencimento", f"{bill.next_due:%m/%Y}"),
            ],
            "consequence": "Os lançamentos não mudam. Os que pagaram esta conta voltam a "
            "contar no custo de vida do mês em que foram feitos.",
            "submit_label": "Excluir conta anual",
        },
        remove=remove,
    )
