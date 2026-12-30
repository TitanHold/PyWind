"""Opaque-box E2E tests for ``pywind.tw_merge()`` and ``pywind.tw()`` (Feature #20).

Embeds all 45 verified ``tailwind-merge@3.7.3`` cases from ``tw_merge_spec.md`` §6.
"""

from __future__ import annotations

import pytest

_VERIFIED_TW_MERGE_CASES: tuple[tuple[str, str], ...] = (
    ("p-4 px-2", "p-4 px-2"),
    ("px-2 p-4", "p-4"),
    ("px-2 pl-4", "px-2 pl-4"),
    ("pl-4 px-2", "px-2"),
    ("p-4 p-8", "p-8"),
    ("text-lg text-red-500", "text-lg text-red-500"),
    ("text-lg/6 leading-8", "text-lg/6 leading-8"),
    ("leading-8 text-lg/6", "text-lg/6"),
    ("leading-8 text-lg", "text-lg"),
    ("text-lg leading-8", "text-lg leading-8"),
    ("text-[14px] text-[#fff]", "text-[14px] text-[#fff]"),
    (
        "text-[length:var(--a)] text-[color:var(--b)]",
        "text-[length:var(--a)] text-[color:var(--b)]",
    ),
    ("text-(--a) text-(length:--b)", "text-(--a) text-(length:--b)"),
    ("bg-red-500/50 bg-blue-600", "bg-blue-600"),
    ("bg-red-500 bg-cover", "bg-red-500 bg-cover"),
    ("font-bold font-sans", "font-bold font-sans"),
    ("font-[700] font-[Inter]", "font-[Inter]"),
    ("font-[family-name:Inter] font-bold", "font-[family-name:Inter] font-bold"),
    ("font-[family-name:Inter] font-sans", "font-sans"),
    ("p-4! p-8", "p-4! p-8"),
    ("p-4! p-8!", "p-8!"),
    ("!p-4 p-8", "!p-4 p-8"),
    ("!p-4 p-8!", "p-8!"),
    ("hover:p-4 focus:p-8 hover:p-6", "focus:p-8 hover:p-6"),
    ("hover:focus:p-4 focus:hover:p-8", "focus:hover:p-8"),
    ("before:hover:p-4 hover:before:p-8", "before:hover:p-4 hover:before:p-8"),
    ("*:hover:p-4 hover:*:p-8", "*:hover:p-4 hover:*:p-8"),
    ("w-full size-10", "size-10"),
    ("size-10 w-full", "size-10 w-full"),
    ("shadow-sm shadow-red-500", "shadow-sm shadow-red-500"),
    ("shadow-lg/50 shadow-red-500/25", "shadow-lg/50 shadow-red-500/25"),
    ("shadow-lg shadow-none", "shadow-none"),
    ("ring ring-3 ring-blue-500", "ring-3 ring-blue-500"),
    ("outline outline-hidden outline-none", "outline outline-none"),
    ("rounded rounded-t-lg", "rounded rounded-t-lg"),
    ("rounded-t-lg rounded", "rounded"),
    ("border border-2 border-red-500 border-x-4", "border-2 border-red-500 border-x-4"),
    ("bg-linear-to-r bg-radial", "bg-radial"),
    ("flex grid block inline-flex hidden", "hidden"),
    ("truncate overflow-visible", "truncate overflow-visible"),
    ("sr-only not-sr-only", "not-sr-only"),
    ("@container @container/card", "@container/card"),
    ("px-2 m-4 px-4 custom-cls", "m-4 px-4 custom-cls"),
    ("text-shadow-sm text-shadow-red-500", "text-shadow-sm text-shadow-red-500"),
    ("inset-shadow-xs inset-shadow-blue-500", "inset-shadow-xs inset-shadow-blue-500"),
)

_ORDER_SENSITIVE_MODIFIERS = (
    "*",
    "**",
    "after",
    "backdrop",
    "before",
    "details-content",
    "file",
    "first-letter",
    "first-line",
    "marker",
    "placeholder",
    "selection",
)


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (10 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.parametrize(("raw", "expected"), _VERIFIED_TW_MERGE_CASES)
def test_all_45_verified_tw_merge_cases(raw: str, expected: str) -> None:
    from pywind import tw_merge

    assert tw_merge(raw) == expected


@pytest.mark.tier1
def test_multi_arg_variadic_merge() -> None:
    from pywind import tw_merge

    result = tw_merge(
        "inline-flex rounded-full px-3 py-1 text-xs bg-teal-700 text-white",
        None,
        "",
        "px-5 bg-rose-600",
    )
    assert result == "inline-flex rounded-full py-1 text-xs text-white px-5 bg-rose-600"


@pytest.mark.tier1
def test_tw_helper_joins_cleanly() -> None:
    from pywind import tw

    assert tw("flex", "gap-2", "p-4") == "flex gap-2 p-4"
    assert tw("p-2", None, "", "   ", "  p-4  ") == "p-2 p-4"


@pytest.mark.tier1
def test_opacity_conflict_same_group_and_non_conflict() -> None:
    from pywind import tw_merge

    assert tw_merge("bg-teal-700/80 bg-red-500/50") == "bg-red-500/50"
    assert tw_merge("bg-teal-700/80 bg-cover") == "bg-teal-700/80 bg-cover"


@pytest.mark.tier1
def test_padding_modifier_and_shorthand_order() -> None:
    from pywind import tw_merge

    assert tw_merge("p-2 p-6") == "p-6"
    assert tw_merge("p-2 hover:p-4 p-6") == "hover:p-4 p-6"
    assert tw_merge("px-4 p-2") == "p-2"
    assert tw_merge("p-2 px-4") == "p-2 px-4"


@pytest.mark.tier1
def test_font_inter_quirk_and_family_name() -> None:
    from pywind import tw_merge

    assert tw_merge("font-[Inter] font-sans") == "font-[Inter] font-sans"
    assert tw_merge("font-[Inter] font-bold") == "font-bold"
    assert tw_merge("font-[family-name:Inter] font-bold") == "font-[family-name:Inter] font-bold"
    assert tw_merge("font-[family-name:Inter] font-sans") == "font-sans"


@pytest.mark.tier1
def test_important_scope_isolation_with_variants() -> None:
    from pywind import tw_merge

    assert tw_merge("hover:p-4! hover:p-8") == "hover:p-4! hover:p-8"
    assert tw_merge("hover:p-4! hover:p-8!") == "hover:p-8!"
    assert tw_merge("hover:!p-4 hover:p-8!") == "hover:p-8!"


@pytest.mark.tier1
def test_logical_utility_conflicts() -> None:
    from pywind import tw_merge

    assert tw_merge("pbs-2 p-4") == "p-4"
    assert tw_merge("py-2 pbe-4") == "py-2 pbe-4"
    assert tw_merge("pbe-4 py-2") == "py-2"
    assert tw_merge("mbs-2 my-4") == "my-4"
    assert tw_merge("inset-s-2 inset-x-4") == "inset-x-4"
    assert tw_merge("inset-e-2 end-4") == "end-4"
    assert tw_merge("inset-bs-2 inset-y-4") == "inset-y-4"
    assert tw_merge("border-bs-2 border-y-4") == "border-y-4"
    assert tw_merge("border-be-red-500 border-y-blue-500") == "border-y-blue-500"


@pytest.mark.tier1
def test_container_postfix_lookup() -> None:
    from pywind import tw_merge

    assert tw_merge("@container @container/card") == "@container/card"
    assert tw_merge("@container/a @container/b") == "@container/b"


@pytest.mark.tier1
def test_commuting_non_order_sensitive_modifiers() -> None:
    from pywind import tw_merge

    assert tw_merge("hover:focus:p-4 focus:hover:p-8") == "focus:hover:p-8"
    assert tw_merge("dark:sm:hover:p-4 hover:dark:sm:p-8") == "hover:dark:sm:p-8"


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (10 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.parametrize("mod", _ORDER_SENSITIVE_MODIFIERS)
def test_all_12_order_sensitive_modifiers_do_not_commute(mod: str) -> None:
    from pywind import tw_merge

    pair = f"{mod}:hover:p-4 hover:{mod}:p-8"
    assert tw_merge(pair) == pair


@pytest.mark.tier2
def test_none_empty_whitespace_inputs() -> None:
    from pywind import tw_merge

    assert tw_merge() == ""
    assert tw_merge(None) == ""
    assert tw_merge("") == ""
    assert tw_merge("   \t\n  ") == ""
    assert tw_merge(None, "", "  p-4  ", None, "p-8") == "p-8"


@pytest.mark.tier2
def test_unknown_custom_classes_preserved_verbatim() -> None:
    from pywind import tw_merge

    assert (
        tw_merge("custom-a p-2 my_special--mod p-6 custom-b")
        == "custom-a my_special--mod p-6 custom-b"
    )


@pytest.mark.tier2
def test_arbitrary_properties_conflict_by_property_name() -> None:
    from pywind import tw_merge

    assert tw_merge("[color:red] [color:blue]") == "[color:blue]"
    assert tw_merge("[color:red] [background:blue]") == "[color:red] [background:blue]"
    assert tw_merge("hover:[color:red] [color:blue]") == "hover:[color:red] [color:blue]"


@pytest.mark.tier2
def test_mask_contain_translate_fvn_touch_conflicts() -> None:
    from pywind import tw_merge

    assert tw_merge("mask-r-from-10% mask-x-from-20%") == "mask-x-from-20%"
    assert tw_merge("mask-x-from-20% mask-r-from-10%") == "mask-x-from-20% mask-r-from-10%"
    assert tw_merge("contain-layout contain-strict") == "contain-strict"
    assert tw_merge("contain-strict contain-paint") == "contain-paint"
    assert tw_merge("translate-x-4 translate-none") == "translate-none"
    assert tw_merge("translate-none translate-x-4") == "translate-x-4"
    assert tw_merge("translate-x-4 translate-2") == "translate-2"
    assert tw_merge("ordinal normal-nums") == "normal-nums"
    assert tw_merge("normal-nums tabular-nums") == "tabular-nums"
    assert tw_merge("touch-pan-x touch-none") == "touch-none"
    assert tw_merge("touch-none touch-pan-x") == "touch-pan-x"


@pytest.mark.tier2
def test_sr_only_and_line_clamp_override_chains() -> None:
    from pywind import tw_merge

    assert tw_merge("p-4 flex sr-only") == "flex sr-only"
    assert tw_merge("flex line-clamp-2") == "line-clamp-2"
    assert tw_merge("line-clamp-2 flex") == "line-clamp-2 flex"


@pytest.mark.tier2
def test_colon_and_paren_inside_arbitrary_values() -> None:
    from pywind import tw_merge

    assert (
        tw_merge("bg-[url('https://a.com/x:y.png')] bg-cover")
        == "bg-[url('https://a.com/x:y.png')] bg-cover"
    )
    assert tw_merge("w-[calc(100%-2rem)] w-[calc(50%-1rem)]") == "w-[calc(50%-1rem)]"


@pytest.mark.tier2
def test_font_stretch_scrollbar_text_shadow_conflicts() -> None:
    from pywind import tw_merge

    assert tw_merge("font-stretch-50% font-stretch-condensed") == "font-stretch-condensed"
    assert tw_merge("scrollbar-thin scrollbar-none") == "scrollbar-none"
    assert (
        tw_merge("scrollbar-thumb-red-500 scrollbar-track-blue-500")
        == "scrollbar-thumb-red-500 scrollbar-track-blue-500"
    )
    assert tw_merge("text-shadow-sm text-shadow-none") == "text-shadow-none"


@pytest.mark.tier2
def test_lru_cache_eviction_and_repeat_consistency() -> None:
    from pywind import tw_merge

    items = [
        (f"p-{idx % 12} p-{(idx + 3) % 12} custom-{idx}", f"p-{(idx + 3) % 12} custom-{idx}")
        for idx in range(650)
    ]
    for raw, expected in items:
        assert tw_merge(raw) == expected
    for raw, expected in (*items[:50], *items[-50:]):
        assert tw_merge(raw) == expected


@pytest.mark.tier2
def test_tw_merge_idempotence() -> None:
    from pywind import tw_merge

    for raw, _ in _VERIFIED_TW_MERGE_CASES:
        merged = tw_merge(raw)
        assert tw_merge(merged) == merged
