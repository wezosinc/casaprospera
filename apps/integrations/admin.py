from django.contrib import admin

from .models import BankStatementImport, ImportRule


@admin.register(ImportRule)
class ImportRuleAdmin(admin.ModelAdmin):
    list_display = ("pattern", "category_id", "is_active", "family_id")
    list_filter = ("is_active",)
    search_fields = ("pattern",)


@admin.register(BankStatementImport)
class BankStatementImportAdmin(admin.ModelAdmin):
    list_display = ("filename", "source_type", "rows_count", "imported_at")
    list_filter = ("source_type",)
