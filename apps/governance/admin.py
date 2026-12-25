from django.contrib import admin

from .forms import AdminLoginForm
from .models import Family, FamilyMember

admin.site.login_form = AdminLoginForm


class FamilyMemberInline(admin.TabularInline):
    model = FamilyMember
    extra = 1


@admin.register(Family)
class FamilyAdmin(admin.ModelAdmin):
    list_display = ("name", "created_at")
    search_fields = ("name",)
    inlines = [FamilyMemberInline]


@admin.register(FamilyMember)
class FamilyMemberAdmin(admin.ModelAdmin):
    list_display = ("display_name", "family", "user", "role", "created_at")
    list_filter = ("role", "family")
    search_fields = ("display_name", "user__username")
