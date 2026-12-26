"""Remoção completa de uma conta: o que sai, o que fica e o que não pode mudar."""

from collections import Counter
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import Http404
from django.test import Client, SimpleTestCase, TestCase
from django.utils import timezone

from apps.accounts.models import Account, CreditCardConfig
from apps.catalog.models import Category, CategoryGroup
from apps.daily.models import DailyEntry, DailyItem
from apps.daily.services import move_money
from apps.dreams.models import Dream, DreamStep, LifeProfile, MomentNote
from apps.gifts.models import DismissedNotice, Gift, GiftDate, GiftSettings, SkippedYear
from apps.governance.family_texts import (
    PersonName,
    group_named_texts,
    list_family_texts,
    sum_keys,
)
from apps.governance.models import (
    AnonymizationLog,
    Family,
    FamilyInvitation,
    FamilyMember,
    PendingRegistration,
)
from apps.governance.personal_data import RULES, Action
from apps.governance.pseudonyms import token_matches
from apps.governance.removal import (
    FamilyOutcome,
    NameChoice,
    RemovalChangedError,
    anonymize_user,
    plan_departures,
)
from apps.governance.services import accept_invitation
from apps.integrations.models import BankStatementImport, ImportRule
from apps.ledger.models import (
    BalanceCheck,
    CreditCardStatement,
    InstallmentPlan,
    Transaction,
    TransactionChange,
)
from apps.ledger.services import SplitInput, record_income_or_expense
from apps.planning.models import (
    AnnualBill,
    AnnualBillPayment,
    Budget,
    Wish,
    WishEntry,
    WishPath,
)
from apps.planning.summary import get_totals_by_month
from apps.wealth.models import (
    Asset,
    AssetMovement,
    AssetValue,
    DebtPayment,
    FinancialGoal,
    InsurancePolicy,
    Liability,
)
from apps.wealth.services import get_net_worth_summary
from apps.web.models import DismissedTip, HourValue

User = get_user_model()
Role = FamilyMember.Role
DAY = date(2026, 12, 10)
D = Decimal


class RuleTests(SimpleTestCase):
    """Falha quando surge um modelo, um vínculo ou um texto que ninguém decidiu."""

    def is_from_project(self, model):
        return model.__module__.startswith("apps.")

    def test_every_model_has_a_rule_and_a_reason(self):
        self.assertEqual({m._meta.label for m in apps.get_models()}, set(RULES))
        self.assertTrue(all(rule.reason for rule in RULES.values()))

    def test_every_link_to_a_person_is_known(self):
        for model in apps.get_models():
            rule = RULES[model._meta.label]
            found = {
                field.name
                for field in (*model._meta.concrete_fields, *model._meta.many_to_many)
                if field.related_model in (User, FamilyMember)
                or field.name.endswith(("member_id", "user_id", "owner_id"))
            }
            with self.subTest(model=model._meta.label):
                self.assertEqual(found, {*rule.links, *filter(None, [rule.owner])})

    def test_every_text_is_known(self):
        texts = (models.CharField, models.TextField, models.JSONField, models.FileField)
        for model in filter(self.is_from_project, apps.get_models()):
            rule = RULES[model._meta.label]
            found = {
                f.name
                for f in model._meta.concrete_fields
                if isinstance(f, texts) and not f.choices
            }
            with self.subTest(model=model._meta.label):
                self.assertEqual(found, {*rule.texts, *rule.codes})

    def test_rules_are_consistent(self):
        for label, rule in RULES.items():
            with self.subTest(model=label):
                if rule.owner:
                    field = apps.get_model(label)._meta.get_field(rule.owner)
                    self.assertEqual(rule.action, Action.DELETE)
                    # Apagar a conta à mão também não pode deixar o registro.
                    self.assertIs(field.remote_field.on_delete, models.CASCADE)
                if rule.texts:
                    self.assertTrue(rule.family)
                if rule.action == Action.WITH_PARENT:
                    self.assertTrue(self.has_deleted_parent(apps.get_model(label)))

    def has_deleted_parent(self, model):
        parents = [
            f.related_model
            for f in model._meta.concrete_fields
            if f.is_relation and f.remote_field.on_delete is models.CASCADE
        ]
        return any(
            RULES[p._meta.label].action == Action.DELETE or self.has_deleted_parent(p)
            for p in parents
        )


class RemovalTestCase(TestCase):
    def person(self, name, **extra):
        email = f"{name.lower()}@example.com"
        return User.objects.create_user(email, email, "x", first_name=name, **extra)

    def join(self, family, user, role=Role.MEMBER):
        return FamilyMember.objects.create(
            family=family, user=user, role=role, display_name=user.first_name
        )

    def own(self, user, family=None):
        """Um registro de cada tipo que pode ser só da pessoa ou da família."""
        scope = {"family_id": family.id} if family else {"owner": user}
        goal = FinancialGoal.objects.create(
            family_id=self.home.id,
            name="Reserva" if family else f"Meta pessoal de {user.first_name}",
            target_amount=100,
        )
        dream = Dream.objects.create(
            title="Viajar", area="TRAVEL", target_year=2030, goal_id=goal.id, **scope
        )
        DreamStep.objects.create(dream=dream, name="Guardar", target_year=2028)
        wish = Wish.objects.create(
            name="Bicicleta", price=900, wait_until=DAY, created_by=user, **scope
        )
        WishEntry.objects.create(wish=wish, date=DAY, kind="IN", amount=50)
        WishPath.objects.create(
            wish=wish, name="À vista", rate=1, low_rate=1, loss_percent=0
        )
        item = DailyItem.objects.create(
            name="Câmera", price=2000, created_by=user, **scope
        )
        item.installments.create(number=1, date=DAY, amount=100)
        investment = item.investments.create(name="Aplicação")
        investment.entries.create(date=DAY, kind="APPLIED", amount=500)
        gift_date = GiftDate.objects.create(
            name="Vó", kind="BIRTHDAY", day=1, month=2, created_by=user, **scope
        )
        Gift.objects.create(date=gift_date, title="Livro", created_by=user)
        SkippedYear.objects.create(date=gift_date, year=2027)
        return dream, wish, item, gift_date

    def preferences(self, user, gift_date):
        note = {"owner": user, "kind": "STRENGTH", "text": "Calma"}
        MomentNote.objects.create(**note)
        MomentNote.objects.create(**note, shared_family_id=self.home.id)
        LifeProfile.objects.create(user=user, birth_year=1990)
        HourValue.objects.create(user=user, amount=50)
        DismissedTip.objects.create(user=user, key="x")
        GiftSettings.objects.create(user=user)
        DismissedNotice.objects.create(user=user, date=gift_date, year=2026)
        PendingRegistration.objects.create(user=user, family_name="Casa")

    def spend(self, member, text, amount="150.00"):
        return record_income_or_expense(
            family_id=member.family_id,
            tx_type=Transaction.Type.EXPENSE,
            account_id=self.account.id,
            description=text,
            total_amount=D(amount),
            competence_date=DAY,
            created_by_member_id=member.id,
            splits=[SplitInput(category_id=self.category.id, amount=D(amount))],
        )

    def setUp(self):
        self.ana, self.bia = self.person("Ana"), self.person("Bia")
        self.home = Family.objects.create(name="Casa")
        self.member = self.join(self.home, self.ana, Role.ADMIN)
        self.other = self.join(self.home, self.bia)
        self.account = Account.objects.create(
            family_id=self.home.id,
            name="Conta",
            type=Account._meta.get_field("type").choices[0][0],
            initial_balance=1000,
            owner_member_id=self.member.id,
        )
        group = CategoryGroup.objects.create(
            family_id=self.home.id, name="Casa", dimension="EXPENSE"
        )
        self.category = Category.objects.create(group=group, name="Luz")

    def snapshot(self):
        return {
            (label, row["pk"]): row
            for label in RULES
            for row in apps.get_model(label).objects.values(
                "pk", *(f.attname for f in apps.get_model(label)._meta.concrete_fields)
            )
        }


class RemovalTests(RemovalTestCase):
    def fill(self):
        self.mine = self.own(self.ana)
        self.preferences(self.ana, self.mine[3])
        self.hers = self.own(self.bia)
        self.preferences(self.bia, self.hers[3])
        self.shared = self.own(self.ana, self.home)
        self.spend(self.member, "Conta de luz")

    def test_only_the_private_records_disappear(self):
        self.fill()
        before = self.snapshot()
        removal = anonymize_user(user_id=self.ana.pk)
        after = self.snapshot()

        gone = Counter(label for label, pk in before.keys() - after.keys())
        self.assertEqual(
            gone,
            {
                "dreams.Dream": 1,
                "dreams.DreamStep": 1,
                "dreams.MomentNote": 2,
                "dreams.LifeProfile": 1,
                "planning.Wish": 1,
                "planning.WishEntry": 1,
                "planning.WishPath": 1,
                "daily.DailyItem": 1,
                "daily.DailyInstallment": 1,
                "daily.DailyInvestment": 1,
                "daily.DailyEntry": 1,
                "gifts.GiftDate": 1,
                "gifts.Gift": 1,
                "gifts.SkippedYear": 1,
                "gifts.DismissedNotice": 1,
                "gifts.GiftSettings": 1,
                "governance.PendingRegistration": 1,
                "web.DismissedTip": 1,
                "web.HourValue": 1,
            },
        )
        self.assertEqual(removal.deleted, gone)
        # Toda regra de apagar foi exercitada; as sessões têm um teste próprio.
        rules = {
            k
            for k, r in RULES.items()
            if r.action in (Action.DELETE, Action.WITH_PARENT)
        }
        self.assertEqual(rules - {"sessions.Session"}, set(gone))

        changed = {
            key[0] for key in before.keys() & after.keys() if before[key] != after[key]
        }
        self.assertEqual(
            changed, {"auth.User", "governance.FamilyMember", "wealth.FinancialGoal"}
        )
        new = {label for label, pk in after.keys() - before.keys()}
        self.assertEqual(new, {"governance.AnonymizationLog"})
        # Da outra pessoa, nada muda, nem a meta com o nome dela.
        user = ("auth.User", self.bia.pk)
        self.assertEqual(before[user], after[user])
        names = FinancialGoal.objects.order_by("name").values_list("name", flat=True)
        self.assertEqual(
            list(names),
            ["Meta pessoal de Bia", "Meta pessoal de Membro removido", "Reserva"],
        )

    def test_the_account_keeps_nothing_about_the_person(self):
        self.ana.is_staff = self.ana.is_superuser = True
        self.ana.last_name = "Quaresma"
        self.ana.save()
        anonymize_user(user_id=self.ana.pk)
        self.ana.refresh_from_db()
        self.member.refresh_from_db()
        a = self.ana
        self.assertEqual((a.email, a.get_full_name()), ("", "Conta removida"))
        self.assertRegex(a.username, r"^anon_[0-9a-f]{12}$")
        self.assertFalse(
            a.is_active or a.is_staff or a.is_superuser or a.has_usable_password()
        )
        self.assertEqual(self.member.display_name, "Membro removido")
        self.assertIsNotNone(self.member.removed_at)

    def test_money_moved_between_a_private_and_a_family_goal(self):
        """O patrimônio da família não muda, e o par desfeito continua funcionando."""
        for source, target in ((self.ana, self.home), (self.home, self.ana)):
            with self.subTest(source=source):
                self.setUp_again()
                private = self.own(self.ana)[2]
                family = self.own(self.ana, self.home)[2]
                items = (private, family) if source is self.ana else (family, private)
                move_money(
                    uuid4(),
                    source=items[0],
                    target=items[1],
                    amount=D(200),
                    day=DAY,
                    today=DAY,
                )
                before = self.totals()
                anonymize_user(user_id=self.ana.pk)
                self.assertEqual(self.totals(), before)

                left = DailyEntry.objects.get(move_id__isnull=False)
                self.client.force_login(self.bia)
                url = f"/app/sonhos/zona-de-combate/{family.id}/"
                page = self.client.get(url)
                self.assertContains(page, "um objetivo de conta removida")
                self.assertNotRegex(page.content.decode(), r"\bAna\b")
                confirm = f"{url}lancamentos/{left.id}/excluir/"
                text = (
                    "o de onde ele veio"
                    if source is self.ana
                    else "volta para o objetivo"
                )
                self.assertContains(self.client.get(confirm), text)
                self.client.post(confirm, {"family_id": self.home.id})
                self.assertFalse(DailyEntry.objects.filter(id=left.id).exists())

    def setUp_again(self):
        DailyItem.objects.all().delete()
        User.objects.all().delete()
        Family.objects.all().delete()
        self.setUp()

    def totals(self):
        return (
            get_net_worth_summary(family_id=self.home.id),
            get_totals_by_month(self.home.id, date(2026, 12, 1), date(2026, 12, 1)),
        )

    def test_totals_do_not_change(self):
        self.fill()
        before = self.totals()
        anonymize_user(user_id=self.ana.pk)
        self.assertEqual(self.totals(), before)

    def test_sessions_end_only_for_the_person(self):
        browsers = [Client(), Client(), Client()]
        for browser, user in zip(browsers, (self.ana, self.ana, self.bia), strict=True):
            browser.force_login(user)
        removal = anonymize_user(user_id=self.ana.pk)
        self.assertEqual(removal.deleted["sessions.Session"], 2)
        self.assertEqual(Session.objects.count(), 1)
        self.assertEqual(browsers[0].get("/app/").status_code, 302)
        self.assertEqual(browsers[2].get("/app/").status_code, 200)

    def test_invitations(self):
        def invite(email, by, accepted=None):
            return FamilyInvitation.objects.create(
                family=self.home, email=email, invited_by=by, accepted_at=accepted
            )

        gone = [invite("x@example.com", self.ana), invite("ANA@example.com", self.bia)]
        mine = invite("ana@example.com", self.bia, timezone.now())
        other = invite("y@example.com", self.ana, timezone.now())
        removal = anonymize_user(user_id=self.ana.pk)
        self.assertEqual(removal.deleted["governance.FamilyInvitation"], len(gone))
        emails = dict(FamilyInvitation.objects.values_list("id", "email"))
        self.assertEqual(
            emails, {mine.id: "anonimizado@invalid.example", other.id: "y@example.com"}
        )

    def test_admin_history_loses_the_name(self):
        for item in (self.ana, self.member, self.home, self.bia):
            LogEntry.objects.create(
                user=self.bia,
                content_type=ContentType.objects.get_for_model(item),
                object_id=item.pk,
                object_repr="Ana",
                action_flag=CHANGE,
                change_message='[{"changed": {"name": "Membro", "object": "Ana (Casa)", '
                '"fields": ["Papel"]}}]',
            )
        anonymize_user(user_id=self.ana.pk)
        about = LogEntry.objects.exclude(object_id=self.bia.pk)
        self.assertEqual(about.count(), 3)
        for entry in about:
            self.assertNotIn("Ana", entry.object_repr + entry.change_message)
            self.assertIn("Papel", entry.get_change_message())
        self.assertEqual(LogEntry.objects.get(object_id=self.bia.pk).object_repr, "Ana")

    def test_failure_in_the_middle_changes_nothing(self):
        self.fill()
        before = self.snapshot()
        path = "apps.governance.removal.AnonymizationLog.objects.create"
        with patch(path, side_effect=RuntimeError), self.assertRaises(RuntimeError):
            anonymize_user(user_id=self.ana.pk)
        self.assertEqual(self.snapshot(), before)

    def test_running_twice_is_harmless(self):
        self.fill()
        first = anonymize_user(user_id=self.ana.pk)
        before = self.snapshot()
        second = anonymize_user(user_id=self.ana.pk)
        self.assertEqual(
            (second.log, second.deleted, second.kept_texts), (first.log, {}, [])
        )
        after = self.snapshot()
        self.assertEqual(before.keys(), after.keys())
        for key in before:
            if key[0] != "auth.User":  # A senha inutilizada é sorteada de novo.
                self.assertEqual(before[key], after[key])

    def test_completes_a_removal_made_by_an_older_version(self):
        self.fill()
        User.objects.filter(pk=self.ana.pk).update(
            username="anon_123456789abc", email=""
        )
        AnonymizationLog.objects.create(target_user_id=self.ana.pk)
        removal = anonymize_user(user_id=self.ana.pk)
        self.assertEqual(removal.deleted["dreams.Dream"], 1)
        self.assertEqual(AnonymizationLog.objects.count(), 2)
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.username, "anon_123456789abc")

    def test_record_has_only_the_token_and_the_counts(self):
        self.fill()
        log = anonymize_user(user_id=self.ana.pk).log
        log.refresh_from_db()
        self.assertTrue(token_matches(log.target_token, "usuario", self.ana.pk))
        self.assertIsNone(log.target_user_id)
        self.assertEqual(log.counts["dreams.MomentNote"], 2)
        self.assertTrue(all(isinstance(n, int) for n in log.counts.values()))


class FamilyTests(RemovalTestCase):
    def outcome(self, family=None):
        removal = anonymize_user(user_id=self.ana.pk)
        return removal.families[(family or self.home).id]

    def role_of(self, member):
        member.refresh_from_db()
        return member.role

    def test_the_oldest_member_takes_over(self):
        newer = self.join(self.home, self.person("Caio"))
        self.assertEqual(self.outcome(), FamilyOutcome.NEW_ADMIN)
        self.assertEqual(self.role_of(self.other), Role.ADMIN)
        self.assertEqual(self.role_of(newer), Role.MEMBER)
        self.assertEqual(self.role_of(self.member), Role.VIEWER)

    def test_another_admin_is_enough(self):
        caio = self.join(self.home, self.person("Caio"), Role.ADMIN)
        self.assertEqual(self.outcome(), FamilyOutcome.UNCHANGED)
        self.assertEqual(self.role_of(self.other), Role.MEMBER)
        self.assertEqual(self.role_of(caio), Role.ADMIN)

    def test_a_viewer_never_gains_power(self):
        FamilyMember.objects.filter(pk=self.other.pk).update(role=Role.VIEWER)
        self.assertEqual(self.outcome(), FamilyOutcome.WITHOUT_ADMIN)
        self.assertEqual(self.role_of(self.other), Role.VIEWER)

    def test_an_inactive_or_removed_person_does_not_count(self):
        anonymize_user(user_id=self.bia.pk)
        self.join(self.home, self.person("Caio", is_active=False), Role.ADMIN)
        [plan] = plan_departures(self.ana.pk)
        self.assertEqual(plan.outcome, FamilyOutcome.EMPTY)
        # A conta desativada pode voltar: nem confirmada a família é apagada.
        anonymize_user(user_id=self.ana.pk, confirmed={self.home.id: plan.confirmation})
        self.assertTrue(Family.objects.filter(id=self.home.id).exists())

    def test_without_confirmation_a_family_with_nobody_left_is_kept(self):
        alone = Family.objects.create(name="Só da Ana")
        self.join(alone, self.ana, Role.ADMIN)
        transaction = self.spend(self.member, "Luz")
        removal = anonymize_user(user_id=self.ana.pk)
        self.assertEqual(
            removal.families,
            {alone.id: FamilyOutcome.EMPTY, self.home.id: FamilyOutcome.NEW_ADMIN},
        )
        self.assertTrue(Family.objects.filter(id=alone.id).exists())
        self.assertTrue(Transaction.objects.filter(id=transaction.id).exists())
        self.assertFalse(
            FamilyMember.objects.filter(user=self.ana)
            .exclude(display_name="Membro removido")
            .exists()
        )

    def test_a_removed_person_is_not_offered_in_surprises(self):
        gift_date = self.own(self.bia, self.home)[3]
        gift_date.hidden_from.add(self.ana)
        anonymize_user(user_id=self.ana.pk)
        self.client.force_login(self.bia)
        page = self.client.get(f"/app/planejamento/presentes/{gift_date.id}/")
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "Membro removido")


class FamilyTextTests(RemovalTestCase):
    def found(self, user):
        return {
            (t.label, t.text): (t.is_author, t.has_name)
            for t in list_family_texts(user)
        }

    def test_lists_what_was_written_or_has_the_name(self):
        ana = self.ana
        ana.last_name = "Conceição dos Santos"
        ana.save()
        mine = self.spend(self.member, "Conta de luz")
        self.spend(self.other, "Presente da ANA")
        self.spend(self.other, "Banana e conceicao")
        self.spend(self.other, "Pix ana@example.com")
        self.spend(self.other, "Compras dos meninos")
        TransactionChange.objects.create(
            transaction=mine,
            member_id=self.other.id,
            items=[
                {"field": "description", "old": "Luz da Ana", "new": "Conta de luz"},
                {"field": "amount", "old": "Ana", "new": "2"},
            ],
        )
        BankStatementImport.objects.create(
            family_id=self.home.id,
            filename="extrato_ana.csv",
            rows_count=1,
            account_id=self.account.id,
        )
        Wish.objects.create(name="Só da Ana", price=1, wait_until=DAY, owner=self.bia)
        self.assertEqual(
            self.found(ana),
            {
                ("ledger.Transaction", "Conta de luz"): (True, False),
                ("ledger.Transaction", "Presente da ANA"): (False, True),
                ("ledger.Transaction", "Banana e conceicao"): (False, True),
                ("ledger.Transaction", "Pix ana@example.com"): (False, True),
                ("ledger.TransactionChange", "Luz da Ana → Conta de luz"): (
                    False,
                    True,
                ),
                ("integrations.BankStatementImport", "extrato_ana.csv"): (False, True),
            },
        )

    def test_texts_are_not_changed(self):
        transaction = self.spend(self.other, "Presente da Ana")
        removal = anonymize_user(user_id=self.ana.pk)
        transaction.refresh_from_db()
        self.assertEqual(transaction.description, "Presente da Ana")
        self.assertEqual(removal.kept_texts, [("ledger.Transaction", 0, 1)])

    def test_a_surprise_is_never_revealed(self):
        gift_date = self.own(self.bia, self.home)[3]
        gift = Gift.objects.create(date=gift_date, title="Relógio para Ana")
        gift.hidden_from.add(self.ana)
        secret = GiftDate.objects.create(
            family_id=self.home.id, name="Festa da Ana", kind="OTHER", day=1, month=1
        )
        secret.hidden_from.add(self.ana)
        Gift.objects.create(date=secret, title="Bolo da Ana")
        self.assertEqual(self.found(self.ana), {})
        self.assertEqual(
            {text for _, text in self.found(self.bia)},
            {"Bicicleta", "À vista", "Câmera", "Aplicação", "Vó", "Livro"},
        )


class ApiTests(RemovalTestCase):
    URL = "/api/governance/me/anonymize"

    def send(self, **data):
        data = {"password": "x", "confirmation": "EXCLUIR", **data}
        return self.client.post(self.URL, data, content_type="application/json")

    def test_answer_says_what_was_deleted_without_texts(self):
        self.own(self.ana)
        self.spend(self.member, "Luz da Ana")
        self.client.force_login(self.ana)
        asked = self.send()
        self.assertEqual(asked.status_code, 409)
        [family] = asked.json()["families"]
        self.assertEqual((family["outcome"], family["new_admin"]), ("NEW_ADMIN", "Bia"))
        self.ana.refresh_from_db()
        self.assertTrue(self.ana.is_active)

        response = self.send(families={family["id"]: family["confirmation"]})
        self.assertEqual(response.status_code, 200, response.content)
        data = response.json()
        self.assertIn({"kind": "Sonho", "count": 1}, data["deleted"])
        self.assertIn(
            {"kind": "Lançamento", "written_by_you": 1, "with_your_name": 1},
            data["kept_family_texts"],
        )
        self.assertEqual(data["families"][0]["outcome"], "NEW_ADMIN")
        self.assertNotIn("Ana", response.content.decode())
        self.assertEqual(self.client.get("/app/").status_code, 302)

    def test_needs_the_password_and_the_word(self):
        self.client.force_login(self.ana)
        for wrong in ({"password": "y"}, {"confirmation": "sim"}):
            self.assertEqual(self.send(**wrong).status_code, 400)
        self.assertEqual(self.client.post(self.URL).status_code, 400)
        self.ana.refresh_from_db()
        self.assertTrue(self.ana.is_active)

    def test_needs_a_signed_in_post(self):
        self.assertEqual(self.client.get(self.URL).status_code, 405)
        self.assertEqual(self.send().status_code, 401)


class DeletedFamilyTests(RemovalTestCase):
    """A última pessoa sai: a família inteira é apagada, e nada de outra família."""

    def setUp(self):
        super().setUp()
        FamilyMember.objects.filter(pk=self.other.pk).delete()
        self.fill_family()

    def fill_family(self):
        """Ao menos um registro de cada tipo que uma família pode ter."""
        fam, acc, cat = self.home.id, self.account.id, self.category.id
        self.shared = self.own(self.ana, self.home)
        CreditCardConfig.objects.create(
            account=self.account, closing_day=1, due_day=8, limit_amount=1
        )
        CreditCardStatement.objects.create(
            account_id=acc,
            reference_month=DAY.replace(day=1),
            closing_date=DAY,
            due_date=DAY,
        )
        InstallmentPlan.objects.create(
            family_id=fam, description="TV", total_installments=2, total_amount=10
        )
        self.tx = self.spend(self.member, "Conta de luz")
        TransactionChange.objects.create(
            transaction=self.tx, member_id=self.member.id, items=[]
        )
        BalanceCheck.objects.create(
            family_id=fam,
            account_id=acc,
            date=DAY,
            bank_balance=1,
            created_by_member_id=self.member.id,
        )
        month = DAY.replace(day=1)
        Budget.objects.create(
            family_id=fam, reference_month=month, category_id=cat, planned_amount=1
        )
        bill = AnnualBill.objects.create(
            family_id=fam, name="IPTU", amount=1, category_id=cat, next_due=month
        )
        AnnualBillPayment.objects.create(
            bill=bill, due_month=month, transaction_id=self.tx.id
        )
        ImportRule.objects.create(family_id=fam, pattern="LUZ", category_id=cat)
        BankStatementImport.objects.create(
            family_id=fam, filename="a.csv", rows_count=1, account_id=acc
        )
        self.asset = Asset.objects.create(
            family_id=fam, name="Casa", type="REAL_ESTATE", current_value=1
        )
        AssetMovement.objects.create(
            asset=self.asset, date=DAY, kind="APPLIED", amount=1
        )
        AssetValue.objects.create(asset=self.asset, date=DAY, value=1, source="TYPED")
        debt = Liability.objects.create(
            family_id=fam,
            name="Carro",
            type=Liability._meta.get_field("type").choices[0][0],
            original_amount=1,
            outstanding_balance=1,
        )
        DebtPayment.objects.create(debt=debt, date=DAY, amount=1, balance_after=0)
        InsurancePolicy.objects.create(
            family_id=fam,
            name="Vida",
            type="LIFE",
            coverage_amount=1,
            monthly_premium=1,
            expiration_date=DAY,
        )
        FamilyInvitation.objects.create(
            family=self.home, email="x@example.com", invited_by=self.ana
        )

    def remove(self, **extra):
        [plan] = plan_departures(self.ana.pk)
        self.assertEqual(plan.outcome, FamilyOutcome.DELETED)
        confirmed = {self.home.id: plan.confirmation}
        return anonymize_user(user_id=self.ana.pk, confirmed=confirmed, **extra)

    def other_family(self):
        """Outra família com os mesmos tipos de registro."""
        kept = (self.home, self.member, self.account, self.category)
        self.home = Family.objects.create(name="Vizinhos")
        self.member = self.join(self.home, self.bia, Role.ADMIN)
        self.account = Account.objects.create(
            family_id=self.home.id,
            name="Conta",
            type=self.account.type,
            initial_balance=1,
        )
        group = CategoryGroup.objects.create(
            family_id=self.home.id, name="Casa", dimension="EXPENSE"
        )
        self.category = Category.objects.create(group=group, name="Luz")
        ana, self.ana = self.ana, self.bia
        self.fill_family()
        self.ana = ana
        self.home, self.member, self.account, self.category = kept

    def test_the_example_has_every_kind_of_record(self):
        empty = {
            label
            for label, rule in RULES.items()
            if rule.family and not apps.get_model(label).objects.exists()
        }
        self.assertEqual(empty, set())

    def test_everything_goes_and_the_other_family_stays(self):
        mine = self.snapshot()
        self.other_family()
        everything = self.snapshot()
        theirs = everything.keys() - mine.keys()
        removal = self.remove()
        after = self.snapshot()

        self.assertEqual(removal.families, {self.home.id: FamilyOutcome.DELETED})
        for key in theirs:
            self.assertEqual(after[key], everything[key])
        left = {label for label, pk in after.keys() & mine.keys()}
        self.assertEqual(
            left, {"auth.User", "contenttypes.ContentType", "auth.Permission"} & left
        )
        gone = {
            str(pk) for _, pk in mine.keys() - after.keys() if not isinstance(pk, int)
        }
        # Nenhum registro que ficou aponta para um que saiu.
        for key, row in after.items():
            for name, value in row.items():
                self.assertNotIn(str(value), gone, (key, name))

        counted = Counter(label for label, _ in mine.keys() - after.keys())
        self.assertEqual(removal.deleted, counted)

    def test_private_items_of_who_already_left_lose_only_the_link(self):
        """Bia saiu da família antes; o que é só dela não some."""
        dream, wish, item, _ = self.own(self.bia)
        dream.goal_id = FinancialGoal.objects.filter(name="Reserva").first().id
        dream.save()
        wish.category_id = self.category.id
        wish.save()
        note = MomentNote.objects.create(
            owner=self.bia, kind="STRENGTH", text="Calma", shared_family_id=self.home.id
        )
        move_money(
            uuid4(),
            source=item,
            target=self.shared[2],
            amount=D(100),
            day=DAY,
            today=DAY,
        )
        # A meta deste sonho é da família: sai com ela.
        self.remove()
        for record in (dream, wish, note):
            record.refresh_from_db()
        self.assertEqual(
            (dream.goal_id, wish.category_id, note.shared_family_id), (None,) * 3
        )
        left = DailyEntry.objects.get(move_id__isnull=False)
        self.assertEqual(left.note, "um objetivo de conta removida")

    def test_admin_history_of_the_family_loses_the_texts(self):
        LogEntry.objects.create(
            user=self.bia,
            content_type=ContentType.objects.get_for_model(Transaction),
            object_id=self.tx.pk,
            object_repr="Conta de luz",
            action_flag=CHANGE,
            change_message="[]",
        )
        self.remove()
        self.assertEqual(LogEntry.objects.get().object_repr, "***")

    def test_failure_brings_everything_back(self):
        before = self.snapshot()
        path = "apps.governance.removal.AnonymizationLog.objects.create"
        with patch(path, side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.remove()
        self.assertEqual(self.snapshot(), before)

    def test_someone_who_entered_saves_the_family(self):
        """O convite foi aceito depois de a página ser aberta."""
        [plan] = plan_departures(self.ana.pk)
        invitation = FamilyInvitation.objects.create(
            family=self.home, email=self.bia.email, invited_by=self.ana
        )
        accept_invitation(user=self.bia, token=invitation.token)
        with self.assertRaises(RemovalChangedError) as caught:
            anonymize_user(
                user_id=self.ana.pk, confirmed={self.home.id: plan.confirmation}
            )
        self.assertEqual(
            caught.exception.departures[0].outcome, FamilyOutcome.NEW_ADMIN
        )
        self.ana.refresh_from_db()
        self.assertTrue(self.ana.is_active)
        self.assertTrue(Family.objects.filter(id=self.home.id).exists())

    def test_an_invitation_dies_with_the_family(self):
        invitation = FamilyInvitation.objects.create(
            family=self.home, email=self.bia.email, invited_by=self.ana
        )
        self.remove()
        with self.assertRaises(Http404):
            accept_invitation(user=self.bia, token=invitation.token)
        self.assertFalse(FamilyMember.objects.filter(user=self.bia).exists())

    def test_a_removed_account_cannot_accept_an_invitation(self):
        other = Family.objects.create(name="Vizinhos")
        invitation = FamilyInvitation.objects.create(
            family=other, email=self.ana.email, invited_by=self.bia
        )
        self.remove()
        with self.assertRaises(PermissionDenied):
            accept_invitation(user=self.ana, token=invitation.token)


class NameTests(RemovalTestCase):
    def replaced(self, text, limit=None):
        person = self.person("Joana", last_name="Conceição dos Santos")
        return PersonName(person, []).replace(text, limit)

    def test_only_the_name_changes(self):
        for text, expected in (
            ("Presente da JOANA!", "Presente da Membro removido!"),
            ("Joana Conceicao dos Santos e Bia", "Membro removido e Bia"),
            ("pix joana@example.com ok", "pix Membro removido ok"),
            ("extrato_joana.csv", "extrato_Membro removido.csv"),
            ("https://loja.example/joana", "https://loja.example/***"),
            ("Joaninha dos meninos", "Joaninha dos meninos"),
        ):
            User.objects.filter(username="joana@example.com").delete()
            with self.subTest(text):
                self.assertEqual(self.replaced(text), expected)

    def test_respects_the_size_of_the_field(self):
        self.assertEqual(self.replaced("Joana", 10), "***")

    def all_names(self):
        groups = group_named_texts(list(list_family_texts(self.ana)))
        return groups, NameChoice(sum_keys(groups))

    def test_replaces_all_or_only_the_chosen(self):
        for text in ("Mesada Ana", "Escola da Ana"):
            self.spend(self.other, text)
        groups, choice = self.all_names()
        one = next(g for g in groups if g.sample.text == "Mesada Ana")
        chosen = NameChoice(choice.seen, frozenset([one.key]))
        removal = anonymize_user(user_id=self.ana.pk, names=chosen)
        self.assertEqual(removal.replaced_texts, 1)
        self.assertEqual(removal.kept_texts, [("ledger.Transaction", 0, 1)])
        self.assertEqual(
            set(Transaction.objects.values_list("description", "version")),
            {("Mesada Membro removido", 2), ("Escola da Ana", 1)},
        )

    def test_history_and_repeated_names(self):
        tx = self.spend(self.member, "Conta de luz")
        items = [
            {"field": "description", "old": "Luz da Ana", "new": "Conta de luz"},
            {"field": "amount", "old": "1.00", "new": "2.00"},
        ]
        TransactionChange.objects.create(
            transaction=tx, member_id=self.other.id, items=items
        )
        group = self.category.group
        for name in ("Mesada Ana", "Mesada Membro removido"):
            Category.objects.create(group=group, name=name)
        _, choice = self.all_names()
        anonymize_user(user_id=self.ana.pk, names=choice)
        items[0]["old"] = "Luz da Membro removido"
        self.assertEqual(TransactionChange.objects.get().items, items)
        self.assertEqual(
            set(Category.objects.values_list("name", flat=True)),
            {"Luz", "Mesada Membro removido", "Mesada Membro removido 2"},
        )

    def test_a_text_that_appeared_later_is_not_changed_blindly(self):
        self.spend(self.other, "Mesada Ana")
        _, choice = self.all_names()
        self.spend(self.other, "Escola da Ana")
        with self.assertRaises(RemovalChangedError):
            anonymize_user(user_id=self.ana.pk, names=choice)
        self.assertEqual(
            Transaction.objects.filter(description__contains="Ana").count(), 2
        )
