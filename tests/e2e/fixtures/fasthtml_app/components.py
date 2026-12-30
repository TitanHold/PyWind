"""Additional component module for multi-source FastHTML scanning."""

from __future__ import annotations

from fasthtml.common import Div

from pywind import tw, tw_merge


def card(title: str) -> Div:
    """Return a card combining ``cls=``, ``tw()``, and ``tw_merge()``."""
    outer = tw("flex items-center")
    inner = tw_merge("p-2 p-4", "text-emerald-700")
    return Div(Div(title, cls=inner), cls=f"grid gap-4 {outer}")
