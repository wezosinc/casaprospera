import uuid
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.accounts.models import Account, CreditCardConfig
from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import Family, FamilyMember
from apps.ledger.models import CreditCardStatement, InstallmentPlan, Transaction
from apps.ledger.services import get_settled_entries_sum
from apps.wealth.services import get_net_worth_summary
from apps.web.testing import FamilyFormClient

ACCOUNTS = "/app/contas/"
TRANSACTIONS = "/app/lancamentos/"


class CardTestCase(TestCase):
    client_class = FamilyFormClient

    def setUp(self):
        self.family = Family.objects.create(name="Casa")
        self.user = self.add_member(self.family, "dona", FamilyMember.Role.ADMIN)
        self.checking = self.account(self.family, "Corrente", "CHECKING", 1000)
        self.card = self.account(self.family, "Cartão", "CREDIT_CARD")
        CreditCardConfig.objects.create(account=self.card, closing_day=10, due_day=17)
        group = CategoryGroup.objects.create(
            family_id=self.family.id, name="G", dimension="EXPENSE"
        )
        self.category = Category.objects.create(group=group, name="C")
        self.client.force_login(self.user)

    def add_member(self, family, name, role):
        user = get_user_model().objects.create_user(username=name)
        FamilyMember.objects.create(
            family=family, user=user, role=role, display_name=name
        )
        return user

    def account(self, family, name, acc_type, balance=0):
        return Account.objects.create(
            family_id=family.id, name=name, type=acc_type, initial_balance=balance
        )

    def buy(self, account=None, **extra):
        return self.client.post(
            TRANSACTIONS,
            {
                "action": "create_tx",
                "tx_type": "EXPENSE",
                "account_id": str((account or self.card).id),
                "category_id": str(self.category.id),
                "amount": "300,00",
                "description": "Compra",
                "competence_date": "2026-12-05",
                "installments": "1",
                **extra,
            },
        )

    def pay(self, statement, account=None, **extra):
        return self.client.post(
            ACCOUNTS,
            {
                "action": "pay_statement",
                "statement_id": str(statement.id),
                "from_account_id": str((account or self.checking).id),
                "payment_date": "2026-12-17",
                **extra,
            },
        )

    def delete(self, tx):
        return self.client.post(f"{TRANSACTIONS}{tx.id}/excluir/")


class CardPurchaseTests(CardTestCase):
    def test_purchase_stays_pending_on_statement(self):
        self.assertContains(self.buy(), "Compra registrada na fatura")
        tx = Transaction.objects.get()
        self.assertEqual(tx.status, Transaction.Status.PENDING)
        self.assertEqual(tx.statement.reference_month, date(2026, 12, 1))
        self.assertEqual(tx.splits.get().category_id, self.category.id)
        self.assertEqual(get_settled_entries_sum(self.checking.id), 0)
        summary = get_net_worth_summary(family_id=self.family.id)
        self.assertEqual(summary.net_worth, Decimal("700.00"))

        self.buy(competence_date="2026-12-11", amount="50,00")
        self.assertEqual(
            Transaction.objects.get(total_amount=50).statement.reference_month,
            date(2027, 1, 1),
        )

    def test_installments(self):
        self.buy(amount="100,00", installments="3")
        months = Transaction.objects.order_by("competence_date").values_list(
            "statement__reference_month", "total_amount"
        )
        self.assertEqual(
            list(months),
            [
                (date(2026, 12, 1), Decimal("33.34")),
                (date(2027, 1, 1), Decimal("33.33")),
                (date(2027, 2, 1), Decimal("33.33")),
            ],
        )

    def test_invalid_purchases_save_nothing(self):
        for installments in ("0", "121", "-1", "2,5", "abc"):
            with self.subTest(installments=installments):
                res = self.buy(installments=installments)
                self.assertContains(res, "parcelas deve ser de 1 a 120")
        res = self.buy(amount="1,00", installments="120")
        self.assertContains(res, "baixo demais")
        self.assertContains(self.buy(competence_date=""), "Data inválida")
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(InstallmentPlan.objects.exists())

    def test_card_without_config_then_configured(self):
        card = self.account(self.family, "Novo", "CREDIT_CARD")
        self.assertContains(self.buy(card), "na página Contas")
        self.assertFalse(Transaction.objects.exists())
        self.assertContains(self.client.get(ACCOUNTS), "Configurar cartão Novo")

        config = {
            "action": "configure_card",
            "account_id": str(card.id),
            "closing_day": "5",
            "due_day": "12",
        }
        res = self.client.post(ACCOUNTS, {**config, "due_day": "32"})
        self.assertContains(res, "Dia de vencimento deve ser um número de 1 a 31")
        res = self.client.post(ACCOUNTS, {**config, "limit_amount": "5.000,00"})
        self.assertNotContains(res, "Configurar cartão")
        card.refresh_from_db()
        self.assertEqual(card.credit_card_config.limit_amount, Decimal("5000.00"))
        self.assertContains(
            self.client.post(ACCOUNTS, config), "já está configurado"
        )
        self.assertContains(self.buy(card), "Compra registrada na fatura")

    def test_income_on_card_and_other_accounts_stay_settled(self):
        group = CategoryGroup.objects.create(
            family_id=self.family.id, name="R", dimension="INCOME"
        )
        refund = Category.objects.create(group=group, name="Estorno")
        self.buy(tx_type="INCOME", amount="20,00", category_id=str(refund.id))
        self.buy(self.checking, installments="5")
        self.assertEqual(
            set(Transaction.objects.values_list("status", "statement")),
            {(Transaction.Status.SETTLED, None)},
        )
        self.assertEqual(get_settled_entries_sum(self.card.id), 20)
        self.assertEqual(get_settled_entries_sum(self.checking.id), -300)

    def test_new_card_requires_cycle(self):
        Account.objects.filter(id=self.card.id).delete()
        data = {"action": "create_account", "name": "Visa", "type": "CREDIT_CARD"}
        for bad in ({}, {"closing_day": "0", "due_day": "5"}, {"closing_day": "5"}):
            with self.subTest(bad=bad):
                res = self.client.post(ACCOUNTS, {**data, **bad})
                self.assertContains(res, "deve ser um número de 1 a 31")
        days = {"closing_day": "5", "due_day": "12"}
        res = self.client.post(ACCOUNTS, {**data, **days, "limit_amount": "-1,00"})
        self.assertContains(res, "não pode ser negativo")
        self.assertFalse(Account.objects.filter(name="Visa").exists())
        self.client.post(ACCOUNTS, {**data, **days})
        self.assertEqual(CreditCardConfig.objects.get().account.name, "Visa")


class StatementPaymentTests(CardTestCase):
    def setUp(self):
        super().setUp()
        self.buy()
        self.purchase = Transaction.objects.get()
        self.statement = self.purchase.statement

    def assertUnpaid(self):
        self.assertFalse(Transaction.objects.filter(type="TRANSFER").exists())
        self.purchase.refresh_from_db()
        self.assertEqual(self.purchase.status, Transaction.Status.PENDING)

    def test_page_lists_and_pays_statement(self):
        res = self.client.get(ACCOUNTS)
        self.assertContains(res, "fatura 12/2026")
        self.assertContains(res, "vence em 17/12/2026")
        self.assertContains(res, "R$\u00a0300,00")

        res = self.pay(self.statement)
        self.assertContains(res, "Fatura paga: R$\u00a0300,00")
        self.assertContains(res, "Nenhuma fatura em aberto")
        self.purchase.refresh_from_db()
        self.statement.refresh_from_db()
        self.assertEqual(self.purchase.status, Transaction.Status.SETTLED)
        self.assertEqual(self.statement.status, CreditCardStatement.Status.PAID)
        self.assertEqual(get_settled_entries_sum(self.checking.id), -300)
        self.assertEqual(get_settled_entries_sum(self.card.id), 0)
        self.assertContains(self.pay(self.statement), "já foi paga")

        # A transferência vinculada não entra no valor em aberto.
        self.buy(amount="40,00")
        self.assertContains(self.client.get(ACCOUNTS), "R$\u00a040,00")
        self.assertContains(self.pay(self.statement), "Fatura paga: R$\u00a040,00")

    def test_foreign_statement_is_refused(self):
        other = Family.objects.create(name="Outra")
        card = self.account(other, "Alheio", "CREDIT_CARD")
        statement = CreditCardStatement.objects.create(
            account_id=card.id,
            reference_month=date(2026, 12, 1),
            closing_date=date(2026, 12, 10),
            due_date=date(2026, 12, 17),
        )
        self.assertEqual(self.pay(statement).status_code, 404)
        self.assertUnpaid()

    def test_invalid_paying_account_or_date_is_refused(self):
        other = Family.objects.create(name="Outra")
        removed = self.account(self.family, "Antiga", "SAVINGS")
        Account.objects.filter(id=removed.id).update(is_active=False)
        for account in (self.account(other, "X", "CHECKING"), self.card, removed):
            with self.subTest(account=account.name):
                res = self.pay(self.statement, account)
                self.assertContains(res, "Escolha uma conta ativa da família")
        self.assertContains(
            self.pay(self.statement, payment_date="x"), "Data inválida"
        )
        self.assertUnpaid()

    def test_viewer_sees_statements_but_cannot_pay(self):
        self.client.force_login(
            self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        )
        res = self.client.get(ACCOUNTS)
        self.assertContains(res, "fatura 12/2026")
        self.assertNotContains(res, "pay_statement")
        self.assertEqual(self.pay(self.statement).status_code, 403)
        self.assertUnpaid()

    def test_deletion_rules(self):
        self.buy(amount="10,00")
        extra = Transaction.objects.get(total_amount=10)
        self.assertContains(self.delete(extra), "Lançamento excluído")

        self.pay(self.statement)
        payment = Transaction.objects.get(type="TRANSFER")
        self.assertEqual(payment.statement_id, self.statement.id)
        for tx in (payment, self.purchase):
            page = self.client.get(f"{TRANSACTIONS}{tx.id}/editar/")
            self.assertNotContains(page, "/excluir/")
        for tx in (payment, self.purchase):
            with self.subTest(tx=tx.description):
                self.assertContains(self.delete(tx), "não pode ser excluído")
        self.assertEqual(Transaction.objects.count(), 2)

        self.buy(self.checking, description="Avulsa")
        avulsa = Transaction.objects.get(description="Avulsa")
        self.assertContains(self.delete(avulsa), "Lançamento excluído")
        missing = Transaction(id=uuid.uuid4())
        self.assertEqual(self.delete(missing).status_code, 404)
