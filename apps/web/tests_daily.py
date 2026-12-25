import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from apps.daily.forecast import split_total
from apps.daily.links import list_family_entries
from apps.daily.models import DailyEntry, DailyInstallment, DailyInvestment, DailyItem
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
        self.assertContains(self.buy(item, "600,00"), "Continuam investidos: <strong>R$\xa0100,00")
        self.buy(item, "50,00")
        self.assertEqual(self.view(item).value, 100)
        self.assertContains(self.client.get(LINE), "Comprado: Luminária")
        entry = DailyEntry.objects.get(is_purchase=True)
        url = f"{DAILY}{item.id}/lancamentos/{entry.id}/excluir/"
        self.assertEqual(self.client.post(url).status_code, 404)
        self.client.force_login(self.partner)
        self.assertNotContains(self.client.get(LINE), "Luminária")
        self.client.force_login(self.user)
        self.client.post(f"{DAILY}{item.id}/", {**self.base, "action": "reopen"})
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


class PlanTestCase(DailyTestCase):
    PLAN = {"planned_total": "600,00", "planned_count": "6", "planned_from": TODAY.isoformat()}

    def plan(self, **extra):
        return self.item(**{**self.PLAN, **extra})

    def mark(self, item, number, amount=100, **extra):
        row = item.installments.get(number=number)
        return self.enter(item, "APPLIED", amount, installment_id=str(row.id), **extra)

    def edit(self, item, **extra):
        return self.post_item(
            f"{DAILY}{item.id}/editar/", "edit_item", **{**self.PLAN, **extra}
        )


class PlanTests(PlanTestCase):
    def test_cents_go_to_the_last_one(self):
        self.assertEqual(split_total(D("100.00"), 3), [D("33.33"), D("33.33"), D("33.34")])
        self.assertEqual(split_total(D("0.03"), 3), [D("0.01")] * 3)
        for total, count in ((D("600"), 6), (D("1234.57"), 7), (D("0.50"), 120)):
            self.assertEqual(sum(split_total(total, count)), total)

    def test_plan_reads_as_a_sentence(self):
        other = self.item(name="Cafeteira")
        item = self.plan(expected_return="5", next_item=str(other.id))
        page = self.client.get(f"{DAILY}{item.id}/")
        for text in ("R$\xa0600,00", "<strong>6</strong> aportes", "no total", "Cafeteira", "M6"):
            self.assertContains(page, text)
        rows = item.installments.all()
        self.assertEqual({row.amount for row in rows}, {D("100")})
        self.assertEqual((rows[0].date, len({r.date.month for r in rows})), (TODAY, 6))
        self.assertFalse(DailyEntry.objects.exists())

    def test_item_without_plan_looks_as_before(self):
        item = self.item()
        self.assertIsNone(self.view(item).plan)
        page = self.client.get(f"{DAILY}{item.id}/")
        self.assertNotContains(page, 'id="aportes"')
        self.assertNotContains(page, "Se coloquei, qual aporte")

    def test_expected_return_in_total_and_by_month(self):
        self.assertEqual(self.view(self.plan(expected_return="5")).plan.expected_gain, D("30"))
        item = self.plan(expected_return="5", return_period="MONTH")
        self.assertEqual(self.view(item).plan.expected_gain, D("114.20"))

    def test_return_too_big_does_not_break_the_page(self):
        item = self.plan(planned_count="120", expected_return="999,99", return_period="MONTH")
        self.assertEqual(self.client.get(f"{DAILY}{item.id}/").status_code, 200)
        self.assertIsNone(self.view(item).plan.expected_gain)

    def test_plan_errors(self):
        for extra, text in (
            ({"planned_count": ""}, "Em quantos aportes, ou"),
            ({"planned_total": ""}, "Informe o total."),
            ({"planned_total": "0,05"}, "menos de um centavo"),
            ({"planned_count": "121"}, "de 1 a 120"),
            ({"planned_from": "9999-12-01"}, "Confira o ano"),
            ({"planned_monthly": "90,00"}, "seriam 7. Deixe um dos dois em branco"),
            ({"planned_monthly": "1,00", "planned_count": ""}, "mais de 120 aportes"),
            ({"pays_with": "RESULT_MORE", "expected_return": "5"}, "informe o retorno ao mês"),
            ({"next_item": "outro"}, "Escreva o destino"),
        ):
            self.assertContains(self.post_item(**{**self.PLAN, **extra}), text)
        self.assertFalse(DailyItem.objects.exists())

    def test_marking_opens_the_form_filled_in_and_saves_only_on_submit(self):
        item = self.plan()
        page = self.client.get(f"{DAILY}{item.id}/?aporte=2")
        row = item.installments.get(number=2)
        self.assertContains(page, 'value="100,00"')
        self.assertContains(page, f'value="{row.id}" selected')
        self.assertFalse(DailyEntry.objects.exists())
        token = str(uuid.uuid4())
        self.mark(item, 2, 120, token=token)
        self.assertContains(self.mark(item, 2, 120, token=token), "já estava registrado")
        view = self.view(item)
        self.assertEqual(DailyEntry.objects.count(), 1)
        self.assertEqual((view.plan.done_count, view.plan.applied), (1, D("120")))
        self.assertEqual(view.plan.installments[1].status, "feito")
        # O mesmo aporte não é feito duas vezes; fora do plano continua podendo.
        self.mark(item, 2)
        self.enter(item, "APPLIED", 7)
        self.assertEqual(DailyEntry.objects.count(), 2)

    def test_deleting_the_entry_returns_it_to_do(self):
        item = self.plan()
        self.mark(item, 1)
        entry = DailyEntry.objects.get()
        self.client.post(
            f"{DAILY}{item.id}/lancamentos/{entry.id}/excluir/", {**self.base, "action": "delete"}
        )
        self.assertFalse(DailyEntry.objects.exists())
        self.assertEqual(self.view(item).plan.installments[0].status, "a fazer")

    def test_late_status(self):
        item = self.plan(planned_from="2020-01-10")
        self.assertEqual(self.view(item).plan.installments[0].status, "atrasado")

    def test_gain_never_counts_as_contribution(self):
        item = self.plan()
        self.enter(item, "APPLIED", 10)
        row = item.installments.first()
        self.enter(item, "GAIN", 5, installment_id=str(row.id))
        self.assertEqual(self.view(item).plan.done_count, 0)

    def test_changing_the_plan_keeps_what_was_done(self):
        item = self.plan()
        self.mark(item, 1, 150)
        self.edit(item, planned_total="500,00", planned_count="3")
        rows = [(r.number, r.amount) for r in item.installments.all()]
        self.assertEqual(rows, [(1, D("100")), (2, D("200")), (3, D("200"))])
        entry = DailyEntry.objects.get()
        self.assertEqual((entry.amount, entry.installment.number), (D("150"), 1))
        self.assertContains(self.edit(item, planned_total="50,00", planned_count="2"), "já feitos")
        self.edit(item, planned_total="", planned_count="", planned_from="")
        entry.refresh_from_db()
        self.assertEqual((entry.amount, entry.installment), (D("150"), None))

    def test_editing_one_updates_the_total_and_survives_a_rename(self):
        item = self.plan()
        row = item.installments.get(number=3)
        url = f"{DAILY}{item.id}/aportes/{row.id}/"
        data = {
            **self.base, "action": "edit_installment", "token": str(uuid.uuid4()),
            "date": "2027-05-20", "amount": "130,50",
        }  # fmt: skip
        self.client.post(url, data)
        row.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual((row.amount, item.planned_total), (D("130.50"), D("630.50")))
        self.edit(item, name="Outro nome", planned_total="630,50")
        self.assertTrue(DailyInstallment.objects.filter(id=row.id, amount="130.50").exists())
        self.mark(item, 3)
        self.assertContains(self.client.post(url, data), "já foi feito")
        self.client.force_login(self.partner)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_only_the_gain_pays(self):
        item = self.plan(pays_with="RESULT", price="50,00")
        self.mark(item, 1)
        self.assertEqual((self.view(item).percent, self.view(item).missing), (0, D("50")))
        self.enter(item, "GAIN", 20)
        self.assertEqual(self.view(item).missing, D("30"))


class ForecastTests(PlanTestCase):
    """O exemplo: espelho de 600, em 6 aportes de 100, a 5% ao mês."""

    MIRROR = {"expected_return": "5", "return_period": "MONTH"}

    def calculate(self, **extra):
        return self.view(self.plan(**{**self.MIRROR, **extra})).plan.calculation

    def test_month_by_month(self):
        months = self.calculate().chosen.forecast.months
        self.assertEqual(
            [month.after for month in months],
            [D(v) for v in ("100.00", "205.00", "315.25", "431.01", "552.56", "680.19")],
        )
        self.assertEqual(
            [month.end for month in months],
            [D(v) for v in ("105.00", "215.25", "331.01", "452.56", "580.19", "714.20")],
        )
        for month in months:
            self.assertEqual(month.after + month.gain, month.end)

    def test_three_ways(self):
        everything, stopping, going_on = (way.forecast for way in self.calculate().ways)
        self.assertEqual((everything.last.label, everything.at_start), ("M6", True))
        self.assertEqual((everything.stays, everything.missing_before), (D("80.19"), D("19.81")))
        self.assertEqual((stopping.last.number, stopping.at_start), (17, False))
        self.assertEqual((stopping.value, stopping.amount), (D("1221.53"), D("621.53")))
        self.assertEqual((stopping.applied, stopping.stays), (D("600"), D("621.53")))
        self.assertEqual(stopping.before, D("563.36"))
        self.assertEqual(stopping.months[11].end, D("957.10"))
        self.assertEqual(stopping.months[5].end - 600, D("114.20"))
        self.assertEqual((going_on.last.number, going_on.at_start), (14, False))
        self.assertEqual((going_on.applied, going_on.value), (D("1400"), D("2057.86")))
        self.assertEqual((going_on.amount, going_on.stays), (D("657.86"), D("1457.86")))
        self.assertEqual(going_on.before, D("559.86"))

    def test_page_answers_and_compares(self):
        item = self.plan(**self.MIRROR)
        page = self.client.get(f"{DAILY}{item.id}/")
        for text in ("no aporte M6, em", "sobram R$\xa080,19", "faltariam R$\xa019,81",
                     "Só guardando, sem retorno", "(17º mês)", "(14º mês)", "Valores previstos"):  # fmt: skip
            self.assertContains(page, text)
        self.assertContains(page, "Seguir este", 2)

    def test_exact_edges(self):
        # No centavo exato dá; um centavo a mais, já não naquele momento.
        self.assertEqual(self.calculate(price="680,19").chosen.forecast.at_start, True)
        later = self.calculate(price="680,20").chosen.forecast
        self.assertEqual((later.last.number, later.at_start), (6, False))
        one = {"planned_total": "100,00", "planned_count": "1", "price": "110,00"}
        after = self.calculate(**one).chosen.forecast
        self.assertEqual((after.last.number, after.value), (2, D("110.25")))

    def test_never_reaches(self):
        forecast = self.calculate(price="700,00", expected_return="0").chosen.forecast
        self.assertEqual((forecast.reached, forecast.missing), (False, D("100")))
        self.assertEqual(forecast.last.number, 6)
        tiny = self.calculate(price="900.000,00", expected_return="0,01").chosen.forecast
        self.assertEqual((tiny.reached, len(tiny.months)), (False, 600))
        item = self.plan(price="700,00")
        self.assertContains(self.client.get(f"{DAILY}{item.id}/"), "não chega ao preço")

    def test_total_return_has_no_monthly_rate(self):
        item = self.plan(price="630,00", expected_return="5")
        calculation = self.view(item).plan.calculation
        forecast = calculation.chosen.forecast
        self.assertEqual((forecast.last.number, forecast.at_start), (6, False))
        self.assertEqual([m.gain for m in forecast.months], [0, 0, 0, 0, 0, D("30")])
        self.assertEqual([way.code for way in calculation.ways], ["ALL", "RESULT"])
        self.assertContains(self.client.get(f"{DAILY}{item.id}/"), "troque para ao mês")
        item = self.plan(price="630,01", expected_return="5")
        self.assertFalse(self.view(item).plan.calculation.chosen.forecast.reached)

    # O caso relatado: 5% de 1.800 são 90 de lucro, e o preço é 150.
    BEDROOM = {
        "price": "150,00", "planned_total": "1.800,00", "planned_monthly": "600,00",
        "planned_count": "", "expected_return": "5", "return_period": "TOTAL",
        "pays_with": "RESULT", "wanted_on": "",
    }  # fmt: skip

    def test_total_return_below_the_price_explains_and_offers_ways_out(self):
        item = self.plan(**self.BEDROOM)
        outlook = self.view(item).outlook
        self.assertEqual((outlook.month, outlook.fits), (None, None))
        self.assertEqual((outlook.forecast.amount, outlook.forecast.missing), (D("90"), D("60")))
        found = {out.code: out for out in outlook.ways_out}
        self.assertEqual(
            {code: (o.forecast.last.number, o.forecast.at_start) for code, o in found.items()},
            {"MONTH": (3, False), "ALL": (1, True), "TOTAL": (5, False)},
        )
        self.assertEqual(found["TOTAL"].changes["planned_total"], D("3000.00"))
        self.assertEqual(found["TOTAL"].forecast.amount, D("150.00"))
        page = self.client.get(f"{DAILY}{item.id}/")
        for text in ("Com 5,00% no total, R$\xa01.800,00 rendem R$\xa090,00 de lucro.",
                     "R$\xa060,00 a menos</strong> que o preço, de R$\xa0150,00", "3º mês"):  # fmt: skip
            self.assertContains(page, text)
        self.assertNotContains(page, "#id_wanted_on")
        # Cada saída abre o formulário preenchido e, salva, chega mesmo ao preço.
        for out in found.values():
            edit = f"{DAILY}{item.id}/editar/?{out.query}"
            page = self.client.get(edit)
            self.assertContains(page, "ainda não foi salva")
            initial = page.context["form"].initial
            typed = {name: str(initial[name] or "") for name in self.BEDROOM}
            self.edit(item, **typed)
            saved = self.view(item).outlook
            self.assertEqual(saved.month, out.forecast.last.month, out.code)
            self.edit(item, **self.BEDROOM)
        self.assertIsNone(self.view(item).outlook.month)

    def test_monthly_return_reaches_without_a_wanted_date(self):
        item = self.plan(**{**self.BEDROOM, "return_period": "MONTH"})
        forecast = self.view(item).outlook.forecast
        self.assertEqual([m.end for m in forecast.months], [D("630"), D("1291.5"), D("1986.08")])
        self.assertEqual(forecast.amount, D("186.08"))

    def test_bad_suggestion_is_ignored(self):
        item = self.plan(**self.BEDROOM)
        page = self.client.get(
            f"{DAILY}{item.id}/editar/?return_period=X&planned_total=abc&pays_with=1&name=z"
        )
        self.assertNotContains(page, "ainda não foi salva")
        self.assertEqual(page.context["form"].initial["planned_total"], "1.800,00")

    def test_ways_out_in_other_cases(self):
        def codes(**extra):
            item = self.plan(**{**self.BEDROOM, **extra})
            self.assertEqual(self.client.get(f"{DAILY}{item.id}/").status_code, 200)
            return [out.code for out in self.view(item).outlook.ways_out]

        self.assertEqual(codes(expected_return=""), ["ALL"])
        self.assertEqual(codes(expected_return="0"), ["ALL"])
        self.assertEqual(codes(expected_return="", pays_with="ALL", price="2.000,00"), ["TOTAL"])
        self.assertEqual(codes(price="900.000,00"), ["MONTH"])
        # Nem com 120 aportes chegaria, e o total não é sugerido.
        self.assertEqual(codes(price="900.000,00", expected_return="0,01"), [])

    def test_total_return_still_counts_after_the_first_entry(self):
        """Lançar um aporte não apaga da previsão o retorno que ainda não veio."""
        item = self.plan(**{**self.BEDROOM, "price": "90,00"})
        self.mark(item, 1, 600)
        real = self.real(item)
        self.assertEqual((real.coming_gain, real.forecast.amount), (D("90"), D("90")))
        self.assertEqual((real.forecast.reached, real.delay), (True, 0))
        # O que já rendeu sai do que falta render, e não é contado duas vezes.
        self.enter(item, "GAIN", 40)
        real = self.real(item)
        self.assertEqual((real.coming_gain, real.forecast.amount), (D("50"), D("90")))
        self.enter(item, "LOSS", 60)
        real = self.real(item)
        self.assertEqual((real.coming_gain, real.forecast.amount), (D("90"), D("70")))
        self.assertContains(self.client.get(f"{DAILY}{item.id}/"), "Com o que você já lançou e")

    def test_total_return_is_not_expected_after_the_plan_ends(self):
        start = date(TODAY.year - 1, TODAY.month, 1).isoformat()
        item = self.plan(**{**self.BEDROOM, "price": "90,00"}, planned_from=start)
        for number in (1, 2, 3):
            self.mark(item, number, 600)
        real = self.real(item)
        self.assertEqual((real.coming_gain, real.forecast.reached), (0, False))

    def test_new_form_starts_with_the_return_per_month(self):
        page = self.client.get(DAILY)
        self.assertContains(page, '<option value="MONTH" selected>ao mês (rende todo mês)')
        item = self.plan(**self.BEDROOM)
        page = self.client.get(f"{DAILY}{item.id}/editar/")
        self.assertContains(page, '<option value="TOTAL" selected>no total (uma vez só')

    def test_monthly_amount_and_total_give_the_count(self):
        item = self.plan(planned_total="650,00", planned_monthly="100,00", planned_count="")
        rows = [row.amount for row in item.installments.all()]
        self.assertEqual((item.planned_count, rows), (7, [D("100")] * 6 + [D("50")]))
        item = self.plan(planned_total="", planned_monthly="100,00", planned_count="6")
        self.assertEqual(item.planned_total, D("600"))
        page = self.client.get(f"{DAILY}{item.id}/editar/")
        self.assertIsNone(page.context["form"].initial["planned_count"])
        self.edit(item, planned_total="400,00", planned_monthly="100,00", planned_count="")
        self.assertEqual(item.installments.count(), 4)

    def test_choosing_to_go_on_extends_the_plan_and_back(self):
        item = self.plan(**self.MIRROR)
        url, base = f"{DAILY}{item.id}/", {**self.base, "action": "choose"}
        self.client.post(url, {**base, "way": "RESULT_MORE"})
        rows = item.installments.all()
        self.assertEqual((rows.count(), rows.filter(is_extra=True).count()), (14, 8))
        self.assertEqual(self.view(item).plan.total, D("1400"))
        item.refresh_from_db()
        self.assertEqual((item.planned_total, item.planned_count), (D("600"), 6))
        self.assertContains(self.client.get(url), "seguindo com R$\xa0100,00 por mês")
        self.mark(item, 7)
        self.client.post(url, {**base, "way": "RESULT"})
        self.assertEqual([row.number for row in rows.all()], [1, 2, 3, 4, 5, 6, 7])
        self.client.post(url, {**base, "way": "OUTRA"})
        item.refresh_from_db()
        self.assertEqual(item.pays_with, "RESULT")
        self.client.force_login(self.partner)
        self.assertEqual(self.client.post(url, {**base, "way": "ALL"}).status_code, 404)

    def test_going_on_needs_a_monthly_return_that_is_enough(self):
        item = self.plan(expected_return="5")
        self.client.post(
            f"{DAILY}{item.id}/", {**self.base, "action": "choose", "way": "RESULT_MORE"}
        )
        item.refresh_from_db()
        self.assertEqual((item.pays_with, item.installments.count()), ("ALL", 6))
        few = {**self.MIRROR, "expected_return": "0,01", "pays_with": "RESULT_MORE"}
        self.assertContains(self.post_item(**{**self.PLAN, **few}), "não paga a compra em 120")

    def test_profit_so_far_is_compared_with_the_price(self):
        item = self.plan(**self.MIRROR, pays_with="RESULT_MORE", price="50,00")
        self.mark(item, 1)
        self.enter(item, "LOSS", 10)
        self.assertEqual((self.view(item).counted, self.view(item).missing), (0, D("60")))
        self.enter(item, "GAIN", 40)
        self.assertEqual(self.view(item).missing, D("20"))

    def test_header_names_each_number(self):
        extra = {**self.MIRROR, "pays_with": "RESULT", "wanted_on": "2030-01-10"}
        item = self.plan(**extra)
        url = f"{DAILY}{item.id}/"
        page = self.client.get(url)
        self.assertContains(page, "Lucro até agora: <strong>R$\xa00,00")
        self.assertContains(page, "no 17º mês do plano")
        self.mark(item, 1)
        self.enter(item, "GAIN", 5)
        page = self.client.get(url)
        for text in ("Lucro até agora: <strong>R$\xa05,00", "R$\xa0595,00 de lucro",
                     "<span>Investido por você</span> <strong>R$\xa0100,00",
                     "<span>Saldo hoje</span> <strong>R$\xa0105,00",
                     "<span>Você queria comprar até</span> <strong>10/01/2030",
                     "Neste plano, dá tempo"):  # fmt: skip
            self.assertContains(page, text)
        self.assertNotContains(page, ", até 10/01/2030")
        page = self.client.get(DAILY)
        self.assertContains(page, "ainda faltam R$\xa0595,00 de lucro")
        self.assertContains(page, "Previsão de compra:")

    def test_wanted_date_before_the_forecast_offers_changes(self):
        item = self.plan(**self.MIRROR)
        last = item.installments.get(number=6).date
        for wanted, fits in ((last, True), (last - timedelta(days=1), False), (None, None)):
            DailyItem.objects.update(wanted_on=wanted)
            self.assertIs(self.view(item).outlook.fits, fits)
        DailyItem.objects.update(wanted_on=last - timedelta(days=1))
        page = self.client.get(f"{DAILY}{item.id}/")
        self.assertContains(page, "não dá tempo")
        self.assertContains(page, "editar/#id_wanted_on")
        DailyItem.objects.update(wanted_on=None)
        self.assertNotContains(self.client.get(f"{DAILY}{item.id}/"), "Você queria")

    def test_header_in_loss_reached_and_without_plan(self):
        item = self.plan(**self.MIRROR, pays_with="RESULT", price="50,00")
        url = f"{DAILY}{item.id}/"
        self.mark(item, 1)
        self.enter(item, "LOSS", 10)
        page = self.client.get(url)
        self.assertContains(page, "Prejuízo até agora")
        self.assertContains(page, "R$\xa060,00 de lucro</strong>, já contando o prejuízo")
        self.enter(item, "GAIN", 60)
        page = self.client.get(url)
        self.assertContains(page, "Já dá para comprar</strong> Luminária")
        self.assertNotContains(page, "Previsão de compra")
        item = self.item(wanted_on="2030-01-10")
        self.enter(item, "APPLIED", 100)
        page = self.client.get(f"{DAILY}{item.id}/")
        self.assertContains(page, "Você tem hoje: <strong>R$\xa0100,00")
        self.assertNotContains(page, "Previsão de compra")
        self.assertContains(page, "Você queria comprar até")

    def real(self, item):
        return self.client.get(f"{DAILY}{item.id}/").context["real"]

    def test_real_line_on_time_late_and_early(self):
        item = self.plan(**self.MIRROR)
        self.assertIsNone(self.real(item))
        self.mark(item, 1)
        real = self.real(item)
        self.assertEqual((real.delay, real.late), (0, []))
        self.assertEqual(real.forecast.amount, D("680.19"))
        # Quem já lançou o resultado do mês não ganha o retorno dele de novo.
        self.enter(item, "GAIN", 5)
        self.assertEqual(self.real(item).forecast.amount, D("680.19"))
        self.enter(item, "GAIN", 200)
        self.assertLess(self.real(item).delay, 0)
        self.assertContains(self.client.get(f"{DAILY}{item.id}/"), "antes do plano")

    def test_late_contributions_are_not_assumed(self):
        start = date(TODAY.year - 1, TODAY.month, 1)
        item = self.plan(**self.MIRROR, planned_from=start.isoformat())
        self.mark(item, 1)
        real = self.real(item)
        self.assertEqual(real.late, ["M2", "M3", "M4", "M5", "M6"])
        self.assertEqual(real.forecast.applied, 0)
        self.assertGreater(real.delay, 0)
        page = self.client.get(f"{DAILY}{item.id}/")
        self.assertContains(page, "Sem contar M2, M3")

    def test_preview_while_typing_saves_nothing(self):
        data = {
            **self.base, **self.PLAN, **self.MIRROR, "action": "create_item", "calcular": "1",
            "price": "600,00", "name": "", "scope": "person",
        }  # fmt: skip
        ajax = {"X-Requested-With": "fetch"}
        page = self.client.post(DAILY, data, headers=ajax)
        self.assertContains(page, "no aporte M6")
        self.assertNotContains(page, "<html")
        self.assertNotContains(page, "<form")
        page = self.client.post(DAILY, data)
        self.assertContains(page, "no aporte M6")
        self.assertContains(page, 'value="600,00"')
        self.assertNotContains(page, "c-field-error")
        page = self.client.post(DAILY, {**data, "planned_total": "abc"}, headers=ajax)
        self.assertContains(page, "Quanto vou investir no total")
        self.assertFalse(DailyItem.objects.exists())
        item = self.plan()
        url = f"{DAILY}{item.id}/editar/"
        page = self.client.post(url, {**data, "action": "edit_item"}, headers=ajax)
        self.assertContains(page, "no aporte M6")
        item.refresh_from_db()
        self.assertIsNone(item.expected_return)
        self.client.force_login(self.partner)
        self.assertEqual(self.client.post(url, data, headers=ajax).status_code, 404)


class RedirectTests(DailyTestCase):
    def close(self, item):
        return self.client.post(f"{DAILY}{item.id}/", {**self.base, "action": "close"})

    def move(self, item, target, amount="110,00", **extra):
        data = {
            **self.base, "action": "move_money", "token": str(uuid.uuid4()), "amount": amount,
            "target": str(getattr(target, "id", target)), "day": TODAY.isoformat(),
        }  # fmt: skip
        return self.client.post(
            f"{DAILY}{item.id}/redirecionar/", {**data, **extra}, follow=True
        )

    def finished(self, **extra):
        item = self.item(name="Origem secreta", **extra)
        self.enter(item, "APPLIED", 100)
        self.enter(item, "GAIN", 10)
        self.close(item)
        return item

    def undo(self, entry):
        return self.client.post(
            f"{DAILY}{entry.investment.item_id}/lancamentos/{entry.id}/excluir/",
            {**self.base, "action": "delete"},
            follow=True,
        )

    def test_only_after_it_is_finished(self):
        item, other = self.item(), self.item(name="Outro")
        self.enter(item, "APPLIED", 100)
        self.assertContains(self.move(item, other), "quando o objetivo terminar")
        self.close(item)
        self.assertContains(self.client.get(f"{DAILY}{item.id}/"), "Redirecionar investimento")
        self.assertEqual(self.client.get(f"{DAILY}{item.id}/redirecionar/").status_code, 200)
        self.assertEqual(DailyEntry.objects.count(), 1)

    def test_to_another_objective_is_not_gain_nor_new_money(self):
        item, other = self.finished(scope="family"), self.item(name="Outro", scope="family")
        before, token = self.net_worth(), str(uuid.uuid4())
        self.assertContains(self.move(item, other, token=token), "redirecionados para Outro")
        self.move(item, other, token=token)
        self.assertEqual(DailyEntry.objects.filter(move_id=token).count(), 2)
        self.assertEqual(self.net_worth(), before)
        source, target = self.view(item), self.view(other)
        self.assertEqual((source.value, source.totals.result), (0, D("10")))
        totals = target.totals
        self.assertEqual((target.value, totals.applied, totals.result), (D("110"), 0, 0))
        self.assertContains(self.client.get(f"{DAILY}{item.id}/"), "Redirecionado para Outro")
        page = self.client.get(f"{DAILY}{other.id}/")
        self.assertContains(page, "Redirecionado de Origem secreta")

    def test_limits(self):
        item, other = self.finished(), self.item(name="Outro")
        self.assertContains(self.move(item, other, "110,01"), "havia R$\xa0110,00")
        self.move(item, other, "0")
        self.move(item, item)
        self.move(item, uuid.uuid4())
        self.move(item, "outro")
        self.assertFalse(DailyEntry.objects.exclude(move_id=None).exists())
        self.move(item, other, "60,00")
        self.assertEqual((self.view(item).value, self.view(other).value), (D("50"), D("60")))

    def test_undo_from_either_side(self):
        item, other = self.finished(), self.item(name="Outro")
        places = other.investments.count()
        for kind in ("MOVED_IN", "MOVED_OUT"):
            self.move(item, other)
            self.undo(DailyEntry.objects.get(kind=kind))
            self.assertEqual((self.view(item).value, self.view(other).value), (D("110"), 0))
            self.assertEqual(other.investments.count(), places)

    def test_undo_removes_the_investment_it_created_and_respects_use(self):
        item, other = self.finished(), self.item(name="Outro", investment="Tesouro")
        self.move(item, other)
        self.assertEqual(other.investments.count(), 2)
        place = other.investments.get(name="Bitcoin")
        self.enter(other, "WITHDRAWN", 50, investment_id=str(place.id))
        entry = DailyEntry.objects.get(kind="MOVED_IN")
        self.undo(entry)
        self.assertTrue(DailyEntry.objects.filter(id=entry.id).exists())
        DailyEntry.objects.filter(kind="WITHDRAWN").delete()
        self.undo(entry)
        self.assertEqual(other.investments.count(), 1)

    def test_free_text_only_records_the_exit(self):
        item = self.finished()
        self.move(item, "outro", name="Reserva da viagem")
        self.assertEqual(DailyEntry.objects.get(kind="MOVED_OUT").note, "Reserva da viagem")
        self.assertFalse(DailyEntry.objects.filter(kind="MOVED_IN").exists())
        page = self.client.get(f"{DAILY}{item.id}/")
        self.assertContains(page, "Redirecionado para Reserva da viagem")

    def test_private_names_are_not_shown_to_the_family(self):
        item = self.item(name="Origem secreta", investment="Aposta secreta")
        family = self.item(name="Da casa", scope="family", next_item=str(item.id))
        self.enter(item, "APPLIED", 110)
        self.close(item)
        before = self.net_worth()
        self.move(item, family)
        self.assertEqual(self.net_worth(), before + 110)
        self.assertContains(self.client.get(f"{DAILY}{family.id}/"), "Origem secreta")
        self.client.force_login(self.partner)
        for url in (DAILY, f"{DAILY}{family.id}/", f"{DAILY}{family.id}/editar/"):
            self.assertNotContains(self.client.get(url), "secreta")
        entry = DailyEntry.objects.get(kind="MOVED_IN")
        self.assertContains(self.undo(entry), "Só quem pode alterar os dois")
        self.assertTrue(DailyEntry.objects.filter(id=entry.id).exists())
        self.assertEqual(self.client.get(f"{DAILY}{item.id}/redirecionar/").status_code, 404)

    def test_viewer_and_others_cannot_redirect(self):
        item, other = self.finished(scope="family"), self.item(name="Outro", scope="family")
        self.view_as_viewer()
        self.assertEqual(self.move(item, other).status_code, 403)
        self.assertFalse(DailyEntry.objects.filter(kind="MOVED_OUT").exists())

    def test_moved_objective_is_not_deleted_before_undoing(self):
        item, other = self.finished(), self.item(name="Outro")
        self.move(item, other)
        for one in (item, other):
            self.client.post(f"{DAILY}{one.id}/excluir/", {**self.base, "action": "delete"})
        self.assertEqual(DailyItem.objects.count(), 2)

    def test_after_buying_what_is_left_can_go(self):
        item = self.item(price="60,00")
        other = self.item(name="Outro")
        self.enter(item, "APPLIED", 100)
        self.buy(item, "60,00")
        self.move(item, other, "40,00")
        self.assertEqual((self.view(item).value, self.view(other).value), (0, D("40")))
        self.assertFalse(self.view(item).own_value)
