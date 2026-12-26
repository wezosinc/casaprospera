"""Meus dados: baixar tudo e excluir a conta."""

from collections import Counter
from uuid import UUID

from django.apps import apps
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.governance.family_texts import group_named_texts, list_family_texts, sum_keys
from apps.governance.login_limit import confirm_password
from apps.governance.personal_data import RULES, count_private_records, visible_records
from apps.governance.removal import (
    CONFIRMATION_WORD,
    FamilyOutcome,
    NameChoice,
    RemovalChangedError,
    anonymize_user,
    notify_removal,
    pending_invitations,
    plan_departures,
)

from .personal_export import build_archive

LOGIN = "/app/login/"
# Uma caixa por linha: além disso, o navegador enviaria campos demais.
MAX_CHOICES = 500
# O que a pessoa reconhece pelo nome. O resto vem junto e não é listado.
SHOWN = {
    "accounts.Account": ("conta", "contas"),
    "ledger.Transaction": ("lançamento", "lançamentos"),
    "planning.Budget": ("orçamento", "orçamentos"),
    "planning.AnnualBill": ("conta anual", "contas anuais"),
    "integrations.BankStatementImport": ("arquivo importado", "arquivos importados"),
    "wealth.Asset": ("bem ou investimento", "bens e investimentos"),
    "wealth.Liability": ("dívida", "dívidas"),
    "wealth.FinancialGoal": ("meta", "metas"),
    "wealth.InsurancePolicy": ("seguro", "seguros"),
    "dreams.Dream": ("sonho", "sonhos"),
    "planning.Wish": ("cofrinho", "cofrinhos"),
    "daily.DailyItem": ("objetivo da Zona de combate", "objetivos da Zona de combate"),
    "gifts.GiftDate": ("data de presente", "datas de presentes"),
    "gifts.Gift": ("presente ou ideia", "presentes e ideias"),
    "dreams.MomentNote": ("anotação do momento", "anotações do momento"),
}  # fmt: skip


def _list_counts(counts) -> list[str]:
    return [
        f"{counts[label]} {names[counts[label] > 1]}"
        for label, names in SHOWN.items()
        if counts.get(label)
    ]


def _count_family(user, family_id: UUID) -> list[str]:
    """Só o que a pessoa já vê: contar uma surpresa a revelaria."""
    return _list_counts(
        {
            label: visible_records(label, user, [family_id])
            .filter(**{RULES[label].family: family_id})
            .count()
            for label in SHOWN
            if RULES[label].family
        }
    )


def _describe(plan, user) -> dict:
    name = plan.member.family.name
    return {
        # Muita gente já escreve "Família" no nome.
        "name": name if name.lower().startswith("família") else f"família {name}",
        "outcome": str(plan.outcome),
        "heir": plan.heir.display_name if plan.heir else "",
        "confirmation": plan.confirmation,
        "field": f"family_{plan.member.family_id}",
        "last_field": f"last_{plan.member.family_id}",
        "counts": _count_family(user, plan.member.family_id),
        "is_last": plan.outcome == FamilyOutcome.DELETED,
    }


def _list_named_groups(user, plans):
    last = {p.member.family_id for p in plans if p.outcome == FamilyOutcome.DELETED}
    texts = list(list_family_texts(user, except_families=last))
    written = Counter(
        item.label for item in texts if item.is_author and not item.has_name
    )
    return group_named_texts(texts), sum(written.values())


def _is_last_superuser(user) -> bool:
    others = get_user_model().objects.filter(is_superuser=True, is_active=True)
    return user.is_superuser and not others.exclude(pk=user.pk).exists()


@never_cache
@login_required(login_url=LOGIN)
def my_data_view(request):
    return render(request, "web/meus_dados.html", {"ask_password": not settings.DEMO})


@never_cache
@require_POST
@login_required(login_url=LOGIN)
def download_my_data_view(request):
    """Monta o arquivo na hora. Nada fica guardado no servidor."""
    try:
        # A pessoa inventada da demonstração não tem senha.
        if not settings.DEMO:
            confirm_password(request, request.POST.get("password") or "")
    except ValidationError as exc:
        return render(
            request,
            "web/meus_dados.html",
            {"ask_password": True, "error": exc.messages[0]},
            status=400,
        )
    name = f"meus-dados-{timezone.localdate():%Y-%m-%d}.zip"
    return HttpResponse(
        build_archive(request.user),
        content_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@never_cache
@login_required(login_url=LOGIN)
def delete_me_view(request):
    """Passo 1: o que é apagado, o que fica e o que acontece com cada família."""
    user = request.user
    plans = plan_departures(user.pk)
    groups, _ = _list_named_groups(user, plans)
    return render(
        request,
        "web/excluir_conta.html",
        {
            "step": 1,
            "private": _list_counts(count_private_records(user.pk)),
            "invitations": pending_invitations(user).count(),
            "families": [_describe(plan, user) for plan in plans],
            "has_names": bool(groups),
            "is_last_superuser": _is_last_superuser(user),
        },
    )


@never_cache
@login_required(login_url=LOGIN)
def delete_me_names_view(request):
    """Passo 2: os textos da família que têm o nome da pessoa."""
    groups, written = _list_named_groups(request.user, plan_departures(request.user.pk))
    if not groups:
        return redirect("web:app_delete_me")
    sections = [
        (
            "Escritos por você",
            "",
            [g for g in groups if g.sample.is_author],
        ),
        (
            "Não sabemos quem escreveu",
            "O sistema não registra o autor destes textos. Confira antes de trocar.",
            [g for g in groups if not g.sample.is_author and not g.sample.author],
        ),
        (
            "Escritos por outra pessoa",
            "Trocar muda o texto que outra pessoa escreveu.",
            [g for g in groups if not g.sample.is_author and g.sample.author],
        ),
    ]
    return render(
        request,
        "web/excluir_conta_nomes.html",
        {
            "step": 2,
            "sections": [
                {
                    "title": title,
                    "note": note,
                    "rows": [_describe_group(g) for g in rows],
                }
                for title, note, rows in sections
                if rows
            ],
            "total": sum(len(group.items) for group in groups),
            "written": written,
            "seen": sum_keys(groups),
            "can_choose": len(groups) <= MAX_CHOICES,
        },
    )


def _describe_group(group) -> dict:
    sample = group.sample
    return {
        "key": group.key,
        "kind": str(apps.get_model(sample.label)._meta.verbose_name),
        "text": sample.text,
        "preview": sample.preview,
        "count": len(group.items),
        "author": "" if sample.is_author else sample.author,
        "is_rule": sample.label == "integrations.ImportRule",
    }


def _read_choice(data) -> NameChoice:
    mode, seen = data.get("names"), data.get("seen") or ""
    if mode == "all" and seen:
        return NameChoice(seen)
    if mode == "some" and seen:
        # Do passo 2 vem uma caixa por linha; do passo 3, todas em um campo só.
        keys = frozenset(filter(None, ",".join(data.getlist("keys")).split(",")))
        return NameChoice(seen, keys)
    return NameChoice()


@never_cache
@require_POST
@login_required(login_url=LOGIN)
def confirm_delete_me_view(request):
    """Passo 3: senha, palavra e, se for o caso, a família. Só aqui a conta é excluída."""
    user = request.user
    choice = _read_choice(request.POST)
    plans = plan_departures(user.pk)
    groups, _ = _list_named_groups(user, plans)
    try:
        chosen = choice.pick(groups)
        confirmed = {}
        if "delete" in request.POST:
            confirmed = _read_confirmed(request.POST, plans)
    except RemovalChangedError as exc:
        messages.error(request, exc.messages[0])
        return redirect("web:app_delete_me")

    errors = {}
    if "delete" in request.POST and not settings.DEMO:
        errors = _find_errors(request, plans)
        if not errors:
            email = user.email
            try:
                anonymize_user(user_id=user.pk, confirmed=confirmed, names=choice)
            except RemovalChangedError as exc:
                messages.error(request, exc.messages[0])
                return redirect("web:app_delete_me")
            logout(request)
            notify_removal(email, user.pk)
            return render(request, "web/conta_excluida.html")
    return render(
        request,
        "web/excluir_conta_confirmar.html",
        {
            "step": 3,
            "families": [_describe(plan, user) for plan in plans],
            "word": CONFIRMATION_WORD,
            "typed": request.POST.get("word", ""),
            "accepted": {name for name in request.POST if name.startswith("last_")},
            "errors": errors,
            "names_mode": request.POST.get("names") if choice.seen else "",
            "seen": choice.seen,
            "keys": ",".join(sorted(choice.keys or ())),
            "replaced": sum(len(group.items) for group in chosen),
            "has_names": bool(groups),
        },
        status=400 if errors else 200,
    )


def _read_confirmed(data, plans) -> dict[UUID, str]:
    """O que a página mostrou sobre cada família, para notar se mudou."""
    confirmed = {
        plan.member.family_id: data.get(f"family_{plan.member.family_id}", "")
        for plan in plans
    }
    if any(confirmed[p.member.family_id] != p.confirmation for p in plans):
        raise RemovalChangedError(plans)
    return confirmed


def _find_errors(request, plans) -> dict[str, str]:
    errors = {}
    if (request.POST.get("word") or "").strip().upper() != CONFIRMATION_WORD:
        errors["word"] = f"Escreva {CONFIRMATION_WORD} para continuar."
    for plan in plans:
        name = f"last_{plan.member.family_id}"
        if plan.outcome == FamilyOutcome.DELETED and name not in request.POST:
            errors["families"] = "Confirme também a exclusão da família."
    if not errors:
        # Só no fim, para um esquecimento não gastar uma tentativa de senha.
        try:
            confirm_password(request, request.POST.get("password") or "")
        except ValidationError as exc:
            errors["password"] = exc.messages[0]
    return errors
