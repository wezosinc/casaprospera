import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest import mock

from django.urls import reverse

from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import FamilyMember
from apps.ledger.models import BalanceCheck, CreditCardStatement, Transaction
from apps.ledger.services import SplitInput, record_income_or_expense, record_transfer
from apps.planning.cost import get_cost_of_living
from apps.planning.models import AnnualBill, Wish
from apps.wealth.models import FinancialGoal
from apps.web.context_processors import PILLARS
from apps.web.models import DismissedTip
from apps.web.tips import TIPS
from apps.web.tests_planning import PLANNING, PlanningTestCase

CATEGORIES = "/app/categorias/"
COST = f"{PLANNING}custo-de-vida/"
TODAY = date(2026, 12, 20)


class PillarTestCase(PlanningTestCase):
    """`category` é variável e sem marca, como uma categoria criada antes das marcas."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch("django.utils.timezone.localdate", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def spend(self, day, amount, category=None, family=None, **extra):
        amount = Decimal(amount)
        data = {
            "family_id": (family or self.family).id,
            "tx_type": Transaction.Type.EXPENSE,
            "account_id": self.checking.id,
            "description": "Gasto",
            "total_amount": amount,
            "competence_date": day,
            "created_by_member_id": FamilyMember.objects.first().id,
            "splits": [SplitInput((category or self.category).id, amount)],
        }
        return record_income_or_expense(**{**data, **extra})

    def mark(self, category, nature="VARIABLE", need="IMPORTANT"):
        category.default_nature, category.default_priority = nature, need
        category.save()

    def view_as_viewer(self):
        viewer = self.add_member(self.family, "visita", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)


class CostOfLivingTests(PillarTestCase):
    def cost(self):
        return get_cost_of_living(self.family.id, TODAY)

    def test_average_of_full_months(self):
        self.mark(self.category, "FIXED", "SUPERFLUOUS")
        self.mark(self.food, need="ESSENTIAL")
        for month in (8, 9, 10, 11, 12):
            self.spend(date(2026, month, 1), 300)
        self.spend(date(2026, 9, 30), 90, self.food)
        self.spend(date(2026, 12, 2), 999, self.food)
        cost = self.cost()
        self.assertEqual([m.month for m in cost.months], [9, 10, 11])
        self.assertEqual((cost.fixed, cost.needed, cost.total), (300, 30, 330))

    def test_new_family_uses_fewer_months_and_says_so(self):
        self.assertContains(self.client.get(COST), "Ainda não há um mês completo")
        self.mark(self.food, need="ESSENTIAL")
        self.spend(date(2026, 12, 2), 10, self.food)
        self.assertEqual(self.cost().months, [])
        self.spend(date(2026, 11, 28), 50, self.food)
        self.assertEqual(self.cost().total, 50)
        page = self.client.get(COST)
        self.assertContains(page, "um mês completo")
        self.assertContains(page, "R$\xa050,00")

    def test_unmarked_and_wanted_stay_out(self):
        self.spend(date(2026, 11, 2), 70)
        self.mark(self.food, need="SUPERFLUOUS")
        self.spend(date(2026, 11, 3), 20, self.food)
        cost = self.cost()
        self.assertEqual((cost.total, cost.unmarked, cost.wanted), (0, 70, 20))

    def test_mark_of_the_transaction_wins(self):
        self.mark(self.food, "FIXED")
        tx = self.spend(date(2026, 11, 3), 20, self.food)
        self.assertEqual(self.cost().total, 20)
        url = f"/app/lancamentos/{tx.id}/editar/"
        form = self.client.get(url).context["form"]
        data = {name: form[name].value() for name in form.fields}
        res = self.client.post(
            url,
            {**data, "version": tx.version, "own_need": "SUPERFLUOUS"},
        )
        self.assertContains(res, "Lançamento alterado")
        self.assertEqual((self.cost().total, self.cost().wanted), (0, 20))
        self.assertContains(self.client.get(url), "Como a categoria → Quero")

    def test_card_payment_and_transfers_do_not_count(self):
        self.mark(self.category, need="ESSENTIAL")
        self.buy(competence_date="2026-11-05", amount="300,00", installments="3")
        self.assertEqual(self.cost().total, 100)
        statement = CreditCardStatement.objects.order_by("reference_month").first()
        self.pay(statement, payment_date="2026-11-17")
        self.assertTrue(Transaction.objects.filter(type="TRANSFER").exists())
        self.assertEqual(self.cost().total, 100)

    def test_other_family_is_not_counted(self):
        self.mark(self.foreign, "FIXED")
        self.spend(date(2026, 11, 1), 500, self.foreign, self.other)
        self.assertEqual(self.cost().months, [])


class CategoryMarksTests(PillarTestCase):
    def data(self, **extra):
        form = self.client.get(CATEGORIES).context["marks_form"]
        values = {name: form[name].value() for name in form.fields}
        return {"action": "mark_categories", **values, **extra}

    def test_mark_applies_to_old_months_without_changing_them(self):
        tx = self.spend(date(2026, 11, 2), 70)
        before = tx.splits.values().get()
        res = self.client.post(
            CATEGORIES, self.data(**{f"need_{self.category.id}": "ESSENTIAL"})
        )
        self.assertContains(res, "Categorias alteradas: 1.")
        self.assertEqual(get_cost_of_living(self.family.id, TODAY).total, 70)
        self.assertEqual(tx.splits.values().get(), before)

    def test_eventual_is_kept_when_nothing_changes(self):
        self.mark(self.food, "EVENTUAL", "ESSENTIAL")
        self.assertContains(self.client.post(CATEGORIES, self.data()), "Nenhuma marcação")
        self.food.refresh_from_db()
        self.assertEqual(self.food.default_nature, "EVENTUAL")

    def test_invalid_foreign_and_viewer(self):
        bad = self.data(**{f"need_{self.category.id}": "X"})
        self.assertContains(self.client.post(CATEGORIES, bad), "Nada foi salvo")
        self.client.post(CATEGORIES, self.data(**{f"need_{self.foreign.id}": "ESSENTIAL"}))
        self.foreign.refresh_from_db()
        self.assertEqual(self.foreign.default_priority, "IMPORTANT")

        data = self.data(**{f"need_{self.category.id}": "ESSENTIAL"})
        self.view_as_viewer()
        self.assertEqual(self.client.post(CATEGORIES, data).status_code, 403)
        page = self.client.get(CATEGORIES)
        self.assertContains(page, "Ainda não marcada")
        self.assertNotContains(page, "Salvar marcações")

    def test_new_category_with_marks(self):
        group = CategoryGroup.objects.get(family_id=self.family.id, dimension="EXPENSE")
        self.client.post(
            CATEGORIES,
            {
                "action": "create_category",
                "group_id": str(group.id),
                "name": "Aluguel",
                "nature": "FIXED",
                "need": "ESSENTIAL",
            },
        )
        rent = Category.objects.get(name="Aluguel")
        self.assertEqual((rent.default_nature, rent.default_priority), ("FIXED", "ESSENTIAL"))


RESERVE = f"{PLANNING}reserva/"


class ReserveTests(PillarTestCase):
    def setUp(self):
        super().setUp()
        self.mark(self.category, "FIXED")
        self.spend(date(2026, 11, 2), 1000)

    def save(self, months=3, amount="1.500,00", **extra):
        data = {"action": "save_reserve", "months": months, "current_amount": amount}
        return self.client.post(RESERVE, {**data, **extra})

    def test_months_covered_and_missing(self):
        res = self.save()
        self.assertContains(res, "1,5 <span>de 3 meses")
        self.assertEqual(res.context["progress"].missing, 1500)
        self.save(months=2)
        goal = FinancialGoal.objects.get()
        self.assertEqual((goal.reserve_months, goal.target_amount), (2, 2000))

    def test_follows_the_cost_of_living_everywhere(self):
        self.save()
        self.spend(date(2026, 11, 3), 1000)
        self.assertEqual(self.client.get(RESERVE).context["progress"].covered, Decimal("0.7"))
        for url in (PLANNING, "/app/"):
            self.assertContains(self.client.get(url), "R$\xa06.000,00")

    def test_uses_an_existing_goal_and_keeps_its_amount(self):
        goal = self.goal(name="Colchão", current_amount=400)
        self.save(goal_id=str(goal.id), amount="")
        goal.refresh_from_db()
        self.assertEqual((goal.reserve_months, goal.current_amount), (3, 400))
        self.assertEqual(FinancialGoal.objects.count(), 1)

    def test_one_per_family_and_no_foreign_goal(self):
        self.save()
        self.save()
        self.assertEqual(FinancialGoal.objects.filter(reserve_months__isnull=False).count(), 1)
        FinancialGoal.objects.all().delete()
        foreign = self.goal(family_id=self.other.id)
        self.goal()
        self.assertContains(self.save(goal_id=str(foreign.id)), "Meta não encontrada")

    def test_invalid_months_viewer_and_no_cost(self):
        self.assertContains(self.save(months=0), "pelo menos 1 mês")
        self.assertContains(self.save(months=61), "no máximo 60")
        Transaction.objects.all().delete()
        self.assertContains(self.client.get(RESERVE), "precisa do")
        self.assertContains(self.save(), "ainda é zero")
        self.view_as_viewer()
        self.assertEqual(self.save().status_code, 403)

    def test_goal_reached_is_celebrated_once(self):
        self.assertContains(self.save(amount="3.000,00"), "Meta alcançada, parabéns!")
        goal = FinancialGoal.objects.get()
        self.assertEqual(goal.reached_on, TODAY)
        self.assertRedirects(self.client.get(reverse("web:app_edit_goal", args=[goal.id])), RESERVE)
        self.save(amount="10,00")
        goal.refresh_from_db()
        self.assertIsNone(goal.reached_on)


BILLS = f"{PLANNING}contas-anuais/"


class AnnualBillTests(PillarTestCase):
    def add(self, **extra):
        data = {
            "action": "create_bill",
            "name": "IPVA",
            "amount": "1.200,00",
            "month": 3,
            "category_id": str(self.category.id),
            "saved_amount": "",
        }
        return self.client.post(BILLS, {**data, **extra})

    def bill(self, **extra):
        data = {
            "family_id": self.family.id,
            "name": "IPVA",
            "amount": 1200,
            "category_id": self.category.id,
            "next_due": date(2026, 11, 1),
        }
        return AnnualBill.objects.create(**{**data, **extra})

    def pay(self, bill, transactions=(), **extra):
        data = {
            "action": "pay_bill",
            "due": bill.next_due.isoformat(),
            "transactions": [str(tx.id) for tx in transactions],
            "next_amount": "1.300,00",
        }
        return self.client.post(f"{BILLS}{bill.id}/pagar/", {**data, **extra})

    def test_monthly_amount_until_the_month(self):
        res = self.add()
        [plan] = res.context["plans"]
        self.assertEqual((plan.months_left, plan.monthly_amount), (3, 400))
        self.assertEqual(plan.bill.next_due, date(2027, 3, 1))
        self.assertEqual(self.add(saved_amount="1.000,00").context["monthly_total"], Decimal("466.67"))
        [now] = [p for p in self.add(name="Seguro", month=12).context["plans"] if p.bill.name == "Seguro"]
        self.assertEqual((now.bill.next_due, now.monthly_amount), (date(2026, 12, 1), 1200))

    def test_paid_bill_prepares_next_year_and_does_not_distort(self):
        self.mark(self.category, "FIXED")
        self.spend(date(2026, 11, 1), 100)
        bill = self.bill(saved_amount=700)
        tx = self.spend(date(2026, 11, 15), 1200)
        count = Transaction.objects.count()
        self.assertContains(self.client.get(BILLS), "Já foi paga?")
        self.assertContains(self.pay(bill, [tx]), "já está preparada")
        cost = get_cost_of_living(self.family.id, TODAY)
        self.assertEqual((cost.fixed, cost.annual), (100, Decimal("108.33")))
        self.assertContains(self.pay(bill, [tx]), "já estava marcada")
        bill.refresh_from_db()
        self.assertEqual(
            (bill.next_due, bill.amount, bill.saved_amount), (date(2027, 11, 1), 1300, 0)
        )
        self.assertEqual(Transaction.objects.count(), count)

    def test_transaction_pays_only_one_bill_of_the_family(self):
        tx = self.spend(date(2026, 11, 15), 1200)
        foreign = self.spend(date(2026, 11, 15), 1200, self.foreign, self.other)
        first, second = self.bill(), self.bill(name="IPTU")
        self.pay(first, [tx])
        for wrong in (tx, foreign):
            self.assertContains(self.pay(second, [wrong]), "Lançamento não encontrado")
        second.refresh_from_db()
        self.assertEqual(second.next_due, date(2026, 11, 1))
        self.assertContains(self.pay(second), "já está preparada")

    def test_edit_keeps_a_late_bill_and_delete(self):
        bill = self.bill()
        url = f"{BILLS}{bill.id}/editar/"
        form = self.client.get(url).context["form"]
        data = {name: form[name].value() for name in form.fields}
        self.client.post(url, {"action": "edit_bill", **data, "name": "IPVA do carro"})
        bill.refresh_from_db()
        self.assertEqual((bill.name, bill.next_due), ("IPVA do carro", date(2026, 11, 1)))
        self.client.post(url, {"action": "edit_bill", **data, "month": 1})
        bill.refresh_from_db()
        self.assertEqual(bill.next_due, date(2027, 1, 1))
        self.client.get(f"{BILLS}{bill.id}/excluir/")
        self.assertTrue(AnnualBill.objects.exists())
        self.client.post(f"{BILLS}{bill.id}/excluir/")
        self.assertFalse(AnnualBill.objects.exists())

    def test_foreign_invalid_and_viewer(self):
        foreign = self.bill(family_id=self.other.id)
        for page in ("editar", "pagar", "excluir"):
            url = f"{BILLS}{foreign.id}/{page}/"
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url, {}).status_code, 404)
        self.assertNotContains(self.client.get(BILLS), "IPVA<")
        self.assertContains(self.add(category_id=str(self.salary.id)), "Nada foi salvo")
        self.assertContains(self.add(amount="0"), "maior que zero")
        bill = self.bill()
        self.view_as_viewer()
        self.assertContains(self.client.get(BILLS), "IPVA<")
        self.assertEqual(self.add().status_code, 403)
        for page in ("editar", "pagar", "excluir"):
            self.assertEqual(self.client.post(f"{BILLS}{bill.id}/{page}/", {}).status_code, 403)


SUMMARY = f"{PLANNING}resumo/"


class MonthSummaryTests(PillarTestCase):
    def earn(self, day, amount):
        return self.spend(day, amount, self.salary, tx_type=Transaction.Type.INCOME)

    def summary(self, month="2026-11"):
        return self.client.get(f"{SUMMARY}?mes={month}").context["summary"]

    def test_totals_previous_month_and_average(self):
        for month, income, expense in ((8, 1000, 100), (9, 1000, 400), (10, 1300, 700), (11, 900, 950)):
            self.earn(date(2026, month, 5), income)
            self.spend(date(2026, month, 28), expense)
        summary = self.client.get(SUMMARY).context["summary"]
        self.assertEqual((summary.month, summary.is_complete), (date(2026, 11, 1), True))
        self.assertEqual(summary.totals.left, -50)
        self.assertEqual(summary.previous.left, 600)
        self.assertEqual((summary.average.income, summary.average.expense), (1100, 400))
        self.assertEqual([c.difference for c in summary.changes], [250])

    def test_new_family_and_current_month(self):
        self.assertIsNone(self.summary().previous)
        self.spend(date(2026, 12, 2), 10)
        page = self.client.get(f"{SUMMARY}?mes=2026-12")
        self.assertContains(page, "Mês em andamento")
        self.assertIsNone(page.context["summary"].previous)
        self.assertEqual(page.context["changes"], [])
        self.assertEqual(self.summary("2027-05").month, date(2026, 12, 1))
        self.assertEqual(self.client.get(f"{SUMMARY}?mes=x").status_code, 200)

    def test_card_payment_is_not_an_expense(self):
        self.buy(competence_date="2026-11-05")
        self.pay(CreditCardStatement.objects.get(), payment_date="2026-11-17")
        self.assertEqual(self.summary().totals.expense, 300)

    def test_achievements_only_in_a_complete_month_within_budget(self):
        self.budget(month=date(2026, 11, 1), amount=100)
        self.budget(month=date(2026, 12, 1), amount=100)
        self.spend(date(2026, 11, 3), 100)
        self.goal(current_amount=1000, reached_on=date(2026, 11, 9))
        page = self.client.get(SUMMARY)
        self.assertContains(page, "dentro do previsto")
        self.assertContains(page, "Meta alcançada")
        self.assertNotContains(self.client.get(f"{SUMMARY}?mes=2026-12"), "Parabéns")
        self.spend(date(2026, 11, 4), 1)
        page = self.client.get(SUMMARY)
        self.assertNotContains(page, "dentro do previsto.")
        self.assertContains(page, "R$\xa01,00 a mais")

    def test_only_this_family(self):
        self.spend(date(2026, 11, 4), 500, self.foreign, self.other)
        self.assertEqual(self.summary().totals.expense, 0)


CHECK = f"{PLANNING}conferir/"


class BankCheckTests(PillarTestCase):
    def check(self, balance="1.000,00", day="2026-12-20", account=None):
        data = {"account_id": str((account or self.checking).id), "bank_balance": balance}
        return self.client.post(CHECK, {"action": "check_balance", "date": day, **data})

    def test_difference_follows_the_transactions(self):
        self.assertContains(self.check(), "Tudo certo")
        self.assertContains(self.check("950,00"), "a menos no banco")
        self.assertEqual(BalanceCheck.objects.count(), 1)
        count = Transaction.objects.count()
        self.spend(date(2026, 12, 19), 50)
        self.assertContains(self.client.get(f"{CHECK}?conta={self.checking.id}"), "Tudo certo")
        self.assertEqual(Transaction.objects.count(), count + 1)

    def test_helps_to_find_the_difference(self):
        self.spend(date(2026, 12, 18), 30)
        self.spend(date(2026, 12, 10), 80, status=Transaction.Status.PENDING)
        self.spend(date(2026, 12, 19), 5)
        result = self.check("1.000,00", day="2026-12-18").context["result"]
        self.assertEqual((result.system_balance, result.difference), (970, 30))
        for found, amount in (
            (result.same_amount, -30),
            (result.pending, -80),
            (result.after, -5),
            (result.recent, -30),
        ):
            self.assertEqual([entry.amount for entry in found], [amount])

    def test_negative_balance_and_last_check_in_accounts(self):
        self.assertEqual(self.check("-10,00").context["result"].difference, -1010)
        self.assertContains(self.client.get("/app/contas/"), "Corrente em 20/12/2026")

    def test_refuses_future_card_foreign_and_viewer(self):
        foreign = self.account(self.other, "Alheia", "CHECKING")
        self.assertContains(self.check(day="2026-12-21"), "Use uma data até hoje")
        for account in (self.card, foreign):
            self.assertContains(self.check(account=account), "Escolha uma conta ativa")
        BalanceCheck.objects.create(
            family_id=self.other.id,
            account_id=foreign.id,
            date=TODAY,
            bank_balance=1,
            created_by_member_id=foreign.id,
        )
        self.assertIsNone(self.client.get(f"{CHECK}?conta={foreign.id}").context["result"])
        self.assertEqual(self.client.get(f"{CHECK}?conta=x&data=y").status_code, 200)
        self.view_as_viewer()
        self.assertEqual(self.check().status_code, 403)
        self.assertNotContains(self.client.get(CHECK), "Conferir uma conta")


WISHES = "/app/sonhos/cofrinhos/"


class WishTests(PillarTestCase):
    def add(self, **extra):
        data = {"name": "Fone", "price": "200,00", "days": 7, "category_id": str(self.category.id)}
        data |= {"scope": "family", "color": "PINK"}
        return self.client.post(WISHES, {"action": "add_wish", **data, **extra}, follow=True)

    def decide(self, wish, action, **extra):
        return self.client.post(
            f"{WISHES}{wish.id}/", {"action": action, **extra}, follow=True
        )

    def test_wait_and_effect_on_the_budget(self):
        self.budget(amount=150)
        token = str(uuid.uuid4())
        page = self.add(token=token)
        self.assertContains(page, "Esperando até 27/12/2026")
        self.assertContains(self.add(token=token), "já estava na lista")
        wish = Wish.objects.get()
        page = self.client.get(f"{WISHES}{wish.id}/")
        self.assertContains(page, "o orçamento do mês passa R$\xa050,00")
        self.decide(wish, "wait", days=30)
        wish.refresh_from_db()
        self.assertEqual(wish.wait_until, date(2027, 1, 19))
        created = datetime(2026, 12, 10, 12, tzinfo=UTC)
        Wish.objects.update(wait_until=TODAY, created_at=created)
        self.assertContains(self.client.get(WISHES), "Hora de decidir")
        self.assertContains(self.decide(wish, "wait", days=0), "Escolha de 1 a 365 dias")

    def test_buying_opens_the_form_and_only_then_leaves_the_list(self):
        self.add()
        wish = Wish.objects.get()
        page = self.client.get(f"/app/lancamentos/?novo=despesa&desejo={wish.id}")
        form = page.context["form"]
        values = {name: form[name].value() for name in form.fields}
        self.assertEqual((values["description"], values["amount"]), ("Fone", "200,00"))
        self.assertEqual(str(values["category_id"]), str(self.category.id))
        data = {**values, "action": "create_tx", "wish_id": str(wish.id)}
        data |= {"account_id": str(self.checking.id), "installments": "1"}
        self.client.post("/app/lancamentos/", {**data, "amount": "x"})
        wish.refresh_from_db()
        self.assertEqual(wish.status, Wish.Status.WAITING)
        self.assertRedirects(self.client.post("/app/lancamentos/", data), WISHES)
        wish.refresh_from_db()
        self.assertEqual((wish.status, wish.decided_on), (Wish.Status.BOUGHT, TODAY))
        self.decide(wish, "drop")
        wish.refresh_from_db()
        self.assertEqual(wish.status, Wish.Status.BOUGHT)

    def test_give_up_foreign_and_viewer(self):
        self.add()
        wish = Wish.objects.get()
        foreign = Wish.objects.create(
            family_id=self.other.id, name="Alheio", price=1, wait_until=TODAY
        )
        self.assertEqual(self.decide(foreign, "drop").status_code, 404)
        page = self.client.get(f"/app/lancamentos/?desejo={foreign.id}")
        self.assertNotContains(page, "Alheio")
        self.assertEqual(self.client.get("/app/lancamentos/?desejo=x").status_code, 200)
        self.assertContains(self.decide(wish, "drop"), "saiu da lista")
        self.view_as_viewer()
        self.assertContains(self.add(), "Escolha uma das opções")
        self.assertEqual(self.decide(wish, "wait", days=3).status_code, 403)


class InvestAndTipsTests(PillarTestCase):
    def test_destination_of_what_was_left(self):
        savings = self.account(self.family, "Poupança", "SAVINGS")
        self.spend(date(2026, 11, 2), 900, self.salary, tx_type=Transaction.Type.INCOME)
        self.spend(date(2026, 11, 3), 200)
        record_transfer(
            family_id=self.family.id,
            from_account_id=self.checking.id,
            to_account_id=savings.id,
            description="Guardar",
            amount=Decimal("300.00"),
            competence_date=date(2026, 11, 4),
            created_by_member_id=FamilyMember.objects.first().id,
        )
        last, _ = self.client.get(f"{PLANNING}investir/").context["months"]
        self.assertEqual((last.left, last.saved, last.kept), (700, 300, 400))

    def test_tips_one_at_a_time_and_per_person(self):
        first, second = [tip for tip in TIPS if tip.page == "app_planning"]
        page = self.client.get(PLANNING)
        self.assertContains(page, first.text)
        self.assertNotContains(page, second.text)
        for tip in (first, first, second):
            res = self.client.post(f"/app/dica/{tip.key}/", {"next": PLANNING})
            self.assertRedirects(res, PLANNING)
        self.assertNotContains(self.client.get(PLANNING), "Dica:")
        self.assertEqual(DismissedTip.objects.count(), 2)
        self.view_as_viewer()
        self.assertContains(self.client.get(PLANNING), first.text)
        self.assertEqual(self.client.post("/app/dica/outra/").status_code, 404)
        res = self.client.post(f"/app/dica/{first.key}/", {"next": "https://mau.example/"})
        self.assertRedirects(res, PLANNING)

    def test_every_page_of_the_pillars_opens_for_everyone(self):
        urls = [reverse(f"web:{url}") for _, pages in PILLARS for url, _ in pages]
        for login in (lambda: None, self.view_as_viewer):
            login()
            for url in urls:
                with self.subTest(url=url):
                    page = self.client.get(url)
                    self.assertContains(page, 'aria-label="Pilares do planejamento"')
        self.client.logout()
        for url in urls:
            self.assertRedirects(
                self.client.get(url), f"/app/login/?next={url}", fetch_redirect_response=False
            )
