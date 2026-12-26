"""Mapa dos sonhos e linha da vida.

Toda leitura passa por `visible_dreams` e `visible_notes`: são elas que garantem
que ninguém veja o que é só de outra pessoa, mesmo na mesma família.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q

from apps.daily.links import list_bought
from apps.governance.models import FamilyMember
from apps.governance.services import can_write
from apps.planning.reserve import list_goals
from apps.wealth.models import FinancialGoal, Liability
from apps.wealth.services import GoalProgress, get_goal_progress, save_goal

from .models import Dream, DreamStep, LifeProfile, MomentNote

MAX_YEARS = 80
DISTANCES = (2, 3, 5, 10, 20, 30)
NEW_GOAL = "nova"


def get_horizons(today: date) -> list[tuple[int, str]]:
    """Anos sugeridos no registro: só o ano é guardado.

    As distâncias contam a partir do ano da edição (27 → 2027), ou do atual se ele
    já passou: em dezembro de 2026, "30 anos" é 2057.
    """
    base = max(2000 + int(settings.APP_EDITION), today.year)
    near = [(today.year, "Este ano"), (today.year + 1, "Ano que vem")]
    return near + [(base + years, f"{years} anos") for years in DISTANCES]


def check_year(year: int, today: date, current: int | None = None) -> None:
    if year != current and not today.year <= year <= today.year + MAX_YEARS:
        raise ValidationError(
            f"Escolha um ano entre {today.year} e {today.year + MAX_YEARS}."
        )


def visible_dreams(user, family_id: UUID):
    """Sonhos da família e os que são só desta pessoa."""
    steps = DreamStep.objects.order_by("target_year", "created_at", "id")
    return (
        Dream.objects.filter(Q(family_id=family_id) | Q(owner=user))
        .prefetch_related(Prefetch("steps", queryset=steps))
        .order_by("target_year", "title", "id")
    )


def visible_notes(user, family_id: UUID):
    """Anotações da pessoa e as que alguém ainda na família compartilhou com ela."""
    members = FamilyMember.objects.filter(family_id=family_id).values("user_id")
    return (
        MomentNote.objects.filter(
            Q(owner=user) | Q(shared_family_id=family_id, owner_id__in=members)
        )
        .select_related("owner", "dream")
        .order_by("created_at", "id")
    )


def can_change(dream: Dream, user, member: FamilyMember) -> bool:
    if dream.is_private:
        return dream.owner_id == user.id
    return dream.family_id == member.family_id and can_write(member)


def require_change(dream: Dream, user, member: FamilyMember) -> None:
    if not can_change(dream, user, member):
        raise PermissionDenied("Seu papel neste núcleo permite apenas visualização.")


def set_scope(dream: Dream, *, shared: bool, user, member: FamilyMember) -> None:
    """Da família ou só da pessoa. Um sonho da família não volta a ser de um só."""
    if not shared:
        if dream.family_id is None:
            dream.owner = user
        return
    if not can_write(member):
        raise PermissionDenied("Seu papel neste núcleo permite apenas visualização.")
    dream.family_id, dream.owner = member.family_id, None


def resolve_goal(
    choice: str, *, member: FamilyMember, name: str, amount: Decimal | None, year: int
) -> UUID | None:
    """Meta escolhida, ou uma nova com este valor até o fim do ano escolhido."""
    if not choice:
        return None
    if choice != NEW_GOAL:
        return UUID(choice)
    if not can_write(member):
        raise PermissionDenied("Seu papel neste núcleo permite apenas visualização.")
    if not amount:
        raise ValidationError("Para criar a meta, informe o valor.")
    return save_goal(
        FinancialGoal(
            family_id=member.family_id,
            name=name,
            target_amount=amount,
            target_date=date(year, 12, 31),
        )
    ).id


def name_goal(dream: Dream, name: str, member: FamilyMember) -> str:
    """A meta é da família: não leva o nome de um sonho que é só da pessoa."""
    return _name_private_goal(member.display_name) if dream.is_private else name


def _name_private_goal(person: str) -> str:
    return f"Meta pessoal de {person}"[:120]


def private_goals(user_id: int):
    """Metas que o sistema nomeou com o nome da pessoa, pelos sonhos só dela."""
    dreams = Dream.objects.filter(owner_id=user_id)
    steps = DreamStep.objects.filter(dream__in=dreams)
    return FinancialGoal.objects.filter(
        Q(id__in=dreams.values("goal_id")) | Q(id__in=steps.values("goal_id")),
        name__startswith=_name_private_goal(""),
    )


def rename_private_goals(user_id: int, new_name: str) -> None:
    private_goals(user_id).update(name=_name_private_goal(new_name))


def save_item(item) -> None:
    """O id de um item novo vem do formulário: nunca pode gravar por cima de outro."""
    try:
        with transaction.atomic():
            item.save(force_insert=item._state.adding)
    except IntegrityError as exc:
        raise ValidationError("Este envio já foi feito. Abra a página de novo.") from exc


@transaction.atomic
def save_dream(
    dream: Dream, *, shared: bool, goal: str, user, member: FamilyMember, today: date
) -> Dream:
    before = Dream.objects.filter(id=dream.id).values_list("target_year", flat=True).first()
    check_year(dream.target_year, today, before)
    set_scope(dream, shared=shared, user=user, member=member)
    dream.goal_id = resolve_goal(
        goal,
        member=member,
        name=name_goal(dream, dream.title, member),
        amount=dream.amount,
        year=dream.target_year,
    )
    save_item(dream)
    return dream


@transaction.atomic
def save_step(
    step: DreamStep, *, goal: str, amount: Decimal | None, member: FamilyMember, today: date
) -> DreamStep:
    before = DreamStep.objects.filter(id=step.id).values_list("target_year", flat=True).first()
    check_year(step.target_year, today, before)
    if step.target_year > max(step.dream.target_year, today.year + 1):
        raise ValidationError(
            f"A etapa vem antes do sonho: escolha um ano até {step.dream.target_year}."
        )
    step.goal_id = resolve_goal(
        goal,
        member=member,
        name=name_goal(step.dream, step.name, member),
        amount=amount,
        year=step.target_year,
    )
    save_item(step)
    return step


@dataclass(frozen=True)
class StepView:
    step: DreamStep
    progress: GoalProgress | None


@dataclass(frozen=True)
class DreamView:
    dream: Dream
    progress: GoalProgress | None
    steps: list[StepView]
    can_change: bool
    is_late: bool

    @property
    def next_step(self) -> StepView | None:
        return next((view for view in self.steps if not view.step.done_on), None)

    @property
    def month_progress(self) -> GoalProgress | None:
        """A meta que diz quanto guardar neste mês: da próxima etapa ou do sonho."""
        if self.next_step and self.next_step.progress:
            return self.next_step.progress
        return self.progress

    @property
    def steps_done(self) -> int:
        return sum(1 for view in self.steps if view.step.done_on)


def describe_dreams(dreams, *, user, member: FamilyMember, today: date) -> list[DreamView]:
    """Junta cada sonho às metas da família atual, sem somar valores."""
    dreams = list(dreams)
    goal_ids = {d.goal_id for d in dreams} | {s.goal_id for d in dreams for s in d.steps.all()}
    progress = {}
    if goal_ids - {None}:
        progress = {
            goal.id: get_goal_progress(goal, today)
            for goal in list_goals(member.family_id, today)
            if goal.id in goal_ids
        }
    return [
        DreamView(
            dream=dream,
            progress=progress.get(dream.goal_id),
            steps=[StepView(step, progress.get(step.goal_id)) for step in dream.steps.all()],
            can_change=can_change(dream, user, member),
            is_late=dream.achieved_on is None and dream.target_year < today.year,
        )
        for dream in dreams
    ]


@dataclass
class Chapter:
    """Um ano da história: o que foi vivido, ou o que se quer viver."""

    year: int
    ages: list[tuple[str, int]] = field(default_factory=list)
    dreams: list[Dream] = field(default_factory=list)
    steps: list[DreamStep] = field(default_factory=list)
    achievements: list[tuple[date, str]] = field(default_factory=list)


@dataclass(frozen=True)
class LifeLine:
    past: list[Chapter]
    current: Chapter
    future: list[Chapter]
    late: list[Dream]


def get_life_line(user, family_id: UUID, today: date) -> LifeLine:
    dreams = list(visible_dreams(user, family_id))
    births = list(
        FamilyMember.objects.filter(family_id=family_id, user__life_profile__isnull=False)
        .order_by("user__life_profile__birth_year", "display_name")
        .values_list("display_name", "user__life_profile__birth_year")
    )
    chapters = defaultdict(lambda: None)

    def chapter(year: int) -> Chapter:
        if chapters[year] is None:
            ages = [(name, year - birth) for name, birth in births if year >= birth]
            chapters[year] = Chapter(year, ages)
        return chapters[year]

    chapter(today.year)
    chapter(today.year + 1)
    late, lived_goals = [], set()
    for dream in dreams:
        steps = list(dream.steps.all())
        if dream.achieved_on:
            lived_goals |= {dream.goal_id, *(step.goal_id for step in steps)}
            chapter(dream.achieved_on.year).achievements.append(
                (dream.achieved_on, f"Sonho realizado: {dream.title}")
            )
            continue
        if dream.target_year < today.year:
            late.append(dream)
        else:
            chapter(dream.target_year).dreams.append(dream)
        for step in steps:
            if step.done_on:
                chapter(step.done_on.year).achievements.append(
                    (step.done_on, f"Etapa cumprida: {step.name}")
                )
            else:
                # O que ficou para trás continua sendo o próximo passo.
                chapter(max(step.target_year, today.year)).steps.append(step)
    for item in list_bought(user, family_id):
        chapter(item.bought_on.year).achievements.append(
            (item.bought_on, f"Comprado: {item.name}")
        )
    for goal in FinancialGoal.objects.filter(family_id=family_id, reached_on__isnull=False):
        # A meta de um sonho realizado já está contada por ele.
        if goal.id not in lived_goals:
            label = "Reserva completa" if goal.reserve_months else "Meta alcançada"
            chapter(goal.reached_on.year).achievements.append(
                (goal.reached_on, f"{label}: {goal.name}")
            )
    for debt in Liability.objects.filter(family_id=family_id, settled_on__isnull=False):
        chapter(debt.settled_on.year).achievements.append(
            (debt.settled_on, f"Dívida quitada: {debt.name}")
        )
    ordered = [chapters[year] for year in sorted(chapters)]
    for item in ordered:
        item.achievements.sort()
    return LifeLine(
        past=[item for item in ordered if item.year < today.year],
        current=chapters[today.year],
        future=[item for item in ordered if item.year > today.year],
        late=late,
    )


def save_birth_year(user, year: int | None, today: date) -> None:
    if year is None:
        LifeProfile.objects.filter(user=user).delete()
        return
    if not today.year - 120 <= year <= today.year:
        raise ValidationError("Confira o ano de nascimento.")
    LifeProfile.objects.update_or_create(user=user, defaults={"birth_year": year})
