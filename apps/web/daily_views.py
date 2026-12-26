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
from apps.daily.forecast import calculate, list_planned_rows
from apps.daily.models import DailyEntry, DailyInstallment, DailyInvestment, DailyItem
from apps.daily.services import (
    buy_item,
    can_change,
    can_hide,
    check_day,
    choose_way,
    close_item,
    delete_entry,
    delete_investment,
    delete_item,
    describe_items,
    get_difference,
    is_half_move,
    list_months,
    move_money,
    reopen_item,
    require_change,
    save_entry,
    save_installment,
    save_investment,
    save_item,
    update_extras,
    update_plan,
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
    OTHER_PLACE,
    DailyEntryForm,
    DailyInstallmentForm,
    DailyInvestmentForm,
    DailyItemForm,
    DailyMoveForm,
    DailyPurchaseForm,
)
from .dream_views import _render_form, _submit
from .pillar_views import family_page
from .views import STALE_FORM, _build_form, _is_stale_form

PLAN_FIELDS = ("planned_total", "planned_monthly", "planned_count", "planned_from")
ITEM_FIELDS = (
    "name", "price", *PLAN_FIELDS, "expected_return", "return_period", "pays_with",
    "next_goal", "wanted_on", "icon", "color",
)  # fmt: skip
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


def _list_others(request, family, member, item=None) -> list:
    """Outros objetivos em aberto que podem receber o investimento."""
    others = visible_items(request.user, family.id).filter(bought_on=None, closed_on=None)
    return [
        other
        for other in others
        if (item is None or other.id != item.id) and can_change(other, request.user, member)
    ]


def _item_url(item) -> str:
    return reverse("web:app_daily_item", args=[item.id])


def _is_stale(request, family) -> bool:
    return request.method == "POST" and _is_stale_form(request, family)


# O que a conta usa; erro em outro campo, como o nome vazio, não a impede.
CALCULATION_FIELDS = (
    "price", *PLAN_FIELDS, "expected_return", "return_period", "pays_with",
)  # fmt: skip


def _preview(form) -> dict:
    """A conta do que está digitado, sem gravar nada."""
    form.is_valid()
    data = form.cleaned_data
    for name in CALCULATION_FIELDS:
        if error := form.errors.get(name):
            return {"preview_note": f"{form.fields[name].label}: {error[0]}"}
    if not data.get("planned_total"):
        return {"preview_note": "Preencha o plano para ver em quantos meses dá para comprar."}
    item = DailyItem(**{name: data[name] for name in CALCULATION_FIELDS})
    rows = list_planned_rows(item)
    amounts = [row.amount for row in rows]
    return {"calculation": calculate(item, rows), "item": item, "amounts": amounts}


def _get_suggested(request) -> dict:
    """Mudança escolhida na tela do objetivo, para conferir no formulário antes de salvar."""
    suggested = {}
    for name in ("return_period", "pays_with", "planned_total"):
        if value := request.GET.get(name):
            try:
                suggested[name] = DailyItemForm.base_fields[name].clean(value)
            except ValidationError:
                continue
    if "planned_total" in suggested:
        suggested["planned_total"] = format_amount(suggested["planned_total"])
    return suggested


def _answer_preview(request, family, form):
    """Só o pedaço da conta, para o script que a atualiza enquanto a pessoa digita."""
    if request.headers.get("X-Requested-With") != "fetch":
        return None
    return render(request, "web/_zona_conta.html", {"family": family, **_preview(form)})


def _wants_preview(request, stale) -> bool:
    return "calcular" in request.POST and not stale


@transaction.atomic
def _save_item(request, member, item, data) -> str:
    is_new = item is None
    if is_new and visible_items(request.user, member.family_id).filter(id=data["token"]).exists():
        return f"'{data['name']}' já estava na Zona de combate."
    item = item or DailyItem(id=data["token"])
    before = [getattr(item, name) for name in PLAN_FIELDS]
    item.next_item_id = data["next_item"]
    for name in ITEM_FIELDS:
        setattr(item, name, data[name])
    save_item(item, shared=data["scope"] == "family", user=request.user, member=member)
    if is_new:
        DailyInvestment.objects.create(item=item, name=data["investment"])
    # Mudar só o nome ou o retorno não desfaz as datas e os valores já ajustados.
    if is_new or before != [getattr(item, name) for name in PLAN_FIELDS]:
        update_plan(item)
    update_extras(item)
    return f"'{item.name}' {'está na Zona de combate' if is_new else 'alterado'}."


@family_page
def daily_view(request, family, member):
    stale = _is_stale(request, family)
    options = {
        "can_share": can_write(member),
        "others": _list_others(request, family, member),
    }
    form = _build_form(request, DailyItemForm, "create_item", stale=stale, **options)
    error, preview = None, {}
    if _wants_preview(request, stale) and form.is_bound:
        if answer := _answer_preview(request, family, form):
            return answer
        preview = _preview(form)
        # Repõe o que foi digitado, sem apontar erro no que ainda falta.
        form = DailyItemForm(**options, initial=request.POST.dict())
    elif request.method == "POST":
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
            "views": [view for view in views if not view.item.finished_on],
            **preview,
            "finished": [view for view in views if view.item.finished_on],
        },
    )


def _add_entry(entry, data) -> str:
    entry.kind, entry.amount = data["kind"], data["amount"]
    entry.installment_id = data.get("installment_id")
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


def _list_open_installments(view, entry=None) -> list:
    if not view.plan:
        return []
    return [
        one.installment
        for one in view.plan.installments
        if not one.entry or (entry and one.entry.id == entry.id)
    ]


def _get_entry_start(request, view) -> dict:
    """Formulário vazio, ou com o aporte marcado como feito (`?aporte=2`) para conferir."""
    start = {"date": timezone.localdate()}
    for row in _list_open_installments(view):
        if str(row.number) == request.GET.get("aporte"):
            start |= {
                "kind": DailyEntry.Kind.APPLIED,
                "amount": format_amount(row.amount),
                "installment_id": row.id,
            }
    return start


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
            initial=_get_entry_start(request, view),
            investments=view.open_investments,
            installments=_list_open_installments(view),
        )
    error = None
    if request.method == "POST":
        require_change(view.item, request.user, member)
        if stale:
            error = STALE_FORM
        elif action == "close":
            close_item(view.item.id, timezone.localdate())
            messages.success(request, f"'{view.item.name}' encerrado.")
            return redirect(_item_url(view.item))
        elif action == "choose":
            try:
                chosen = choose_way(view.item.id, request.POST.get("way", ""))
                messages.success(request, f"O plano segue: {chosen.get_pays_with_display()}.")
            except ValidationError as exc:
                messages.error(request, exc.messages[0])
            return redirect(f"{_item_url(view.item)}#calculo")
        elif action == "reopen":
            reopen_item(view.item.id)
            messages.success(request, f"'{view.item.name}' voltou para a Zona de combate.")
            return redirect(_item_url(view.item))
        elif action == "add_entry" and request.POST.get("token") in {
            str(entry.id) for entry in view.entries
        }:
            messages.success(request, "Este lançamento já estava registrado.")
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
            "is_marking": bool(form and form.initial.get("installment_id")),
            "months": list_months(view.entries),
            "calculation": view.plan.calculation if view.plan else None,
            "real": view.real,
            "can_choose": view.can_change and not view.item.finished_on,
            "expense": expense,
        },
    )


@family_page
def edit_daily_view(request, family, member, item_id):
    item = _get_changeable(request, family, member, item_id).item
    others = _list_others(request, family, member, item)
    known = {other.id for other in others}
    stale = _is_stale(request, family)
    options = {
        "can_share": can_write(member),
        "can_hide": can_hide(item, request.user),
        "editing": True,
        "others": others,
        "keep": str(item.next_item_id or "") if item.next_item_id not in known else "",
    }
    suggested = _get_suggested(request) if request.method == "GET" else {}
    form = _build_form(
        request,
        DailyItemForm,
        "edit_item",
        stale=stale,
        **options,
        initial={
            **{name: getattr(item, name) for name in ITEM_FIELDS},
            "price": format_amount(item.price),
            "planned_total": _format_optional(item.planned_total),
            "planned_monthly": _format_optional(item.planned_monthly),
            # Dois dos três bastam: o terceiro fica vazio para poder mudar os outros.
            "planned_count": None if item.planned_monthly else item.planned_count,
            "expected_return": _format_optional(item.expected_return),
            "scope": "person" if item.is_private else "family",
            "next_item": item.next_item_id or (OTHER_PLACE if item.next_goal else ""),
            **suggested,
        },
    )
    error, preview = None, {}
    if _wants_preview(request, stale) and form.is_bound:
        if answer := _answer_preview(request, family, form):
            return answer
        preview = _preview(form)
        form = DailyItemForm(**options, initial=request.POST.dict())
    elif request.method == "POST":
        error = _submit(request, form, partial(_save_item, request, member, item), stale=stale)
        if error is None:
            return redirect(_item_url(item))
    return render(
        request,
        "web/zona_de_combate_editar.html",
        {
            "family": family,
            "form": form,
            "error": error,
            "title": f"Alterar {item.name}",
            "back_url": _item_url(item),
            "is_suggested": bool(suggested),
            **preview,
        },
    )


def _format_optional(value) -> str:
    return "" if value is None else format_amount(value)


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
    if "installment_id" in data:
        entry.installment_id = data["installment_id"]
    save_entry(entry, timezone.localdate())
    return "Lançamento alterado."


def _describe_removal(entry: DailyEntry) -> str:
    if is_half_move(entry) and entry.kind == DailyEntry.Kind.MOVED_IN:
        return "O valor sai deste objetivo: o de onde ele veio não existe mais."
    if entry.move_id:
        return "O valor volta para o objetivo de onde saiu."
    return "O total e o resultado são calculados de novo."


def _get_entry(view, entry_id) -> DailyEntry:
    """A retirada feita pela compra só sai desfazendo a compra."""
    return get_object_or_404(
        DailyEntry, id=entry_id, investment__item=view.item, is_purchase=False
    )


@family_page
def edit_daily_entry_view(request, family, member, item_id, entry_id):
    view = _get_changeable(request, family, member, item_id)
    entry = _get_entry(view, entry_id)
    if entry.move_id:
        messages.info(request, "Para corrigir, exclua este lançamento e redirecione de novo.")
        return redirect(_item_url(view.item))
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
            "installment_id": entry.installment_id,
        },
        installments=_list_open_installments(view, entry),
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
        initial={"day": today, "used": format_amount(max(min(view.counted, item.price), 0))},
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


def _move(view, targets, data) -> str:
    source = view.item
    target = next((item for item in targets if str(item.id) == data["target"]), None)
    done = move_money(
        data["token"],
        source=source,
        target=target,
        name=data["name"],
        amount=data["amount"],
        day=data["day"],
        today=timezone.localdate(),
    )
    if not done:
        return "Este redirecionamento já estava registrado."
    return f"{format_brl(data['amount'])} redirecionados para {target.name if target else data['name']}."


@family_page
def move_daily_view(request, family, member, item_id):
    """No fim do objetivo, leva o que ficou investido para outro lugar."""
    view = _get_changeable(request, family, member, item_id)
    item = view.item
    if not item.finished_on:
        messages.info(request, "Dá para redirecionar quando o objetivo terminar.")
        return redirect(_item_url(item))
    targets = _list_others(request, family, member, item)
    planned = str(item.next_item_id) if item.next_item_id in {t.id for t in targets} else ""
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        DailyMoveForm,
        "move_money",
        stale=stale,
        initial={
            "amount": format_amount(view.own_value),
            "target": planned or (OTHER_PLACE if item.next_goal else ""),
            "name": item.next_goal,
            "day": timezone.localdate(),
        },
        targets=targets,
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_move, view, targets), stale=stale)
        if error is None:
            return redirect(_item_url(item))
    return _render_form(
        request, family, form, error,
        action="move_money", title=f"Redirecionar o investimento de {item.name}",
        back_url=_item_url(item), submit_label="Redirecionar",
    )  # fmt: skip


@family_page
def edit_daily_installment_view(request, family, member, item_id, installment_id):
    """Muda a data ou o valor de um aporte que ainda falta."""
    item = _get_changeable(request, family, member, item_id).item
    row = get_object_or_404(DailyInstallment, id=installment_id, item=item)
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        DailyInstallmentForm,
        "edit_installment",
        stale=stale,
        initial={"date": row.date, "amount": format_amount(row.amount)},
    )

    def save(data):
        row.date, row.amount = data["date"], data["amount"]
        save_installment(row, timezone.localdate())
        return f"M{row.number} alterado. O total do plano acompanha."

    error = None
    if request.method == "POST":
        error = _submit(request, form, save, stale=stale)
        if error is None:
            return redirect(_item_url(item))
    return _render_form(
        request, family, form, error,
        action="edit_installment", title=f"Alterar o aporte M{row.number}",
        back_url=_item_url(item),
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
        delete=partial(delete_item, view.item),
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
        delete=partial(delete_entry, entry, user=request.user, member=member),
        back_url=_item_url(view.item),
        done_url=_item_url(view.item),
        text="Lançamento excluído.",
        title="Excluir lançamento",
        details=[
            (entry.get_kind_display(), format_brl(entry.amount)),
            ("Data", f"{entry.date:%d/%m/%Y}"),
        ],
        consequence=_describe_removal(entry),
        submit_label="Excluir lançamento",
    )
