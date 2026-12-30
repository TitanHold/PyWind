"""Opaque-box E2E tests for resolver, @utility, @apply, @variant & tree shaking (Feature #15)."""

from __future__ import annotations

import css_inspect
import pytest


def _rule(css: str, candidate: str) -> css_inspect.CSSBlock:
    sel = css_inspect.escape_class_selector(candidate)
    matches = css_inspect.find_rules(css, selector_exact=sel, layer="utilities")
    assert matches, f"Expected rule for {candidate!r} ({sel!r}) in @layer utilities"
    return matches[0][1]


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_custom_static_utility_with_variants() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @utility content-auto { content-visibility: auto; }
    """
    res = pywind.compile(
        css=css_input,
        classes="content-auto hover:content-auto md:content-auto",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "content-auto"), "content-visibility", value_exact="auto"
    )
    assert css_inspect.find_rules(
        css,
        selector_contains=r"hover\:content-auto",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    assert css_inspect.find_rules(
        css,
        selector_exact=css_inspect.escape_class_selector("md:content-auto"),
        layer="utilities",
        wrapper_contains="width >= 48rem",
    )


@pytest.mark.tier1
def test_custom_functional_utility_value_and_arbitrary() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @utility tab-* {
      tab-size: --value(integer);
      tab-size: --value([integer]);
    }
    @utility card-pad-* {
      padding: --value(--spacing-*, [length]);
    }
    """
    res = pywind.compile(
        css=css_input,
        classes="tab-2 tab-[7] card-pad-[18px]",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "tab-2"), "tab-size", value_exact="2")
    assert css_inspect.rule_has_decl(_rule(css, "tab-[7]"), "tab-size", value_exact="7")
    assert css_inspect.rule_has_decl(_rule(css, "card-pad-[18px]"), "padding", value_exact="18px")


@pytest.mark.tier1
def test_apply_expansion_with_property_deps() -> None:
    import pywind

    css_input = """
    @import "pywind";
    .btn {
      @apply px-4 py-2 font-bold rounded-lg border rotate-x-45;
    }
    """
    res = pywind.compile(css=css_input, classes="", preflight=False)
    css = str(res)
    btn = css_inspect.find_rules(css, selector_exact=".btn")
    assert btn
    rule = btn[0][1]
    assert css_inspect.rule_has_decl(rule, "padding-inline")
    assert css_inspect.rule_has_decl(rule, "padding-block")
    assert css_inspect.rule_has_decl(rule, "font-weight")
    assert css_inspect.rule_has_decl(rule, "border-radius")
    assert css_inspect.rule_has_decl(rule, "border-width", value_exact="1px")
    assert css_inspect.rule_has_decl(rule, "--tw-rotate-x")
    assert css_inspect.rule_has_decl(rule, "transform")
    props = css_inspect.get_at_property_blocks(css)
    assert "--tw-border-style" in props
    assert "--tw-rotate-x" in props


@pytest.mark.tier1
def test_variant_directive_expansion_inside_custom_css() -> None:
    import pywind

    css_input = """
    @import "pywind";
    .card {
      color: black;
      @variant hover {
        @apply bg-blue-600;
      }
    }
    """
    res = pywind.compile(css=css_input, classes="", preflight=False)
    css = str(res)
    cards = css_inspect.find_rules(css, selector_exact=".card")
    assert cards
    assert css_inspect.rule_has_decl(cards[0][1], "color", value_exact="black")
    assert css_inspect.find_all_blocks_matching(css, "@media (hover: hover)")
    assert "var(--color-blue-600)" in css or "oklch(" in css


@pytest.mark.tier1
def test_dead_class_elimination_builtin_and_custom() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @utility unused-util { color: hotpink; }
    @utility used-util { color: rebeccapurple; }
    """
    res = pywind.compile(css=css_input, classes="flex p-4 used-util", preflight=False)
    css = str(res)
    assert _rule(css, "flex")
    assert _rule(css, "p-4")
    assert css_inspect.rule_has_decl(_rule(css, "used-util"), "color", value_exact="rebeccapurple")
    assert "hotpink" not in css
    for dead in (".unused-util", ".grid", ".hidden", ".bg-red-500", ".m-8"):
        assert not css_inspect.find_rules(css, selector_exact=dead, layer="utilities")


@pytest.mark.tier1
def test_source_inline_safelist_and_negation_brace_expansion() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @source inline("{hover:,}bg-emerald-{600,700}");
    @source not inline("hover:bg-emerald-600");
    """
    res = pywind.compile(css=css_input, classes="", preflight=False)
    css = str(res)
    assert _rule(css, "bg-emerald-600")
    assert _rule(css, "bg-emerald-700")
    assert css_inspect.find_rules(
        css, selector_contains=r"hover\:bg-emerald-700", layer="utilities"
    )
    assert not css_inspect.find_rules(
        css, selector_contains=r"hover\:bg-emerald-600", layer="utilities"
    )


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (8 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_unknown_candidates_tracked_without_crash() -> None:
    import pywind

    res = pywind.compile(
        classes="flex not-a-real-utility-xyz another_unknown p-4",
        preflight=False,
    )
    assert set(res.unknown_candidates) == {"not-a-real-utility-xyz", "another_unknown"}
    assert _rule(str(res), "flex")
    assert _rule(str(res), "p-4")


@pytest.mark.tier2
def test_circular_custom_variant_raises_compile_error() -> None:
    import pywind
    from pywind.errors import CompileError

    mutual = """
    @import "pywind";
    @custom-variant alpha { @variant beta { @slot; } }
    @custom-variant beta { @variant alpha { @slot; } }
    """
    with pytest.raises(CompileError, match=r"(?i)circular|cycle"):
        pywind.compile(css=mutual, classes="alpha:p-4", preflight=False)

    self_cycle = """
    @import "pywind";
    @custom-variant loop { @variant loop { @slot; } }
    """
    with pytest.raises(CompileError, match=r"(?i)circular|cycle"):
        pywind.compile(css=self_cycle, classes="loop:flex", preflight=False)


@pytest.mark.tier2
def test_duplicate_tokens_deduplicated() -> None:
    import pywind

    css = str(pywind.compile(classes="p-4 p-4 bg-white p-4 flex flex", preflight=False))
    for sel in (".p-4", ".bg-white", ".flex"):
        assert len(css_inspect.find_rules(css, selector_exact=sel, layer="utilities")) == 1


@pytest.mark.tier2
@pytest.mark.parametrize("empty_classes", ["", "   \n\t  "])
def test_empty_input_valid_css(empty_classes: str) -> None:
    import pywind

    res = pywind.compile(css='@import "pywind";', classes=empty_classes, preflight=False)
    assert css_inspect.check_brace_balance(str(res)) == (True, None)
    assert res.unknown_candidates == ()
    assert res.stats.utilities_emitted == 0


@pytest.mark.tier2
def test_apply_unknown_utility_raises_compile_error() -> None:
    import pywind
    from pywind.errors import CompileError

    css_input = '@import "pywind"; .bad { @apply definitely-missing-xyz; }'
    with pytest.raises(CompileError, match=r"definitely-missing-xyz|unknown"):
        pywind.compile(css=css_input, preflight=False)


@pytest.mark.tier2
def test_overloaded_functional_utility_same_name() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @utility my-val-* { width: calc(--value(integer) * 1px); }
    @utility my-val-* { color: --value(--color-*); }
    """
    res = pywind.compile(css=css_input, classes="my-val-12 my-val-red-500", preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(_rule(css, "my-val-12"), "width", value_contains="12")
    assert css_inspect.rule_has_decl(_rule(css, "my-val-red-500"), "color")


@pytest.mark.tier2
def test_custom_theme_token_drives_utility() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @theme {
      --color-brand: #0b6680;
      --radius-card: 0.875rem;
    }
    """
    res = pywind.compile(
        css=css_input,
        classes="bg-brand bg-brand/50 rounded-card text-accent",
        theme={"--color-accent": "#ff5500"},
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.rule_has_decl(
        _rule(css, "bg-brand/50"),
        "background-color",
        value_contains="50%",
        include_nested_supports=True,
    )
    vars_map = css_inspect.get_theme_vars(css)
    assert vars_map["--color-brand"] == "#0b6680"
    assert vars_map["--radius-card"] == "0.875rem"
    assert vars_map["--color-accent"] == "#ff5500"


@pytest.mark.tier2
def test_reference_directive_no_duplicate_base_emission() -> None:
    import pywind

    css_input = """
    @reference "pywind";
    .pill { @apply px-3 py-1 rounded-full bg-teal-700 text-white; }
    """
    res = pywind.compile(css=css_input, classes="")
    css = str(res)
    pill = css_inspect.find_rules(css, selector_exact=".pill")
    assert pill
    assert css_inspect.rule_has_decl(pill[0][1], "padding-inline")
    assert css_inspect.rule_has_decl(pill[0][1], "border-radius")
    assert "box-sizing: border-box" not in css
    assert "--color-slate-100" not in css
