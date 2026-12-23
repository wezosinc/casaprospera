from django.contrib import admin

from .models import (
    CreditCardStatement,
    InstallmentPlan,
    Transaction,
    TransactionEntry,
    TransactionSplit,
)


class TransactionEntryInline(admin.TabularInline):
    model = TransactionEntry
    extra = 0


class TransactionSplitInline(admin.TabularInline):
    model = TransactionSplit
    extra = 0


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = (
        "description",
        "type",
        "total_amount",
        "competence_date",
        "cash_date",
        "status",
        "payment_method",
    )
    list_filter = ("type", "status", "payment_method", "competence_date")
    search_fields = ("description",)
    inlines = [TransactionEntryInline, TransactionSplitInline]


@admin.register(InstallmentPlan)
class InstallmentPlanAdmin(admin.ModelAdmin):
    list_display = ("description", "total_installments", "total_amount", "created_at")
    search_fields = ("description",)


@admin.register(CreditCardStatement)
class CreditCardStatementAdmin(admin.ModelAdmin):
    list_display = ("account_id", "reference_month", "closing_date", "due_date", "status")
    list_filter = ("status", "reference_month")
