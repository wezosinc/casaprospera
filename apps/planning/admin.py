from django.contrib import admin

from .models import Budget


@admin.register(Budget)
class BudgetAdmin(admin.ModelAdmin):
    list_display = ("reference_month", "category_id", "planned_amount", "family_id")
    list_filter = ("reference_month",)
