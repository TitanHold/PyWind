"""Opaque-box E2E tests for v4.3.5 default @theme tokens and Preflight base layer (#10-#11)."""

from __future__ import annotations

import css_inspect
import pytest

_ALL_26_COLOR_FAMILIES = (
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


# ---------------------------------------------------------------------------
# Feature #10: Full Tailwind v4.3.5 default @theme tokens
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_all_26_color_families_including_v4_3_neutrals() -> None:
    import pywind

    classes = " ".join(
        f"bg-{fam}-{shade}" for fam in _ALL_26_COLOR_FAMILIES for shade in (50, 500, 950)
    )
    result = pywind.compile(classes=classes, preflight=False)
    css = str(result)
    assert result.unknown_candidates == ()
    vars_map = css_inspect.get_theme_vars(css)
    for fam in _ALL_26_COLOR_FAMILIES:
        for shade in (50, 500, 950):
            key = f"--color-{fam}-{shade}"
            assert key in vars_map, f"Missing {key}"
            assert vars_map[key].startswith("oklch("), vars_map[key]
    assert vars_map["--color-mauve-500"] == "oklch(54.2% 0.034 322.5)"
    assert vars_map["--color-olive-500"] == "oklch(58% 0.031 107.3)"
    assert vars_map["--color-mist-500"] == "oklch(56% 0.021 213.5)"
    assert vars_map["--color-taupe-500"] == "oklch(54.7% 0.021 43.1)"


@pytest.mark.tier1
def test_black_is_000_and_white_is_fff() -> None:
    import pywind

    result = pywind.compile(classes="bg-black bg-white text-black", preflight=False)
    css = str(result)
    vars_map = css_inspect.get_theme_vars(css)
    assert "#0f1419" not in css.lower()
    black_val = vars_map.get("--color-black", "").lower()
    white_val = vars_map.get("--color-white", "").lower()
    assert black_val in ("#000", "#000000")
    assert white_val in ("#fff", "#ffffff")


@pytest.mark.tier1
def test_updated_v4_3_5_font_sans_and_typography_scale() -> None:
    import pywind

    scales = (
        "xs",
        "sm",
        "base",
        "lg",
        "xl",
        "2xl",
        "3xl",
        "4xl",
        "5xl",
        "6xl",
        "7xl",
        "8xl",
        "9xl",
    )
    classes = "font-sans " + " ".join(f"text-{s}" for s in scales)
    result = pywind.compile(classes=classes, preflight=False)
    css = str(result)
    assert result.unknown_candidates == ()
    vars_map = css_inspect.get_theme_vars(css)
    font_sans = vars_map.get("--font-sans", "")
    assert "-apple-system" in font_sans
    assert "Segoe UI" in font_sans
    assert "Noto Sans" in font_sans
    for scale in scales:
        assert f"--text-{scale}" in vars_map
        assert f"--text-{scale}--line-height" in vars_map


@pytest.mark.tier1
def test_four_shadow_scales_and_radius_4xl() -> None:
    import pywind

    classes = (
        "shadow-2xs shadow-xl inset-shadow-sm drop-shadow-md text-shadow-lg rounded-xs rounded-4xl"
    )
    result = pywind.compile(classes=classes, preflight=False)
    css = str(result)
    assert result.unknown_candidates == ()
    vars_map = css_inspect.get_theme_vars(css)
    assert "--drop-shadow-md" in vars_map
    assert vars_map.get("--radius-xs") == "0.125rem"
    assert vars_map.get("--radius-4xl") == "2rem"
    for cand, prop, needle in (
        ("shadow-2xs", "--tw-shadow", "var(--tw-shadow-color, rgb(0 0 0 / 0.05))"),
        ("shadow-xl", "--tw-shadow", "var(--tw-shadow-color, rgb(0 0 0 / 0.1))"),
        ("inset-shadow-sm", "--tw-inset-shadow", "var(--tw-inset-shadow-color, rgb(0 0 0 / 0.05))"),
        ("text-shadow-lg", "text-shadow", "var(--tw-text-shadow-color, rgb(0 0 0 / 0.1))"),
    ):
        sel = css_inspect.escape_class_selector(cand)
        rules = css_inspect.find_rules(css, selector_exact=sel, layer="utilities")
        assert rules, f"Missing rule for {cand!r}"
        assert css_inspect.rule_has_decl(rules[0][1], prop, value_contains=needle)


@pytest.mark.tier1
def test_dynamic_python_theme_dict_override() -> None:
    import pywind

    result = pywind.compile(
        classes="bg-brand text-brand",
        theme={"--color-brand": "#0b6680"},
        preflight=False,
    )
    css = str(result)
    assert result.unknown_candidates == ()
    assert css_inspect.get_theme_vars(css).get("--color-brand") == "#0b6680"
    assert css_inspect.find_rules(css, selector_exact=".bg-brand", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".text-brand", layer="utilities")


@pytest.mark.tier2
def test_deprecated_inline_reference_tokens_available_without_root_leak() -> None:
    import pywind

    unused = pywind.compile(classes="flex", preflight=False)
    unused_vars = css_inspect.get_theme_vars(str(unused))
    for tok in (
        "--radius",
        "--shadow",
        "--shadow-inner",
        "--drop-shadow",
        "--blur",
        "--max-width-prose",
    ):
        assert tok not in unused_vars

    used = pywind.compile(
        classes="shadow rounded blur max-w-prose shadow-inner",
        preflight=False,
    )
    assert used.unknown_candidates == ()
    for cls in ("shadow", "rounded", "blur", "max-w-prose", "shadow-inner"):
        assert css_inspect.find_rules(str(used), selector_exact=f".{cls}", layer="utilities")


@pytest.mark.tier2
def test_animate_utilities_emit_referenced_keyframes_only() -> None:
    import pywind

    spin_css = str(pywind.compile(classes="animate-spin", preflight=False))
    spin_kf = css_inspect.get_keyframes(spin_css)
    assert "spin" in spin_kf
    assert "bounce" not in spin_kf

    bounce_css = str(pywind.compile(classes="animate-bounce", preflight=False))
    bounce_kf = css_inspect.get_keyframes(bounce_css)
    assert "bounce" in bounce_kf
    assert "spin" not in bounce_kf


@pytest.mark.tier2
def test_user_theme_overrides_default_token() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; @theme { --color-teal-700: #0b6680; }',
        classes="bg-teal-700",
        preflight=False,
    )
    vars_map = css_inspect.get_theme_vars(str(result))
    assert vars_map.get("--color-teal-700") == "#0b6680"


@pytest.mark.tier2
def test_full_theme_reset_clears_defaults() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; @theme { --*: initial; --color-only: #123456; }',
        classes="bg-teal-700 bg-only",
        preflight=False,
    )
    assert "bg-teal-700" in result.unknown_candidates
    assert css_inspect.find_rules(str(result), selector_exact=".bg-only", layer="utilities")


@pytest.mark.tier2
def test_special_color_keywords_and_new_scales() -> None:
    import pywind

    classes = (
        "bg-transparent text-current border-inherit "
        "perspective-dramatic blur-3xl ease-in-out aspect-video"
    )
    result = pywind.compile(classes=classes, preflight=False)
    css = str(result)
    assert result.unknown_candidates == ()
    vars_map = css_inspect.get_theme_vars(css)
    assert vars_map.get("--perspective-dramatic") == "100px"
    assert vars_map.get("--blur-3xl") == "64px"
    assert vars_map.get("--aspect-video") == "16 / 9"
    ease_rules = css_inspect.find_rules(css, selector_exact=".ease-in-out", layer="utilities")
    assert ease_rules
    assert css_inspect.rule_has_decl(
        ease_rules[0][1], "transition-timing-function", value_contains="ease-in-out"
    )


# ---------------------------------------------------------------------------
# Feature #11: Preflight base layer
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_preflight_emitted_inside_layer_base() -> None:
    import pywind

    css = str(pywind.compile(classes="flex", preflight=True))
    base_blocks = css_inspect.get_layer_blocks(css, "base")
    assert base_blocks
    universal = css_inspect.find_rules(
        css, selector_contains="::file-selector-button", layer="base"
    )
    assert universal
    rule = universal[0][1]
    assert "::backdrop" in rule.header
    assert css_inspect.rule_has_decl(rule, "box-sizing", value_exact="border-box")
    assert css_inspect.rule_has_decl(rule, "margin", value_exact="0")
    assert css_inspect.rule_has_decl(rule, "padding", value_exact="0")
    assert css_inspect.rule_has_decl(rule, "border", value_contains="0 solid")


@pytest.mark.tier1
def test_preflight_html_host_headings_and_links() -> None:
    import pywind

    css = str(pywind.compile(classes="", preflight=True))
    html_rule = css_inspect.find_rules(css, selector_contains=":host", layer="base")[0][1]
    assert css_inspect.rule_has_decl(html_rule, "line-height", value_exact="1.5")
    assert css_inspect.rule_has_decl(html_rule, "tab-size", value_exact="4")
    assert css_inspect.rule_has_decl(
        html_rule, "-webkit-tap-highlight-color", value_exact="transparent"
    )
    h_rule = css_inspect.find_rules(css, selector_exact="h1", layer="base")[0][1]
    assert css_inspect.rule_has_decl(h_rule, "font-size", value_exact="inherit")
    assert css_inspect.rule_has_decl(h_rule, "font-weight", value_exact="inherit")
    a_rule = css_inspect.find_rules(css, selector_exact="a", layer="base")[0][1]
    assert css_inspect.rule_has_decl(a_rule, "color", value_exact="inherit")


@pytest.mark.tier1
def test_preflight_placeholder_color_mix_supports_guard() -> None:
    import pywind

    css = str(pywind.compile(classes="", preflight=True))
    ph = css_inspect.find_rules(css, selector_exact="::placeholder", layer="base")
    assert ph
    assert any(css_inspect.rule_has_decl(r, "opacity", value_exact="1") for _, r in ph)
    guarded = [(w, r) for w, r in ph if any("@supports" in item for item in w)]
    assert guarded
    assert any(
        css_inspect.rule_has_decl(r, "color", value_contains="color-mix(in oklab")
        for _, r in guarded
    )


@pytest.mark.tier1
def test_preflight_hidden_until_found_and_forms() -> None:
    import pywind

    css = str(pywind.compile(classes="", preflight=True))
    hidden = css_inspect.find_rules(css, selector_contains="until-found", layer="base")
    assert hidden
    assert css_inspect.rule_has_decl(hidden[0][1], "display", value_exact="none", important=True)
    form_rule = css_inspect.find_rules(css, selector_contains="textarea", layer="base")
    assert any(
        css_inspect.rule_has_decl(r, "background-color", value_exact="transparent")
        for _, r in form_rule
    )


@pytest.mark.tier1
def test_preflight_browser_quirk_fixes() -> None:
    import pywind

    css = str(pywind.compile(classes="", preflight=True))
    for selector_piece in (
        ":-moz-focusring:where(:not(iframe))",
        ":-moz-ui-invalid",
        "::-webkit-search-decoration",
        "::-webkit-date-and-time-value",
        "::-webkit-inner-spin-button",
        ":where(select:is([multiple], [size])) optgroup",
    ):
        assert css_inspect.find_rules(css, selector_contains=selector_piece, layer="base"), (
            selector_piece
        )


@pytest.mark.tier2
def test_preflight_disabled_omits_base_reset() -> None:
    import pywind

    css = str(pywind.compile(classes="flex", preflight=False))
    assert "box-sizing: border-box" not in css
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_preflight_buttons_do_not_set_cursor_pointer() -> None:
    import pywind

    css = str(pywind.compile(classes="", preflight=True))
    btn_rules = css_inspect.find_rules(css, selector_contains="button", layer="base")
    assert btn_rules
    for _, rule in btn_rules:
        assert not css_inspect.rule_has_decl(rule, "cursor", value_exact="pointer")


@pytest.mark.tier2
def test_preflight_with_utilities_only_import() -> None:
    import pywind

    css = str(pywind.compile(css='@import "pywind/utilities";', classes="flex"))
    assert "box-sizing: border-box" not in css
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_preflight_preflight_only_import() -> None:
    import pywind

    css = str(pywind.compile(css='@import "pywind/preflight";', classes=""))
    assert css_inspect.get_layer_blocks(css, "base")
    assert "box-sizing: border-box" in css


@pytest.mark.tier2
def test_preflight_output_has_balanced_braces_raw_and_minified() -> None:
    import pywind

    for minify in (False, True):
        css = str(pywind.compile(classes="flex p-4", preflight=True, minify=minify))
        ok, err = css_inspect.check_brace_balance(css)
        assert ok is True, err
        assert css_inspect.get_layer_blocks(css, "base"), f"Missing base layer (minify={minify})"
        assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
        assert css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")
