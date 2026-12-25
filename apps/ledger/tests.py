from datetime import date
from decimal import Decimal
import uuid

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from apps.accounts.models import Account, CreditCardConfig
from apps.catalog.models import Category, CategoryGroup, Nature, Priority
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.money import parse_amount
from apps.ledger.services import (
    SplitInput,
    get_settled_entries_sum,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
    record_income_or_expense,
    record_transfer,
)


class LedgerServicesTests(TestCase):
    def setUp(self):
        self.family_id = uuid.uuid4()
        self.member_a = uuid.uuid4()
        self.member_b = uuid.uuid4()
        self.account_checking = uuid.uuid4()
        self.account_savings = uuid.uuid4()

        group = CategoryGroup.objects.create(
            family_id=self.family_id,
            name="Moradia",
            dimension=CategoryGroup.Dimension.EXPENSE,
        )
        self.cat_energy = Category.objects.create(
            group=group,
            name="Energia elétrica",
            default_nature=Nature.FIXED,
            default_priority=Priority.ESSENTIAL,
        )
        self.cat_maintenance = Category.objects.create(
            group=group,
            name="Manutenção",
            default_nature=Nature.EVENTUAL,
            default_priority=Priority.IMPORTANT,
        )

    def test_record_expense_inherits_category_defaults(self):
        tx = record_income_or_expense(
            family_id=self.family_id,
            tx_type=Transaction.Type.EXPENSE,
            account_id=self.account_checking,
            description="Conta de luz",
            total_amount=Decimal("230.00"),
            competence_date=date(2026, 12, 10),
            created_by_member_id=self.member_a,
            splits=[SplitInput(category_id=self.cat_energy.id, amount=Decimal("230.00"))],
        )

        self.assertEqual(tx.entries.count(), 1)
        self.assertEqual(tx.entries.first().amount, Decimal("-230.00"))

        split = tx.splits.first()
        self.assertEqual(split.nature, Nature.FIXED)
        self.assertEqual(split.priority, Priority.ESSENTIAL)
        self.assertEqual(
            get_settled_entries_sum(self.account_checking), Decimal("-230.00")
        )

    def test_record_expense_with_split_and_responsibles(self):
        tx = record_income_or_expense(
            family_id=self.family_id,
            tx_type=Transaction.Type.EXPENSE,
            account_id=self.account_checking,
            description="Compra mista",
            total_amount=Decimal("100.00"),
            competence_date=date(2026, 12, 15),
            created_by_member_id=self.member_a,
            splits=[
                SplitInput(
                    category_id=self.cat_energy.id,
                    amount=Decimal("60.00"),
                    responsible_member_id=self.member_a,
                ),
                SplitInput(
                    category_id=self.cat_maintenance.id,
                    amount=Decimal("40.00"),
                    responsible_member_id=self.member_b,
                ),
            ],
        )

        self.assertEqual(tx.splits.count(), 2)

    def test_record_expense_rejects_mismatched_split_sum(self):
        with self.assertRaises(ValidationError):
            record_income_or_expense(
                family_id=self.family_id,
                tx_type=Transaction.Type.EXPENSE,
                account_id=self.account_checking,
                description="Erro de soma",
                total_amount=Decimal("100.00"),
                competence_date=date(2026, 12, 15),
                created_by_member_id=self.member_a,
                splits=[
                    SplitInput(
                        category_id=self.cat_energy.id,
                        amount=Decimal("90.00"),
                    )
                ],
            )

    def test_record_transfer_is_zero_sum_and_updates_balances(self):
        tx = record_transfer(
            family_id=self.family_id,
            from_account_id=self.account_checking,
            to_account_id=self.account_savings,
            description="Reserva mensal",
            amount=Decimal("500.00"),
            competence_date=date(2026, 12, 20),
            created_by_member_id=self.member_a,
        )

        entries_sum = sum(e.amount for e in tx.entries.all())
        self.assertEqual(entries_sum, Decimal("0.00"))
        self.assertEqual(
            get_settled_entries_sum(self.account_checking), Decimal("-500.00")
        )
        self.assertEqual(
            get_settled_entries_sum(self.account_savings), Decimal("500.00")
        )

    def test_record_transfer_rejects_same_account(self):
        with self.assertRaises(ValidationError):
            record_transfer(
                family_id=self.family_id,
                from_account_id=self.account_checking,
                to_account_id=self.account_checking,
                description="Inválida",
                amount=Decimal("100.00"),
                competence_date=date(2026, 12, 20),
                created_by_member_id=self.member_a,
            )

    def test_credit_card_installment_and_statement_payment(self):
        card = Account.objects.create(
            family_id=self.family_id,
            name="Cartão Nubank",
            type=Account.AccountType.CREDIT_CARD,
        )
        CreditCardConfig.objects.create(
            account=card,
            closing_day=10,
            due_day=17,
            limit_amount=Decimal("5000.00"),
        )

        # Compra no dia 15 (após fechamento dia 10) -> cai na fatura de Janeiro/2027
        plan = record_credit_card_installment_purchase(
            family_id=self.family_id,
            card_account_id=card.id,
            description="Geladeira",
            total_amount=Decimal("100.00"),
            total_installments=3,
            purchase_date=date(2026, 12, 15),
            created_by_member_id=self.member_a,
            splits=[
                SplitInput(
                    category_id=self.cat_maintenance.id,
                    amount=Decimal("100.00"),
                )
            ],
        )

        txs = list(plan.transactions.order_by("competence_date"))
        self.assertEqual(len(txs), 3)
        # 100 / 3 = 33.34 + 33.33 + 33.33
        self.assertEqual(txs[0].total_amount, Decimal("33.34"))
        self.assertEqual(txs[1].total_amount, Decimal("33.33"))
        self.assertEqual(txs[2].total_amount, Decimal("33.33"))
        self.assertEqual(txs[0].statement.reference_month, date(2027, 1, 1))
        self.assertEqual(txs[1].statement.reference_month, date(2027, 2, 1))

        # Paga a fatura de Janeiro/2027
        jan_statement = txs[0].statement
        pay_tx = pay_credit_card_statement(
            family_id=self.family_id,
            statement_id=jan_statement.id,
            from_account_id=self.account_checking,
            payment_date=date(2027, 1, 17),
            created_by_member_id=self.member_a,
        )

        jan_statement.refresh_from_db()
        self.assertEqual(jan_statement.status, CreditCardStatement.Status.PAID)
        self.assertEqual(pay_tx.type, Transaction.Type.TRANSFER)
        self.assertEqual(
            get_settled_entries_sum(self.account_checking), Decimal("-33.34")
        )
        # No cartão: -33.34 (despesa liquidada) + 33.34 (transferência) = 0.00
        self.assertEqual(get_settled_entries_sum(card.id), Decimal("0.00"))

    def test_forgotten_purchase_reopens_paid_statement(self):
        card = Account.objects.create(
            family_id=self.family_id, name="Cartão", type="CREDIT_CARD"
        )
        CreditCardConfig.objects.create(account=card, closing_day=10, due_day=17)

        def buy(amount):
            plan = record_credit_card_installment_purchase(
                family_id=self.family_id,
                card_account_id=card.id,
                description="Compra",
                total_amount=Decimal(amount),
                total_installments=1,
                purchase_date=date(2026, 12, 5),
                created_by_member_id=self.member_a,
                splits=[SplitInput(self.cat_energy.id, Decimal(amount))],
            )
            return plan.transactions.get().statement

        def pay(statement):
            return pay_credit_card_statement(
                family_id=self.family_id,
                statement_id=statement.id,
                from_account_id=self.account_checking,
                payment_date=date(2026, 12, 17),
                created_by_member_id=self.member_a,
            )

        self.assertEqual(pay(buy("100.00")).total_amount, Decimal("100.00"))
        statement = buy("30.00")
        statement.refresh_from_db()
        self.assertEqual(statement.status, CreditCardStatement.Status.CLOSED)

        self.assertEqual(pay(statement).total_amount, Decimal("30.00"))
        self.assertEqual(get_settled_entries_sum(card.id), Decimal("0.00"))
        with self.assertRaisesMessage(ValidationError, "já foi paga"):
            pay(statement)


class ParseAmountTests(SimpleTestCase):
    def test_accepted_formats(self):
        for raw, expected in {
            "1.234,56": "1234.56",
            "1234,5": "1234.50",
            "1234.56": "1234.56",
            "1,234.56": "1234.56",
            "1.234.567": "1234567",
            "R$ 10": "10",
            "-420.50": "-420.50",
        }.items():
            with self.subTest(raw=raw):
                self.assertEqual(parse_amount(raw), Decimal(expected))

    def test_rejected_values(self):
        for raw in (None, "", "abc", "1.234", "1,234", "1,2,3", "NaN", "1e5", "9" * 14):
            with self.subTest(raw=raw), self.assertRaises(ValidationError):
                parse_amount(raw)
