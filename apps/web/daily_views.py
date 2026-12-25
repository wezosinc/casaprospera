"""Telas da Zona de combate."""

from datetime import timedelta
from functools import partial

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.accounts.services import list_cash_accounts
from apps.daily.models import DailyEntry, DailyInvestment, DailyItem
from apps.daily.services import (
    buy_item,
    can_hide,
    check_day,
    delete_entry,
    delete_investment,
    describe_items,
    get_difference,
    list_months,
    require_change,
    save_entry,
    save_investment,
    save_item,
    undo_purchase,
    update_value,
    visible_items,
)
from apps.governance.services import can_write
from apps.ledger.models import Transaction
from apps.ledger.money import format_amount, format_brl
from apps.wealth.investments import list_assets
from apps.wealth.models import Asset

from .daily_forms import (
    NEW_VALUE,
    DailyEntryForm,
    DailyInvestmentForm,
    DailyItemForm,
    DailyPurchaseForm,
)
from .dream_views import _render_form, _submit
from .pillar_views import family_page
from .views import STALE_FORM, _build_form, _is_stale_form

ITEM_FIELDS = ("name", "price", "wanted_on", "icon", "color")
INVESTMENT_FIELDS = ("name", "place", "note", "account_id", "asset_id")


def _get_view(request, family, member, item_id):
    """O item, só se esta pessoa pode vê-lo; o de outra pessoa é 404."""
    item = get_object_or_404(visible_items(request.user, family.id), id=item_id)
    today = timezone.localdate()
    return describe_items([item], user=request.user, member=member, today=today)[0]


def _get_changeable(request, family, member, item_id):
    view = _get_view(request, family, member, item_id)
    require_change(view.item, request.user, member)
    return view


def _item_url(item) -> str:
    return reverse("web:app_daily_item", args=[item.id])


def _is_stale(request, family) -> bool:
    return request.method == "POST" and _is_stale_form(request, family)


@transaction.atomic
def _save_item(request, member, item, data) -> str:
    is_new = item is None
    if is_new and visible_items(request.user, member.family_id).filter(id=data["token"]).exists():
        return f"'{data['name']}' já estava na Zona de combate."
    item = item or DailyItem(id=data["token"])
    for name in ITEM_FIELDS:
        setattr(item, name, data[name])
    save_item(item, shared=data["scope"] == "family", user=request.user, member=member)
    if is_new:
        DailyInvestment.objects.create(item=item, name=data["investment"])
    return f"'{item.name}' {'está na Zona de combate' if is_new else 'alterado'}."


@family_page
def daily_view(request, family, member):
    stale = _is_stale(request, family)
    form = _build_form(
        request, DailyItemForm, "create_item", stale=stale, can_share=can_write(member)
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_item, request, member, None), stale=stale)
        if error is None:
            return redirect("web:app_daily")
    views = describe_items(
        visible_items(request.user, family.id),
        user=request.user,
        member=member,
        today=timezone.localdate(),
    )
    return render(
        request,
        "web/zona_de_combate.html",
        {
            "family": family,
            "form": form,
            "error": error,
            "views": [view for view in views if not view.item.bought_on],
            "bought": [view for view in views if view.item.bought_on],
        },
    )


def _add_entry(entry, data) -> str:
    entry.kind, entry.amount = data["kind"], data["amount"]
    if not save_entry(entry, timezone.localdate()):
        return "Este lançamento já estava registrado."
    return f"{entry.get_kind_display()} {format_brl(entry.amount)}. Lançado."


def _update_value(request, family, view, form, entry):
    """Mostra o ganho ou a perda e só grava com a confirmação. Devolve a resposta."""
    back = redirect(_item_url(view.item))
    if entry.investment.entries.filter(id=entry.id).exists():
        messages.success(request, "Este lançamento já estava registrado.")
        return back
    difference = get_difference(entry.investment, entry.new_value, entry.date)
    if not difference:
        messages.info(request, "O total é o mesmo que já estava aqui. Nada foi lançado.")
        return back
    if request.POST.get("action") == "confirm_value":
        if request.POST.get("expected") == str(difference) and update_value(
            entry, expected=difference, today=timezone.localdate()
        ):
            messages.success(
                request, f"{entry.get_kind_display()} {format_brl(entry.amount)}. Lançado."
            )
            return back
        messages.info(request, "Houve outro lançamento. Confira a diferença de novo.")
    return render(
        request,
        "web/zona_de_combate_valor.html",
        {
            "family": family,
            "item": view.item,
            "form": form,
            "investment": entry.investment,
            "day": entry.date,
            "before": entry.new_value - difference,
            "after": entry.new_value,
            "difference": difference,
        },
    )


@family_page
def daily_item_view(request, family, member, item_id):
    """O cartão aberto: lançar, ver o total, os meses e o histórico."""
    view = _get_view(request, family, member, item_id)
    stale = _is_stale(request, family)
    action = request.POST.get("action")
    form = None
    if view.open_investments:
        form = _build_form(
            request,
            DailyEntryForm,
            action if action == "confirm_value" else "add_entry",
            stale=stale,
            initial={"date": timezone.localdate()},
            investments=view.open_investments,
        )
    error = None
    if request.method == "POST":
        require_change(view.item, request.user, member)
        if stale:
            error = STALE_FORM
        elif action == "undo_purchase":
            undo_purchase(view.item.id)
            messages.success(request, f"'{view.item.name}' voltou para a Zona de combate.")
            return redirect(_item_url(view.item))
        elif form is None:
            return redirect(_item_url(view.item))
        elif form.is_bound and form.is_valid():
            data = form.cleaned_data
            entry = DailyEntry(
                id=data["token"],
                investment=next(
                    i for i in view.open_investments if i.id == data["investment_id"]
                ),
                date=data["date"],
                note=data["note"],
            )
            if data["kind"] == NEW_VALUE:
                entry.new_value = data["amount"]
                try:
                    check_day(entry.date, timezone.localdate())
                    return _update_value(request, family, view, form, entry)
                except ValidationError as exc:
                    form.add_error(None, exc)
                    form.focus_first_error()
                    error = form.summary
            else:
                error = _submit(request, form, partial(_add_entry, entry), stale=False)
                if error is None:
                    return redirect(_item_url(view.item))
        else:
            form.focus_first_error()
            error = form.summary
    expense = None
    if view.item.transaction_id:
        expense = Transaction.objects.filter(
            id=view.item.transaction_id, family_id=family.id
        ).first()
    return render(
        request,
        "web/zona_de_combate_item.html",
        {
            "family": family,
            "view": view,
            "item": view.item,
            "form": form,
            "error": error,
            "months": list_months(view.entries),
            "expense": expense,
        },
    )


@family_page
def edit_daily_view(request, family, member, item_id):
    item = _get_changeable(request, family, member, item_id).item
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        DailyItemForm,
        "edit_item",
        stale=stale,
        initial={
            **{name: getattr(item, name) for name in ITEM_FIELDS},
            "price": format_amount(item.price),
            "scope": "person" if item.is_private else "family",
        },
        can_share=can_write(member),
        can_hide=can_hide(item, request.user),
        editing=True,
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_item, request, member, item), stale=stale)
        if error is None:
            return redirect(_item_url(item))
    return _render_form(
        request, family, form, error,
        action="edit_item", title=f"Alterar {item.name}", back_url=_item_url(item),
    )  # fmt: skip


def _save_investment(item, investment, data) -> str:
    is_new = investment is None
    if is_new and item.investments.filter(id=data["token"]).exists():
        return f"'{data['name']}' já estava aqui."
    investment = investment or DailyInvestment(id=data["token"], item=item)
    for name in INVESTMENT_FIELDS:
        setattr(investment, name, data[name])
    save_investment(investment)
    return f"'{investment.name}' {'adicionado' if is_new else 'alterado'}."


@family_page
def daily_investment_view(request, family, member, item_id, investment_id=None):
    """Adiciona ou altera um investimento do item."""
    item = _get_changeable(request, family, member, item_id).item
    investment = None
    if investment_id:
        investment = get_object_or_404(item.investments, id=investment_id)
    initial = {name: getattr(investment, name) for name in INVESTMENT_FIELDS} if investment else {}
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        DailyInvestmentForm,
        "save_investment",
        stale=stale,
        initial=initial,
        accounts=list_cash_accounts(family.id).order_by("name"),
        assets=list_assets(family.id).filter(type=Asset.AssetType.INVESTMENT),
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_investment, item, investment), stale=stale)
        if error is None:
            return redirect(_item_url(item))
    return _render_form(
        request, family, form, error,
        action="save_investment",
        title=f"Alterar {investment.name}" if investment else "Outro investimento",
        back_url=_item_url(item),
    )  # fmt: skip


def _change_entry(entry, data) -> str:
    for name in ("kind", "amount", "date", "note", "investment_id"):
        setattr(entry, name, data[name])
    save_entry(entry, timezone.localdate())
    return "Lançamento alterado."


def _get_entry(view, entry_id) -> DailyEntry:
    """A retirada feita pela compra só sai desfazendo a compra."""
    return get_object_or_404(
        DailyEntry, id=entry_id, investment__item=view.item, is_purchase=False
    )


@family_page
def edit_daily_entry_view(request, family, member, item_id, entry_id):
    view = _get_changeable(request, family, member, item_id)
    entry = _get_entry(view, entry_id)
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        DailyEntryForm,
        "edit_entry",
        stale=stale,
        initial={
            "kind": entry.kind,
            "amount": format_amount(entry.amount),
            "date": entry.date,
            "note": entry.note,
            "investment_id": entry.investment_id,
        },
        # Muda de investimento só excluindo e lançando de novo.
        investments=[entry.investment],
        editing=True,
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_change_entry, entry), stale=stale)
        if error is None:
            return redirect(_item_url(view.item))
    return _render_form(
        request, family, form, error,
        action="edit_entry", title="Alterar lançamento", back_url=_item_url(view.item),
    )  # fmt: skip


@family_page
def buy_daily_view(request, family, member, item_id):
    """Marca como comprado: quando, quanto usou e, se quiser, a despesa já lançada."""
    view = _get_changeable(request, family, member, item_id)
    item, today = view.item, timezone.localdate()
    if item.bought_on:
        return redirect(_item_url(item))
    expenses = Transaction.objects.filter(
        family_id=family.id,
        type=Transaction.Type.EXPENSE,
        competence_date__range=(today - timedelta(days=90), today),
    ).order_by("-competence_date", "-created_at", "id")[:60]
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        DailyPurchaseForm,
        "buy_item",
        stale=stale,
        initial={"day": today, "used": format_amount(max(min(view.value, item.price), 0))},
        expenses=[
            (
                str(tx.id),
                f"{tx.competence_date:%d/%m/%Y} · {tx.description} · {format_brl(tx.total_amount)}",
            )
            for tx in expenses
        ],
    )

    def save(data):
        buy_item(
            item.id,
            day=data["day"],
            used=data["used"],
            transaction_id=data["transaction_id"],
            linked_value=sum(v.value for v in view.investments if v.asset),
            today=today,
        )
        return f"Comprado: {item.name}. Parabéns! Está na sua linha da vida."

    error = None
    if request.method == "POST":
        error = _submit(request, form, save, stale=stale)
        if error is None:
            return redirect(_item_url(item))
    return _render_form(
        request, family, form, error,
        action="buy_item", title=f"Comprei: {item.name}", back_url=_item_url(item),
    )  # fmt: skip


def _confirm(request, family, *, delete, back_url, done_url, text, **context):
    if request.method == "POST":
        if _is_stale_form(request, family):
            messages.error(request, STALE_FORM)
            return redirect(back_url)
        try:
            delete()
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
            return redirect(back_url)
        messages.success(request, text)
        return redirect(done_url)
    return render(
        request,
        "web/confirmar_exclusao.html",
        {"family": family, "back_url": back_url, **context},
    )


@family_page
def delete_daily_view(request, family, member, item_id):
    view = _get_changeable(request, family, member, item_id)
    return _confirm(
        request,
        family,
        delete=view.item.delete,
        back_url=_item_url(view.item),
        done_url=reverse("web:app_daily"),
        text=f"'{view.item.name}' excluído.",
        title="Excluir da Zona de combate",
        details=[("Item", view.item.name), ("Lançamentos", len(view.entries))],
        consequence="Os investimentos e lançamentos dele na Zona de combate são apagados de vez.",
        submit_label="Excluir da Zona de combate",
    )


@family_page
def delete_daily_investment_view(request, family, member, item_id, investment_id):
    view = _get_changeable(request, family, member, item_id)
    investment = get_object_or_404(view.item.investments, id=investment_id)
    return _confirm(
        request,
        family,
        delete=partial(delete_investment, investment),
        back_url=_item_url(view.item),
        done_url=_item_url(view.item),
        text=f"'{investment.name}' excluído.",
        title="Excluir investimento",
        details=[("Nome", investment.name), ("Lançamentos", investment.entries.count())],
        consequence="Os lançamentos dele na Zona de combate são apagados de vez."
        if not investment.asset_id
        else "Só a ligação sai daqui. O investimento da família continua cadastrado.",
        submit_label="Excluir investimento",
    )


@family_page
def delete_daily_entry_view(request, family, member, item_id, entry_id):
    view = _get_changeable(request, family, member, item_id)
    entry = _get_entry(view, entry_id)
    return _confirm(
        request,
        family,
        delete=partial(delete_entry, entry),
        back_url=_item_url(view.item),
        done_url=_item_url(view.item),
        text="Lançamento excluído.",
        title="Excluir lançamento",
        details=[
            (entry.get_kind_display(), format_brl(entry.amount)),
            ("Data", f"{entry.date:%d/%m/%Y}"),
        ],
        consequence="O total e o resultado são calculados de novo.",
        submit_label="Excluir lançamento",
    )
