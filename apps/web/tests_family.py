from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.accounts.models import Account
from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.governance.services import get_current_family
from apps.ledger.models import Transaction

SWITCH = "/app/familia/trocar/"
STALE = "Você trocou de família em outra aba"
Role = FamilyMember.Role


class FamilySwitcherTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("ana@example.com")
        self.own = self.family("Casa da Ana", Role.ADMIN)
        self.shared = self.family("Família Souza", Role.VIEWER)
        self.foreign = self.family("Alheia", None)
        self.client.force_login(self.user)

    def family(self, name, role):
        family = Family.objects.create(name=name)
        if role:
            FamilyMember.objects.create(
                family=family, user=self.user, role=role, display_name="Ana"
            )
        family.account = Account.objects.create(
            family_id=family.id, name=f"Conta {name}", type="CHECKING"
        )
        group = CategoryGroup.objects.create(
            family_id=family.id, name=f"Grupo {name}", dimension="EXPENSE"
        )
        family.category = Category.objects.create(group=group, name="C")
        Transaction.objects.create(
            family_id=family.id,
            type="EXPENSE",
            description=f"Compra {name}",
            total_amount=1,
            competence_date="2026-12-01",
            created_by_member_id=family.id,
        )
        return family

    def switch(self, family, **extra):
        return self.client.post(SWITCH, {"family_id": str(family.id), **extra})

    def assertShows(self, shown, hidden):
        for path, prefix in (
            ("/app/", "Conta"),
            ("/app/contas/", "Conta"),
            ("/app/categorias/", "Grupo"),
            ("/app/lancamentos/", "Compra"),
        ):
            with self.subTest(path=path):
                page = self.client.get(path)
                self.assertContains(page, f"{prefix} {shown.name}")
                self.assertNotContains(page, f"{prefix} {hidden.name}")
                self.assertContains(
                    page, f'<option value="{shown.id}" selected>', html=False
                )

    def test_oldest_is_default_and_switching_changes_every_page(self):
        self.assertShows(self.own, self.shared)
        self.assertRedirects(self.switch(self.shared), "/app/")
        self.assertShows(self.shared, self.own)
        self.assertRedirects(self.switch(self.own), "/app/")
        self.assertShows(self.own, self.shared)

    def test_choice_survives_logout(self):
        self.switch(self.shared)
        self.client.logout()
        self.client.force_login(self.user)
        self.assertShows(self.shared, self.own)

    def test_switch_is_restricted(self):
        self.assertEqual(self.switch(self.foreign).status_code, 404)
        self.assertEqual(
            self.client.post(SWITCH, {"family_id": "x"}).status_code, 404
        )
        self.assertEqual(self.client.post(SWITCH).status_code, 404)
        self.assertEqual(self.client.get(SWITCH).status_code, 405)
        self.assertEqual(get_current_family(self.user), self.own)
        self.client.logout()
        self.assertIn("/app/login/", self.switch(self.shared).url)

    def test_only_internal_next_is_followed(self):
        res = self.switch(self.shared, next="/app/contas/")
        self.assertRedirects(res, "/app/contas/")
        for url in ("https://mau.example/", "//mau.example/", "javascript:alert(1)"):
            with self.subTest(url=url):
                self.assertRedirects(self.switch(self.shared, next=url), "/app/")

    def test_role_follows_selected_family(self):
        page = self.client.get("/app/contas/")
        self.assertContains(page, "Administrador")
        self.assertContains(page, "create_account")
        self.switch(self.shared)
        page = self.client.get("/app/contas/")
        self.assertContains(page, "Visualizador")
        self.assertNotContains(page, "create_account")
        data = {
            "action": "create_account",
            "name": "Nova",
            "type": "CHECKING",
            "family_id": str(self.shared.id),
        }
        self.assertEqual(self.client.post("/app/contas/", data).status_code, 403)
        self.assertFalse(Account.objects.filter(name="Nova").exists())

    def test_accepting_invitation_selects_the_family(self):
        invitation = FamilyInvitation.objects.create(
            family=self.foreign,
            email="ana@example.com",
            invited_by=get_user_model().objects.create_user("dono"),
        )
        res = self.client.post(f"/app/convite/{invitation.token}/", follow=True)
        self.assertContains(res, "Você está agora no núcleo &#x27;Alheia&#x27;")
        self.assertShows(self.foreign, self.own)

    def test_creating_family_keeps_current_one(self):
        res = self.client.post(
            "/app/familia/", {"action": "create_family", "family_name": "Viagem"}
        )
        self.assertContains(res, "escolha-o no menu")
        self.assertContains(res, "Atual", count=1)
        self.assertEqual(get_current_family(self.user), self.own)

    def test_stale_or_missing_family_id_writes_nothing(self):
        FamilyMember.objects.update(role=Role.ADMIN)
        self.switch(self.shared)

        def snapshot():
            return [
                list(model.objects.order_by("pk").values())
                for model in (Account, CategoryGroup, Category, Transaction)
            ]

        before = snapshot()
        own = self.own
        tx = Transaction.objects.get(family_id=own.id)
        forms = [
            ("/app/contas/", {"action": "create_account", "name": "N", "type": "CHECKING"}),
            (f"/app/contas/{own.account.id}/remover/", {}),
            ("/app/contas/", {"action": "configure_card", "account_id": own.account.id}),
            ("/app/contas/", {"action": "pay_statement"}),
            ("/app/categorias/", {"action": "create_group", "name": "N"}),
            ("/app/categorias/", {
                "action": "create_category", "name": "N", "group_id": own.category.group_id,
            }),
            (f"/app/categorias/{own.category.id}/remover/", {}),
            ("/app/lancamentos/", {
                "action": "create_tx", "tx_type": "EXPENSE", "amount": "1,00",
                "account_id": own.account.id, "category_id": own.category.id,
                "description": "N", "competence_date": "2026-12-01",
            }),
            (f"/app/lancamentos/{tx.id}/excluir/", {}),
        ]
        for path, data in forms:
            for family in ({"family_id": own.id}, {}):
                with self.subTest(path=path, data=data, family=family):
                    res = self.client.post(path, {**data, **family}, follow=True)
                    self.assertContains(res, STALE)
        self.assertEqual(snapshot(), before)

    def test_every_family_form_carries_the_family_id(self):
        for path in (
            "/app/contas/",
            "/app/categorias/",
            "/app/lancamentos/",
            "/app/planejamento/",
        ):
            with self.subTest(path=path):
                html = self.client.get(path).text.split("<main", 1)[1]
                self.assertGreater(html.count("<form"), 0)
                self.assertEqual(
                    # Dispensar uma dica vale para a pessoa, e não para a família.
                    html.count('<form method="post"') - html.count("/app/dica/"),
                    html.count(f'name="family_id" value="{self.own.id}"'),
                )

    def test_removed_member_falls_back(self):
        self.switch(self.shared)
        self.shared.members.all().delete()
        page = self.client.get("/app/contas/")
        self.assertContains(page, "<strong>Casa da Ana</strong>")
        self.assertNotContains(page, "Trocar")

    def test_family_name_is_escaped(self):
        Family.objects.update(name="<script>x</script>")
        for path in ("/app/", "/app/familia/"):
            page = self.client.get(path)
            self.assertNotContains(page, "<script>x")
            self.assertContains(page, "&lt;script&gt;x")

    def test_public_pages_do_not_query_families(self):
        self.client.logout()
        with self.assertNumQueries(0):
            self.client.get("/app/login/")
