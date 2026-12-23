from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.governance.models import Family, FamilyMember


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
