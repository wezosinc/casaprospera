import uuid
from datetime import date
from decimal import Decimal

from apps.accounts.models import Account, CreditCardConfig
from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import FamilyMember
from apps.governance.services import anonymize_user
from apps.integrations.services import import_csv_statement
from apps.ledger.models import (
    CreditCardStatement,
    Transaction,
    TransactionChange,
)
from apps.ledger.services import (
    SplitInput,
    get_settled_entries_sum,
    list_open_statements,
    record_income_or_expense,
    record_transfer,
)
from apps.planning.services import get_budget_vs_actual, upsert_budget
from apps.wealth.services import get_net_worth_summary
from apps.web.tests_cards import ACCOUNTS, TRANSACTIONS, CardTestCase


class EditTestCase(CardTestCase):
    def setUp(self):
        super().setUp()
        self.member = self.family.members.get()
        self.savings = self.account(self.family, "Reserva", "SAVINGS", 500)
        self.food = Category.objects.create(
            group=self.category.group, name="Comida", default_priority="ESSENTIAL"
        )
        group = CategoryGroup.objects.create(
            family_id=self.family.id, name="R", dimension="INCOME"
        )
        self.salary = Category.objects.create(group=group, name="Salário")

    def url(self, tx):
        return f"{TRANSACTIONS}{tx.id}/editar/"

    def edit(self, tx, **changes):
        """Envia o formulário como ele abriu, com as mudanças informadas."""
        page = self.client.get(self.url(tx))
        form = page.context["form"]
        data = {name: form[name].value() for name in form.fields}
        data["version"] = page.context["tx"].version
        return self.client.post(self.url(tx), {**data, **changes})

    def spend(self, splits=None, **changes):
        data = {
            "family_id": self.family.id,
            "tx_type": "EXPENSE",
            "account_id": self.checking.id,
            "description": "Mercado",
            "total_amount": Decimal("100.00"),
            "competence_date": date(2026, 11, 5),
            "created_by_member_id": self.member.id,
            "splits": splits or [SplitInput(self.category.id, Decimal("100.00"))],
            **changes,
        }
        return record_income_or_expense(**data)

    def balance(self, account):
        return get_settled_entries_sum(account.id)


class EditTransactionTests(EditTestCase):
    def test_every_field_and_everything_that_depends_on_them(self):
        tx = self.spend()
        res = self.edit(
            tx,
            account_id=str(self.savings.id),
            category_id=str(self.food.id),
            amount="1.250,50",
            description="Feira",
            competence_date="2026-12-07",
        )
        self.assertRedirects(res, TRANSACTIONS)
        self.assertContains(res, "Lançamento alterado")
        tx.refresh_from_db()
        self.assertEqual(
            (tx.description, tx.total_amount, tx.competence_date, tx.cash_date),
            ("Feira", Decimal("1250.50"), date(2026, 12, 7), date(2026, 12, 7)),
        )
        split = tx.splits.get()
        self.assertEqual(
            (split.category_id, split.amount, split.priority),
            (self.food.id, Decimal("1250.50"), "ESSENTIAL"),
        )
        self.assertEqual(self.balance(self.checking), 0)
        self.assertEqual(self.balance(self.savings), Decimal("-1250.50"))
        summary = get_net_worth_summary(family_id=self.family.id)
        self.assertEqual(summary.net_worth, Decimal("249.50"))
        for month, spent in ((11, 0), (12, Decimal("1250.50"))):
            upsert_budget(
                family_id=self.family.id,
                reference_month=date(2026, month, 1),
                category_id=self.food.id,
                planned_amount=Decimal("10"),
            )
            [item] = get_budget_vs_actual(
                family_id=self.family.id, reference_month=date(2026, month, 1)
            )
            self.assertEqual(item.actual_amount, spent)

    def test_expense_becomes_income(self):
        tx = self.spend()
        res = self.edit(tx, tx_type="INCOME")
        self.assertContains(res, "é de despesa. Escolha uma categoria de receita")
        self.assertEqual(self.balance(self.checking), -100)
        self.edit(tx, tx_type="INCOME", category_id=str(self.salary.id))
        self.assertEqual(self.balance(self.checking), 100)

    def test_separate_cash_date_is_kept(self):
        tx = self.spend(cash_date=date(2026, 11, 20))
        self.edit(tx, competence_date="2026-11-06")
        tx.refresh_from_db()
        self.assertEqual(tx.cash_date, date(2026, 11, 20))

    def test_invalid_values_save_nothing_and_keep_the_text(self):
        tx = self.spend()
        for change in ({"amount": "0"}, {"description": ""}, {"competence_date": "x"}):
            with self.subTest(change=change):
                res = self.edit(tx, **change)
                self.assertContains(res, "Nada foi salvo")
        res = self.edit(tx, account_id=str(self.card.id), description="Novo texto")
        self.assertContains(res, "Para passar uma despesa para o cartão")
        self.assertContains(res, 'value="Novo texto"')
        self.assertFalse(TransactionChange.objects.exists())

    def test_removed_account_and_category_stay_available(self):
        tx = self.spend()
        Account.objects.filter(id=self.checking.id).update(is_active=False)
        Category.objects.filter(id=self.category.id).update(is_active=False)
        self.assertContains(self.edit(tx, description="Novo"), "Lançamento alterado")
        self.assertEqual(self.balance(self.checking), -100)

    def test_split_transaction_is_not_flattened(self):
        tx = self.spend(
            splits=[
                SplitInput(self.category.id, Decimal("40.00")),
                SplitInput(self.food.id, Decimal("60.00")),
            ]
        )
        page = self.client.get(self.url(tx))
        self.assertContains(page, "dividido entre categorias")
        self.assertEqual(
            set(page.context["form"].fields), {"description", "competence_date"}
        )
        self.edit(tx, description="Dividido", amount="1,00")
        tx.refresh_from_db()
        self.assertEqual((tx.description, tx.total_amount), ("Dividido", 100))
        self.assertEqual(tx.splits.count(), 2)

    def test_transfer_changes_only_the_description(self):
        tx = record_transfer(
            family_id=self.family.id,
            from_account_id=self.checking.id,
            to_account_id=self.savings.id,
            description="Guardar",
            amount=Decimal("50"),
            competence_date=date(2026, 11, 5),
            created_by_member_id=self.member.id,
        )
        page = self.client.get(self.url(tx))
        self.assertEqual(set(page.context["form"].fields), {"description"})
        self.assertContains(page, "Corrente → Reserva")
        self.edit(tx, description="Poupar", amount="1,00")
        tx.refresh_from_db()
        self.assertEqual((tx.description, tx.total_amount), ("Poupar", 50))

    def test_access(self):
        tx = self.spend()
        Transaction.objects.update(family_id=uuid.uuid4())
        for method in (self.client.get, self.client.post):
            res = method(self.url(tx))
            self.assertContains(res, "não encontrado", status_code=404)
        Transaction.objects.update(family_id=self.family.id)
        self.assertContains(
            self.client.post(self.url(tx), {"family_id": "outra"}), "outra aba"
        )
        viewer = self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)
        self.assertNotContains(self.client.get(TRANSACTIONS), "/editar/")
        self.assertEqual(self.client.get(self.url(tx)).status_code, 403)
        self.assertEqual(self.client.post(self.url(tx)).status_code, 403)
        tx.refresh_from_db()
        self.assertEqual(tx.version, 1)

    def test_older_page_never_overwrites_a_newer_edit(self):
        tx = self.spend()
        self.edit(tx, description="Primeira")
        res = self.edit(tx, description="Segunda", version="1")
        self.assertContains(res, "mudou depois que você abriu")
        self.assertContains(res, 'value="Primeira"')
        self.assertNotContains(res, "Segunda")
        url = self.url(tx)
        tx.delete()
        res = self.client.post(url, {"version": "2"})
        self.assertContains(res, "Nada foi salvo", status_code=404)


class EditCardPurchaseTests(EditTestCase):
    def open_amounts(self):
        return {
            f"{s.reference_month:%m/%Y}": s.open_amount
            for s in list_open_statements([self.card.id])
        }

    def test_single_purchase_moves_to_the_right_statement(self):
        self.buy()
        tx = Transaction.objects.get()
        self.assertEqual(
            set(self.client.get(self.url(tx)).context["form"].fields),
            {"category_id", "amount", "description", "competence_date", "own_need"},
        )
        self.edit(
            tx, competence_date="2026-12-15", amount="80,00", category_id=self.food.id
        )
        self.assertEqual(self.open_amounts(), {"01/2027": 80})
        tx.refresh_from_db()
        self.assertEqual(tx.entries.get().amount, -80)
        self.assertEqual(tx.installment_plan.total_amount, 80)
        self.assertIsNone(tx.cash_date)

    def test_moving_into_a_paid_statement_reopens_it(self):
        self.buy(competence_date="2026-11-05")
        paid = CreditCardStatement.objects.get()
        self.pay(paid)
        self.buy(amount="40,00")
        tx = Transaction.objects.get(total_amount=40)
        self.edit(tx, competence_date="2026-11-06")
        paid.refresh_from_db()
        self.assertEqual(paid.status, CreditCardStatement.Status.CLOSED)
        self.assertEqual(self.open_amounts(), {"11/2026": 40})

    def test_installment_keeps_amount_and_date(self):
        self.buy(installments="3")
        tx = Transaction.objects.order_by("competence_date")[1]
        page = self.client.get(self.url(tx))
        self.assertContains(page, "só para esta parcela")
        self.assertEqual(
            set(page.context["form"].fields), {"category_id", "description", "own_need"}
        )
        self.edit(tx, category_id=self.food.id, amount="1,00")
        tx.refresh_from_db()
        self.assertEqual(tx.total_amount, 100)
        self.assertEqual(tx.splits.get().category_id, self.food.id)

    def test_paid_purchase_changes_only_the_description(self):
        self.buy()
        tx = Transaction.objects.get()
        # Página aberta antes do pagamento: o formulário antigo é recusado.
        self.pay(tx.statement)
        res = self.client.post(
            self.url(tx), {"version": "1", "amount": "1,00", "description": "x"}
        )
        self.assertContains(res, "mudou depois que você abriu")
        self.assertContains(res, "fatura paga")
        self.edit(tx, description="TV")
        payment = Transaction.objects.get(type="TRANSFER")
        self.edit(payment, description="Fatura de dezembro")
        tx.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual((tx.description, tx.total_amount), ("TV", 300))
        self.assertEqual(payment.description, "Fatura de dezembro")

    def test_removed_card_configuration_is_reported(self):
        self.buy()
        CreditCardConfig.objects.all().delete()
        res = self.edit(Transaction.objects.get(), competence_date="2026-12-20")
        self.assertContains(res, "não é um cartão de crédito configurado")
        self.assertFalse(TransactionChange.objects.exists())


class HistoryTests(EditTestCase):
    def test_changes_are_listed_without_storing_names(self):
        tx = self.spend()
        self.assertContains(self.client.get(self.url(tx)), "Nenhuma alteração")
        self.assertContains(self.edit(tx), "Nada foi alterado")
        self.assertFalse(TransactionChange.objects.exists())

        self.edit(
            tx,
            amount="90,00",
            description="<b>Feira</b>",
            category_id=str(self.food.id),
            competence_date="2026-11-06",
        )
        page = self.client.get(self.url(tx))
        for text in (
            "R$ 100,00 → R$ 90,00",
            "Mercado → &lt;b&gt;Feira&lt;/b&gt;",
            "C → Comida",
            "05/11/2026 → 06/11/2026",
            "· dona",
        ):
            self.assertContains(page, text)
        change = TransactionChange.objects.get()
        self.assertEqual(change.member_id, self.member.id)
        self.assertNotIn("dona", str(change.items))

        other = self.add_member(self.family, "outra", FamilyMember.Role.ADMIN)
        anonymize_user(user_id=self.user.id)
        self.client.force_login(other)
        page = self.client.get(self.url(tx))
        self.assertContains(page, "Membro Anonimizado")
        self.assertNotContains(page, "· dona")

    def test_editing_an_imported_row_does_not_duplicate_it(self):
        def load():
            return import_csv_statement(
                family_id=self.family.id,
                account_id=self.checking.id,
                created_by_member_id=self.member.id,
                fallback_category_id=self.category.id,
                filename="extrato.csv",
                csv_content="date,description,amount\n2026-11-05,PIX 123,-30.00",
            )

        self.assertEqual(load().rows_count, 1)
        self.edit(
            Transaction.objects.get(),
            description="Almoço",
            amount="31,00",
            competence_date="2026-11-04",
            account_id=str(self.savings.id),
        )
        self.assertEqual((load().rows_count, load().skipped_count), (0, 1))
        self.assertEqual(Transaction.objects.get().description, "Almoço")
        self.assertContains(self.client.get(ACCOUNTS), "R$ 469,00")
