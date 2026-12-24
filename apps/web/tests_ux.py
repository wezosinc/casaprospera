from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.accounts.models import Account
from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import Family, FamilyMember
from apps.ledger.models import Transaction, TransactionEntry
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
            ("-1234.5", "-R$ 1.234,50"),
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
                self.assertContains(page, "aria-current", count=1)
                self.assertContains(page, f'<a href="{path}" aria-current="page">')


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
        self.assertNotContains(page, "Mostrando")

    def test_upcoming_limit_shows_total(self):
        self.assertNotContains(self.client.get(TRANSACTIONS), "Próximos")
        for days in range(1, 33):
            self.transaction("Parcela", timezone.localdate() + timedelta(days=days))
        self.assertContains(self.client.get(TRANSACTIONS), "Mostrando 30 de 32")
