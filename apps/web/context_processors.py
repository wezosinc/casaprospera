from functools import cache

from django.conf import settings
from django.urls import reverse

from apps.accounts.models import Account
from apps.accounts.services import list_cash_accounts
from apps.governance.services import (
    can_write,
    list_invitations_for,
    list_memberships,
)

from .tips import get_tip


def discussions(request):
    """Disponibiliza o endereço de ajuda e sugestões em todas as páginas."""
    return {"discussions_url": settings.DISCUSSIONS_URL}


# Item do menu: endereço, nome, ícone e páginas que fazem parte dele.
SECTIONS = (
    (
        "app_dashboard",
        "Início",
        "M4 11 12 4l8 7v9h-5v-6H9v6H4z",
        ("app_dashboard",),
    ),
    (
        "app_transactions",
        "Lançamentos",
        "M4 6h16M4 12h16M4 18h10",
        (
            "app_transactions",
            "app_transfer",
            "app_import",
            "app_import_detail",
            "app_undo_import",
            "app_edit_transaction",
            "app_delete_transaction",
        ),
    ),
    (
        "app_accounts",
        "Contas e cartões",
        "M3 6h18v12H3zM3 10h18M7 15h4",
        ("app_accounts", "app_delete_account"),
    ),
    (
        "app_planning",
        "Planejamento",
        "M5 20V11M12 20V4M19 20v-6",
        (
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
            "app_edit_goal",
            "app_delete_goal",
            "app_categories",
            "app_delete_category",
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
        ),
    ),
)

# Planejamento: os sonhos e os quatro pilares que levam a eles (endereço, nome).
PILLARS = (
    (
        "Sonhos",
        (
            ("app_dreams", "Mapa dos sonhos"),
            ("app_daily", "Zona de combate"),
            ("app_wishes", "Cofrinhos"),
            ("app_lifeline", "Linha da vida"),
            ("app_dream_moment", "Meu momento"),
            ("app_dream_panel", "Painel"),
        ),
    ),
    (
        "Planejar",
        (
            ("app_planning", "Orçamento e metas"),
            ("app_reserve", "Reserva"),
            ("app_annual_bills", "Contas anuais"),
            ("app_gifts", "Aniversários e presentes"),
            ("app_categories", "Categorias"),
        ),
    ),
    (
        "Controlar",
        (("app_bank_check", "Conferir com o banco"), ("app_debts", "Dívidas")),
    ),
    (
        "Analisar",
        (
            ("app_summary", "Resumo do mês"),
            ("app_cost_of_living", "Custo de vida"),
            ("app_committed_income", "Renda comprometida"),
        ),
    ),
    (
        "Investir",
        (
            ("app_invest", "Patrimônio"),
            ("app_investments", "Investimentos"),
            ("app_goods", "Casa, carro e outros bens"),
        ),
    ),
)

# Páginas internas (alterar, pagar, excluir) que mantêm o pilar marcado.
INNER_PAGES = {
    "Sonhos": ("_dream", "_daily", "_wish"),
    "Planejar": ("annual_bill", "_gift"),
    "Controlar": ("_debt",),
    "Investir": ("_asset",),
}


def family_menu(request):
    """Dados do menu; só consulta o banco se o template usar."""

    @cache
    def build_family():
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        memberships = list_memberships(user)
        if not memberships:
            return None
        return {
            "current": memberships[0],
            "read_only": not can_write(memberships[0]),
            "members": sorted(memberships, key=lambda m: m.family.name.lower()),
        }

    @cache
    def build_nav():
        user = request.user
        page = request.resolver_match.url_name
        return {
            "items": [
                {
                    "url": f"web:{url}",
                    "label": label,
                    "icon": icon,
                    # "true" marca a seção quando a página é uma das internas.
                    "current": ("page" if page == url else "true")
                    if page in pages
                    else "",
                }
                for url, label, icon, pages in SECTIONS
            ],
            "pillars": _pillars(page),
            "section": "family" if page == "app_family" else "",
            "person": user.first_name or user.get_username(),
            "invitations": list_invitations_for(user),
            "new_transaction": _new_transaction_options(build_family()),
        }

    return {"family_menu": build_family, "app_nav": build_nav}


def _pillars(page) -> list[dict]:
    return [
        {
            "label": label,
            "url": f"web:{pages[0][0]}",
            "is_current": any(page == url for url, _ in pages)
            or any(part in page for part in INNER_PAGES.get(label, ())),
            "pages": [
                {"url": f"web:{url}", "label": name, "is_current": page == url}
                for url, name in pages
            ],
        }
        for label, pages in PILLARS
    ]


def _new_transaction_options(menu) -> list[dict]:
    """O que a pessoa pode lançar na família atual; vazio para quem só visualiza."""
    if menu is None or menu["read_only"]:
        return []
    form = reverse("web:app_transactions") + "?novo={}#novo"
    options = [
        {"url": form.format("despesa"), "label": "Despesa"},
        {"url": form.format("receita"), "label": "Receita"},
    ]
    family_id = menu["current"].family_id
    if Account.objects.filter(
        family_id=family_id, type=Account.AccountType.CREDIT_CARD, is_active=True
    ).exists():
        options.append({"url": form.format("cartao"), "label": "Compra no cartão"})
    cash_accounts = list_cash_accounts(family_id).count()
    if cash_accounts > 1:
        options.append({"url": reverse("web:app_transfer"), "label": "Transferência"})
    if cash_accounts:
        options.append({"url": reverse("web:app_import"), "label": "Importar extrato ou fatura"})
    return options


def tip(request):
    """Dica da página atual; só consulta o banco se o template usar."""

    @cache
    def build():
        # Na demonstração a conta é de todos: dispensar tiraria a dica dos outros.
        match = request.resolver_match
        if match is None or not request.user.is_authenticated:
            return None
        return get_tip(request.user, match.url_name)

    return {"tip": build}


def demo(request):
    """Indica às páginas que esta é a demonstração pública."""
    return {"is_demo": settings.DEMO}


def app_version(request):
    """Edição e versão técnica mostradas no rodapé."""
    return {
        "app_edition": settings.APP_EDITION,
        "app_version": settings.APP_VERSION,
    }
