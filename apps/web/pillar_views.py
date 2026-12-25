"""Páginas dos quatro pilares: planejar, controlar, analisar e investir."""

from datetime import date
from functools import partial, wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from apps.accounts.services import list_cash_accounts
from apps.catalog.models import Category, CategoryGroup
from apps.governance.services import (
    can_write,
    get_current_family,
    require_member,
    require_writer,
)
from apps.ledger.bank_check import get_last_checks, get_result, save_check
from apps.ledger.models import BalanceCheck
from apps.ledger.money import format_amount, format_brl
from apps.ledger.services import add_months
from apps.planning.annual import (
    get_next_due,
    get_plan,
    list_payment_options,
    pay_bill,
    save_bill,
)
from apps.planning.cost import FIXED, NEEDED, UNMARKED, WANTED, get_cost_of_living
from apps.planning.models import AnnualBill, Wish
from apps.planning.reserve import get_reserve, get_reserve_progress, save_reserve
from apps.planning.services import get_budget_vs_actual
from apps.planning.summary import get_month_destination, get_month_summary
from apps.planning.wishes import add_wish, decide, wait_longer
from apps.wealth.models import FinancialGoal
from apps.wealth.services import get_net_worth_summary

from .pillar_forms import (
    AnnualBillForm,
    AnnualPaymentForm,
    BankCheckForm,
    ReserveForm,
    WaitForm,
    WishForm,
)
from .models import DismissedTip
from .tips import TIP_KEYS
from .views import (
    STALE_FORM,
    _build_form,
    _celebrate,
    _is_stale_form,
    _removal_view,
    _requested_month,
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
    if is_new and AnnualBill.objects.filter(id=data["token"], family_id=family.id).exists():
        return f"Conta anual '{data['name']}' já estava adicionada."
    bill = bill or AnnualBill(id=data["token"], family_id=family.id)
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


@family_page
def month_summary_view(request, family, member):
    """O que entrou, saiu e sobrou; sem escolha, abre o último mês completo."""
    today = timezone.localdate()
    this_month = today.replace(day=1)
    month = add_months(this_month, -1)
    if request.GET.get("mes"):
        month = min(_requested_month(request, today), this_month)
    summary = get_month_summary(family.id, month, today)
    names = dict(
        Category.objects.filter(group__family_id=family.id).values_list("id", "name")
    )

    def name(category_id):
        return names.get(category_id, "Categoria removida")

    return render(
        request,
        "web/resumo_do_mes.html",
        {
            "family": family,
            "summary": summary,
            "changes": [{"name": name(c.category_id), "change": c} for c in summary.changes],
            "exceeded": [
                {"name": name(i.category_id), "item": i, "amount": -i.remaining_amount}
                for i in summary.exceeded
            ],
            "previous_month": add_months(month, -1),
            "next_month": add_months(month, 1) if month < this_month else None,
        },
    )


@family_page
def bank_check_view(request, family, member):
    """Compara o saldo real de uma conta com o do sistema."""
    today = timezone.localdate()
    accounts = list_cash_accounts(family.id).order_by("name")
    stale = request.method == "POST" and _is_stale_form(request, family)
    chosen = request.GET.get("conta", "")
    form = _build_form(
        request,
        BankCheckForm,
        "check_balance",
        stale=stale,
        accounts=accounts,
        initial={"account_id": chosen, "date": today},
    )

    def save(data):
        save_check(
            family_id=family.id,
            account_id=data["account_id"],
            day=data["date"],
            bank_balance=data["bank_balance"],
            member_id=member.id,
            today=today,
        )
        return "Conferência guardada."

    error = None
    if request.method == "POST":
        error = _submit(request, family, form, save, stale=stale)
        if error is None:
            check_url = reverse("web:app_bank_check")
            data = form.cleaned_data
            return redirect(f"{check_url}?conta={data['account_id']}&data={data['date']}")
    checks = get_last_checks(family.id)
    rows = [{"account": account, "check": checks.get(account.id)} for account in accounts]
    return render(
        request,
        "web/conferir_banco.html",
        {
            "family": family,
            "can_write": can_write(member),
            "form": form,
            "error": error,
            "rows": rows,
            "result": _get_requested_check(request, family, rows),
        },
    )


def _get_requested_check(request, family, rows):
    """Resultado da conta e do dia pedidos no endereço; sem o dia, o mais recente."""
    for row in rows:
        if str(row["account"].id) != request.GET.get("conta"):
            continue
        day = parse_date_or_none(request.GET.get("data"))
        check = row["check"]
        if day:
            check = BalanceCheck.objects.filter(
                family_id=family.id, account_id=row["account"].id, date=day
            ).first()
        return get_result(check) if check else None
    return None


def parse_date_or_none(raw) -> date | None:
    try:
        return date.fromisoformat(raw or "")
    except ValueError:
        return None


@family_page
def wishes_view(request, family, member):
    """Lista do que a família quer comprar, com o tempo de espera de cada item."""
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        WishForm,
        "add_wish",
        stale=stale,
        categories=_expense_categories(family),
    )

    def save(data):
        created = add_wish(
            wish_id=data.pop("token"), family_id=family.id, today=today, **data
        )
        return f"'{data['name']}' {'entrou' if created else 'já estava'} na lista."

    error = None
    if request.method == "POST":
        error = _submit(request, family, form, save, stale=stale)
        if error is None:
            return redirect("web:app_wishes")
    budgets = {
        item.category_id: item
        for item in get_budget_vs_actual(family_id=family.id, reference_month=today)
    }
    names = dict(
        Category.objects.filter(group__family_id=family.id).values_list("id", "name")
    )
    wishes = Wish.objects.filter(family_id=family.id)
    waiting = []
    for wish in wishes.filter(status=Wish.Status.WAITING).order_by("wait_until", "created_at"):
        budget = budgets.get(wish.category_id)
        after = budget.remaining_amount - wish.price if budget else None
        waiting.append(
            {
                "wish": wish,
                "is_ready": wish.wait_until <= today,
                "category": names.get(wish.category_id, ""),
                "budget": budget,
                "after": after,
                "over": -after if after is not None and after < 0 else None,
            }
        )
    return render(
        request,
        "web/quero_comprar.html",
        {
            "family": family,
            "can_write": can_write(member),
            "form": form,
            "error": error,
            "waiting": waiting,
            "decided": wishes.exclude(status=Wish.Status.WAITING).order_by(
                "-decided_on", "-created_at"
            )[:5],
        },
    )


@require_POST
@family_page
def decide_wish_view(request, family, member, wish_id):
    """Espera mais alguns dias ou desiste. Comprar abre o formulário de lançamento."""
    require_writer(request.user, family.id)
    if _is_stale_form(request, family):
        messages.error(request, STALE_FORM)
        return redirect("web:app_wishes")
    wish = get_object_or_404(Wish, id=wish_id, family_id=family.id)
    today = timezone.localdate()
    if request.POST.get("action") == "wait":
        form = WaitForm(request.POST)
        if not form.is_valid():
            messages.error(request, " ".join(form.errors["days"]))
        elif wait_longer(
            family_id=family.id, wish_id=wish.id, days=form.cleaned_data["days"], today=today
        ):
            messages.success(request, f"'{wish.name}' continua na lista por mais um tempo.")
    elif request.POST.get("action") == "drop" and decide(
        family_id=family.id, wish_id=wish.id, status=Wish.Status.DROPPED, today=today
    ):
        messages.success(request, f"'{wish.name}' saiu da lista.")
    return redirect("web:app_wishes")


@family_page
def invest_view(request, family, member):
    """Patrimônio e destino do que sobrou. O cadastro de bens e dívidas virá depois."""
    this_month = timezone.localdate().replace(day=1)
    months = [add_months(this_month, -1), this_month]
    return render(
        request,
        "web/investir.html",
        {
            "family": family,
            "net_worth": get_net_worth_summary(family_id=family.id),
            "months": [get_month_destination(family.id, m) for m in months],
            "this_month": this_month,
        },
    )


@require_POST
@login_required(login_url="/app/login/")
def dismiss_tip_view(request, key):
    """A pessoa não vê mais esta dica, em nenhuma família."""
    if key not in TIP_KEYS:
        raise Http404("Dica não encontrada.")
    DismissedTip.objects.get_or_create(user=request.user, key=key)
    target = request.POST.get("next") or ""
    if url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("web:app_planning")
