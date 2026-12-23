from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase


class Phase1ApiEndToEndTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="rodrigo", password="secret")

    def test_unauthenticated_request_is_rejected(self):
        res = self.client.get("/api/governance/families")
        self.assertEqual(res.status_code, 401)

    def test_full_phase1_flow(self):
        self.client.force_login(self.user)

        # 1. Cria família
        res = self.client.post(
            "/api/governance/families",
            data={"name": "Família Teste", "owner_display_name": "Rodrigo"},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201)
        family_id = res.json()["id"]

        members = self.client.get(
            f"/api/governance/families/{family_id}/members"
        ).json()
        member_id = members[0]["id"]

        # 2. Cria grupo e categoria
        grp = self.client.post(
            "/api/catalog/groups",
            data={"family_id": family_id, "name": "Moradia", "dimension": "EXPENSE"},
            content_type="application/json",
        ).json()
        cat = self.client.post(
            "/api/catalog/categories",
            data={"group_id": grp["id"], "name": "Aluguel"},
            content_type="application/json",
        ).json()

        # 3. Cria conta corrente com saldo inicial de 1000.00
        acc = self.client.post(
            "/api/accounts/",
            data={
                "family_id": family_id,
                "name": "Conta Principal",
                "type": "CHECKING",
                "initial_balance": "1000.00",
            },
            content_type="application/json",
        ).json()

        # 4. Lança despesa de 250.00
        tx_res = self.client.post(
            "/api/ledger/transactions",
            data={
                "family_id": family_id,
                "type": "EXPENSE",
                "account_id": acc["id"],
                "description": "Aluguel Dezembro",
                "total_amount": "250.00",
                "competence_date": "2026-12-05",
                "created_by_member_id": member_id,
                "splits": [{"category_id": cat["id"], "amount": "250.00"}],
            },
            content_type="application/json",
        )
        self.assertEqual(tx_res.status_code, 201)

        # 5. Visão de Caixa (1000 - 250 = 750.00)
        cash = self.client.get(
            f"/api/accounts/cash-overview?family_id={family_id}"
        ).json()
        self.assertEqual(Decimal(cash["total_balance"]), Decimal("750.00"))

        # 6. Visão de Fluxo Financeiro
        flow = self.client.get(
            f"/api/ledger/cash-flow?family_id={family_id}&start_date=2026-12-01&end_date=2026-12-31"
        ).json()
        self.assertEqual(Decimal(flow["total_expense"]), Decimal("250.00"))
        self.assertEqual(Decimal(flow["net_flow"]), Decimal("-250.00"))

        # 7. Visão de Compromissos (vazia inicialmente)
        comm = self.client.get(
            f"/api/ledger/commitments?family_id={family_id}"
        ).json()
        self.assertEqual(Decimal(comm["pending_total"]), Decimal("0.00"))
