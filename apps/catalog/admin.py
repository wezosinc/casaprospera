from django.contrib import admin

from .models import Category, CategoryGroup


class CategoryInline(admin.TabularInline):
    model = Category
    extra = 1


@admin.register(CategoryGroup)
class CategoryGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "dimension", "family_id")
    list_filter = ("dimension",)
    search_fields = ("name",)
    inlines = [CategoryInline]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "group", "default_nature", "default_priority", "is_active")
    list_filter = ("default_nature", "default_priority", "is_active", "group__dimension")
    search_fields = ("name", "group__name")
