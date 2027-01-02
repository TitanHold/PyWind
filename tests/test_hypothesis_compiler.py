"""Property-based tests for PyWind compiler and class conflict merger."""

from __future__ import annotations

import string

from hypothesis import given, settings
from hypothesis import strategies as st

import pywind

_SAFE_TOKEN_CHARS = string.ascii_lowercase + string.digits + "-_:/."
_CORE_UTILITIES = (
    "block",
    "flex",
    "grid",
    "hidden",
    "inline",
    "p-0",
    "p-2",
    "p-4",
    "px-3",
    "py-1",
    "m-0",
    "m-4",
    "bg-white",
    "bg-black",
    "text-sm",
    "text-lg",
    "font-bold",
    "rounded",
    "rounded-lg",
    "border",
)
_KNOWN_UTILITY_ST = st.sampled_from(_CORE_UTILITIES)
_HOSTILE_TOKEN_ST = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)),
    min_size=0,
    max_size=64,
)


def _balanced_braces(css: str) -> bool:
    depth = 0
    for ch in css:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


@settings(max_examples=75, deadline=None)
@given(tokens=st.lists(_KNOWN_UTILITY_ST, min_size=0, max_size=12))
def test_compile_known_utilities_is_order_independent_and_balanced(tokens: list[str]) -> None:
    forward = pywind.compile(classes=tokens, preflight=False)
    backward = pywind.compile(classes=list(reversed(tokens)), preflight=False)

    assert forward.css == backward.css
    assert forward.unknown_candidates == ()
    assert _balanced_braces(forward.css)
    assert forward.stats.raw_bytes == len(forward.css.encode("utf-8"))


@settings(max_examples=75, deadline=None)
@given(
    payload=st.lists(
        st.one_of(
            _HOSTILE_TOKEN_ST,
            st.text(alphabet=_SAFE_TOKEN_CHARS, min_size=1, max_size=24),
            st.just("content-['</style><script>alert(1)</script>']"),
            st.just("</style><script>"),
        ),
        min_size=0,
        max_size=8,
    )
)
def test_compile_never_emits_raw_script_or_style_close_tags(payload: list[str]) -> None:
    res = pywind.compile(classes=payload, preflight=False)
    lowered = res.css.lower()

    assert _balanced_braces(res.css)
    assert "</style" not in lowered
    assert "<script" not in lowered


@settings(max_examples=75, deadline=None)
@given(
    groups=st.lists(
        st.one_of(
            _KNOWN_UTILITY_ST,
            st.text(alphabet=_SAFE_TOKEN_CHARS, min_size=0, max_size=20),
            st.none(),
        ),
        min_size=0,
        max_size=12,
    )
)
def test_tw_merge_is_idempotent_and_returns_normalized_str(groups: list[str | None]) -> None:
    merged_once = pywind.tw_merge(*groups)
    merged_twice = pywind.tw_merge(merged_once)

    assert isinstance(merged_once, str)
    assert merged_once == merged_twice
    assert merged_once == merged_once.strip()
