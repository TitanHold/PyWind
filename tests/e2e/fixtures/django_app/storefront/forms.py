"""Sample Django form with Tailwind classes in widget attrs dict."""

from __future__ import annotations

from django import forms


class CheckoutForm(forms.Form):
    """Checkout form whose widget classes are absent from HTML templates."""

    email = forms.EmailField(
        widget=forms.TextInput(
            attrs={
                "class": (
                    "rounded-lg border-slate-300 px-3 py-2 "
                    "focus:border-teal-600 bg-brand text-white"
                )
            }
        )
    )
