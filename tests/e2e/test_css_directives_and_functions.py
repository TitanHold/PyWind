"""Opaque-box E2E tests for CSS-first directives and build-time CSS functions (Features #8-#9)."""

from __future__ import annotations

import css_inspect
import pytest

# ---------------------------------------------------------------------------
# Feature #8: CSS-first tokenizer & directive AST
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_import_pywind_and_tailwindcss_alias() -> None:
    import pywind

    classes = "flex p-4 bg-teal-700 hover:text-white"
    res_pw = pywind.compile(css='@import "pywind";', classes=classes)
    res_tw = pywind.compile(css='@import "tailwindcss";', classes=classes)
    css_pw = str(res_pw)
    assert css_pw == str(res_tw)
    assert css_inspect.parse_layer_order(css_pw)
    for sel in (".flex", ".p-4", ".bg-teal-700"):
        assert css_inspect.find_rules(css_pw, selector_exact=sel, layer="utilities"), sel
    assert css_inspect.find_rules(
        css_pw,
        selector_contains=r"hover\:text-white",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )


@pytest.mark.tier1
def test_theme_block_generates_tokens_and_utilities() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @theme {
      --color-brand: #0b6680;
      --font-display: "Inter", system-ui, sans-serif;
      --radius-card: 0.875rem;
    }
    """
    result = pywind.compile(css=css_input, classes="bg-brand font-display rounded-card")
    css = str(result)
    assert result.unknown_candidates == ()
    vars_map = css_inspect.get_theme_vars(css)
    assert vars_map.get("--color-brand") == "#0b6680"
    assert vars_map.get("--radius-card") == "0.875rem"
    assert "Inter" in vars_map.get("--font-display", "")
    assert css_inspect.find_rules(css, selector_exact=".bg-brand", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".font-display", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".rounded-card", layer="utilities")


@pytest.mark.tier1
def test_utility_static_and_functional_directives() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @utility content-auto {
      content-visibility: auto;
    }
    @utility tab-* {
      tab-size: --value(integer);
      tab-size: --value([integer]);
    }
    """
    result = pywind.compile(
        css=css_input,
        classes="content-auto hover:content-auto tab-4 tab-[6]",
        preflight=False,
    )
    css = str(result)
    assert result.unknown_candidates == ()
    static_rules = css_inspect.find_rules(css, selector_exact=".content-auto", layer="utilities")
    assert static_rules
    assert css_inspect.rule_has_decl(static_rules[0][1], "content-visibility", value_exact="auto")
    hover_rules = css_inspect.find_rules(
        css,
        selector_contains="hover\\:content-auto",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    assert hover_rules
    tab4 = css_inspect.find_rules(css, selector_exact=".tab-4", layer="utilities")
    assert tab4
    assert css_inspect.rule_has_decl(tab4[0][1], "tab-size", value_exact="4")
    tab6 = css_inspect.find_rules(
        css, selector_exact=css_inspect.escape_class_selector("tab-[6]"), layer="utilities"
    )
    assert tab6
    assert css_inspect.rule_has_decl(tab6[0][1], "tab-size", value_exact="6")


@pytest.mark.tier1
def test_custom_variant_shorthand_slot_and_composed() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @custom-variant dark (&:where(.dark, .dark *));
    @custom-variant any-hover {
      @media (any-hover: hover) {
        &:hover { @slot; }
      }
    }
    @custom-variant hover-focus {
      @variant hover {
        @variant focus { @slot; }
      }
    }
    """
    result = pywind.compile(
        css=css_input,
        classes="dark:bg-slate-900 any-hover:opacity-80 hover-focus:underline",
        preflight=False,
    )
    css = str(result)
    assert result.unknown_candidates == ()
    dark_rules = css_inspect.find_rules(
        css, selector_contains="dark\\:bg-slate-900", layer="utilities"
    )
    assert dark_rules
    assert ":where(.dark, .dark *)" in dark_rules[0][1].header
    assert not any("prefers-color-scheme" in w for w in dark_rules[0][0])
    any_hover = css_inspect.find_rules(
        css,
        selector_contains="any-hover\\:opacity-80",
        layer="utilities",
        wrapper_contains="@media (any-hover: hover)",
    )
    assert any_hover
    hf = css_inspect.find_rules(css, selector_contains="hover-focus\\:underline", layer="utilities")
    assert hf
    assert ":hover" in hf[0][1].header
    assert ":focus" in hf[0][1].header


@pytest.mark.tier1
def test_source_path_negation_and_inline_brace_expansion(make_project) -> None:
    import pywind

    root = make_project(
        files={
            "styles/input.css": (
                '@import "pywind";\n'
                '@source "../templates";\n'
                '@source not "../legacy";\n'
                '@source inline("{hover:,}bg-emerald-{600,700}");\n'
                '@source not inline("hover:bg-emerald-600");\n'
            ),
            "templates/page.html": '<div class="flex">ok</div>',
            "legacy/old.html": '<div class="bg-pink-500">ignored</div>',
        }
    )
    result = pywind.compile_file(root / "styles/input.css")
    css = str(result)
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".bg-emerald-600", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".bg-emerald-700", layer="utilities")
    assert css_inspect.find_rules(
        css, selector_contains="hover\\:bg-emerald-700", layer="utilities"
    )
    assert not css_inspect.find_rules(
        css, selector_contains="hover\\:bg-emerald-600", layer="utilities"
    )
    assert not css_inspect.find_rules(css, selector_exact=".bg-pink-500", layer="utilities")


@pytest.mark.tier2
def test_theme_modes_reference_static_inline_and_namespace_reset() -> None:
    import pywind

    res_ref = pywind.compile(
        css='@import "pywind"; @theme reference { --color-refonly: #112233; }',
        classes="bg-refonly",
        preflight=False,
    )
    assert "--color-refonly" not in css_inspect.get_theme_vars(str(res_ref))
    assert css_inspect.find_rules(str(res_ref), selector_exact=".bg-refonly", layer="utilities")

    res_static = pywind.compile(
        css='@import "pywind"; @theme static { --color-always: #445566; }',
        classes="",
        preflight=False,
    )
    assert css_inspect.get_theme_vars(str(res_static)).get("--color-always") == "#445566"

    res_inline = pywind.compile(
        css='@import "pywind"; @theme inline { --color-inlined: #778899; }',
        classes="bg-inlined",
        preflight=False,
    )
    inlined_rules = css_inspect.find_rules(
        str(res_inline), selector_exact=".bg-inlined", layer="utilities"
    )
    assert inlined_rules
    assert css_inspect.rule_has_decl(inlined_rules[0][1], "background-color", value_exact="#778899")

    res_reset = pywind.compile(
        css='@import "pywind"; @theme { --color-*: initial; --color-custom: #010203; }',
        classes="bg-red-500 bg-custom",
        preflight=False,
    )
    assert "bg-red-500" in res_reset.unknown_candidates
    assert css_inspect.find_rules(str(res_reset), selector_exact=".bg-custom", layer="utilities")


@pytest.mark.tier2
def test_apply_and_reference_directives() -> None:
    import pywind

    css_input = """
    @reference "pywind";
    .btn {
      @apply px-4 py-2 font-bold;
    }
    """
    result = pywind.compile(css=css_input, classes="")
    css = str(result)
    btn = css_inspect.find_rules(css, selector_exact=".btn")
    assert btn
    assert css_inspect.rule_has_decl(btn[0][1], "padding-inline")
    assert css_inspect.rule_has_decl(btn[0][1], "padding-block")
    assert css_inspect.rule_has_decl(btn[0][1], "font-weight")
    assert "box-sizing: border-box" not in css


@pytest.mark.tier2
def test_import_modifiers_source_none_prefix_important(make_project) -> None:
    import pywind

    root = make_project(
        files={
            "styles/input.css": '@import "pywind" source(none) prefix(tw) important;\n',
            "templates/a.html": '<div class="tw:flex flex">x</div>',
        }
    )
    res_none = pywind.compile_file(root / "styles/input.css", preflight=False)
    assert not css_inspect.find_rules(str(res_none), selector_contains="flex", layer="utilities")

    res_pref = pywind.compile(
        css='@import "pywind" prefix(tw) important;',
        classes="tw:flex flex",
        preflight=False,
    )
    assert "flex" in res_pref.unknown_candidates
    tw_flex = css_inspect.find_rules(
        str(res_pref),
        selector_exact=css_inspect.escape_class_selector("tw:flex"),
        layer="utilities",
    )
    assert tw_flex
    assert css_inspect.rule_has_decl(tw_flex[0][1], "display", value_exact="flex", important=True)


@pytest.mark.tier2
def test_config_and_plugin_emit_pure_python_diagnostic() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @config "./tailwind.config.js";
    @plugin "@tailwindcss/typography";
    """
    result = pywind.compile(css=css_input, classes="flex", preflight=False)
    assert css_inspect.find_rules(str(result), selector_exact=".flex", layer="utilities")
    joined = " ".join(result.diagnostics).lower()
    assert "@config" in joined or "config" in joined
    assert "@plugin" in joined or "plugin" in joined


@pytest.mark.tier2
@pytest.mark.parametrize(
    "bad_css",
    [
        '@import "pywind"; .broken { color: red;',
        '@import "pywind"; @theme { .foo { color: red; } }',
    ],
)
def test_malformed_css_raises_css_parse_error_with_location(bad_css: str) -> None:
    import pywind
    from pywind.errors import CSSParseError

    with pytest.raises(CSSParseError) as exc_info:
        pywind.compile(css=bad_css, classes="")
    assert exc_info.value.line is not None


# ---------------------------------------------------------------------------
# Feature #9: Build-time CSS functions
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_spacing_function() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; .card { padding: --spacing(6); }',
        preflight=False,
    )
    rules = css_inspect.find_rules(str(result), selector_exact=".card")
    assert rules
    assert css_inspect.rule_has_decl(rules[0][1], "padding", value_contains="var(--spacing)")
    assert css_inspect.rule_has_decl(rules[0][1], "padding", value_contains="6")


@pytest.mark.tier1
def test_alpha_function() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; .tint { color: --alpha(var(--color-red-500) / 50%); }',
        preflight=False,
    )
    rules = css_inspect.find_rules(str(result), selector_exact=".tint")
    assert rules
    assert css_inspect.rule_has_decl(
        rules[0][1], "color", value_contains="color-mix(in oklab", include_nested_supports=True
    )
    assert css_inspect.rule_has_decl(
        rules[0][1], "color", value_contains="50%", include_nested_supports=True
    )


@pytest.mark.tier1
def test_theme_function_with_fallback() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; .copy { font-family: --theme(--font-sans, initial); }',
        preflight=False,
    )
    rules = css_inspect.find_rules(str(result), selector_exact=".copy")
    assert rules
    assert css_inspect.rule_has_decl(rules[0][1], "font-family", value_exact="var(--font-sans)")


@pytest.mark.tier1
def test_legacy_theme_dot_path_function() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; .x { color: theme(colors.red.500); margin: theme(spacing.4); }',
        preflight=False,
    )
    rules = css_inspect.find_rules(str(result), selector_exact=".x")
    assert rules
    assert css_inspect.rule_has_decl(
        rules[0][1], "color", value_contains="oklch(63.7% 0.237 25.331)"
    )
    assert css_inspect.rule_has_decl(rules[0][1], "margin", value_exact="1rem")


@pytest.mark.tier1
def test_utility_value_modifier_default_functions() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @utility glow-* {
      box-shadow: 0 0 1rem
        color-mix(in srgb, --value(--color-*, [color]) calc(--modifier(integer) * 1%), transparent);
    }
    """
    result = pywind.compile(
        css=css_input,
        classes="glow-teal-700/50 glow-[#0b6680]/25",
        preflight=False,
    )
    css = str(result)
    assert result.unknown_candidates == ()
    assert "--value(" not in css
    assert "--modifier(" not in css
    assert "--default(" not in css
    g50 = css_inspect.find_rules(
        css, selector_exact=css_inspect.escape_class_selector("glow-teal-700/50"), layer="utilities"
    )
    assert g50
    assert css_inspect.rule_has_decl(g50[0][1], "box-shadow", value_contains="color-mix(")
    assert css_inspect.rule_has_decl(g50[0][1], "box-shadow", value_contains="50")
    g25 = css_inspect.find_rules(
        css,
        selector_exact=css_inspect.escape_class_selector("glow-[#0b6680]/25"),
        layer="utilities",
    )
    assert g25
    assert css_inspect.rule_has_decl(g25[0][1], "box-shadow", value_contains="color-mix(")
    assert css_inspect.rule_has_decl(g25[0][1], "box-shadow", value_contains="25")


@pytest.mark.tier2
def test_spacing_function_fractional_zero_and_negative() -> None:
    import pywind

    result = pywind.compile(
        css=(
            '@import "pywind"; '
            ".a { gap: --spacing(0.5); } "
            ".b { gap: --spacing(0); } "
            ".c { margin: --spacing(-4); }"
        ),
        preflight=False,
    )
    css = str(result)
    assert css_inspect.rule_has_decl(
        css_inspect.find_rules(css, selector_exact=".a")[0][1], "gap", value_contains="0.5"
    )
    assert css_inspect.rule_has_decl(
        css_inspect.find_rules(css, selector_exact=".b")[0][1], "gap", value_contains="0"
    )
    assert css_inspect.rule_has_decl(
        css_inspect.find_rules(css, selector_exact=".c")[0][1], "margin", value_contains="-4"
    )


@pytest.mark.tier2
def test_theme_function_missing_token_uses_fallback() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; .fb { font-size: --theme(--does-not-exist, 12px); }',
        preflight=False,
    )
    rule = css_inspect.find_rules(str(result), selector_exact=".fb")[0][1]
    assert css_inspect.rule_has_decl(rule, "font-size", value_exact="12px")


@pytest.mark.tier2
def test_alpha_function_hex_zero_and_full_percent() -> None:
    import pywind

    result = pywind.compile(
        css=(
            '@import "pywind"; '
            ".z { color: --alpha(#0b6680 / 0%); } "
            ".f { color: --alpha(var(--color-teal-700) / 100%); }"
        ),
        preflight=False,
    )
    css = str(result)
    z_rule = css_inspect.find_rules(css, selector_exact=".z")[0][1]
    f_rule = css_inspect.find_rules(css, selector_exact=".f")[0][1]
    assert css_inspect.rule_has_decl(
        z_rule, "color", value_contains="0%", include_nested_supports=True
    )
    assert css_inspect.rule_has_decl(
        f_rule, "color", value_exact="var(--color-teal-700)", include_nested_supports=True
    )
    assert not css_inspect.rule_has_decl(
        f_rule, "color", value_contains="100%", include_nested_supports=True
    )


@pytest.mark.tier2
def test_nested_css_functions_calc_with_spacing() -> None:
    import pywind

    result = pywind.compile(
        css='@import "pywind"; .box { margin: calc(--spacing(4) + 2px); }',
        preflight=False,
    )
    rule = css_inspect.find_rules(str(result), selector_exact=".box")[0][1]
    assert css_inspect.rule_has_decl(rule, "margin", value_contains="calc(")
    assert css_inspect.rule_has_decl(rule, "margin", value_contains="var(--spacing)")
    assert css_inspect.rule_has_decl(rule, "margin", value_contains="2px")


@pytest.mark.tier2
def test_theme_function_after_namespace_reset() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @theme { --color-*: initial; }
    .fb { color: --theme(--color-red-500, red); }
    """
    result = pywind.compile(css=css_input, preflight=False)
    rule = css_inspect.find_rules(str(result), selector_exact=".fb")[0][1]
    assert css_inspect.rule_has_decl(rule, "color", value_exact="red")
