import hashlib

from django.db import migrations


def link_transactions(apps, schema_editor):
    """Reconhece os lançamentos já importados antes de eles poderem ser editados.

    Não havia marca de origem: vale para os lançamentos simples das contas que já
    receberam um extrato, registrados até a última importação.
    """
    BankStatementImport = apps.get_model("integrations", "BankStatementImport")
    Entry = apps.get_model("ledger", "TransactionEntry")
    Transaction = apps.get_model("ledger", "Transaction")
    last_import = {}
    for account_id, imported_at in BankStatementImport.objects.values_list(
        "account_id", "imported_at"
    ):
        last_import[account_id] = max(
            imported_at, last_import.get(account_id, imported_at)
        )
    for account_id, imported_at in last_import.items():
        entries = Entry.objects.filter(
            account_id=account_id,
            transaction__type__in=["INCOME", "EXPENSE"],
            transaction__statement__isnull=True,
            transaction__created_at__lte=imported_at,
        ).select_related("transaction")
        for entry in entries.iterator():
            tx = entry.transaction
            text = (
                f"{account_id}|{tx.competence_date.isoformat()}"
                f"|{entry.amount:.2f}|{tx.description}"
            )
            Transaction.objects.filter(id=tx.id).update(
                import_key=hashlib.sha256(text.encode()).hexdigest()
            )


class Migration(migrations.Migration):
    dependencies = [
        ("integrations", "0001_initial"),
        ("ledger", "0002_transaction_import_key"),
    ]

    operations = [migrations.RunPython(link_transactions, migrations.RunPython.noop)]
