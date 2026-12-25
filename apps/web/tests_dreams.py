import uuid
from datetime import date
from decimal import Decimal

from django.test import SimpleTestCase, override_settings
from django.urls import reverse

from apps.dreams.models import Dream, DreamStep, LifeProfile, MomentNote
from apps.dreams.panel import get_panel
from apps.dreams.services import get_horizons, get_life_line
from apps.governance.models import FamilyMember
from apps.wealth.models import FinancialGoal, Liability

from .tests_pillars import TODAY, PillarTestCase

DREAMS = "/app/sonhos/"
MOMENT = "/app/sonhos/meu-momento/"
LINE = "/app/sonhos/linha-da-vida/"
PANEL = "/app/sonhos/painel/"


class HorizonTests(SimpleTestCase):
    def test_distances_start_at_the_edition_year(self):
        self.assertEqual(
            [year for year, _ in get_horizons(date(2026, 12, 25))],
            [2026, 2027, 2029, 2030, 2032, 2037, 2047, 2057],
        )

    def test_distances_follow_the_calendar_after_the_edition_year(self):
        self.assertEqual(get_horizons(date(2028, 1, 1))[-1], (2058, "30 anos"))

    @override_settings(APP_EDITION="30")
    def test_edition_ahead_of_the_calendar(self):
        self.assertEqual(get_horizons(date(2028, 1, 1))[-1][0], 2060)


class DreamTestCase(PillarTestCase):
    def setUp(self):
        super().setUp()
        self.partner = self.add_member(self.family, "par", FamilyMember.Role.MEMBER)

    def dream(self, **extra):
        data = {"title": "Casa", "area": "HOME", "target_year": 2037}
        if "owner" not in extra:
            data["family_id"] = self.family.id
        return Dream.objects.create(**{**data, **extra})

    def post_dream(self, url=DREAMS, action="create_dream", **extra):
        data = {
            "action": action,
            "family_id": str(self.family.id),
            "token": str(uuid.uuid4()),
            "title": "Casa com quintal",
            "area": "HOME",
            "horizon": "2057",
            "scope": "person",
            "color": "GREEN",
        }
        return self.client.post(url, {**data, **extra})

    def post_step(self, dream, **extra):
        data = {
            "action": "add_step",
            "family_id": str(self.family.id),
            "token": str(uuid.uuid4()),
            "name": "Entrada",
            "year": "2030",
        }
        return self.client.post(f"{DREAMS}{dream.id}/", {**data, **extra})

    def act(self, dream, action, **extra):
        data = {"action": action, "family_id": str(self.family.id), **extra}
        return self.client.post(f"{DREAMS}{dream.id}/", data)


class DreamTests(DreamTestCase):
    def test_only_the_year_is_stored(self):
        self.assertRedirects(self.post_dream(amount="1.234,56"), DREAMS)
        dream = Dream.objects.get()
        self.assertEqual((dream.target_year, dream.amount), (2057, Decimal("1234.56")))
        self.assertEqual((dream.owner, dream.family_id), (self.user, None))
        self.assertContains(self.client.get(DREAMS), "2057")

    def test_other_year(self):
        self.assertContains(self.post_dream(horizon="outro"), "Escreva o ano.")
        self.assertContains(self.post_dream(horizon="2057", year="2041"), "Outro ano")
        self.assertContains(self.post_dream(horizon="outro", year="2020"), "Escolha um ano entre")
        self.assertFalse(Dream.objects.exists())
        self.post_dream(horizon="outro", year="2041")
        self.assertEqual(Dream.objects.get().target_year, 2041)

    def test_repeated_submission_creates_one(self):
        token = str(uuid.uuid4())
        self.post_dream(token=token)
        self.post_dream(token=token)
        self.assertEqual(Dream.objects.count(), 1)

    def test_token_never_overwrites_a_dream_of_someone_else(self):
        hidden = self.dream(owner=self.partner, title="Original")
        page = self.post_dream(token=str(hidden.id), title="Trocado")
        self.assertContains(page, "Este envio já foi feito")
        hidden.refresh_from_db()
        self.assertEqual((hidden.title, hidden.owner), ("Original", self.partner))

    def test_text_is_escaped(self):
        self.post_dream(title="<b>oi</b>", why="<script>x</script>")
        page = self.client.get(DREAMS)
        self.assertNotContains(page, "<b>oi</b>")
        self.assertNotContains(page, "<script>x")

    def test_goal_shows_progress_and_month_without_new_values(self):
        goal = self.goal(name="Entrada", target_amount=1200, target_date=date(2027, 12, 31))
        dream = self.dream()
        self.assertRedirects(self.post_step(dream, goal=str(goal.id)), f"{DREAMS}{dream.id}/")
        page = self.client.get(f"{DREAMS}{dream.id}/")
        self.assertContains(page, "O próximo passo")
        monthly = page.context["view"].month_progress.monthly_amount
        self.assertEqual(page.context["view"].next_step.progress.goal.id, goal.id)
        self.assertGreater(monthly, 0)
        self.assertEqual(FinancialGoal.objects.count(), 1)

    def test_new_goal_from_private_dream_hides_its_name(self):
        self.post_dream(title="Mudar de emprego", goal="nova", amount="900,00")
        goal = FinancialGoal.objects.get()
        self.assertNotIn("Mudar", goal.name)
        self.assertEqual((goal.target_amount, goal.target_date), (900, date(2057, 12, 31)))
        self.post_dream(title="Quintal", goal="nova", amount="10,00", scope="family")
        self.assertTrue(FinancialGoal.objects.filter(name="Quintal").exists())

    def test_new_goal_needs_an_amount(self):
        self.assertContains(self.post_dream(goal="nova"), "informe o valor")
        self.assertFalse(Dream.objects.exists())

    def test_goal_of_another_family_is_refused(self):
        goal = self.goal(family_id=self.other.id)
        self.assertContains(self.post_dream(goal=str(goal.id)), "Meta não encontrada")

    def test_step_after_the_dream_is_refused(self):
        dream = self.dream(target_year=2030)
        self.assertContains(self.post_step(dream, year="2031"), "A etapa vem antes do sonho")

    def test_achieve_and_reopen_are_repeatable(self):
        dream = self.dream()
        for _ in range(2):
            self.act(dream, "achieve")
        dream.refresh_from_db()
        self.assertEqual(dream.achieved_on, TODAY)
        self.act(dream, "reopen")
        dream.refresh_from_db()
        self.assertIsNone(dream.achieved_on)

    def test_finish_step(self):
        dream, foreign = self.dream(), self.dream()
        step = DreamStep.objects.create(dream=dream, name="E", target_year=2030)
        self.assertEqual(self.act(foreign, "finish_step", step_id=step.id).status_code, 404)
        self.assertEqual(self.act(dream, "finish_step", step_id="x").status_code, 404)
        self.act(dream, "finish_step", step_id=step.id)
        step.refresh_from_db()
        self.assertEqual(step.done_on, TODAY)

    def test_edit_keeps_past_year_and_shares_only_one_way(self):
        dream = self.dream(owner=self.user, target_year=2024)
        url = f"{DREAMS}{dream.id}/editar/"
        self.post_dream(url, "edit_dream", horizon="outro", year="2024", scope="family")
        dream.refresh_from_db()
        self.assertEqual((dream.target_year, dream.family_id), (2024, self.family.id))
        self.assertIsNone(dream.owner)
        self.post_dream(url, "edit_dream", scope="person")
        dream.refresh_from_db()
        self.assertEqual((dream.owner, dream.target_year), (None, 2057))

    def test_edit_and_delete_step(self):
        dream = self.dream()
        step = DreamStep.objects.create(dream=dream, name="E", target_year=2030)
        url = f"{DREAMS}{dream.id}/etapas/{step.id}/"
        data = {"action": "edit_step", "name": "Nova", "year": "2031"}
        data |= {"family_id": str(self.family.id), "token": str(uuid.uuid4())}
        self.assertRedirects(self.client.post(f"{url}editar/", data), f"{DREAMS}{dream.id}/")
        step.refresh_from_db()
        self.assertEqual((step.name, step.target_year), ("Nova", 2031))
        self.client.post(f"{url}excluir/", {"family_id": str(self.family.id)})
        self.assertFalse(DreamStep.objects.exists())

    def test_delete_keeps_goal_and_note(self):
        goal = self.goal()
        dream = self.dream(goal_id=goal.id)
        note = MomentNote.objects.create(owner=self.user, kind="RISK", text="N", dream=dream)
        url = f"{DREAMS}{dream.id}/excluir/"
        self.assertContains(self.client.get(url), "Casa")
        self.client.post(url, {"family_id": str(self.family.id)})
        self.assertFalse(Dream.objects.exists())
        note.refresh_from_db()
        self.assertIsNone(note.dream)
        self.assertTrue(FinancialGoal.objects.exists())


class PrivacyTests(DreamTestCase):
    def setUp(self):
        super().setUp()
        self.hidden = self.dream(owner=self.partner, title="Sonho do par", area="CAREER")
        self.step = DreamStep.objects.create(
            dream=self.hidden, name="Etapa do par", target_year=2027, done_on=TODAY
        )
        self.note = MomentNote.objects.create(
            owner=self.partner, kind="IMPROVE", text="Nota do par", dream=self.hidden
        )

    def test_nothing_private_appears_to_other_members(self):
        self.dream(title="Da família")
        for url in (DREAMS, MOMENT, LINE, PANEL, "/app/", f"{DREAMS}?area=CAREER"):
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200, url)
            for text in ("Sonho do par", "Etapa do par", "Nota do par"):
                self.assertNotContains(page, text, msg_prefix=url)

    def test_every_page_of_a_private_item_is_404(self):
        dream, step = f"{DREAMS}{self.hidden.id}/", f"etapas/{self.step.id}/"
        note = f"{MOMENT}{self.note.id}/"
        data = {"family_id": str(self.family.id), "action": "achieve"}
        for url in (
            dream, f"{dream}editar/", f"{dream}excluir/", f"{dream}{step}editar/",
            f"{dream}{step}excluir/", f"{note}editar/", f"{note}excluir/",
        ):
            self.assertEqual(self.client.get(url).status_code, 404, url)
            self.assertEqual(self.client.post(url, data).status_code, 404, url)
        self.assertEqual(Dream.objects.filter(achieved_on=None).count(), 1)

    def test_even_the_admin_does_not_see(self):
        FamilyMember.objects.filter(user=self.user).update(role="ADMIN")
        self.assertEqual(self.client.get(f"{DREAMS}{self.hidden.id}/").status_code, 404)

    def test_private_dream_does_not_change_family_numbers(self):
        self.assertEqual(
            {item.value for title, items in get_panel(self.family.id, TODAY)
             for item in items if title in ("Nossa vida", "Nosso crescimento")},
            {""},
        )

    def test_shared_note_hides_the_private_dream_it_helps(self):
        self.note.shared_family_id = self.family.id
        self.note.save()
        page = self.client.get(MOMENT)
        self.assertContains(page, "Nota do par")
        self.assertNotContains(page, "Sonho do par")
        self.assertEqual(self.client.get(f"{MOMENT}{self.note.id}/editar/").status_code, 404)

    def test_dream_of_another_family_is_404(self):
        foreign = self.dream(family_id=self.other.id)
        self.assertEqual(self.client.get(f"{DREAMS}{foreign.id}/").status_code, 404)

    def test_note_cannot_point_to_a_hidden_dream(self):
        page = self.client.post(
            MOMENT,
            {
                "action": "create_note", "family_id": str(self.family.id),
                "token": str(uuid.uuid4()), "kind": "RISK", "text": "x",
                "dream": str(self.hidden.id),
            },
        )
        self.assertContains(page, "Sonho não encontrado.")

    def test_who_leaves_keeps_own_items_and_stops_sharing(self):
        self.note.shared_family_id = self.family.id
        self.note.save()
        shared = self.dream(title="Fica na família")
        FamilyMember.objects.filter(user=self.partner).delete()
        self.assertNotContains(self.client.get(MOMENT), "Nota do par")
        self.assertContains(self.client.get(DREAMS), "Fica na família")
        self.hidden.refresh_from_db()
        self.assertEqual(self.hidden.owner, self.partner)
        self.client.force_login(self.partner)
        self.assertNotEqual(self.client.get(f"{DREAMS}{shared.id}/").status_code, 200)


class ViewerTests(DreamTestCase):
    def setUp(self):
        super().setUp()
        self.shared = self.dream()
        self.view_as_viewer()

    def test_family_dream_is_read_only(self):
        page = self.client.get(f"{DREAMS}{self.shared.id}/")
        self.assertNotContains(page, "Nova etapa")
        self.assertNotContains(page, "Sonho realizado")
        self.assertEqual(self.act(self.shared, "achieve").status_code, 403)
        self.assertEqual(self.post_step(self.shared).status_code, 403)
        for page in ("editar", "excluir"):
            url = f"{DREAMS}{self.shared.id}/{page}/"
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_own_dream_and_note_are_allowed(self):
        self.post_dream(title="Meu")
        self.assertTrue(Dream.objects.get(title="Meu").is_private)
        self.post_dream(title="Outro", scope="family")
        self.post_dream(title="Outro", goal="nova", amount="5,00")
        self.assertFalse(Dream.objects.filter(title="Outro").exists())
        self.assertFalse(FinancialGoal.objects.exists())


class LifeLineTests(DreamTestCase):
    def line(self):
        return get_life_line(self.user, self.family.id, TODAY)

    def test_chapters_in_order_with_ages(self):
        self.dream(target_year=2057)
        self.dream(title="Antigo", target_year=2024)
        self.dream(title="Feito", target_year=2030, achieved_on=date(2025, 5, 1))
        Liability.objects.create(
            family_id=self.family.id, name="Carro", type="OTHER",
            original_amount=900, outstanding_balance=0, settled_on=date(2024, 3, 2),
        )
        LifeProfile.objects.create(user=self.user, birth_year=1990)
        line = self.line()
        self.assertEqual([c.year for c in line.past], [2024, 2025])
        self.assertEqual([c.year for c in line.future], [2027, 2057])
        self.assertEqual(line.future[-1].ages[0][1], 67)
        self.assertEqual([d.title for d in line.late], ["Antigo"])
        self.assertContains(self.client.get(LINE), "Dívida quitada: Carro")

    def test_goal_of_an_achieved_dream_counts_once(self):
        goal = self.goal(reached_on=date(2025, 4, 1))
        self.assertEqual(len(self.line().past[0].achievements), 1)
        self.dream(goal_id=goal.id, achieved_on=date(2025, 5, 1))
        self.assertEqual(
            [text for _, text in self.line().past[0].achievements], ["Sonho realizado: Casa"]
        )

    def test_late_step_stays_as_next(self):
        DreamStep.objects.create(dream=self.dream(), name="Atrás", target_year=2024)
        self.assertEqual([s.name for s in self.line().current.steps], ["Atrás"])

    def test_birth_year(self):
        self.client.post(LINE, {"birth_year": "1990"})
        self.assertEqual(LifeProfile.objects.get().birth_year, 1990)
        self.assertContains(self.client.post(LINE, {"birth_year": "2090"}), "Confira o ano")
        self.client.post(LINE, {"birth_year": ""})
        self.assertFalse(LifeProfile.objects.exists())


class MomentAndEntryTests(DreamTestCase):
    def test_note_is_private_until_shared(self):
        data = {
            "action": "create_note", "family_id": str(self.family.id),
            "token": str(uuid.uuid4()), "kind": "STRENGTH", "text": "Paciência",
        }
        for _ in range(2):
            self.assertRedirects(self.client.post(MOMENT, data), MOMENT)
        note = MomentNote.objects.get()
        self.assertIsNone(note.shared_family_id)
        self.client.post(
            f"{MOMENT}{note.id}/editar/", {**data, "action": "edit_note", "shared": "family"}
        )
        self.client.force_login(self.partner)
        self.assertContains(self.client.get(MOMENT), "Paciência")

    def test_home_shows_the_nearest_dream(self):
        self.assertContains(self.client.get("/app/"), reverse("web:app_dreams"))
        self.dream(title="Longe", target_year=2050)
        near = self.dream(title="Perto", target_year=2028)
        DreamStep.objects.create(dream=near, name="Primeiro passo", target_year=2027)
        page = self.client.get("/app/")
        self.assertContains(page, "Perto")
        self.assertContains(page, "Primeiro passo")
        self.assertNotContains(page, "Longe")

    def test_empty_panel(self):
        self.assertContains(self.client.get(PANEL), "Ainda sem dados")

    def test_no_technical_acronyms(self):
        for url in (DREAMS, MOMENT, LINE, PANEL):
            main = self.client.get(url).content.decode().split("<main")[1]
            for word in ("SWOT", "BSC", "KPI"):
                self.assertNotIn(word, main)
