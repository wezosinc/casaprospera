from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from config.api import api

urlpatterns = [
    path("", include("apps.web.urls")),
    # Com este nome, o Django mostra o link de senha esquecida no login do admin.
    path(
        "admin/password_reset/",
        RedirectView.as_view(pattern_name="web:app_password_reset"),
        name="admin_password_reset",
    ),
    path("admin/", admin.site.urls),
    path("api/", api.urls),
]
