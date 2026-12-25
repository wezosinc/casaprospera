import math
import uuid
from datetime import date
from decimal import Decimal

from apps.ledger.models import Transaction
from apps.planning.committed import get_committed_income
from apps.wealth.debts import (
    HIGHEST_RATE,
    SMALLEST_BALANCE,
    get_monthly_rate,
    get_outlook,
    simulate_plan,
)
from apps.wealth.models import DebtPayment, Liability
from apps.wealth.services import get_net_worth_summary
from apps.web.models import HourValue
from apps.web.tests_pillars import TODAY, WISHES, PillarTestCase
from apps.web.tests_planning import PLANNING

DEBTS = f"{PLANNING}dividas/"
COMMITTED = f"{PLANNING}renda-comprometida/"


def make(balance, installment=None, rate="0", period="MONTH", **extra):
    return Liability(
        name=extra.pop("name", "Dívida"),
        type="LOAN",
        outstanding_balance=Decimal(balance),
        installment_amount=installment and Decimal(installment),
        interest_rate=Decimal(rate),
        rate_period=period,
        **extra,
    )


def closed_form(balance, installment, rate):
    """Prazo e juros pela fórmula fechada da tabela Price, sem simular mês a mês."""
    months = math.ceil(-math.log(1 - balance * rate / installment) / math.log(1 + rate) - 1e-9)
    growth = (1 + rate) ** (months - 1)
    last = (balance * growth - installment * (growth - 1) / rate) * (1 + rate)
    return months, installment * (months - 1) + last - balance


class DebtMathTests(PillarTestCase):
    def test_matches_the_closed_formula(self):
        for balance, installment, rate in (
            ("8000", "962", "9"),
            ("1000", "88.85", "1"),
            ("250000", "2600", "0.79"),
            ("100", "100", "15"),
            ("14200", "610", "1.52"),
            ("9999999.99", "400000", "3.99"),
            ("0.05", "0.03", "1"),
        ):
            with self.subTest(balance=balance, rate=rate):
                outlook = get_outlook(make(balance, installment, rate), TODAY)
                months, interest = closed_form(
                    float(balance), float(installment), float(rate) / 100
                )
                self.assertEqual(outlook.months, months)
                # Cada mês arredonda no máximo meio centavo, que também rende juros.
                tolerance = 0.01 * months * (1 + float(rate) / 100) ** months
                self.assertAlmostEqual(float(outlook.interest), interest, delta=tolerance)

    def test_small_case_by_hand(self):
        # 100,00 → 110,00 − 60 = 50,00 → 55,00: duas parcelas e 15,00 de juros.
        outlook = get_outlook(make(100, 60, 10), TODAY)
        self.assertEqual((outlook.months, outlook.interest), (2, 15))

    def test_yearly_rate_is_compound(self):
        rate = get_monthly_rate(make(1, rate="12.68", period="YEAR"))
        self.assertAlmostEqual(float(rate), 1.1268 ** (1 / 12) - 1, places=12)
        self.assertIsNone(get_monthly_rate(make(1, period="")))
        self.assertEqual(get_monthly_rate(make(1, rate="2", period="")), Decimal("0.02"))

    def test_debt_that_never_ends(self):
        for installment, never in ((90, True), (89, True), ("90.01", False)):
            outlook = get_outlook(make(1000, installment, 9), TODAY)
            self.assertEqual((outlook.never_ends, outlook.end is None), (never, never))
        self.assertIsNone(simulate_plan([make(1000, 90, 9)], Decimal(0), HIGHEST_RATE).months)
        self.assertIsNone(
            simulate_plan([make(10**12, 1, "999.99")], Decimal(0), HIGHEST_RATE).months
        )

    def test_without_rate_shows_only_what_is_known(self):
        outlook = get_outlook(make(1000, 300, period=""), TODAY)
        self.assertEqual((outlook.at_least, outlook.end, outlook.interest), (4, None, None))
        outlook = get_outlook(make(1000, 300, period="", remaining_installments=5), TODAY)
        self.assertEqual((outlook.months, outlook.interest), (5, 500))
        outlook = get_outlook(make(1000, 300, period="", remaining_installments=2), TODAY)
        self.assertTrue(outlook.differs_from_contract)
        self.assertIsNone(get_outlook(make(1000, rate="2"), TODAY).months)

    def test_end_depends_on_the_due_day(self):
        for due_day, end in ((20, date(2027, 1, 1)), (19, date(2027, 2, 1)), (31, date(2027, 1, 1))):
            outlook = get_outlook(make(100, 50, due_day=due_day), TODAY)
            self.assertEqual(outlook.end, end)

    def test_extra_goes_in_the_chosen_order(self):
        big = make(1000, 100, 10, name="Cara")
        small = make(200, 50, 1, name="Pequena")
        by_rate = simulate_plan([small, big], Decimal(100), HIGHEST_RATE)
        by_balance = simulate_plan([big, small], Decimal(100), SMALLEST_BALANCE)
        self.assertEqual([name for name, _ in by_rate.steps], ["Cara", "Pequena"])
        self.assertLess(by_rate.interest, by_balance.interest)
        self.assertLess(dict(by_balance.steps)["Pequena"], dict(by_rate.steps)["Pequena"])
        # O extra equivale a uma parcela maior quando a dívida é uma só.
        alone = simulate_plan([make(1000, 100, 5)], Decimal(50), HIGHEST_RATE)
        outlook = get_outlook(make(1000, 150, 5), TODAY)
        self.assertEqual((alone.months, alone.interest), (outlook.months, outlook.interest))


class DebtPagesTests(PillarTestCase):
    def data(self, **extra):
        return {
            "name": "Carro",
            "type": "VEHICLE",
            "outstanding_balance": "1.000,00",
            "installment_amount": "300,00",
            "interest_rate": "2,00",
            "rate_period": "MONTH",
            **extra,
        }

    def add(self, **extra):
        return self.client.post(DEBTS, {"action": "create_debt", **self.data(**extra)})

    def pay(self, debt, **data):
        url = f"{DEBTS}{debt.id}/pagar/"
        return self.client.post(url, {"action": "pay_debt", "date": "2026-12-20", **data})

    def test_create_edit_and_double_submission(self):
        token = str(uuid.uuid4())
        self.assertContains(self.add(token=token), "Acaba em")
        self.assertContains(self.add(token=token), "já estava adicionada")
        debt = Liability.objects.get()
        self.assertEqual((debt.balance_date, debt.original_amount), (TODAY, 1000))
        url = f"{DEBTS}{debt.id}/editar/"
        self.assertEqual(self.client.get(url).context["form"]["interest_rate"].value(), "2,00")
        data = self.data(interest_rate="", rate_period="", installment_amount="")
        self.client.post(url, {"action": "edit_debt", **data})
        debt.refresh_from_db()
        self.assertEqual((debt.installment_amount, get_monthly_rate(debt)), (None, None))

    def test_invalid_values(self):
        for extra, text in (
            ({"outstanding_balance": "0"}, "maior que zero"),
            ({"interest_rate": "1,999"}, "até duas casas"),
            ({"interest_rate": "-1"}, "até duas casas"),
            ({"rate_period": ""}, "ao mês ou ao ano"),
            ({"interest_rate": ""}, "Informe a taxa"),
            ({"due_day": "32"}, "de 1 a 31"),
            ({"tracking": "CARD"}, ""),
        ):
            with self.subTest(extra=extra):
                self.assertContains(self.add(**extra), text)
        # O cartão existe nesta família: marcar que a dívida está nele é aceito.
        self.assertEqual(Liability.objects.count(), 1)

    def test_payment_estimates_the_balance(self):
        self.add()
        debt = Liability.objects.get()
        Liability.objects.update(balance_date=date(2026, 11, 20))
        res = self.pay(debt, amount="300,00", date="2026-12-20")
        # 30 dias de juros: 1.000 × 1,02 − 300.
        self.assertContains(res, "R$\xa0720,00")
        self.assertContains(self.pay(debt, amount="100,00"), "R$\xa0620,00")
        self.assertContains(self.pay(debt, new_balance="600,00"), "Novo saldo")
        self.assertEqual(Transaction.objects.count(), 0)

    def test_payment_twice_linked_and_invalid(self):
        self.add(remaining_installments="4")
        debt = Liability.objects.get()
        tx = self.spend(TODAY, 300)
        token = str(uuid.uuid4())
        for _ in range(2):
            self.pay(debt, transaction_id=str(tx.id), token=token)
        debt.refresh_from_db()
        self.assertEqual((debt.outstanding_balance, debt.remaining_installments), (700, 3))
        self.assertEqual(DebtPayment.objects.get().amount, 300)
        for data, text in (
            ({"transaction_id": str(tx.id)}, "Lançamento não encontrado"),
            ({}, "Informe quanto pagou"),
            ({"amount": "1,00", "date": "2026-12-21"}, "Use uma data até hoje"),
            ({"amount": "1,00", "date": "2026-12-19"}, "já deve estar nele"),
        ):
            with self.subTest(data=data):
                self.assertContains(self.pay(debt, **data), text)

    def test_settling_celebrates_and_leaves_the_list(self):
        self.add()
        debt = Liability.objects.get()
        self.assertContains(self.pay(debt, settled="on"), "quitada. Parabéns!")
        debt.refresh_from_db()
        self.assertEqual((debt.outstanding_balance, debt.settled_on), (0, TODAY))
        self.assertContains(self.client.get(DEBTS), "Quitada em 20/12/2026")
        page = self.client.get(f"{PLANNING}resumo/?mes=2026-12")
        self.assertContains(page, "Dívida quitada")
        self.assertEqual(get_committed_income(self.family.id, TODAY).months[0].total, 0)

    def test_simulation(self):
        self.add()
        page = self.client.get(f"{DEBTS}?extra=200,00")
        self.assertContains(page, "a menos de juros")
        for raw in ("-1", "abc", "1.234"):
            self.assertContains(self.client.get(DEBTS, {"extra": raw}), "extra_error")
        self.add(name="Juros altos", installment_amount="10,00", interest_rate="9")
        page = self.client.get(DEBTS)
        self.assertContains(page, "a dívida não acaba")
        self.assertContains(page, "R$\xa090,00")
        self.assertContains(self.client.get(f"{DEBTS}?extra=0"), "Não acaba com as parcelas")

    def test_not_counted_twice(self):
        def debts_total():
            return get_net_worth_summary(family_id=self.family.id).total_liabilities

        def committed():
            return get_committed_income(self.family.id, TODAY).months[0].debts

        res = self.add(type="CARD")
        self.assertContains(res, "para não contar duas vezes")
        self.assertEqual((debts_total(), committed()), (1000, 300))
        Liability.objects.update(tracking="POSTED")
        self.assertEqual((debts_total(), committed()), (1000, 0))
        Liability.objects.update(tracking="CARD")
        self.assertEqual((debts_total(), committed()), (0, 0))

    def test_isolation_and_viewer(self):
        foreign = make(500, 50, name="Alheia", family_id=self.other.id, original_amount=500)
        foreign.save()
        self.add()
        debt = Liability.objects.get(family_id=self.family.id)
        self.assertNotContains(self.client.get(DEBTS), "Alheia")
        for page in ("editar", "pagar", "excluir"):
            self.assertEqual(self.client.get(f"{DEBTS}{foreign.id}/{page}/").status_code, 404)
        self.view_as_viewer()
        page = self.client.get(DEBTS)
        self.assertContains(page, "Carro")
        self.assertNotContains(page, "Registrar pagamento")
        self.assertEqual(self.add().status_code, 403)
        self.assertEqual(self.pay(debt, settled="on").status_code, 403)
        for page in ("editar", "excluir"):
            self.assertEqual(self.client.post(f"{DEBTS}{debt.id}/{page}/").status_code, 403)

    def test_delete(self):
        self.add()
        debt = Liability.objects.get()
        self.pay(debt, amount="10,00")
        self.assertContains(self.client.get(f"{DEBTS}{debt.id}/excluir/"), "Excluir dívida")
        self.client.post(f"{DEBTS}{debt.id}/excluir/")
        self.assertEqual((Liability.objects.count(), DebtPayment.objects.count()), (0, 0))


class CommittedIncomeTests(PillarTestCase):
    def test_what_it_is_made_of(self):
        self.spend(date(2026, 11, 5), 2000, self.salary, tx_type=Transaction.Type.INCOME)
        self.buy(competence_date="2026-12-05", amount="300,00", installments="3")
        self.spend(date(2027, 1, 10), 50, status=Transaction.Status.PENDING)
        self.spend(date(2027, 2, 10), 999)
        make(
            1000, 400, family_id=self.family.id, original_amount=1000, due_day=5
        ).save()
        make(80, name="Sem parcela", family_id=self.family.id, original_amount=80).save()
        result = get_committed_income(self.family.id, TODAY)
        self.assertEqual((result.income, result.income_months), (2000, 1))
        self.assertEqual(
            [(m.card, m.debts, m.others) for m in result.months],
            [(100, 400, 50), (100, 400, 0), (0, 200, 0), (0, 0, 0), (0, 0, 0), (0, 0, 0)],
        )
        # 550 de 2.000 são 27,5%, arredondado para cima.
        self.assertEqual(result.months[0].percent, 28)
        page = self.client.get(COMMITTED)
        self.assertContains(page, "28% da renda")
        self.assertContains(page, "Sem parcela")

    def test_without_income(self):
        self.spend(date(2027, 1, 10), 50, status=Transaction.Status.PENDING)
        self.spend(date(2027, 1, 11), 70, self.foreign, self.other, status="PENDING")
        page = self.client.get(COMMITTED)
        self.assertContains(page, "Ainda não há receita")
        self.assertNotContains(page, "% da renda")
        self.assertEqual(page.context["committed"].months[0].total, 50)


class HourValueTests(PillarTestCase):
    def save(self, **data):
        return self.client.post(f"{WISHES}hora/", {"action": "save", **data}, follow=True)

    def test_price_in_hours_is_private(self):
        wish = {"name": "Relógio", "price": "500,00", "days": 7, "category_id": ""}
        wish |= {"scope": "family", "color": "PINK"}
        self.client.post(WISHES, {"action": "add_wish", **wish})
        self.assertContains(self.save(hour_amount="50,00"), "cerca de 10 horas do seu trabalho")
        self.assertContains(self.save(hour_amount="1.000,00"), "cerca de 30 min")
        self.save(month_amount="4.400,00", month_hours="176")
        self.assertEqual(HourValue.objects.get().amount, 25)
        self.assertContains(self.save(month_amount="100,00"), "Informe o valor da hora")
        self.assertContains(self.save(hour_amount="0"), "Nada foi salvo")

        owner = self.client.session["_auth_user_id"]
        self.view_as_viewer()
        self.assertNotContains(self.client.get(WISHES), "R$\xa025,00")
        self.assertContains(self.save(hour_amount="100,00"), "cerca de 5 horas")
        self.client.post(f"{WISHES}hora/", {"action": "remove"})
        self.assertEqual(str(HourValue.objects.get().user_id), owner)
