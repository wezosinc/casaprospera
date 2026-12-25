from datetime import date
from decimal import Decimal

from apps.governance.models import Family, FamilyMember
from apps.integrations.card_file import are_purchases_positive, read_installment
from apps.integrations.models import BankStatementImport
from apps.ledger.models import CreditCardStatement, Transaction
from apps.ledger.services import StatementRow, get_statement_total, record_transfer
from apps.planning.services import get_expenses_by_category
from apps.web.tests_cards import TRANSACTIONS
from apps.web.tests_import import IMPORT, ImportTestCase

HEADER = "date,title,amount\n"
DECEMBER = date(2026, 12, 1)


class CardImportTestCase(ImportTestCase):
    """O cartão dos testes fecha no dia 10 e vence no dia 17."""

    def upload(self, content, **extra):
        return self.send(content, self.card, name="fatura.csv", **extra)

    def choose(self, page, **changes):
        """Confirma a fatura e os sinais sugeridos, com as mudanças pedidas."""
        form = page.context["form"]
        data = {
            "action": "statement",
            "packed": self.packed(page),
            **{name: form[name].value() for name in form.fields},
            **changes,
        }
        return self.client.post(IMPORT, data)

    def preview(self, content, **changes):
        return self.choose(self.upload(content), **changes)

    def run_card(self, content, month=None, **changes):
        chosen = {"month": month.isoformat()} if month else {}
        return self.confirm(self.preview(content, **chosen), **changes)

    def total(self, month=DECEMBER):
        return get_statement_total(account_id=self.card.id, month=month)

    def matches(self, page):
        return [(i["row"].description, i["match"]) for i in page.context["listed"]]


class ReadingTests(CardImportTestCase):
    def test_file_with_positive_purchases(self):
        page = self.upload(
            HEADER + "2026-12-02,Padaria,\"12,50\"\n2026-12-05,Pagamento recebido,-300.00\n"
        )
        self.assertContains(page, "De qual fatura é este arquivo?")
        self.assertEqual(page.context["form"]["month"].value(), "2026-12-01")
        self.assertEqual(page.context["form"]["purchases"].value(), "positive")
        page = self.choose(page)
        self.assertContains(page, "valores positivos são compras")
        self.assertEqual(self.rows(page), [("2026-12-02", "Padaria", Decimal("-12.50"))])
        self.assertFalse(Transaction.objects.exists())
        self.assertFalse(CreditCardStatement.objects.exists())

        self.assertContains(self.confirm(page), "Gravados: 1. Não importados: 1.")
        tx = Transaction.objects.get()
        self.assertEqual((tx.type, tx.status), ("EXPENSE", "PENDING"))
        self.assertEqual((tx.payment_method, tx.cash_date), ("CREDIT", None))
        self.assertEqual(tx.statement.reference_month, DECEMBER)
        self.assertEqual(tx.statement.due_date, date(2026, 12, 17))
        self.assertEqual(tx.entries.get().amount, Decimal("-12.50"))

    def test_file_with_negative_purchases_and_separate_columns(self):
        lines = {
            "negative": "Data;Lançamento;Valor\n02/12/2026;Padaria;-12,50\n",
            "sides": "Data;Lançamento;Crédito;Débito\n02/12/2026;Padaria;;12,50\n",
            "currency": (
                "Data de Compra;Descrição;Parcela;Valor (em US$);Valor (em R$)\n"
                "02/12/2026;Padaria;Única;2,50;-12,50\n"
            ),
        }
        for name, content in lines.items():
            with self.subTest(format=name):
                page = self.upload(content)
                self.assertEqual(page.context["form"]["purchases"].value(), "negative")
                [row] = self.rows(self.choose(page))
                self.assertEqual(row, ("2026-12-02", "Padaria", Decimal("-12.50")))

    def test_signs_can_be_inverted_and_doubt_is_asked(self):
        content = HEADER + "2026-12-02,Padaria,10.00\n2026-12-03,Loja,-20.00\n"
        page = self.upload(content)
        self.assertContains(page, "Não consegui saber")
        self.assertEqual(page.context["form"]["purchases"].value(), "")
        self.assertContains(self.choose(page), "Escolha uma opção.")
        for sign, bought in (("positive", "Padaria"), ("negative", "Loja")):
            preview = self.choose(page, purchases=sign)
            self.assertEqual([row[1] for row in self.rows(preview)], [bought])
        changed = self.client.post(
            IMPORT, {"action": "change", "packed": self.packed(preview)}
        )
        self.assertEqual(changed.context["form"]["purchases"].value(), "negative")

    def test_sign_detection(self):
        def rows(*items):
            return [StatementRow(DECEMBER, text, Decimal(v)) for text, v in items]

        for expected, items in (
            (True, [("A", 1), ("B", 2)]),
            (False, [("A", -1), ("B", -2)]),
            (True, [("A", 1), ("Estorno", -1), ("Pagamento recebido", -9)]),
            (None, [("A", 1), ("B", -1)]),
            (None, [("A", 1), ("B", 2), ("Pagamento recebido", 9)]),
            (True, [("Pagamento recebido", -9)]),
        ):
            with self.subTest(items=items):
                self.assertIs(are_purchases_positive(rows(*items)), expected)

    def test_installment_texts(self):
        for text, expected in (
            ("Loja 3/10", (3, 10)),
            ("Loja (03/10)", (3, 10)),
            ("Loja - Parcela 3/10", (3, 10)),
            ("Parcela 3 de 10 Loja", (3, 10)),
            ("Posto 24/7", None),
            ("Loja 1/1", None),
            ("Loja 01/12/2026", None),
            ("Loja", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(read_installment(text), expected)

    def test_person_maps_columns_with_installment(self):
        page = self.upload("Quando;O que;Vezes;Quanto\n02/12/2026;Loja;2/3;50,00\n")
        self.assertContains(page, "Parcela, se houver")
        page = self.client.post(
            IMPORT,
            {
                "action": "columns",
                "packed": self.packed(page),
                "date": "0",
                "description": "1",
                "installment": "2",
                "amount": "3",
            },
        )
        [row] = self.rows(self.choose(page))
        self.assertEqual(row[1:], ("Loja (2/3)", Decimal("-50.00")))

    def test_card_layout_on_a_checking_account_is_not_guessed(self):
        page = self.send(HEADER + "2026-12-02,Padaria,12.50\n")
        self.assertContains(page, "O que é cada coluna?")


class StatementTests(CardImportTestCase):
    def test_every_line_goes_to_the_chosen_statement(self):
        content = HEADER + "2026-12-02,A,10.00\n2026-12-11,Depois do fechamento,20.00\n"
        self.run_card(content, DECEMBER)
        self.assertEqual(self.total(), 30)
        tx = Transaction.objects.get(total_amount=20)
        # Editar a data não tira a compra da fatura do banco.
        page = self.client.get(f"{TRANSACTIONS}{tx.id}/editar/")
        self.assertContains(page, "continua nela")
        self.client.post(
            f"{TRANSACTIONS}{tx.id}/editar/",
            {
                "version": tx.version,
                "description": "B",
                "competence_date": "2026-12-20",
                "category_id": str(self.category.id),
                "amount": "20,00",
            },
        )
        tx.refresh_from_db()
        self.assertEqual((tx.description, tx.statement.reference_month), ("B", DECEMBER))

    def test_payments_and_refunds_are_never_recorded(self):
        record_transfer(
            family_id=self.family.id,
            from_account_id=self.checking.id,
            to_account_id=self.card.id,
            description="Pagamento fatura 2026-11",
            amount=Decimal("300"),
            competence_date=date(2026, 12, 4),
            created_by_member_id=self.member.id,
        )
        page = self.preview(
            HEADER + "2026-12-02,Loja,100.00\n2026-12-03,Mercado,50.00\n"
            "2026-12-03,Padaria,50.00\n2026-12-03,Farmácia,50.00\n"
            "2026-12-04,Estorno Loja,-30.00\n2026-12-05,Pagamento recebido,-300.00\n"
            "2026-12-06,Pagamento recebido,-7.00\n"
        )
        self.assertContains(page, "já registrado no sistema", count=1)
        self.assertContains(page, "não encontrei no sistema", count=1)
        self.assertContains(page, "ela ficará R$ 30,00 acima da fatura do banco")
        self.assertEqual((page.context["total"], page.context["expected"]), (250, 220))
        # Nem com uma escolha forjada o estorno entra.
        res = self.confirm(page, row_4=str(self.salary.id), bank_total="220,00")
        self.assertContains(res, "Gravados: 4. Não importados: 3.")
        self.assertNotContains(res, "diferem")
        self.assertEqual(Transaction.objects.filter(type="INCOME").count(), 0)
        self.assertEqual(self.total(), 250)

    def test_totals_are_compared_without_blocking(self):
        page = self.preview(HEADER + "2026-12-02,A,10.00\n2026-12-03,B,20.00\n")
        sent = {
            "action": "review",
            "packed": self.packed(page),
            "row_0": "skip",
            "row_1": str(self.category.id),
        }
        for bank, text in (("20,00", "Confere com o total"), ("30,00", "Diferença de R$")):
            res = self.client.post(IMPORT, {**sent, "bank_total": bank})
            self.assertContains(res, text)
            self.assertEqual(res.context["total"], 20)
            self.assertEqual(res.context["listed"][0]["selected"], "skip")
        res = self.client.post(IMPORT, {**sent, "bank_total": "x"})
        self.assertContains(res, "Valor inválido")
        self.assertFalse(Transaction.objects.exists())
        res = self.confirm(page, bank_total="35,00")
        self.assertContains(res, "diferem em R$ 5,00")
        self.assertEqual(self.total(), 30)

    def test_paid_statement_is_refused(self):
        content = HEADER + "2026-12-02,A,10.00\n"
        page = self.preview(content)
        self.buy()
        self.pay(CreditCardStatement.objects.get())
        self.assertContains(self.preview(content), "já está paga no sistema")
        self.assertContains(self.confirm(page), "já está paga no sistema")
        self.assertFalse(BankStatementImport.objects.exists())

    def test_undo_restores_the_total_unless_paid(self):
        self.buy(amount="40,00")
        self.run_card(HEADER + "2026-12-02,A,10.00\n2026-12-03,B,20.00\n")
        self.assertEqual(self.total(), 70)
        url = f"{IMPORT}{BankStatementImport.objects.get().id}/"
        self.assertContains(self.client.get(url), "A fatura 12/2026 tem agora")
        self.assertContains(self.client.get(f"{url}desfazer/"), "o total da fatura volta")
        self.pay(CreditCardStatement.objects.get())
        for method in (self.client.get, self.client.post):
            res = method(f"{url}desfazer/", follow=True)
            self.assertContains(res, "já foi paga, por isso")
        self.assertEqual(self.total(), 70)

        month = date(2027, 1, 1)
        self.run_card(HEADER + "2026-12-15,C,5.00\n", month)
        record = BankStatementImport.objects.order_by("-imported_at").first()
        self.assertEqual(self.total(month), 5)
        self.client.post(f"{IMPORT}{record.id}/desfazer/")
        self.assertEqual(self.total(month), 0)
        self.assertEqual(self.total(), 70)


class InstallmentTests(CardImportTestCase):
    def test_only_the_line_of_the_file_is_created(self):
        self.run_card(HEADER + "2026-12-02,Loja - Parcela 3/10,50.00\n")
        self.assertEqual(Transaction.objects.count(), 1)
        page = self.preview(HEADER + "2027-01-02,Loja - Parcela 4/10,50.00\n")
        self.assertEqual(self.matches(page), [("Loja - Parcela 4/10", "new")])

    def test_original_purchase_date_becomes_the_month_of_the_installment(self):
        """A mesma regra das parcelas criadas pelo sistema, usada nos orçamentos."""
        self.buy(amount="150,00", installments="3", competence_date="2026-10-05")
        [third] = Transaction.objects.filter(description__endswith="(3/3)")
        self.assertEqual(third.competence_date, date(2026, 12, 5))
        self.run_card(HEADER + "2026-10-05,Loja 3/6,70.00\n2026-12-01,X,1.00\n", DECEMBER)
        imported = Transaction.objects.get(total_amount=70)
        self.assertEqual(imported.competence_date, date(2026, 12, 5))
        spent = get_expenses_by_category(self.family.id, DECEMBER)
        self.assertEqual(spent[self.category.id], 121)
        # O arquivo seguinte traz a mesma data, com outro número.
        page = self.preview(HEADER + "2026-10-05,Loja 4/6,70.00\n", month="2027-01-01")
        self.assertEqual(self.matches(page), [("Loja 4/6", "new")])

    def test_installment_recorded_by_hand_is_recognized(self):
        self.buy(amount="100,00", installments="3", description="Geladeira")
        # O centavo que sobra pode estar em outra parcela no banco.
        lines = {
            DECEMBER: "2026-12-07,LOJA X 1/3,33.33\n",
            date(2027, 1, 1): "2026-12-07,LOJA X 2/3,33.33\n",
            date(2027, 2, 1): "2027-02-01,LOJA X 3/3,33.34\n",
        }
        for month, line in lines.items():
            with self.subTest(month=month):
                page = self.preview(HEADER + line, month=month.isoformat())
                [item] = page.context["listed"]
                self.assertEqual((item["match"], item["selected"]), ("similar", "same"))
                self.assertEqual(item["found"].statement.reference_month, month)
                self.confirm(page)
                again = self.preview(HEADER + line, month=month.isoformat())
                self.assertEqual(len(again.context["recorded"]), 1)
        self.assertEqual(Transaction.objects.count(), 3)
        page = self.preview(HEADER + "2026-12-07,Outra 1/4,33.33\n")
        self.assertEqual(self.matches(page), [("Outra 1/4", "new")])


class CardDuplicateTests(CardImportTestCase):
    def test_same_overlapping_and_equal_lines(self):
        coffee = "2026-12-02,Café,5.00\n"
        self.run_card(HEADER + coffee * 2)
        self.assertEqual(Transaction.objects.count(), 2)
        Transaction.objects.filter(id=Transaction.objects.first().id).update(
            description="Café da manhã", total_amount=6
        )
        page = self.preview(HEADER + coffee * 3)
        self.assertEqual(len(page.context["recorded"]), 2)
        self.assertEqual(self.matches(page), [("Café", "new")])
        self.confirm(page)
        # A mesma linha em outra fatura também não se repete.
        page = self.preview(HEADER + coffee, month="2027-01-01")
        self.assertContains(page, "Não há compras novas")
        self.assertContains(page, "está na fatura 12/2026")

    def test_hand_typed_purchase_is_doubtful(self):
        self.buy(amount="42,00", description="Mercado", competence_date="2026-12-11")
        page = self.preview(HEADER + "2026-12-09,MERCADO SA,42.00\n", month="2026-12-01")
        self.assertEqual(self.matches(page), [("MERCADO SA", "similar")])
        self.assertContains(page, "que está na fatura 01/2027")
        self.assertContains(self.confirm(page), "Gravados: 0. Não importados: 1.")
        self.assertEqual(Transaction.objects.count(), 1)

    def test_double_submission_imports_once(self):
        page = self.preview(HEADER + "2026-12-02,A,10.00\n")
        self.confirm(page)
        self.assertContains(self.confirm(page), "já foi feita")
        self.assertEqual(self.total(), 10)


class CardAccessTests(CardImportTestCase):
    def test_each_step_belongs_to_the_person_and_family(self):
        step = self.upload(HEADER + "2026-12-02,A,10.00\n")
        self.assertContains(self.choose(step, month="2020-01-01"), "Escolha a fatura")
        page = self.choose(step)
        self.assertContains(self.confirm(page, packed=self.packed(step)), "expirou")
        res = self.confirm(page, row_0=f"transfer:{self.savings.id}")
        self.assertContains(res, "Linha 2: escolha")
        other = self.add_member(self.family, "outra", FamilyMember.Role.ADMIN)
        self.client.force_login(other)
        self.assertContains(self.choose(step), "expirou")
        self.assertContains(self.confirm(page), "expirou")
        viewer = self.add_member(self.family, "leitor", FamilyMember.Role.VIEWER)
        self.client.force_login(viewer)
        self.assertEqual(self.confirm(page).status_code, 403)
        self.assertFalse(Transaction.objects.exists())

    def test_foreign_card_is_refused(self):
        alien = self.account(Family.objects.create(name="Outra"), "Alheio", "CREDIT_CARD")
        res = self.send(HEADER + "2026-12-02,A,1.00\n", alien)
        self.assertContains(res, "conta ativa da família")
