from django.contrib.auth.views import LogoutView
from django.urls import path
from django.views.generic import RedirectView

from .views import dashboard, suite_hub

app_name = "web"

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="web:suite", permanent=False), name="root"),
    path("suite/", suite_hub, name="suite"),
    path("dashboard/", dashboard, name="dashboard"),
    path("logout/", LogoutView.as_view(next_page="web:suite"), name="logout"),
]
