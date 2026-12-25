"""Aniversários e presentes: a lista, cada data, as ideias e as compras."""

from datetime import timedelta
from functools import partial
from uuid import UUID, uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.gifts.models import Gift, GiftDate, GiftSettings
from apps.gifts.services import (
    SUGGESTIONS,
    add_suggestion,
    buy_gift,
    dismiss_notice,
    get_saving_plan,
    get_settings,
    list_other_members,
    load_dates,
    remove_date,
    require_change,
    save_date,
    save_gift,
    skip_year,
    undo_purchase,
    visible_dates,
    visible_gifts,
)
from apps.governance.services import can_write
from apps.ledger.models import Transaction
from apps.ledger.money import format_amount, format_brl

from .gift_forms import GiftDateForm, GiftIdeaForm, GiftPurchaseForm, GiftSettingsForm
from .dream_views import _submit
from .pillar_views import family_page
from .views import STALE_FORM, _build_form, _is_stale_form
from .wish_views import _confirm

SHARING_NOTE = (
    "Se mostrar à família, ela passa a ver também as ideias e compras desta data, "
    "e isso não volta atrás."
)
DATE_FIELDS = (
    "name", "repeats", "day", "month", "year", "planned_amount", "notice_days", "notes",
)  # fmt: skip


def _is_stale(request, family) -> bool:
    return request.method == "POST" and _is_stale_form(request, family)


def _date_url(item) -> str:
    return reverse("web:app_gift_date", args=[item.id])


def _get_view(request, member, date_id):
    """A data, só se esta pessoa pode saber dela; as outras são 404."""
    views = load_dates(request.user, member, timezone.localdate(), only=date_id)
    if not views:
        raise Http404
    return views[0]


def _get_changeable(request, member, date_id):
    view = _get_view(request, member, date_id)
    require_change(view.item, request.user, member)
    return view


def _get_gift(view, gift_id) -> Gift:
    """Só entre os presentes que a pessoa pode ver."""
    found = next((gift for gift in view.gifts if gift.id == gift_id), None)
    if found is None:
        raise Http404
    return found


def _find_gift(view, raw_id) -> Gift:
    try:
        return _get_gift(view, UUID(raw_id or ""))
    except ValueError as exc:
        raise Http404 from exc


def _date_options(request, family, member, kind, item=None) -> dict:
    return {
        "kind": kind,
        "today": timezone.localdate(),
        "can_share": can_write(member),
        "members": list(list_other_members(request.user, family.id)),
        "is_shared": bool(item and not item.is_private),
    }


def _save_date(request, member, kind, item, data) -> str:
    is_new = item is None
    if is_new and visible_dates(request.user, member.family_id).filter(id=data["token"]).exists():
        return f"'{data['name']}' já estava na lista."
    item = item or GiftDate(id=data["token"], kind=kind)
    for name in DATE_FIELDS:
        setattr(item, name, data[name])
    item.relationship = data.get("relationship", "")
    save_date(
        item,
        shared=data["scope"] == "family",
        hidden_from=data.get("hidden_from") or [],
        user=request.user,
        member=member,
    )
    return f"'{item.name}' {'na lista' if is_new else 'alterado'}."


def _save_settings(request, data) -> str:
    GiftSettings.objects.update_or_create(user=request.user, defaults=data)
    return "Guardado. Só você vê."


@family_page
def gifts_view(request, family, member):
    today, stale = timezone.localdate(), _is_stale(request, family)
    kinds = GiftDate.Kind
    birthday_form = _build_form(
        request, GiftDateForm, "add_birthday", stale=stale, auto_id="id_pessoa_%s",
        **_date_options(request, family, member, kinds.BIRTHDAY),
    )  # fmt: skip
    date_form = _build_form(
        request, GiftDateForm, "add_date", stale=stale, auto_id="id_data_%s",
        **_date_options(request, family, member, kinds.OTHER),
    )  # fmt: skip
    mine = get_settings(request.user)
    settings_form = _build_form(
        request, GiftSettingsForm, "save_settings", stale=stale, auto_id="id_ajuste_%s",
        initial={
            "notice_days": mine.notice_days, "saved_amount": format_amount(mine.saved_amount)
        },
    )  # fmt: skip
    error = None
    if request.method == "POST":
        action = request.POST.get("action")
        save = partial(_save_date, request, member)
        if action == "add_birthday":
            error = _submit(request, birthday_form, partial(save, kinds.BIRTHDAY, None), stale=stale)
        elif action == "add_date":
            error = _submit(request, date_form, partial(save, kinds.OTHER, None), stale=stale)
        elif action == "save_settings":
            error = _submit(request, settings_form, partial(_save_settings, request), stale=stale)
        elif stale:
            error = STALE_FORM
        elif action == "add_suggestion":
            error = _add_suggestion(request, member)
        if error is None:
            return redirect("web:app_gifts")
    views = load_dates(request.user, member, today)
    known = {view.item.suggestion for view in views}
    return render(
        request,
        "web/presentes.html",
        {
            "family": family,
            "views": [view for view in views if view.day],
            "past": [view for view in views if not view.day],
            "plan": get_saving_plan(views, mine.saved_amount, today),
            "mine": mine,
            "suggestions": [one for one in SUGGESTIONS if one.code not in known],
            "suggestion_token": uuid4(),
            "birthday_form": birthday_form,
            "date_form": date_form,
            "settings_form": settings_form,
            "error": error,
        },
    )


def _add_suggestion(request, member) -> str | None:
    try:
        token = _parse_token(request.POST.get("token"))
        item = add_suggestion(
            request.POST.get("code", ""), token, user=request.user, member=member
        )
    except ValidationError as exc:
        return " ".join(exc.messages)
    if item:
        messages.success(request, f"'{item.name}' na lista. Toque nele para dizer quanto gastar.")
    else:
        messages.info(request, "Esta data já estava na lista.")
    return None


def _list_people(request, family, item) -> list:
    """Pessoas com aniversário cadastrado, para dizer de quem é o presente."""
    if item.is_birthday:
        return []
    people = visible_dates(request.user, family.id).filter(kind=GiftDate.Kind.BIRTHDAY)
    return [(str(one.id), one.name) for one in people.order_by("name", "id")]


def _gift_options(request, family, item) -> dict:
    members = [] if item.is_private else list(list_other_members(request.user, family.id))
    return {"people": _list_people(request, family, item), "members": members}


def _save_idea(request, item, gift, data) -> str:
    is_new = gift is None
    if is_new and item.gifts.filter(id=data["token"]).exists():
        return "Esta ideia já estava anotada."
    gift = gift or Gift(id=data["token"], date=item)
    gift.title, gift.price = data["title"], data["price"]
    gift.link = data.get("link", gift.link)
    if "person_id" in data:
        gift.person_id = data["person_id"]
    save_gift(gift, hidden_from=data.get("hidden_from") or [], user=request.user)
    return f"Ideia '{gift.title}' {'anotada' if is_new else 'alterada'}."


def _list_history(request, family, view, names) -> list[dict]:
    """Presentes dados: os desta data e, se for uma pessoa, os de outras datas."""
    gifts = [(gift, "") for gift in view.gifts if gift.is_bought]
    if view.item.is_birthday:
        others = visible_gifts(request.user, family.id).filter(
            person=view.item, status=Gift.Status.BOUGHT
        )
        gifts += [(gift, gift.date.name) for gift in others.select_related("date")]
    expenses = dict(
        Transaction.objects.filter(
            family_id=family.id, id__in=[g.transaction_id for g, _ in gifts if g.transaction_id]
        ).values_list("id", "description")
    )
    gifts.sort(key=lambda pair: (pair[0].year, pair[0].bought_on), reverse=True)
    return [
        {
            "gift": gift,
            "occasion": occasion,
            "person": names.get(str(gift.person_id), "") if not occasion else "",
            "expense": expenses.get(gift.transaction_id, ""),
        }
        for gift, occasion in gifts
    ]


@family_page
def gift_date_view(request, family, member, date_id):
    """Uma data: quando é, as ideias, o que foi comprado e o histórico."""
    view = _get_view(request, member, date_id)
    item, stale = view.item, _is_stale(request, family)
    options = _gift_options(request, family, item)
    form = _build_form(request, GiftIdeaForm, "add_idea", stale=stale, **options)
    error = None
    if request.method == "POST":
        action, back = request.POST.get("action"), _date_url(item)
        if action == "dismiss":
            # Vale só para quem dispensou, por isso quem só visualiza também pode.
            if view.day and not stale:
                dismiss_notice(item, request.user, view.day.year)
                messages.success(request, "Aviso dispensado. Ele volta na próxima vez.")
            return redirect("web:app_dashboard")
        require_change(item, request.user, member)
        if action == "add_idea":
            error = _submit(request, form, partial(_save_idea, request, item, None), stale=stale)
        elif stale:
            error = STALE_FORM
        elif action in ("skip", "unskip") and view.day:
            skip_year(item, view.day.year, skip=action == "skip")
            messages.success(
                request,
                f"Sem presente em {view.day.year}. No ano seguinte, a data volta sozinha."
                if action == "skip"
                else "A data voltou para a conta deste ano.",
            )
        elif action == "undo":
            gift = _find_gift(view, request.POST.get("gift"))
            if undo_purchase(gift):
                messages.success(
                    request, f"'{gift.title}' voltou a ser ideia. Nenhuma despesa foi mexida."
                )
        if error is None:
            return redirect(back)
    names = dict(_list_people(request, family, item))
    hidden = {}
    if not item.is_private:
        members = {m.user_id: m.display_name or m.user.first_name for m in options["members"]}
        hidden = {
            gift.id: ", ".join(
                filter(None, (members.get(user.id) for user in gift.hidden_from.all()))
            )
            for gift in view.gifts
        }
        hidden[item.id] = ", ".join(
            filter(None, (members.get(user.id) for user in item.hidden_from.all()))
        )
    return render(
        request,
        "web/presente_data.html",
        {
            "family": family,
            "view": view,
            "item": item,
            "form": form,
            "error": error,
            "names": {gift.id: names.get(str(gift.person_id), "") for gift in view.gifts},
            "hidden": hidden,
            "hidden_date": hidden.get(item.id, ""),
            "history": _list_history(request, family, view, names),
        },
    )


def _parse_token(value):
    try:
        return UUID(value or "")
    except ValueError as exc:
        raise ValidationError("Abra a página de novo.") from exc


def _render(request, family, form, error, **context):
    return render(
        request,
        "web/presente_form.html",
        {"family": family, "form": form, "error": error, "submit_label": "Salvar", **context},
    )


@family_page
def edit_gift_date_view(request, family, member, date_id):
    item = _get_changeable(request, member, date_id).item
    stale = _is_stale(request, family)
    form = _build_form(
        request, GiftDateForm, "edit_date", stale=stale,
        initial={
            **{name: getattr(item, name) for name in (*DATE_FIELDS, "relationship")},
            "planned_amount": ""
            if item.planned_amount is None
            else format_amount(item.planned_amount),
            "scope": "person" if item.is_private else "family",
            "hidden_from": [user.id for user in item.hidden_from.all()],
        },
        **_date_options(request, family, member, item.kind, item),
    )  # fmt: skip
    error = None
    if request.method == "POST":
        save = partial(_save_date, request, member, item.kind, item)
        error = _submit(request, form, save, stale=stale)
        if error is None:
            return redirect(_date_url(item))
    return _render(
        request, family, form, error,
        form_action="edit_date", title=f"Alterar {item.name}", back_url=_date_url(item),
        note=SHARING_NOTE if item.is_private else "",
    )  # fmt: skip


@family_page
def edit_gift_view(request, family, member, date_id, gift_id):
    view = _get_changeable(request, member, date_id)
    item, gift = view.item, _get_gift(view, gift_id)
    if gift.is_bought:
        messages.info(request, "Para corrigir uma compra, desfaça e marque de novo.")
        return redirect(_date_url(item))
    stale = _is_stale(request, family)
    form = _build_form(
        request, GiftIdeaForm, "edit_gift", stale=stale,
        initial={
            "title": gift.title,
            "price": "" if gift.price is None else format_amount(gift.price),
            "link": gift.link,
            "person_id": gift.person_id,
            "hidden_from": [user.id for user in gift.hidden_from.all()],
        },
        **_gift_options(request, family, item),
    )  # fmt: skip
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_idea, request, item, gift), stale=stale)
        if error is None:
            return redirect(_date_url(item))
    return _render(
        request, family, form, error,
        form_action="edit_gift", title="Alterar ideia", back_url=_date_url(item),
    )  # fmt: skip


def _list_expenses(family, today) -> list:
    found = Transaction.objects.filter(
        family_id=family.id,
        type=Transaction.Type.EXPENSE,
        competence_date__range=(today - timedelta(days=90), today + timedelta(days=30)),
    ).order_by("-competence_date", "-created_at", "id")[:60]
    return [
        (
            str(tx.id),
            f"{tx.competence_date:%d/%m/%Y} · {tx.description} · {format_brl(tx.total_amount)}",
        )
        for tx in found
    ]


def _list_years(view) -> list[int]:
    """A próxima vez e a anterior, para um presente dado depois da data."""
    if view.item.repeats == GiftDate.Repeats.ONCE:
        return [view.item.year]
    return [view.day.year, view.day.year - 1]


@family_page
def buy_gift_view(request, family, member, date_id, gift_id=None):
    """Registra a compra: o que foi, quanto custou e, se quiser, a despesa já lançada."""
    view = _get_changeable(request, member, date_id)
    item, today = view.item, timezone.localdate()
    gift = _get_gift(view, gift_id) if gift_id else None
    if gift and gift.is_bought:
        messages.info(request, "Este presente já estava marcado como comprado.")
        return redirect(_date_url(item))
    stale = _is_stale(request, family)
    initial = {"bought_on": today, "year": _list_years(view)[0]}
    if gift:
        initial |= {
            "title": gift.title,
            "amount": "" if gift.price is None else format_amount(gift.price),
            "person_id": gift.person_id,
            "hidden_from": [user.id for user in gift.hidden_from.all()],
        }
    form = _build_form(
        request, GiftPurchaseForm, "buy_gift", stale=stale, initial=initial,
        years=_list_years(view), expenses=_list_expenses(family, today),
        **_gift_options(request, family, item),
    )  # fmt: skip

    def save(data):
        if gift is None and item.gifts.filter(id=data["token"]).exists():
            return "Esta compra já estava registrada."
        done = buy_gift(
            gift or Gift(id=data["token"], date=item),
            data={"transaction_id": None, **data},
            user=request.user,
            member=member,
            today=today,
        )
        if not done:
            return "Este presente já estava marcado como comprado."
        return f"Comprado: {data['title']}, {format_brl(data['amount'])}."

    error = None
    if request.method == "POST":
        error = _submit(request, form, save, stale=stale)
        if error is None:
            return redirect(_date_url(item))
    return _render(
        request, family, form, error,
        form_action="buy_gift", title=f"Comprei o presente: {item.name}",
        back_url=_date_url(item), submit_label="Marcar como comprado", is_purchase=True,
    )  # fmt: skip


@family_page
def delete_gift_date_view(request, family, member, date_id):
    view = _get_changeable(request, member, date_id)
    return _confirm(
        request, family,
        delete=partial(remove_date, view.item, request.user),
        back_url=_date_url(view.item),
        done_url=reverse("web:app_gifts"),
        # A mesma frase, haja ou não uma surpresa que esta pessoa não vê.
        text=f"'{view.item.name}' saiu da sua lista.",
        title="Tirar da lista",
        details=[("Data", view.item.name), ("Ideias e presentes", len(view.gifts))],
        consequence="As ideias e o histórico desta data saem junto, e não dá para desfazer. "
        "As despesas em Lançamentos não mudam.",
        submit_label="Tirar da lista",
    )  # fmt: skip


@family_page
def delete_gift_view(request, family, member, date_id, gift_id):
    view = _get_changeable(request, member, date_id)
    gift = _get_gift(view, gift_id)
    return _confirm(
        request, family,
        delete=gift.delete,
        back_url=_date_url(view.item),
        done_url=_date_url(view.item),
        text=f"'{gift.title}' excluído.",
        title="Excluir presente" if gift.is_bought else "Excluir ideia",
        details=[("Presente", gift.title)],
        consequence="A despesa em Lançamentos, se houver, não muda.",
        submit_label="Excluir",
    )  # fmt: skip
