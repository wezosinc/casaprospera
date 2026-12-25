"""Dados inventados da demonstração, sempre relativos ao dia informado."""

import random
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.accounts.models import Account
from apps.accounts.services import configure_credit_card
from apps.catalog.models import Category
from apps.governance.models import FamilyMember
from apps.governance.services import create_family
from apps.ledger.bank_check import save_check
from apps.ledger.models import Transaction
from apps.ledger.services import (
    SplitInput,
    add_months,
    list_open_statements,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
    record_income_or_expense,
    record_transfer,
)
from apps.planning.annual import save_bill
from apps.planning.models import AnnualBill, Wish
from apps.planning.services import upsert_budget
from apps.wealth.debts import save_debt
from apps.wealth.models import FinancialGoal, Liability
from apps.wealth.services import save_goal

from .demo import DEMO_USERNAME

MONTHS = 6
MAIN_ACCOUNT, CARD = "Conta da família", "Cartão da família"

# (dia, descrição, categoria, valor)
INCOME = (
    (5, "Salário da Ana", "Salário", 4800),
    (6, "Salário do Bruno", "Salário", 3900),
)
FIXED_BILLS = (
    (7, "Aluguel", "Aluguel ou financiamento", 1850),
    (8, "Condomínio", "Condomínio", 420),
    (10, "Internet da casa", "Internet e telefone", 119.90),
    (12, "Escola de inglês", "Escola e cursos", 380),
    (20, "Plano de saúde", "Plano de saúde", 690),
)
# (dia, descrição, categoria, menor valor, maior valor)
VARIABLE_BILLS = (
    (3, "Feira do bairro", "Supermercado", 60, 110),
    (9, "Supermercado do mês", "Supermercado", 480, 640),
    (11, "Conta de luz", "Energia elétrica", 150, 240),
    (13, "Conta de água", "Água", 70, 110),
    (17, "Feira do bairro", "Supermercado", 60, 110),
    (23, "Supermercado", "Supermercado", 210, 330),
)
CARD_PURCHASES = (
    (2, "Posto de combustível", "Combustível", 140, 220),
    (4, "Farmácia", "Farmácia", 35, 120),
    (6, "Assinatura de filmes", "Assinaturas", 39.90, 39.90),
    (14, "Pizzaria", "Restaurantes e delivery", 70, 130),
    (18, "Posto de combustível", "Combustível", 140, 220),
    (21, "Aplicativo de transporte", "Transporte público e apps", 18, 45),
    (24, "Cinema", "Passeios e viagens", 60, 95),
    (27, "Restaurante de domingo", "Restaurantes e delivery", 90, 180),
)
BUDGETS = (
    ("Supermercado", 1100),
    ("Restaurantes e delivery", 250),
    ("Combustível", 400),
    ("Energia elétrica", 220),
    ("Passeios e viagens", 150),
)
# (nome, valor, já separado, categoria, meses até vencer)
ANNUAL_BILLS = (
    ("IPVA", 1680, 900, "Impostos e taxas", 2),
    ("Seguro do carro", 2100, 0, "Outras despesas", 7),
)
# (nome, tipo, saldo, parcela, taxa, período, dia, parcelas que faltam)
DEBTS = (
    ("Financiamento do carro", "VEHICLE", 14200, 610, 19.9, "YEAR", 20, None),
    ("Fatura parcelada de outro banco", "CARD", 2300, 390, 8.5, "MONTH", 12, None),
    ("Curso parcelado", "OTHER", 900, 150, 0, "MONTH", 5, 6),
)
# (nome, preço, categoria, dias até decidir)
WISHES = (
    ("Fone de ouvido", 189, "Outras despesas", 0),
    ("Jantar de aniversário", 160, "Restaurantes e delivery", 6),
)


def _money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


@transaction.atomic
def create_demo_data(today: date) -> None:
    """Cria a família inventada, com seis meses de movimento até `today`."""
    _DemoFamily(today).fill()


class _DemoFamily:
    def __init__(self, today: date):
        self.today = today
        self.months = [
            add_months(today.replace(day=1), -back) for back in range(MONTHS - 1, -1, -1)
        ]
        # Sempre os mesmos valores.
        self.random = random.Random(27)
        self.saved_months = sum(m.replace(day=15) <= today for m in self.months)

    def fill(self) -> None:
        self._create_people()
        self._create_accounts()
        for month in self.months:
            self._fill_month(month)
        self._add_installments()
        self._pay_statements()
        self._plan()

    def _create_people(self) -> None:
        users = get_user_model().objects
        # A administradora não entra: a conta aberta a todos é só de membro.
        owner = users.create(
            username="bruno.demonstracao", first_name="Bruno", is_active=False, password="!"
        )
        # Senha impossível de usar e fixa, para a sessão resistir a um reinício.
        user = users.create(username=DEMO_USERNAME, first_name="Ana", password="!")
        self.family_id = create_family(
            user=owner, name="Família Exemplo", display_name="Bruno"
        ).id
        self.member_id = FamilyMember.objects.create(
            family_id=self.family_id,
            user=user,
            role=FamilyMember.Role.MEMBER,
            display_name="Ana",
        ).id
        self.categories = dict(
            Category.objects.filter(group__family_id=self.family_id).values_list("name", "id")
        )

    def _create_accounts(self) -> None:
        def create(name, kind, balance=0):
            return Account.objects.create(
                family_id=self.family_id, name=name, type=kind, initial_balance=_money(balance)
            )

        types = Account.AccountType
        self.main = create(MAIN_ACCOUNT, types.CHECKING, 4000)
        self.savings = create("Poupança", types.SAVINGS, 8000)
        create("Carteira", types.WALLET, 180)
        self.card = create(CARD, types.CREDIT_CARD)
        configure_credit_card(
            account=self.card, closing_day=10, due_day=17, limit_amount=_money(6000)
        )

    def _record(self, day, description, category, amount, tx_type, status) -> None:
        amount = _money(amount)
        record_income_or_expense(
            family_id=self.family_id,
            tx_type=tx_type,
            account_id=self.main.id,
            description=description,
            total_amount=amount,
            competence_date=day,
            created_by_member_id=self.member_id,
            splits=[SplitInput(category_id=self.categories[category], amount=amount)],
            status=status,
        )

    def _buy(self, day, description, category, amount, installments=1) -> None:
        amount = _money(amount)
        record_credit_card_installment_purchase(
            family_id=self.family_id,
            card_account_id=self.card.id,
            description=description,
            total_amount=amount,
            total_installments=installments,
            purchase_date=day,
            created_by_member_id=self.member_id,
            splits=[SplitInput(category_id=self.categories[category], amount=amount)],
        )

    def _fill_month(self, month: date) -> None:
        types, statuses = Transaction.Type, Transaction.Status
        for tx_type, rows in ((types.INCOME, INCOME), (types.EXPENSE, FIXED_BILLS)):
            for number, description, category, amount in rows:
                day = month.replace(day=number)
                # O que ainda vai acontecer neste mês já aparece como pendente.
                status = statuses.SETTLED if day <= self.today else statuses.PENDING
                self._record(day, description, category, amount, tx_type, status)
        for number, description, category, low, high in VARIABLE_BILLS:
            day, amount = month.replace(day=number), self.random.uniform(low, high)
            if day <= self.today:
                self._record(
                    day, description, category, amount, types.EXPENSE, statuses.SETTLED
                )
        for number, description, category, low, high in CARD_PURCHASES:
            day, amount = month.replace(day=number), self.random.uniform(low, high)
            if day <= self.today:
                self._buy(day, description, category, amount)
        if (day := month.replace(day=15)) <= self.today:
            record_transfer(
                family_id=self.family_id,
                from_account_id=self.main.id,
                to_account_id=self.savings.id,
                description="Dinheiro guardado",
                amount=_money(1000),
                competence_date=day,
                created_by_member_id=self.member_id,
            )

    def _add_installments(self) -> None:
        self._buy(self.months[2].replace(day=19), "Geladeira nova", "Outras despesas", 2880, 10)
        self._buy(self.months[3].replace(day=16), "Tênis", "Roupas", 360, 3)
        # Garante um item por vencer também no fim do mês.
        self._record(
            self.today + timedelta(days=5),
            "Revisão do carro",
            "Manutenção do veículo",
            450,
            Transaction.Type.EXPENSE,
            Transaction.Status.PENDING,
        )

    def _pay_statements(self) -> None:
        for statement in list_open_statements([self.card.id]):
            if statement.due_date <= self.today:
                pay_credit_card_statement(
                    family_id=self.family_id,
                    statement_id=statement.id,
                    from_account_id=self.main.id,
                    payment_date=statement.due_date,
                    created_by_member_id=self.member_id,
                )

    def _plan(self) -> None:
        for month in self.months[-2:]:
            for category, amount in BUDGETS:
                upsert_budget(
                    family_id=self.family_id,
                    reference_month=month,
                    category_id=self.categories[category],
                    planned_amount=_money(amount),
                )
        for name, target, saved, months in (
            ("Reserva de emergência", 20000, 11000, 12),
            ("Viagem de férias", 6000, 2100, 8),
        ):
            save_goal(
                FinancialGoal(
                    family_id=self.family_id,
                    name=name,
                    target_amount=_money(target),
                    current_amount=_money(saved),
                    target_date=add_months(self.today, months),
                )
            )
        # O valor certo da reserva vem do custo de vida, calculado em cada página.
        goal = FinancialGoal.objects.get(
            family_id=self.family_id, name="Reserva de emergência"
        )
        goal.reserve_months, goal.target_date = 4, None
        save_goal(goal)
        for name, amount, saved, category, months in ANNUAL_BILLS:
            save_bill(
                AnnualBill(
                    family_id=self.family_id,
                    name=name,
                    amount=_money(amount),
                    saved_amount=_money(saved),
                    category_id=self.categories[category],
                    next_due=add_months(self.today.replace(day=1), months),
                )
            )
        for name, price, category, days in WISHES:
            Wish.objects.create(
                family_id=self.family_id,
                name=name,
                price=_money(price),
                category_id=self.categories[category],
                wait_until=self.today + timedelta(days=days),
            )
        for name, kind, balance, installment, rate, period, day, left in DEBTS:
            save_debt(
                Liability(
                    family_id=self.family_id,
                    name=name,
                    type=kind,
                    outstanding_balance=_money(balance),
                    installment_amount=_money(installment),
                    interest_rate=_money(rate),
                    rate_period=period,
                    due_day=day,
                    remaining_installments=left,
                ),
                self.today,
            )
        save_check(
            family_id=self.family_id,
            account_id=self.savings.id,
            day=self.today,
            bank_balance=_money(8000 + 1000 * self.saved_months),
            member_id=self.member_id,
            today=self.today,
        )


# (dias atrás, descrição, valor), com os sinais de cada tipo de arquivo.
ACCOUNT_EXAMPLE = (
    (6, "Padaria do bairro", "-23,50"),
    (5, "Pix recebido de Carla", "80,00"),
    (3, "Mercado da esquina", "-57,90"),
    (2, "Farmácia Exemplo", "-31,20"),
)
CARD_EXAMPLE = (
    (6, "Livraria Exemplo", "64,90"),
    (4, "Lanchonete Exemplo", "38,00"),
    (3, "Loja Exemplo - Parcela 1/3", "120,00"),
    (2, "Estacionamento", "18,00"),
)
EXAMPLES = {
    "account": (MAIN_ACCOUNT, "extrato-exemplo.csv", ACCOUNT_EXAMPLE),
    "card": (CARD, "fatura-exemplo.csv", CARD_EXAMPLE),
}


def get_example_file(family_id, kind: str, today: date) -> tuple[Account, str, str]:
    """Conta, nome e conteúdo de um arquivo inventado para experimentar a importação."""
    if kind not in EXAMPLES:
        raise ValidationError("Escolha um dos arquivos de exemplo.")
    account_name, filename, rows = EXAMPLES[kind]
    account = Account.objects.filter(
        family_id=family_id, name=account_name, is_active=True
    ).first()
    if account is None:
        raise ValidationError(
            f"A conta usada neste exemplo ({account_name}) foi removida ou mudou de nome."
        )
    lines = ["Data;Descrição;Valor"]
    lines += [
        f"{today - timedelta(days=ago):%d/%m/%Y};{description};{amount}"
        for ago, description, amount in rows
    ]
    return account, filename, "\n".join(lines) + "\n"
