from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.contrib.auth.decorators import login_required, user_passes_test
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Sum
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts.models import Account
from apps.accounts.services import (
    configure_credit_card,
    ensure_accounts_in_family,
    ensure_payment_account,
    parse_day,
)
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
    accept_invitation,
    can_open_api_docs,
    can_write,
    cancel_invitation,
    create_invitation,
    ensure_invitation_for,
    get_current_family,
    require_admin,
    require_member,
    require_writer,
    select_family,
)
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.money import format_brl, parse_amount, to_cents
from apps.ledger.services import (
    PAID_STATEMENT_MESSAGE,
    SplitInput,
    delete_transaction,
    get_settled_entries_sum,
    list_open_statements,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
    record_income_or_expense,
)
from apps.planning.services import get_budget_vs_actual
from apps.wealth.models import FinancialGoal
from apps.wealth.services import get_net_worth_summary
from .forms import UserRegisterForm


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
    selected_family = get_current_family(request.user)

    context = {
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
                message = (
                    f"Núcleo '{fam.name}' criado com sucesso. "
                    "Para usá-lo, escolha-o no menu e clique em Trocar."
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


def _parse_date(raw) -> date:
    try:
        return date.fromisoformat(raw or "")
    except ValueError as exc:
        raise ValidationError("Data inválida.") from exc


def _parse_installments(raw) -> int:
    text = (raw or "1").strip()
    if not text.isdecimal() or not 1 <= int(text) <= 120:
        raise ValidationError("O número de parcelas deve ser de 1 a 120.")
    return int(text)


def _card_config_from(post) -> dict:
    """Lê fechamento, vencimento e limite do cartão no formulário."""
    return {
        "closing_day": parse_day(post.get("closing_day"), "Dia de fechamento"),
        "due_day": parse_day(post.get("due_day"), "Dia de vencimento"),
        "limit_amount": parse_amount(post.get("limit_amount") or "0,00"),
    }


def _create_account(family, post) -> str:
    name = (post.get("name") or "").strip()
    acc_type = post.get("type", Account.AccountType.CHECKING)
    if not name:
        raise ValidationError("Informe o nome da conta.")
    if acc_type not in Account.AccountType.values:
        raise ValidationError("Tipo de conta inválido.")
    initial = parse_amount(post.get("initial_balance") or "0,00")
    is_card = acc_type == Account.AccountType.CREDIT_CARD
    config = _card_config_from(post) if is_card else None
    with transaction.atomic():
        account = Account.objects.create(
            family_id=family.id, name=name, type=acc_type, initial_balance=initial
        )
        if config:
            configure_credit_card(account=account, **config)
    return f"Conta '{name}' adicionada."


def _configure_card(family, post) -> str:
    account = get_object_or_404(
        Account, id=post.get("account_id"), family_id=family.id, is_active=True
    )
    configure_credit_card(account=account, **_card_config_from(post))
    return f"Cartão '{account.name}' configurado."


def _pay_statement(family, member, post) -> str:
    statement = get_object_or_404(
        CreditCardStatement,
        id=post.get("statement_id"),
        account_id__in=Account.objects.filter(
            family_id=family.id, type=Account.AccountType.CREDIT_CARD
        ).values("id"),
    )
    from_account_id = post.get("from_account_id")
    ensure_payment_account(family.id, from_account_id)
    payment = pay_credit_card_statement(
        family_id=family.id,
        statement_id=statement.id,
        from_account_id=from_account_id,
        payment_date=_parse_date(post.get("payment_date")),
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

    message = None
    error = None
    if request.method == "POST" and _is_stale_form(request, family):
        error = STALE_FORM
    elif request.method == "POST":
        require_writer(request.user, family.id)
        action = request.POST.get("action")
        try:
            if action == "create_account":
                message = _create_account(family, request.POST)
            elif action == "configure_card":
                message = _configure_card(family, request.POST)
            elif action == "pay_statement":
                message = _pay_statement(family, member, request.POST)
        except ValidationError as exc:
            error = " ".join(exc.messages)

    is_card = Q(type=Account.AccountType.CREDIT_CARD)
    family_accounts = Account.objects.filter(family_id=family.id)
    active_accounts = family_accounts.filter(is_active=True)
    accounts = []
    for acc in active_accounts:
        acc.current_balance = acc.initial_balance + get_settled_entries_sum(acc.id)
        accounts.append(acc)

    # Inclui cartões removidos: a dívida deles continua existindo.
    card_names = dict(family_accounts.filter(is_card).values_list("id", "name"))
    statements = list_open_statements(card_names)
    for statement in statements:
        statement.card_name = card_names[statement.account_id]

    return render(
        request,
        "web/contas.html",
        {
            "family": family,
            "accounts": accounts,
            "unconfigured_cards": active_accounts.filter(
                is_card, credit_card_config__isnull=True
            ),
            "statements": statements,
            "payment_accounts": active_accounts.exclude(is_card),
            "today": timezone.localdate(),
            "message": message,
            "error": error,
            "can_write": can_write(member),
        },
    )


@login_required(login_url="/app/login/")
def categories_view(request):
    """CRUD de Grupos e Categorias no /app/."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    message = None
    error = None
    if request.method == "POST" and _is_stale_form(request, family):
        error = STALE_FORM
    elif request.method == "POST":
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
            "family": family,
            "message": message,
            "error": error,
            "can_write": can_write(member),
        },
    )


LIST_LIMIT = 30


def _create_transaction(family, member, post) -> str:
    """Registra o lançamento; despesa no cartão fica pendente na fatura."""
    amount = parse_amount(post.get("amount"))
    account_id = post.get("account_id")
    category_id = post.get("category_id")
    tx_type = post.get("tx_type", Transaction.Type.EXPENSE)
    ensure_accounts_in_family(family.id, [account_id])
    ensure_categories_in_family(family.id, [category_id])
    common = {
        "family_id": family.id,
        "description": (post.get("description") or "").strip(),
        "total_amount": amount,
        "created_by_member_id": member.id,
        "splits": [SplitInput(category_id=category_id, amount=amount)],
    }
    day = _parse_date(post.get("competence_date"))

    account = Account.objects.get(id=account_id)
    is_card = account.type == Account.AccountType.CREDIT_CARD
    if is_card and tx_type == Transaction.Type.EXPENSE:
        if not hasattr(account, "credit_card_config"):
            raise ValidationError(
                f"O cartão '{account.name}' ainda não tem os dias de fechamento e "
                "vencimento. Informe-os na página Contas e lance a compra de novo."
            )
        record_credit_card_installment_purchase(
            card_account_id=account.id,
            total_installments=_parse_installments(post.get("installments")),
            purchase_date=day,
            **common,
        )
        return "Compra registrada na fatura do cartão."

    record_income_or_expense(
        tx_type=tx_type, account_id=account.id, competence_date=day, **common
    )
    return "Lançamento registrado."


@login_required(login_url="/app/login/")
def transactions_view(request):
    """CRUD de Lançamentos (Receitas e Despesas) no /app/."""
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    member = require_member(request.user, family.id)

    message = None
    error = None

    if request.method == "POST" and _is_stale_form(request, family):
        error = STALE_FORM
    elif request.method == "POST":
        require_writer(request.user, family.id)
        action = request.POST.get("action")
        if action == "create_tx":
            try:
                message = _create_transaction(family, member, request.POST)
            except (ValidationError, ValueError) as exc:
                error = " ".join(getattr(exc, "messages", [str(exc)]))

    accounts = Account.objects.filter(family_id=family.id, is_active=True)
    categories = Category.objects.filter(
        group__family_id=family.id, is_active=True
    ).select_related("group")
    today = timezone.localdate()
    family_transactions = Transaction.objects.filter(family_id=family.id)
    upcoming = family_transactions.filter(competence_date__gt=today)

    return render(
        request,
        "web/lancamentos.html",
        {
            "family": family,
            "accounts": accounts,
            "categories": categories,
            "transactions": family_transactions.filter(
                competence_date__lte=today
            ).order_by("-competence_date", "-created_at")[:LIST_LIMIT],
            "upcoming": upcoming.order_by("competence_date", "created_at")[:LIST_LIMIT],
            "upcoming_count": upcoming.count(),
            "today": today,
            "can_write": can_write(member),
            "message": message,
            "error": error,
        },
    )


def _removal_view(request, *, list_url, load, describe, remove):
    """Mostra o que será removido e só remove com o POST de confirmação.

    `load(family)` busca o item, `describe(item)` monta a página e
    `remove(family, item)` conclui e devolve a mensagem.
    """
    family = get_current_family(request.user)
    if not family:
        return redirect("web:app_family")
    if request.method == "POST" and _is_stale_form(request, family):
        messages.error(request, STALE_FORM)
        return redirect(list_url)
    require_writer(request.user, family.id)
    item = load(family)
    try:
        if request.method == "POST":
            messages.success(request, remove(family, item))
            return redirect(list_url)
        context = describe(item)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect(list_url)
    return render(
        request,
        "web/confirmar_exclusao.html",
        {"family": family, "list_url": list_url, **context},
    )


def _describe_transaction(tx) -> dict:
    if not tx.can_be_deleted:
        raise ValidationError(PAID_STATEMENT_MESSAGE)
    account_ids = tx.entries.values("account_id")
    names = Account.objects.filter(id__in=account_ids).values_list("name", flat=True)
    consequence = "O lançamento será apagado e não poderá ser recuperado."
    if tx.installment_plan and tx.installment_plan.total_installments > 1:
        consequence += " Só esta parcela será excluída; as outras continuam."
    return {
        "title": "Excluir lançamento",
        "submit_label": "Excluir",
        "details": [
            ("Descrição", tx.description),
            ("Valor", format_brl(tx.total_amount)),
            ("Data", f"{tx.competence_date:%d/%m/%Y}"),
            ("Conta", ", ".join(names)),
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
    balance = account.initial_balance + get_settled_entries_sum(account.id)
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
