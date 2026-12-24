import uuid
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.accounts.models import Account
from apps.catalog.models import Category, CategoryGroup
from apps.catalog.services import SUGGESTED_CATEGORIES
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.governance.services import create_family
from apps.ledger.models import (
    CreditCardStatement,
    InstallmentPlan,
    Transaction,
    TransactionEntry,
)
from apps.ledger.money import format_brl
from apps.ledger.services import get_settled_entries_sum
from apps.web.testing import FamilyFormClient

ACCOUNTS = "/app/contas/"
CATEGORIES = "/app/categorias/"
TRANSACTIONS = "/app/lancamentos/"


class MoneyFormatTests(SimpleTestCase):
    def test_brazilian_format(self):
        for value, text in (
            ("47663.9700000000", "R$ 47.663,97"),
            ("-1234.5", "−R$ 1.234,50"),
            ("0.005", "R$ 0,01"),
            ("-0.001", "R$ 0,00"),
            ("9999999999999.99", "R$ 9.999.999.999.999,99"),
        ):
            with self.subTest(value=value):
                self.assertEqual(format_brl(Decimal(value)), text)
        self.assertEqual(format_brl(None), "—")


class UxTestCase(TestCase):
    client_class = FamilyFormClient

    def setUp(self):
        self.family = Family.objects.create(name="Casa")
        self.user = get_user_model().objects.create_user("ana@example.com")
        self.member = FamilyMember.objects.create(
            family=self.family, user=self.user, role="ADMIN", display_name="Ana"
        )
        self.account = Account.objects.create(
            family_id=self.family.id, name="Corrente", type="CHECKING"
        )
        self.expense = self.category("Moradia", "Aluguel", "EXPENSE")
        self.income = self.category("Trabalho", "Salário", "INCOME")
        self.client.force_login(self.user)

    def category(self, group, name, dimension):
        group = CategoryGroup.objects.create(
            family_id=self.family.id, name=group, dimension=dimension
        )
        return Category.objects.create(group=group, name=name)

    def transaction(self, description, day, amount="10.00", tx_type="EXPENSE"):
        tx = Transaction.objects.create(
            family_id=self.family.id,
            type=tx_type,
            description=description,
            total_amount=amount,
            competence_date=day,
            cash_date=day,
            created_by_member_id=self.member.id,
        )
        TransactionEntry.objects.create(
            transaction=tx, account_id=self.account.id, amount=f"-{amount}"
        )
        return tx


class MoneyPagesTests(UxTestCase):
    def test_pages_have_no_raw_decimals(self):
        for amount in ("0.10", "0.20", "1234.56"):
            self.transaction("Compra", "2026-01-02", amount)
        for path in ("/app/", ACCOUNTS, TRANSACTIONS):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertContains(page, "R$ 1.234,")
                self.assertNotRegex(page.text.split("<main")[1], r"\d\.\d{2}\b(?!\.)")

    def test_sums_are_exact_cents(self):
        for amount in ("0.10", "0.20"):
            self.transaction("Compra", "2026-01-02", amount)
        total = get_settled_entries_sum(self.account.id)
        self.assertEqual(str(total), "-0.30")


class MenuTests(UxTestCase):
    def test_only_the_current_page_is_marked(self):
        for path in ("/app/", ACCOUNTS, CATEGORIES, TRANSACTIONS, "/app/familia/"):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertContains(page, 'aria-current="page"', count=1)
                self.assertRegex(
                    page.text, rf'<a href="{path}"[^>]* aria-current="page">'
                )


class UpcomingTests(UxTestCase):
    def test_future_transactions_are_listed_apart(self):
        today = timezone.localdate()
        for days in (-1, 0, 1, 30):
            self.transaction(f"Dia {days}", today + timedelta(days=days))
        page = self.client.get(TRANSACTIONS)
        lists = {
            key: [tx.description for tx in page.context[key]]
            for key in ("transactions", "upcoming")
        }
        self.assertEqual(
            lists,
            {"transactions": ["Dia 0", "Dia -1"], "upcoming": ["Dia 1", "Dia 30"]},
        )
        self.assertNotContains(page, "c-pagination")

    def test_upcoming_limit_shows_total(self):
        self.assertNotContains(self.client.get(TRANSACTIONS), "Próximos")
        for days in range(1, 33):
            self.transaction("Parcela", timezone.localdate() + timedelta(days=days))
        self.assertContains(self.client.get(TRANSACTIONS), "1 a 30 de 32")


class RemovalTests(UxTestCase):
    def setUp(self):
        super().setUp()
        self.tx = self.transaction("Mercado", "2026-01-02", "1234.50")
        self.tx_url = f"{TRANSACTIONS}{self.tx.id}/excluir/"

    def test_nothing_is_removed_before_confirming(self):
        for list_url, url, texts in (
            (
                f"{TRANSACTIONS}{self.tx.id}/editar/",
                self.tx_url,
                ("Mercado", "R$\u00a01.234,50", "02/01/2026", "Corrente",
                 "não poderá ser recuperado"),
            ),
            (
                ACCOUNTS,
                f"{ACCOUNTS}{self.account.id}/remover/",
                ("Corrente", "R$\u00a00,00", "continuam guardados"),
            ),
            (
                CATEGORIES,
                f"{CATEGORIES}{self.expense.id}/remover/",
                ("Aluguel", "Moradia", "continuam guardados"),
            ),
        ):
            with self.subTest(url=url):
                self.assertContains(self.client.get(list_url), f'href="{url}')
                page = self.client.get(url)
                for text in (*texts, "Cancelar"):
                    self.assertContains(page, text)
                self.assertContains(self.client.get(list_url), f'href="{url}')
                back = TRANSACTIONS if url == self.tx_url else list_url
                self.assertRedirects(self.client.post(url), back)
                self.assertNotIn(f'href="{url}', self.client.get(list_url).text)
        self.assertFalse(Transaction.objects.exists())
        self.account.refresh_from_db()
        self.expense.refresh_from_db()
        self.assertFalse(self.account.is_active or self.expense.is_active)

    def test_lists_no_longer_remove_directly(self):
        self.client.post(TRANSACTIONS, {"action": "delete_tx", "tx_id": self.tx.id})
        self.client.post(
            ACCOUNTS, {"action": "delete_account", "account_id": self.account.id}
        )
        self.account.refresh_from_db()
        self.assertTrue(self.account.is_active)
        self.assertTrue(Transaction.objects.exists())

    def test_single_installment_and_paid_statement(self):
        self.tx.installment_plan = InstallmentPlan.objects.create(
            family_id=self.family.id,
            description="TV",
            total_installments=3,
            total_amount=30,
        )
        self.tx.statement = CreditCardStatement.objects.create(
            account_id=self.account.id,
            reference_month="2026-01-01",
            closing_date="2026-01-10",
            due_date="2026-01-17",
        )
        self.tx.status = Transaction.Status.PENDING
        self.tx.save()
        self.assertContains(self.client.get(self.tx_url), "Só esta parcela")
        Transaction.objects.update(status=Transaction.Status.SETTLED)
        res = self.client.get(self.tx_url, follow=True)
        self.assertRedirects(res, TRANSACTIONS)
        self.assertContains(res, "não pode ser excluído")

    def test_foreign_items_are_not_found(self):
        Transaction.objects.update(family_id=uuid.uuid4())
        self.assertEqual(self.client.get(self.tx_url).status_code, 404)
        self.assertEqual(self.client.post(self.tx_url).status_code, 404)
        self.assertTrue(Transaction.objects.exists())


class TransactionFormTestCase(UxTestCase):
    def tx_data(self, **changes):
        return {
            "action": "create_tx",
            "tx_type": "EXPENSE",
            "account_id": str(self.account.id),
            "category_id": str(self.expense.id),
            "amount": "10,00",
            "description": "Padaria",
            "competence_date": "2026-01-02",
            "installments": "1",
            **changes,
        }


class FormErrorTests(TransactionFormTestCase):
    def assertKept(self, page, form, field, *values):
        self.assertContains(page, "Nada foi salvo")
        self.assertContains(page, 'aria-invalid="true"', count=1)
        error_id = f"{page.context[form][field].auto_id}_error"
        self.assertContains(page, f'aria-describedby="{error_id}"')
        self.assertContains(page, f'id="{error_id}"')
        for value in values:
            self.assertContains(page, f'value="{value}"')

    def test_transaction_keeps_what_was_typed(self):
        data = self.tx_data(
            amount="1.234", tx_type="INCOME", category_id=str(self.income.id)
        )
        page = self.client.post(TRANSACTIONS, data)
        self.assertKept(page, "form", "amount", "1.234", "Padaria", "2026-01-02")
        self.assertContains(page, '<option value="INCOME" selected>')
        self.assertContains(page, "Valor ambíguo")
        for change in ({"description": " "}, {"amount": "0"}, {"competence_date": ""}):
            with self.subTest(change=change):
                page = self.client.post(TRANSACTIONS, self.tx_data(**change))
                self.assertKept(page, "form", *change)
        self.assertFalse(Transaction.objects.exists())

    def test_account_and_category_keep_what_was_typed(self):
        page = self.client.post(
            ACCOUNTS,
            {
                "action": "create_account",
                "name": "Visa",
                "type": "CREDIT_CARD",
                "closing_day": "5",
                "due_day": "40",
                "limit_amount": "900,00",
            },
        )
        self.assertKept(page, "account_form", "due_day", "Visa", "5", "40", "900,00")
        page = self.client.post(
            CATEGORIES, {"action": "create_category", "name": "Luz", "group_id": "x"}
        )
        self.assertKept(page, "category_form", "group_id", "Luz")
        self.assertFalse(Category.objects.filter(name="Luz").exists())

    def test_only_the_submitted_card_and_statement_show_the_error(self):
        cards = [
            Account.objects.create(
                family_id=self.family.id, name=name, type="CREDIT_CARD"
            )
            for name in ("A", "B")
        ]
        page = self.client.post(
            ACCOUNTS,
            {
                "action": "configure_card",
                "account_id": cards[1].id,
                "closing_day": "31",
                "due_day": "99",
            },
        )
        self.assertContains(page, f'id="id_due_day_{cards[1].id}_error"')
        self.assertContains(page, 'value="31"', count=1)
        self.assertContains(page, 'aria-invalid="true"', count=1)

        for month in (1, 2):
            statement = CreditCardStatement.objects.create(
                account_id=cards[0].id,
                reference_month=f"2026-0{month}-01",
                closing_date=f"2026-0{month}-10",
                due_date=f"2026-0{month}-17",
            )
            tx = self.transaction("Compra", f"2026-0{month}-02")
            Transaction.objects.filter(id=tx.id).update(
                statement=statement, status="PENDING"
            )
        page = self.client.post(
            ACCOUNTS,
            {
                "action": "pay_statement",
                "statement_id": statement.id,
                "from_account_id": self.account.id,
                "payment_date": "",
            },
        )
        self.assertContains(page, f'id="id_payment_date_{statement.id}_error"')
        self.assertContains(page, 'aria-invalid="true"', count=1)

    def test_success_redirects_so_reload_does_not_repeat(self):
        self.transaction("Anterior", "2026-01-01")
        res = self.client.post(TRANSACTIONS, self.tx_data(), follow=False)
        self.assertRedirects(res, TRANSACTIONS, fetch_redirect_response=False)
        self.assertContains(self.client.get(TRANSACTIONS), "Lançamento registrado")
        self.assertNotContains(self.client.get(TRANSACTIONS), "Lançamento registrado")
        self.assertEqual(Transaction.objects.count(), 2)

    def test_stale_form_keeps_the_text(self):
        page = self.client.post(TRANSACTIONS, self.tx_data(family_id="outra"))
        self.assertContains(page, "Você trocou de família em outra aba")
        self.assertContains(page, 'value="Padaria"')
        self.assertFalse(Transaction.objects.exists())

    def test_malformed_ids_are_not_found(self):
        for data in (
            {"action": "configure_card", "account_id": "x"},
            {"action": "pay_statement"},
        ):
            self.assertEqual(self.client.post(ACCOUNTS, data).status_code, 404)

    def test_removed_category_can_be_added_again(self):
        self.client.post(f"{CATEGORIES}{self.expense.id}/remover/")
        self.client.post(
            CATEGORIES,
            {
                "action": "create_category",
                "name": "Aluguel",
                "group_id": self.expense.group_id,
            },
        )
        self.expense.refresh_from_db()
        self.assertTrue(self.expense.is_active)


class CategoryChoiceTests(TransactionFormTestCase):
    def test_no_category_is_preselected_and_types_are_apart(self):
        page = self.client.get(TRANSACTIONS)
        self.assertContains(
            page, '<option value="" selected>Escolha uma categoria</option>', html=True
        )
        text = page.text
        positions = [
            text.index(part)
            for part in ('label="Despesas"', "&gt; Aluguel", 'label="Receitas"', "&gt; Sal")
        ]
        self.assertEqual(positions, sorted(positions))
        self.assertContains(page, "web/js/lancamentos.js")

    def test_category_of_the_other_type_is_refused(self):
        for tx_type, category, message in (
            ("INCOME", self.expense, "é de despesa. Escolha uma categoria de receita"),
            ("EXPENSE", self.income, "é de receita. Escolha uma categoria de despesa"),
        ):
            with self.subTest(tx_type=tx_type):
                data = self.tx_data(tx_type=tx_type, category_id=str(category.id))
                self.assertContains(self.client.post(TRANSACTIONS, data), message)
        page = self.client.post(TRANSACTIONS, self.tx_data(category_id=""))
        self.assertContains(page, "Preencha este campo")
        self.assertFalse(Transaction.objects.exists())

    def test_type_account_and_date_are_kept_for_the_next_one(self):
        self.transaction("Anterior", "2026-01-01")
        other = Account.objects.create(
            family_id=self.family.id, name="Poupança", type="SAVINGS"
        )
        page = self.client.post(
            TRANSACTIONS,
            self.tx_data(
                tx_type="INCOME",
                category_id=str(self.income.id),
                account_id=str(other.id),
            ),
        )
        initial = page.context["form"].initial
        self.assertEqual(initial["tx_type"], "INCOME")
        self.assertEqual(initial["account_id"], str(other.id))
        self.assertContains(page, 'value="2026-01-02"')
        self.assertNotContains(page, 'value="Padaria"')
        self.assertNotContains(page, 'value="10,00"')
        page = self.client.get(TRANSACTIONS)
        self.assertNotIn("account_id", page.context["form"].initial)


class SuggestedCategoriesTests(TestCase):
    client_class = FamilyFormClient

    def setUp(self):
        self.user = get_user_model().objects.create_user("nova@example.com")
        self.client.force_login(self.user)
        self.family = create_family(user=self.user, name="Nova", display_name="Ana")

    def names(self, family):
        return set(
            Category.objects.filter(
                group__family_id=family.id, is_active=True
            ).values_list("group__dimension", "group__name", "name")
        )

    def use(self, **extra):
        return self.client.post(CATEGORIES, {"action": "create_suggested", **extra})

    def test_new_families_start_with_the_same_categories(self):
        expected = {
            (dimension, group, name)
            for (dimension, group), items in SUGGESTED_CATEGORIES.items()
            for name, _, _ in items
        }
        self.assertEqual(self.names(self.family), expected)
        rent = Category.objects.get(name="Aluguel ou financiamento")
        self.assertEqual(
            (rent.default_nature, rent.default_priority), ("FIXED", "ESSENTIAL")
        )
        self.client.post(
            "/app/familia/", {"action": "create_family", "family_name": "Praia"}
        )
        self.client.post(
            "/api/governance/families",
            {"name": "API", "owner_display_name": "Ana"},
            content_type="application/json",
        )
        for name in ("Praia", "API"):
            self.assertEqual(self.names(Family.objects.get(name=name)), expected)

    def test_button_only_without_active_categories(self):
        self.assertNotContains(self.client.get(CATEGORIES), "create_suggested")
        self.assertContains(self.use(), "já tem categorias")
        total = Category.objects.count()

        # O pedido explícito traz de volta as removidas, sem mudar o que foi ajustado.
        Category.objects.update(is_active=False, default_priority="SUPERFLUOUS")
        self.assertContains(self.client.get(CATEGORIES), "create_suggested")
        self.assertContains(self.use(), f"{total} categorias adicionadas")
        self.assertEqual(Category.objects.filter(is_active=True).count(), total)
        self.assertFalse(Category.objects.exclude(default_priority="SUPERFLUOUS"))

    def test_other_families_are_untouched(self):
        other = Family.objects.create(name="Outra")
        Category.objects.update(is_active=False)
        self.use()
        self.assertEqual(self.names(other), set())

    def test_viewer_and_stale_form_create_nothing(self):
        Category.objects.all().delete()
        self.assertContains(self.use(family_id="outra"), "outra aba")
        FamilyMember.objects.update(role="VIEWER")
        self.assertNotContains(self.client.get(CATEGORIES), "create_suggested")
        self.assertEqual(self.use().status_code, 403)
        self.assertFalse(Category.objects.exists())

    def test_api_accepts_names_that_already_exist(self):
        def post(path, data):
            res = self.client.post(
                f"/api/catalog/{path}", data, content_type="application/json"
            )
            self.assertEqual(res.status_code, 201)
            return res.json()

        total = Category.objects.count()
        group = post(
            "groups",
            {"family_id": self.family.id, "name": "Moradia", "dimension": "EXPENSE"},
        )
        data = {"group_id": group["id"], "name": "Condomínio"}
        self.assertEqual(post("categories", data)["default_nature"], "FIXED")
        changed = post("categories", {**data, "default_nature": "EVENTUAL"})
        self.assertEqual(changed["default_nature"], "EVENTUAL")
        self.assertEqual(changed["default_priority"], "ESSENTIAL")
        self.assertEqual(Category.objects.count(), total)


class FirstStepsTests(TestCase):
    client_class = FamilyFormClient

    def setUp(self):
        self.user = get_user_model().objects.create_user("nova@example.com")
        self.client.force_login(self.user)
        self.family = create_family(user=self.user, name="Nova", display_name="Ana")

    def states(self):
        steps = self.client.get("/app/").context["first_steps"]
        return steps and [step["state"] for step in steps["items"]]

    def add_account(self, name="Banco"):
        return self.client.post(
            ACCOUNTS,
            {
                "action": "create_account",
                "name": name,
                "type": "CHECKING",
                "initial_balance": "100,00",
            },
        )

    def spend(self):
        return self.client.post(
            TRANSACTIONS,
            {
                "action": "create_tx",
                "tx_type": "EXPENSE",
                "account_id": Account.objects.first().id,
                "category_id": Category.objects.get(name="Supermercado").id,
                "amount": "50,00",
                "description": "Mercado",
                "competence_date": "2026-01-02",
            },
        )

    def test_whole_path_and_redirects(self):
        page = self.client.get("/app/")
        self.assertContains(page, "1 de 3 concluídos")
        self.assertContains(page, "Adicionar conta")
        self.assertNotContains(page, "c-kpi-card")
        self.assertEqual(self.states(), ["done", "current", "pending"])
        self.assertContains(self.client.get(TRANSACTIONS), "adicione primeiro uma conta")

        page = self.add_account()
        self.assertRedirects(page, TRANSACTIONS)
        self.assertEqual(
            page.context["form"].initial["account_id"], str(Account.objects.get().id)
        )
        self.assertEqual(self.states(), ["done", "done", "current"])
        self.assertContains(self.client.get("/app/"), "c-kpi-card")
        self.assertRedirects(self.add_account("Outra"), ACCOUNTS)

        page = self.spend()
        self.assertRedirects(page, "/app/")
        self.assertContains(page, "Lançamento registrado")
        self.assertNotContains(page, "Primeiros passos")

        self.assertRedirects(self.spend(), TRANSACTIONS)
        self.assertRedirects(self.add_account("Mais uma"), ACCOUNTS)

    def test_missing_categories_become_a_step(self):
        Category.objects.update(is_active=False)
        self.assertEqual(self.states(), ["done", "current", "pending", "pending"])
        page = self.add_account()
        self.assertContains(page, "Usar categorias sugeridas")
        self.assertEqual(self.states(), ["done", "done", "current", "pending"])
        page = self.client.post(CATEGORIES, {"action": "create_suggested"})
        self.assertRedirects(page, TRANSACTIONS)
        self.assertEqual(self.states(), ["done", "done", "current"])

    def test_removing_every_account_brings_the_step_back(self):
        self.add_account()
        self.spend()
        Account.objects.update(is_active=False)
        self.assertEqual(self.states(), ["done", "current", "done"])


class NoFamilyAndReadOnlyTests(TestCase):
    def setUp(self):
        create_user = get_user_model().objects.create_user
        self.owner = create_user("dona@example.com", "dona@example.com")
        self.user = create_user("ana@example.com", "ana@example.com")
        self.client.force_login(self.user)

    def invite(self, name, email="ana@example.com", **changes):
        family = create_family(user=self.owner, name=name, display_name="Dona")
        invitation = FamilyInvitation.objects.create(
            family=family, email=email, role="VIEWER", invited_by=self.owner
        )
        FamilyInvitation.objects.filter(id=invitation.id).update(**changes)
        return invitation

    def test_only_own_valid_invitations_are_listed(self):
        now = timezone.now()
        mine = self.invite("Souza", email="Ana@Example.com")
        self.invite("Alheia", email="outra@example.com")
        self.invite("Expirada", created_at=now - timedelta(days=8))
        self.invite("Aceita", accepted_at=now)
        page = self.client.get("/app/")
        self.assertContains(page, f"/app/convite/{mine.token}/")
        for name in ("Alheia", "Expirada", "Aceita", "Admin"):
            self.assertNotContains(page, name)

    def test_blank_email_matches_nothing(self):
        self.invite("Vazia", email="")
        user = get_user_model().objects.create_user("sememail")
        self.client.force_login(user)
        self.assertEqual(self.client.get("/app/").context["my_invitations"], [])

    def test_first_family_opens_the_dashboard(self):
        self.assertNotContains(self.client.get("/app/"), "Convites para você")
        page = self.client.post(
            "/app/familia/",
            {"action": "create_family", "family_name": "Minha"},
            follow=True,
        )
        self.assertRedirects(page, "/app/")
        self.assertContains(page, "Primeiros passos")

    def test_viewer_is_told_about_read_only_access(self):
        invitation = self.invite("Souza")
        page = self.client.post(f"/app/convite/{invitation.token}/", follow=True)
        self.assertContains(page, "Você tem acesso somente para visualizar")
        self.assertNotContains(page, "Primeiros passos")
        for path in ("/app/", ACCOUNTS, CATEGORIES, TRANSACTIONS, "/app/familia/"):
            self.assertContains(self.client.get(path), "Somente leitura")
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get("/app/"), "Somente leitura")


class SearchTests(UxTestCase):
    def setUp(self):
        super().setUp()
        self.savings = Account.objects.create(
            family_id=self.family.id, name="Reserva", type="SAVINGS", is_active=False
        )
        self.add("Farmácia São João", "2026-01-10", "120.50", self.expense)
        self.add("Água e luz", "2026-02-10", "1200.00", self.expense, self.savings)
        self.add("Bônus", "2026-03-10", "300.00", self.income, tx_type="INCOME")

    def add(self, name, day, amount, category, account=None, tx_type="EXPENSE"):
        tx = self.transaction(name, day, amount, tx_type)
        tx.splits.create(category_id=category.id, amount=amount)
        if account:
            tx.entries.update(account_id=account.id)

    def found(self, **params):
        page = self.client.get(TRANSACTIONS, params)
        return [tx.description for tx in page.context["transactions"]]

    def test_each_filter(self):
        pharmacy, water, bonus = "Farmácia São João", "Água e luz", "Bônus"
        for params, expected in (
            ({}, [bonus, water, pharmacy]),
            ({"q": "FARMACIA sao"}, [pharmacy]),
            ({"q": "agua"}, [water]),
            ({"q": "120,50"}, [pharmacy]),
            ({"q": "R$ 1.200,00"}, [water]),
            ({"q": "%"}, []),
            ({"tipo": "INCOME"}, [bonus]),
            ({"conta": self.savings.id}, [water]),
            ({"categoria": self.expense.id}, [water, pharmacy]),
            ({"de": "2026-02-10"}, [bonus, water]),
            ({"ate": "2026-02-10"}, [water, pharmacy]),
            ({"q": "a", "tipo": "EXPENSE", "de": "2026-02-01"}, [water]),
        ):
            with self.subTest(params=params):
                self.assertEqual(self.found(**params), expected)

    def test_invalid_filters_show_the_error_and_no_list(self):
        for params in (
            {"conta": uuid.uuid4()},
            {"categoria": "x"},
            {"de": "ontem"},
            {"de": "2026-02-01", "ate": "2026-01-01"},
            {"periodo": "este-mes", "de": "2026-01-01"},
            {"situacao": "x"},
        ):
            with self.subTest(params=params):
                page = self.client.get(TRANSACTIONS, params)
                self.assertContains(page, 'class="c-field-error"')
                self.assertFalse(page.context["transactions"])

    def test_periods_follow_the_calendar(self):
        first = timezone.localdate().replace(day=1)
        previous = (first - timedelta(days=1)).replace(day=1)
        for name, day in (
            ("Atual", first),
            ("Anterior", previous),
            ("Fim anterior", first - timedelta(days=1)),
            ("Antigo", first - timedelta(days=100)),
        ):
            self.transaction(name, day)
        names = {"Atual", "Anterior", "Fim anterior", "Antigo"}
        for period, expected in (
            ("este-mes", {"Atual"}),
            ("mes-passado", {"Anterior", "Fim anterior"}),
            ("3-meses", {"Atual", "Anterior", "Fim anterior"}),
        ):
            with self.subTest(period=period):
                self.assertEqual(names & set(self.found(periodo=period)), expected)

    def test_status_and_totals_cover_the_whole_result(self):
        Transaction.objects.filter(description="Água e luz").update(status="PENDING")
        self.assertEqual(self.found(situacao="aberta"), ["Água e luz"])
        self.assertEqual(len(self.found(situacao="paga")), 2)
        for number in range(31):
            self.transaction("Bônus gasto", "2026-01-05", "10.00")
        self.transaction("Bônus movido", "2026-01-05", "999.00", "TRANSFER")
        future = timezone.localdate() + timedelta(days=5)
        self.transaction("Bônus futuro", future, "1.00")
        page = self.client.get(TRANSACTIONS, {"q": "bonus"})
        self.assertContains(page, "34 no total")
        self.assertContains(page, "Receitas R$\u00a0300,00 · Despesas R$\u00a0311,00")
        self.assertEqual(page.context["transactions"][0].description, "Bônus futuro")
        self.assertNotContains(page, 'id="proximos"')

    def test_removed_items_can_be_filtered_and_active_filters_are_shown(self):
        Category.objects.filter(id=self.expense.id).update(is_active=False)
        page = self.client.get(TRANSACTIONS, {"categoria": self.expense.id, "q": "<b>"})
        self.assertContains(page, "Reserva (removida)")
        self.assertContains(page, "Categoria: Moradia &gt; Aluguel (removida)")
        self.assertContains(page, "&lt;b&gt;")
        self.assertNotContains(page, "<b>")
        self.assertContains(page, "Limpar filtros", count=2)

    def test_rows_show_category_and_account_without_extra_queries(self):
        self.assertContains(self.client.get(TRANSACTIONS), "Aluguel · Reserva")
        with CaptureQueriesContext(connection) as few:
            self.client.get(TRANSACTIONS)
        for number in range(20):
            self.add(f"Mais {number}", "2026-01-05", "1.00", self.expense)
        with self.assertNumQueries(len(few)):
            self.client.get(TRANSACTIONS)

    def test_other_family_is_never_found(self):
        Transaction.objects.filter(description="Bônus").update(family_id=uuid.uuid4())
        self.assertEqual(self.found(q="bonus"), [])

    def test_pages_keep_the_filters(self):
        for number in range(35):
            self.transaction(f"Pão {number}", "2026-01-05")
        page = self.client.get(TRANSACTIONS, {"q": "pao", "pagina": 2})
        self.assertContains(page, "31 a 35 de 35")
        self.assertContains(page, "?q=pao&amp;pagina=1#ultimos")
        self.assertEqual(len(self.found(q="pao", pagina="99")), 5)
        self.assertEqual(len(self.found(q="pao", pagina="x")), 30)

    def test_deleting_returns_to_the_filtered_list(self):
        listing = f"{TRANSACTIONS}?q=agua&pagina=1"
        tx = Transaction.objects.get(description="Água e luz")
        url = f"{TRANSACTIONS}{tx.id}/excluir/"
        edit = f"{TRANSACTIONS}{tx.id}/editar/"
        encoded = "?next=%2Fapp%2Flancamentos%2F%3Fq%3Dagua%26pagina%3D1"
        self.assertContains(self.client.get(listing), edit + encoded)
        self.assertContains(self.client.get(edit, {"next": listing}), url + encoded)
        page = self.client.get(url, {"next": listing})
        self.assertContains(page, 'href="/app/lancamentos/?q=agua&amp;pagina=1"')
        for bad in ("https://mau.example/", "//mau.example/app/lancamentos/", "/admin/"):
            page = self.client.get(url, {"next": bad})
            self.assertEqual(page.context["back_url"], TRANSACTIONS)
        self.assertRedirects(self.client.post(url, {"next": listing}), listing)
