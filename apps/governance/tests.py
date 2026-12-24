from datetime import date
from decimal import Decimal
import uuid

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.catalog.models import Category, CategoryGroup
from apps.governance.models import (
    AnonymizationLog,
    Family,
    FamilyInvitation,
    FamilyMember,
)
from apps.governance.services import (
    ANONYMIZED_EMAIL,
    anonymize_user,
    mask_email,
    mask_name,
    pseudonymize_id,
)
from apps.ledger.models import Transaction
from apps.ledger.services import SplitInput, record_income_or_expense


class PrivacyLgpdTests(TestCase):
    def test_pseudonymization_helpers(self):
        self.assertEqual(mask_email("rodrigo@example.com"), "r***@e***")
        self.assertEqual(mask_name("Rodrigo Silva"), "R*** S***")
        t1 = pseudonymize_id("membro", 42)
        t2 = pseudonymize_id("membro", 42)
        t3 = pseudonymize_id("familia", 42)
        self.assertEqual(t1, t2)
        self.assertTrue(t1.startswith("membro_"))
        self.assertNotEqual(t1.split("_")[1], t3.split("_")[1])

    def test_anonymize_user_wipes_pii_and_preserves_ledger(self):
        User = get_user_model()
        user = User.objects.create_user(
            username="rodrigo@example.com",
            email="rodrigo@example.com",
            first_name="Rodrigo",
            last_name="Silva",
            password="secret",
        )
        fam = Family.objects.create(name="Família Silva")
        member = FamilyMember.objects.create(
            family=fam,
            user=user,
            role=FamilyMember.Role.ADMIN,
            display_name="Rodrigo",
        )

        grp = CategoryGroup.objects.create(
            family_id=fam.id,
            name="Moradia",
            dimension=CategoryGroup.Dimension.EXPENSE,
        )
        cat = Category.objects.create(group=grp, name="Luz")
        tx = record_income_or_expense(
            family_id=fam.id,
            tx_type=Transaction.Type.EXPENSE,
            account_id=uuid.uuid4(),
            description="Conta de Luz",
            total_amount=Decimal("150.00"),
            competence_date=date(2026, 12, 23),
            created_by_member_id=member.id,
            splits=[SplitInput(category_id=cat.id, amount=Decimal("150.00"))],
        )

        log = anonymize_user(user_id=user.id)

        user.refresh_from_db()
        member.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertTrue(user.username.startswith("anon_"))
        self.assertEqual(user.email, "")
        self.assertEqual(member.display_name, "Membro Anonimizado")
        self.assertTrue(AnonymizationLog.objects.filter(id=log.id).exists())
        # Integridade contábil preservada
        self.assertTrue(Transaction.objects.filter(id=tx.id).exists())

    def test_anonymize_user_wipes_received_invitations(self):
        User = get_user_model()
        user = User.objects.create_user(
            username="login@example.com", email="contato@example.com"
        )
        owner = User.objects.create_user(username="dona@example.com")
        family = Family.objects.create(name="Casa")

        def invite(email, accepted):
            return FamilyInvitation.objects.create(
                family=family,
                email=email,
                invited_by=owner,
                accepted_at=timezone.now() if accepted else None,
            )

        accepted = [
            invite("Contato@Example.com", True),
            invite("login@example.com", True),
        ]
        pending = [
            invite("contato@example.com", False),
            invite("LOGIN@example.com", False),
        ]
        others = [
            invite("outra@example.com", True),
            invite("outro@example.com", False),
        ]

        anonymize_user(user_id=user.id)

        emails = dict(FamilyInvitation.objects.values_list("id", "email"))
        for invitation in accepted:
            self.assertEqual(emails[invitation.id], ANONYMIZED_EMAIL)
        for invitation in pending:
            self.assertNotIn(invitation.id, emails)
        for invitation in others:
            self.assertEqual(emails[invitation.id], invitation.email)

    def test_anonymize_user_without_email_keeps_other_invitations(self):
        User = get_user_model()
        user = User.objects.create_user(username="sememailcadastrado")
        owner = User.objects.create_user(username="dona@example.com")
        invitation = FamilyInvitation.objects.create(
            family=Family.objects.create(name="Casa"),
            email="outra@example.com",
            invited_by=owner,
        )

        anonymize_user(user_id=user.id)

        invitation.refresh_from_db()
        self.assertEqual(invitation.email, "outra@example.com")
