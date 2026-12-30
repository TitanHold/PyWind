"""Opaque-box E2E tests for arbitrary values, type hints, CSS vars & modifiers (Feature #14)."""

from __future__ import annotations

import css_inspect
import pytest


def _rule(css: str, candidate: str) -> css_inspect.CSSBlock:
    sel = css_inspect.escape_class_selector(candidate)
    matches = css_inspect.find_rules(css, selector_exact=sel, layer="utilities")
    assert matches, f"Expected rule for {candidate!r} ({sel!r}) in @layer utilities"
    return matches[0][1]


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (10 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_arbitrary_calc_hex_px_rgb() -> None:
    import pywind

    classes = "w-[calc(100%-2rem)] bg-[#0b6680] p-[26px] text-[rgb(11,102,128)]"
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    w_rule = _rule(css, "w-[calc(100%-2rem)]")
    assert css_inspect.rule_has_decl(w_rule, "width", value_contains="calc(")
    assert css_inspect.rule_has_decl(w_rule, "width", value_contains="100%")
    assert css_inspect.rule_has_decl(w_rule, "width", value_contains="2rem")
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-[#0b6680]"), "background-color", value_exact="#0b6680"
    )
    assert css_inspect.rule_has_decl(_rule(css, "p-[26px]"), "padding", value_exact="26px")
    assert css_inspect.rule_has_decl(
        _rule(css, "text-[rgb(11,102,128)]"), "color", value_exact="rgb(11,102,128)"
    )


@pytest.mark.tier1
def test_underscore_to_space_and_escaped_underscore() -> None:
    import pywind

    classes = (
        r"grid-cols-[1fr_500px_2fr] basis-[calc(50%_-_1rem)] "
        r"content-['foo\_bar'] bg-[url('/a_b.png')]"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "grid-cols-[1fr_500px_2fr]"),
        "grid-template-columns",
        value_exact="1fr 500px 2fr",
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "basis-[calc(50%_-_1rem)]"), "flex-basis", value_exact="calc(50% - 1rem)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, r"content-['foo\_bar']"), "--tw-content", value_exact="'foo_bar'"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-[url('/a_b.png')]"), "background-image", value_exact="url('/a_b.png')"
    )


@pytest.mark.tier1
def test_arbitrary_type_hints() -> None:
    import pywind

    classes = (
        "text-[length:var(--sz)] text-[color:var(--c)] font-[family-name:Inter] "
        "font-[weight:600] bg-[size:200%_100%] bg-[position:10px_20px] "
        "bg-[image:var(--hero)] border-[length:var(--bw)]"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "text-[length:var(--sz)]"), "font-size", value_exact="var(--sz)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "text-[color:var(--c)]"), "color", value_exact="var(--c)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "font-[family-name:Inter]"), "font-family", value_exact="Inter"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "font-[weight:600]"), "font-weight", value_exact="600"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-[size:200%_100%]"), "background-size", value_exact="200% 100%"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-[position:10px_20px]"), "background-position", value_exact="10px 20px"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-[image:var(--hero)]"), "background-image", value_exact="var(--hero)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "border-[length:var(--bw)]"), "border-width", value_exact="var(--bw)"
    )


@pytest.mark.tier1
def test_css_var_shorthand_untyped_and_typed() -> None:
    import pywind

    classes = (
        "bg-(--brand) p-(--pad) shadow-(--sh) text-(color:--brand) "
        "text-(length:--size) border-(length:--bw) font-(family-name:--ff) bg-(image:--img)"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-(--brand)"), "background-color", value_exact="var(--brand)"
    )
    assert css_inspect.rule_has_decl(_rule(css, "p-(--pad)"), "padding", value_exact="var(--pad)")
    assert css_inspect.rule_has_decl(
        _rule(css, "shadow-(--sh)"), "--tw-shadow", value_contains="var(--sh)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "text-(color:--brand)"), "color", value_exact="var(--brand)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "text-(length:--size)"), "font-size", value_exact="var(--size)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "border-(length:--bw)"), "border-width", value_exact="var(--bw)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "font-(family-name:--ff)"), "font-family", value_exact="var(--ff)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-(image:--img)"), "background-image", value_exact="var(--img)"
    )


@pytest.mark.tier1
def test_fractions() -> None:
    import pywind

    res = pywind.compile(classes="w-1/2 w-3/4 top-1/2 inset-1/3 aspect-4/3", preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "w-1/2"), "width", value_exact="calc(1 / 2 * 100%)")
    assert css_inspect.rule_has_decl(_rule(css, "w-3/4"), "width", value_exact="calc(3 / 4 * 100%)")
    assert css_inspect.rule_has_decl(_rule(css, "top-1/2"), "top", value_exact="calc(1 / 2 * 100%)")
    assert css_inspect.rule_has_decl(_rule(css, "aspect-4/3"), "aspect-ratio", value_exact="4/3")


@pytest.mark.tier1
def test_negatives() -> None:
    import pywind

    classes = "-mt-4 -inset-1/2 -z-10 -rotate-45 -translate-x-1/2 -space-x-4 -tracking-wide"
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "-mt-4"), "margin-top", value_exact="calc(var(--spacing) * -4)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "-inset-1/2"), "inset", value_exact="calc(calc(1 / 2 * 100%) * -1)"
    )
    assert css_inspect.rule_has_decl(_rule(css, "-z-10"), "z-index", value_exact="calc(10 * -1)")
    assert css_inspect.rule_has_decl(
        _rule(css, "-rotate-45"), "rotate", value_exact="calc(45deg * -1)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "-tracking-wide"),
        "letter-spacing",
        value_exact="calc(var(--tracking-wide) * -1)",
    )


@pytest.mark.tier1
def test_opacity_modifiers_with_color_mix_fallback() -> None:
    import pywind

    classes = (
        "bg-teal-700/80 bg-teal-700/[0.37] bg-teal-700/(--a) "
        "bg-white/50 bg-black/25 bg-[#0b6680]/50 shadow-red-500/50 shadow-lg/50"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_duplicate_at_blocks(css) == []

    teal = _rule(css, "bg-teal-700/80")
    assert css_inspect.rule_has_decl(teal, "background-color", value_contains="color-mix(in srgb")
    assert css_inspect.rule_has_decl(teal, "background-color", value_contains="80%")
    assert css_inspect.rule_has_decl(
        teal,
        "background-color",
        value_contains="color-mix(in oklab",
        include_nested_supports=True,
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-teal-700/[0.37]"),
        "background-color",
        value_contains="37%",
        include_nested_supports=True,
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-teal-700/(--a)"),
        "background-color",
        value_contains="var(--a)",
        include_nested_supports=True,
    )
    shadow_color = _rule(css, "shadow-red-500/50")
    assert css_inspect.rule_has_decl(
        shadow_color,
        "--tw-shadow-color",
        value_contains="color-mix(",
        include_nested_supports=True,
    )
    assert css_inspect.rule_has_decl(
        shadow_color,
        "--tw-shadow-color",
        value_contains="50%",
        include_nested_supports=True,
    )
    assert not css_inspect.rule_has_decl(shadow_color, "--tw-shadow-alpha")
    assert css_inspect.rule_has_decl(
        _rule(css, "shadow-lg/50"), "--tw-shadow-alpha", value_exact="50%"
    )


@pytest.mark.tier1
def test_line_height_modifiers() -> None:
    import pywind

    classes = "text-lg/7 text-lg/tight text-lg/none text-lg/[1.3] text-[20px]/[1.2] text-lg/(--lh)"
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "text-lg/7"), "line-height", value_exact="calc(var(--spacing) * 7)"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "text-lg/tight"), "line-height", value_exact="var(--leading-tight)"
    )
    assert css_inspect.rule_has_decl(_rule(css, "text-lg/none"), "line-height", value_exact="1")
    assert css_inspect.rule_has_decl(_rule(css, "text-lg/[1.3]"), "line-height", value_exact="1.3")
    t20 = _rule(css, "text-[20px]/[1.2]")
    assert css_inspect.rule_has_decl(t20, "font-size", value_exact="20px")
    assert css_inspect.rule_has_decl(t20, "line-height", value_exact="1.2")
    assert css_inspect.rule_has_decl(
        _rule(css, "text-lg/(--lh)"), "line-height", value_exact="var(--lh)"
    )


@pytest.mark.tier1
def test_gradient_color_space_modifiers() -> None:
    import pywind

    res = pywind.compile(
        classes="bg-linear-to-r/oklch bg-linear-to-r/srgb bg-linear-to-r/hsl",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    for space in ("oklch", "srgb", "hsl"):
        rule = _rule(css, f"bg-linear-to-r/{space}")
        assert css_inspect.rule_has_decl(
            rule,
            "--tw-gradient-position",
            value_contains=f"to right in {space}",
            include_nested_supports=True,
        )


@pytest.mark.tier1
def test_important_modifiers_valid_forms() -> None:
    import pywind

    classes = "p-4! hover:p-4! hover:!p-4 !p-4"
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    for candidate in classes.split():
        matches = css_inspect.find_rules(
            css,
            selector_contains=css_inspect.escape_class_selector(candidate).lstrip("."),
            layer="utilities",
        )
        assert matches, candidate
        assert css_inspect.rule_has_decl(matches[0][1], "padding", important=True)


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (10 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_arbitrary_commas_preserved_verbatim() -> None:
    import pywind

    res = pywind.compile(classes="grid-cols-[1fr,2fr] object-[50%,50%]", preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "grid-cols-[1fr,2fr]"), "grid-template-columns", value_exact="1fr,2fr"
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "object-[50%,50%]"), "object-position", value_exact="50%,50%"
    )


@pytest.mark.tier2
def test_unknown_type_hint_quirk_on_text() -> None:
    import pywind

    res = pywind.compile(classes="text-[shadow:1px_1px_2px_black]", preflight=False)
    css = str(res)
    rule = _rule(css, "text-[shadow:1px_1px_2px_black]")
    assert css_inspect.rule_has_decl(rule, "color", value_exact="1px 1px 2px black")
    assert not css_inspect.rule_has_decl(rule, "text-shadow")


@pytest.mark.tier2
def test_fraction_on_padding_rejected() -> None:
    import pywind

    res = pywind.compile(classes="p-1/2 px-1/4 flex", preflight=False)
    assert "p-1/2" in res.unknown_candidates
    assert "px-1/4" in res.unknown_candidates
    assert css_inspect.find_rules(str(res), selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_leading_important_before_variant_rejected() -> None:
    import pywind

    res = pywind.compile(classes="!hover:p-4 !sm:flex p-2", preflight=False)
    css = str(res)
    assert "!hover:p-4" in res.unknown_candidates
    assert "!sm:flex" in res.unknown_candidates
    rules = css_inspect.find_rules(css, layer="utilities")
    assert len(rules) == 1
    assert css_inspect.rule_has_decl(_rule(css, "p-2"), "padding", important=False)


@pytest.mark.tier2
def test_css_injection_chars_rejected() -> None:
    import pywind

    malicious = [
        "bg-[red;background:url(evil)]",
        "w-[10px}]",
        "p-[10px{color:red}]",
        "content-['<script>alert(1)</script>']",
        "content-['</style><script>x</script>']",
        "bg-[expression(alert(1))]",
        r"w-[10px\a;color:red]",
    ]
    res = pywind.compile(classes=" ".join([*malicious, "flex"]), preflight=False)
    css = str(res)
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.detect_css_injection(css) == []
    assert "url(evil)" not in css
    assert "<script" not in css.lower()
    assert "</style" not in css.lower()
    for token in malicious:
        assert token in res.unknown_candidates
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_unbalanced_parens_and_brackets_rejected() -> None:
    import pywind

    bad = "w-[calc(100%-2rem] w-[calc(100%-2rem))] bg-(--unclosed"
    res = pywind.compile(classes=f"{bad} p-4", preflight=False)
    css = str(res)
    assert css_inspect.check_brace_balance(css) == (True, None)
    for token in bad.split():
        assert token in res.unknown_candidates
    assert css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")


@pytest.mark.tier2
def test_empty_arbitrary_brackets_rejected() -> None:
    import pywind

    bad = "w-[] bg-[] p-() text-(color:)"
    res = pywind.compile(classes=f"{bad} flex", preflight=False)
    css = str(res)
    for token in bad.split():
        assert token in res.unknown_candidates
    rules = css_inspect.find_rules(css, layer="utilities")
    assert len(rules) == 1
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_opacity_boundary_values_and_keywords() -> None:
    import pywind

    classes = "bg-white/0 bg-white/100 bg-current/50 bg-transparent/50 bg-teal-700/2.5"
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-white/0"),
        "background-color",
        value_contains="0%",
        include_nested_supports=True,
    )
    white_100 = _rule(css, "bg-white/100")
    assert css_inspect.rule_has_decl(
        white_100,
        "background-color",
        value_exact="var(--color-white)",
        include_nested_supports=True,
    )
    assert not css_inspect.rule_has_decl(
        white_100,
        "background-color",
        value_contains="100%",
        include_nested_supports=True,
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-current/50"),
        "background-color",
        value_contains="currentcolor",
        include_nested_supports=True,
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-transparent/50"),
        "background-color",
        value_contains="transparent",
        include_nested_supports=True,
    )
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-teal-700/2.5"),
        "background-color",
        value_contains="2.5%",
        include_nested_supports=True,
    )


@pytest.mark.tier2
def test_arbitrary_property_utility() -> None:
    import pywind

    classes = (
        "[mask-type:luminance] [color:red] hover:[--my-var:12px] [grid-template-columns:1fr_2fr]"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "[mask-type:luminance]"), "mask-type", value_exact="luminance"
    )
    assert css_inspect.rule_has_decl(_rule(css, "[color:red]"), "color", value_exact="red")
    hv = css_inspect.find_rules(
        css,
        selector_contains="--my-var",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    assert hv
    assert css_inspect.rule_has_decl(hv[0][1], "--my-var", value_exact="12px")
    assert css_inspect.rule_has_decl(
        _rule(css, "[grid-template-columns:1fr_2fr]"),
        "grid-template-columns",
        value_exact="1fr 2fr",
    )


@pytest.mark.tier2
def test_arbitrary_property_injection_rejected() -> None:
    import pywind

    bad = "[color:red;background:blue] [evil}:red]"
    res = pywind.compile(classes=f"{bad} flex", preflight=False)
    css = str(res)
    assert css_inspect.detect_css_injection(css) == []
    assert css_inspect.check_brace_balance(css) == (True, None)
    for token in bad.split():
        assert token in res.unknown_candidates
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
