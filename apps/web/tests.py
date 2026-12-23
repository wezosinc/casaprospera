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
