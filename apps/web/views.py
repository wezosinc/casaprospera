from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache

from apps.accounts.models import Account
from apps.accounts.services import ensure_accounts_in_family
from apps.catalog.models import Category, CategoryGroup
from apps.catalog.services import ensure_categories_in_family
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.governance.registration import (
    InvalidLinkError,
    confirm_registration,
    get_user_for_link,
    register_pending_user,
    resend_confirmation,
    send_confirmation,
)
from apps.governance.services import (
    can_write,
    ensure_invitation_for,
    require_admin,
    require_member,
    require_writer,
    validate_role,
)
from apps.ledger.models import Transaction
from apps.ledger.money import parse_amount
from apps.ledger.services import (
    SplitInput,
    get_settled_entries_sum,
    record_income_or_expense,
)
from apps.planning.services import get_budget_vs_actual
from apps.wealth.models import FinancialGoal
from apps.wealth.services import get_net_worth_summary
from .forms import UserRegisterForm


def suite_hub(request):
    """Entry Hub público de roteamento por perfil."""
    return render(request, "web/suite.html")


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
        if request.method == "POST":
            with transaction.atomic():
                user = confirm_registration(
                    uidb64=uidb64,
                    token=token,
                    password=request.POST.get("password") or "",
                )
                login(request, user)
            return redirect("web:app_dashboard")
        get_user_for_link(uidb64, token)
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


@login_required(login_url="/app/login/")
def dashboard(request):
    """Dashboard principal com as 6 visões gerenciais do weFinanceiro."""
    families = Family.objects.filter(members__user=request.user).distinct()
    selected_family = families.first()

    context = {
        "families": families,
        "family": selected_family,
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
                with transaction.atomic():
                    fam = Family.objects.create(name=name)
                    FamilyMember.objects.create(
                        family=fam,
                        user=request.user,
                        role=FamilyMember.Role.ADMIN,
                        display_name=request.user.first_name or request.user.username,
                    )
                message = f"Núcleo '{fam.name}' criado com sucesso."
        elif action == "invite_member":
            family_id = request.POST.get("family_id")
            email = (request.POST.get("email") or "").strip().lower()
            role = request.POST.get("role", FamilyMember.Role.MEMBER)
            fam = require_admin(request.user, family_id).family
            try:
                validate_role(role)
            except ValidationError as exc:
                error = exc.messages[0]
            if email and not error:
                inv = FamilyInvitation.objects.create(
                    family=fam,
                    email=email,
                    role=role,
                    invited_by=request.user,
                )
                message = f"Convite criado! Link: /app/convite/{inv.token}/"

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
            "message": message,
            "error": error,
        },
    )


@login_required(login_url="/app/login/")
def accept_invite_view(request, token):
    """Aceita um convite para participar de um núcleo financeiro."""
    inv = get_object_or_404(FamilyInvitation, token=token, accepted_at__isnull=True)
    ensure_invitation_for(request.user, inv)
    with transaction.atomic():
        FamilyMember.objects.get_or_create(
            family=inv.family,
            user=request.user,
            defaults={
                "role": inv.role,
                "display_name": request.user.first_name or request.user.username,
            },
        )
        inv.accepted_at = timezone.now()
        inv.save(update_fields=["accepted_at"])
    return redirect("web:app_dashboard")


@login_required(login_url="/app/login/")
def accounts_view(request):
    """CRUD de Contas e Meios Financeiros no /app/."""
    family = Family.objects.filter(members__user=request.user).first()
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    message = None
    error = None
    if request.method == "POST":
        require_writer(request.user, family.id)
        action = request.POST.get("action")
        if action == "create_account":
            name = (request.POST.get("name") or "").strip()
            acc_type = request.POST.get("type", Account.AccountType.CHECKING)
            initial = Decimal("0.00")
            try:
                initial = parse_amount(request.POST.get("initial_balance") or "0,00")
            except ValidationError as exc:
                error = exc.messages[0]
            if name and not error:
                Account.objects.create(
                    family_id=family.id,
                    name=name,
                    type=acc_type,
                    initial_balance=initial,
                )
                message = f"Conta '{name}' adicionada."
        elif action == "delete_account":
            acc = get_object_or_404(
                Account, id=request.POST.get("account_id"), family_id=family.id
            )
            acc.is_active = False
            acc.save(update_fields=["is_active"])
            message = f"Conta '{acc.name}' removida."

    accounts = []
    for acc in Account.objects.filter(family_id=family.id, is_active=True):
        acc.current_balance = acc.initial_balance + get_settled_entries_sum(acc.id)
        accounts.append(acc)

    return render(
        request,
        "web/contas.html",
        {
            "accounts": accounts,
            "message": message,
            "error": error,
            "can_write": can_write(member),
        },
    )


@login_required(login_url="/app/login/")
def categories_view(request):
    """CRUD de Grupos e Categorias no /app/."""
    family = Family.objects.filter(members__user=request.user).first()
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    message = None
    if request.method == "POST":
        require_writer(request.user, family.id)
        action = request.POST.get("action")
        if action == "create_group":
            name = (request.POST.get("name") or "").strip()
            dimension = request.POST.get("dimension", CategoryGroup.Dimension.EXPENSE)
            if name:
                CategoryGroup.objects.get_or_create(
                    family_id=family.id, dimension=dimension, name=name
                )
                message = f"Grupo '{name}' criado."
        elif action == "create_category":
            name = (request.POST.get("name") or "").strip()
            group = get_object_or_404(
                CategoryGroup, id=request.POST.get("group_id"), family_id=family.id
            )
            if name:
                Category.objects.get_or_create(group=group, name=name)
                message = f"Categoria '{name}' adicionada."
        elif action == "delete_category":
            cat = get_object_or_404(
                Category, id=request.POST.get("category_id"), group__family_id=family.id
            )
            cat.is_active = False
            cat.save(update_fields=["is_active"])
            message = f"Categoria '{cat.name}' removida."

    groups = CategoryGroup.objects.filter(family_id=family.id)
    categories = Category.objects.filter(
        group__family_id=family.id, is_active=True
    ).select_related("group")
    return render(
        request,
        "web/categorias.html",
        {
            "groups": groups,
            "categories": categories,
            "message": message,
            "can_write": can_write(member),
        },
    )


@login_required(login_url="/app/login/")
def transactions_view(request):
    """CRUD de Lançamentos (Receitas e Despesas) no /app/."""
    family = Family.objects.filter(members__user=request.user).first()
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    message = None
    error = None

    if request.method == "POST":
        require_writer(request.user, family.id)
        action = request.POST.get("action")
        if action == "create_tx":
            try:
                amount = parse_amount(request.POST.get("amount"))
                ensure_accounts_in_family(family.id, [request.POST.get("account_id")])
                ensure_categories_in_family(
                    family.id, [request.POST.get("category_id")]
                )
                record_income_or_expense(
                    family_id=family.id,
                    tx_type=request.POST.get("tx_type", Transaction.Type.EXPENSE),
                    account_id=request.POST.get("account_id"),
                    description=(request.POST.get("description") or "").strip(),
                    total_amount=amount,
                    competence_date=date.fromisoformat(
                        request.POST.get("competence_date")
                    ),
                    created_by_member_id=member.id,
                    splits=[
                        SplitInput(
                            category_id=request.POST.get("category_id"),
                            amount=amount,
                        )
                    ],
                )
                message = "Lançamento registrado."
            except (ValidationError, ValueError) as exc:
                error = " ".join(getattr(exc, "messages", [str(exc)]))
        elif action == "delete_tx":
            tx = get_object_or_404(
                Transaction, id=request.POST.get("tx_id"), family_id=family.id
            )
            tx.delete()
            message = "Lançamento excluído."

    accounts = Account.objects.filter(family_id=family.id, is_active=True)
    categories = Category.objects.filter(
        group__family_id=family.id, is_active=True
    ).select_related("group")
    transactions = Transaction.objects.filter(family_id=family.id).order_by(
        "-competence_date", "-created_at"
    )[:30]

    return render(
        request,
        "web/lancamentos.html",
        {
            "accounts": accounts,
            "categories": categories,
            "transactions": transactions,
            "today": timezone.localdate(),
            "can_write": can_write(member),
            "message": message,
            "error": error,
        },
    )
