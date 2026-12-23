from django.urls import path

from .views import dashboard

app_name = "web"

urlpatterns = [
    path("", dashboard, name="dashboard"),
]
