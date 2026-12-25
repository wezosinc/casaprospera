from django.contrib import admin

from .models import AnnualBill, Budget


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = ("reference_month", "category_id", "planned_amount", "family_id")
    list_filter = ("reference_month",)


@admin.register(AnnualBill)
class AnnualBillAdmin(admin.ModelAdmin):
    list_display = ("name", "next_due", "amount", "family_id")
