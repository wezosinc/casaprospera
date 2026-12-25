"""Páginas dos quatro pilares: planejar, controlar, analisar e investir."""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils import timezone

from apps.governance.services import can_write, get_current_family, require_member
from apps.planning.cost import FIXED, NEEDED, UNMARKED, WANTED, get_cost_of_living


def family_page(view):
    """Abre a página na família atual; quem não tem família vai criar a sua."""

    @wraps(view)
    @login_required(login_url="/app/login/")
    def wrapper(request, *args, **kwargs):
        family = get_current_family(request.user)
        if not family:
            return redirect("web:app_family")
        member = require_member(request.user, family.id)
        return view(request, family, member, *args, **kwargs)

    return wrapper


@family_page
def cost_of_living_view(request, family, member):
    """Quanto a casa precisa por mês, e o que fica fora dessa conta."""
    cost = get_cost_of_living(family.id, timezone.localdate())
    parts = [
        {"label": label, "rows": cost.categories[part]}
        for part, label in (
            (FIXED, "Contas fixas"),
            (NEEDED, "Variáveis: preciso"),
            (WANTED, "Quero"),
            (UNMARKED, "Ainda não marcado"),
        )
        if part in cost.categories
    ]
    return render(
        request,
        "web/custo_de_vida.html",
        {
            "family": family,
            "can_write": can_write(member),
            "cost": cost,
            "parts": parts,
        },
    )
