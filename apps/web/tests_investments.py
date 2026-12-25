import uuid
from datetime import date, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.accounts.models import Account
from apps.dreams.models import Dream
from apps.governance.models import FamilyMember
from apps.ledger.models import Transaction
from apps.ledger.services import (
    SplitInput,
    list_open_statements,
    pay_credit_card_statement,
    record_credit_card_installment_purchase,
    record_transfer,
)
from apps.wealth.debts import register_payment, save_debt
from apps.wealth.history import get_net_worth_history
from apps.wealth.investments import (
    create_asset,
    get_linked_total,
    get_portfolio,
    get_result,
    get_value_on,
    record_movement,
    record_value,
)
from apps.wealth.models import Asset, AssetMovement, AssetValue, Liability
from apps.wealth.services import get_net_worth_summary

from .tests_pillars import TODAY, PillarTestCase

INVEST = "/app/planejamento/investir/"
INVESTMENTS = f"{INVEST}investimentos/"
GOODS = f"{INVEST}bens/"
START = TODAY - timedelta(days=100)


class InvestTestCase(PillarTestCase):
    def invest(self, applied=None, value=None, on=START, value_on=None, **extra):
        data = {"family_id": self.family.id, "name": "Tesouro", "type": "INVESTMENT"}
        return create_asset(
            Asset(**{**data, **extra}),
            today=TODAY,
            applied=applied and Decimal(applied),
            applied_on=on,
            value=None if value is None else Decimal(value),
            value_on=value_on,
        )

    def ids(self, asset):
        return {"asset_id": asset.id, "family_id": asset.family_id, "today": TODAY}

    def move(self, asset, kind, amount, days, **extra):
        return record_movement(
            **self.ids(asset),
            movement_id=extra.pop("movement_id", None) or uuid.uuid4(),
            kind=kind,
            amount=amount and Decimal(amount),
            day=START + timedelta(days=days),
            **extra,
        )

    def value(self, asset, value, days=100):
        record_value(**self.ids(asset), day=START + timedelta(days=days), value=Decimal(value))
        return get_result(Asset.objects.get(id=asset.id))

    def net(self):
        return get_net_worth_summary(family_id=self.family.id).net_worth

    def post(self, url, action, **data):
        base = {
            "action": action,
            "family_id": str(self.family.id),
            "token": str(uuid.uuid4()),
        }
        return self.client.post(url, {**base, **data})


class ResultTests(InvestTestCase):
    def check(self, result, gain, percent):
        self.assertEqual(result.gain, Decimal(gain))
        self.assertEqual(result.percent, percent and Decimal(percent))

    def test_single_deposit(self):
        self.check(self.value(self.invest("1000"), "1080"), "80", "8.00")

    def test_deposit_is_not_gain(self):
        # 1000 por 100 dias e 1000 por 50: média de 1500; ganho de 150.
        asset = self.invest("1000")
        self.move(asset, "APPLIED", "1000", 50)
        self.check(self.value(asset, "2150"), "150", "10.00")

    def test_close_to_the_exact_rate(self):
        """Confere com a taxa que iguala os fluxos, achada por tentativa."""
        asset = self.invest("1000")
        self.move(asset, "APPLIED", "700", 30)
        self.move(asset, "REDEEMED", "400", 60)
        result = self.value(asset, "1372")
        low, high = 0.0, 1.0
        for _ in range(60):
            rate = (low + high) / 2
            total = 1000 * (1 + rate) + 700 * (1 + rate) ** 0.7 - 400 * (1 + rate) ** 0.4
            low, high = (rate, high) if total < 1372 else (low, rate)
        self.assertEqual(result.gain, 72)
        self.assertAlmostEqual(float(result.percent), rate * 100, delta=0.05)

    def test_redemption_and_income(self):
        # 1000 − 500 × 50% − 100 × 20% = 730; ganho de 520 + 500 + 100 − 1000.
        asset = self.invest("1000")
        self.move(asset, "REDEEMED", "500", 50)
        self.move(asset, "INCOME", "100", 80)
        self.check(self.value(asset, "520"), "120", "16.44")

    def test_loss(self):
        self.check(self.value(self.invest("1000"), "900"), "-100", "-10.00")

    def test_unknown_deposits_count_from_the_first_value(self):
        asset = self.invest(value="5000", value_on=START)
        self.assertIsNone(get_result(asset))
        result = self.value(asset, "5100")
        self.assertEqual((result.opening, result.applied), (5000, 0))
        self.check(result, "100", "2.00")

    def test_older_deposit_added_later(self):
        asset = self.invest(value="1100", value_on=TODAY)
        self.move(asset, "APPLIED", "1000", 0)
        self.check(get_result(Asset.objects.get(id=asset.id)), "100", "10.00")

    def test_no_result_without_a_later_value(self):
        self.assertIsNone(get_result(self.invest("1000")))
        self.assertIsNone(get_result(self.invest("1000", "1000", on=TODAY)))

    def test_no_percent_when_little_was_invested(self):
        asset = self.invest("1000")
        self.move(asset, "REDEEMED", "1050", 5)
        self.check(self.value(asset, "20"), "70", None)

    def test_movement_after_the_last_value_waits(self):
        asset = self.invest("1000")
        self.value(asset, "1100", 50)
        self.move(asset, "APPLIED", "300", 70)
        asset = Asset.objects.get(id=asset.id)
        self.check(get_result(asset), "100", "10.00")
        self.assertEqual(asset.current_value, 1400)

    def test_redeemed_everything(self):
        asset = self.invest("1000")
        self.move(asset, "REDEEMED", "1090", 100, closed=True)
        asset.refresh_from_db()
        self.assertEqual(asset.current_value, 0)
        self.check(get_result(Asset.objects.get(id=asset.id)), "90", "9.00")
        self.assertEqual(len(get_portfolio(self.family.id, TODAY).closed), 1)


class ValueTests(InvestTestCase):
    def test_movement_of_the_same_day_after_the_value(self):
        asset = self.invest("1000", "1000", on=TODAY)
        self.move(asset, "APPLIED", "500", 100)
        asset.refresh_from_db()
        self.assertEqual(asset.current_value, 1500)
        self.value(asset, "1501")
        asset.refresh_from_db()
        self.assertEqual((asset.current_value, asset.values.count()), (1501, 1))

    def test_value_on_each_day(self):
        asset = self.invest("1000")
        self.value(asset, "1100", 50)
        asset = Asset.objects.get(id=asset.id)
        found = [get_value_on(asset, START + timedelta(days=d)) for d in (-1, 0, 49, 50, 99)]
        self.assertEqual(found, [None, 1000, 1000, 1100, 1100])

    def test_asset_without_history_keeps_its_value(self):
        asset = Asset.objects.create(
            family_id=self.family.id, name="API", type="INVESTMENT", current_value=700
        )
        Asset.objects.filter(id=asset.id).update(updated_at="2026-11-10T12:00:00-03:00")
        record_value(**self.ids(asset), day=TODAY, value=Decimal(750))
        dates = list(asset.values.order_by("date").values_list("date", "value"))
        self.assertEqual(dates, [(date(2026, 11, 10), 700), (TODAY, 750)])

    def test_future_day_is_refused(self):
        with self.assertRaises(ValidationError):
            self.move(self.invest("10"), "APPLIED", "10", 101)


class NetWorthTests(InvestTestCase):
    def test_investment_inside_an_account_counts_once(self):
        before = self.net()
        self.invest("1000", account_id=self.checking.id)
        self.assertEqual(self.net(), before)
        self.invest("300")
        self.assertEqual(self.net(), before + 300)

    def test_closed_account_gives_the_value_back(self):
        savings = Account.objects.create(
            family_id=self.family.id, name="P", type="SAVINGS", initial_balance=1000
        )
        self.invest("1000", account_id=savings.id)
        before = self.net()
        Account.objects.filter(id=savings.id).update(is_active=False)
        self.assertEqual(self.net(), before)
        self.assertEqual(get_net_worth_history(self.family.id, TODAY)[-1].net, before)

    def test_goals_never_enter(self):
        before = self.net()
        self.goal(current_amount=900)
        self.assertEqual(self.net(), before)

    def test_history_month_by_month(self):
        """Contas, bem, dívida e compra parcelada, com os totais feitos à mão."""
        Account.objects.filter(family_id=self.family.id).update(
            created_at="2026-10-02T12:00:00-03:00"
        )
        base = sum(
            Account.objects.filter(family_id=self.family.id).values_list(
                "initial_balance", flat=True
            )
        )
        self.spend(date(2026, 10, 10), 100)
        self.spend(date(2026, 11, 10), 50)
        self.invest(value="2000", value_on=date(2026, 11, 5), type="VEHICLE")
        debt = save_debt(
            Liability(
                family_id=self.family.id, name="D", type="OTHER", outstanding_balance=800
            ),
            date(2026, 11, 20),
        )
        register_payment(
            payment_id=uuid.uuid4(), family_id=self.family.id, debt_id=debt.id,
            day=date(2026, 12, 5), today=TODAY, new_balance=Decimal(600),
        )  # fmt: skip
        history = get_net_worth_history(self.family.id, TODAY)
        self.assertEqual([item.month.month for item in history], [10, 11, 12])
        self.assertEqual(
            [item.net for item in history],
            [base - 100, base - 150 + 2000 - 800, base - 150 + 2000 - 600],
        )
        self.assertEqual([item.change for item in history], [None, 1150, 200])

    def test_card_purchase_is_owed_until_paid(self):
        card = Account.objects.filter(type="CREDIT_CARD", family_id=self.family.id).first()
        self.assertIsNotNone(card)
        Account.objects.filter(family_id=self.family.id).update(
            created_at="2026-09-01T12:00:00-03:00"
        )
        self.buy(date(2026, 10, 2), "300.00", 3)
        first = min(list_open_statements([card.id]), key=lambda item: item.due_date)
        pay_credit_card_statement(
            family_id=self.family.id, statement_id=first.id, payment_date=date(2026, 11, 20),
            from_account_id=self.checking.id,
            created_by_member_id=FamilyMember.objects.first().id,
        )  # fmt: skip
        history = {item.month.month: item for item in get_net_worth_history(self.family.id, TODAY)}
        self.assertEqual([history[m].owed for m in (9, 10, 11, 12)], [0, 300, 200, 200])
        self.assertEqual(history[9].net - 300, history[11].net)

    def buy(self, day, amount, installments):
        card = Account.objects.get(type="CREDIT_CARD", family_id=self.family.id)
        amount = Decimal(amount)
        record_credit_card_installment_purchase(
            family_id=self.family.id, card_account_id=card.id, description="C",
            total_amount=amount, total_installments=installments, purchase_date=day,
            created_by_member_id=FamilyMember.objects.first().id,
            splits=[SplitInput(self.category.id, amount)],
        )  # fmt: skip

    def test_transfer_between_accounts_changes_nothing(self):
        savings = Account.objects.create(family_id=self.family.id, name="P", type="SAVINGS")
        before = self.net()
        record_transfer(
            family_id=self.family.id, from_account_id=self.checking.id,
            to_account_id=savings.id, description="T", amount=Decimal(50),
            competence_date=TODAY, created_by_member_id=FamilyMember.objects.first().id,
        )  # fmt: skip
        self.assertEqual(self.net(), before)
        self.assertEqual(get_net_worth_history(self.family.id, TODAY)[-1].net, before)


class PageTests(InvestTestCase):
    def create(self, **extra):
        data = {"name": "CDB", "kind": "FIXED_INCOME", "applied_on": "2026-09-11"}
        return self.post(INVESTMENTS, "create_investment", **{**data, **extra})

    def test_create_once_without_creating_transactions(self):
        token = str(uuid.uuid4())
        for _ in range(2):
            page = self.create(token=token, applied="1.000,00", value="1.080,00")
            self.assertRedirects(page, INVESTMENTS)
        asset = Asset.objects.get()
        self.assertEqual(asset.current_value, 1080)
        self.assertEqual(Transaction.objects.count(), 0)
        page = self.client.get(INVESTMENTS)
        self.assertContains(page, "8,00%")
        self.assertContains(page, "Em breve")

    def test_required_information(self):
        self.assertContains(self.create(), "Informe quanto aplicou ou quanto vale hoje.")
        page = self.create(value="10,00", liquidity="DATE")
        self.assertContains(page, "Informe a data.")
        self.assertContains(self.create(value="10,00", applied_on="2027-01-01", applied="1,00"),
                            "Use uma data até hoje.")
        self.assertFalse(Asset.objects.exists())

    def test_token_of_another_family_never_overwrites(self):
        foreign = self.invest("10", family_id=self.other.id)
        self.assertContains(self.create(token=str(foreign.id), value="5,00"), "já foi feito")
        foreign.refresh_from_db()
        self.assertEqual((foreign.family_id, foreign.current_value), (self.other.id, 10))

    def test_purpose_is_one_and_only_from_the_family(self):
        goal = self.goal()
        shared = Dream.objects.create(
            family_id=self.family.id, title="S", area="HOME", target_year=2030
        )
        hidden = Dream.objects.create(
            owner=self.user, title="Só meu", area="HOME", target_year=2030
        )
        foreign = self.goal(family_id=self.other.id)
        self.assertNotContains(self.client.get(INVESTMENTS), "Só meu")
        for purpose in (f"dream:{hidden.id}", f"goal:{foreign.id}"):
            self.assertContains(self.create(value="5,00", purpose=purpose), "não encontrado")
        self.create(value="5,00", purpose=f"goal:{goal.id}")
        asset = Asset.objects.get()
        self.assertEqual((asset.goal_id, asset.dream_id), (goal.id, None))
        self.post(f"{INVEST}{asset.id}/editar/", "edit_asset", name="N", kind="FUNDS",
                  purpose=f"dream:{shared.id}")
        asset.refresh_from_db()
        self.assertEqual((asset.goal_id, asset.dream_id), (None, shared.id))
        self.assertEqual(get_linked_total(self.family.id, dream_id=shared.id), 5)
        self.assertContains(self.client.get(f"/app/sonhos/{shared.id}/"), "5,00</strong> em")

    def test_goal_amount_is_not_changed(self):
        goal = self.goal(current_amount=100)
        self.create(value="500,00", purpose=f"goal:{goal.id}")
        goal.refresh_from_db()
        self.assertEqual(goal.current_amount, 100)
        self.assertContains(self.client.get(INVESTMENTS), "já passam do valor guardado")

    def test_movement_from_an_existing_transaction(self):
        tx = self.spend(date(2026, 12, 1), 250)
        asset = self.invest("1000")
        url, token = f"{INVEST}{asset.id}/", str(uuid.uuid4())
        for _ in range(2):
            page = self.post(url, "record_movement", token=token, kind="APPLIED",
                             day="2026-12-01", transaction_id=str(tx.id))
            self.assertRedirects(page, url)
        movement = AssetMovement.objects.get(transaction_id=tx.id)
        self.assertEqual(movement.amount, 250)
        self.assertEqual(Transaction.objects.count(), 1)
        other = self.invest("10")
        page = self.post(f"{INVEST}{other.id}/", "record_movement", kind="APPLIED",
                         day="2026-12-01", transaction_id=str(tx.id))
        self.assertContains(page, "Lançamento não encontrado")

    def test_delete_records(self):
        asset = self.invest("1000")
        only = asset.movements.get()
        family = {"family_id": str(self.family.id)}
        self.client.post(f"{INVEST}{asset.id}/movimentos/{only.id}/excluir/", family)
        self.assertTrue(AssetMovement.objects.exists())
        self.value(asset, "1100")
        value = AssetValue.objects.get()
        self.assertRedirects(
            self.client.post(f"{INVEST}{asset.id}/valores/{value.id}/excluir/", family),
            f"{INVEST}{asset.id}/",
        )
        asset.refresh_from_db()
        self.assertEqual(asset.current_value, 1000)
        self.client.post(f"{INVEST}{asset.id}/excluir/", family)
        self.assertFalse(Asset.objects.exists())

    def test_goods(self):
        self.assertRedirects(
            self.post(GOODS, "create_good", name="Carro", type="VEHICLE", value="30.000,00",
                      value_on="2026-12-01"),
            GOODS,
        )
        asset = Asset.objects.get()
        url = f"{INVEST}{asset.id}/"
        self.assertNotContains(self.client.get(url), "Registrar movimento")
        self.post(url, "record_value", value="0,00", day="2026-12-20")
        self.assertContains(self.client.get(GOODS), "Vendido ou sem valor")

    def test_portfolio_division(self):
        self.invest("300", kind="TREASURY", liquidity="NOW")
        self.invest("100", kind="STOCKS", liquidity="DATE", available_from=date(2027, 1, 1))
        self.invest("100", kind="STOCKS", liquidity="DATE", available_from=TODAY)
        portfolio = get_portfolio(self.family.id, TODAY)
        self.assertEqual(
            [(s.label, s.value, s.percent) for s in portfolio.by_kind],
            [("Tesouro", 300, 60), ("Ações", 200, 40)],
        )
        self.assertEqual(
            [(s.label, s.value) for s in portfolio.by_liquidity],
            [("Dá para resgatar rápido", 400), ("Só a partir de uma data", 100)],
        )

    def test_other_family_is_404_and_viewer_only_sees(self):
        foreign, mine = self.invest("10", family_id=self.other.id), self.invest("10")
        for page in ("", "editar/", "excluir/"):
            self.assertEqual(
                self.client.get(f"{INVEST}{foreign.id}/{page}").status_code, 404
            )
        item = foreign.movements.get()
        url = f"{INVEST}{mine.id}/movimentos/{item.id}/excluir/"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.view_as_viewer()
        for url in (INVEST, INVESTMENTS, GOODS, f"{INVEST}{mine.id}/"):
            main = self.client.get(url).content.decode().split("<main")[1]
            self.assertNotIn('name="action"', main)
        self.assertEqual(self.create(value="5,00").status_code, 403)
        self.assertEqual(self.client.get(f"{INVEST}{mine.id}/editar/").status_code, 403)
        page = self.post(f"{INVEST}{mine.id}/", "record_value", value="1,00", day="2026-12-20")
        self.assertEqual(page.status_code, 403)
        self.assertEqual(self.client.get(reverse("web:app_dreams")).status_code, 200)
