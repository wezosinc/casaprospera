from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.views import PasswordResetConfirmView, PasswordResetView
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render, resolve_url
from django.urls import reverse, reverse_lazy
from django.utils import timezone, translation
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts.models import Account
from apps.accounts.services import (
    configure_credit_card,
    ensure_cash_accounts,
    list_cash_accounts,
)
from apps.catalog.models import Category, CategoryGroup, Nature, Priority
from apps.catalog.services import create_suggested_categories, mark_categories
from apps.gifts.links import get_notices, get_planned_by_month
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.governance.login_limit import PasswordAttempt, clear_pause
from apps.governance.password_reset import ResetRequestForm, reset_token
from apps.governance.registration import (
    InvalidLinkError,
    confirm_registration,
    get_user_for_link,
    register_pending_user,
    resend_confirmation,
    send_confirmation,
)
from apps.governance.services import (
    accept_invitation,
    can_open_api_docs,
    can_write,
    cancel_invitation,
    create_family,
    create_invitation,
    ensure_invitation_for,
    get_current_family,
    list_invitations_for,
    require_admin,
    require_member,
    require_writer,
    select_family,
)
from apps.ledger.bank_check import get_last_checks
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.money import format_amount, format_brl, to_cents
from apps.ledger.services import (
    PAID_STATEMENT_MESSAGE,
    EditConflictError,
    FormAlreadyUsedError,
    SplitInput,
    delete_transaction,
    get_editable_values,
    get_settled_entries_sum,
    list_open_statements,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
    record_income_or_expense,
    record_transfer_once,
    search_transactions,
    sum_by_type,
    update_transaction,
)
from apps.planning.models import Budget, Wish
from apps.planning.reserve import list_goals
from apps.planning.wishes import decide
from apps.planning.services import (
    can_copy_budgets,
    copy_previous_budgets,
    get_budget_vs_actual,
    get_expenses_by_category,
    upsert_budget,
)
from apps.wealth.models import FinancialGoal
from apps.wealth.services import (
    get_goal_progress,
    get_net_worth_summary,
    save_goal,
)
from .forms import (
    AccountForm,
    BudgetForm,
    CardConfigForm,
    CategoryForm,
    CategoryMarksForm,
    GoalForm,
    GroupForm,
    StatementPaymentForm,
    TransactionEditForm,
    TransactionFilterForm,
    TransactionForm,
    TransferForm,
    UserRegisterForm,
)


def suite_hub(request):
    """Entry Hub público de roteamento por perfil."""
    return render(
        request,
        "web/suite.html",
        {"show_api_docs": can_open_api_docs(request.user)},
    )


def _confirmation_link_builder(request):
    """Monta o endereço absoluto da página de confirmação."""

    def build(uidb64, token):
        return request.build_absolute_uri(
            reverse("web:app_confirm", args=[uidb64, token])
        )

    return build


def register_view(request):
    """Cadastro público: cria a conta inativa e envia o link de confirmação."""
    if request.user.is_authenticated:
        return redirect("web:app_dashboard")

    form = UserRegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            user = register_pending_user(
                email=data["email"],
                password=data["password"],
                first_name=data["first_name"],
                last_name=data["last_name"],
                family_name=data.get("family_name") or "",
            )
        except ValidationError as exc:
            form.add_error("email", exc)
        else:
            sent = send_confirmation(user, _confirmation_link_builder(request))
            return render(
                request, "web/confirme_email.html", {"email": user.email, "sent": sent}
            )

    return render(request, "web/register.html", {"form": form})


@never_cache
def confirm_view(request, uidb64, token):
    """Confirma o e-mail. Abrir o link não altera nada; a ativação exige a senha."""
    error = None
    try:
        user = get_user_for_link(uidb64, token)
        if request.method == "POST":
            # Fora da transação abaixo, para o erro continuar contado.
            attempt = PasswordAttempt(request, user.get_username())
            with transaction.atomic():
                user = confirm_registration(
                    uidb64=uidb64,
                    token=token,
                    password=request.POST.get("password") or "",
                )
                login(request, user)
            attempt.succeeded()
            # O e-mail acabou de ser confirmado: mostra o convite que espera por ele,
            # mesmo que o link tenha sido aberto em outro navegador.
            invitations = list_invitations_for(user)
            if invitations:
                return redirect("web:app_accept_invite", token=invitations[0].token)
            return redirect("web:app_dashboard")
    except InvalidLinkError as exc:
        return render(
            request,
            "web/confirmar_cadastro.html",
            {"error": exc.messages[0], "invalid_link": True},
            status=400,
        )
    except ValidationError as exc:
        error = exc.messages[0]
    return render(request, "web/confirmar_cadastro.html", {"error": error})


def resend_confirmation_view(request):
    """Reenvia a confirmação sem revelar se o e-mail está cadastrado."""
    done = request.method == "POST"
    if done:
        resend_confirmation(
            (request.POST.get("email") or "").strip().lower(),
            _confirmation_link_builder(request),
        )
    return render(request, "web/reenviar_confirmacao.html", {"done": done})


class ResetRequestView(PasswordResetView):
    """Pede o link de senha nova; a resposta é igual para qualquer e-mail."""

    form_class = ResetRequestForm
    template_name = "web/senha_pedir.html"
    subject_template_name = "web/email_senha_assunto.txt"
    email_template_name = "web/email_senha.txt"
    success_url = reverse_lazy("web:app_password_reset_sent")
    token_generator = reset_token


class ResetConfirmView(PasswordResetConfirmView):
    """Troca a senha pelo link do e-mail.

    O Django guarda o código na sessão e o tira do endereço antes de abrir a página.
    A troca encerra as outras sessões da pessoa.
    """

    template_name = "web/senha_nova.html"
    success_url = reverse_lazy("web:app_login")
    token_generator = reset_token

    def dispatch(self, *args, **kwargs):
        # As regras e os erros de senha são textos do próprio Django.
        with translation.override("pt-br"):
            response = super().dispatch(*args, **kwargs)
            if hasattr(response, "render"):
                response.render()
            return response

    def form_valid(self, form):
        response = super().form_valid(form)
        clear_pause(self.request, self.user.get_username())
        messages.success(self.request, "Senha trocada. Entre com a senha nova.")
        return response


def _has_transactions(family) -> bool:
    return Transaction.objects.filter(family_id=family.id).exists()


def _balance(account) -> Decimal:
    return account.initial_balance + get_settled_entries_sum(account.id)


def _active_accounts(family):
    return Account.objects.filter(family_id=family.id, is_active=True)


def _active_categories(family):
    return Category.objects.filter(
        group__family_id=family.id, is_active=True
    ).select_related("group")


def _first_steps(family, *, has_account: bool, has_transaction: bool) -> dict | None:
    """Passos até o painel ter dados; None quando já há conta e lançamento."""
    if has_account and has_transaction:
        return None
    steps = [
        {"title": "Crie sua família", "done": True},
        {
            "title": "Adicione sua primeira conta",
            "help": "Banco, dinheiro ou cartão, com o valor que há nela hoje.",
            "url": "web:app_accounts",
            "action": "Adicionar conta",
            "done": has_account,
        },
        {
            "title": "Registre seu primeiro lançamento",
            "help": "Uma compra ou um recebimento, mesmo pequeno.",
            "url": "web:app_transactions",
            "action": "Lançar agora",
            "done": has_transaction,
        },
    ]
    if not has_transaction and not _active_categories(family).exists():
        steps.insert(
            2,
            {
                "key": "categories",
                "title": "Escolha as categorias",
                "help": "Use a lista pronta, que você pode mudar depois, ou crie as suas.",
                "done": False,
            },
        )
    current = next(step for step in steps if not step["done"])
    for step in steps:
        step["state"] = (
            "done" if step["done"] else "current" if step is current else "pending"
        )
    return {"items": steps, "done": sum(step["done"] for step in steps)}


@login_required(login_url="/app/login/")
def dashboard(request):
    """Dashboard principal com as 6 visões gerenciais do weFinanceiro."""
    selected_family = get_current_family(request.user)

    context = {
        "family": selected_family,
        "my_invitations": []
        if selected_family
        else list_invitations_for(request.user),
        "today": timezone.localdate(),
    }

    if selected_family:
        today = timezone.localdate()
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
        income, expense = (
            to_cents(
                month_qs.filter(type=tx_type).aggregate(total=Sum("total_amount"))[
                    "total"
                ]
            )
            for tx_type in (Transaction.Type.INCOME, Transaction.Type.EXPENSE)
        )

        # 3. Visão de Compromissos
        pending_total = to_cents(
            Transaction.objects.filter(
                family_id=selected_family.id,
                type=Transaction.Type.EXPENSE,
                status__in=[Transaction.Status.PENDING, Transaction.Status.PLANNED],
            ).aggregate(total=Sum("total_amount"))["total"]
        )

        # 4. Visão Orçamentária
        budgets = get_budget_vs_actual(
            family_id=selected_family.id,
            reference_month=month_start,
        )

        # 5. Visão Patrimonial
        net_worth = get_net_worth_summary(family_id=selected_family.id)

        # 6. Visão Estratégica (Metas)
        goals = list_goals(selected_family.id, today)

        member = require_member(request.user, selected_family.id)
        has_transaction = _has_transactions(selected_family)
        # Aqui para evitar a importação circular entre os módulos de páginas.
        from .dream_views import get_nearest_dream

        first_steps = None
        if can_write(member):
            first_steps = _first_steps(
                selected_family,
                has_account=bool(accounts_data),
                has_transaction=has_transaction,
            )
        context.update(
            {
                "first_steps": first_steps,
                "nearest_dream": get_nearest_dream(request.user, member, today),
                "gift_notices": get_notices(request.user, member, today),
                "read_only_empty": not can_write(member) and not has_transaction,
                "has_data": bool(accounts_data) or has_transaction,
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


@login_required(login_url="/gestor/login/")
def gestor_dashboard(request):
    """Portal do Gestor: carteira de famílias/clientes atendidos."""
    families = Family.objects.filter(members__user=request.user).distinct()
    return render(request, "web/gestor.html", {"families": families})


@user_passes_test(lambda u: u.is_staff, login_url="/admin/login/?next=/plataforma/")
def plataforma_dashboard(request):
    """Portal Plataforma: visão administrativa global (is_staff)."""
    User = get_user_model()
    return render(
        request,
        "web/plataforma.html",
        {
            "total_users": User.objects.count(),
            "total_families": Family.objects.count(),
            "total_transactions": Transaction.objects.count(),
        },
    )


def _requested_month(request, today: date) -> date:
    """Primeiro dia do mês pedido em `?mes=AAAA-MM`; sem ele, o mês atual."""
    try:
        month = date.fromisoformat(f"{request.GET.get('mes', '')}-01")
    except ValueError:
        return today.replace(day=1)
    return month if 2000 <= month.year < 2100 else today.replace(day=1)


def _planning_url(month: date) -> str:
    return f"{reverse('web:app_planning')}?mes={month:%Y-%m}"


def _set_budget(family, month, data) -> str:
    budget = upsert_budget(
        family_id=family.id,
        reference_month=month,
        category_id=data["category_id"],
        planned_amount=data["planned_amount"],
    )
    category = Category.objects.get(id=data["category_id"])
    amount = format_brl(budget.planned_amount)
    return f"Orçamento de '{category.name}' em {month:%m/%Y}: {amount}."


def _create_goal(family, data) -> str:
    goal = save_goal(FinancialGoal(family_id=family.id, **data))
    return f"Meta '{goal.name}' criada.{_celebrate(goal)}"


def _celebrate(goal) -> str:
    """Um parabéns curto no dia em que a meta é alcançada."""
    reached_today = goal.reached_on == timezone.localdate()
    return " Meta alcançada, parabéns!" if reached_today else ""


def _update_goal(goal, data) -> str:
    for name, value in data.items():
        setattr(goal, name, value)
    save_goal(goal)
    return f"Meta '{goal.name}' alterada.{_celebrate(goal)}"


def _budget_initial(request, items) -> dict:
    """Preenche o formulário com a categoria escolhida na lista."""
    chosen = request.GET.get("categoria")
    if not chosen:
        return {}
    for item in items:
        if str(item.category_id) == chosen:
            amount = format_amount(item.planned_amount)
            return {"category_id": chosen, "planned_amount": amount}
    return {"category_id": chosen}


@login_required(login_url="/app/login/")
def planning_view(request):
    """Orçamento do mês e metas da família."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)
    today = timezone.localdate()
    month = _requested_month(request, today)
    items = get_budget_vs_actual(family_id=family.id, reference_month=month)
    budgeted = {item.category_id for item in items}

    stale = request.method == "POST" and _is_stale_form(request, family)
    budget_form = _build_form(
        request,
        BudgetForm,
        "set_budget",
        stale=stale,
        auto_id="id_budget_%s",
        initial=_budget_initial(request, items),
        # Uma categoria removida continua disponível enquanto tiver orçamento no mês.
        categories=Category.objects.filter(
            Q(is_active=True) | Q(id__in=budgeted),
            group__family_id=family.id,
            group__dimension=CategoryGroup.Dimension.EXPENSE,
        )
        .select_related("group")
        .order_by("group__name", "name"),
    )
    goal_form = _build_form(
        request, GoalForm, "create_goal", stale=stale, auto_id="id_goal_%s"
    )
    error = STALE_FORM if stale else None
    if request.method == "POST" and not stale:
        require_writer(request.user, family.id)
        if request.POST.get("action") == "copy_budgets":
            count = copy_previous_budgets(family_id=family.id, reference_month=month)
            messages.success(request, f"Orçamentos copiados do mês anterior: {count}.")
            return redirect(_planning_url(month))
        for form, save in (
            (budget_form, partial(_set_budget, family, month)),
            (goal_form, partial(_create_goal, family)),
        ):
            if form.is_bound:
                if _save_form(request, form, save):
                    return redirect(_planning_url(month))
                error = form.summary

    categories = {
        c.id: c for c in Category.objects.filter(group__family_id=family.id)
    }

    def label(category_id) -> str:
        category = categories.get(category_id)
        if category is None:
            return "Categoria removida"
        return category.name if category.is_active else f"{category.name} (removida)"

    unbudgeted = [
        {
            "id": category_id,
            "category": label(category_id),
            "amount": amount,
            "is_active": category_id in categories
            and categories[category_id].is_active,
        }
        for category_id, amount in get_expenses_by_category(family.id, month).items()
        if category_id not in budgeted
    ]
    budgets = [
        {
            "item": item,
            "category": label(item.category_id),
            "exceeded": max(-item.remaining_amount, Decimal("0.00")),
        }
        for item in items
    ]
    goals = list_goals(family.id, today)
    writer = can_write(member)
    return render(
        request,
        "web/planejamento.html",
        {
            "family": family,
            "error": error,
            "can_write": writer,
            "month": month,
            "previous_month": (month - timedelta(days=1)).replace(day=1),
            "next_month": (month + timedelta(days=31)).replace(day=1),
            "budgets": sorted(budgets, key=lambda row: row["category"].lower()),
            "planned_total": sum((i.planned_amount for i in items), Decimal("0.00")),
            "actual_total": sum((i.actual_amount for i in items), Decimal("0.00")),
            "unbudgeted": sorted(unbudgeted, key=lambda row: row["category"].lower()),
            "unbudgeted_total": sum(
                (row["amount"] for row in unbudgeted), Decimal("0.00")
            ),
            "can_copy": writer
            and can_copy_budgets(family_id=family.id, reference_month=month),
            "budget_form": budget_form,
            "goal_form": goal_form,
            "goals": [get_goal_progress(goal, today) for goal in goals],
            "gifts_planned": get_planned_by_month(request.user, member, today).get(month),
        },
    )


@login_required(login_url="/app/login/")
def edit_goal_view(request, goal_id):
    """Altera uma meta, inclusive o valor já guardado."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    back_url = _back_url(request, "web:app_planning")
    if request.method == "POST" and _is_stale_form(request, family):
        messages.error(request, STALE_FORM)
        return redirect(back_url)
    require_writer(request.user, family.id)
    goal = get_object_or_404(FinancialGoal, id=goal_id, family_id=family.id)
    if goal.reserve_months:
        # O valor da reserva vem do custo de vida; ela tem página própria.
        return redirect("web:app_reserve")
    form = GoalForm(
        request.POST if request.method == "POST" else None,
        initial={
            "name": goal.name,
            "target_amount": format_amount(goal.target_amount),
            "current_amount": format_amount(goal.current_amount),
            "target_date": goal.target_date,
        },
    )
    error = None
    if form.is_bound:
        if _save_form(request, form, partial(_update_goal, goal)):
            return redirect(back_url)
        error = form.summary
    return render(
        request,
        "web/meta_editar.html",
        {
            "family": family,
            "goal_id": goal_id,
            "form": form,
            "error": error,
            "back_url": back_url,
        },
    )


@login_required(login_url="/app/login/")
def delete_goal_view(request, goal_id):
    """Confirma e exclui uma meta."""

    def remove(family, goal):
        goal.delete()
        return f"Meta '{goal.name}' excluída."

    return _removal_view(
        request,
        list_url="web:app_planning",
        load=lambda family: get_object_or_404(
            FinancialGoal, id=goal_id, family_id=family.id
        ),
        describe=lambda goal: {
            "title": "Excluir meta",
            "details": [
                ("Nome", goal.name),
                ("Quanto quer juntar", format_brl(goal.target_amount)),
                ("Quanto já tem", format_brl(goal.current_amount)),
            ],
            "consequence": "A meta não poderá ser recuperada. Suas contas e "
            "lançamentos não mudam.",
            "submit_label": "Excluir meta",
        },
        remove=remove,
    )


@login_required(login_url="/app/login/")
def delete_budget_view(request, budget_id):
    """Confirma e remove o orçamento de uma categoria em um mês."""

    def category_name(budget):
        category = Category.objects.filter(id=budget.category_id).first()
        return category.name if category else "Categoria removida"

    def remove(family, budget):
        budget.delete()
        return f"Orçamento de '{category_name(budget)}' removido."

    return _removal_view(
        request,
        list_url="web:app_planning",
        load=lambda family: get_object_or_404(
            Budget, id=budget_id, family_id=family.id
        ),
        describe=lambda budget: {
            "title": "Remover orçamento",
            "details": [
                ("Categoria", category_name(budget)),
                ("Mês", f"{budget.reference_month:%m/%Y}"),
                ("Valor", format_brl(budget.planned_amount)),
            ],
            "consequence": "Os outros meses, a categoria e os lançamentos não mudam.",
            "submit_label": "Remover orçamento",
        },
        remove=remove,
    )


@login_required(login_url="/app/login/")
def familia_view(request):
    """Gerencia núcleos financeiros e convites de participação."""
    message = None
    error = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "create_family":
            name = (request.POST.get("family_name") or "").strip()
            if name:
                is_first = get_current_family(request.user) is None
                fam = create_family(
                    user=request.user,
                    name=name,
                    display_name=request.user.first_name or request.user.username,
                )
                if is_first:
                    messages.success(request, f"Família '{fam.name}' criada.")
                    return redirect("web:app_dashboard")
                message = (
                    f"Núcleo '{fam.name}' criado com sucesso. "
                    "Para usá-lo, escolha-o no menu da família e clique em Trocar."
                )
        elif action == "invite_member":
            family_id = request.POST.get("family_id")
            fam = require_admin(request.user, family_id).family
            try:
                inv = create_invitation(
                    family_id=fam.id,
                    email=request.POST.get("email"),
                    role=request.POST.get("role", FamilyMember.Role.MEMBER),
                    invited_by=request.user,
                )
                message = f"Convite criado! Link: /app/convite/{inv.token}/"
            except ValidationError as exc:
                error = exc.messages[0]
        elif action == "cancel_invitation":
            try:
                cancel_invitation(
                    user=request.user, invitation_id=request.POST.get("invitation_id")
                )
                message = "Convite cancelado."
            except ValidationError:
                error = "Convite inválido."

    families = Family.objects.filter(members__user=request.user).distinct()
    admin_families = Family.objects.filter(
        members__user=request.user, members__role=FamilyMember.Role.ADMIN
    ).distinct()
    invitations = FamilyInvitation.objects.filter(
        family__in=admin_families, accepted_at__isnull=True
    ).select_related("family")

    return render(
        request,
        "web/familia.html",
        {
            "families": families,
            "admin_families": admin_families,
            "invitations": invitations,
            "my_invitations": list_invitations_for(request.user),
            "message": message,
            "error": error,
        },
    )


@login_required(login_url="/app/login/")
def accept_invite_view(request, token):
    """Mostra o convite; a pessoa só entra no núcleo ao confirmar."""
    if request.method == "POST":
        member = accept_invitation(user=request.user, token=token)
        messages.success(
            request,
            f"Convite aceito. Você está agora no núcleo '{member.family.name}'.",
        )
        return redirect("web:app_dashboard")
    invitation = get_object_or_404(
        FamilyInvitation.objects.select_related("family", "invited_by"),
        token=token,
        accepted_at__isnull=True,
    )
    ensure_invitation_for(request.user, invitation)
    return render(request, "web/convite.html", {"invitation": invitation})


@require_POST
@login_required(login_url="/app/login/")
def select_family_view(request):
    """Troca a família atual e volta para a página em que a pessoa estava."""
    try:
        select_family(request.user, request.POST.get("family_id"))
    except ValidationError as exc:
        raise Http404("Família não encontrada.") from exc
    target = request.POST.get("next") or ""
    if url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(target)
    return redirect("web:app_dashboard")


STALE_FORM = "Você trocou de família em outra aba. Confira e envie novamente."


def _is_stale_form(request, family) -> bool:
    """Indica se o formulário foi aberto quando a família atual era outra.

    Serve só para evitar enganos: a permissão é sempre conferida na família atual.
    """
    return request.POST.get("family_id") != str(family.id)


def _build_form(request, form_class, action, *, stale, **kwargs):
    """Cria o formulário, preenchido se foi ele que a pessoa enviou.

    Com a família trocada em outra aba, só repõe o texto digitado, sem validar:
    as opções enviadas eram da outra família.
    """
    if request.method != "POST" or request.POST.get("action") != action:
        return form_class(**kwargs)
    if stale:
        return form_class(**{**kwargs, "initial": request.POST.dict()})
    return form_class(request.POST, **kwargs)


def _save_form(request, form, save) -> bool:
    """Salva o formulário válido; se algo falhar, deixa os erros nele."""
    if form.is_valid():
        try:
            messages.success(request, save(form.cleaned_data))
            return True
        except ValidationError as exc:
            form.add_error(None, exc)
    form.focus_first_error()
    return False


def _find_or_404(queryset, raw_id):
    """Busca pelo id enviado no formulário; id malformado também é 404."""
    try:
        return get_object_or_404(queryset, id=raw_id)
    except ValidationError as exc:
        raise Http404("Item não encontrado.") from exc


def _create_account(family, data) -> str:
    with transaction.atomic():
        account = Account.objects.create(
            family_id=family.id,
            name=data["name"],
            type=data["type"],
            initial_balance=data["initial_balance"],
        )
        if account.type == Account.AccountType.CREDIT_CARD:
            _configure_card(account, data)
    return f"Conta '{account.name}' adicionada."


def _configure_card(account, data) -> str:
    configure_credit_card(
        account=account,
        closing_day=data["closing_day"],
        due_day=data["due_day"],
        limit_amount=data["limit_amount"],
    )
    return f"Cartão '{account.name}' configurado."


def _pay_statement(family, member, statement, data) -> str:
    ensure_cash_accounts(family.id, [data["from_account_id"]])
    payment = pay_credit_card_statement(
        family_id=family.id,
        statement_id=statement.id,
        from_account_id=data["from_account_id"],
        payment_date=data["payment_date"],
        created_by_member_id=member.id,
    )
    return f"Fatura paga: {format_brl(payment.total_amount)}."


@login_required(login_url="/app/login/")
def accounts_view(request):
    """Contas, cartões e faturas a pagar no /app/."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    is_card = Q(type=Account.AccountType.CREDIT_CARD)
    family_accounts = Account.objects.filter(family_id=family.id)
    active_accounts = family_accounts.filter(is_active=True)
    payment_accounts = active_accounts.exclude(is_card)
    today = timezone.localdate()

    stale = request.method == "POST" and _is_stale_form(request, family)
    account_form = _build_form(request, AccountForm, "create_account", stale=stale)

    def card_form(card):
        # Só o formulário do cartão enviado recebe os dados digitados.
        sent = request.POST.get("account_id") == str(card.id)
        return _build_form(
            request,
            CardConfigForm,
            "configure_card" if sent else None,
            stale=stale,
            auto_id=f"id_%s_{card.id}",
        )

    def payment_form(statement):
        sent = request.POST.get("statement_id") == str(statement.id)
        return _build_form(
            request,
            StatementPaymentForm,
            "pay_statement" if sent else None,
            stale=stale,
            accounts=payment_accounts,
            initial={"payment_date": today},
            auto_id=f"id_%s_{statement.id}",
        )

    error = STALE_FORM if stale else None
    sent_form = None
    if request.method == "POST" and not stale:
        require_writer(request.user, family.id)
        action = request.POST.get("action")
        save = None
        if action == "create_account":
            sent_form = account_form
            save = partial(_create_account, family)
        elif action == "configure_card":
            card = _find_or_404(active_accounts, request.POST.get("account_id"))
            sent_form = card_form(card)
            save = partial(_configure_card, card)
        elif action == "pay_statement":
            statement = _find_or_404(
                CreditCardStatement.objects.filter(
                    account_id__in=family_accounts.filter(is_card).values("id")
                ),
                request.POST.get("statement_id"),
            )
            sent_form = payment_form(statement)
            save = partial(_pay_statement, family, member, statement)
        if sent_form:
            first_account = action == "create_account" and not active_accounts.exists()
            if _save_form(request, sent_form, save):
                if first_account and not _has_transactions(family):
                    account = active_accounts.get()
                    _remember_choices(request, family, account_id=str(account.id))
                    return redirect("web:app_transactions")
                return redirect("web:app_accounts")
            error = sent_form.summary

    def form_or_sent(form):
        same = sent_form is not None and form.auto_id == sent_form.auto_id
        return sent_form if same else form

    accounts = []
    for acc in active_accounts:
        acc.current_balance = _balance(acc)
        accounts.append(acc)

    unconfigured_cards = list(
        active_accounts.filter(is_card, credit_card_config__isnull=True)
    )
    for card in unconfigured_cards:
        card.form = form_or_sent(card_form(card))

    # Inclui cartões removidos: a dívida deles continua existindo.
    card_names = dict(family_accounts.filter(is_card).values_list("id", "name"))
    statements = list_open_statements(card_names)
    for statement in statements:
        statement.card_name = card_names[statement.account_id]
        statement.form = form_or_sent(payment_form(statement))

    return render(
        request,
        "web/contas.html",
        {
            "family": family,
            "account_form": account_form,
            "accounts": accounts,
            "unconfigured_cards": unconfigured_cards,
            "statements": statements,
            "payment_accounts": payment_accounts,
            "last_checks": get_last_checks(family.id),
            "error": error,
            "can_write": can_write(member),
        },
    )


def _create_group(family, data) -> str:
    CategoryGroup.objects.get_or_create(
        family_id=family.id, dimension=data["dimension"], name=data["name"]
    )
    return f"Grupo '{data['name']}' criado."


def _create_category(data) -> str:
    # Uma categoria removida com o mesmo nome volta para as listas.
    Category.objects.update_or_create(
        group_id=data["group_id"],
        name=data["name"],
        defaults={
            "is_active": True,
            **({"default_nature": data["nature"]} if data["nature"] else {}),
            **({"default_priority": data["need"]} if data["need"] else {}),
        },
    )
    return f"Categoria '{data['name']}' adicionada."


def _mark_categories(family, form) -> str:
    count = mark_categories(family.id, form.marks)
    if not count:
        return "Nenhuma marcação mudou."
    return f"Marcações salvas. Categorias alteradas: {count}."


@login_required(login_url="/app/login/")
def categories_view(request):
    """CRUD de Grupos e Categorias no /app/."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    groups = CategoryGroup.objects.filter(family_id=family.id)
    stale = request.method == "POST" and _is_stale_form(request, family)
    group_form = _build_form(
        request, GroupForm, "create_group", stale=stale, auto_id="id_group_%s"
    )
    category_form = _build_form(
        request,
        CategoryForm,
        "create_category",
        stale=stale,
        auto_id="id_cat_%s",
        groups=groups,
    )

    categories = _active_categories(family).order_by("group__name", "name")
    marks_form = _build_form(
        request,
        CategoryMarksForm,
        "mark_categories",
        stale=stale,
        auto_id="id_mark_%s",
        categories=[
            c for c in categories if c.group.dimension == CategoryGroup.Dimension.EXPENSE
        ],
    )

    error = STALE_FORM if stale else None
    if request.method == "POST" and not stale:
        require_writer(request.user, family.id)
        if request.POST.get("action") == "create_suggested":
            try:
                count = create_suggested_categories(family.id)
                messages.success(request, f"{count} categorias adicionadas.")
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
            if _active_accounts(family).exists() and not _has_transactions(family):
                return redirect("web:app_transactions")
            return redirect("web:app_categories")
        for form, save in (
            (group_form, partial(_create_group, family)),
            (category_form, _create_category),
            (marks_form, lambda data: _mark_categories(family, marks_form)),
        ):
            if form.is_bound:
                if _save_form(request, form, save):
                    return redirect("web:app_categories")
                error = form.summary

    return render(
        request,
        "web/categorias.html",
        {
            "marks_form": marks_form,
            "unmarked": sum(
                c.default_priority == Priority.IMPORTANT and c.default_nature != Nature.FIXED
                for c in marks_form.categories
            ),
            "income_categories": [
                c for c in categories if c.group.dimension == CategoryGroup.Dimension.INCOME
            ],
            "groups": groups,
            "group_form": group_form,
            "category_form": category_form,
            "categories": categories,
            "family": family,
            "error": error,
            "can_write": can_write(member),
        },
    )


LIST_LIMIT = 30


def _remember_choices(request, family, **choices) -> None:
    """Guarda escolhas para a próxima abertura do formulário de lançamento."""
    request.session["last_transaction"] = {"family_id": str(family.id), **choices}


def _pop_last_choices(request, family) -> dict:
    """Escolhas guardadas; valem só para a próxima abertura."""
    choices = request.session.pop("last_transaction", None) or {}
    return choices if choices.pop("family_id", None) == str(family.id) else {}


def _create_transaction(family, member, data) -> str:
    """Registra o lançamento; despesa no cartão fica pendente na fatura."""
    common = {
        "family_id": family.id,
        "description": data["description"],
        "total_amount": data["amount"],
        "created_by_member_id": member.id,
        "splits": [SplitInput(category_id=data["category_id"], amount=data["amount"])],
    }
    if data["is_card_purchase"]:
        record_credit_card_installment_purchase(
            card_account_id=data["account_id"],
            total_installments=data["installments"],
            purchase_date=data["competence_date"],
            **common,
        )
        return "Compra registrada na fatura do cartão."

    record_income_or_expense(
        tx_type=data["tx_type"],
        account_id=data["account_id"],
        competence_date=data["competence_date"],
        **common,
    )
    return "Lançamento registrado."


def _transactions_page(family, transactions, number):
    """Página da lista, com os nomes da conta e da categoria de cada lançamento."""
    page = Paginator(
        transactions.prefetch_related("entries", "splits"), LIST_LIMIT
    ).get_page(number)
    page.object_list = rows = list(page.object_list)
    account_ids = {entry.account_id for tx in rows for entry in tx.entries.all()}
    category_ids = {split.category_id for tx in rows for split in tx.splits.all()}
    accounts = dict(
        Account.objects.filter(family_id=family.id, id__in=account_ids).values_list(
            "id", "name"
        )
    )
    categories = dict(
        Category.objects.filter(
            group__family_id=family.id, id__in=category_ids
        ).values_list("id", "name")
    )
    for tx in rows:
        # Em transferências, a conta de saída vem antes da de entrada.
        entries = sorted(tx.entries.all(), key=lambda entry: entry.amount)
        names = [accounts.get(entry.account_id) for entry in entries]
        tx.account_label = " → ".join(filter(None, names))
        names = [categories.get(split.category_id) for split in tx.splits.all()]
        tx.category_label = ", ".join(filter(None, names))
    return page


def _requested_type(request, accounts) -> dict:
    """Tipo escolhido no botão "+ Lançar"; valor desconhecido é ignorado."""
    kind = request.GET.get("novo")
    if kind == "receita":
        return {"tx_type": Transaction.Type.INCOME}
    if kind == "despesa":
        return {"tx_type": Transaction.Type.EXPENSE}
    if kind == "cartao":
        chosen = {"tx_type": Transaction.Type.EXPENSE}
        card = accounts.filter(type=Account.AccountType.CREDIT_CARD).first()
        return {**chosen, "account_id": card.id} if card else chosen
    return {}


def _requested_wish(request, family) -> Wish | None:
    """Item da lista "quero comprar" que a pessoa decidiu comprar agora."""
    raw_id = request.POST.get("wish_id") or request.GET.get("desejo")
    try:
        return Wish.objects.filter(
            id=raw_id, family_id=family.id, status=Wish.Status.WAITING
        ).first()
    except ValidationError:
        return None


def _wish_values(wish) -> dict:
    if wish is None:
        return {}
    return {
        "tx_type": Transaction.Type.EXPENSE,
        "description": wish.name,
        "amount": format_amount(wish.price),
        "category_id": wish.category_id,
    }


@login_required(login_url="/app/login/")
def transactions_view(request):
    """CRUD de Lançamentos (Receitas e Despesas) no /app/."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    today = timezone.localdate()
    accounts = _active_accounts(family).select_related("credit_card_config")
    categories = _active_categories(family)

    stale = request.method == "POST" and _is_stale_form(request, family)
    wish = _requested_wish(request, family)
    form = _build_form(
        request,
        TransactionForm,
        "create_tx",
        stale=stale,
        accounts=accounts,
        categories=categories,
        initial={
            "competence_date": today,
            **_pop_last_choices(request, family),
            **_requested_type(request, accounts),
            **_wish_values(wish),
        },
    )
    error = STALE_FORM if stale else None
    if request.method == "POST" and not stale:
        require_writer(request.user, family.id)
        if form.is_bound:
            is_first = not _has_transactions(family)
            if _save_form(request, form, partial(_create_transaction, family, member)):
                if wish:
                    decide(wish, Wish.Status.BOUGHT, today)
                    return redirect("web:app_wishes")
                if is_first:
                    return redirect("web:app_dashboard")
                # Facilita lançar vários itens em seguida.
                data = form.cleaned_data
                _remember_choices(
                    request,
                    family,
                    tx_type=data["tx_type"],
                    account_id=data["account_id"],
                    competence_date=data["competence_date"].isoformat(),
                )
                return redirect("web:app_transactions")
            error = form.summary

    filters = TransactionFilterForm(
        request.GET,
        accounts=Account.objects.filter(family_id=family.id).order_by("name"),
        categories=Category.objects.filter(group__family_id=family.id)
        .select_related("group")
        .order_by("group__name", "name"),
        today=today,
        auto_id="filtro_%s",
    )
    # Filtro inválido mostra o erro no campo e uma lista vazia, nunca a lista inteira.
    found = Transaction.objects.none()
    if filters.is_valid():
        chosen = filters.cleaned_data
        found = search_transactions(
            family_id=family.id,
            text=chosen["q"],
            tx_type=chosen["tipo"],
            is_open={"paga": False, "aberta": True}.get(chosen["situacao"]),
            account_id=chosen["conta"],
            category_id=chosen["categoria"],
            start=chosen["de"],
            end=chosen["ate"],
        )
    totals = None
    newest_first = ("-competence_date", "-created_at", "id")
    if filters.is_active:
        # Uma lista só, com os totais do resultado inteiro, e não só da página.
        listed = found.order_by(*newest_first)
        future = found.none()
        totals = {
            "income": sum_by_type(found, Transaction.Type.INCOME),
            "expense": sum_by_type(found, Transaction.Type.EXPENSE),
        }
    else:
        listed = found.filter(competence_date__lte=today).order_by(*newest_first)
        future = found.filter(competence_date__gt=today).order_by(
            "competence_date", "created_at", "id"
        )
    recent = _transactions_page(family, listed, request.GET.get("pagina"))
    upcoming = _transactions_page(family, future, request.GET.get("proximos"))

    return render(
        request,
        "web/lancamentos.html",
        {
            "family": family,
            "form": form,
            "wish": wish,
            "accounts": accounts,
            "categories": categories,
            "transactions": recent,
            "upcoming": upcoming,
            "filters": filters,
            "totals": totals,
            # Quem está procurando vê a lista antes do formulário.
            "browsing": not form.errors
            and not stale
            and (filters.is_active or recent.number > 1 or upcoming.number > 1),
            "can_write": can_write(member),
            "error": error,
        },
    )


def _create_transfer(request, family, member, accounts, data) -> None:
    """Registra a transferência e avisa se a conta de saída ficou negativa."""
    source = accounts[data["from_account_id"]]
    target = accounts[data["to_account_id"]]
    created = record_transfer_once(
        transaction_id=data["token"],
        family_id=family.id,
        from_account_id=source.id,
        to_account_id=target.id,
        description=data["description"],
        amount=data["amount"],
        competence_date=data["competence_date"],
        created_by_member_id=member.id,
    )
    summary = f"{format_brl(data['amount'])} de '{source.name}' para '{target.name}'"
    if created:
        messages.success(request, f"Transferência registrada: {summary}.")
    else:
        messages.info(request, f"Esta transferência já estava registrada: {summary}.")
    balance = _balance(source)
    if balance < 0:
        messages.warning(
            request, f"A conta '{source.name}' está negativa: {format_brl(balance)}."
        )


@login_required(login_url="/app/login/")
def transfer_view(request):
    """Move dinheiro entre contas da família, sem contar como receita ou despesa."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_writer(request.user, family.id)
    accounts = {str(a.id): a for a in list_cash_accounts(family.id).order_by("name")}
    for account in accounts.values():
        account.current_balance = _balance(account)

    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        TransferForm,
        "create_transfer",
        stale=stale,
        accounts=accounts.values(),
        initial={"token": uuid4(), "competence_date": timezone.localdate()},
    )
    error = STALE_FORM if stale else None
    if form.is_bound:
        try:
            if form.is_valid():
                _create_transfer(request, family, member, accounts, form.cleaned_data)
                return redirect("web:app_transactions")
        except ValidationError as exc:
            form.add_error(None, exc)
            if isinstance(exc, FormAlreadyUsedError):
                form.renew_token()
        form.focus_first_error()
        error = form.summary
    return render(
        request,
        "web/transferencia.html",
        {"family": family, "form": form, "accounts": accounts, "error": error},
    )


def _back_url(request, list_url) -> str:
    """Volta à lista como a pessoa a deixou; só aceita endereços da própria lista."""
    default = resolve_url(list_url)
    target = request.POST.get("next") or request.GET.get("next") or ""
    path, _, _ = target.partition("?")
    return target if path == default else default


def _removal_view(request, *, list_url, load, describe, remove):
    """Mostra o que será removido e só remove com o POST de confirmação.

    `load(family)` busca o item, `describe(item)` monta a página e
    `remove(family, item)` conclui e devolve a mensagem.
    """
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    back_url = _back_url(request, list_url)
    if request.method == "POST" and _is_stale_form(request, family):
        messages.error(request, STALE_FORM)
        return redirect(back_url)
    require_writer(request.user, family.id)
    item = load(family)
    try:
        if request.method == "POST":
            messages.success(request, remove(family, item))
            return redirect(back_url)
        context = describe(item)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(back_url)
    return render(
        request,
        "web/confirmar_exclusao.html",
        {"family": family, "back_url": back_url, **context},
    )


CHANGE_LABELS = {
    "tx_type": "Tipo",
    "account_id": "Conta",
    "category_id": "Categoria",
    "amount": "Valor",
    "description": "Descrição",
    "competence_date": "Data",
    "own_need": "Este gasto foi",
}


def _transaction_history(family, tx) -> list[dict]:
    """Alterações do lançamento, da mais nova à mais antiga, prontas para exibir."""
    changes = list(tx.changes.all())
    if not changes:
        return []
    names = {
        "member": FamilyMember.objects.filter(family=family).values_list(
            "id", "display_name"
        ),
        "account_id": Account.objects.filter(family_id=family.id).values_list(
            "id", "name"
        ),
        "category_id": Category.objects.filter(
            group__family_id=family.id
        ).values_list("id", "name"),
    }
    names = {
        kind: {str(key): name for key, name in rows} for kind, rows in names.items()
    }

    def show(field, value):
        if field in names:
            return names[field].get(value, "—")
        if field == "own_need":
            labels = {"ESSENTIAL": "Preciso", "SUPERFLUOUS": "Quero"}
            return labels.get(value, "Como a categoria")
        if field == "tx_type":
            return Transaction.Type(value).label
        if field == "amount":
            return format_brl(Decimal(value))
        if field == "competence_date":
            return f"{date.fromisoformat(value):%d/%m/%Y}"
        return value

    return [
        {
            "created_at": change.created_at,
            "author": names["member"].get(
                str(change.member_id), "Pessoa que saiu da família"
            ),
            "items": [
                {
                    "label": CHANGE_LABELS[item["field"]],
                    "old": show(item["field"], item["old"]),
                    "new": show(item["field"], item["new"]),
                }
                for item in change.items
            ],
        }
        for change in changes
    ]


def _edit_note(tx, fields) -> str:
    """Explica por que alguns campos não aparecem."""
    if tx.type == Transaction.Type.TRANSFER:
        if not tx.can_be_deleted:
            return "Este é o pagamento de uma fatura: só a descrição pode mudar."
        return (
            "Em transferências, só a descrição pode mudar. Para mudar as contas, o "
            "valor ou a data, exclua e registre de novo."
        )
    if not tx.can_be_deleted:
        return (
            "Esta compra está em uma fatura paga: só a descrição e a marca "
            "de preciso ou quero podem mudar."
        )
    if "category_id" not in fields:
        return (
            "Este lançamento está dividido entre categorias: valor e categoria não "
            "podem ser alterados aqui."
        )
    if tx.is_installment:
        return (
            "A mudança vale só para esta parcela. Valor e data são da compra inteira: "
            "para mudá-los, exclua as parcelas e registre a compra de novo."
        )
    if tx.statement_id is not None and tx.import_id is not None:
        return (
            "Esta compra veio da fatura do banco e continua nela, mesmo se a data mudar."
        )
    if tx.statement_id is not None:
        return (
            "Se a data mudar, a compra vai para a fatura certa. Para trocar o cartão, "
            "exclua e registre de novo."
        )
    return ""


def _edit_form(family, tx, data=None):
    """Formulário com os campos permitidos e as opções atuais, mesmo removidas."""
    current = get_editable_values(tx)
    own_accounts = Account.objects.filter(family_id=family.id)
    own_categories = Category.objects.filter(group__family_id=family.id)
    if "tx_type" not in current:
        own_categories = own_categories.filter(group__dimension=tx.type)
    return TransactionEditForm(
        data,
        current=current,
        accounts=own_accounts.filter(
            Q(is_active=True) | Q(id=current.get("account_id"))
        ).select_related("credit_card_config"),
        categories=own_categories.filter(
            Q(is_active=True) | Q(id=current.get("category_id"))
        ).select_related("group"),
    )


def _fixed_details(family, tx, fields) -> list[tuple[str, str]]:
    """Dados do lançamento que não podem ser alterados, só para conferência."""
    [row] = _transactions_page(
        family, Transaction.objects.filter(id=tx.id).order_by("id"), 1
    )
    details = {
        "tx_type": ("Tipo", tx.get_type_display()),
        "account_id": ("Conta", row.account_label),
        "category_id": ("Categoria", row.category_label),
        "amount": ("Valor", format_brl(tx.total_amount)),
        "competence_date": ("Data", f"{tx.competence_date:%d/%m/%Y}"),
    }
    return [
        detail for name, detail in details.items() if name not in fields and detail[1]
    ]


@login_required(login_url="/app/login/")
def edit_transaction_view(request, tx_id):
    """Edita um lançamento, dentro do que cada tipo permite."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    back_url = _back_url(request, "web:app_transactions")
    if request.method == "POST" and _is_stale_form(request, family):
        messages.error(request, STALE_FORM)
        return redirect(back_url)
    member = require_writer(request.user, family.id)
    own_transactions = Transaction.objects.filter(family_id=family.id)

    error = None
    form = None
    try:
        tx = own_transactions.get(id=tx_id)
        if request.method == "POST":
            if request.POST.get("version") != str(tx.version):
                raise EditConflictError()
            form = _edit_form(family, tx, request.POST)
            if form.is_valid():
                changed = update_transaction(
                    family_id=family.id,
                    transaction_id=tx.id,
                    version=tx.version,
                    member_id=member.id,
                    values=form.values,
                )
                messages.success(
                    request, "Lançamento alterado." if changed else "Nada foi alterado."
                )
                return redirect(back_url)
    except Transaction.DoesNotExist:
        context = {"back_url": back_url}
        return render(request, "web/lancamento_ausente.html", context, status=404)
    except EditConflictError as exc:
        error = exc.messages[0]
        form = None
        tx = get_object_or_404(own_transactions, id=tx_id)
    except ValidationError as exc:
        form.add_error(None, exc)
        tx = get_object_or_404(own_transactions, id=tx_id)

    if form is None:
        form = _edit_form(family, tx)
    elif form.errors:
        form.focus_first_error()
        error = form.summary
    fields = form.current.keys()
    return render(
        request,
        "web/lancamento_editar.html",
        {
            "family": family,
            "tx": tx,
            "form": form,
            "error": error,
            "note": _edit_note(tx, fields),
            "fixed": _fixed_details(family, tx, fields),
            "history": _transaction_history(family, tx),
            "back_url": back_url,
        },
    )


def _describe_transaction(tx) -> dict:
    if not tx.can_be_deleted:
        raise ValidationError(PAID_STATEMENT_MESSAGE)
    # Em transferências, a conta de saída vem antes da de entrada.
    account_ids = tx.entries.order_by("amount").values_list("account_id", flat=True)
    names = [Account.objects.get(id=account_id).name for account_id in account_ids]
    consequence = "O lançamento será apagado e não poderá ser recuperado."
    if tx.is_installment:
        consequence += " Só esta parcela será excluída; as outras continuam."
    if tx.type == Transaction.Type.TRANSFER:
        consequence += " O saldo das duas contas volta ao que era antes dela."
    return {
        "title": "Excluir lançamento",
        "submit_label": "Excluir",
        "details": [
            ("Descrição", tx.description),
            ("Valor", format_brl(tx.total_amount)),
            ("Data", f"{tx.competence_date:%d/%m/%Y}"),
            ("Conta", " → ".join(names)),
        ],
        "consequence": consequence,
    }


@login_required(login_url="/app/login/")
def delete_transaction_view(request, tx_id):
    """Confirma e exclui um lançamento."""

    def remove(family, tx):
        delete_transaction(family_id=family.id, transaction_id=tx.id)
        return "Lançamento excluído."

    return _removal_view(
        request,
        list_url="web:app_transactions",
        load=lambda family: get_object_or_404(
            Transaction, id=tx_id, family_id=family.id
        ),
        describe=_describe_transaction,
        remove=remove,
    )


def _deactivate(item) -> None:
    item.is_active = False
    item.save(update_fields=["is_active"])


def _describe_account(account) -> dict:
    consequence = (
        "A conta sai das listas e o saldo dela deixa de contar no painel. "
        "Os lançamentos já feitos continuam guardados."
    )
    if account.type == Account.AccountType.CREDIT_CARD:
        consequence += " As faturas em aberto continuam em Faturas a pagar."
    balance = _balance(account)
    return {
        "title": "Remover conta",
        "submit_label": "Remover",
        "details": [
            ("Nome", account.name),
            ("Tipo", account.get_type_display()),
            ("Saldo", format_brl(balance)),
        ],
        "consequence": consequence,
    }


@login_required(login_url="/app/login/")
def delete_account_view(request, account_id):
    """Confirma e retira uma conta das listas."""

    def remove(family, account):
        _deactivate(account)
        return f"Conta '{account.name}' removida."

    return _removal_view(
        request,
        list_url="web:app_accounts",
        load=lambda family: get_object_or_404(
            Account, id=account_id, family_id=family.id, is_active=True
        ),
        describe=_describe_account,
        remove=remove,
    )


def _describe_category(category) -> dict:
    return {
        "title": "Remover categoria",
        "submit_label": "Remover",
        "details": [
            ("Nome", category.name),
            ("Grupo", category.group.name),
            ("Tipo", category.group.get_dimension_display()),
        ],
        "consequence": (
            "A categoria sai das listas. Os lançamentos já feitos com ela continuam "
            "guardados."
        ),
    }


@login_required(login_url="/app/login/")
def delete_category_view(request, category_id):
    """Confirma e retira uma categoria das listas."""

    def remove(family, category):
        _deactivate(category)
        return f"Categoria '{category.name}' removida."

    return _removal_view(
        request,
        list_url="web:app_categories",
        load=lambda family: get_object_or_404(
            Category, id=category_id, group__family_id=family.id, is_active=True
        ),
        describe=_describe_category,
        remove=remove,
    )
