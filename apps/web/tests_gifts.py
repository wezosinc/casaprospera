"""Aniversários e presentes. Hoje, nos testes, é 20/12/2026. Nomes inventados."""

import uuid
from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase, override_settings

from apps.gifts.links import get_notices, get_planned_by_month
from apps.gifts.models import DismissedNotice, Gift, GiftDate, GiftSettings
from apps.gifts.services import get_day_in, get_next_day, get_saving_plan, load_dates
from apps.governance.models import FamilyMember
from apps.governance.services import anonymize_user
from apps.ledger.models import Transaction

from .tests_pillars import PLANNING, TODAY, PillarTestCase

D = Decimal
GIFTS = f"{PLANNING}presentes/"
R = GiftDate.Repeats


class CalendarTests(SimpleTestCase):
    def test_floating_sundays(self):
        mothers, fathers = GiftDate(repeats=R.MOTHERS_DAY), GiftDate(repeats=R.FATHERS_DAY)
        expected = {
            2025: (date(2025, 5, 11), date(2025, 8, 10)),
            2026: (date(2026, 5, 10), date(2026, 8, 9)),
            2027: (date(2027, 5, 9), date(2027, 8, 8)),
            # 1º de agosto de 2027 é domingo: o segundo é dia 8.
            2033: (date(2033, 5, 8), date(2033, 8, 14)),
        }
        for year, days in expected.items():
            self.assertEqual((get_day_in(mothers, year), get_day_in(fathers, year)), days)

    def test_leap_day(self):
        item = GiftDate(repeats=R.YEARLY, day=29, month=2)
        self.assertEqual(get_next_day(item, date(2026, 12, 20)), date(2027, 2, 28))
        self.assertEqual(get_next_day(item, date(2027, 3, 1)), date(2028, 2, 29))
        self.assertEqual(get_next_day(item, date(2028, 2, 29)), date(2028, 2, 29))

    def test_today_counts_and_yesterday_goes_to_next_year(self):
        item = GiftDate(repeats=R.YEARLY, day=20, month=12)
        self.assertEqual(get_next_day(item, TODAY), TODAY)
        self.assertEqual(get_next_day(item, date(2026, 12, 21)), date(2027, 12, 20))
        once = GiftDate(repeats=R.ONCE, day=19, month=12, year=2026)
        self.assertIsNone(get_next_day(once, TODAY))


class GiftTestCase(PillarTestCase):
    def setUp(self):
        super().setUp()
        self.bia = self.add_member(self.family, "bia", FamilyMember.Role.MEMBER)
        self.caio = self.add_member(self.family, "caio", FamilyMember.Role.MEMBER)

    def member(self, user):
        return FamilyMember.objects.get(user=user, family=self.family)

    def post(self, path, action, follow=True, **data):
        base = {"family_id": str(self.family.id), "token": str(uuid.uuid4()), "action": action}
        return self.client.post(f"{GIFTS}{path}", {**base, **data}, follow=follow)

    def birthday(self, name="Lia", day=10, month=1, amount="100,00", scope="person", **extra):
        data = {"name": name, "day": day, "month": month, "planned_amount": amount}
        self.post("", "add_birthday", scope=scope, **{**data, **extra})
        return GiftDate.objects.get(name=name)

    def occasion(self, name="Festa", repeats="YEARLY", scope="person", **extra):
        self.post("", "add_date", name=name, repeats=repeats, scope=scope, **extra)
        return GiftDate.objects.get(name=name)

    def idea(self, item, title="Livro", **extra):
        self.post(f"{item.id}/", "add_idea", title=title, **extra)
        return Gift.objects.get(title=title)

    def buy(self, item, gift=None, amount="80,00", year=2027, **extra):
        path = f"{item.id}/{gift.id}/comprei/" if gift else f"{item.id}/comprei/"
        data = {"title": gift.title if gift else "Jogo", "bought_on": "2026-12-19"}
        return self.post(path, "buy_gift", amount=amount, year=year, **{**data, **extra})

    def view(self, item, user=None):
        user = user or self.user
        views = load_dates(user, self.member(user), TODAY, only=item.id)
        return views[0] if views else None


class DateTests(GiftTestCase):
    def test_add_and_list_in_order(self):
        self.birthday("Lia", 10, 1, year=2018, relationship="sobrinha")
        self.birthday("Téo", 24, 12)
        page = self.client.get(GIFTS)
        self.assertEqual([v.item.name for v in page.context["views"]], ["Téo", "Lia"])
        for text in ("em <strong>4 dias</strong>, 24/12/2026", "Aniversário de 9 anos",
                     "Valor previsto: R$\xa0100,00", "Sem ideia", "Só eu vejo"):  # fmt: skip
            self.assertContains(page, text)

    def test_age_only_with_the_year(self):
        self.assertIsNone(self.view(self.birthday()).age)

    def test_invalid_days(self):
        for extra, text in (
            ({"day": 31, "month": 4}, "não existe nesse mês"),
            ({"day": 29, "month": 2, "year": 2019}, "não existe nesse mês"),
            ({"day": 21, "month": 12, "year": 2026}, "está no futuro"),
            ({"day": "", "month": 2}, "Preencha este campo"),
        ):
            data = {"name": "Zé", "scope": "person", **extra}
            self.assertContains(self.post("", "add_birthday", **data), text)
        self.assertFalse(GiftDate.objects.exists())
        self.birthday("Zé", 29, 2)
        page = self.client.get(f"{GIFTS}{GiftDate.objects.get().id}/")
        self.assertContains(page, "28 de fevereiro")

    def test_one_time_date(self):
        page = self.post("", "add_date", name="Bodas", repeats="ONCE", day=5, month=3, scope="person")
        self.assertContains(page, "Informe o ano")
        page = self.post(
            "", "add_date", name="Bodas", repeats="ONCE", day=5, month=3, year=2026, scope="person"
        )
        self.assertContains(page, "Essa data já passou")
        item = self.occasion("Bodas", "ONCE", day=5, month=3, year=2027)
        self.assertEqual(self.view(item).day, date(2027, 3, 5))
        GiftDate.objects.update(year=2025)
        self.assertContains(self.client.get(GIFTS), "Já passaram")
        self.assertContains(self.client.get(f"{GIFTS}{item.id}/"), "Foi em 05/03/2025")

    def test_suggestions_only_when_asked_and_once(self):
        self.assertContains(self.client.get(GIFTS), "Dia das Mães (2º domingo de maio)")
        self.assertFalse(GiftDate.objects.exists())
        for _ in range(2):
            self.post("", "add_suggestion", code="MAES")
        item = GiftDate.objects.get()
        self.assertTrue(item.is_private)
        self.assertEqual(self.view(item).day, date(2027, 5, 9))
        self.assertNotContains(self.client.get(GIFTS), "Dia das Mães (2º")
        self.assertContains(self.post("", "add_suggestion", code="X"), "uma das sugestões")
        self.assertEqual(self.post("", "add_suggestion", code="PAIS", token="x").status_code, 200)
        self.assertEqual(GiftDate.objects.count(), 1)

    def test_repeated_click_and_edit(self):
        token = str(uuid.uuid4())
        for _ in range(2):
            self.birthday(token=token)
        item = GiftDate.objects.get()
        data = {"name": "Lia", "day": 11, "month": 1, "planned_amount": "", "scope": "person"}
        self.post(f"{item.id}/editar/", "edit_date", **data)
        item.refresh_from_db()
        self.assertEqual((item.day, item.planned_amount), (11, None))
        self.assertContains(self.client.get(GIFTS), "Fora da conta, porque ainda não têm valor: Lia")

    def test_stale_family_form_saves_nothing(self):
        data = {"name": "Lia", "day": 1, "month": 1, "scope": "person"}
        self.post("", "add_birthday", **data, family_id=str(uuid.uuid4()))
        self.assertFalse(GiftDate.objects.exists())


class PurchaseTests(GiftTestCase):
    def test_buy_an_idea_undo_and_next_year(self):
        item = self.birthday()
        gift = self.idea(item, price="90,00", link="https://loja.example/livro")
        self.assertEqual(self.view(item).state, "Com ideia")
        page = self.client.get(f"{GIFTS}{item.id}/{gift.id}/comprei/")
        self.assertEqual(page.context["form"].initial["amount"], "90,00")
        for _ in range(2):
            self.buy(item, gift)
        view = self.view(item)
        self.assertEqual((view.state, view.spent, view.remaining), ("Comprado", 80, 0))
        self.assertFalse(Transaction.objects.exists())
        # No ano seguinte, a data volta sem presente, e o histórico continua.
        after = load_dates(self.user, self.member(self.user), date(2027, 1, 11))[0]
        self.assertEqual((after.state, after.remaining), ("Sem ideia", 100))
        self.assertContains(self.client.get(f"{GIFTS}{item.id}/"), "Pago: R$\xa080,00")
        self.post(f"{item.id}/", "undo", gift=str(gift.id))
        gift.refresh_from_db()
        self.assertEqual((gift.status, gift.amount, gift.price), ("IDEA", None, 90))
        self.assertEqual(self.view(item).remaining, 100)
        self.assertEqual(self.post(f"{item.id}/", "undo", gift="x").status_code, 404)

    def test_partial_purchase_keeps_the_rest_planned(self):
        lia = self.birthday()
        item = self.occasion("Natal", day=25, month=12, planned_amount="400,00")
        self.buy(item, amount="150,00", year=2026, more_to_buy="on", person_id=str(lia.id))
        view = self.view(item)
        self.assertEqual((view.state, view.remaining), ("Comprado em parte", 250))
        self.buy(item, amount="50,00", year=2026, title="Bola")
        self.assertEqual((self.view(item).state, self.view(item).remaining), ("Comprado", 0))
        page = self.client.get(f"{GIFTS}{lia.id}/")
        self.assertContains(page, "Jogo")
        self.assertContains(page, "· Natal")

    def test_late_gift_goes_to_last_year(self):
        item = self.birthday("Téo", 18, 12)
        self.buy(item, year=2026)
        self.assertEqual(self.view(item).state, "Sem ideia")
        self.assertContains(self.buy(item, year=2020), "Escolha uma das opções")
        self.assertContains(self.buy(item, bought_on="2026-12-21"), "data de compra até hoje")

    def test_skip_the_year(self):
        item = self.birthday()
        self.post(f"{item.id}/", "skip")
        view = self.view(item)
        self.assertEqual((view.state, view.remaining), ("Sem presente este ano", 0))
        self.assertFalse(view.needs_notice)
        self.post(f"{item.id}/", "unskip")
        self.assertEqual(self.view(item).state, "Sem ideia")

    def test_linking_an_expense(self):
        item = self.birthday()
        tx = self.spend(date(2026, 12, 19), 80)
        page = self.buy(item, transaction_id=str(tx.id))
        self.assertContains(page, "aparece em Lançamentos para toda a família")
        self.assertFalse(Gift.objects.exists())
        self.buy(item, transaction_id=str(tx.id), aware="on")
        self.assertEqual(Gift.objects.get().transaction_id, tx.id)
        self.assertEqual(Transaction.objects.count(), 1)
        page = self.buy(item, transaction_id=str(uuid.uuid4()), aware="on")
        self.assertContains(page, "não encontrada nesta família")

    def test_only_web_links(self):
        item = self.birthday()
        for link in ("javascript:alert(1)", "ftp://a.example/x", "loja"):
            self.assertContains(
                self.post(f"{item.id}/", "add_idea", title="Livro", link=link), "https://"
            )
        self.assertFalse(Gift.objects.exists())
        with override_settings(DEMO=True):
            self.idea(item, link="https://loja.example/")
        self.assertEqual(Gift.objects.get().link, "")


class SavingTests(GiftTestCase):
    def plan(self, saved=0):
        views = load_dates(self.user, self.member(self.user), TODAY)
        return get_saving_plan(views, D(saved), TODAY)

    def test_near_dates_are_not_left_short(self):
        self.birthday("Lia", 10, 1, "300,00")
        self.birthday("Téo", 5, 6, "120,00")
        plan = self.plan()
        # Dividir 420 por 12 daria 35: faltaria para 10 de janeiro.
        self.assertEqual((plan.total, plan.monthly), (420, 300))
        self.assertEqual(plan.tightest.item.name, "Lia")
        self.assertEqual([row.needed for row in plan.rows], [300, 420])
        plan = self.plan(300)
        self.assertEqual((plan.monthly, plan.tightest.item.name), (20, "Téo"))
        self.assertEqual((self.plan(420).monthly, self.plan(420).tightest), (0, None))

    def test_monthly_amount_covers_every_date(self):
        for month, amount in ((2, "70,00"), (3, "210,10"), (9, "33,33"), (11, "500,00")):
            self.birthday(f"P{month}", 3, month, amount)
        plan = self.plan()
        for row in plan.rows:
            self.assertGreaterEqual(plan.monthly * row.months, row.needed)
        less = plan.monthly - D("0.01")
        self.assertTrue(any(less * row.months < row.needed for row in plan.rows))

    def test_only_the_next_twelve_months(self):
        self.occasion("Longe", "ONCE", day=20, month=12, year=2027, planned_amount="50,00")
        self.assertEqual(self.plan().total, 0)
        self.assertContains(self.client.get(GIFTS), "Longe")

    def test_settings_are_personal(self):
        self.post("", "save_settings", notice_days="5", saved_amount="40,00")
        self.assertEqual(GiftSettings.objects.get().user, self.user)
        self.birthday()
        self.assertContains(self.client.get(GIFTS), "R$\xa060,00 por mês")
        self.client.force_login(self.bia)
        self.assertNotContains(self.client.get(GIFTS), "40,00")

    def test_planning_shows_the_forecast_until_it_is_bought(self):
        item = self.birthday()
        for page, text in (
            (f"{PLANNING}?mes=2027-01", "Presentes previstos para este mês"),
            (f"{PLANNING}renda-comprometida/", "Presentes R$\xa0100,00 (previsão)"),
        ):
            self.assertContains(self.client.get(page), text)
        self.assertNotContains(self.client.get(f"{PLANNING}?mes=2027-02"), "Presentes previstos")
        self.buy(item)
        for page in (f"{PLANNING}?mes=2027-01", f"{PLANNING}renda-comprometida/"):
            self.assertNotContains(self.client.get(page), "R$\xa0100,00")


class NoticeTests(GiftTestCase):
    def names(self, user=None, today=TODAY):
        user = user or self.user
        return [view.item.name for view in get_notices(user, self.member(user), today)]

    def test_window_general_and_per_date(self):
        self.birthday("Lia", 19, 1)
        self.birthday("Téo", 20, 1)
        self.birthday("Zé", 1, 3, notice_days=90)
        self.birthday("Nina", 22, 12, notice_days=0)
        self.assertEqual(self.names(), ["Lia", "Zé"])
        GiftSettings.objects.create(user=self.user, notice_days=5)
        self.assertEqual(self.names(), ["Zé"])
        self.assertIn("Nina", self.names(today=date(2026, 12, 22)))
        self.assertContains(self.client.get("/app/"), "Datas chegando")

    def test_goes_away_when_bought_or_dismissed_for_one_person(self):
        item = self.birthday(scope="family")
        self.assertEqual((self.names(), self.names(self.bia)), (["Lia"], ["Lia"]))
        for _ in range(2):
            self.post(f"{item.id}/", "dismiss")
        self.assertEqual((self.names(), self.names(self.bia)), ([], ["Lia"]))
        self.assertEqual(DismissedNotice.objects.count(), 1)
        # No ano seguinte, volta a avisar.
        self.assertEqual(self.names(today=date(2028, 1, 5)), ["Lia"])
        self.buy(item)
        self.assertEqual(self.names(self.bia), [])


class SurpriseTests(GiftTestCase):
    """Bia não pode descobrir por caminho nenhum; Caio, que também é da família, vê."""

    PAGES = ("/app/", GIFTS, PLANNING, f"{PLANNING}?mes=2027-01", f"{PLANNING}renda-comprometida/")

    def setUp(self):
        super().setUp()
        self.item = self.birthday("Festa surpresa da Bia", 10, 1, "250,00", scope="family")

    def screens(self, user):
        """O que cada tela mostra, sem os códigos que mudam a cada pedido."""
        import re

        self.client.force_login(user)
        pages = [*self.PAGES, f"{GIFTS}{self.item.id}/"]
        text = [self.client.get(page).content.decode() for page in pages]
        return [re.sub(r'value="[^"]{30,}"', "", page) for page in text]

    def test_hidden_gift_changes_nothing_for_her(self):
        before = self.screens(self.bia)
        self.client.force_login(self.user)
        hide = {"hidden_from": [str(self.bia.id)]}
        gift = self.idea(self.item, "Relógio", price="240,00", **hide)
        self.assertEqual(self.screens(self.bia), before)
        self.client.force_login(self.user)
        self.buy(self.item, gift, amount="240,00", **hide)
        # Nem a situação, nem o previsto, nem o aviso mudam para ela.
        self.assertEqual(self.screens(self.bia), before)
        self.assertEqual(self.view(self.item, self.bia).remaining, 250)
        self.assertEqual(self.view(self.item, self.caio).state, "Comprado")
        self.client.force_login(self.caio)
        page = self.client.get(f"{GIFTS}{self.item.id}/")
        self.assertContains(page, "Relógio")
        self.assertContains(page, "escondido de")

    def test_hidden_gift_addresses_do_not_exist_for_her(self):
        gift = self.idea(self.item, "Relógio", hidden_from=[str(self.bia.id)])
        self.client.force_login(self.bia)
        for path in ("editar", "excluir", "comprei"):
            url = f"{GIFTS}{self.item.id}/{gift.id}/{path}/"
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url).status_code, 404)
        undo = self.post(f"{self.item.id}/", "undo", gift=str(gift.id))
        self.assertEqual(undo.status_code, 404)

    def test_removing_the_date_keeps_the_surprise_and_does_not_reveal_it(self):
        other = self.birthday("Outra", 5, 5, scope="family")
        self.idea(self.item, "Relógio", hidden_from=[str(self.bia.id)])
        self.client.force_login(self.bia)
        texts = []
        for item in (self.item, other):
            page = self.client.get(f"{GIFTS}{item.id}/tirar/")
            self.assertNotContains(page, "Relógio")
            self.assertContains(page, "<dd>0</dd>")
            answer = self.post(f"{item.id}/tirar/", "")
            texts.append([str(m).replace(item.name, "X") for m in answer.context["messages"]])
            self.assertIsNone(self.view(item, self.bia))
        self.assertEqual(texts[0], texts[1])
        self.assertTrue(Gift.objects.filter(title="Relógio").exists())
        self.assertIsNotNone(self.view(self.item, self.caio))
        self.assertFalse(GiftDate.objects.filter(id=other.id).exists())

    def test_hidden_date(self):
        data = {"name": self.item.name, "day": 10, "month": 1, "planned_amount": "250,00"}
        hide = {"hidden_from": [str(self.bia.id)]}
        self.post(f"{self.item.id}/editar/", "edit_date", scope="family", **data, **hide)
        self.client.force_login(self.bia)
        for page in self.PAGES:
            response = self.client.get(page)
            self.assertNotContains(response, "surpresa da Bia")
            self.assertNotContains(response, "250,00")
        for path in ("", "editar/", "tirar/", "comprei/"):
            self.assertEqual(self.client.get(f"{GIFTS}{self.item.id}/{path}").status_code, 404)
        self.assertEqual(get_planned_by_month(self.bia, self.member(self.bia), TODAY), {})
        self.assertIsNotNone(self.view(self.item, self.caio))

    def test_person_seen_only_by_who_can_see_the_birthday(self):
        lia = self.birthday("Lia")
        christmas = self.occasion("Natal", day=25, month=12, scope="family")
        self.idea(christmas, "Boneca", person_id=str(lia.id))
        self.assertContains(self.client.get(f"{GIFTS}{christmas.id}/"), "Para Lia")
        self.client.force_login(self.caio)
        page = self.client.get(f"{GIFTS}{christmas.id}/")
        self.assertContains(page, "Boneca")
        self.assertNotContains(page, "Lia")

    def test_linking_a_surprise_warns_first(self):
        tx = self.spend(date(2026, 12, 19), 80)
        hide = {"hidden_from": [str(self.bia.id)]}
        page = self.buy(self.item, transaction_id=str(tx.id), **hide)
        self.assertContains(page, "Marque que você sabe disso")
        self.buy(self.item, transaction_id=str(tx.id), aware="on", **hide)
        self.assertEqual(Gift.objects.get().transaction_id, tx.id)

    def test_only_people_of_this_family_can_be_chosen(self):
        page = self.post(f"{self.item.id}/", "add_idea", title="X", hidden_from=["99999"])
        self.assertContains(page, "Escolha pessoas desta família")
        self.assertFalse(Gift.objects.exists())

    def test_who_left_stays_hidden(self):
        gift = self.idea(self.item, "Relógio", hidden_from=[str(self.bia.id)])
        FamilyMember.objects.filter(user=self.bia).delete()
        self.post(f"{self.item.id}/{gift.id}/editar/", "edit_gift", title="Relógio")
        self.assertEqual(list(gift.hidden_from.all()), [self.bia])


class AccessTests(GiftTestCase):
    def test_private_date_is_only_mine(self):
        item = self.birthday()
        self.client.force_login(self.bia)
        for path in ("", "editar/", "tirar/", "comprei/"):
            self.assertEqual(self.client.get(f"{GIFTS}{item.id}/{path}").status_code, 404)
        self.assertNotContains(self.client.get(GIFTS), "Lia")
        self.assertNotContains(self.client.get("/app/"), "Lia")

    def test_family_date_does_not_become_private_again(self):
        item = self.birthday(scope="family")
        data = {"name": "Lia", "day": 10, "month": 1, "scope": "person"}
        page = self.post(f"{item.id}/editar/", "edit_date", **data)
        self.assertContains(page, "Escolha uma das opções")
        item.refresh_from_db()
        self.assertEqual(item.family_id, self.family.id)

    def test_viewer_reads_the_family_and_keeps_own_dates(self):
        item = self.birthday(scope="family")
        self.view_as_viewer()
        self.assertNotContains(self.client.get(f"{GIFTS}{item.id}/"), "Tirar da lista")
        for path in ("editar/", "tirar/", "comprei/"):
            self.assertEqual(self.client.get(f"{GIFTS}{item.id}/{path}").status_code, 403)
        for action in ("add_idea", "skip", "undo"):
            self.assertEqual(self.post(f"{item.id}/", action, title="x").status_code, 403)
        self.post(f"{item.id}/", "dismiss")
        self.assertEqual(DismissedNotice.objects.count(), 1)
        self.assertContains(self.birthday_page("Téo", "family"), "Escolha uma das opções")
        self.birthday("Téo")
        self.assertTrue(GiftDate.objects.get(name="Téo").is_private)

    def birthday_page(self, name, scope):
        return self.post("", "add_birthday", name=name, day=1, month=2, scope=scope)

    def test_another_family_sees_nothing(self):
        item = self.birthday(scope="family")
        FamilyMember.objects.filter(user=self.user).update(family=self.other)
        self.assertEqual(self.client.get(f"{GIFTS}{item.id}/").status_code, 404)
        self.assertNotContains(self.client.get(GIFTS), "Lia")

    def test_erasing_a_person_removes_what_was_only_theirs(self):
        mine, shared = self.birthday(), self.birthday("Téo", scope="family")
        GiftSettings.objects.create(user=self.user)
        anonymize_user(user_id=self.user.id)
        self.assertFalse(GiftDate.objects.filter(id=mine.id).exists())
        self.assertTrue(GiftDate.objects.filter(id=shared.id).exists())
        self.assertFalse(GiftSettings.objects.exists())

    def test_records_do_not_carry_names(self):
        item = self.birthday()
        gift = self.idea(item)
        self.assertNotIn("Lia", str(item))
        self.assertNotIn("Livro", str(gift))
