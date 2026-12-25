"""Mapa dos sonhos, linha da vida, meu momento e painel."""

from functools import partial

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from apps.dreams.models import Dream, DreamStep, LifeProfile, MomentNote
from apps.dreams.panel import get_panel
from apps.dreams.services import (
    describe_dreams,
    get_horizons,
    get_life_line,
    require_change,
    save_birth_year,
    save_dream,
    save_item,
    save_step,
    visible_dreams,
    visible_notes,
)
from apps.governance.services import can_write
from apps.ledger.money import format_amount
from apps.wealth.investments import get_linked_total
from apps.wealth.models import FinancialGoal

from .dream_forms import OTHER_YEAR, BirthYearForm, DreamForm, NoteForm, StepForm
from .pillar_views import family_page
from .views import STALE_FORM, _build_form, _find_or_404, _is_stale_form, _save_form


def _submit(request, form, save, *, stale) -> str | None:
    """Como nas outras páginas, mas quem só visualiza também guarda o que é seu.

    A permissão sobre o que é da família é conferida por quem grava.
    """
    if stale:
        return STALE_FORM
    if form.is_bound and _save_form(request, form, save):
        return None
    return form.summary


def _describe_one(request, family, member, dream_id):
    """O sonho, só se esta pessoa pode vê-lo; o de outra pessoa é 404."""
    dream = get_object_or_404(visible_dreams(request.user, family.id), id=dream_id)
    today = timezone.localdate()
    return describe_dreams([dream], user=request.user, member=member, today=today)[0]


def _get_changeable_dream(request, family, member, dream_id) -> Dream:
    dream = get_object_or_404(visible_dreams(request.user, family.id), id=dream_id)
    require_change(dream, request.user, member)
    return dream


def _goal_options(family, member) -> dict:
    return {
        "goals": FinancialGoal.objects.filter(family_id=family.id).order_by("name"),
        "can_share": can_write(member),
    }


def _save_dream(request, member, dream, data) -> str:
    is_new = dream is None
    token = data["token"]
    if is_new and visible_dreams(request.user, member.family_id).filter(id=token).exists():
        return f"O sonho '{data['title']}' já estava no mapa."
    dream = dream or Dream(id=token)
    for name in ("title", "why", "area", "starting_point", "amount", "icon", "color"):
        setattr(dream, name, data[name])
    dream.target_year = data["target_year"]
    save_dream(
        dream,
        shared=data.get("scope") == "family",
        goal=data["goal"],
        user=request.user,
        member=member,
        today=timezone.localdate(),
    )
    return f"Sonho '{dream.title}' {'no mapa' if is_new else 'alterado'}, para {dream.target_year}."


@family_page
def dreams_view(request, family, member):
    """Mapa dos sonhos: os da família e os que são só da pessoa."""
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    area = request.GET.get("area")
    form = _build_form(
        request,
        DreamForm,
        "create_dream",
        stale=stale,
        horizons=get_horizons(today),
        initial={"area": area} if area in Dream.Area.values else {},
        **_goal_options(family, member),
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_dream, request, member, None), stale=stale)
        if error is None:
            return redirect("web:app_dreams")
    views = describe_dreams(
        visible_dreams(request.user, family.id).filter(achieved_on__isnull=True),
        user=request.user,
        member=member,
        today=today,
    )
    return render(
        request,
        "web/sonhos.html",
        {
            "family": family,
            "form": form,
            "error": error,
            "dreams": views,
            "achieved": visible_dreams(request.user, family.id)
            .filter(achieved_on__isnull=False)
            .count(),
        },
    )


def _save_step(member, dream, step, data) -> str:
    is_new = step is None
    if is_new and dream.steps.filter(id=data["token"]).exists():
        return f"A etapa '{data['name']}' já estava no caminho."
    step = step or DreamStep(id=data["token"], dream=dream)
    step.name, step.target_year = data["name"], data["year"]
    save_step(
        step,
        goal=data["goal"],
        amount=data.get("amount"),
        member=member,
        today=timezone.localdate(),
    )
    return f"Etapa '{step.name}' {'adicionada' if is_new else 'alterada'}."


def _change_dream(request, dream) -> str:
    """Marca ou desmarca o sonho ou uma etapa. Repetir o clique não muda nada."""
    today = timezone.localdate()
    action = request.POST.get("action")
    if action in ("achieve", "reopen"):
        achieved = action == "achieve"
        if achieved != bool(dream.achieved_on):
            Dream.objects.filter(id=dream.id).update(achieved_on=today if achieved else None)
        if achieved:
            return f"Sonho realizado: {dream.title}. Parabéns! Este capítulo já faz parte da história."
        return f"'{dream.title}' voltou para o mapa."
    step = _find_or_404(dream.steps, request.POST.get("step_id"))
    done = action == "finish_step"
    if done != bool(step.done_on):
        DreamStep.objects.filter(id=step.id).update(done_on=today if done else None)
    return f"Etapa cumprida: {step.name}. Parabéns!" if done else f"Etapa reaberta: {step.name}."


@family_page
def dream_view(request, family, member, dream_id):
    """Um sonho, do ano imaginado até o que dá para fazer neste mês."""
    view = _describe_one(request, family, member, dream_id)
    dream = view.dream
    today = timezone.localdate()
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        StepForm,
        "add_step",
        stale=stale,
        initial={"year": min(max(dream.target_year, today.year), today.year + 1)},
        **_goal_options(family, member),
    )
    error = None
    if request.method == "POST":
        require_change(dream, request.user, member)
        if stale:
            error = STALE_FORM
        elif request.POST.get("action") in ("achieve", "reopen", "finish_step", "reopen_step"):
            messages.success(request, _change_dream(request, dream))
        else:
            error = _submit(request, form, partial(_save_step, member, dream, None), stale=False)
        if error is None:
            return redirect("web:app_dream", dream.id)
    names = {m.user_id: m.display_name for m in family.members.all()}
    return render(
        request,
        "web/sonho.html",
        {
            "family": family,
            "view": view,
            "dream": dream,
            "form": form,
            "error": error,
            "invested": get_linked_total(
                family.id,
                dream_id=dream.id,
                goal_ids=[dream.goal_id, *(item.step.goal_id for item in view.steps)],
            ),
            "age_text": _describe_age(request.user, dream.target_year),
            "notes": [
                (note, names.get(note.owner_id, ""))
                for note in visible_notes(request.user, family.id).filter(dream=dream)
            ],
        },
    )


def _describe_age(user, year) -> str:
    profile = LifeProfile.objects.filter(user=user).first()
    if profile is None or year < profile.birth_year:
        return ""
    return f"você faz {year - profile.birth_year} anos"


def _render_form(
    request, family, form, error, *, action, title, back_url, submit_label="Salvar"
):
    return render(
        request,
        "web/sonho_form.html",
        {
            "family": family,
            "form": form,
            "error": error,
            "title": title,
            "back_url": back_url,
            "form_action": action,
            "submit_label": submit_label,
        },
    )


@family_page
def edit_dream_view(request, family, member, dream_id):
    dream = _get_changeable_dream(request, family, member, dream_id)
    back_url = reverse("web:app_dream", args=[dream.id])
    today = timezone.localdate()
    horizons = get_horizons(today)
    is_listed = dream.target_year in {year for year, _ in horizons}
    initial = {name: getattr(dream, name) for name in ("title", "why", "area", "starting_point")}
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        DreamForm,
        "edit_dream",
        stale=stale,
        horizons=horizons,
        keep_goal=dream.goal_id,
        # O que é da família não volta a ser de uma pessoa só.
        fixed_scope=not dream.is_private,
        initial={
            **initial,
            "horizon": dream.target_year if is_listed else OTHER_YEAR,
            "year": None if is_listed else dream.target_year,
            "amount": format_amount(dream.amount) if dream.amount else "",
            "goal": dream.goal_id,
            "icon": dream.icon,
            "color": dream.color,
        },
        **_goal_options(family, member),
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_dream, request, member, dream), stale=stale)
        if error is None:
            return redirect(back_url)
    return _render_form(request, family, form, error, action="edit_dream", title="Alterar sonho", back_url=back_url)


@family_page
def edit_step_view(request, family, member, dream_id, step_id):
    dream = _get_changeable_dream(request, family, member, dream_id)
    step = get_object_or_404(dream.steps, id=step_id)
    back_url = reverse("web:app_dream", args=[dream.id])
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        StepForm,
        "edit_step",
        stale=stale,
        keep_goal=step.goal_id,
        initial={"name": step.name, "year": step.target_year, "goal": step.goal_id},
        **_goal_options(family, member),
    )
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_step, member, dream, step), stale=stale)
        if error is None:
            return redirect(back_url)
    return _render_form(request, family, form, error, action="edit_step", title="Alterar etapa", back_url=back_url)


def _confirm_delete(request, family, item, *, back_url, done_url, text, **context):
    """Página de confirmação para o que pode ser só da pessoa."""
    if request.method == "POST":
        if _is_stale_form(request, family):
            messages.error(request, STALE_FORM)
        else:
            item.delete()
            messages.success(request, text)
        return redirect(done_url)
    return render(
        request,
        "web/confirmar_exclusao.html",
        {"family": family, "back_url": back_url, **context},
    )


@family_page
def delete_dream_view(request, family, member, dream_id):
    dream = _get_changeable_dream(request, family, member, dream_id)
    return _confirm_delete(
        request,
        family,
        dream,
        back_url=reverse("web:app_dream", args=[dream.id]),
        done_url=reverse("web:app_dreams"),
        text=f"Sonho '{dream.title}' excluído.",
        title="Excluir sonho",
        details=[("Sonho", dream.title), ("Ano", dream.target_year)],
        consequence="As etapas dele também são excluídas. As metas de dinheiro e as "
        "anotações ligadas a ele continuam.",
        submit_label="Excluir sonho",
    )


@family_page
def delete_step_view(request, family, member, dream_id, step_id):
    dream = _get_changeable_dream(request, family, member, dream_id)
    step = get_object_or_404(dream.steps, id=step_id)
    url = reverse("web:app_dream", args=[dream.id])
    return _confirm_delete(
        request,
        family,
        step,
        back_url=url,
        done_url=url,
        text=f"Etapa '{step.name}' excluída.",
        title="Excluir etapa",
        details=[("Etapa", step.name), ("Sonho", dream.title)],
        consequence="A meta de dinheiro ligada a ela, se houver, continua.",
        submit_label="Excluir etapa",
    )


@family_page
def life_line_view(request, family, member):
    """A história em capítulos: o que já foi vivido e o que vem pela frente."""
    today = timezone.localdate()
    if request.method == "POST":
        form = BirthYearForm(request.POST)
        if _save_form(
            request,
            form,
            lambda data: save_birth_year(request.user, data["birth_year"], today)
            or ("Ano de nascimento guardado." if data["birth_year"] else "Ano apagado."),
        ):
            return redirect("web:app_lifeline")
    else:
        profile = LifeProfile.objects.filter(user=request.user).first()
        form = BirthYearForm(initial={"birth_year": profile.birth_year if profile else None})
    return render(
        request,
        "web/linha_da_vida.html",
        {
            "family": family,
            "line": get_life_line(request.user, family.id, today),
            "form": form,
            "error": form.summary if form.is_bound else None,
        },
    )


def _save_note(request, family, note, data) -> str:
    is_new = note is None
    if is_new and MomentNote.objects.filter(id=data["token"], owner=request.user).exists():
        return "Esta anotação já estava guardada."
    note = note or MomentNote(id=data["token"], owner=request.user)
    note.kind, note.text, note.plan = data["kind"], data["text"], data["plan"]
    note.dream_id = data["dream"]
    note.shared_family_id = family.id if data["shared"] else None
    save_item(note)
    return "Anotação guardada." if data["shared"] else "Anotação guardada. Só você vê."


@family_page
def my_moment_view(request, family, member):
    """Anotações da pessoa, planos de carreira e o que a família compartilhou."""
    today = timezone.localdate()
    dreams = visible_dreams(request.user, family.id)
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(request, NoteForm, "create_note", stale=stale, dreams=dreams)
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_note, request, family, None), stale=stale)
        if error is None:
            return redirect("web:app_dream_moment")
    notes = list(visible_notes(request.user, family.id))
    names = {m.user_id: m.display_name for m in family.members.all()}
    mine = [note for note in notes if note.owner_id == request.user.id]
    own_dreams = {dream.id for dream in dreams}
    career = dreams.filter(area=Dream.Area.CAREER, achieved_on__isnull=True)
    return render(
        request,
        "web/meu_momento.html",
        {
            "family": family,
            "form": form,
            "error": error,
            "groups": [
                {"label": label, "notes": [note for note in mine if note.kind == kind]}
                for kind, label in MomentNote.Kind.choices
            ],
            "career": describe_dreams(career, user=request.user, member=member, today=today),
            "shared": [
                {
                    "note": note,
                    "name": names.get(note.owner_id, ""),
                    # O sonho ligado pode ser só de quem escreveu.
                    "dream": note.dream if note.dream_id in own_dreams else None,
                }
                for note in notes
                if note.owner_id != request.user.id
            ],
        },
    )


@family_page
def edit_note_view(request, family, member, note_id):
    note = get_object_or_404(MomentNote, id=note_id, owner=request.user)
    stale = request.method == "POST" and _is_stale_form(request, family)
    form = _build_form(
        request,
        NoteForm,
        "edit_note",
        stale=stale,
        dreams=visible_dreams(request.user, family.id),
        initial={
            "kind": note.kind,
            "text": note.text,
            "plan": note.plan,
            "dream": note.dream_id,
            "shared": "family" if note.shared_family_id == family.id else "",
        },
    )
    back_url = reverse("web:app_dream_moment")
    error = None
    if request.method == "POST":
        error = _submit(request, form, partial(_save_note, request, family, note), stale=stale)
        if error is None:
            return redirect(back_url)
    return _render_form(
        request, family, form, error, action="edit_note", title="Alterar anotação", back_url=back_url
    )


@family_page
def delete_note_view(request, family, member, note_id):
    note = get_object_or_404(MomentNote, id=note_id, owner=request.user)
    url = reverse("web:app_dream_moment")
    return _confirm_delete(
        request,
        family,
        note,
        back_url=url,
        done_url=url,
        text="Anotação excluída.",
        title="Excluir anotação",
        details=[(note.get_kind_display(), note.text)],
        consequence="Ela é apagada de vez.",
        submit_label="Excluir anotação",
    )


@family_page
def panel_view(request, family, member):
    return render(
        request,
        "web/painel.html",
        {"family": family, "panel": get_panel(family.id, timezone.localdate())},
    )


def get_nearest_dream(user, member, today):
    """O sonho mais próximo ainda por viver, para o Início."""
    dream = (
        visible_dreams(user, member.family_id)
        .filter(achieved_on__isnull=True, target_year__gte=today.year)
        .first()
    )
    if dream is None:
        return None
    return describe_dreams([dream], user=user, member=member, today=today)[0]
