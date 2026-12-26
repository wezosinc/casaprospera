"""Textos livres da família que falam de uma pessoa: achar, mostrar e trocar o nome."""

import hashlib
import re
import unicodedata
from collections.abc import Collection, Iterator
from dataclasses import dataclass

from django.apps import apps
from django.db import IntegrityError, transaction
from django.db.models import F

from .models import FamilyMember
from .personal_data import RULES, visible_records

REMOVED_MEMBER = "Membro removido"
_PARTICLES = frozenset({"das", "dos", "del", "von", "van"})
# Sem o sublinhado, para achar o nome em "extrato_ana.csv".
_WORD = re.compile(r"[^\W_]{3,}")
_BETWEEN = re.compile(r"\s+(?:d[aeo]s?\s+)?", re.IGNORECASE)


def _simplify(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


class PersonName:
    """O nome e o e-mail de uma pessoa, para achar em um texto."""

    def __init__(self, user, members: Collection[FamilyMember]):
        names = (user.first_name, user.last_name, *(m.display_name for m in members))
        self.words = {_simplify(w) for w in _WORD.findall(" ".join(names))} - _PARTICLES
        emails = {e.strip() for e in (user.email, user.username) if "@" in e}
        self.emails = [re.compile(re.escape(e), re.IGNORECASE) for e in emails]

    def _find(self, text: str) -> list[tuple[int, int]]:
        spans = [m.span() for pattern in self.emails for m in pattern.finditer(text)]
        spans += [
            m.span() for m in _WORD.finditer(text) if _simplify(m[0]) in self.words
        ]
        joined = []
        for start, end in sorted(spans):
            # "Ana dos Santos" é um nome só; e a palavra pode estar dentro do e-mail.
            if joined and (
                start <= joined[-1][1] or _BETWEEN.fullmatch(text, joined[-1][1], start)
            ):
                joined[-1] = (joined[-1][0], max(end, joined[-1][1]))
            else:
                joined.append((start, end))
        return joined

    def is_in(self, text: str) -> bool:
        return bool(self._find(unicodedata.normalize("NFC", text)))

    def replace(self, text: str, limit: int | None = None) -> str:
        """Troca só o nome. Se não couber, ou em um endereço, usa asteriscos."""
        text = unicodedata.normalize("NFC", text)

        def build(new):
            parts, last = [], 0
            for start, end in self._find(text):
                parts += [text[last:start], new]
                last = end
            return "".join((*parts, text[last:]))

        is_link = text.lower().startswith(("http://", "https://"))
        result = "" if is_link else build(REMOVED_MEMBER)
        return (
            result
            if result and (limit is None or len(result) <= limit)
            else build("***")
        )


@dataclass(frozen=True)
class FamilyText:
    label: str
    field: str
    object_id: object
    text: str
    is_author: bool
    has_name: bool
    # Nome de quem escreveu; vazio quando o sistema não sabe.
    author: str
    # Como fica com o nome trocado.
    preview: str


def _read_text(value, rewrite=str) -> str:
    """O histórico guarda uma lista de mudanças; só a descrição é texto livre."""
    if isinstance(value, str):
        return rewrite(value)
    return " → ".join(
        rewrite(str(change.get(side, "")))
        for change in value or ()
        if isinstance(change, dict) and change.get("field") == "description"
        for side in ("old", "new")
    )


def _limit(label: str, field: str) -> int | None:
    return apps.get_model(label)._meta.get_field(field).max_length


def list_family_texts(user, *, except_families=frozenset()) -> Iterator[FamilyText]:
    """Textos que ficam com a família e foram escritos pela pessoa ou têm o nome dela.

    Precisa ser chamada antes da remoção, enquanto o nome ainda é conhecido. O autor só
    é conhecido em parte dos modelos; nos outros, entram os textos com o nome.
    """
    # Aqui para evitar a importação circular entre os módulos.
    from apps.dreams.services import private_goals

    # Estas a remoção sempre renomeia: não há o que escolher.
    renamed = set(private_goals(user.pk).values_list("pk", flat=True))
    own = [
        member
        for member in FamilyMember.objects.filter(user=user)
        if member.family_id not in except_families
    ]
    families = {member.family_id for member in own}
    everyone = list(FamilyMember.objects.filter(family_id__in=families))
    names = {member.id: member.display_name for member in everyone}
    # Usuário e membro têm números de tipos diferentes: não se confundem.
    names |= {member.user_id: member.display_name for member in everyone}
    mine = {user.pk, *(member.id for member in own)}
    person = PersonName(user, own)
    for label, rule in RULES.items():
        if not rule.texts:
            continue
        rows = visible_records(label, user, families).filter(
            **{f"{rule.family}__in": families}
        )
        for pk, author, *values in rows.values_list(
            "pk", rule.author or "pk", *rule.texts
        ).iterator():
            if label == "wealth.FinancialGoal" and pk in renamed:
                continue
            author = author if rule.author else None
            for field, value in zip(rule.texts, values, strict=True):
                text = _read_text(value)
                has_name = person.is_in(text)
                if not text or not (author in mine or has_name):
                    continue
                limit = _limit(label, field)

                def rewrite(part, limit=limit):
                    return person.replace(part, limit)

                yield FamilyText(
                    label,
                    field,
                    pk,
                    text,
                    is_author=author in mine,
                    has_name=has_name,
                    author=names.get(author, ""),
                    preview=_read_text(value, rewrite) if has_name else text,
                )


@dataclass
class TextGroup:
    """Textos iguais, do mesmo tipo e da mesma pessoa, mostrados em uma linha só."""

    sample: FamilyText
    items: list[FamilyText]

    @property
    def key(self) -> str:
        """Muda se surgir ou sair um texto: a escolha vale só para o que foi mostrado."""
        s = self.sample
        parts = [
            s.label,
            s.field,
            s.text,
            s.author,
            *sorted(str(i.object_id) for i in self.items),
        ]
        return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def group_named_texts(texts: Collection[FamilyText]) -> list[TextGroup]:
    """Os que têm o nome da pessoa: primeiro os dela, depois sem autor e de outros."""
    groups = {}
    for item in texts:
        if item.has_name:
            place = (item.label, item.field, item.text, item.is_author, item.author)
            groups.setdefault(place, TextGroup(item, [])).items.append(item)
    order = {label: index for index, label in enumerate(RULES)}
    return sorted(
        groups.values(),
        key=lambda g: (
            not g.sample.is_author,
            bool(g.sample.author),
            order[g.sample.label],
            g.sample.text.casefold(),
        ),
    )


def sum_keys(groups: Collection[TextGroup]) -> str:
    """Um resumo da lista mostrada, para notar se ela mudou."""
    keys = "".join(sorted(group.key for group in groups))
    return hashlib.sha256(keys.encode()).hexdigest()[:16]


def replace_names(user, groups: Collection[TextGroup]) -> int:
    """Troca o nome nestes textos. Só o nome muda; o resto fica igual."""
    person = PersonName(user, FamilyMember.objects.filter(user=user))
    total = 0
    for item in (item for group in groups for item in group.items):
        records = apps.get_model(item.label).objects.filter(pk=item.object_id)
        value = records.values_list(item.field, flat=True).first()
        if value is None:
            continue
        limit = _limit(item.label, item.field)
        if isinstance(value, str):
            new = person.replace(value, limit)
        else:
            new = [
                {
                    k: person.replace(v)
                    if k in ("old", "new") and isinstance(v, str)
                    else v
                    for k, v in change.items()
                }
                if change.get("field") == "description"
                else change
                for change in value
            ]
        # Quem está com o lançamento aberto recebe o aviso de que ele mudou.
        extra = (
            {"version": F("version") + 1} if item.label == "ledger.Transaction" else {}
        )
        _save_unique(records, item.field, new, limit, extra)
        total += 1
    return total


def _save_unique(records, field: str, value, limit: int | None, extra: dict) -> None:
    """Alguns nomes não se repetem na família: o segundo ganha um número."""
    for number in range(1, 1000):
        new = value
        if number > 1:
            suffix = f" {number}"
            new = f"{value[: limit - len(suffix) if limit else None]}{suffix}"
        try:
            with transaction.atomic():
                records.update(**{field: new}, **extra)
            return
        except IntegrityError:
            if not isinstance(value, str) or number == 999:
                raise
