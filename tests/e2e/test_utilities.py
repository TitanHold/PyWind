"""Opaque-box E2E tests for the full Tailwind v4.3.5 utility registry (Feature #12)."""

from __future__ import annotations

import css_inspect
import pytest

_ALL_26_FAMILIES = (
    "red",
    "orange",
    "amber",
    "yellow",
    "lime",
    "green",
    "emerald",
    "teal",
    "cyan",
    "sky",
    "blue",
    "indigo",
    "violet",
    "purple",
    "fuchsia",
    "pink",
    "rose",
    "slate",
    "gray",
    "zinc",
    "neutral",
    "stone",
    "mauve",
    "olive",
    "mist",
    "taupe",
)


def _rule(css: str, candidate: str) -> css_inspect.CSSBlock:
    sel = css_inspect.escape_class_selector(candidate)
    matches = css_inspect.find_rules(css, selector_exact=sel, layer="utilities")
    assert matches, f"Expected rule for {candidate!r} ({sel!r}) in @layer utilities"
    return matches[0][1]


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (18 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_layout_utilities() -> None:
    import pywind

    classes = (
        "block inline-block inline hidden flow-root contents list-item box-border box-content "
        "static fixed absolute relative sticky inset-0 top-4 right-2 bottom-1 left-3 z-50 "
        "float-start float-end clear-both isolate isolation-auto overflow-auto overflow-x-hidden "
        "overflow-y-scroll overscroll-contain visible invisible collapse columns-3 "
        "break-before-page break-inside-avoid break-after-column object-cover object-top-left "
        "aspect-video aspect-4/3"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.find_duplicate_at_blocks(css) == []
    assert css_inspect.rule_has_decl(_rule(css, "block"), "display", value_exact="block")
    assert css_inspect.rule_has_decl(_rule(css, "hidden"), "display", value_exact="none")
    assert css_inspect.rule_has_decl(
        _rule(css, "box-border"), "box-sizing", value_exact="border-box"
    )
    assert css_inspect.rule_has_decl(_rule(css, "sticky"), "position", value_exact="sticky")
    assert css_inspect.rule_has_decl(_rule(css, "z-50"), "z-index", value_exact="50")
    assert css_inspect.rule_has_decl(_rule(css, "float-start"), "float", value_exact="inline-start")
    assert css_inspect.rule_has_decl(
        _rule(css, "object-top-left"), "object-position", value_exact="left top"
    )
    aspect_decls = css_inspect.extract_declarations(_rule(css, "aspect-video"))
    assert css_inspect.resolve_var_value(css, aspect_decls["aspect-ratio"][0]) == "16 / 9"
    assert css_inspect.rule_has_decl(_rule(css, "aspect-4/3"), "aspect-ratio", value_exact="4/3")


@pytest.mark.tier1
def test_flex_and_grid_including_grid_cols_12() -> None:
    import pywind

    classes = (
        "flex inline-flex flex-row flex-col flex-wrap flex-nowrap flex-1 flex-auto flex-initial "
        "flex-none grow shrink basis-1/2 order-2 grid inline-grid grid-cols-12 grid-cols-subgrid "
        "col-span-4 col-start-2 col-end-7 grid-rows-3 row-span-2 grid-flow-row-dense "
        "auto-cols-fr auto-rows-min gap-4 gap-x-2 gap-y-3 items-center items-baseline-last "
        "justify-between justify-center-safe content-evenly place-items-center "
        "place-content-between place-self-end self-stretch"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "grid-cols-12"),
        "grid-template-columns",
        value_exact="repeat(12, minmax(0, 1fr))",
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "grid-cols-subgrid"), "grid-template-columns", value_exact="subgrid"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "col-span-4"), "grid-column", value_exact="span 4 / span 4"
    )
    assert css_inspect.rule_has_decl(_rule(css, "gap-x-2"), "column-gap", value_contains="2")
    assert css_inspect.rule_has_decl(_rule(css, "gap-y-3"), "row-gap", value_contains="3")
    assert css_inspect.rule_has_decl(
        _rule(css, "items-baseline-last"), "align-items", value_exact="last baseline"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "justify-center-safe"), "justify-content", value_exact="safe center"
    )


@pytest.mark.tier1
def test_spacing_and_space_y_child_margin() -> None:
    import pywind

    classes = (
        "p-6 px-3 py-1 pt-2 pr-4 pb-6 pl-8 p-px m-4 m-auto -mt-4 mx-auto "
        "space-y-4 space-x-4 space-y-reverse space-y-px -space-y-4"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "p-6"), "padding", value_contains="6")
    assert css_inspect.rule_has_decl(_rule(css, "px-3"), "padding-inline")
    assert css_inspect.rule_has_decl(_rule(css, "py-1"), "padding-block")
    assert css_inspect.rule_has_decl(_rule(css, "mx-auto"), "margin-inline", value_exact="auto")

    space_y = css_inspect.find_rules(
        css, selector_contains=":where(.space-y-4 > :not(:last-child))", layer="utilities"
    )
    assert space_y
    sy_rule = space_y[0][1]
    assert css_inspect.rule_has_decl(sy_rule, "--tw-space-y-reverse", value_exact="0")
    assert css_inspect.rule_has_decl(sy_rule, "margin-block-start")
    assert css_inspect.rule_has_decl(sy_rule, "margin-block-end")
    assert not css_inspect.rule_has_decl(sy_rule, "gap")

    space_x = css_inspect.find_rules(
        css, selector_contains=":where(.space-x-4 > :not(:last-child))", layer="utilities"
    )
    assert space_x
    assert css_inspect.rule_has_decl(space_x[0][1], "margin-inline-start")
    assert css_inspect.rule_has_decl(space_x[0][1], "margin-inline-end")

    space_rev = css_inspect.find_rules(css, selector_contains="space-y-reverse", layer="utilities")
    assert any(
        css_inspect.rule_has_decl(r, "--tw-space-y-reverse", value_exact="1") for _, r in space_rev
    )
    props = css_inspect.get_at_property_blocks(css)
    assert "--tw-space-y-reverse" in props
    assert "--tw-space-x-reverse" in props


@pytest.mark.tier1
def test_sizing_physical_and_logical() -> None:
    import pywind

    classes = (
        "w-full w-1/2 w-screen w-fit w-max w-min min-w-0 max-w-sm max-w-xs "
        "h-screen h-dvh h-svh h-lvh h-lh min-h-fit max-h-full size-10 size-full "
        "inline-full block-full min-inline-4 max-inline-4 min-block-4 max-block-4"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "w-full"), "width", value_exact="100%")
    assert css_inspect.rule_has_decl(_rule(css, "w-1/2"), "width", value_exact="calc(1 / 2 * 100%)")
    size_rule = _rule(css, "size-10")
    assert css_inspect.rule_has_decl(size_rule, "width")
    assert css_inspect.rule_has_decl(size_rule, "height")
    assert css_inspect.rule_has_decl(_rule(css, "h-dvh"), "height", value_exact="100dvh")
    assert css_inspect.rule_has_decl(_rule(css, "h-lh"), "height", value_exact="1lh")
    assert css_inspect.rule_has_decl(_rule(css, "inline-full"), "inline-size", value_exact="100%")
    assert css_inspect.rule_has_decl(_rule(css, "block-full"), "block-size", value_exact="100%")
    assert css_inspect.rule_has_decl(_rule(css, "min-inline-4"), "min-inline-size")
    assert css_inspect.rule_has_decl(_rule(css, "max-block-4"), "max-block-size")


@pytest.mark.tier1
def test_logical_block_and_inline_utilities() -> None:
    import pywind

    classes = (
        "mbs-4 mbe-4 -mbs-2 mbs-auto pbs-4 pbe-4 ps-3 pe-5 inset-s-4 inset-e-4 -inset-s-2 "
        "inset-bs-4 inset-be-4 scroll-mbs-4 scroll-mbe-4 scroll-pbs-4 scroll-pbe-4 "
        "border-bs border-be border-s border-e rounded-s rounded-e rounded-ss rounded-se "
        "rounded-ee rounded-es"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "mbs-4"), "margin-block-start")
    assert css_inspect.rule_has_decl(_rule(css, "mbe-4"), "margin-block-end")
    assert css_inspect.rule_has_decl(_rule(css, "pbs-4"), "padding-block-start")
    assert css_inspect.rule_has_decl(_rule(css, "pbe-4"), "padding-block-end")
    assert css_inspect.rule_has_decl(_rule(css, "inset-s-4"), "inset-inline-start")
    assert css_inspect.rule_has_decl(_rule(css, "inset-e-4"), "inset-inline-end")
    assert css_inspect.rule_has_decl(_rule(css, "inset-bs-4"), "inset-block-start")
    assert css_inspect.rule_has_decl(_rule(css, "inset-be-4"), "inset-block-end")
    assert css_inspect.rule_has_decl(_rule(css, "scroll-mbs-4"), "scroll-margin-block-start")
    assert css_inspect.rule_has_decl(_rule(css, "scroll-pbe-4"), "scroll-padding-block-end")
    assert css_inspect.rule_has_decl(
        _rule(css, "border-bs"), "border-block-start-width", value_exact="1px"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "border-be"), "border-block-end-width", value_exact="1px"
    )
    assert css_inspect.rule_has_decl(_rule(css, "rounded-ss"), "border-start-start-radius")
    assert css_inspect.rule_has_decl(_rule(css, "rounded-ee"), "border-end-end-radius")


@pytest.mark.tier1
def test_typography_and_v4_3_font_features() -> None:
    import pywind

    classes = (
        "text-xs text-base text-lg text-9xl font-sans font-serif font-mono font-thin font-semibold "
        "font-bold font-black italic not-italic antialiased subpixel-antialiased tracking-tight "
        "leading-relaxed text-center text-start underline overline line-through no-underline "
        "decoration-wavy decoration-2 underline-offset-4 uppercase lowercase capitalize "
        "normal-case truncate text-ellipsis text-clip text-balance text-pretty whitespace-nowrap "
        "hyphens-auto tabular-nums oldstyle-nums ordinal slashed-zero diagonal-fractions "
        "normal-nums indent-4 line-clamp-3 list-disc list-decimal list-inside align-middle tab-4 "
        "wrap-break-word wrap-anywhere wrap-normal font-stretch-condensed font-stretch-50% "
        "font-features-['smcp']"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "wrap-break-word"), "overflow-wrap", value_exact="break-word"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "wrap-anywhere"), "overflow-wrap", value_exact="anywhere"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "wrap-normal"), "overflow-wrap", value_exact="normal"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "font-stretch-condensed"), "font-stretch", value_exact="condensed"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "font-stretch-50%"), "font-stretch", value_exact="50%"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "font-features-['smcp']"), "font-feature-settings", value_exact="'smcp'"
    )
    trunc = _rule(css, "truncate")
    assert css_inspect.rule_has_decl(trunc, "overflow", value_exact="hidden")
    assert css_inspect.rule_has_decl(trunc, "text-overflow", value_exact="ellipsis")
    assert css_inspect.rule_has_decl(trunc, "white-space", value_exact="nowrap")
    assert css_inspect.rule_has_decl(
        _rule(css, "tabular-nums"), "--tw-numeric-spacing", value_exact="tabular-nums"
    )


@pytest.mark.tier1
def test_backgrounds_and_gradients_linear_vs_legacy() -> None:
    import pywind

    classes = (
        "bg-teal-700 bg-cover bg-contain bg-auto bg-center bg-top-left bg-no-repeat bg-repeat-x "
        "bg-fixed bg-local bg-scroll bg-clip-text bg-origin-padding bg-none bg-linear-to-r "
        "bg-linear-45 bg-gradient-to-r bg-radial bg-conic from-red-500 via-amber-500 via-none "
        "to-blue-500"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    lin = _rule(css, "bg-linear-to-r")
    assert css_inspect.rule_has_decl(lin, "--tw-gradient-position", value_exact="to right")
    assert css_inspect.rule_has_decl(
        lin, "--tw-gradient-position", value_exact="to right in oklab", include_nested_supports=True
    )
    legacy = _rule(css, "bg-gradient-to-r")
    assert css_inspect.rule_has_decl(
        legacy, "--tw-gradient-position", value_exact="to right in oklab"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-linear-45"), "--tw-gradient-position", value_contains="45deg"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-radial"), "background-image", value_contains="radial-gradient("
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-conic"), "background-image", value_contains="conic-gradient("
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "via-none"), "--tw-gradient-via-stops", value_exact="initial"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-top-left"), "background-position", value_exact="left top"
    )
    props = css_inspect.get_at_property_blocks(css)
    for prop in (
        "--tw-gradient-from",
        "--tw-gradient-via",
        "--tw-gradient-to",
        "--tw-gradient-stops",
    ):
        assert prop in props


@pytest.mark.tier1
def test_mask_utilities() -> None:
    import pywind

    classes = (
        "mask-none mask-add mask-subtract mask-intersect mask-exclude mask-alpha mask-luminance "
        "mask-match mask-type-alpha mask-type-luminance mask-auto mask-cover mask-contain "
        "mask-center mask-top-left mask-repeat mask-no-repeat mask-repeat-x mask-clip-border "
        "mask-no-clip mask-origin-border mask-circle mask-ellipse mask-radial-closest-side "
        "mask-radial-at-center mask-r-from-4 mask-r-to-8 mask-x-from-4 mask-y-to-4 "
        "mask-linear-45 mask-conic-90 mask-size-[10px] mask-position-[10px]"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "mask-intersect"), "mask-composite", value_exact="intersect"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "mask-match"), "mask-mode", value_exact="match-source"
    )
    assert css_inspect.rule_has_decl(_rule(css, "mask-no-clip"), "mask-clip", value_exact="no-clip")
    assert css_inspect.rule_has_decl(
        _rule(css, "mask-circle"), "--tw-mask-radial-shape", value_exact="circle"
    )
    mr = _rule(css, "mask-r-from-4")
    assert css_inspect.rule_has_decl(mr, "mask-image")
    assert css_inspect.rule_has_decl(mr, "--tw-mask-right-from-position")
    props = css_inspect.get_at_property_blocks(css)
    # In Tailwind v4.3.5, --tw-mask-radial-shape is only registered when a radial stop utility
    # (e.g. mask-radial-from-*) references var(--tw-mask-radial-shape).
    for prop in ("--tw-mask-linear", "--tw-mask-right-from-color"):
        assert prop in props


@pytest.mark.tier1
def test_borders_divides_outlines_rings_inset_rings() -> None:
    import pywind

    classes = (
        "rounded rounded-xl rounded-4xl rounded-full border border-2 border-slate-700 "
        "border-dashed divide-y divide-x divide-slate-200 divide-dashed divide-y-reverse "
        "outline outline-hidden outline-none outline-offset-4 -outline-offset-2 ring ring-3 "
        "ring-blue-500 ring-inset ring-offset-2 inset-ring inset-ring-2 inset-ring-blue-500"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()

    oh = _rule(css, "outline-hidden")
    assert css_inspect.rule_has_decl(oh, "outline-style", value_exact="none")
    assert any(
        c.at_name == "media" and "forced-colors:active" in css_inspect.normalize_at_header(c.header)
        for c in oh.children
    )
    on = _rule(css, "outline-none")
    assert css_inspect.rule_has_decl(on, "outline-style", value_exact="none")
    assert not any("forced-colors" in c.header for c in on.children)

    ring_rule = _rule(css, "ring")
    assert css_inspect.rule_has_decl(
        ring_rule, "--tw-ring-shadow", value_contains="calc(1px + var(--tw-ring-offset-width))"
    )
    assert css_inspect.rule_has_decl(
        ring_rule, "--tw-ring-shadow", value_contains="var(--tw-ring-color, currentcolor)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "ring-3"),
        "--tw-ring-shadow",
        value_contains="calc(3px + var(--tw-ring-offset-width))",
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "inset-ring"),
        "--tw-inset-ring-shadow",
        value_contains="inset 0 0 0 1px var(--tw-inset-ring-color, currentcolor)",
    )
    assert css_inspect.find_rules(
        css, selector_contains=":where(.divide-y > :not(:last-child))", layer="utilities"
    )
    r4 = css_inspect.extract_declarations(_rule(css, "rounded-4xl"))
    assert css_inspect.resolve_var_value(css, r4["border-radius"][0]) == "2rem"


@pytest.mark.tier1
def test_effects_four_shadow_scales_and_blend_modes() -> None:
    import pywind

    classes = (
        "shadow shadow-2xs shadow-xs shadow-sm shadow-md shadow-lg shadow-xl shadow-2xl "
        "shadow-none shadow-red-500 shadow-initial inset-shadow-2xs inset-shadow-xs "
        "inset-shadow-sm inset-shadow-blue-500 inset-shadow-initial drop-shadow drop-shadow-xs "
        "drop-shadow-md drop-shadow-2xl drop-shadow-none text-shadow-2xs text-shadow-xs "
        "text-shadow-sm text-shadow-md text-shadow-lg text-shadow-red-500 text-shadow-initial "
        "opacity-50 mix-blend-multiply mix-blend-plus-darker mix-blend-plus-lighter "
        "bg-blend-overlay bg-blend-luminosity"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "shadow-sm"), "--tw-shadow")
    assert css_inspect.rule_has_decl(_rule(css, "inset-shadow-sm"), "--tw-inset-shadow")
    assert css_inspect.rule_has_decl(_rule(css, "drop-shadow-md"), "--tw-drop-shadow")
    assert css_inspect.rule_has_decl(_rule(css, "text-shadow-lg"), "text-shadow")
    assert css_inspect.rule_has_decl(_rule(css, "opacity-50"), "opacity", value_exact="50%")
    assert css_inspect.rule_has_decl(
        _rule(css, "mix-blend-plus-lighter"), "mix-blend-mode", value_exact="plus-lighter"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-blend-overlay"), "background-blend-mode", value_exact="overlay"
    )


@pytest.mark.tier1
def test_filters_and_backdrop_filters() -> None:
    import pywind

    classes = (
        "blur-xs blur-sm blur-md brightness-50 contrast-125 grayscale hue-rotate-90 "
        "-hue-rotate-45 invert saturate-150 sepia backdrop-blur-md backdrop-brightness-75 "
        "backdrop-contrast-125 backdrop-grayscale backdrop-hue-rotate-45 backdrop-invert "
        "backdrop-opacity-50 backdrop-saturate-150 backdrop-sepia"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    bd = _rule(css, "backdrop-blur-md")
    assert css_inspect.rule_has_decl(bd, "-webkit-backdrop-filter")
    assert css_inspect.rule_has_decl(bd, "backdrop-filter")
    assert css_inspect.rule_has_decl(
        _rule(css, "-hue-rotate-45"), "--tw-hue-rotate", value_contains="calc(45deg * -1)"
    )


@pytest.mark.tier1
def test_tables() -> None:
    import pywind

    classes = (
        "table table-auto table-fixed caption-top caption-bottom border-collapse border-separate "
        "border-spacing-4 border-spacing-x-2 border-spacing-y-2"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "table-fixed"), "table-layout", value_exact="fixed")
    assert css_inspect.rule_has_decl(
        _rule(css, "caption-bottom"), "caption-side", value_exact="bottom"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "border-collapse"), "border-collapse", value_exact="collapse"
    )
    assert css_inspect.rule_has_decl(_rule(css, "border-spacing-x-2"), "--tw-border-spacing-x")


@pytest.mark.tier1
def test_transitions_and_animations_emit_keyframes() -> None:
    import pywind

    classes = (
        "transition transition-all transition-colors transition-opacity transition-shadow "
        "transition-transform transition-none transition-discrete transition-normal duration-300 "
        "duration-initial ease-in ease-out ease-in-out ease-linear delay-150 "
        "animate-spin animate-ping animate-pulse animate-bounce animate-none"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "transition-discrete"), "transition-behavior", value_exact="allow-discrete"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "duration-300"), "transition-duration", value_exact="300ms"
    )
    kfs = css_inspect.get_keyframes(css)
    for name in ("spin", "ping", "pulse", "bounce"):
        assert name in kfs


@pytest.mark.tier1
def test_transforms_2d_and_3d() -> None:
    import pywind

    classes = (
        "translate-x-4 -translate-x-1/2 translate-z-4 translate-3d translate-none "
        "scale-105 scale-x-50 scale-z-110 scale-3d scale-none rotate-45 -rotate-45 rotate-none "
        "rotate-x-45 rotate-y-45 rotate-z-45 skew-x-6 skew-y-6 -skew-4 perspective-dramatic "
        "perspective-distant perspective-origin-center transform-gpu transform-cpu transform-none "
        "transform-3d transform-flat transform-border backface-hidden backface-visible "
        "origin-top-left"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "scale-105"), "scale")
    assert css_inspect.rule_has_decl(_rule(css, "rotate-45"), "rotate", value_exact="45deg")
    assert css_inspect.rule_has_decl(_rule(css, "translate-x-4"), "translate")
    rx = _rule(css, "rotate-x-45")
    assert css_inspect.rule_has_decl(rx, "--tw-rotate-x", value_exact="rotateX(45deg)")
    assert css_inspect.rule_has_decl(rx, "transform")
    assert css_inspect.rule_has_decl(
        _rule(css, "transform-3d"), "transform-style", value_exact="preserve-3d"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "backface-hidden"), "backface-visibility", value_exact="hidden"
    )


@pytest.mark.tier1
def test_interactivity_and_scrollbars() -> None:
    import pywind

    classes = (
        "cursor-pointer cursor-grab cursor-not-allowed select-none select-text resize resize-y "
        "resize-none pointer-events-none pointer-events-auto appearance-none touch-auto "
        "touch-pan-x touch-pinch-zoom snap-x snap-mandatory snap-center snap-always scroll-smooth "
        "scroll-auto scroll-m-4 scroll-p-4 scrollbar-auto scrollbar-thin scrollbar-none "
        "scrollbar-gutter-auto scrollbar-gutter-stable scrollbar-gutter-both "
        "scrollbar-thumb-teal-700 scrollbar-track-slate-100 accent-teal-700 caret-red-500 "
        "will-change-transform"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "scrollbar-thin"), "scrollbar-width", value_exact="thin"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "scrollbar-none"), "scrollbar-width", value_exact="none"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "scrollbar-gutter-both"), "scrollbar-gutter", value_exact="stable both-edges"
    )
    assert css_inspect.rule_has_decl(_rule(css, "scrollbar-thumb-teal-700"), "--tw-scrollbar-thumb")
    sel_none = _rule(css, "select-none")
    assert css_inspect.rule_has_decl(sel_none, "-webkit-user-select", value_exact="none")
    assert css_inspect.rule_has_decl(sel_none, "user-select", value_exact="none")


@pytest.mark.tier1
def test_svg_a11y_and_v4_1_to_4_3_misc() -> None:
    import pywind

    classes = (
        "fill-none fill-red-500 stroke-none stroke-2 stroke-teal-700 sr-only not-sr-only "
        "forced-color-adjust-none forced-color-adjust-auto field-sizing-content "
        "field-sizing-fixed scheme-normal scheme-dark scheme-light scheme-light-dark "
        "scheme-only-dark scheme-only-light zoom-4 zoom-125 contain-none contain-content "
        "contain-strict contain-size contain-inline-size contain-layout contain-paint "
        "contain-style"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    sr = _rule(css, "sr-only")
    assert css_inspect.rule_has_decl(sr, "position", value_exact="absolute")
    assert css_inspect.rule_has_decl(sr, "width", value_exact="1px")
    assert css_inspect.rule_has_decl(sr, "height", value_exact="1px")
    assert css_inspect.rule_has_decl(sr, "clip-path", value_exact="inset(50%)")
    assert css_inspect.rule_has_decl(
        _rule(css, "field-sizing-content"), "field-sizing", value_exact="content"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "scheme-light-dark"), "color-scheme", value_exact="light dark"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "scheme-only-dark"), "color-scheme", value_exact="only dark"
    )
    assert css_inspect.rule_has_decl(_rule(css, "zoom-4"), "zoom", value_exact="4%")
    assert css_inspect.rule_has_decl(_rule(css, "zoom-125"), "zoom", value_exact="125%")
    assert css_inspect.rule_has_decl(_rule(css, "contain-layout"), "--tw-contain-layout")
    assert css_inspect.rule_has_decl(_rule(css, "stroke-2"), "stroke-width", value_exact="2")
    assert css_inspect.rule_has_decl(_rule(css, "fill-none"), "fill", value_exact="none")


@pytest.mark.tier1
def test_container_and_named_container() -> None:
    import pywind

    res = pywind.compile(classes="@container @container/card container", preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "@container"), "container-type", value_exact="inline-size"
    )
    named = _rule(css, "@container/card")
    assert css_inspect.rule_has_decl(named, "container-type", value_exact="inline-size")
    assert css_inspect.rule_has_decl(named, "container-name", value_exact="card")
    assert css_inspect.rule_has_decl(_rule(css, "container"), "width", value_exact="100%")
    for bp in ("40rem", "48rem", "64rem", "80rem", "96rem"):
        assert css_inspect.find_all_blocks_matching(css, f"width >= {bp}", layer="utilities")


@pytest.mark.tier1
def test_all_26_color_families_and_black_white() -> None:
    import pywind

    tokens = [f"bg-{fam}-500" for fam in _ALL_26_FAMILIES]
    tokens.extend(
        f"bg-{fam}-{shade}"
        for fam in ("mauve", "olive", "mist", "taupe")
        for shade in (50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950)
    )
    tokens.extend(["bg-black", "text-white", "bg-transparent", "bg-current", "bg-inherit"])
    res = pywind.compile(classes=" ".join(tokens), preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    vars_map = css_inspect.get_theme_vars(css)
    for fam in _ALL_26_FAMILIES:
        assert vars_map[f"--color-{fam}-500"].startswith("oklch(")
    assert vars_map["--color-black"].lower() in ("#000", "#000000")
    assert "#0f1419" not in css.lower()
    assert vars_map["--color-white"].lower() in ("#fff", "#ffffff")
    teal = pywind.compile(classes="bg-teal-700", preflight=False)
    assert css_inspect.get_theme_vars(str(teal))["--color-teal-700"] == "oklch(51.1% 0.096 186.391)"


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (10 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_property_declarations_tree_shaken() -> None:
    import pywind

    minimal = str(pywind.compile(classes="p-4 flex", preflight=False))
    minimal_props = css_inspect.get_at_property_blocks(minimal)
    for unused_prop in (
        "--tw-mask-linear",
        "--tw-gradient-from",
        "--tw-border-style",
        "--tw-scrollbar-thumb",
        "--tw-shadow",
    ):
        assert unused_prop not in minimal_props

    heavy = str(
        pywind.compile(
            classes="border rotate-x-45 mask-r-from-4 scrollbar-thumb-red-500 space-y-4",
            preflight=False,
        )
    )
    heavy_props = css_inspect.get_at_property_blocks(heavy)
    for needed in (
        "--tw-border-style",
        "--tw-rotate-x",
        "--tw-mask-linear",
        "--tw-scrollbar-thumb",
        "--tw-space-y-reverse",
    ):
        assert needed in heavy_props
    assert css_inspect.get_layer_blocks(heavy, "properties")


@pytest.mark.tier2
def test_keyframes_tree_shaken() -> None:
    import pywind

    plain = str(pywind.compile(classes="flex", preflight=False))
    assert css_inspect.get_keyframes(plain) == {}
    spin = str(pywind.compile(classes="animate-spin", preflight=False))
    kfs = css_inspect.get_keyframes(spin)
    assert "spin" in kfs
    assert "bounce" not in kfs


@pytest.mark.tier2
def test_black_is_not_demo_hex_and_space_y_is_not_gap() -> None:
    import pywind

    css = str(pywind.compile(classes="bg-black text-black space-y-2", preflight=False))
    assert "#0f1419" not in css.lower()
    sy = css_inspect.find_rules(
        css, selector_contains=":where(.space-y-2 > :not(:last-child))", layer="utilities"
    )
    assert sy
    assert not css_inspect.rule_has_decl(sy[0][1], "gap")


@pytest.mark.tier2
@pytest.mark.parametrize(
    "preset",
    [
        "flex flex-col gap-3 p-6 bg-white dark:bg-slate-900 border rounded-xl shadow-md max-w-sm",
        (
            "flex flex-col gap-3 p-5 bg-white border rounded-xl shadow-md "
            "w-full max-w-sm transition hover:scale-105"
        ),
        "flex flex-col gap-2 p-5 bg-teal-700 text-white rounded-xl shadow-lg w-full max-w-sm",
        (
            "flex flex-col gap-3 p-6 bg-slate-900 text-white border border-slate-700 "
            "rounded-2xl shadow-xl w-full max-w-xs"
        ),
    ],
)
def test_hero_and_playground_presets_all_resolve(preset: str) -> None:
    import pywind

    res = pywind.compile(classes=preset, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert res.stats.utilities_emitted >= len(preset.split())
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
    for token in preset.split():
        assert css_inspect.find_rules(
            css, selector_contains=css_inspect.escape_class_selector(token), layer="utilities"
        ), token


@pytest.mark.tier2
def test_legacy_back_compat_aliases_still_emit() -> None:
    import pywind

    classes = (
        "flex-shrink-0 flex-grow-0 overflow-ellipsis decoration-slice decoration-clone "
        "break-words start-4 end-4 bg-left-top object-left-top shadow-inner max-w-prose "
        "max-w-screen-md bg-gradient-to-r"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "start-4"), "inset-inline-start")
    assert css_inspect.rule_has_decl(
        _rule(css, "break-words"), "overflow-wrap", value_exact="break-word"
    )
    assert css_inspect.rule_has_decl(_rule(css, "max-w-prose"), "max-width", value_contains="65ch")
    assert css_inspect.rule_has_decl(
        _rule(css, "shadow-inner"), "--tw-shadow", value_contains="inset 0 2px 4px"
    )


@pytest.mark.tier2
def test_removed_v3_and_invalid_v4_utilities_rejected() -> None:
    import pywind

    bad = (
        "bg-opacity-50 text-opacity-75 border-opacity-25 divide-opacity-50 "
        "ring-opacity-50 placeholder-opacity-50 mask-linear-to-r interpolate-size"
    )
    res = pywind.compile(classes=bad, preflight=False)
    for token in bad.split():
        assert token in res.unknown_candidates
        assert not css_inspect.find_rules(
            str(res),
            selector_exact=css_inspect.escape_class_selector(token),
            layer="utilities",
        )


@pytest.mark.tier2
def test_grid_cols_extreme_values_and_subgrid() -> None:
    import pywind

    res = pywind.compile(
        classes=(
            "grid-cols-1 grid-cols-12 grid-cols-16 grid-cols-24 grid-cols-none grid-cols-subgrid"
        ),
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "grid-cols-24"),
        "grid-template-columns",
        value_exact="repeat(24, minmax(0, 1fr))",
    )


@pytest.mark.tier2
def test_px_and_zero_edge_values() -> None:
    import pywind

    classes = (
        "p-0 p-px p-0.5 m-0 -m-px -inset-px top-full -top-full "
        "border-0 leading-px opacity-0 opacity-100"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "-m-px"), "margin", value_exact="-1px")
    assert css_inspect.rule_has_decl(_rule(css, "opacity-0"), "opacity", value_exact="0%")
    assert css_inspect.rule_has_decl(_rule(css, "opacity-100"), "opacity", value_exact="100%")


@pytest.mark.tier2
def test_shadow_scale_shift_v4_semantics() -> None:
    import pywind

    res = pywind.compile(
        classes=(
            "shadow-sm shadow-xs drop-shadow-sm drop-shadow-xs "
            "blur-sm blur-xs rounded-sm rounded-xs"
        ),
        preflight=False,
    )
    css = str(res)
    vars_map = css_inspect.get_theme_vars(css)
    assert vars_map["--radius-xs"] == "0.125rem"
    assert vars_map["--radius-sm"] == "0.25rem"
    assert vars_map["--blur-xs"] == "4px"
    assert vars_map["--blur-sm"] == "8px"
    assert (
        css_inspect.extract_declarations(_rule(css, "shadow-xs"))["--tw-shadow"]
        != css_inspect.extract_declarations(_rule(css, "shadow-sm"))["--tw-shadow"]
    )


@pytest.mark.tier2
def test_divide_and_border_color_default_currentcolor() -> None:
    import pywind

    css = str(pywind.compile(classes="border divide-y ring", preflight=False))
    assert "gray-200" not in css
    assert "blue-500" not in css
    assert css_inspect.rule_has_decl(
        _rule(css, "ring"), "--tw-ring-shadow", value_contains="currentcolor"
    )
