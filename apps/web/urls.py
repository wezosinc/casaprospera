from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path
from django.views.generic import RedirectView

from .views import dashboard, register_view, suite_hub

app_name = "web"

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="web:suite", permanent=False), name="root"),
    path("suite/", suite_hub, name="suite"),
    path("register/", register_view, name="register"),
    path("login/", LoginView.as_view(template_name="web/login.html"), name="login"),
    path("dashboard/", dashboard, name="dashboard"),
    path("logout/", LogoutView.as_view(next_page="web:suite"), name="logout"),
]
