"""O arquivo "Meus dados": tudo o que a pessoa tem no sistema, para ler ou levar embora.

Uma planilha (CSV) por assunto e um arquivo JSON com o mesmo conteúdo. É montado na hora
e não fica guardado. Um teste falha quando um campo novo não está em nenhuma das listas.
"""

import csv
import io
import json
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from django.apps import apps
from django.db.models import Q
from django.utils import timezone

from apps.governance.models import FamilyInvitation, FamilyMember
from apps.governance.personal_data import RULES, visible_records

from .views import CHANGE_LABELS

# Uma planilha pode executar um texto que começa assim.
FORMULA_STARTS = ("=", "+", "-", "@", "＝", "＋", "－", "＠")
# Pedaços lidos do banco por vez.
CHUNK = 2000


@dataclass(frozen=True)
class Table:
    title: str
    label: str
    # {título da coluna: campo}
    columns: dict[str, str]
    # Campos que não entram: códigos internos e ligações que não dizem nada a quem lê.
    omitted: frozenset[str] = field(default_factory=frozenset)


def _table(title, label, omitted="", /, **columns) -> Table:
    names = {key.replace("_", " "): value for key, value in columns.items()}
    return Table(title, label, names, frozenset(omitted.split()))


ID = "id"
TABLES = (
    # Dinheiro da família
    _table("Contas", "accounts.Account", ID, Família="family_id", Nome="name", Tipo="type",
           Dono="owner_member_id", Saldo_inicial="initial_balance", Ativa="is_active",
           Criada_em="created_at"),
    _table("Cartões", "accounts.CreditCardConfig", Conta="account", Fecha_no_dia="closing_day",
           Vence_no_dia="due_day", Limite="limit_amount"),
    _table("Faturas", "ledger.CreditCardStatement", ID, Conta="account_id",
           Mês="reference_month", Fecha_em="closing_date", Vence_em="due_date",
           Situação="status"),
    _table("Grupos de categorias", "catalog.CategoryGroup", ID, Família="family_id",
           Nome="name", Tipo="dimension"),
    _table("Categorias", "catalog.Category", ID, Grupo="group", Nome="name",
           Natureza="default_nature", Prioridade="default_priority", Ativa="is_active"),
    _table("Lançamentos", "ledger.Transaction", "import_key import_id version",
           Código="id", Família="family_id", Data="competence_date", Pago_em="cash_date",
           Tipo="type", Descrição="description", Valor="total_amount", Situação="status",
           Forma_de_pagamento="payment_method", Parcelamento="installment_plan",
           Fatura="statement", Lançado_por="created_by_member_id", Criado_em="created_at"),
    _table("Lançamentos por conta", "ledger.TransactionEntry", ID,
           Código_do_lançamento="transaction", Conta="account_id", Valor="amount"),
    _table("Lançamentos por categoria", "ledger.TransactionSplit", ID,
           Código_do_lançamento="transaction", Categoria="category_id",
           Responsável="responsible_member_id", Valor="amount", Natureza="nature",
           Prioridade="priority", Este_gasto_foi="own_need"),
    _table("Alterações de lançamentos", "ledger.TransactionChange", ID,
           Código_do_lançamento="transaction", Quem_mudou="member_id", O_que_mudou="items",
           Quando="created_at"),
    _table("Parcelamentos", "ledger.InstallmentPlan", ID, Família="family_id",
           Descrição="description", Parcelas="total_installments", Valor_total="total_amount",
           Criado_em="created_at"),
    _table("Conferências de saldo", "ledger.BalanceCheck", ID, Família="family_id",
           Conta="account_id", Data="date", Saldo_no_banco="bank_balance",
           Conferido_por="created_by_member_id", Alterada_em="updated_at"),
    _table("Orçamentos", "planning.Budget", ID, Família="family_id", Mês="reference_month",
           Categoria="category_id", Previsto="planned_amount"),
    _table("Contas anuais", "planning.AnnualBill", ID, Família="family_id", Nome="name",
           Valor="amount", Já_separado="saved_amount", Categoria="category_id",
           Próximo_vencimento="next_due"),
    _table("Pagamentos de contas anuais", "planning.AnnualBillPayment", ID, Conta_anual="bill",
           Mês="due_month", Código_do_lançamento="transaction_id"),
    _table("Regras de importação", "integrations.ImportRule", ID, Família="family_id",
           Texto="pattern", Categoria="category_id", Ativa="is_active"),
    _table("Arquivos importados", "integrations.BankStatementImport", ID, Família="family_id",
           Conta="account_id", Tipo="source_type", Arquivo="filename", Linhas="rows_count",
           Ajuste_do_saldo="balance_adjustment", Importado_em="imported_at"),
    _table("Bens e investimentos", "wealth.Asset", ID, Família="family_id", Nome="name",
           Tipo="type", Valor_atual="current_value", Investimento="kind",
           Instituição="institution", Código="code", Dá_para_resgatar="liquidity",
           Disponível_em="available_from", Conta="account_id", Meta="goal_id",
           Sonho="dream_id", Alterado_em="updated_at"),
    _table("Movimentos de investimentos", "wealth.AssetMovement", ID, Investimento="asset",
           Data="date", Tipo="kind", Valor="amount", Código_do_lançamento="transaction_id",
           Criado_em="created_at"),
    _table("Valores de bens", "wealth.AssetValue", ID, Bem="asset", Data="date", Valor="value",
           Origem="source", Registrado_em="recorded_at"),
    _table("Dívidas", "wealth.Liability", ID, Família="family_id", Nome="name", Tipo="type",
           Valor_original="original_amount", Saldo_devedor="outstanding_balance",
           Juros="interest_rate", Período_dos_juros="rate_period",
           Parcela="installment_amount", Vence_no_dia="due_day",
           Parcelas_restantes="remaining_installments", Acompanhamento="tracking",
           Saldo_em="balance_date", Quitada_em="settled_on", Cadastrada_em="registered_on",
           Alterada_em="updated_at"),
    _table("Pagamentos de dívidas", "wealth.DebtPayment", ID, Dívida="debt", Data="date",
           Valor="amount", Saldo_depois="balance_after",
           Código_do_lançamento="transaction_id", Criado_em="created_at"),
    _table("Metas", "wealth.FinancialGoal", ID, Família="family_id", Nome="name",
           Valor="target_amount", Já_guardado="current_amount", Data="target_date",
           Meses_de_reserva="reserve_months", Alcançada_em="reached_on"),
    _table("Seguros", "wealth.InsurancePolicy", ID, Família="family_id", Nome="name",
           Tipo="type", Cobertura="coverage_amount", Por_mês="monthly_premium",
           Vence_em="expiration_date"),
    # Da família ou só da pessoa
    _table("Sonhos", "dreams.Dream", f"{ID} icon color", Família="family_id", Só_eu="owner",
           Sonho="title", Por_quê="why", Ponto_de_partida="starting_point", Área="area",
           Ano="target_year", Valor="amount", Meta="goal_id", Realizado_em="achieved_on",
           Criado_em="created_at"),
    _table("Etapas dos sonhos", "dreams.DreamStep", ID, Sonho="dream", Etapa="name",
           Ano="target_year", Meta="goal_id", Feita_em="done_on", Criada_em="created_at"),
    _table("Cofrinhos", "planning.Wish", f"{ID} color", Família="family_id", Só_eu="owner",
           Criado_por="created_by", Nome="name", Preço="price", Categoria="category_id",
           Esperar_até="wait_until", Quero_em="wanted_on", Situação="status",
           Decidido_em="decided_on", Criado_em="created_at"),
    _table("Registros dos cofrinhos", "planning.WishEntry", ID, Cofrinho="wish", Data="date",
           Tipo="kind", Valor="amount", Anotação="note",
           Código_do_lançamento="transaction_id", Criado_em="created_at"),
    _table("Caminhos dos cofrinhos", "planning.WishPath", ID, Cofrinho="wish", Nome="name",
           Rende_por_mês="rate", Rende_no_pior_caso="low_rate", Perda_possível="loss_percent",
           Criado_em="created_at"),
    _table("Zona de combate", "daily.DailyItem", f"{ID} icon color", Família="family_id",
           Só_eu="owner", Criado_por="created_by", Nome="name", Preço="price",
           Quero_em="wanted_on", Total_planejado="planned_total", Aportes="planned_count",
           Por_mês="planned_monthly", Primeiro_mês="planned_from",
           Retorno_esperado="expected_return", Período_do_retorno="return_period",
           Paga_com="pays_with", Depois_vai_para="next_item", Outro_destino="next_goal",
           Encerrado_em="closed_on", Comprado_em="bought_on", Valor_usado="used_amount",
           Código_do_lançamento="transaction_id", Criado_em="created_at"),
    _table("Zona de combate - aportes", "daily.DailyInstallment", ID, Objetivo="item",
           Número="number", Data="date", Valor="amount", Extra="is_extra"),
    _table("Zona de combate - investimentos", "daily.DailyInvestment", ID, Objetivo="item",
           Nome="name", Onde="place", Anotação="note", Conta="account_id", Bem="asset_id",
           Criado_em="created_at"),
    _table("Zona de combate - lançamentos", "daily.DailyEntry", f"{ID} installment move_id",
           Investimento="investment", Data="date", Tipo="kind", Valor="amount",
           Anotação="note", Total_informado="new_value", Foi_a_compra="is_purchase",
           Criado_em="created_at"),
    _table("Datas de presentes", "gifts.GiftDate", f"{ID} suggestion hidden_from",
           Família="family_id", Só_eu="owner", Criada_por="created_by", Tipo="kind",
           Nome="name", Relação="relationship", Repete="repeats", Dia="day", Mês="month",
           Ano="year", Valor_previsto="planned_amount", Avisar_antes_em_dias="notice_days",
           Anotações="notes", Criada_em="created_at"),
    _table("Presentes", "gifts.Gift", f"{ID} hidden_from marked_at", Data="date",
           Para="person", Criado_por="created_by", Presente="title", Endereço="link",
           Preço="price", Situação="status", Ano="year", Valor_pago="amount",
           Comprado_em="bought_on", Falta_comprar_mais="more_to_buy",
           Código_do_lançamento="transaction_id", Criado_em="created_at"),
    _table("Anos sem presente", "gifts.SkippedYear", ID, Data="date", Ano="year"),
    # Só da pessoa
    _table("Meu momento", "dreams.MomentNote", f"{ID} owner", Tipo="kind", Texto="text",
           Plano="plan", Sonho="dream", Mostrada_para="shared_family_id",
           Criada_em="created_at"),
    _table("Ano de nascimento", "dreams.LifeProfile", f"{ID} user", Ano="birth_year"),
    _table("Valor da minha hora", "web.HourValue", f"{ID} user", Valor="amount"),
    _table("Preferências de presentes", "gifts.GiftSettings", f"{ID} user",
           Avisar_antes_em_dias="notice_days", Já_guardado="saved_amount"),
)  # fmt: skip

# Modelos fora do arquivo, com o motivo.
LEFT_OUT = {
    "auth.User": "Está em 'Minha conta', sem a senha.",
    "governance.Family": "O nome está em 'Famílias'.",
    "governance.FamilyMember": "Está em 'Famílias'.",
    "governance.FamilyInvitation": "Está em 'Convites', sem o código que abre o convite.",
    "governance.PendingRegistration": "Só existe antes de a conta ser confirmada.",
    "governance.LoginAttempt": "Só códigos, sem dizer de quem.",
    "governance.AnonymizationLog": "Só existe para contas removidas.",
    "admin.LogEntry": "Registro de trabalho da equipe.",
    "sessions.Session": "Códigos de acesso.",
    "auth.Permission": "Lista do sistema.",
    "auth.Group": "Lista do sistema.",
    "contenttypes.ContentType": "Lista do sistema.",
    "gifts.DismissedNotice": "Avisos fechados: poderia revelar uma surpresa.",
    "web.DismissedTip": "Dicas fechadas, sem conteúdo.",
}

# Campos que guardam só o código de outro registro.
LINKS = {
    "account_id": "accounts.Account",
    "asset_id": "wealth.Asset",
    "category_id": "catalog.Category",
    "dream_id": "dreams.Dream",
    "goal_id": "wealth.FinancialGoal",
}
MEMBER_LINKS = ("owner_member_id", "created_by_member_id", "responsible_member_id", "member_id")
# O nome que identifica cada registro citado por outro.
NAMES = {
    "accounts.Account": "name",
    "catalog.Category": "name",
    "catalog.CategoryGroup": "name",
    "daily.DailyInvestment": "name",
    "daily.DailyItem": "name",
    "dreams.Dream": "title",
    "gifts.GiftDate": "name",
    "ledger.CreditCardStatement": "reference_month",
    "ledger.InstallmentPlan": "description",
    "planning.AnnualBill": "name",
    "planning.Wish": "name",
    "wealth.Asset": "name",
    "wealth.FinancialGoal": "name",
    "wealth.Liability": "name",
}


class _Reader:
    """Lê as tabelas trocando os códigos pelos nomes, só do que a pessoa pode ver."""

    def __init__(self, user):
        self.user = user
        self.members = list(
            FamilyMember.objects.filter(user=user, removed_at__isnull=True)
            .select_related("family")
            .order_by("created_at", "id")
        )
        self.families = {m.family_id: m.family.name for m in self.members}
        people = list(
            FamilyMember.objects.filter(family_id__in=self.families).order_by("created_at", "id")
        )
        self.people = {p.id: p.display_name for p in people}
        self.users = {p.user_id: p.display_name for p in people}
        self.everyone = people
        self.names = {}

    def rows(self, label: str):
        rule = RULES[label]
        if rule.owner and not rule.family:
            return apps.get_model(label).objects.filter(**{rule.owner: self.user})
        return visible_records(label, self.user, list(self.families))

    def name_of(self, label: str, key):
        if label not in self.names:
            rows = self.rows(label).values_list("pk", NAMES[label])
            self.names[label] = {str(pk): name for pk, name in rows.iterator()}
        # O que a pessoa não pode ver fica em branco, sem dizer que existe.
        return self.names[label].get(str(key), "")

    def _read(self, field, value):
        name = field.name
        if name == "owner":
            return value is not None
        if value is None:
            return None
        if name in ("family_id", "shared_family_id"):
            return self.families.get(value, "")
        if name in MEMBER_LINKS:
            return self.people.get(value, "")
        if name == "items":
            return self._describe_changes(value)
        if name in LINKS:
            return self.name_of(LINKS[name], value)
        if field.is_relation:
            target = field.related_model._meta.label
            if target == "auth.User":
                return self.users.get(value, "")
            # O código do lançamento está na planilha dele.
            return str(value) if target == "ledger.Transaction" else self.name_of(target, value)
        if field.choices:
            return str(dict(field.flatchoices).get(value, value))
        return value

    def _describe_changes(self, items) -> str:
        def show(name, value):
            return self.name_of(LINKS[name], value) if name in LINKS else value or ""

        return "; ".join(
            f"{CHANGE_LABELS.get(c['field'], c['field'])}: "
            f"{show(c['field'], c.get('old'))} → {show(c['field'], c.get('new'))}"
            for c in items or ()
        )

    def table(self, table: Table) -> list[dict]:
        meta = apps.get_model(table.label)._meta
        fields = [meta.get_field(name) for name in table.columns.values()]
        dates = [f.attname for f in fields if f.name in ("competence_date", "date", "created_at")]
        rows = self.rows(table.label).order_by(*dates, "pk")
        return [
            {
                title: self._read(field, value)
                for title, field, value in zip(table.columns, fields, values, strict=True)
            }
            for values in rows.values_list(*(f.attname for f in fields)).iterator(CHUNK)
        ]


def _account_tables(reader: _Reader) -> dict[str, list[dict]]:
    user = reader.user
    mine = {m.family_id for m in reader.members}
    emails = {e.strip() for e in (user.email, user.username) if e.strip()}
    received = Q(pk__in=[])
    for email in emails:
        received |= Q(email__iexact=email)
    invitations = FamilyInvitation.objects.filter(received | Q(invited_by=user))
    return {
        "Minha conta": [
            {
                "Nome": user.first_name,
                "Sobrenome": user.last_name,
                "Usuário": user.get_username(),
                "E-mail": user.email,
                "Conta criada em": user.date_joined,
                "Último acesso": user.last_login,
            }
        ],
        "Famílias": [
            {
                "Família": reader.families[person.family_id],
                "Pessoa": person.display_name,
                "Papel": person.get_role_display(),
                "Sou eu": person.user_id == user.pk,
                "Entrou em": person.created_at,
            }
            for person in reader.everyone
        ],
        "Convites": [
            {
                "Família": invitation.family.name,
                "E-mail convidado": invitation.email,
                "Papel": invitation.get_role_display(),
                "Enviado por mim": invitation.invited_by_id == user.pk,
                "Enviado em": invitation.created_at,
                "Aceito em": invitation.accepted_at,
            }
            for invitation in invitations.select_related("family").order_by("created_at", "id")
            # Um convite de outra família só aparece se foi para esta pessoa.
            if invitation.family_id in mine or invitation.email.strip().lower()
            in {e.lower() for e in emails}
        ],
    }


def collect_personal_data(user) -> dict[str, list[dict]]:
    """Tudo o que entra no arquivo: {assunto: linhas}. Assuntos vazios ficam fora."""
    reader = _Reader(user)
    found = _account_tables(reader)
    for table in TABLES:
        found[table.title] = reader.table(table)
    return {title: rows for title, rows in found.items() if rows}


# Como cada valor aparece


def _to_cell(value) -> str:
    """Para uma planilha em português: vírgula nos decimais e dia antes do mês."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "sim" if value else "não"
    if isinstance(value, Decimal):
        return f"{value:f}".replace(".", ",")
    if isinstance(value, datetime):
        return f"{timezone.localtime(value):%d/%m/%Y %H:%M}"
    if isinstance(value, date):
        return f"{value:%d/%m/%Y}"
    if isinstance(value, int):
        return str(value)
    text = str(value)
    # O apóstrofo faz a planilha mostrar o texto, em vez de executá-lo.
    is_formula = text.lstrip().startswith(FORMULA_STARTS) or text.startswith(("\t", "\r", "\n"))
    return f"'{text}" if is_formula else text


def _to_json(value):
    if isinstance(value, datetime):
        return timezone.localtime(value).isoformat(timespec="seconds")
    if isinstance(value, date):
        return value.isoformat()
    # Texto, para nenhum centavo se perder.
    return f"{value:f}" if isinstance(value, Decimal) else str(value)


READ_ME = """Seus dados no CasaPróspera
Arquivo criado em {when}.

O QUE HÁ AQUI
- Pasta "planilhas": um arquivo por assunto. Abra no Excel, no LibreOffice ou no Google
  Planilhas. As colunas são separadas por ponto e vírgula.
- dados.json: o mesmo conteúdo, para usar em outro programa.

O QUE ENTRA
- O que é só seu e o que você pode ver nas suas famílias.

O QUE NÃO ENTRA
- A sua senha e os códigos de acesso.
- O que é só de outra pessoa, inclusive as anotações do momento que ela mostrou a você.
- Presentes e datas que alguém marcou como surpresa podem não aparecer aqui.

CUIDADO
Este arquivo tem informações pessoais e não é protegido por senha. Guarde em um lugar
seguro e apague quando não precisar mais. O sistema não guardou nenhuma cópia dele.
"""


def build_archive(user) -> bytes:
    """O arquivo .zip com as planilhas, o JSON e um texto de ajuda."""
    data = collect_personal_data(user)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        when = f"{timezone.localtime():%d/%m/%Y às %H:%M}"
        # A marca no início faz o Excel e o Bloco de Notas lerem os acentos.
        archive.writestr("LEIA-ME.txt", "﻿" + READ_ME.format(when=when))
        for title, rows in data.items():
            text = io.StringIO()
            writer = csv.writer(text, delimiter=";", lineterminator="\r\n")
            writer.writerow(rows[0])
            writer.writerows([_to_cell(value) for value in row.values()] for row in rows)
            archive.writestr(f"planilhas/{title}.csv", "﻿" + text.getvalue())
        content = json.dumps(data, ensure_ascii=False, indent=1, default=_to_json)
        archive.writestr("dados.json", content)
    return buffer.getvalue()
