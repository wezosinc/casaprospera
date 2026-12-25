from django.contrib import admin

from .models import Asset, FinancialGoal, InsurancePolicy, Liability


@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "current_value", "updated_at")
    list_filter = ("type",)


@admin.register(Liability)
class LiabilityAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "outstanding_balance", "interest_rate")
    list_filter = ("type",)


@admin.register(FinancialGoal)
class FinancialGoalAdmin(admin.ModelAdmin):
    list_display = ("name", "current_amount", "target_amount", "target_date")


@admin.register(InsurancePolicy)
class InsurancePolicyAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "coverage_amount", "monthly_premium", "expiration_date")
    list_filter = ("type",)
