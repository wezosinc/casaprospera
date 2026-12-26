"""Demonstração pública: o que ela permite, a entrada sem senha e os limites."""

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

DEMO_USERNAME = "ana.demonstracao"

# Só estas páginas abrem na demonstração. Uma página nova nasce bloqueada.
ALLOWED_PAGES = frozenset(
    f"web:{name}"
    for name in (
        "root",
        "suite",
        "login",
        "logout",
        "dashboard",
        "app_login",
        "app_logout",
        "app_demo",
        "app_dashboard",
        "app_accounts",
        "app_delete_account",
        "app_categories",
        "app_delete_category",
        "app_planning",
        "app_dreams",
        "app_daily",
        "app_daily_item",
        "app_edit_daily",
        "app_buy_daily",
        "app_move_daily",
        "app_edit_daily_installment",
        "app_delete_daily",
        "app_add_daily_investment",
        "app_edit_daily_investment",
        "app_delete_daily_investment",
        "app_edit_daily_entry",
        "app_delete_daily_entry",
        "app_dream",
        "app_edit_dream",
        "app_delete_dream",
        "app_edit_dream_step",
        "app_delete_dream_step",
        "app_lifeline",
        "app_dream_moment",
        "app_edit_dream_note",
        "app_delete_dream_note",
        "app_dream_panel",
        "app_delete_budget",
        "app_cost_of_living",
        "app_reserve",
        "app_debts",
        "app_edit_debt",
        "app_pay_debt",
        "app_delete_debt",
        "app_committed_income",
        "app_hour_value",
        "app_summary",
        "app_bank_check",
        "app_gifts",
        "app_gift_date",
        "app_edit_gift_date",
        "app_delete_gift_date",
        "app_buy_gift",
        "app_buy_gift_idea",
        "app_edit_gift",
        "app_delete_gift",
        "app_wishes",
        "app_wish",
        "app_edit_wish",
        "app_delete_wish",
        "app_edit_wish_entry",
        "app_delete_wish_entry",
        "app_delete_wish_path",
        "app_old_wishes",
        "app_old_wish",
        "app_invest",
        "app_investments",
        "app_goods",
        "app_asset",
        "app_edit_asset",
        "app_delete_asset",
        "app_delete_asset_movement",
        "app_delete_asset_value",
        "app_annual_bills",
        "app_edit_annual_bill",
        "app_pay_annual_bill",
        "app_delete_annual_bill",
        "app_edit_goal",
        "app_delete_goal",
        "app_transactions",
        "app_transfer",
        "app_edit_transaction",
        "app_delete_transaction",
        "app_import",
        "app_import_detail",
        "app_undo_import",
        # Baixar funciona; a exclusão é só mostrada.
        "app_my_data",
        "app_download_my_data",
        "app_delete_me",
        "app_delete_me_names",
        "app_delete_me_confirm",
    )
)

# Continuam valendo com o limite de registros atingido.
ALWAYS_ALLOWED = frozenset({"web:app_demo", "web:app_logout", "web:logout"})
DELETE_PAGES = ("web:app_delete_", "web:app_undo_")

# O banco fica na memória: sem limite, um visitante poderia derrubar a página.
MAX_RECORDS = 10_000
COUNTED_APPS = (
    "accounts", "catalog", "ledger", "planning", "integrations", "wealth", "dreams", "daily",
    "gifts",
)  # fmt: skip


def count_records() -> int:
    return sum(
        model.objects.count()
        for label in COUNTED_APPS
        for model in apps.get_app_config(label).get_models()
    )


def _refuse(request, title, text):
    return render(
        request, "web/demo_bloqueado.html", {"title": title, "text": text}, status=403
    )


def _refuse_page(request):
    return _refuse(
        request,
        "Indisponível na demonstração",
        "Esta parte do sistema não pode ser usada na demonstração.",
    )


class DemoMiddleware:
    """Recusa no servidor o que a demonstração não oferece."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Recusado antes de o corpo ser lido: o arquivo ocuparia a memória.
        if request.content_type == "multipart/form-data":
            response = _refuse(
                request,
                "Envio de arquivos indisponível",
                "Na demonstração não é possível enviar arquivos. "
                "Em Importar extrato há arquivos de exemplo prontos.",
            )
        else:
            response = self.get_response(request)
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def process_view(self, request, view, args, kwargs):
        page = request.resolver_match.view_name
        if page not in ALLOWED_PAGES:
            return _refuse_page(request)
        if request.method != "POST":
            return None
        # A entrada é só pelo botão, sem usuário nem senha.
        if page == "web:app_login":
            return _refuse_page(request)
        if page in ALWAYS_ALLOWED or page.startswith(DELETE_PAGES):
            return None
        if count_records() >= MAX_RECORDS:
            return _refuse(
                request,
                "A demonstração está cheia",
                "Ela chegou ao limite de registros. Exclua algum lançamento ou volte "
                "mais tarde: os dados iniciais são recriados de tempos em tempos.",
            )
        return None


@require_POST
def enter_demo_view(request):
    """Entra com a pessoa inventada da demonstração."""
    if not settings.DEMO:
        raise Http404
    user = get_user_model().objects.get(username=DEMO_USERNAME)
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return redirect("web:app_dashboard")
