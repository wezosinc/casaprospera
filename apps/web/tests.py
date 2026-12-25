from datetime import datetime, timezone
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.governance.models import Family, FamilyInvitation, FamilyMember
from apps.web.testing import FamilyFormClient


class WebAppTests(TestCase):
    client_class = FamilyFormClient

    def test_create_family_and_accept_invite(self):
        User = get_user_model()
        owner = User.objects.create_user(username="owner@example.com", password="123")
        guest = User.objects.create_user(username="guest@example.com", password="123")

        self.client.force_login(owner)
        self.client.post(
            "/app/familia/",
            data={"action": "create_family", "family_name": "Casa Nova"},
        )
        fam = Family.objects.get(name="Casa Nova")

        self.client.post(
            "/app/familia/",
            data={
                "action": "invite_member",
                "family_id": str(fam.id),
                "email": "guest@example.com",
                "role": FamilyMember.Role.MEMBER,
            },
        )
        inv = FamilyInvitation.objects.get(family=fam, email="guest@example.com")

        self.client.force_login(guest)
        res = self.client.post(f"/app/convite/{inv.token}/")
        self.assertRedirects(res, "/app/")
        self.assertTrue(
            FamilyMember.objects.filter(family=fam, user=guest).exists()
        )

    def test_app_crud_account_category_and_transaction(self):
        User = get_user_model()
        user = User.objects.create_user(username="crud@example.com", password="123")
        fam = Family.objects.create(name="CRUD Family")
        FamilyMember.objects.create(
            family=fam, user=user, role=FamilyMember.Role.ADMIN, display_name="User"
        )
        self.client.force_login(user)

        self.client.post(
            "/app/contas/",
            data={
                "action": "create_account",
                "name": "Nubank",
                "type": "CHECKING",
                "initial_balance": "500.00",
            },
        )
        self.client.post(
            "/app/categorias/",
            data={"action": "create_group", "name": "Moradia", "dimension": "EXPENSE"},
        )
        from apps.accounts.models import Account
        from apps.catalog.models import CategoryGroup

        acc = Account.objects.get(family_id=fam.id, name="Nubank")
        grp = CategoryGroup.objects.get(family_id=fam.id, name="Moradia")

        self.client.post(
            "/app/categorias/",
            data={
                "action": "create_category",
                "group_id": str(grp.id),
                "name": "Luz",
            },
        )
        from apps.catalog.models import Category

        cat = Category.objects.get(group=grp, name="Luz")
        res = self.client.post(
            "/app/lancamentos/",
            data={
                "action": "create_tx",
                "tx_type": "EXPENSE",
                "account_id": str(acc.id),
                "category_id": str(cat.id),
                "amount": "120.00",
                "description": "Conta de Luz",
                "competence_date": "2026-12-23",
            },
        )
        self.assertEqual(res.status_code, 200)
        from apps.ledger.models import Transaction

        self.assertTrue(
            Transaction.objects.filter(
                family_id=fam.id, description="Conta de Luz"
            ).exists()
        )

    def test_brazilian_and_invalid_amounts_in_forms(self):
        from apps.accounts.models import Account
        from apps.catalog.models import Category, CategoryGroup
        from apps.ledger.models import Transaction

        user = get_user_model().objects.create_user(username="br@example.com")
        fam = Family.objects.create(name="BR")
        FamilyMember.objects.create(
            family=fam, user=user, role=FamilyMember.Role.ADMIN, display_name="BR"
        )
        self.client.force_login(user)

        account = {"action": "create_account", "name": "Conta", "type": "CHECKING"}
        res = self.client.post("/app/contas/", {**account, "initial_balance": "abc"})
        self.assertContains(res, "Valor inválido")
        self.assertFalse(Account.objects.exists())
        self.client.post("/app/contas/", {**account, "initial_balance": "1.234,56"})
        acc = Account.objects.get()
        self.assertEqual(str(acc.initial_balance), "1234.56")

        group = CategoryGroup.objects.create(
            family_id=fam.id, name="G", dimension="EXPENSE"
        )
        tx = {
            "action": "create_tx",
            "tx_type": "EXPENSE",
            "account_id": str(acc.id),
            "category_id": str(Category.objects.create(group=group, name="C").id),
            "description": "Compra",
            "competence_date": "2026-12-23",
        }
        res = self.client.post("/app/lancamentos/", {**tx, "amount": "abc"})
        self.assertContains(res, "Valor inválido")
        self.assertFalse(Transaction.objects.exists())
        self.client.post("/app/lancamentos/", {**tx, "amount": "1.234,56"})
        self.assertEqual(str(Transaction.objects.get().total_amount), "1234.56")

    def test_suggested_date_follows_sao_paulo_time(self):
        from apps.accounts.models import Account
        from apps.catalog.models import Category, CategoryGroup

        user = get_user_model().objects.create_user(username="hora@example.com")
        fam = Family.objects.create(name="Hora")
        FamilyMember.objects.create(
            family=fam, user=user, role=FamilyMember.Role.ADMIN, display_name="H"
        )
        Account.objects.create(family_id=fam.id, name="Conta", type="CHECKING")
        group = CategoryGroup.objects.create(
            family_id=fam.id, name="G", dimension="EXPENSE"
        )
        Category.objects.create(group=group, name="C")

        late_evening = datetime(2026, 12, 25, 1, 0, tzinfo=timezone.utc)
        with mock.patch("django.utils.timezone.now", return_value=late_evening):
            self.client.force_login(user)
            res = self.client.get("/app/lancamentos/")
        self.assertContains(res, 'value="2026-12-24"')

    def test_help_link_on_public_and_logged_in_pages(self):
        link = f'href="{settings.DISCUSSIONS_URL}" target="_blank" rel="noopener noreferrer"'
        user = get_user_model().objects.create_user(username="ajuda@example.com")
        for path in ("/suite/", "/app/login/"):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), link)
        self.client.force_login(user)
        for path in ("/app/", "/gestor/"):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), link)

    def test_direct_login_opens_the_portal(self):
        get_user_model().objects.create_user(username="direto", password="123")
        data = {"username": "direto", "password": "123", "next": ""}
        for url, target in (("/app/login/", "/app/"), ("/gestor/login/", "/gestor/")):
            with self.subTest(url=url):
                self.assertRedirects(self.client.post(url, data), target)
