"""URL routing for Django E2E fixture."""

from __future__ import annotations

from django.urls import path
from storefront.views import home

urlpatterns = [
    path("", home, name="home"),
]
