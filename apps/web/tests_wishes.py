import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from importlib import import_module
from unittest import skipUnless

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TransactionTestCase
from django.urls import NoReverseMatch, reverse

from apps.governance.models import FamilyMember
from apps.planning.models import Wish, WishEntry, WishPath
from apps.planning.paths import compare_path, get_simple_monthly
from apps.wealth.services import get_net_worth_summary

from .tests_pillars import PLANNING, TODAY, WISHES, PillarTestCase

D = Decimal


def _has_daily_board() -> bool:
    try:
        return bool(reverse("web:app_daily"))
    except NoReverseMatch:
        return False


class PathTests(SimpleTestCase):
    """As contas, refeitas mês a mês por outro caminho."""

    def path(self, rate="1", low="0.4", loss="20"):
        return WishPath(name="x", rate=D(rate), low_rate=D(low), loss_percent=D(loss))

    def deposit(self, amount, rate, months):
        total = D(0)
        for _ in range(months):
            total += total * rate / 100
            total += amount
        return total

    def test_reference_case(self):
        view = compare_path(self.path(), D(600), 6)
        self.assertEqual(get_simple_monthly(D(600), 6), 100)
        self.assertEqual((view.monthly, view.capital), (D("97.53"), D("9752.91")))
        expected, low, loss = view.saving_outcomes
        self.assertEqual((expected.value, expected.missing), (600, 0))
        self.assertEqual((loss.value, loss.missing), (480, 120))
        total = self.deposit(D("97.53"), D("0.4"), 6).quantize(D("0.01"), "ROUND_DOWN")
        self.assertEqual((low.value, low.missing), (total, 600 - total))

    def test_one_cent_less_would_not_be_enough(self):
        for target, rate, months in ((600, "1", 6), (189, "0.37", 11), (4321, "2.5", 48)):
            view = compare_path(self.path(rate, "0"), D(target), months)
            self.assertGreaterEqual(self.deposit(view.monthly, D(rate), months), target)
            self.assertLess(self.deposit(view.monthly - D("0.01"), D(rate), months), target)
            capital = view.capital
            for _ in range(months):
                capital += capital * D(rate) / 100
            self.assertGreaterEqual(capital - view.capital, target)
            self.assertAlmostEqual(capital - view.capital, target, 1)

    def test_only_the_return_pays(self):
        expected, low, loss = compare_path(self.path(low="0"), D(600), 6).capital_outcomes
        self.assertEqual((expected.missing, expected.capital), (0, D("9752.91")))
        self.assertEqual((low.value, low.missing), (0, 600))
        self.assertEqual((loss.missing, loss.capital), (600, D("7802.32")))


class WishTestCase(PillarTestCase):
    def setUp(self):
        super().setUp()
        self.partner = self.add_member(self.family, "par", FamilyMember.Role.MEMBER)
        self.base = {"family_id": str(self.family.id)}

    def post(self, path, action, **data):
        token = {"token": str(uuid.uuid4())}
        return self.client.post(
            f"{WISHES}{path}", {**self.base, **token, "action": action, **data}, follow=True
        )

    def wish_data(self, **extra):
        data = {"name": "Luminária", "price": "600,00", "scope": "person", "color": "BLUE"}
        return {**data, **extra}

    def wish(self, **extra):
        self.post("", "add_wish", **self.wish_data(**extra))
        return Wish.objects.latest("created_at")

    def enter(self, wish, kind, amount, day=TODAY, **extra):
        data = {"kind": kind, "amount": amount, "date": day.isoformat(), **extra}
        return self.post(f"{wish.id}/", "add_entry", **data)

    def view(self, wish):
        return self.client.get(f"{WISHES}{wish.id}/").context["view"]


class PiggyBankTests(WishTestCase):
    def test_saved_missing_and_monthly(self):
        worth = get_net_worth_summary(family_id=self.family.id)
        wish = self.wish(months="6", scope="family")
        self.assertEqual((wish.wanted_on, self.view(wish).monthly), (date(2027, 6, 20), 100))
        self.enter(wish, "IN", "100,01", date(2026, 12, 1))
        page = self.enter(wish, "OUT", "20,00")
        view = page.context["view"]
        self.assertEqual((view.saved, view.missing, view.percent), (D("80.01"), D("519.99"), 13))
        self.assertEqual(view.monthly, D("86.67"))
        self.assertContains(page, "(13%)")
        self.assertContains(self.enter(wish, "OUT", "80,02"), "havia R$\xa080,01 no cofrinho")
        self.assertContains(self.enter(wish, "OUT", "1,00", date(2026, 11, 1)), "havia R$")
        self.assertContains(self.enter(wish, "IN", "1,00", date(2026, 12, 21)), "data até hoje")
        self.assertEqual(WishEntry.objects.count(), 2)
        self.assertEqual(get_net_worth_summary(family_id=self.family.id), worth)
        self.enter(wish, "IN", "600,00")
        self.assertContains(self.client.get(WISHES), "Já dá para comprar")

    def test_edit_and_delete_entries(self):
        wish = self.wish()
        self.enter(wish, "IN", "50,00", date(2026, 12, 1))
        self.enter(wish, "OUT", "30,00")
        entry = WishEntry.objects.get(kind="IN")
        url = f"{wish.id}/registros/{entry.id}/"
        data = {"kind": "IN", "date": "2026-12-01"}
        self.assertContains(self.post(url, "edit_entry", amount="29,99", **data), "havia R$")
        self.assertContains(self.post(f"{url}excluir/", ""), "havia R$")
        self.post(url, "edit_entry", amount="40,00", **data)
        self.assertEqual(self.view(wish).saved, 10)
        other = self.wish(name="Outro")
        page = self.client.get(f"{WISHES}{other.id}/registros/{entry.id}/")
        self.assertEqual(page.status_code, 404)

    def test_link_to_a_transaction_of_the_family(self):
        tx, wish = self.spend(date(2026, 12, 2), 30), self.wish()
        page = self.enter(wish, "IN", "30,00", transaction_id=str(uuid.uuid4()))
        self.assertContains(page, "Escolha de novo")
        page = self.enter(wish, "IN", "30,00", transaction_id=str(tx.id))
        self.assertContains(page, "Lançamento: Gasto")
        page = self.enter(wish, "IN", "30,00", transaction_id=str(tx.id))
        self.assertContains(page, "já está neste cofrinho")
        self.assertEqual(type(tx).objects.count(), 1)

    def test_repeated_submissions_and_foreign_token(self):
        token = str(uuid.uuid4())
        for _ in range(2):
            wish = self.wish(token=token)
            self.enter(wish, "IN", "10,00", token=token)
        self.assertEqual((Wish.objects.count(), WishEntry.objects.count()), (1, 1))
        self.client.force_login(self.partner)
        page = self.post("", "add_wish", **self.wish_data(token=token, name="Outro"))
        self.assertContains(page, "já foi feito")
        self.assertEqual(Wish.objects.get().name, "Luminária")

    def test_date_or_months(self):
        page = self.post("", "add_wish", **self.wish_data(months="3", wanted_on="2027-01-01"))
        self.assertContains(page, "não os dois")
        wish = self.wish(wanted_on="2027-01-01")
        data = self.wish_data(months="3", wanted_on="2027-01-01")
        self.post(f"{wish.id}/editar/", "edit_wish", **data)
        wish.refresh_from_db()
        self.assertEqual(wish.wanted_on, date(2027, 3, 20))

    def test_bought_without_expense_and_reopened(self):
        wish = self.wish()
        self.enter(wish, "IN", "10,00")
        for _ in range(2):
            self.post(f"{wish.id}/", "bought")
        self.assertContains(self.client.get(WISHES), "Comprado em 20/12/2026")
        self.post(f"{wish.id}/", "reopen")
        self.assertEqual(self.view(wish).saved, 10)
        self.assertTrue(Wish.objects.get().is_open)


class PrivacyTests(WishTestCase):
    def test_private_is_404_for_others(self):
        wish = self.wish(months="6")
        self.enter(wish, "IN", "10,00")
        self.post(
            f"{wish.id}/", "add_path", name="Caminho", rate="1", low_rate="0", loss_percent="5"
        )
        base = f"{WISHES}{wish.id}/"
        entry, path = WishEntry.objects.get(), WishPath.objects.get()
        urls = [
            base, f"{base}editar/", f"{base}excluir/", f"{base}registros/{entry.id}/",
            f"{base}registros/{entry.id}/excluir/", f"{base}caminhos/{path.id}/excluir/",
        ]  # fmt: skip
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertNotContains(
            self.client.get(f"/app/lancamentos/?novo=despesa&desejo={wish.id}"), "Luminária"
        )
        self.client.force_login(self.partner)
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 404, url)
            self.assertEqual(self.client.post(url).status_code, 404, url)
        for url in (WISHES, "/app/", "/app/sonhos/linha-da-vida/"):
            self.assertNotContains(self.client.get(url), "Luminária")

    def test_viewer(self):
        wish = self.wish(scope="family")
        self.view_as_viewer()
        page = self.client.get(f"{WISHES}{wish.id}/")
        self.assertContains(page, "Luminária")
        self.assertNotContains(page, "/excluir/")
        self.assertEqual(self.enter(wish, "IN", "1,00").status_code, 403)
        for path in ("editar/", "excluir/"):
            self.assertEqual(self.post(f"{wish.id}/{path}", "").status_code, 403)
        own = self.wish(name="Meu")
        self.enter(own, "IN", "5,00")
        self.assertEqual(self.view(own).saved, 5)

    def test_who_can_hide(self):
        old = Wish.objects.create(
            family_id=self.family.id, name="Antigo", price=10, wait_until=TODAY
        )
        data = self.wish_data(name="Antigo")
        self.assertContains(
            self.post(f"{old.id}/editar/", "edit_wish", **data), "Escolha uma das opções"
        )
        new = self.wish(scope="family")
        self.post(f"{new.id}/editar/", "edit_wish", **self.wish_data())
        new.refresh_from_db()
        self.assertEqual((new.owner, new.family_id), (self.user, None))


class ComparisonTests(WishTestCase):
    def test_closed_section_without_any_rate_filled_in(self):
        wish = self.wish(months="6")
        page = self.client.get(f"{WISHES}{wish.id}/")
        self.assertNotContains(page, 'class="c-paths" open')
        form = page.context["path_form"]
        for name in ("name", "rate", "low_rate", "loss_percent"):
            self.assertIsNone(form[name].value())
        data = {"name": "Meu caminho", "rate": "1", "low_rate": "0,4", "loss_percent": "20"}
        for name, wrong in (("rate", "0"), ("low_rate", "1"), ("loss_percent", "101")):
            self.post(f"{wish.id}/", "add_path", **{**data, name: wrong})
        self.assertFalse(WishPath.objects.exists())
        page = self.post(f"{wish.id}/", "add_path", **data)
        for text in ("97,53", "9.752,91", "480,00", "120,00", 'class="c-paths" open'):
            self.assertContains(page, text)
        self.assertEqual(
            "quadro do dia a dia" in page.content.decode(), _has_daily_board()
        )

    def test_uses_only_what_is_missing_and_needs_a_date(self):
        wish = self.wish()
        self.assertContains(self.client.get(f"{WISHES}{wish.id}/"), "escolha uma data")
        wish = self.wish(months="4")
        self.enter(wish, "IN", "200,00")
        page = self.client.get(f"{WISHES}{wish.id}/")
        self.assertEqual(page.context["comparison"]["simple"], 100)

    @skipUnless(_has_daily_board(), "O quadro do dia a dia não está nesta versão.")
    def test_copy_to_the_daily_board_once(self):
        items = import_module("apps.daily.models").DailyItem.objects
        wish = self.wish(months="6")
        self.post(
            f"{wish.id}/", "add_path", name="Caminho", rate="1", low_rate="0", loss_percent="5"
        )
        page = self.client.get(f"{WISHES}{wish.id}/").content.decode()
        form = page[page.index('value="create_item"') :].split("</form>")[0]
        data = {**self.base, "action": "create_item"}
        for name in ("token", "name", "price", "investment", "scope", "icon", "color"):
            data[name] = form.split(f'name="{name}" value="')[1].split('"')[0]
        for _ in range(2):
            self.client.post(reverse("web:app_daily"), data)
        item = items.get()
        self.assertEqual((item.name, item.price, item.owner), ("Luminária", 600, self.user))
        self.assertEqual(item.investments.get().name, "Caminho")
        self.assertFalse(item.investments.get().entries.exists())
        items.all().delete()
        self.assertTrue(Wish.objects.filter(id=wish.id).exists())


class OldAddressTests(WishTestCase):
    def test_redirects(self):
        old = f"{PLANNING}quero-comprar/"
        wish = self.wish()
        self.assertRedirects(self.client.get(old), WISHES)
        self.assertRedirects(self.client.get(f"{old}{wish.id}/"), f"{WISHES}{wish.id}/")


class MigrationTests(TransactionTestCase):
    def test_old_items_keep_everything(self):
        before, after = [("planning", "0003_wish")], [("planning", "0004_cofrinhos")]
        executor = MigrationExecutor(connection)
        executor.migrate(before)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(after))
        values = {
            "family_id": uuid.uuid4(),
            "name": "Fone",
            "price": D("199.90"),
            "category_id": uuid.uuid4(),
            "wait_until": date(2027, 1, 3),
            "status": "BOUGHT",
            "decided_on": date(2026, 12, 24),
        }
        old = executor.loader.project_state(before).apps.get_model("planning", "Wish")
        created = old.objects.create(**values)
        day = datetime(2026, 12, 1, 12, tzinfo=UTC)
        old.objects.update(created_at=day)
        MigrationExecutor(connection).migrate(after)
        wish = Wish.objects.get(id=created.id)
        self.assertEqual({name: getattr(wish, name) for name in values}, values)
        self.assertEqual((wish.created_at, wish.owner, wish.created_by), (day, None, None))
        self.assertFalse(wish.is_private)
