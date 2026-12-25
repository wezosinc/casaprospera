import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from apps.daily.links import list_family_entries
from apps.daily.models import DailyEntry, DailyInvestment, DailyItem
from apps.daily.services import sum_entries
from apps.governance.models import FamilyMember
from apps.wealth.history import get_net_worth_history
from apps.wealth.models import Asset
from apps.wealth.services import get_net_worth_summary

from .tests_pillars import TODAY, PillarTestCase

DAILY = "/app/sonhos/zona-de-combate/"
LINE = "/app/sonhos/linha-da-vida/"
D = Decimal


class DailyTestCase(PillarTestCase):
    def setUp(self):
        super().setUp()
        self.partner = self.add_member(self.family, "par", FamilyMember.Role.MEMBER)
        self.base = {"family_id": str(self.family.id)}

    def post_item(self, url=DAILY, action="create_item", **extra):
        data = {
            "action": action,
            "family_id": str(self.family.id),
            "token": str(uuid.uuid4()),
            "name": "Luminária",
            "price": "600,00",
            "investment": "Bitcoin",
            "scope": "person",
            "icon": "sacola",
            "color": "BLUE",
        }
        return self.client.post(url, {**data, **extra})

    def item(self, **extra):
        self.post_item(**extra)
        return DailyItem.objects.latest("created_at")

    def enter(self, item, kind, amount, day=TODAY, action="add_entry", **extra):
        data = {
            "action": action,
            "family_id": str(self.family.id),
            "token": str(uuid.uuid4()),
            "kind": kind,
            "amount": str(amount).replace(".", ","),
            "date": day.isoformat(),
        }
        return self.client.post(f"{DAILY}{item.id}/", {**data, **extra}, follow=True)

    def view(self, item):
        return self.client.get(f"{DAILY}{item.id}/").context["view"]

    def buy(self, item, used, day=TODAY, **extra):
        data = {"action": "buy_item", "family_id": str(self.family.id), "day": day.isoformat()}
        return self.client.post(
            f"{DAILY}{item.id}/comprar/", {**data, "used": used, **extra}, follow=True
        )

    def net_worth(self):
        return get_net_worth_summary(family_id=self.family.id).net_worth


class ItemTests(DailyTestCase):
    def test_new_item_is_private_and_repeated_submission_creates_one(self):
        token = str(uuid.uuid4())
        self.assertRedirects(self.post_item(token=token), DAILY)
        self.post_item(token=token)
        item = DailyItem.objects.get()
        self.assertEqual((item.owner, item.family_id), (self.user, None))
        self.assertEqual(item.investments.get().name, "Bitcoin")
        page = self.client.get(DAILY)
        self.assertContains(page, "Luminária")
        self.assertContains(page, "600,00")

    def test_errors_keep_what_was_typed(self):
        page = self.post_item(price="0")
        self.assertContains(page, 'value="Luminária"')
        self.assertFalse(DailyItem.objects.exists())

    def test_token_of_another_person_does_not_overwrite(self):
        item = self.item()
        self.client.force_login(self.partner)
        self.assertContains(self.post_item(token=str(item.id), name="Outro"), "já foi feito")
        item.refresh_from_db()
        self.assertEqual((item.name, DailyItem.objects.count()), ("Luminária", 1))

    def test_private_item_is_invisible_everywhere(self):
        item = self.item()
        self.enter(item, "APPLIED", 100)
        entry = DailyEntry.objects.get()
        investment = item.investments.get()
        base = f"{DAILY}{item.id}/"
        urls = [
            base, f"{base}editar/", f"{base}comprar/", f"{base}excluir/",
            f"{base}investimentos/novo/", f"{base}investimentos/{investment.id}/",
            f"{base}investimentos/{investment.id}/excluir/",
            f"{base}lancamentos/{entry.id}/", f"{base}lancamentos/{entry.id}/excluir/",
        ]  # fmt: skip
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.force_login(self.partner)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 404, url)
            self.assertEqual(self.client.post(url).status_code, 404, url)
        for url in (DAILY, LINE, "/app/", "/app/planejamento/investir/"):
            self.assertNotContains(self.client.get(url), "Luminária")
        self.client.logout()
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 302)

    def test_viewer_sees_family_items_and_keeps_own(self):
        item = self.item(scope="family")
        self.enter(item, "APPLIED", 100)
        entry = DailyEntry.objects.get()
        self.view_as_viewer()
        page = self.client.get(f"{DAILY}{item.id}/")
        self.assertContains(page, "Coloquei")
        self.assertNotContains(page, "/excluir/")
        for path in ("editar/", "comprar/", "excluir/", f"lancamentos/{entry.id}/excluir/"):
            self.assertEqual(self.client.post(f"{DAILY}{item.id}/{path}").status_code, 403)
        self.assertEqual(self.enter(item, "GAIN", 1).status_code, 403)
        self.assertContains(self.post_item(name="Meu", scope="family"), "Escolha uma das opções")
        own = self.item(name="Meu")
        self.enter(own, "APPLIED", 5)
        self.assertEqual(self.view(own).value, 5)

    def test_only_who_created_hides_it_again(self):
        item = self.item(scope="family")
        edit = f"{DAILY}{item.id}/editar/"
        self.client.force_login(self.partner)
        self.post_item(edit, "edit_item", scope="person")
        item.refresh_from_db()
        self.assertFalse(item.is_private)
        self.post_item(edit, "edit_item", scope="family", name="Luminária nova")
        self.client.force_login(self.user)
        self.post_item(edit, "edit_item", scope="person")
        item.refresh_from_db()
        self.assertEqual(item.owner, self.user)

    def test_leaving_the_family(self):
        private, shared = self.item(name="Só meu"), self.item(name="Coletiva", scope="family")
        self.client.get(DAILY)  # os avisos de que foram criados
        FamilyMember.objects.filter(user=self.user, family=self.family).delete()
        FamilyMember.objects.create(
            family=self.other, user=self.user, display_name="Eu", role=FamilyMember.Role.ADMIN
        )
        page = self.client.get(DAILY)
        self.assertContains(page, private.name)
        self.assertNotContains(page, shared.name)
        self.client.force_login(self.partner)
        self.assertContains(self.client.get(DAILY), shared.name)


class EntryTests(DailyTestCase):
    def test_totals_months_and_percent(self):
        item = self.item()
        for kind, amount, day in (
            ("APPLIED", "200", date(2026, 10, 1)),
            ("GAIN", "34.50", date(2026, 10, 20)),
            ("LOSS", "58.20", date(2026, 11, 5)),
            ("FEE", "1.30", date(2026, 11, 5)),
            ("APPLIED", "100", date(2026, 11, 20)),
            ("WITHDRAWN", "50", date(2026, 12, 1)),
            ("GAIN", "10", date(2026, 12, 10)),
        ):
            self.assertContains(self.enter(item, kind, amount, day), "Lançado.")
        view = self.view(item)
        self.assertEqual((view.value, view.missing), (D("235.00"), D("365.00")))
        self.assertEqual((view.totals.result, view.percent), (D("-15.00"), 39))
        # 70 dias: 200 inteiros, 100 por 20 deles, menos 50 por 9.
        average = 200 + 100 * D(20) / 70 - 50 * D(9) / 70
        self.assertEqual(view.totals.percent, round(D("-15") * 100 / average, 2))
        months = self.client.get(f"{DAILY}{item.id}/").context["months"]
        self.assertEqual(
            [(m.month.month, m.result, m.value) for m in months],
            [(12, 10, 235), (11, D("-59.50"), 275), (10, D("34.50"), D("234.50"))],
        )

    def test_cannot_take_more_than_there_is_but_can_lose_all(self):
        item = self.item()
        self.enter(item, "APPLIED", 100)
        for kind in ("WITHDRAWN", "LOSS", "FEE"):
            self.assertContains(self.enter(item, kind, "100.01"), "havia R$\xa0100,00")
        self.assertContains(self.enter(item, "WITHDRAWN", 1, date(2026, 12, 1)), "havia R$")
        self.enter(item, "LOSS", 100)
        self.assertEqual((self.view(item).value, self.view(item).missing), (0, 600))
        self.assertEqual(DailyEntry.objects.count(), 2)

    def test_dates_zero_and_repeated_submission(self):
        item = self.item()
        self.assertContains(self.enter(item, "APPLIED", 1, date(2026, 12, 21)), "data até hoje")
        self.assertContains(self.enter(item, "APPLIED", 1, date(202, 1, 1)), "ano da data")
        self.assertContains(self.enter(item, "APPLIED", 0), "maior que zero")
        self.assertFalse(DailyEntry.objects.exists())
        token = str(uuid.uuid4())
        self.enter(item, "APPLIED", 10, token=token)
        self.assertContains(self.enter(item, "APPLIED", 10, token=token), "já estava registrado")
        self.assertEqual(DailyEntry.objects.count(), 1)

    def test_edit_and_delete_keep_the_history_possible(self):
        item = self.item()
        self.enter(item, "APPLIED", 100, date(2026, 12, 1))
        self.enter(item, "WITHDRAWN", 80, date(2026, 12, 2))
        entry = DailyEntry.objects.get(kind="APPLIED")
        url = f"{DAILY}{item.id}/lancamentos/{entry.id}/"
        data = {**self.base, "action": "edit_entry", "kind": "APPLIED", "date": "2026-12-01"}
        self.assertContains(self.client.post(url, {**data, "amount": "79,99"}), "havia R$")
        page = self.client.post(f"{url}excluir/", self.base, follow=True)
        self.assertContains(page, "havia R$")
        self.client.post(url, {**data, "amount": "90,00"})
        self.assertEqual(self.view(item).value, 10)
        other = self.item(name="Outro")
        self.assertEqual(
            self.client.get(f"{DAILY}{other.id}/lancamentos/{entry.id}/").status_code, 404
        )

    def test_new_total_shows_the_difference_before_saving(self):
        item = self.item()
        self.enter(item, "APPLIED", 100)
        token = str(uuid.uuid4())
        page = self.enter(item, "VALUE", "88.10", token=token)
        self.assertContains(page, "Perda de")
        self.assertContains(page, "11,90")
        self.assertEqual(DailyEntry.objects.count(), 1)
        self.enter(item, "GAIN", 5)
        confirm = {"action": "confirm_value", "token": token}
        page = self.enter(item, "VALUE", "88.10", expected="-11.90", **confirm)
        self.assertContains(page, "16,90")
        self.assertEqual(DailyEntry.objects.count(), 2)
        for _ in range(2):
            self.enter(item, "VALUE", "88.10", expected="-16.90", **confirm)
        entry = DailyEntry.objects.get(kind="LOSS")
        self.assertEqual((entry.amount, entry.new_value), (D("16.90"), D("88.10")))
        self.assertEqual(self.view(item).value, D("88.10"))
        self.assertContains(self.enter(item, "VALUE", "88.10"), "Nada foi lançado")
        self.enter(item, "VALUE", "0", action="confirm_value", expected="-88.10")
        self.assertEqual(self.view(item).value, 0)

    def test_more_than_one_investment(self):
        item = self.item()
        self.client.post(
            f"{DAILY}{item.id}/investimentos/novo/",
            {**self.base, "action": "save_investment", "name": "Fundo", "place": "Banco"},
        )
        self.assertContains(self.enter(item, "APPLIED", 10), "Em qual investimento")
        first, second = item.investments.all()
        self.enter(item, "APPLIED", 10, investment_id=first.id)
        self.enter(item, "APPLIED", 20, investment_id=second.id)
        self.assertEqual([v.value for v in self.view(item).investments], [10, 20])
        self.assertContains(self.enter(item, "LOSS", 15, investment_id=first.id), "havia R$")
        foreign = self.item(name="Outro").investments.get()
        self.enter(item, "APPLIED", 10, investment_id=foreign.id)
        self.assertFalse(foreign.entries.exists())
        self.client.post(f"{DAILY}{item.id}/investimentos/{second.id}/excluir/", self.base)
        self.assertEqual(self.view(item).value, 10)


class PurchaseTests(DailyTestCase):
    def test_buy_before_and_what_is_left(self):
        item = self.item()
        self.enter(item, "APPLIED", 700, date(2026, 12, 1))
        self.assertContains(self.client.get(DAILY), "Já dá para comprar")
        self.assertContains(self.buy(item, "700,01"), "havia R$\xa0700,00 para usar")
        self.assertContains(self.buy(item, "600,00", date(2026, 11, 1)), "havia R$\xa00,00")
        item.refresh_from_db()
        self.assertIsNone(item.bought_on)
        self.assertContains(self.buy(item, "600,00"), "sobraram R$\xa0100,00")
        self.buy(item, "50,00")
        self.assertEqual(self.view(item).value, 100)
        self.assertContains(self.client.get(LINE), "Comprado: Luminária")
        entry = DailyEntry.objects.get(is_purchase=True)
        url = f"{DAILY}{item.id}/lancamentos/{entry.id}/excluir/"
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.partner)
        self.assertNotContains(self.client.get(LINE), "Luminária")
        self.client.force_login(self.user)
        self.client.post(f"{DAILY}{item.id}/", {**self.base, "action": "undo_purchase"})
        self.assertEqual(self.view(item).value, 700)
        self.assertNotContains(self.client.get(LINE), "Comprado: Luminária")

    def test_optional_expense_of_the_family_only(self):
        item, tx = self.item(), self.spend(date(2026, 12, 19), 600)
        before = type(tx).objects.count()
        self.assertContains(
            self.buy(item, "0", transaction_id=str(uuid.uuid4())), "não encontrada"
        )
        self.assertContains(self.buy(item, "0", transaction_id=str(tx.id)), "Despesa: Gasto")
        self.assertEqual(type(tx).objects.count(), before)


class NetWorthTests(DailyTestCase):
    def test_private_stays_out_and_family_counts_once(self):
        start = self.net_worth()
        item = self.item()
        self.enter(item, "APPLIED", 100, date(2026, 11, 10))
        self.enter(item, "LOSS", 20)
        self.assertEqual(self.net_worth(), start)
        self.assertEqual(list_family_entries(self.family.id, []), [])
        edit = f"{DAILY}{item.id}/editar/"
        self.post_item(edit, "edit_item", scope="family")
        self.assertEqual(self.net_worth(), start + 80)
        november, december = get_net_worth_history(self.family.id, TODAY)[-2:]
        self.assertEqual((november.owned, december.owned), (100, start + 80))
        investment = item.investments.get()
        investment.account_id = self.checking.id
        investment.save()
        self.assertEqual(self.net_worth(), start)
        investment.account_id = None
        investment.save()
        self.post_item(edit, "edit_item", scope="person")
        self.assertEqual(self.net_worth(), start)

    def test_linked_family_investment(self):
        asset = Asset.objects.create(
            family_id=self.family.id, name="Tesouro", type="INVESTMENT", current_value=250
        )
        other = Asset.objects.create(
            family_id=self.other.id, name="Alheio", type="INVESTMENT", current_value=999
        )
        # Cadastrado antes do "hoje" dos testes.
        Asset.objects.update(updated_at=datetime(2026, 12, 1, 12, tzinfo=UTC))
        worth = self.net_worth()
        item = self.item(scope="family")
        first = item.investments.get()
        url = f"{DAILY}{item.id}/investimentos/"
        data = {**self.base, "action": "save_investment", "name": "Reserva"}
        page = self.client.post(f"{url}novo/", {**data, "asset_id": str(other.id)})
        self.assertContains(page, "não encontrada nesta família")
        self.assertNotContains(page, "Alheio")
        self.client.post(f"{url}novo/", {**data, "asset_id": str(asset.id)})
        page = self.client.post(f"{url}novo/", {**data, "asset_id": str(asset.id)})
        self.assertContains(page, "já está neste item")
        self.assertEqual((self.view(item).value, self.net_worth()), (250, worth))
        self.enter(item, "APPLIED", 10)
        page = self.client.post(f"{url}{first.id}/", {**data, "asset_id": str(asset.id)})
        self.assertContains(page, "já tem lançamentos aqui")
        self.assertContains(self.buy(item, "300,00"), "havia R$\xa0260,00 para usar")
        self.buy(item, "200,00")
        # O investimento da família não muda por causa da compra.
        self.assertEqual(self.view(item).value, 250)
        FamilyMember.objects.filter(user=self.user).update(family=self.other)
        DailyItem.objects.update(family_id=None, owner=self.user)
        self.assertEqual(self.view(item).value, 0)

    def test_exact_cents(self):
        investment = DailyInvestment.objects.create(
            item=DailyItem.objects.create(owner=self.user, name="x", price=1), name="x"
        )
        for _ in range(30):
            DailyEntry.objects.create(
                investment=investment, date=TODAY, kind="APPLIED", amount="0.10"
            )
        self.assertEqual(sum_entries(investment.entries.all()).value, D("3.00"))
