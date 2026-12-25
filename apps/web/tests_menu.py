import re
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.accounts.models import Account
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.ledger.models import Transaction
from apps.planning.services import upsert_budget
from apps.wealth.models import FinancialGoal
from apps.web.tests_cards import CardTestCase

PLANNING, CATEGORIES = "/app/planejamento/", "/app/categorias/"
ITEMS = ("/app/", "/app/lancamentos/", "/app/contas/", PLANNING)


class MenuTests(CardTestCase):
    def header(self, path="/app/"):
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        return page.text.split("<header", 1)[1].split("</header>", 1)[0]

    def invite(self, name="Casa da Praia"):
        other = get_user_model().objects.create_user("dono-da-praia")
        return FamilyInvitation.objects.create(
            family=Family.objects.create(name=name),
            email=self.user.email or self.user.username,
            invited_by=other,
        )

    def test_every_old_destination_is_still_reachable(self):
        found, pending = set(), ["/app/"]
        while pending:
            path = pending.pop()
            if path in found:
                continue
            found.add(path)
            html = self.client.get(path).text
            for link in re.findall(r'(?:href|action)="(/(?:app|suite|gestor)/[^"?#]*)', html):
                if "/logout/" in link or "/trocar/" in link:
                    found.add(link)
                elif not re.search(r"[0-9a-f]{8}-", link):
                    pending.append(link)
        old = {
            "/app/", "/app/lancamentos/", "/app/contas/", CATEGORIES,
            "/app/familia/", "/app/logout/", "/suite/", "/gestor/",
        }
        self.assertLessEqual(old, found)
        self.assertIn(settings.DISCUSSIONS_URL, self.header())

    def test_the_section_is_marked_on_inner_pages(self):
        self.buy()
        tx = Transaction.objects.get()
        for path, item, value in (
            ("/app/", "/app/", "page"),
            (f"/app/lancamentos/{tx.id}/editar/", "/app/lancamentos/", "true"),
            (f"/app/lancamentos/{tx.id}/excluir/", "/app/lancamentos/", "true"),
            (f"/app/contas/{self.checking.id}/remover/", "/app/contas/", "true"),
            (PLANNING, PLANNING, "page"),
            (CATEGORIES, PLANNING, "true"),
            (f"/app/categorias/{self.category.id}/remover/", PLANNING, "true"),
        ):
            with self.subTest(path=path):
                marked = re.findall(
                    r'href="([^"]+)"[^>]*aria-current="(\w+)"', self.header(path)
                )
                self.assertEqual(marked, [(item, value)])

    def test_new_transaction_options_open_the_form_ready(self):
        for key, tx_type, account in (
            ("despesa", "EXPENSE", None),
            ("receita", "INCOME", None),
            ("cartao", "EXPENSE", self.card.id),
        ):
            with self.subTest(key=key):
                url = f"/app/lancamentos/?novo={key}"
                self.assertIn(f'href="{url}#novo"', self.header())
                page = self.client.get(url)
                self.assertContains(page, 'id="novo"')
                form = page.context["form"]
                self.assertEqual(form["tx_type"].value(), tx_type)
                if account:
                    self.assertEqual(form["account_id"].value(), account)
        self.assertEqual(self.client.get("/app/lancamentos/?novo=x").status_code, 200)
        Account.objects.filter(id=self.card.id).update(is_active=False)
        self.assertNotIn("novo=cartao", self.header())

    def test_viewer_has_the_items_but_cannot_post(self):
        viewer = self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)
        for path in (*ITEMS, CATEGORIES, "/app/familia/"):
            with self.subTest(path=path):
                header = self.header(path)
                self.assertNotIn("novo=", header)
                self.assertIn("Somente leitura", header)
                for item in ITEMS:
                    self.assertIn(f'href="{item}"', header)

    def test_person_without_family(self):
        FamilyMember.objects.all().delete()
        invitation = self.invite()
        for path in ("/app/", "/app/familia/"):
            header = self.header(path)
            self.assertNotIn("novo=", header)
            self.assertIn(f"/app/convite/{invitation.token}/", header)
        self.assertRedirects(self.client.get(PLANNING), "/app/familia/")

    def test_pending_invitation_is_noticeable_on_every_page(self):
        self.assertNotIn("is-alert", self.header())
        invitation = self.invite("<b>Praia</b>")
        for path in (*ITEMS, CATEGORIES):
            header = self.header(path)
            self.assertIn("is-alert", header)
            self.assertIn(f"/app/convite/{invitation.token}/", header)
            self.assertNotIn("<b>Praia", header)

    def test_long_names_are_shown_in_full_inside_the_menu(self):
        name = "Família " + "Muito Comprida " * 7
        Family.objects.filter(id=self.family.id).update(name=name.strip())
        self.assertIn(f"<strong>{name.strip()}</strong>", self.header())


class PlanningTests(CardTestCase):
    def test_budget_and_goals_of_the_current_family(self):
        today = timezone.localdate()
        month = date(today.year, today.month, 1)
        self.assertContains(self.client.get(PLANNING), "Nenhum orçamento definido")
        self.buy(competence_date=today.isoformat(), amount="300,00")
        for planned, text in (
            ("500", "Restam R$\u00a0200,00"),
            ("250", "Passou R$\u00a050,00"),
        ):
            upsert_budget(
                family_id=self.family.id,
                reference_month=month,
                category_id=self.category.id,
                planned_amount=Decimal(planned),
            )
            self.assertContains(self.client.get(PLANNING), text)
        FinancialGoal.objects.create(
            family_id=self.family.id, name="Viagem", target_amount=1000
        )
        other = Family.objects.create(name="Outra")
        FinancialGoal.objects.create(
            family_id=other.id, name="Meta de outra família", target_amount=1
        )
        page = self.client.get(PLANNING)
        self.assertContains(page, "Viagem")
        self.assertNotContains(page, "Meta de outra família")
