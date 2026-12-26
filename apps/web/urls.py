from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path
from django.views.generic import RedirectView, TemplateView

from apps.governance.forms import LoginForm

from .demo import enter_demo_view
from .import_views import import_detail_view, import_view, undo_import_view
from .daily_views import (
    buy_daily_view,
    daily_investment_view,
    daily_item_view,
    daily_view,
    delete_daily_entry_view,
    delete_daily_investment_view,
    delete_daily_view,
    edit_daily_entry_view,
    edit_daily_installment_view,
    edit_daily_view,
    move_daily_view,
)
from .dream_views import (
    delete_dream_view,
    delete_note_view,
    delete_step_view,
    dream_view,
    dreams_view,
    edit_dream_view,
    edit_note_view,
    edit_step_view,
    life_line_view,
    my_moment_view,
    panel_view,
)
from .gift_views import (
    buy_gift_view,
    delete_gift_date_view,
    delete_gift_view,
    edit_gift_date_view,
    edit_gift_view,
    gift_date_view,
    gifts_view,
)
from .invest_views import (
    asset_view,
    delete_asset_movement_view,
    delete_asset_value_view,
    delete_asset_view,
    edit_asset_view,
    goods_view,
    invest_view,
    investments_view,
)
from .my_data_views import (
    confirm_delete_me_view,
    delete_me_names_view,
    delete_me_view,
    download_my_data_view,
    my_data_view,
)
from .pillar_views import (
    annual_bills_view,
    bank_check_view,
    committed_income_view,
    cost_of_living_view,
    debts_view,
    delete_annual_bill_view,
    delete_debt_view,
    dismiss_tip_view,
    edit_annual_bill_view,
    edit_debt_view,
    month_summary_view,
    pay_annual_bill_view,
    pay_debt_view,
    reserve_view,
)
from .views import (
    ResetConfirmView,
    ResetRequestView,
    accept_invite_view,
    accounts_view,
    categories_view,
    confirm_view,
    dashboard,
    delete_account_view,
    delete_budget_view,
    delete_category_view,
    delete_goal_view,
    delete_transaction_view,
    edit_goal_view,
    edit_transaction_view,
    familia_view,
    gestor_dashboard,
    planning_view,
    plataforma_dashboard,
    register_view,
    resend_confirmation_view,
    select_family_view,
    suite_hub,
    transactions_view,
    transfer_view,
)
from .wish_views import (
    delete_wish_entry_view,
    delete_wish_path_view,
    delete_wish_view,
    edit_wish_entry_view,
    edit_wish_view,
    hour_value_view,
    old_wishes_view,
    wish_view,
    wishes_view,
)

app_name = "web"

GIFTS = "app/planejamento/presentes/"
gift_urls = [
    path(GIFTS, gifts_view, name="app_gifts"),
    path(f"{GIFTS}<uuid:date_id>/", gift_date_view, name="app_gift_date"),
    path(f"{GIFTS}<uuid:date_id>/editar/", edit_gift_date_view, name="app_edit_gift_date"),
    path(f"{GIFTS}<uuid:date_id>/tirar/", delete_gift_date_view, name="app_delete_gift_date"),
    path(f"{GIFTS}<uuid:date_id>/comprei/", buy_gift_view, name="app_buy_gift"),
    path(
        f"{GIFTS}<uuid:date_id>/<uuid:gift_id>/comprei/", buy_gift_view, name="app_buy_gift_idea"
    ),
    path(f"{GIFTS}<uuid:date_id>/<uuid:gift_id>/editar/", edit_gift_view, name="app_edit_gift"),
    path(
        f"{GIFTS}<uuid:date_id>/<uuid:gift_id>/excluir/", delete_gift_view, name="app_delete_gift"
    ),
]
WISHES = "app/sonhos/cofrinhos/"
wish_urls = [
    path(WISHES, wishes_view, name="app_wishes"),
    path(f"{WISHES}hora/", hour_value_view, name="app_hour_value"),
    path(f"{WISHES}<uuid:wish_id>/", wish_view, name="app_wish"),
    path(f"{WISHES}<uuid:wish_id>/editar/", edit_wish_view, name="app_edit_wish"),
    path(f"{WISHES}<uuid:wish_id>/excluir/", delete_wish_view, name="app_delete_wish"),
    path(
        f"{WISHES}<uuid:wish_id>/registros/<uuid:entry_id>/",
        edit_wish_entry_view,
        name="app_edit_wish_entry",
    ),
    path(
        f"{WISHES}<uuid:wish_id>/registros/<uuid:entry_id>/excluir/",
        delete_wish_entry_view,
        name="app_delete_wish_entry",
    ),
    path(
        f"{WISHES}<uuid:wish_id>/caminhos/<uuid:path_id>/excluir/",
        delete_wish_path_view,
        name="app_delete_wish_path",
    ),
]

DAILY = "app/sonhos/zona-de-combate/"
daily_urls = [
    path(DAILY, daily_view, name="app_daily"),
    path(f"{DAILY}<uuid:item_id>/", daily_item_view, name="app_daily_item"),
    path(f"{DAILY}<uuid:item_id>/editar/", edit_daily_view, name="app_edit_daily"),
    path(f"{DAILY}<uuid:item_id>/comprar/", buy_daily_view, name="app_buy_daily"),
    path(f"{DAILY}<uuid:item_id>/redirecionar/", move_daily_view, name="app_move_daily"),
    path(f"{DAILY}<uuid:item_id>/excluir/", delete_daily_view, name="app_delete_daily"),
    path(
        f"{DAILY}<uuid:item_id>/investimentos/novo/",
        daily_investment_view,
        name="app_add_daily_investment",
    ),
    path(
        f"{DAILY}<uuid:item_id>/investimentos/<uuid:investment_id>/",
        daily_investment_view,
        name="app_edit_daily_investment",
    ),
    path(
        f"{DAILY}<uuid:item_id>/investimentos/<uuid:investment_id>/excluir/",
        delete_daily_investment_view,
        name="app_delete_daily_investment",
    ),
    path(
        f"{DAILY}<uuid:item_id>/aportes/<uuid:installment_id>/",
        edit_daily_installment_view,
        name="app_edit_daily_installment",
    ),
    path(
        f"{DAILY}<uuid:item_id>/lancamentos/<uuid:entry_id>/",
        edit_daily_entry_view,
        name="app_edit_daily_entry",
    ),
    path(
        f"{DAILY}<uuid:item_id>/lancamentos/<uuid:entry_id>/excluir/",
        delete_daily_entry_view,
        name="app_delete_daily_entry",
    ),
]

urlpatterns = [
    *daily_urls,
    *wish_urls,
    *gift_urls,
    path("", RedirectView.as_view(pattern_name="web:suite", permanent=False), name="root"),
    path("suite/", suite_hub, name="suite"),
    # Portal 1: Financeiro (Usuário / Família)
    path("app/", dashboard, name="app_dashboard"),
    path(
        "app/login/",
        LoginView.as_view(
            template_name="web/login.html",
            authentication_form=LoginForm,
            next_page="web:app_dashboard",
            extra_context={"portal_subtitle": "Portal Financeiro"},
        ),
        name="app_login",
    ),
    path("app/demonstracao/", enter_demo_view, name="app_demo"),
    path("app/criar-conta/", register_view, name="app_register"),
    path(
        "app/confirmar/<str:uidb64>/<str:token>/", confirm_view, name="app_confirm"
    ),
    path(
        "app/reenviar-confirmacao/", resend_confirmation_view, name="app_resend"
    ),
    path("app/esqueci-senha/", ResetRequestView.as_view(), name="app_password_reset"),
    path(
        "app/esqueci-senha/enviado/",
        TemplateView.as_view(template_name="web/senha_enviada.html"),
        name="app_password_reset_sent",
    ),
    path(
        "app/senha-nova/<str:uidb64>/<str:token>/",
        ResetConfirmView.as_view(),
        name="app_password_reset_confirm",
    ),
    path("app/meus-dados/", my_data_view, name="app_my_data"),
    path("app/meus-dados/baixar/", download_my_data_view, name="app_download_my_data"),
    path("app/meus-dados/excluir/", delete_me_view, name="app_delete_me"),
    path("app/meus-dados/excluir/nomes/", delete_me_names_view, name="app_delete_me_names"),
    path(
        "app/meus-dados/excluir/confirmar/",
        confirm_delete_me_view,
        name="app_delete_me_confirm",
    ),
    path("app/contas/", accounts_view, name="app_accounts"),
    path("app/categorias/", categories_view, name="app_categories"),
    path("app/planejamento/", planning_view, name="app_planning"),
    path(
        "app/planejamento/custo-de-vida/", cost_of_living_view, name="app_cost_of_living"
    ),
    path("app/sonhos/", dreams_view, name="app_dreams"),
    path("app/sonhos/linha-da-vida/", life_line_view, name="app_lifeline"),
    path("app/sonhos/meu-momento/", my_moment_view, name="app_dream_moment"),
    path(
        "app/sonhos/meu-momento/<uuid:note_id>/editar/",
        edit_note_view,
        name="app_edit_dream_note",
    ),
    path(
        "app/sonhos/meu-momento/<uuid:note_id>/excluir/",
        delete_note_view,
        name="app_delete_dream_note",
    ),
    path("app/sonhos/painel/", panel_view, name="app_dream_panel"),
    path("app/sonhos/<uuid:dream_id>/", dream_view, name="app_dream"),
    path("app/sonhos/<uuid:dream_id>/editar/", edit_dream_view, name="app_edit_dream"),
    path("app/sonhos/<uuid:dream_id>/excluir/", delete_dream_view, name="app_delete_dream"),
    path(
        "app/sonhos/<uuid:dream_id>/etapas/<uuid:step_id>/editar/",
        edit_step_view,
        name="app_edit_dream_step",
    ),
    path(
        "app/sonhos/<uuid:dream_id>/etapas/<uuid:step_id>/excluir/",
        delete_step_view,
        name="app_delete_dream_step",
    ),
    path("app/planejamento/resumo/", month_summary_view, name="app_summary"),
    path("app/planejamento/conferir/", bank_check_view, name="app_bank_check"),
    path("app/planejamento/quero-comprar/", old_wishes_view, name="app_old_wishes"),
    path(
        "app/planejamento/quero-comprar/<uuid:wish_id>/", old_wishes_view, name="app_old_wish"
    ),
    path("app/planejamento/dividas/", debts_view, name="app_debts"),
    path("app/planejamento/dividas/<uuid:debt_id>/editar/", edit_debt_view, name="app_edit_debt"),
    path("app/planejamento/dividas/<uuid:debt_id>/pagar/", pay_debt_view, name="app_pay_debt"),
    path(
        "app/planejamento/dividas/<uuid:debt_id>/excluir/",
        delete_debt_view,
        name="app_delete_debt",
    ),
    path(
        "app/planejamento/renda-comprometida/",
        committed_income_view,
        name="app_committed_income",
    ),
    path("app/planejamento/investir/", invest_view, name="app_invest"),
    path("app/planejamento/investir/investimentos/", investments_view, name="app_investments"),
    path("app/planejamento/investir/bens/", goods_view, name="app_goods"),
    path("app/planejamento/investir/<uuid:asset_id>/", asset_view, name="app_asset"),
    path("app/planejamento/investir/<uuid:asset_id>/editar/", edit_asset_view, name="app_edit_asset"),
    path("app/planejamento/investir/<uuid:asset_id>/excluir/", delete_asset_view, name="app_delete_asset"),
    path(
        "app/planejamento/investir/<uuid:asset_id>/movimentos/<uuid:record_id>/excluir/",
        delete_asset_movement_view,
        name="app_delete_asset_movement",
    ),
    path(
        "app/planejamento/investir/<uuid:asset_id>/valores/<uuid:record_id>/excluir/",
        delete_asset_value_view,
        name="app_delete_asset_value",
    ),
    path("app/dica/<slug:key>/", dismiss_tip_view, name="app_dismiss_tip"),
    path("app/planejamento/reserva/", reserve_view, name="app_reserve"),
    path(
        "app/planejamento/contas-anuais/", annual_bills_view, name="app_annual_bills"
    ),
    path(
        "app/planejamento/contas-anuais/<uuid:bill_id>/editar/",
        edit_annual_bill_view,
        name="app_edit_annual_bill",
    ),
    path(
        "app/planejamento/contas-anuais/<uuid:bill_id>/pagar/",
        pay_annual_bill_view,
        name="app_pay_annual_bill",
    ),
    path(
        "app/planejamento/contas-anuais/<uuid:bill_id>/excluir/",
        delete_annual_bill_view,
        name="app_delete_annual_bill",
    ),
    path(
        "app/planejamento/orcamento/<uuid:budget_id>/remover/",
        delete_budget_view,
        name="app_delete_budget",
    ),
    path(
        "app/planejamento/meta/<uuid:goal_id>/editar/",
        edit_goal_view,
        name="app_edit_goal",
    ),
    path(
        "app/planejamento/meta/<uuid:goal_id>/excluir/",
        delete_goal_view,
        name="app_delete_goal",
    ),
    path("app/lancamentos/", transactions_view, name="app_transactions"),
    path("app/lancamentos/importar/", import_view, name="app_import"),
    path(
        "app/lancamentos/importar/<uuid:import_id>/",
        import_detail_view,
        name="app_import_detail",
    ),
    path(
        "app/lancamentos/importar/<uuid:import_id>/desfazer/",
        undo_import_view,
        name="app_undo_import",
    ),
    path("app/lancamentos/transferencia/", transfer_view, name="app_transfer"),
    path(
        "app/lancamentos/<uuid:tx_id>/editar/",
        edit_transaction_view,
        name="app_edit_transaction",
    ),
    path(
        "app/lancamentos/<uuid:tx_id>/excluir/",
        delete_transaction_view,
        name="app_delete_transaction",
    ),
    path(
        "app/contas/<uuid:account_id>/remover/",
        delete_account_view,
        name="app_delete_account",
    ),
    path(
        "app/categorias/<uuid:category_id>/remover/",
        delete_category_view,
        name="app_delete_category",
    ),
    path("app/familia/", familia_view, name="app_family"),
    path("app/familia/trocar/", select_family_view, name="app_select_family"),
    path("app/convite/<uuid:token>/", accept_invite_view, name="app_accept_invite"),
    path("app/logout/", LogoutView.as_view(next_page="web:suite"), name="app_logout"),
    # Portal 2: Gestor / Consultor
    path("gestor/", gestor_dashboard, name="gestor_dashboard"),
    path(
        "gestor/login/",
        LoginView.as_view(
            template_name="web/login.html",
            authentication_form=LoginForm,
            next_page="web:gestor_dashboard",
            extra_context={"portal_subtitle": "Portal do Gestor"},
        ),
        name="gestor_login",
    ),
    # Portal 3: Plataforma / Admin
    path("plataforma/", plataforma_dashboard, name="plataforma_dashboard"),
    # Compatibilidade com rotas anteriores
    path("dashboard/", RedirectView.as_view(pattern_name="web:app_dashboard", permanent=False), name="dashboard"),
    path("login/", RedirectView.as_view(pattern_name="web:app_login", permanent=False), name="login"),
    path("register/", RedirectView.as_view(pattern_name="web:app_register", permanent=False), name="register"),
    path("logout/", LogoutView.as_view(next_page="web:suite"), name="logout"),
]
