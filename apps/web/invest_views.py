"""Patrimônio mês a mês, investimentos e outros bens."""

from functools import partial
from uuid import UUID

from django.contrib import messages
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.accounts.services import list_cash_accounts
from apps.dreams.models import Dream
from apps.governance.services import can_write, require_writer
from apps.ledger.money import format_brl
from apps.ledger.services import add_months
from apps.planning.summary import get_month_destination
from apps.wealth.history import get_net_worth_history
from apps.wealth.investments import (
    create_asset,
    delete_record,
    describe_asset,
    get_portfolio,
    list_assets,
    list_movement_options,
    record_movement,
    record_value,
)
from apps.wealth.models import Asset, AssetMovement, AssetValue, FinancialGoal

from .invest_forms import AssetMovementForm, AssetValueForm, GoodForm, InvestmentForm
from .pillar_views import _submit, family_page
from .views import _build_form, _is_stale_form, _removal_view

HISTORY_MONTHS = 12


@family_page
def invest_view(request, family, member):
    """Patrimônio de hoje e mês a mês, e o destino do que sobrou."""
    today = timezone.localdate()
    this_month = today.replace(day=1)
    history = get_net_worth_history(family.id, today)
    return render(
        request,
        "web/investir.html",
        {
            "family": family,
            "now": history[-1] if history else None,
            "start": history[0] if len(history) > 1 else None,
            "growth": history[-1].net - history[0].net if history else None,
            "history": history[-HISTORY_MONTHS:][::-1],
            "months": [
                get_month_destination(family.id, month)
                for month in (add_months(this_month, -1), this_month)
            ],
            "this_month": this_month,
        },
    )


def _investment_options(family, asset=None) -> dict:
    """Só metas e sonhos da família: um investimento é visto por todos."""
    dreams = Dream.objects.filter(family_id=family.id)
    if asset is None or asset.dream_id is None:
        dreams = dreams.filter(achieved_on__isnull=True)
    return {
        "accounts": list_cash_accounts(family.id).order_by("name"),
        "goals": FinancialGoal.objects.filter(family_id=family.id).order_by("name"),
        "dreams": dreams.order_by("target_year", "title"),
    }


def _get_purposes(family) -> dict:
    """Nome e endereço de cada destino possível, por tipo e id."""
    goals = FinancialGoal.objects.filter(family_id=family.id)
    dreams = Dream.objects.filter(family_id=family.id)
    return {goal.id: ("Meta", goal.name) for goal in goals} | {
        dream.id: ("Sonho", dream.title) for dream in dreams
    }


def _fill_investment(asset, data) -> None:
    for name in ("name", "kind", "institution", "liquidity", "available_from", "account_id", "code"):
        setattr(asset, name, data[name])
    target, _, raw_id = data["purpose"].partition(":")
    asset.goal_id = UUID(raw_id) if target == "goal" else None
    asset.dream_id = UUID(raw_id) if target == "dream" else None


def _was_created(family, data) -> bool:
    return Asset.objects.filter(id=data["token"], family_id=family.id).exists()


def _create_investment(family, data) -> str:
    if _was_created(family, data):
        return f"O investimento '{data['name']}' já estava cadastrado."
    asset = Asset(id=data["token"], family_id=family.id, type=Asset.AssetType.INVESTMENT)
    _fill_investment(asset, data)
    create_asset(
        asset,
        today=timezone.localdate(),
        applied=data["applied"],
        applied_on=data["applied_on"],
        value=data["value"],
    )
    return f"Investimento '{asset.name}' cadastrado."


@family_page
def investments_view(request, family, member):
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        InvestmentForm,
        "create_investment",
        stale=stale,
        initial={"applied_on": today},
        **_investment_options(family),
    )
    error = None
    if request.method == "POST":
        error = _submit(request, family, form, partial(_create_investment, family), stale=stale)
        if error is None:
            return redirect("web:app_investments")
    portfolio = get_portfolio(family.id, today)
    purposes = _get_purposes(family)
    return render(
        request,
        "web/investimentos.html",
        {
            "family": family,
            "can_write": can_write(member),
            "portfolio": portfolio,
            "views": [
                (view, purposes.get(view.asset.goal_id or view.asset.dream_id))
                for view in portfolio.open
            ],
            "goals": _compare_goals(family, portfolio),
            "form": form,
            "error": error,
        },
    )


def _compare_goals(family, portfolio) -> list[dict]:
    """Quanto do valor guardado de cada meta está em investimentos. Nada é somado."""
    totals = {}
    for view in portfolio.open:
        if goal_id := view.asset.goal_id:
            totals[goal_id] = totals.get(goal_id, 0) + view.value
    return [
        {
            "goal": goal,
            "linked": totals[goal.id],
            "is_over": totals[goal.id] > goal.current_amount,
        }
        for goal in FinancialGoal.objects.filter(
            family_id=family.id, id__in=totals
        ).order_by("name")
    ]


def _create_good(family, data) -> str:
    if _was_created(family, data):
        return f"'{data['name']}' já estava cadastrado."
    create_asset(
        Asset(id=data["token"], family_id=family.id, name=data["name"], type=data["type"]),
        today=timezone.localdate(),
        value=data["value"],
        value_on=data["value_on"],
    )
    return f"'{data['name']}' cadastrado."


@family_page
def goods_view(request, family, member):
    """Casa, carro e outros bens, com o valor que a família informar."""
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request, GoodForm, "create_good", stale=stale, initial={"value_on": today}
    )
    error = None
    if request.method == "POST":
        error = _submit(request, family, form, partial(_create_good, family), stale=stale)
        if error is None:
            return redirect("web:app_goods")
    goods = list_assets(family.id).exclude(type=Asset.AssetType.INVESTMENT)
    return render(
        request,
        "web/bens.html",
        {
            "family": family,
            "can_write": can_write(member),
            "views": [describe_asset(asset, today) for asset in goods],
            "total": goods.aggregate(total=Sum("current_value"))["total"] or 0,
            "form": form,
            "error": error,
        },
    )


def _get_asset(family, asset_id) -> Asset:
    return get_object_or_404(list_assets(family.id), id=asset_id)


def _list_url(asset) -> str:
    return "web:app_investments" if asset.is_investment else "web:app_goods"


@family_page
def asset_view(request, family, member, asset_id):
    """Um investimento ou bem: valor de cada data, movimentos e resultado."""
    asset = _get_asset(family, asset_id)
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    token = request.POST.get("token", "")
    if request.method == "POST" and not stale:
        require_writer(request.user, family.id)
        # Depois de um clique repetido, o lançamento escolhido já saiu da lista.
        if any(str(item.id) == token for item in asset.movements.all()):
            messages.info(request, "Este movimento já estava registrado.")
            return redirect("web:app_asset", asset.id)
    options = [
        (
            str(tx.id),
            f"{tx.competence_date:%d/%m/%Y} · {tx.description} · {format_brl(tx.total_amount)}",
        )
        for tx in list_movement_options(family.id, today)
    ]
    value_form = _build_form(
        request, AssetValueForm, "record_value", stale=stale, initial={"day": today}
    )
    movement_form = _build_form(
        request,
        AssetMovementForm,
        "record_movement",
        stale=stale,
        options=options,
        initial={"day": today},
    )
    ids = {"asset_id": asset.id, "family_id": family.id, "today": today}

    def save_value(data):
        record_value(**ids, day=data["day"], value=data["value"])
        return f"Valor de {data['day']:%d/%m/%Y} guardado: {format_brl(data['value'])}."

    def save_movement(data):
        data = dict(data)
        record_movement(movement_id=data.pop("token"), **ids, **data)
        return "Movimento registrado. Nenhum lançamento foi criado."

    error = None
    if request.method == "POST":
        is_movement = asset.is_investment and movement_form.is_bound
        form, save = (movement_form, save_movement) if is_movement else (value_form, save_value)
        error = _submit(request, family, form, save, stale=stale)
        if error is None:
            return redirect("web:app_asset", asset.id)
    account = None
    if asset.account_id:
        account = list_cash_accounts(family.id).filter(id=asset.account_id).first()
    return render(
        request,
        "web/bem.html",
        {
            "family": family,
            "can_write": can_write(member),
            "view": describe_asset(asset, today),
            "asset": asset,
            "purpose": _get_purposes(family).get(asset.goal_id or asset.dream_id),
            "account": account,
            "values": sorted(asset.values.all(), key=lambda v: v.date, reverse=True),
            "movements": sorted(
                asset.movements.all(), key=lambda m: (m.date, m.created_at), reverse=True
            ),
            "value_form": value_form,
            "movement_form": movement_form,
            "list_url": reverse(_list_url(asset)),
            "error": error,
        },
    )


def _save_good(asset, data) -> str:
    asset.name, asset.type = data["name"], data["type"]
    asset.save(update_fields=["name", "type"])
    return "Alterações salvas."


def _save_investment(asset, data) -> str:
    _fill_investment(asset, data)
    # Sem `updated_at` nem o valor: outra pessoa pode ter acabado de informar um novo.
    asset.save(
        update_fields=[
            "name", "kind", "institution", "liquidity", "available_from",
            "account_id", "code", "goal_id", "dream_id",
        ]
    )  # fmt: skip
    return "Alterações salvas."


@family_page
def edit_asset_view(request, family, member, asset_id):
    require_writer(request.user, family.id)
    asset = _get_asset(family, asset_id)
    initial = {"name": asset.name, "type": asset.type}
    form_class, save, options = GoodForm, _save_good, {}
    if asset.is_investment:
        form_class, save = InvestmentForm, _save_investment
        options = _investment_options(family, asset)
        purpose = f"goal:{asset.goal_id}" if asset.goal_id else ""
        initial |= {
            "kind": asset.kind,
            "institution": asset.institution,
            "code": asset.code,
            "liquidity": asset.liquidity,
            "available_from": asset.available_from,
            "account_id": asset.account_id,
            "purpose": f"dream:{asset.dream_id}" if asset.dream_id else purpose,
        }
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request, form_class, "edit_asset", stale=stale, initial=initial, editing=True, **options
    )
    error = None
    if request.method == "POST":
        error = _submit(request, family, form, partial(save, asset), stale=stale)
        if error is None:
            return redirect("web:app_asset", asset.id)
    return render(
        request,
        "web/sonho_form.html",
        {
            "family": family,
            "form": form,
            "form_action": "edit_asset",
            "error": error,
            "title": f"Alterar {asset.name}",
            "submit_label": "Salvar",
            "back_url": reverse("web:app_asset", args=[asset.id]),
        },
    )


@family_page
def delete_asset_view(request, family, member, asset_id):
    def remove(family, asset):
        asset.delete()
        return f"'{asset.name}' excluído."

    return _removal_view(
        request,
        list_url=_list_url(_get_asset(family, asset_id)),
        load=lambda family: _get_asset(family, asset_id),
        describe=lambda asset: {
            "title": "Excluir cadastro",
            "details": [("Nome", asset.name), ("Valor", format_brl(asset.current_value))],
            "consequence": "Apaga também os valores e movimentos dele, e muda o patrimônio dos "
            "meses passados. Os lançamentos continuam. Se foi vendido ou resgatado, prefira "
            "registrar o valor zero.",
            "submit_label": "Excluir cadastro",
        },
        remove=remove,
    )


def _delete_record_view(request, family, model, record_id, asset_id, describe):
    require_writer(request.user, family.id)
    url = reverse("web:app_asset", args=[_get_asset(family, asset_id).id])

    def remove(family, record):
        delete_record(record, timezone.localdate())
        return "Registro excluído."

    return _removal_view(
        request,
        list_url=url,
        load=lambda family: get_object_or_404(
            model, id=record_id, asset_id=asset_id, asset__family_id=family.id
        ),
        describe=lambda record: {
            "title": "Excluir registro",
            "details": describe(record),
            "consequence": "O valor e o resultado são calculados de novo. Nenhum lançamento muda.",
            "submit_label": "Excluir registro",
        },
        remove=remove,
    )


@family_page
def delete_asset_movement_view(request, family, member, asset_id, record_id):
    return _delete_record_view(
        request,
        family,
        AssetMovement,
        record_id,
        asset_id,
        lambda item: [
            (item.get_kind_display(), format_brl(item.amount)),
            ("Data", f"{item.date:%d/%m/%Y}"),
        ],
    )


@family_page
def delete_asset_value_view(request, family, member, asset_id, record_id):
    return _delete_record_view(
        request,
        family,
        AssetValue,
        record_id,
        asset_id,
        lambda item: [("Valor", format_brl(item.value)), ("Data", f"{item.date:%d/%m/%Y}")],
    )
