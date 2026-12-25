"""Cofrinhos: a lista, cada cofrinho, os caminhos e o preço em horas de trabalho."""

from functools import partial
from uuid import NAMESPACE_URL, uuid5

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.catalog.models import Category
from apps.governance.services import can_write
from apps.ledger.models import Transaction
from apps.ledger.money import format_amount, format_brl
from apps.ledger.services import add_months
from apps.planning.models import Wish, WishEntry, WishPath
from apps.planning.paths import compare_path, get_simple_monthly
from apps.planning.services import get_budget_vs_actual
from apps.planning.wishes import (
    can_hide_wish,
    decide,
    delete_entry,
    describe_wishes,
    get_wait_until,
    get_wanted_on,
    reopen,
    require_wish_change,
    save_entry,
    save_new,
    save_wish,
    visible_wishes,
    wait_longer,
)

from .dream_views import _render_form, _submit
from .models import HourValue
from .pillar_forms import HourValueForm
from .pillar_views import _expense_categories, family_page
from .views import STALE_FORM, _build_form, _is_stale_form
from .wish_forms import WaitForm, WishEntryForm, WishForm, WishPathForm

MAX_PATHS = 10


def _get_view(request, family, member, wish_id):
    """O cofrinho, só se esta pessoa pode vê-lo; o de outra pessoa é 404."""
    wish = get_object_or_404(visible_wishes(request.user, family.id), id=wish_id)
    today = timezone.localdate()
    return describe_wishes([wish], user=request.user, member=member, today=today)[0]


def _get_changeable(request, family, member, wish_id):
    view = _get_view(request, family, member, wish_id)
    require_wish_change(view.wish, request.user, member)
    return view


def _wish_url(wish) -> str:
    return reverse("web:app_wish", args=[wish.id])


def _is_stale(request, family) -> bool:
    return request.method == "POST" and _is_stale_form(request, family)


def _describe_hours(price, hour_amount) -> str:
    hours = price / hour_amount
    if hours < 1:
        return f"cerca de {max(round(hours * 60), 1)} min do seu trabalho"
    text = f"{hours:,.1f}".removesuffix(".0").translate(str.maketrans(",.", ".,"))
    return f"cerca de {text} {'hora' if text == '1' else 'horas'} do seu trabalho"


def _save_wish(request, member, wish, data) -> str:
    today = timezone.localdate()
    is_new = wish is None
    if is_new:
        known = visible_wishes(request.user, member.family_id)
        if known.filter(id=data["token"]).exists():
            return f"O cofrinho '{data['name']}' já estava na lista."
        days = data["days"]
        wish = Wish(
            id=data["token"], wait_until=get_wait_until(days, today) if days else today
        )
    for name in ("name", "price", "category_id", "color"):
        setattr(wish, name, data[name])
    day = data["wanted_on"]
    if data["months"] and day == wish.wanted_on:
        # Na alteração, a data já vem preenchida: digitar os meses troca a data.
        day = None
    wish.wanted_on = get_wanted_on(day, data["months"], today)
    save_wish(wish, shared=data["scope"] == "family", user=request.user, member=member)
    return f"Cofrinho '{wish.name}' {'criado' if is_new else 'alterado'}."


@family_page
def wishes_view(request, family, member):
    today = timezone.localdate()
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        WishForm,
        "add_wish",
        stale=stale,
        categories=_expense_categories(family),
        can_share=can_write(member),
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_wish, request, member, None), stale=stale)
        if error is None:
            return redirect("web:app_wishes")
    hour_value = HourValue.objects.filter(user=request.user).first()
    wishes = visible_wishes(request.user, family.id)
    views = describe_wishes(
        wishes.filter(status=Wish.Status.WAITING).order_by("created_at", "id"),
        user=request.user,
        member=member,
        today=today,
    )
    return render(
        request,
        "web/cofrinhos.html",
        {
            "family": family,
            "form": form,
            "error": error,
            "rows": [
                (view, _describe_hours(view.wish.price, hour_value.amount) if hour_value else "")
                for view in views
            ],
            "hour_value": hour_value,
            "hour_form": HourValueForm(),
            "decided": wishes.exclude(status=Wish.Status.WAITING).order_by(
                "-decided_on", "-created_at"
            ),
        },
    )


def _describe_budget(family, wish, today) -> str:
    """O que a compra faria com o orçamento deste mês."""
    category = Category.objects.filter(
        id=wish.category_id, group__family_id=family.id
    ).first()
    if category is None:
        return ""
    for item in get_budget_vs_actual(family_id=family.id, reference_month=today):
        if item.category_id == category.id:
            after = item.remaining_amount - wish.price
            if after < 0:
                return (
                    f"{category.name}: comprando agora, o orçamento do mês passa "
                    f"{format_brl(-after)}"
                )
            return (
                f"{category.name}: comprando agora, restam {format_brl(after)} "
                "no orçamento do mês"
            )
    return f"{category.name}: sem orçamento neste mês"


def _list_transactions(family, today) -> list:
    """Transferências e lançamentos recentes que podem explicar um registro."""
    found = Transaction.objects.filter(
        family_id=family.id, competence_date__range=(add_months(today, -3), today)
    ).order_by("-competence_date", "-created_at", "id")[:60]
    return [
        (
            str(tx.id),
            f"{tx.competence_date:%d/%m/%Y} · {tx.description} · {format_brl(tx.total_amount)}",
        )
        for tx in found
    ]


def _save_entry(entry, data) -> str:
    for name in ("kind", "amount", "date", "note", "transaction_id"):
        setattr(entry, name, data[name])
    is_new = entry._state.adding
    if not save_entry(entry, timezone.localdate()):
        return "Este registro já estava no cofrinho."
    return f"{entry.get_kind_display()} {format_brl(entry.amount)}." if is_new else "Alterado."


def _save_path(wish, data) -> str:
    if wish.paths.filter(id=data["token"]).exists():
        return f"'{data['name']}' já estava na comparação."
    if wish.paths.count() >= MAX_PATHS:
        raise ValidationError(f"Use até {MAX_PATHS} caminhos. Exclua um para criar outro.")
    values = {name: data[name] for name in ("name", "rate", "low_rate", "loss_percent")}
    save_new(WishPath(id=data["token"], wish=wish, **values))
    return f"'{data['name']}' está na comparação."


def _decide(request, wish) -> str | None:
    """Esperar mais, desistir, já comprei ou reabrir. Repetir o clique não muda nada."""
    today, action = timezone.localdate(), request.POST.get("action")
    if action == "wait":
        form = WaitForm(request.POST)
        if not form.is_valid():
            return " ".join(form.errors["days"])
        if wait_longer(wish, form.cleaned_data["days"], today):
            messages.success(request, f"'{wish.name}' continua na lista por mais um tempo.")
    elif action == "drop" and decide(wish, Wish.Status.DROPPED, today):
        messages.success(request, f"'{wish.name}' saiu da lista.")
    elif action == "bought" and decide(wish, Wish.Status.BOUGHT, today):
        messages.success(request, f"Comprado: {wish.name}. Parabéns!")
    elif action == "reopen":
        reopen(wish)
        messages.success(request, f"'{wish.name}' voltou para a lista.")
    return None


def _get_daily_url() -> str:
    """O quadro do dia a dia é outro módulo: a ligação só aparece se ele existir."""
    try:
        return reverse("web:app_daily")
    except NoReverseMatch:
        return ""


def _compare(view) -> dict | None:
    if not view.missing or not view.months:
        return None
    return {
        "simple": get_simple_monthly(view.missing, view.months),
        "paths": [
            {
                "view": compare_path(path, view.missing, view.months),
                # O mesmo caminho copiado duas vezes não cria dois itens lá.
                "copy_token": uuid5(NAMESPACE_URL, f"cofrinho:{path.id}"),
            }
            for path in view.wish.paths.order_by("created_at", "id")
        ],
    }


@family_page
def wish_view(request, family, member, wish_id):
    """Um cofrinho: quanto há, os registros, a decisão e os caminhos."""
    view = _get_view(request, family, member, wish_id)
    wish, today = view.wish, timezone.localdate()
    stale = _is_stale(request, family)
    entry_form = _build_form(
        request,
        WishEntryForm,
        "add_entry",
        stale=stale,
        initial={"date": today},
        options=_list_transactions(family, today) if view.can_change else [],
    )
    path_form = _build_form(request, WishPathForm, "add_path", stale=stale)
    error = None
    if request.method == "POST":
        require_wish_change(wish, request.user, member)
        action, back = request.POST.get("action"), _wish_url(wish)
        if action == "add_path":
            error = _submit(request, path_form, partial(_save_path, wish), stale=stale)
            back += "?caminhos=1#caminhos"
        elif action == "add_entry":
            error = _submit(request, entry_form, partial(_add_entry, wish), stale=stale)
        elif stale:
            error = STALE_FORM
        else:
            error = _decide(request, wish)
            if action in ("drop", "bought"):
                back = reverse("web:app_wishes")
        if error is None:
            return redirect(back)
    hour_value = HourValue.objects.filter(user=request.user).first()
    linked = {entry.transaction_id for entry in wish.entries.all() if entry.transaction_id}
    names = dict(
        Transaction.objects.filter(id__in=linked, family_id=family.id).values_list(
            "id", "description"
        )
    )
    return render(
        request,
        "web/cofrinho.html",
        {
            "family": family,
            "view": view,
            "wish": wish,
            "error": error,
            "entries": [(entry, names.get(entry.transaction_id)) for entry in wish.entries.all()],
            "entry_form": entry_form,
            "path_form": path_form,
            "comparison": _compare(view),
            "show_paths": path_form.is_bound or request.GET.get("caminhos"),
            "daily_url": _get_daily_url(),
            "can_share": can_write(member),
            "price_text": format_amount(wish.price),
            "budget": _describe_budget(family, wish, today) if wish.is_open else "",
            "hours": _describe_hours(wish.price, hour_value.amount) if hour_value else "",
        },
    )


def _add_entry(wish, data) -> str:
    return _save_entry(WishEntry(id=data["token"], wish=wish), data)


@family_page
def edit_wish_view(request, family, member, wish_id):
    wish = _get_changeable(request, family, member, wish_id).wish
    stale = _is_stale(request, family)
    form = _build_form(
        request,
        WishForm,
        "edit_wish",
        stale=stale,
        initial={
            "name": wish.name,
            "price": format_amount(wish.price),
            "category_id": wish.category_id,
            "wanted_on": wish.wanted_on,
            "color": wish.color,
            "scope": "person" if wish.is_private else "family",
        },
        categories=_expense_categories(family, keep=wish.category_id),
        can_share=can_write(member),
        can_hide=can_hide_wish(wish, request.user),
        editing=True,
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_wish, request, member, wish), stale=stale)
        if error is None:
            return redirect(_wish_url(wish))
    return _render_form(
        request, family, form, error,
        action="edit_wish", title=f"Alterar {wish.name}", back_url=_wish_url(wish),
    )  # fmt: skip


@family_page
def edit_wish_entry_view(request, family, member, wish_id, entry_id):
    wish = _get_changeable(request, family, member, wish_id).wish
    entry = get_object_or_404(WishEntry, id=entry_id, wish=wish)
    stale = _is_stale(request, family)
    options = _list_transactions(family, timezone.localdate())
    if entry.transaction_id and str(entry.transaction_id) not in dict(options):
        options.append((str(entry.transaction_id), "Manter o lançamento de agora"))
    form = _build_form(
        request,
        WishEntryForm,
        "edit_entry",
        stale=stale,
        initial={
            "kind": entry.kind,
            "amount": format_amount(entry.amount),
            "date": entry.date,
            "note": entry.note,
            "transaction_id": entry.transaction_id,
        },
        options=options,
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_entry, entry), stale=stale)
        if error is None:
            return redirect(_wish_url(wish))
    return _render_form(
        request, family, form, error,
        action="edit_entry", title="Alterar registro", back_url=_wish_url(wish),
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
def delete_wish_view(request, family, member, wish_id):
    view = _get_changeable(request, family, member, wish_id)
    wish = view.wish
    return _confirm(
        request,
        family,
        delete=wish.delete,
        back_url=_wish_url(wish),
        done_url=reverse("web:app_wishes"),
        text=f"Cofrinho '{wish.name}' excluído.",
        title="Excluir cofrinho",
        details=[("Cofrinho", wish.name), ("Guardado", format_brl(view.saved))],
        consequence="Os registros e os caminhos dele são apagados de vez. "
        "O dinheiro nas contas não muda.",
        submit_label="Excluir cofrinho",
    )


@family_page
def delete_wish_entry_view(request, family, member, wish_id, entry_id):
    wish = _get_changeable(request, family, member, wish_id).wish
    entry = get_object_or_404(WishEntry, id=entry_id, wish=wish)
    return _confirm(
        request,
        family,
        delete=partial(delete_entry, entry, timezone.localdate()),
        back_url=_wish_url(wish),
        done_url=_wish_url(wish),
        text="Registro excluído.",
        title="Excluir registro",
        details=[
            (entry.get_kind_display(), format_brl(entry.amount)),
            ("Data", f"{entry.date:%d/%m/%Y}"),
        ],
        consequence="O total do cofrinho é calculado de novo.",
        submit_label="Excluir registro",
    )


@family_page
def delete_wish_path_view(request, family, member, wish_id, path_id):
    wish = _get_changeable(request, family, member, wish_id).wish
    path = get_object_or_404(WishPath, id=path_id, wish=wish)
    return _confirm(
        request,
        family,
        delete=path.delete,
        back_url=f"{_wish_url(wish)}?caminhos=1#caminhos",
        done_url=f"{_wish_url(wish)}?caminhos=1#caminhos",
        text="Caminho excluído.",
        title="Excluir caminho",
        details=[("Caminho", path.name)],
        consequence="Só a comparação muda. O que está no cofrinho continua igual.",
        submit_label="Excluir caminho",
    )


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


@family_page
def old_wishes_view(request, family, member, wish_id=None):
    """Endereço antigo do "quero comprar"."""
    if wish_id:
        return redirect("web:app_wish", wish_id)
    return redirect("web:app_wishes")
