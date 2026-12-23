from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.governance.models import Family, FamilyInvitation, FamilyMember


class WebRegisterTests(TestCase):
    def test_register_creates_user_family_and_logs_in(self):
        res = self.client.post(
            "/app/criar-conta/",
            data={
                "first_name": "Rodrigo",
                "last_name": "Silva",
                "email": "rodrigo@example.com",
                "family_name": "Família Silva",
                "password": "secret123",
                "confirm_password": "secret123",
            },
        )
        self.assertRedirects(res, "/app/")

        User = get_user_model()
        user = User.objects.get(username="rodrigo@example.com")
        self.assertTrue(Family.objects.filter(name="Família Silva").exists())
        self.assertTrue(
            FamilyMember.objects.filter(
                user=user, role=FamilyMember.Role.ADMIN
            ).exists()
        )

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
        res = self.client.get(f"/app/convite/{inv.token}/")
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
