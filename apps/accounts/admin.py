from django.contrib import admin

from .models import Account, CreditCardConfig


class CreditCardConfigInline(admin.StackedInline):
    model = CreditCardConfig
    extra = 0


@admin.register(Account)
class AccountAdmin(admin.ModelAdmin):
    list_display = ("name", "type", "initial_balance", "owner_member_id", "is_active")
    list_filter = ("type", "is_active")
    search_fields = ("name",)
    inlines = [CreditCardConfigInline]


@admin.register(CreditCardConfig)
class CreditCardConfigAdmin(admin.ModelAdmin):
    list_display = ("account", "closing_day", "due_day", "limit_amount")
