import re
import uuid
from decimal import Decimal

from apps.accounts.models import Account
from apps.governance.models import Family, FamilyMember
from apps.ledger.models import Transaction, TransactionEntry
from apps.ledger.services import get_settled_entries_sum
from apps.web.tests_cards import ACCOUNTS, TRANSACTIONS, CardTestCase

TRANSFER = f"{TRANSACTIONS}transferencia/"


class TransferTests(CardTestCase):
    def setUp(self):
        super().setUp()
        self.savings = self.account(self.family, "Reserva", "SAVINGS", 50)

    def transfer(self, **extra):
        data = {
            "action": "create_transfer",
            "token": str(uuid.uuid4()),
            "from_account_id": str(self.checking.id),
            "to_account_id": str(self.savings.id),
            "amount": "1.200,50",
            "competence_date": "2026-12-20",
            "description": "",
            **extra,
        }
        return self.client.post(TRANSFER, data)

    def moved(self):
        accounts = (self.checking, self.savings)
        return tuple(get_settled_entries_sum(account.id) for account in accounts)

    def test_moves_both_balances_and_warns_when_negative(self):
        page = self.client.get(TRANSFER)
        self.assertContains(page, "Corrente (saldo R$ 1.000,00)")
        self.assertNotContains(page, "Cartão (saldo")
        res = self.transfer()
        self.assertRedirects(res, TRANSACTIONS)
        self.assertContains(res, "Transferência registrada: R$ 1.200,50 de")
        self.assertContains(res, "está negativa: −R$ 200,50")
        self.assertContains(res, "Corrente → Reserva")
        self.assertEqual(self.moved(), (Decimal("-1200.50"), Decimal("1200.50")))
        self.assertEqual(Transaction.objects.get().description, "Transferência")

    def test_totals_and_budget_do_not_change(self):
        self.transfer(amount="10,00")
        page = self.client.get(TRANSACTIONS, {"tipo": "TRANSFER"})
        self.assertContains(page, "1 no total")
        self.assertEqual(page.context["totals"], {"income": 0, "expense": 0})
        page = self.client.get("/app/planejamento/?mes=2026-12")
        self.assertEqual(page.context["unbudgeted"], [])
        self.assertContains(self.client.get("/app/"), "R$ 1.050,00")

    def test_double_submission_records_once(self):
        token = str(uuid.uuid4())
        self.transfer(token=token)
        self.assertContains(self.transfer(token=token), "já estava registrada")
        self.assertEqual(Transaction.objects.count(), 1)

        # Voltar no navegador e mudar o valor é outra transferência: nada se perde.
        res = self.transfer(token=token, amount="7,00")
        self.assertContains(res, "já registrou outra transferência")
        self.assertContains(res, 'value="7,00"')
        self.assertEqual(Transaction.objects.count(), 1)
        renewed = re.search(r'name="token" value="([^"]+)"', res.text)[1]
        self.assertNotEqual(renewed, token)
        self.transfer(token=renewed, amount="7,00")
        self.assertEqual(Transaction.objects.count(), 2)

    def test_token_of_another_family_reveals_nothing(self):
        self.transfer()
        tx = Transaction.objects.get()
        Transaction.objects.update(family_id=uuid.uuid4())
        res = self.transfer(token=str(tx.id))
        self.assertContains(res, "já registrou outra transferência")
        self.assertEqual(TransactionEntry.objects.count(), 2)

    def test_invalid_cases_save_nothing(self):
        removed = self.account(self.family, "Antiga", "CHECKING")
        Account.objects.filter(id=removed.id).update(is_active=False)
        foreign = self.account(Family.objects.create(name="Outra"), "Alheia", "CHECKING")
        not_allowed = "Escolha uma conta ativa da família que não seja cartão."
        for change, text in (
            ({"to_account_id": str(self.checking.id)}, "conta diferente"),
            ({"to_account_id": str(self.card.id)}, not_allowed),
            ({"from_account_id": str(self.card.id)}, not_allowed),
            ({"to_account_id": str(removed.id)}, not_allowed),
            ({"to_account_id": str(foreign.id)}, not_allowed),
            ({"from_account_id": ""}, not_allowed),
            ({"amount": "0"}, "maior que zero"),
            ({"amount": "-5,00"}, "maior que zero"),
            ({"amount": "abc"}, "Valor inválido"),
            ({"competence_date": "x"}, "Data inválida"),
            ({"token": "x"}, "Nada foi salvo"),
            ({"family_id": "outra"}, "outra aba"),
        ):
            with self.subTest(change=change):
                res = self.transfer(**change)
                self.assertContains(res, text)
                self.assertNotContains(res, "Alheia")
        self.assertFalse(Transaction.objects.exists())

    def test_api_follows_the_same_account_rules(self):
        payload = {
            "family_id": str(self.family.id),
            "from_account_id": str(self.checking.id),
            "description": "x",
            "amount": "5.00",
            "competence_date": "2026-12-01",
            "created_by_member_id": str(FamilyMember.objects.get().id),
        }
        for account, status in ((self.savings, 201), (self.card, 400)):
            res = self.client.post(
                "/api/ledger/transfers",
                {**payload, "to_account_id": str(account.id)},
                content_type="application/json",
            )
            self.assertEqual(res.status_code, status, res.content)

    def test_edit_note_and_delete_restore_both_balances(self):
        self.transfer()
        url = f"{TRANSACTIONS}{Transaction.objects.get().id}/"
        self.assertContains(self.client.get(f"{url}editar/"), "exclua e registre de novo")
        page = self.client.get(f"{url}excluir/")
        self.assertContains(page, "Corrente → Reserva")
        self.assertContains(page, "O saldo das duas contas volta")
        self.assertContains(self.client.post(f"{url}excluir/"), "Lançamento excluído")
        self.assertEqual(self.moved(), (0, 0))

    def test_links_depend_on_two_cash_accounts(self):
        link = f'href="{TRANSFER}"'
        self.assertContains(self.client.get(ACCOUNTS), link, count=2)
        Account.objects.filter(id=self.savings.id).update(is_active=False)
        self.assertNotContains(self.client.get(ACCOUNTS), link)
        page = self.client.get(TRANSFER)
        self.assertContains(page, "Só há uma")
        self.assertNotContains(page, 'name="amount"')

    def test_viewer_sees_but_cannot_transfer(self):
        self.transfer()
        viewer = self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)
        self.assertContains(self.client.get(TRANSACTIONS), "Corrente → Reserva")
        self.assertNotContains(self.client.get(ACCOUNTS), TRANSFER)
        self.assertEqual(self.client.get(TRANSFER).status_code, 403)
        self.assertEqual(self.transfer().status_code, 403)
        self.assertEqual(Transaction.objects.count(), 1)
