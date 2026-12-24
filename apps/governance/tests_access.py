from datetime import date, timedelta
from decimal import Decimal
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Account, CreditCardConfig
from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.ledger.models import Transaction
from apps.ledger.services import get_or_create_statement_for_date
from apps.web.testing import FamilyFormClient

Role = FamilyMember.Role


class AccessTestCase(TestCase):
    def setUp(self):
        self.family, self.admin = self._family("dona@example.com")
        self.other_family, self.stranger = self._family("estranho@example.com")
        self.member = self._user("membro@example.com", self.family, Role.MEMBER)
        self.viewer = self._user("leitor@example.com", self.family, Role.VIEWER)
        self.account, self.category = self._data(self.family)
        self.other_account, self.other_category = self._data(self.other_family)

    def _user(self, email, family, role):
        user = get_user_model().objects.create_user(username=email, email=email)
        FamilyMember.objects.create(
            family=family, user=user, role=role, display_name=email
        )
        return user

    def _family(self, email):
        family = Family.objects.create(name=email)
        return family, self._user(email, family, Role.ADMIN)

    def _data(self, family):
        account = Account.objects.create(
            family_id=family.id, name="Conta", type="CHECKING"
        )
        group = CategoryGroup.objects.create(
            family_id=family.id, name="Moradia", dimension="EXPENSE"
        )
        return account, Category.objects.create(group=group, name="Luz")

    def member_id(self, user):
        return str(user.family_memberships.get().id)


class ApiAccessTests(AccessTestCase):
    def post(self, path, data):
        return self.client.post(f"/api{path}", data, content_type="application/json")

    def write_requests(self, user):
        """Uma chamada válida para cada endpoint de escrita na família."""
        fam, acc = str(self.family.id), str(self.account.id)
        cat, author = str(self.category.id), self.member_id(user)
        target = Account.objects.create(
            family_id=self.family.id, name="Poupança", type="SAVINGS"
        )
        card = Account.objects.create(
            family_id=self.family.id, name="Cartão", type="CREDIT_CARD"
        )
        CreditCardConfig.objects.create(account=card, closing_day=10, due_day=17)
        statement = get_or_create_statement_for_date(
            account_id=card.id, purchase_date=date(2026, 12, 5)
        )
        splits = [{"category_id": cat, "amount": "10.00"}]
        base = {"family_id": fam, "created_by_member_id": author}
        # A compra parcelada vem antes para que a fatura tenha valor a pagar.
        return [
            ("/accounts/", {"family_id": fam, "name": "Nova", "type": "WALLET"}),
            ("/catalog/groups", {"family_id": fam, "name": "G", "dimension": "EXPENSE"}),
            ("/catalog/categories", {"group_id": str(self.category.group_id), "name": "C"}),
            ("/ledger/transactions", {
                **base, "type": "EXPENSE", "account_id": acc, "description": "x",
                "total_amount": "10.00", "competence_date": "2026-12-01", "splits": splits,
            }),
            ("/ledger/transfers", {
                **base, "from_account_id": acc, "to_account_id": str(target.id),
                "description": "x", "amount": "5.00", "competence_date": "2026-12-01",
            }),
            ("/ledger/credit-card/installments", {
                **base, "card_account_id": str(card.id), "description": "x",
                "total_amount": "10.00", "total_installments": 1,
                "purchase_date": "2026-12-05", "splits": splits,
            }),
            (f"/ledger/credit-card/statements/{statement.id}/pay", {
                **base, "from_account_id": acc, "payment_date": "2026-12-17",
            }),
            ("/planning/budgets", {
                "family_id": fam, "reference_month": "2026-12-01",
                "category_id": cat, "planned_amount": "10.00",
            }),
            ("/integrations/rules", {"family_id": fam, "pattern": "x", "category_id": cat}),
            ("/integrations/import/csv", {
                **base, "account_id": acc, "fallback_category_id": cat, "filename": "x.csv",
                "csv_content": "date,description,amount\n2026-12-01,x,-1.00\n",
            }),
            ("/wealth/assets", {
                "family_id": fam, "name": "x", "type": "OTHER", "current_value": "1.00",
            }),
            ("/wealth/liabilities", {
                "family_id": fam, "name": "x", "type": "OTHER",
                "original_amount": "1.00", "outstanding_balance": "1.00",
            }),
            ("/wealth/goals", {"family_id": fam, "name": "x", "target_amount": "1.00"}),
            ("/wealth/policies", {
                "family_id": fam, "name": "x", "type": "OTHER",
                "coverage_amount": "1.00", "monthly_premium": "1.00",
            }),
        ]

    def assert_writes(self, user, expected):
        self.client.force_login(user)
        for path, data in self.write_requests(user):
            with self.subTest(path=path):
                res = self.post(path, data)
                self.assertIn(res.status_code, expected, res.content)

    def assert_reads(self, user, expected):
        self.client.force_login(user)
        fam = self.family.id
        for path in (
            f"/governance/families/{fam}/members",
            f"/accounts/?family_id={fam}",
            f"/accounts/cash-overview?family_id={fam}",
            f"/catalog/groups?family_id={fam}",
            f"/catalog/categories?family_id={fam}",
            f"/ledger/accounts/{self.account.id}/balance",
            f"/ledger/cash-flow?family_id={fam}&start_date=2026-12-01&end_date=2026-12-31",
            f"/ledger/commitments?family_id={fam}",
            f"/planning/budgets/vs-actual?family_id={fam}&reference_month=2026-12-01",
            f"/wealth/net-worth?family_id={fam}",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(f"/api{path}").status_code, expected)

    def test_stranger_cannot_read(self):
        self.assert_reads(self.stranger, 404)

    def test_stranger_cannot_write(self):
        self.assert_writes(self.stranger, {404})
        self.assertFalse(Transaction.objects.exists())

    def test_docs_are_restricted_to_staff_outside_debug(self):
        staff = get_user_model().objects.create_user(username="equipe", is_staff=True)
        for path in ("/api/docs", "/api/openapi.json"):
            with self.subTest(path=path):
                self.client.logout()
                login = f"/admin/login/?next={path}"
                self.assertRedirects(self.client.get(path), login)
                self.client.force_login(self.admin)
                self.assertRedirects(
                    self.client.get(path), login, fetch_redirect_response=False
                )
                self.client.force_login(staff)
                self.assertEqual(self.client.get(path).status_code, 200)
                self.client.logout()
                with self.settings(DEBUG=True):
                    self.assertEqual(self.client.get(path).status_code, 200)

        self.assertNotContains(self.client.get("/suite/"), "/api/docs")
        self.client.force_login(staff)
        self.assertContains(self.client.get("/suite/"), "/api/docs")

    def test_viewer_reads_but_cannot_write(self):
        self.assert_reads(self.viewer, 200)
        self.assert_writes(self.viewer, {403})
        self.assertFalse(Transaction.objects.exists())

    def test_member_can_read_and_write(self):
        self.assert_reads(self.member, 200)
        self.assert_writes(self.member, {200, 201})

    def test_references_must_belong_to_family(self):
        self.client.force_login(self.member)
        valid = {
            "family_id": str(self.family.id),
            "type": "EXPENSE",
            "account_id": str(self.account.id),
            "description": "x",
            "total_amount": "10.00",
            "competence_date": "2026-12-01",
            "created_by_member_id": self.member_id(self.member),
            "splits": [{"category_id": str(self.category.id), "amount": "10.00"}],
        }
        foreign_split = {"category_id": str(self.other_category.id), "amount": "10.00"}
        foreign_responsible = {
            **valid["splits"][0],
            "responsible_member_id": self.member_id(self.stranger),
        }
        for change in (
            {"account_id": str(self.other_account.id)},
            {"splits": [foreign_split]},
            {"splits": [foreign_responsible]},
            {"created_by_member_id": self.member_id(self.admin)},
        ):
            with self.subTest(change=change):
                res = self.post("/ledger/transactions", {**valid, **change})
                self.assertEqual(res.status_code, 400)
        self.assertFalse(Transaction.objects.exists())

    def test_only_admin_invites_and_nobody_joins_without_accepting(self):
        path = f"/governance/families/{self.family.id}/members"
        new = get_user_model().objects.create_user(username="novo@example.com")
        data = {"email": "Novo@example.com", "role": "MEMBER"}
        for user, status in ((self.stranger, 404), (self.viewer, 403), (self.member, 403)):
            self.client.force_login(user)
            self.assertEqual(self.post(path, data).status_code, status)
        self.client.force_login(self.admin)
        for bad in ({"role": "X"}, {"email": "x"}):
            self.assertEqual(self.post(path, {**data, **bad}).status_code, 400)
        res = self.post(path, data)
        self.assertEqual(res.status_code, 201)
        self.assertFalse(new.family_memberships.exists())

        # A resposta não revela se o e-mail tem conta.
        unknown = self.post(path, {**data, "email": "ninguem@example.com"})
        self.assertEqual(unknown.status_code, 201)
        self.assertEqual(unknown.json().keys(), res.json().keys())
        # A inclusão direta por id de usuário deixou de existir.
        res = self.post(path, {"user_id": new.id, "display_name": "Novo"})
        self.assertEqual(res.status_code, 422)
        self.assertFalse(new.family_memberships.exists())

        token = FamilyInvitation.objects.get(email="novo@example.com").token
        self.client.force_login(new)
        self.client.post(f"/app/convite/{token}/")
        self.assertEqual(new.family_memberships.get().role, Role.MEMBER)


class WebAccessTests(AccessTestCase):
    client_class = FamilyFormClient

    def tx_data(self, **changes):
        return {
            "action": "create_tx",
            "tx_type": "EXPENSE",
            "account_id": str(self.account.id),
            "category_id": str(self.category.id),
            "amount": "10.00",
            "description": "x",
            "competence_date": "2026-12-01",
            **changes,
        }

    def invite(self, email="convidado@example.com", role=Role.MEMBER):
        return self.client.post(
            "/app/familia/",
            {
                "action": "invite_member",
                "family_id": str(self.family.id),
                "email": email,
                "role": role,
            },
        )

    def test_viewer_sees_pages_without_forms_and_cannot_post(self):
        self.client.force_login(self.viewer)
        for path, data in (
            ("/app/lancamentos/", self.tx_data()),
            ("/app/contas/", {"action": "create_account", "name": "x"}),
            ("/app/categorias/", {"action": "create_group", "name": "x"}),
        ):
            with self.subTest(path=path, action=data["action"]):
                page = self.client.get(path)
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, 'name="action"')
                self.assertEqual(self.client.post(path, data).status_code, 403)
        self.assertFalse(Transaction.objects.exists())
        remove = f"/app/contas/{self.account.id}/remover/"
        self.assertEqual(self.client.get(remove).status_code, 403)
        self.assertEqual(self.client.post(remove).status_code, 403)
        self.account.refresh_from_db()
        self.assertTrue(self.account.is_active)

    def test_member_cannot_use_foreign_account_or_category(self):
        self.client.force_login(self.member)
        for change in (
            {"account_id": str(self.other_account.id)},
            {"category_id": str(self.other_category.id)},
        ):
            self.client.post("/app/lancamentos/", self.tx_data(**change))
        self.assertFalse(Transaction.objects.exists())
        self.client.post("/app/lancamentos/", self.tx_data())
        self.assertEqual(Transaction.objects.get().total_amount, Decimal("10.00"))

    def test_only_admin_invites_and_sees_invitation_links(self):
        for user, status in ((self.stranger, 404), (self.viewer, 403), (self.member, 403)):
            self.client.force_login(user)
            self.assertEqual(self.invite().status_code, status)
        self.assertFalse(FamilyInvitation.objects.exists())

        self.client.force_login(self.admin)
        self.assertContains(self.invite(role="X"), "Papel inválido")
        self.assertFalse(FamilyInvitation.objects.exists())
        self.invite()
        token = str(FamilyInvitation.objects.get().token)
        self.assertContains(self.client.get("/app/familia/"), token)
        self.client.force_login(self.viewer)
        self.assertNotContains(self.client.get("/app/familia/"), token)

    def test_invitation_only_works_for_invited_email(self):
        guest = get_user_model().objects.create_user(
            username="convidado@example.com", email="Convidado@Example.com"
        )
        invitation = FamilyInvitation.objects.create(
            family=self.family,
            email="convidado@example.com",
            token=uuid.uuid4(),
            invited_by=self.admin,
        )
        path = f"/app/convite/{invitation.token}/"

        self.client.force_login(self.stranger)
        for method in (self.client.get, self.client.post):
            self.assertContains(
                method(path), "enviado para outro e-mail", status_code=403
            )
        self.assertFalse(self.family.members.filter(user=self.stranger).exists())

        self.client.force_login(guest)
        # Abrir o link não basta: é preciso confirmar.
        self.assertContains(self.client.get(path), "Aceitar convite")
        self.assertFalse(self.family.members.filter(user=guest).exists())
        self.assertRedirects(self.client.post(path), "/app/")
        self.assertTrue(self.family.members.filter(user=guest).exists())
        self.assertEqual(self.client.post(path).status_code, 404)

    def test_joining_another_family_keeps_the_current_one(self):
        for index in range(5):
            family = Family.objects.create(name=f"Nova {index}")
            FamilyMember.objects.create(
                family=family, user=self.member, role=Role.ADMIN, display_name="x"
            )
        self.client.force_login(self.member)
        self.client.post(
            "/app/contas/",
            {"action": "create_account", "name": "Minha", "type": "CHECKING"},
        )
        self.assertEqual(Account.objects.get(name="Minha").family_id, self.family.id)
        self.assertContains(self.client.get("/app/"), f"<h2>{self.family.name}</h2>")

    def pending_invitation(self, age=timedelta()):
        invitation = FamilyInvitation.objects.create(
            family=self.family, email="estranho@example.com", invited_by=self.admin
        )
        FamilyInvitation.objects.filter(id=invitation.id).update(
            created_at=timezone.now() - age
        )
        return invitation

    def test_invitation_expires_after_seven_days(self):
        self.client.force_login(self.stranger)
        almost = self.pending_invitation(timedelta(days=6, hours=23))
        res = self.client.get(f"/app/convite/{almost.token}/")
        self.assertContains(res, "Válido até")

        expired = self.pending_invitation(timedelta(days=7))
        for method in (self.client.get, self.client.post):
            res = method(f"/app/convite/{expired.token}/")
            self.assertContains(res, "Este convite expirou", status_code=403)
        self.assertFalse(self.family.members.filter(user=self.stranger).exists())

        self.client.force_login(self.admin)
        page = self.client.get("/app/familia/")
        self.assertContains(page, "Expirado")
        self.assertContains(page, str(almost.token))
        self.assertNotContains(page, str(expired.token))

    def test_only_admin_of_the_family_cancels_pending_invitation(self):
        invitation = self.pending_invitation()
        data = {"action": "cancel_invitation", "invitation_id": str(invitation.id)}
        for user, status in ((self.stranger, 404), (self.viewer, 403), (self.member, 403)):
            self.client.force_login(user)
            res = self.client.post("/app/familia/", data)
            self.assertEqual(res.status_code, status)
        self.assertTrue(FamilyInvitation.objects.exists())

        self.client.force_login(self.admin)
        res = self.client.post("/app/familia/", {**data, "invitation_id": "x"})
        self.assertContains(res, "Convite inválido")
        self.assertContains(self.client.post("/app/familia/", data), "Convite cancelado")
        self.assertFalse(FamilyInvitation.objects.exists())
        self.client.force_login(self.stranger)
        res = self.client.post(f"/app/convite/{invitation.token}/")
        self.assertEqual(res.status_code, 404)

        accepted = self.pending_invitation()
        FamilyInvitation.objects.update(accepted_at=timezone.now())
        self.client.force_login(self.admin)
        res = self.client.post(
            "/app/familia/", {**data, "invitation_id": str(accepted.id)}
        )
        self.assertEqual(res.status_code, 404)
