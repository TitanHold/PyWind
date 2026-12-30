"""Views for storefront fixture."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render

from storefront.forms import CheckoutForm


def home(request: HttpRequest) -> HttpResponse:
    """Render storefront home template with form."""
    return render(request, "storefront/home.html", {"form": CheckoutForm()})
