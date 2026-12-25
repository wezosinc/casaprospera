from datetime import date
from decimal import Decimal
from unittest import mock

from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import FamilyMember
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.services import SplitInput, record_income_or_expense
from apps.planning.cost import get_cost_of_living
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
