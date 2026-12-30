"""FastHTML E2E fixture app with explicit imports (verbatim star-import tested in S5)."""

from __future__ import annotations

from fasthtml.common import Main, Span, fast_app

from pywind import tw_merge
from pywind.fasthtml import pywind_headers

app, rt = fast_app(hdrs=pywind_headers("main.py"))


def badge(label: str, extra: str = "") -> Span:
    """Return a styled badge span using ``tw_merge``."""
    cls = tw_merge(
        "inline-flex rounded-full px-3 py-1 text-xs bg-teal-700 text-white",
        extra,
    )
    return Span(label, cls=cls)


@rt("/")
def get() -> Main:
    """Serve root FastHTML component."""
    return Main(badge("Pure Python"), cls="p-8 bg-slate-50")
