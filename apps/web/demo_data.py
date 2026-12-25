"""Dados inventados da demonstração, sempre relativos ao dia informado."""

import random
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Account
from apps.accounts.services import configure_credit_card
from apps.catalog.models import Category
from apps.daily.models import DailyEntry, DailyInvestment, DailyItem
from apps.daily.services import update_plan
from apps.dreams.models import Dream, DreamStep, LifeProfile, MomentNote
from apps.dreams.services import get_horizons
from apps.gifts.models import Gift, GiftDate
from apps.gifts.services import get_next_day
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
from apps.planning.models import AnnualBill, Wish, WishEntry, WishPath
from apps.planning.services import upsert_budget
from apps.wealth.debts import save_debt
from apps.wealth.investments import create_asset, record_movement, record_value
from apps.wealth.models import Asset, FinancialGoal, Liability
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
    # (compra, preço, categoria, dias de espera, meses, cor, só da Ana?, registros)
    (
        "Fone de ouvido", 189, "Outras despesas", 0, 2, "PINK", True,
        ((50, "IN", 60, ""), (20, "IN", 45, ""), (9, "OUT", 15, "Precisei para o lanche")),
    ),
    (
        "Espelho para a sala", 600, "Outras despesas", 0, 6, "BLUE", False, (),
    ),
    (
        "Jantar de aniversário", 160, "Restaurantes e delivery", 6, 0, "AMBER", False,
        ((4, "IN", 40, ""),),
    ),
)  # fmt: skip
# Taxas inventadas só para mostrar a conta: nome, por mês, se render menos, se cair.
WISH_PATH = ("Exemplo inventado", "1.00", "0.40", "20.00")

# A história da família: (sonho, motivo, área, cor, anos, valor, só da Ana, etapas).
# As etapas são (nome, anos, meta de dinheiro).
DREAMS = (
    (
        "Férias na praia",
        "Uma semana juntos, sem relógio.",
        "TRAVEL", "BLUE", 1, 6000, False,
        (("Escolher a cidade", 0, None), ("Juntar o dinheiro", 1, "Viagem de férias")),
    ),
    (
        "Coordenar uma equipe",
        "Quero ensinar o que aprendi e ter mais tempo em casa.",
        "CAREER", "PURPLE", 4, None, True,
        (("Terminar o curso de gestão", 1, None), ("Assumir um projeto pequeno", 2, None)),
    ),
    (
        "Casa com quintal",
        "Espaço para as plantas e para receber os amigos.",
        "HOME", "GREEN", 11, 420000, False,
        (
            ("Reserva completa", 1, "Reserva de emergência"),
            ("Quitar o carro", 3, None),
            ("Juntar a entrada", 7, None),
        ),
    ),
    (
        "Bruno de volta à faculdade",
        "O diploma que ficou para depois.",
        "GROWTH", "AMBER", 6, 30000, False,
        (("Voltar a estudar à noite", 2, None),),
    ),
    (
        "Trabalhar menos dias por semana",
        "Tempo para a horta, os netos e os livros.",
        "FAMILY", "PINK", 21, None, False,
        (),
    ),
    (
        "Uma casinha perto do mar",
        "Acordar devagar e contar esta história.",
        "HOME", "BLUE", 31, 300000, False,
        (),
    ),
)
# (sonho realizado, área, cor, dias atrás)
# Zona de combate, tudo inventado: item, preço, desenho, cor, só da Ana?, dias até a
# data, planejamento, investimentos (nome, onde, lançamentos: dias atrás, tipo, valor,
# anotação, número do aporte).
# Planejamento: total, aportes, meses desde o primeiro, retorno %, se é no total ou ao
# mês, e o destino no fim.
DAILY = (
    (
        "Espelho para a sala", "600", "sacola", "BLUE", True, 95,
        ("600", 6, 2, "5", "MONTH", "Cafeteira"),
        (
            (
                "Price action de bitcoin", "Corretora de exemplo",
                (
                    (61, "APPLIED", "100", "", 1),
                    (55, "GAIN", "14.50", "Operação da manhã", None),
                    (41, "LOSS", "18.20", "Saí no limite que combinei", None),
                    (40, "FEE", "1.30", "", None),
                    (30, "APPLIED", "100", "", 2),
                    (12, "GAIN", "9.80", "", None),
                ),
            ),
            (
                "Fundo imobiliário", "",
                ((25, "APPLIED", "50", "", None), (3, "GAIN", "0.40", "Rendimento do mês", None)),
            ),
        ),
    ),
    (
        "Cafeteira", "350", "casa", "AMBER", True, 40, None,
        (
            (
                "Pool de cripto", "",
                (
                    (75, "APPLIED", "330", "", None),
                    (20, "GAIN", "24.60", "Taxas da pool", None),
                ),
            ),
        ),
    ),
)  # fmt: skip
ACHIEVED = (("Morar juntos", "FAMILY", "PINK", 1400), ("Primeiro carro", "HOME", "AMBER", 700))
# (da Ana, tipo, texto, o que fazer, sonho, a família vê)
NOTES = (
    (True, "STRENGTH", "Explico bem as coisas", "", "Coordenar uma equipe", True),
    (True, "IMPROVE", "Falar em público", "Apresentar uma reunião por mês", "Coordenar uma equipe", False),
    (True, "OPPORTUNITY", "A empresa paga metade do curso", "Pedir a inscrição", None, False),
    (True, "RISK", "Ficar sem tempo para estudar", "Reservar duas noites por semana", None, False),
    (True, "GROWTH", "Caminhar três vezes por semana", "", None, False),
    (False, "STRENGTH", "Sei consertar quase tudo em casa", "", "Casa com quintal", True),
)

INVESTED_DAYS = 150
# (nome, tipo, onde, primeiro depósito, resgate, meta, histórico em dias atrás)
INVESTMENTS = (
    (
        "Tesouro da reserva", "TREASURY", "Corretora Exemplo", 4000, "NOW",
        "Reserva de emergência",
        ((90, "APPLIED", 1000), (60, "VALUE", 5130), (0, "VALUE", 5240)),
    ),
    (
        "CDB da entrada da casa", "FIXED_INCOME", "Banco Exemplo", 3000, "DATE", None,
        ((75, "VALUE", 3075), (0, "VALUE", 3160)),
    ),
    (
        "Fundo de ações", "FUNDS", "Corretora Exemplo", 1500, "NOW", None,
        ((60, "INCOME", 12.5), (30, "REDEEMED", 300), (0, "VALUE", 1140)),
    ),
)
# (nome, tipo, valores em dias atrás)
GOODS = (("Carro da família", "VEHICLE", ((150, 41000), (0, 39500))),)


# (nome, o que é, daqui a quantos dias, idade que faz, valor previsto, da família)
GIFT_PEOPLE = (
    ("Lia", "sobrinha", 12, 9, 120, False),
    ("Bruno", "", 47, None, 250, True),
    ("Dona Célia", "vizinha", 130, None, 60, False),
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
        self._dream()
        self._invest()
        self._follow_daily()
        self._remember_gifts()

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
        owner = FamilyMember.objects.get(id=self.member_id).user
        for name, price, category, days, months, color, private, entries in WISHES:
            wish = Wish.objects.create(
                family_id=None if private else self.family_id,
                owner=owner if private else None,
                created_by=owner,
                name=name,
                price=_money(price),
                category_id=self.categories[category],
                wait_until=self.today + timedelta(days=days),
                wanted_on=add_months(self.today, months) if months else None,
                color=color,
            )
            for ago, kind, amount, note in entries:
                WishEntry.objects.create(
                    wish=wish,
                    date=self.today - timedelta(days=ago),
                    kind=kind,
                    amount=_money(amount),
                    note=note,
                )
            if months > 2:
                title, rate, low, loss = WISH_PATH
                WishPath.objects.create(
                    wish=wish, name=title, rate=rate, low_rate=low, loss_percent=loss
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
        # As dívidas já existiam no começo da história.
        Liability.objects.filter(family_id=self.family_id).update(
            registered_on=self.months[0]
        )
        save_check(
            family_id=self.family_id,
            account_id=self.savings.id,
            day=self.today,
            bank_balance=_money(8000 + 1000 * self.saved_months),
            member_id=self.member_id,
            today=self.today,
        )

    def _dream(self) -> None:
        people = {m.display_name: m.user for m in FamilyMember.objects.filter(family_id=self.family_id)}
        for name, age in (("Ana", 32), ("Bruno", 34)):
            LifeProfile.objects.create(user=people[name], birth_year=self.today.year - age)
        goals = dict(
            FinancialGoal.objects.filter(family_id=self.family_id).values_list("name", "id")
        )
        # O último ano da história é o mesmo que a página sugere para 30 anos.
        base = get_horizons(self.today)[-1][0] - 31
        dreams = {}
        for title, why, area, color, years, amount, private, steps in DREAMS:
            dream = dreams[title] = Dream.objects.create(
                family_id=None if private else self.family_id,
                owner=people["Ana"] if private else None,
                title=title,
                why=why,
                area=area,
                color=color,
                target_year=base + years,
                amount=_money(amount) if amount else None,
                starting_point="Analista há cinco anos" if private else "",
            )
            for name, step_years, goal in steps:
                DreamStep.objects.create(
                    dream=dream,
                    name=name,
                    target_year=base + step_years,
                    goal_id=goals.get(goal),
                )
        for title, area, color, days in ACHIEVED:
            day = self.today - timedelta(days=days)
            Dream.objects.create(
                family_id=self.family_id,
                title=title,
                area=area,
                color=color,
                target_year=day.year,
                achieved_on=day,
            )
        Liability.objects.create(
            family_id=self.family_id,
            name="Empréstimo dos móveis",
            original_amount=_money(4500),
            type="OTHER",
            outstanding_balance=0,
            settled_on=self.today - timedelta(days=400),
        )
        for is_ana, kind, text, plan, title, shared in NOTES:
            MomentNote.objects.create(
                owner=people["Ana" if is_ana else "Bruno"],
                shared_family_id=self.family_id if shared else None,
                kind=kind,
                text=text,
                plan=plan,
                dream=dreams.get(title),
            )

    def _remember_gifts(self) -> None:
        """Datas inventadas, sempre perto do dia em que a demonstração é criada."""
        user = get_user_model().objects.get(username=DEMO_USERNAME)
        bruno = get_user_model().objects.get(username="bruno.demonstracao")
        dates = {}
        for name, relationship, days, age, amount, shared in GIFT_PEOPLE:
            day = self.today + timedelta(days=days)
            dates[name] = GiftDate.objects.create(
                family_id=self.family_id if shared else None,
                owner=None if shared else user,
                created_by=user,
                kind=GiftDate.Kind.BIRTHDAY,
                name=name,
                relationship=relationship,
                # Sem 29/02 na demonstração: o dia vale em qualquer ano.
                day=min(day.day, 28),
                month=day.month,
                year=day.year - age if age else None,
                planned_amount=_money(amount),
            )
        dates["Bruno"].hidden_from.add(bruno)
        christmas = GiftDate.objects.create(
            owner=user, created_by=user, kind=GiftDate.Kind.OTHER, name="Natal",
            day=25, month=12, planned_amount=_money(400), suggestion="NATAL",
        )  # fmt: skip
        for item, title, price in (
            (dates["Lia"], "Quebra-cabeça de mapas", 79.9),
            (dates["Bruno"], "Mochila para trilha", 189),
        ):
            Gift.objects.create(date=item, created_by=user, title=title, price=_money(price))
        year = get_next_day(christmas, self.today).year - 1
        Gift.objects.create(
            date=christmas, person=dates["Lia"], created_by=user, title="Livro de contos",
            status=Gift.Status.BOUGHT, year=year, amount=_money(54.9),
            bought_on=date(year, 12, 10), marked_at=timezone.now(),
        )  # fmt: skip

    def _follow_daily(self) -> None:
        owner = FamilyMember.objects.get(id=self.member_id).user
        for name, price, icon, color, private, days, plan, investments in DAILY:
            item = DailyItem.objects.create(
                family_id=None if private else self.family_id,
                owner=owner if private else None,
                created_by=owner,
                name=name,
                price=Decimal(price),
                icon=icon,
                color=color,
                wanted_on=self.today + timedelta(days=days),
            )
            if plan:
                total, count, months, expected, period, _ = plan
                item.planned_total, item.planned_count = Decimal(total), count
                item.planned_from = add_months(self.today, -months)
                item.expected_return, item.return_period = Decimal(expected), period
                item.save()
                update_plan(item)
            for title, place, entries in investments:
                investment = DailyInvestment.objects.create(item=item, name=title, place=place)
                for ago, kind, amount, note, installment in entries:
                    DailyEntry.objects.create(
                        investment=investment,
                        date=self.today - timedelta(days=ago),
                        kind=kind,
                        amount=Decimal(amount),
                        note=note,
                        installment=item.installments.filter(number=installment).first(),
                    )
        for name, *_, plan, _ in DAILY:
            if plan:
                target = DailyItem.objects.get(name=plan[-1])
                DailyItem.objects.filter(name=name).update(next_item=target)

    def _invest(self) -> None:
        goals = dict(
            FinancialGoal.objects.filter(family_id=self.family_id).values_list("name", "id")
        )
        dream = Dream.objects.get(family_id=self.family_id, title="Casa com quintal")
        for name, kind, place, applied, liquidity, goal, history in INVESTMENTS:
            is_dated = liquidity == Asset.Liquidity.DATE
            asset = create_asset(
                Asset(
                    family_id=self.family_id,
                    name=name,
                    type=Asset.AssetType.INVESTMENT,
                    kind=kind,
                    institution=place,
                    liquidity=liquidity,
                    available_from=add_months(self.today, 14) if is_dated else None,
                    goal_id=goals.get(goal),
                    dream_id=None if goal else dream.id,
                ),
                today=self.today,
                applied=_money(applied),
                applied_on=self.today - timedelta(days=INVESTED_DAYS),
            )
            ids = {"asset_id": asset.id, "family_id": self.family_id, "today": self.today}
            for days, what, amount in history:
                day, amount = self.today - timedelta(days=days), _money(amount)
                if what == "VALUE":
                    record_value(**ids, day=day, value=amount)
                else:
                    record_movement(
                        **ids, movement_id=uuid4(), kind=what, day=day, amount=amount
                    )
        for name, kind, values in GOODS:
            (days, value), *later = values
            asset = create_asset(
                Asset(family_id=self.family_id, name=name, type=kind),
                today=self.today,
                value=_money(value),
                value_on=self.today - timedelta(days=days),
            )
            for days, value in later:
                record_value(
                    asset_id=asset.id,
                    family_id=self.family_id,
                    day=self.today - timedelta(days=days),
                    value=_money(value),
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
