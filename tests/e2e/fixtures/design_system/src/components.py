"""Sample component class helpers for design_system E2E fixture."""

from __future__ import annotations

COLORS = {"ok": "bg-emerald-700", "warn": "bg-amber-600"}


def badge_classes(kind: str, extra: str = "") -> str:
    """Return merged badge classes using static dictionary lookup."""
    from pywind import tw_merge

    return tw_merge(
        "inline-flex rounded-full px-3 py-1 text-xs", COLORS.get(kind, "bg-slate-600"), extra
    )
