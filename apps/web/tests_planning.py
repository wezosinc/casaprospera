import uuid
from datetime import date, datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import Family, FamilyMember
from apps.planning.models import Budget
from apps.planning.services import copy_previous_budgets
from apps.wealth.models import FinancialGoal
from apps.wealth.services import get_goal_progress
from apps.web.tests_cards import CardTestCase

PLANNING = "/app/planejamento/"
DECEMBER = f"{PLANNING}?mes=2026-12"


class PlanningTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.food = Category.objects.create(group=self.category.group, name="Comida")
        income = CategoryGroup.objects.create(
            family_id=self.family.id, name="R", dimension="INCOME"
        )
        self.salary = Category.objects.create(group=income, name="Salário")
        self.other = Family.objects.create(name="Outra")
        group = CategoryGroup.objects.create(
            family_id=self.other.id, name="O", dimension="EXPENSE"
        )
        self.foreign = Category.objects.create(group=group, name="Alheia")

    def set_budget(self, amount="500,00", category=None, url=DECEMBER, **extra):
        data = {
            "action": "set_budget",
            "category_id": str((category or self.category).id),
            "planned_amount": amount,
            **extra,
        }
        return self.client.post(url, data)

    def budget(self, category=None, month=date(2026, 12, 1), amount=500, family=None):
        return Budget.objects.create(
            family_id=(family or self.family).id,
            category_id=(category or self.category).id,
            reference_month=month,
            planned_amount=amount,
        )

    def goal(self, **extra):
        data = {"family_id": self.family.id, "name": "Viagem", "target_amount": 1000}
        return FinancialGoal.objects.create(**{**data, **extra})


class BudgetTests(PlanningTestCase):
    def test_define_change_and_remove(self):
        res = self.set_budget("1.234,56")
        self.assertRedirects(res, DECEMBER)
        self.assertContains(res, "Orçamento de &#x27;C&#x27; em 12/2026")
        self.assertContains(res, "Restam R$ 1.234,56")
        budget = Budget.objects.get()

        page = self.client.get(f"{DECEMBER}&categoria={self.category.id}")
        self.assertEqual(
            page.context["budget_form"]["planned_amount"].value(), "1.234,56"
        )
        self.set_budget("300,00")
        budget.refresh_from_db()
        self.assertEqual(budget.planned_amount, 300)

        url = f"{PLANNING}orcamento/{budget.id}/remover/"
        self.assertContains(self.client.get(url), "12/2026")
        self.assertTrue(Budget.objects.exists())
        res = self.client.post(url, {"next": DECEMBER})
        self.assertRedirects(res, DECEMBER)
        self.assertFalse(Budget.objects.exists())

    def test_totals_exceeded_and_spending_without_budget(self):
        self.set_budget("250,00")
        self.buy()
        self.buy(category_id=str(self.food.id), amount="40,10")
        page = self.client.get(DECEMBER)
        self.assertContains(page, "Passou R$ 50,00")
        self.assertContains(page, "Previsto R$ 250,00")
        self.assertContains(page, "Gasto R$ 300,00")
        self.assertContains(page, "Gasto sem orçamento R$ 40,10")
        self.assertContains(page, f"categoria={self.food.id}#orcamento")

    def test_card_installments_count_on_their_own_month(self):
        self.buy(installments="3", competence_date="2026-12-31")
        for month, amount in (("2026-12", 100), ("2027-01", 100), ("2027-03", 0)):
            page = self.client.get(PLANNING, {"mes": month})
            self.assertEqual(page.context["unbudgeted_total"], amount, month)

    def test_current_month_follows_sao_paulo_time(self):
        # 1º de janeiro em UTC ainda é 31 de dezembro em São Paulo.
        now = datetime(2027, 1, 1, 1, 0, tzinfo=ZoneInfo("UTC"))
        with mock.patch("django.utils.timezone.now", return_value=now):
            self.client.force_login(self.user)
            page = self.client.get(PLANNING)
        self.assertEqual(page.context["month"], date(2026, 12, 1))
        self.assertContains(page, "?mes=2027-01")
        self.assertContains(page, "?mes=2026-11")

    def test_strange_month_opens_the_current_one(self):
        current = self.client.get(PLANNING).context["month"]
        for value in ("x", "2026-13", "0001-01", "9999-12", "2026-12-01"):
            page = self.client.get(PLANNING, {"mes": value})
            self.assertEqual(page.context["month"], current, value)

    def test_invalid_values_save_nothing(self):
        for change, text in (
            ({"amount": "0"}, "maior que zero"),
            ({"amount": "-5,00"}, "maior que zero"),
            ({"amount": "abc"}, "Valor inválido"),
            ({"amount": ""}, "Preencha este campo"),
            ({"category": self.salary}, "Categoria de despesa não encontrada"),
            ({"category": self.foreign}, "Categoria de despesa não encontrada"),
        ):
            with self.subTest(change=change):
                self.assertContains(self.set_budget(**change), text)
        self.assertFalse(Budget.objects.exists())

    def test_copy_never_overwrites(self):
        november = date(2026, 11, 1)
        self.budget(month=november, amount=100)
        self.budget(self.food, month=november, amount=200)
        removed = Category.objects.create(
            group=self.category.group, name="Velha", is_active=False
        )
        self.budget(removed, month=november)
        self.budget(self.foreign, month=november, family=self.other)
        self.budget(amount=999)
        self.assertContains(self.client.get(DECEMBER), "Copiar o que falta de 11/2026")
        res = self.client.post(DECEMBER, {"action": "copy_budgets"})
        self.assertContains(res, "Orçamentos copiados do mês anterior: 1.")
        self.assertNotContains(res, "Copiar o que falta")
        copied = Budget.objects.filter(reference_month=date(2026, 12, 1))
        self.assertEqual(
            sorted(copied.values_list("planned_amount", flat=True)), [200, 999]
        )
        again = copy_previous_budgets(
            family_id=self.family.id, reference_month=date(2026, 12, 1)
        )
        self.assertEqual(again, 0)

    def test_removed_category_does_not_break_old_months(self):
        self.budget()
        Category.objects.filter(id=self.category.id).update(is_active=False)
        self.assertContains(self.client.get(DECEMBER), "C (removida)")
        self.assertRedirects(self.set_budget("70,00"), DECEMBER)
        self.assertEqual(Budget.objects.get().planned_amount, 70)
        res = self.set_budget("70,00", url=f"{PLANNING}?mes=2027-01")
        self.assertContains(res, "Categoria de despesa não encontrada")

    def test_api_follows_the_same_rules(self):
        for category, amount, status in (
            (self.category, "10.00", 201),
            (self.category, "0", 400),
            (self.salary, "10.00", 400),
        ):
            res = self.client.post(
                "/api/planning/budgets",
                {
                    "family_id": str(self.family.id),
                    "reference_month": "2026-12-01",
                    "category_id": str(category.id),
                    "planned_amount": amount,
                },
                content_type="application/json",
            )
            self.assertEqual(res.status_code, status, res.content)


class GoalTests(PlanningTestCase):
    def test_create_change_and_delete(self):
        data = {
            "action": "create_goal",
            "name": "Viagem",
            "target_amount": "1.000,00",
            "current_amount": "",
            "target_date": "",
        }
        res = self.client.post(DECEMBER, data)
        self.assertRedirects(res, DECEMBER)
        goal = FinancialGoal.objects.get()
        self.assertEqual((goal.current_amount, goal.target_date), (0, None))

        url = f"{PLANNING}meta/{goal.id}/editar/"
        page = self.client.get(url, {"next": DECEMBER})
        self.assertContains(page, 'value="1.000,00"')
        res = self.client.post(
            url, {**data, "current_amount": "350,00", "next": DECEMBER}
        )
        self.assertRedirects(res, DECEMBER)
        self.assertContains(res, "35%")

        url = f"{PLANNING}meta/{goal.id}/excluir/"
        self.assertContains(self.client.get(url), "não poderá ser recuperada")
        self.assertContains(self.client.post(url), "excluída")
        self.assertFalse(FinancialGoal.objects.exists())

    def test_invalid_values_keep_the_text(self):
        for change, text in (
            ({"target_amount": "0"}, "maior que zero"),
            ({"current_amount": "-1,00"}, "não pode ser negativo"),
            ({"target_date": "x"}, "Data inválida"),
            ({"name": ""}, "Preencha este campo"),
        ):
            data = {"name": "Meta X", "target_amount": "10,00", **change}
            with self.subTest(change=change):
                res = self.client.post(DECEMBER, {"action": "create_goal", **data})
                self.assertContains(res, text)
                if data["name"]:
                    self.assertContains(res, 'value="Meta X"')
        self.assertFalse(FinancialGoal.objects.exists())

    def test_progress(self):
        today = date(2026, 12, 24)
        for current, day, expected in (
            (0, None, (0, 1000, False, None)),
            (0, date(2027, 3, 1), (0, 1000, False, Decimal("333.34"))),
            (999, date(2026, 12, 31), (99, 1, False, Decimal("1.00"))),
            (400, date(2026, 12, 1), (40, 600, True, None)),
            (1200, date(2026, 12, 1), (100, 0, False, None)),
        ):
            goal = FinancialGoal(
                target_amount=Decimal(1000),
                current_amount=Decimal(current),
                target_date=day,
            )
            with self.subTest(current=current, day=day):
                got = get_goal_progress(goal, today)
                self.assertEqual(
                    (got.percent, got.remaining, got.is_late, got.monthly_amount),
                    expected,
                )


class PlanningAccessTests(PlanningTestCase):
    def test_viewer_only_sees(self):
        budget, goal = self.budget(), self.goal()
        viewer = self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)
        page = self.client.get(DECEMBER)
        self.assertContains(page, "Viagem")
        main = page.text.split("<main", 1)[1].split("</aside>", 1)[-1]
        for text in ("<form", "Alterar", "Remover", "Excluir"):
            self.assertNotIn(text, main)
        self.assertEqual(self.set_budget("1,00").status_code, 403)
        for action in ("copy_budgets", "create_goal"):
            res = self.client.post(DECEMBER, {"action": action})
            self.assertEqual(res.status_code, 403)
        for url in self.item_urls(budget, goal):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url).status_code, 403)
        budget.refresh_from_db()
        self.assertEqual(budget.planned_amount, 500)

    def item_urls(self, budget, goal):
        return (
            f"{PLANNING}orcamento/{budget.id}/remover/",
            f"{PLANNING}meta/{goal.id}/editar/",
            f"{PLANNING}meta/{goal.id}/excluir/",
        )

    def test_other_family_is_never_reached(self):
        budget = self.budget(self.foreign, family=self.other)
        goal = self.goal(family_id=self.other.id, name="Segredo")
        page = self.client.get(f"{DECEMBER}&categoria={self.foreign.id}")
        self.assertNotContains(page, "Alheia")
        self.assertNotContains(page, "Segredo")
        for url in self.item_urls(budget, goal):
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(Budget.objects.count() + FinancialGoal.objects.count(), 2)

    def test_family_changed_in_another_tab(self):
        goal = self.goal()
        stale = {"family_id": str(uuid.uuid4())}
        self.assertContains(self.set_budget(**stale), "outra aba")
        self.client.post(f"{PLANNING}meta/{goal.id}/excluir/", stale)
        self.assertFalse(Budget.objects.exists())
        self.assertTrue(FinancialGoal.objects.exists())

    def test_menu_section_on_inner_pages(self):
        for url in self.item_urls(self.budget(), self.goal()):
            self.assertRegex(
                self.client.get(url).text,
                rf'href="{PLANNING}"[^>]*aria-current="true"',
            )
