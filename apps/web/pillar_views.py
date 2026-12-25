"""Páginas dos quatro pilares: planejar, controlar, analisar e investir."""

from datetime import date
from functools import partial, wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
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
from apps.ledger.money import format_amount, format_brl, parse_amount
from apps.ledger.services import add_months
from apps.planning.annual import (
    get_next_due,
    get_plan,
    list_payment_options,
    pay_bill,
    save_bill,
)
from apps.planning.committed import get_committed_income
from apps.planning.cost import FIXED, NEEDED, UNMARKED, WANTED, get_cost_of_living
from apps.planning.models import AnnualBill, Wish
from apps.planning.reserve import get_reserve, get_reserve_progress, save_reserve
from apps.planning.services import get_budget_vs_actual
from apps.planning.summary import get_month_destination, get_month_summary
from apps.planning.wishes import add_wish, decide, wait_longer
from apps.wealth.debts import (
    HIGHEST_RATE,
    SMALLEST_BALANCE,
    can_simulate,
    get_current_plan,
    get_outlook,
    has_credit_card,
    list_debts,
    register_payment,
    save_debt,
    simulate_plan,
    sort_debts,
)
from apps.wealth.debts import list_payment_options as list_debt_payment_options
from apps.wealth.models import FinancialGoal, Liability
from apps.wealth.services import get_net_worth_summary

from .pillar_forms import (
    AnnualBillForm,
    AnnualPaymentForm,
    BankCheckForm,
    DebtForm,
    DebtPaymentForm,
    HourValueForm,
    ReserveForm,
    WaitForm,
    WishForm,
)
from .models import DismissedTip, HourValue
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
    hour_value = HourValue.objects.filter(user=request.user).first()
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
                "hours": _describe_hours(wish.price, hour_value.amount) if hour_value else "",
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
            "hour_value": hour_value,
            "hour_form": HourValueForm(),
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


def _describe_hours(price, hour_amount) -> str:
    hours = price / hour_amount
    if hours < 1:
        return f"cerca de {max(round(hours * 60), 1)} min do seu trabalho"
    text = f"{hours:,.1f}".removesuffix(".0").translate(str.maketrans(",.", ".,"))
    return f"cerca de {text} {'hora' if text == '1' else 'horas'} do seu trabalho"


@require_POST
@family_page
def hour_value_view(request, family, member):
    """Valor da hora da própria pessoa. Quem só visualiza a família também pode usar."""
    if request.POST.get("action") == "remove":
        HourValue.objects.filter(user=request.user).delete()
        messages.success(request, "Valor da hora apagado.")
        return redirect("web:app_wishes")
    form = HourValueForm(request.POST)
    if form.is_valid():
        HourValue.objects.update_or_create(
            user=request.user, defaults={"amount": form.cleaned_data["amount"]}
        )
        messages.success(request, "Valor da hora guardado. Só você vê.")
    else:
        messages.error(request, form.summary)
    return redirect("web:app_wishes")


def _parse_extra(raw):
    """Valor a mais por mês, digitado no endereço. Retorna (valor, erro)."""
    if not raw:
        return None, ""
    try:
        extra = parse_amount(raw)
    except ValidationError as exc:
        return None, " ".join(exc.messages)
    if extra < 0:
        return None, "O valor a mais não pode ser negativo."
    return extra, ""


def _simulate_debts(request, debts, today) -> dict:
    """Compara as parcelas de hoje com um valor a mais, nas duas ordens."""
    extra, error = _parse_extra(request.GET.get("extra", "").strip())
    known = [debt for debt in debts if can_simulate(debt)]
    context = {
        "extra_text": request.GET.get("extra", ""),
        "extra_error": error,
        "can_simulate": bool(known),
        "left_out": [debt.name for debt in debts if not can_simulate(debt)],
    }
    if extra is None or not known:
        return context
    current = get_current_plan(known, today)
    options = [(HIGHEST_RATE, "Maior juro primeiro"), (SMALLEST_BALANCE, "Menor saldo primeiro")]
    if sort_debts(known, HIGHEST_RATE) == sort_debts(known, SMALLEST_BALANCE):
        # Uma dívida só, ou as duas ordens iguais: não há o que comparar.
        options = [(HIGHEST_RATE, "Pagando a mais")]
    plans = []
    for order, label in options:
        plan = simulate_plan(known, extra, order)
        saved = None
        if plan.months and current.months:
            saved = current.interest - plan.interest
        plans.append({"order": order, "label": label, "plan": plan, "saved": saved})
    return {**context, "extra": extra, "current": current, "plans": plans}


def _save_debt(family, debt, data) -> str:
    is_new = debt is None
    data = dict(data)
    token = data.pop("token")
    if is_new and Liability.objects.filter(id=token, family_id=family.id).exists():
        return f"Dívida '{data['name']}' já estava adicionada."
    debt = debt or Liability(id=token, family_id=family.id)
    for name, value in data.items():
        setattr(debt, name, value)
    save_debt(debt, timezone.localdate())
    text = f"Dívida '{debt.name}' {'adicionada' if is_new else 'alterada'}."
    is_card = debt.type == Liability.LiabilityType.CARD
    if is_card and not debt.tracking and has_credit_card(family.id):
        text += (
            " Se ela já aparece nas faturas do cartão cadastrado, altere e marque isso, "
            "para não contar duas vezes."
        )
    return text


@family_page
def debts_view(request, family, member):
    """Dívidas, quando acabam e o efeito de pagar mais por mês."""
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(request, DebtForm, "create_debt", stale=stale)
    error = None
    if request.method == "POST":
        error = _submit(request, family, form, partial(_save_debt, family, None), stale=stale)
        if error is None:
            return redirect("web:app_debts")
    order = request.GET.get("ordem")
    if order != SMALLEST_BALANCE:
        order = HIGHEST_RATE
    debts = sort_debts(list(list_debts(family.id)), order)
    return render(
        request,
        "web/dividas.html",
        {
            "family": family,
            "can_write": can_write(member),
            "outlooks": [get_outlook(debt, today) for debt in debts],
            "total": sum(debt.outstanding_balance for debt in debts),
            "installments": sum(debt.installment_amount or 0 for debt in debts),
            "order": order,
            "settled": Liability.objects.filter(
                family_id=family.id, settled_on__isnull=False
            ).order_by("-settled_on", "name")[:5],
            "form": form,
            "error": error,
            **_simulate_debts(request, debts, today),
        },
    )


def _get_debt(family, debt_id) -> Liability:
    return get_object_or_404(Liability, id=debt_id, family_id=family.id)


@family_page
def edit_debt_view(request, family, member, debt_id):
    require_writer(request.user, family.id)
    debt = _get_debt(family, debt_id)
    knows_rate = debt.rate_period or debt.interest_rate
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        DebtForm,
        "edit_debt",
        stale=stale,
        initial={
            "name": debt.name,
            "type": debt.type,
            "outstanding_balance": format_amount(debt.outstanding_balance),
            "installment_amount": format_amount(debt.installment_amount)
            if debt.installment_amount
            else "",
            "interest_rate": format_amount(debt.interest_rate) if knows_rate else "",
            "rate_period": debt.rate_period
            or (Liability.RatePeriod.MONTH if knows_rate else ""),
            "due_day": debt.due_day,
            "remaining_installments": debt.remaining_installments,
            "tracking": debt.tracking,
        },
    )
    error = None
    if request.method == "POST":
        error = _submit(request, family, form, partial(_save_debt, family, debt), stale=stale)
        if error is None:
            return redirect("web:app_debts")
    return render(
        request, "web/divida_editar.html", {"family": family, "form": form, "error": error}
    )


@family_page
def pay_debt_view(request, family, member, debt_id):
    """Registra um pagamento ou o novo saldo. Não cria lançamento."""
    require_writer(request.user, family.id)
    debt = _get_debt(family, debt_id)
    today = timezone.localdate()
    options = [
        (
            str(tx.id),
            f"{tx.competence_date:%d/%m/%Y} · {tx.description} · {format_brl(tx.total_amount)}",
        )
        for tx in list_debt_payment_options(debt, today)
    ]
    stale = request.method == "POST" and _is_stale_form(request, family)
    # Depois de um clique repetido, o lançamento escolhido já saiu da lista.
    if request.method == "POST" and not stale:
        require_writer(request.user, family.id)
        token = request.POST.get("token", "")
        if any(str(done) == token for done in debt.payments.values_list("id", flat=True)):
            messages.info(request, "Este pagamento já estava registrado.")
            return redirect("web:app_debts")
    form = _build_form(
        request,
        DebtPaymentForm,
        "pay_debt",
        stale=stale,
        options=options,
        initial={"date": today},
    )

    def save(data):
        data = dict(data)
        paid = register_payment(
            payment_id=data.pop("token"),
            family_id=family.id,
            debt_id=debt.id,
            day=data.pop("date"),
            today=today,
            **data,
        )
        if paid is None:
            return "Este pagamento já estava registrado."
        if paid.settled_on:
            return f"Dívida '{paid.name}' quitada. Parabéns!"
        balance = format_brl(paid.outstanding_balance)
        if data["new_balance"] is None:
            return (
                f"Pagamento registrado. Saldo estimado de '{paid.name}': {balance}. "
                "Se o banco mostrar outro valor, informe o novo saldo."
            )
        return f"Novo saldo de '{paid.name}': {balance}."

    error = None
    if request.method == "POST":
        error = _submit(request, family, form, save, stale=stale)
        if error is None:
            return redirect("web:app_debts")
    return render(
        request,
        "web/divida_pagar.html",
        {
            "family": family,
            "debt": debt,
            "form": form,
            "error": error,
            "payments": debt.payments.order_by("-date", "-created_at")[:12],
        },
    )


@login_required(login_url="/app/login/")
def delete_debt_view(request, debt_id):
    def remove(family, debt):
        debt.delete()
        return f"Dívida '{debt.name}' excluída."

    return _removal_view(
        request,
        list_url="web:app_debts",
        load=lambda family: _get_debt(family, debt_id),
        describe=lambda debt: {
            "title": "Excluir dívida",
            "details": [
                ("Nome", debt.name),
                ("Saldo", format_brl(debt.outstanding_balance)),
            ],
            "consequence": "O saldo e os pagamentos registrados nela são apagados, e ela sai "
            "do patrimônio. Os lançamentos não mudam. Se a dívida foi paga, prefira "
            "registrar o pagamento.",
            "submit_label": "Excluir dívida",
        },
        remove=remove,
    )


@family_page
def committed_income_view(request, family, member):
    """Quanto dos próximos seis meses já tem destino."""
    return render(
        request,
        "web/renda_comprometida.html",
        {
            "family": family,
            "committed": get_committed_income(family.id, timezone.localdate()),
        },
    )
