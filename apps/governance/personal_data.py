"""O que acontece com cada tipo de dado quando uma conta é removida.

Todo modelo do sistema tem uma regra aqui. Um teste falha quando aparece um modelo, um
vínculo com uma pessoa ou um campo de texto que a regra não conhece.
"""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from django.apps import apps

from .models import FamilyMember


class Action(StrEnum):
    DELETE = "Apaga o que é só da pessoa"
    WITH_PARENT = "É apagado junto com o registro a que pertence"
    KEEP = "Fica com a família, sem o nome da pessoa"
    CLEAN = "Fica, com os dados da pessoa apagados"
    NOT_PERSONAL = "Não é sobre uma pessoa"


@dataclass(frozen=True)
class Rule:
    action: Action
    reason: str
    # DELETE: o campo que diz de quem é o registro.
    owner: str = ""
    # Outros vínculos com uma pessoa. Ficam, e levam a uma conta sem nome.
    links: tuple[str, ...] = ()
    # Textos livres do que é da família. Não são mudados: só contados e listados.
    texts: tuple[str, ...] = ()
    # Textos que não são livres: códigos, ícones, impressões digitais.
    codes: tuple[str, ...] = ()
    # Caminho até a família, para achar os textos dela.
    family: str = ""
    # Quem escreveu: um usuário ou um membro (termina em member_id).
    author: str = ""
    # Quem não pode saber do registro: contá-lo para a pessoa estragaria a surpresa.
    hidden: tuple[str, ...] = ()


A = Action
_FAMILY_DATA = "Dado financeiro da família; mudar ou apagar alteraria os totais."
_SHARED = "O que é da família fica; o que é só da pessoa é apagado."

RULES: dict[str, Rule] = {
    # Contas e famílias
    "auth.User": Rule(
        A.CLEAN,
        "Os lançamentos da família dependem dela. Fica sem nome, e-mail, senha e permissões.",
        codes=("password", "username", "first_name", "last_name", "email"),
    ),
    "governance.Family": Rule(
        A.KEEP, "É de todos os membros.", texts=("name",), family="id"
    ),
    "governance.FamilyMember": Rule(
        A.CLEAN,
        "Os lançamentos apontam para o membro. O nome vira 'Membro removido'.",
        links=("user",),
        codes=("display_name",),
    ),
    "governance.FamilyInvitation": Rule(
        A.CLEAN,
        "Os pendentes são apagados; nos aceitos pela pessoa, o e-mail é trocado.",
        links=("invited_by",),
        codes=("email",),
    ),
    "governance.PendingRegistration": Rule(
        A.DELETE, "Cadastro não confirmado.", owner="user", codes=("family_name",)
    ),
    "governance.LoginAttempt": Rule(
        A.NOT_PERSONAL, "Só um código, que vence em até 1 hora.", codes=("key",)
    ),
    "governance.AnonymizationLog": Rule(
        A.KEEP,
        "Prova de que a remoção foi feita: código, data e contagens.",
        links=("target_user_id",),
        codes=("target_token", "counts"),
    ),
    "admin.LogEntry": Rule(
        A.CLEAN,
        "Registros sobre a pessoa perdem o nome; os feitos por ela apontam para a conta.",
        links=("user",),
        codes=("object_id", "object_repr", "change_message"),
    ),
    "sessions.Session": Rule(
        A.DELETE, "Acessos abertos. O dono está dentro dos dados, sem campo próprio."
    ),
    "auth.Permission": Rule(A.NOT_PERSONAL, "Lista do sistema."),
    "auth.Group": Rule(A.NOT_PERSONAL, "Lista do sistema."),
    "contenttypes.ContentType": Rule(A.NOT_PERSONAL, "Lista do sistema."),
    # Dinheiro da família
    "catalog.CategoryGroup": Rule(
        A.KEEP, _FAMILY_DATA, texts=("name",), family="family_id"
    ),
    "catalog.Category": Rule(
        A.KEEP, _FAMILY_DATA, texts=("name",), family="group__family_id"
    ),
    "accounts.Account": Rule(
        A.KEEP,
        _FAMILY_DATA,
        links=("owner_member_id",),
        texts=("name",),
        family="family_id",
    ),
    "accounts.CreditCardConfig": Rule(A.KEEP, _FAMILY_DATA),
    "ledger.InstallmentPlan": Rule(
        A.KEEP, _FAMILY_DATA, texts=("description",), family="family_id"
    ),
    "ledger.CreditCardStatement": Rule(A.KEEP, _FAMILY_DATA),
    "ledger.Transaction": Rule(
        A.KEEP,
        _FAMILY_DATA,
        links=("created_by_member_id",),
        texts=("description",),
        codes=("import_key",),
        family="family_id",
        author="created_by_member_id",
    ),
    "ledger.TransactionEntry": Rule(A.KEEP, _FAMILY_DATA),
    "ledger.TransactionSplit": Rule(
        A.KEEP, _FAMILY_DATA, links=("responsible_member_id",)
    ),
    "ledger.TransactionChange": Rule(
        A.KEEP,
        "Histórico dos lançamentos da família; pode ter descrições antigas.",
        links=("member_id",),
        texts=("items",),
        family="transaction__family_id",
        author="member_id",
    ),
    "ledger.BalanceCheck": Rule(A.KEEP, _FAMILY_DATA, links=("created_by_member_id",)),
    "planning.Budget": Rule(A.KEEP, _FAMILY_DATA),
    "planning.AnnualBill": Rule(
        A.KEEP, _FAMILY_DATA, texts=("name",), family="family_id"
    ),
    "planning.AnnualBillPayment": Rule(A.KEEP, _FAMILY_DATA),
    "integrations.ImportRule": Rule(
        A.KEEP, _FAMILY_DATA, texts=("pattern",), family="family_id"
    ),
    "integrations.BankStatementImport": Rule(
        A.KEEP,
        "Origem dos lançamentos da família.",
        texts=("filename",),
        family="family_id",
    ),
    "wealth.Asset": Rule(
        A.KEEP, _FAMILY_DATA, texts=("name", "institution", "code"), family="family_id"
    ),
    "wealth.AssetMovement": Rule(A.KEEP, _FAMILY_DATA),
    "wealth.AssetValue": Rule(A.KEEP, _FAMILY_DATA),
    "wealth.Liability": Rule(A.KEEP, _FAMILY_DATA, texts=("name",), family="family_id"),
    "wealth.DebtPayment": Rule(A.KEEP, _FAMILY_DATA),
    "wealth.FinancialGoal": Rule(
        A.KEEP,
        "Meta da família. O nome criado pelo sistema, 'Meta pessoal de…', é trocado.",
        texts=("name",),
        family="family_id",
    ),
    "wealth.InsurancePolicy": Rule(
        A.KEEP, _FAMILY_DATA, texts=("name",), family="family_id"
    ),
    # Podem ser da família ou só de uma pessoa
    "planning.Wish": Rule(
        A.DELETE,
        _SHARED,
        owner="owner",
        links=("created_by",),
        texts=("name",),
        family="family_id",
        author="created_by",
    ),
    "planning.WishEntry": Rule(
        A.WITH_PARENT,
        _SHARED,
        texts=("note",),
        family="wish__family_id",
        author="wish__created_by",
    ),
    "planning.WishPath": Rule(
        A.WITH_PARENT,
        _SHARED,
        texts=("name",),
        family="wish__family_id",
        author="wish__created_by",
    ),
    "dreams.Dream": Rule(
        A.DELETE,
        _SHARED,
        owner="owner",
        texts=("title", "why", "starting_point"),
        codes=("icon",),
        family="family_id",
    ),
    "dreams.DreamStep": Rule(
        A.WITH_PARENT, _SHARED, texts=("name",), family="dream__family_id"
    ),
    "dreams.MomentNote": Rule(
        A.DELETE,
        "Fala da própria pessoa: é apagada mesmo se foi mostrada à família.",
        owner="owner",
        codes=("text", "plan"),
    ),
    "dreams.LifeProfile": Rule(A.DELETE, "Ano de nascimento.", owner="user"),
    "daily.DailyItem": Rule(
        A.DELETE,
        _SHARED,
        owner="owner",
        links=("created_by",),
        texts=("name", "next_goal"),
        codes=("icon",),
        family="family_id",
        author="created_by",
    ),
    "daily.DailyInstallment": Rule(A.WITH_PARENT, _SHARED),
    "daily.DailyInvestment": Rule(
        A.WITH_PARENT,
        _SHARED,
        texts=("name", "place", "note"),
        family="item__family_id",
        author="item__created_by",
    ),
    "daily.DailyEntry": Rule(
        A.WITH_PARENT,
        _SHARED,
        texts=("note",),
        family="investment__item__family_id",
        author="investment__item__created_by",
    ),
    "gifts.GiftDate": Rule(
        A.DELETE,
        _SHARED,
        owner="owner",
        links=("created_by", "hidden_from"),
        texts=("name", "relationship", "notes"),
        codes=("suggestion",),
        hidden=("hidden_from",),
        family="family_id",
        author="created_by",
    ),
    "gifts.Gift": Rule(
        A.WITH_PARENT,
        _SHARED,
        links=("created_by", "hidden_from"),
        texts=("title", "link"),
        hidden=("hidden_from", "date__hidden_from"),
        family="date__family_id",
        author="created_by",
    ),
    "gifts.SkippedYear": Rule(A.WITH_PARENT, _SHARED),
    "gifts.DismissedNotice": Rule(A.DELETE, "Preferência da pessoa.", owner="user"),
    "gifts.GiftSettings": Rule(A.DELETE, "Preferência da pessoa.", owner="user"),
    "web.DismissedTip": Rule(
        A.DELETE, "Preferência da pessoa.", owner="user", codes=("key",)
    ),
    "web.HourValue": Rule(A.DELETE, "Só a pessoa vê.", owner="user"),
}


def delete_private_records(user_id: int) -> Counter:
    """Apaga o que é só da pessoa. Devolve quantos registros saíram, por modelo."""
    deleted = Counter()
    for label, rule in RULES.items():
        if rule.owner:
            records = apps.get_model(label).objects.filter(**{rule.owner: user_id})
            deleted.update(records.delete()[1])
    # As tabelas de ligação não interessam a quem lê.
    return Counter({label: n for label, n in deleted.items() if n and label in RULES})


def name_of(label: str) -> str:
    return str(apps.get_model(label)._meta.verbose_name)


# Textos da família que podem falar da pessoa

_PARTICLES = frozenset({"das", "dos", "del", "von", "van"})


@dataclass(frozen=True)
class FamilyText:
    label: str
    field: str
    object_id: object
    text: str
    is_author: bool
    has_name: bool


def _simplify(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text)
    return "".join(c for c in plain if not unicodedata.combining(c)).casefold()


def _split_words(text: str) -> set[str]:
    # Sem o sublinhado, para achar o nome em "extrato_ana.csv".
    return set(re.findall(r"[^\W_]{3,}", _simplify(text)))


def _read_text(value) -> str:
    """O histórico guarda uma lista de mudanças; só a descrição é texto livre."""
    if isinstance(value, str):
        return value
    return " → ".join(
        str(change.get(side, ""))
        for change in value or ()
        if isinstance(change, dict) and change.get("field") == "description"
        for side in ("old", "new")
    )


def list_family_texts(user) -> Iterator[FamilyText]:
    """Textos que ficam com a família e foram escritos pela pessoa ou têm o nome dela.

    Precisa ser chamada antes da remoção, enquanto o nome ainda é conhecido. O autor só
    é conhecido em parte dos modelos; nos outros, entram os textos com o nome.
    """
    members = list(FamilyMember.objects.filter(user=user))
    families = [member.family_id for member in members]
    member_ids = {member.id for member in members}
    names = (user.first_name, user.last_name, *(m.display_name for m in members))
    words = _split_words(" ".join(names)) - _PARTICLES
    emails = {_simplify(e) for e in (user.email, user.username) if "@" in e}
    for label, rule in RULES.items():
        if not rule.texts:
            continue
        fields = ("pk", rule.author or "pk", *rule.texts)
        rows = apps.get_model(label).objects.filter(**{f"{rule.family}__in": families})
        for path in rule.hidden:
            rows = rows.exclude(**{path: user})
        authors = member_ids if rule.author.endswith("member_id") else {user.pk}
        for pk, author, *values in rows.values_list(*fields).iterator():
            is_author = bool(rule.author) and author in authors
            for field, value in zip(rule.texts, values, strict=True):
                text = _read_text(value)
                if not text:
                    continue
                simple = _simplify(text)
                has_name = bool(words & _split_words(text)) or any(
                    e in simple for e in emails
                )
                if is_author or has_name:
                    yield FamilyText(label, field, pk, text, is_author, has_name)
