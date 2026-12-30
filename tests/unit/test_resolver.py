"""Unit tests for pywind.resolver: escaping, IR graph, @utility, @apply, cycles, DAGs, resets."""

from __future__ import annotations

import time

import pytest

from pywind.css_parser import AtRule, CSSRule, CustomVariantDirective, UtilityBlock, parse_css
from pywind.errors import CompileError
from pywind.resolver import (
    CANONICAL_LAYERS,
    apply_variants,
    escape_class_selector,
    resolve_candidates,
    resolve_utility,
    validate_candidate,
)
from pywind.theme import Theme
from pywind.utilities import parse_candidate
from pywind.variants import VariantRegistry


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2xl:flex", r".\32 xl\:flex"),
        ("bg-teal-700/80", r".bg-teal-700\/80"),
        ("p-[26px]", r".p-\[26px\]"),
        ("group-hover/card:text-white", r".group-hover\/card\:text-white"),
        ("hover:p-4!", r".hover\:p-4\!"),
        ("*:p-2", r".\*\:p-2"),
        ("before:content-['']", r".before\:content-\[\'\'\]"),
        ("@sm/card:flex", r".\@sm\/card\:flex"),
        ("data-[state=open]:block", r".data-\[state\=open\]\:block"),
        ("-mt-4", ".-mt-4"),
        ("-2", r".-\32 "),
        ("-", r".\-"),
        ("a\x00b", ".a\ufffdb"),
        ("a\x01b", r".a\1 b"),
        ("café", ".café"),
    ],
)
def test_escape_class_selector(raw: str, expected: str) -> None:
    assert escape_class_selector(raw) == expected


def test_escape_class_selector_empty_raises() -> None:
    with pytest.raises(ValueError, match="empty"):
        escape_class_selector("")


def test_resolve_candidates_presets_determinism_and_tracking() -> None:
    sheet = parse_css('@import "pywind";')
    theme = Theme.from_stylesheet(sheet)
    classes = [
        "flex",
        "flex-col",
        "gap-3",
        "p-6",
        "p-4!",
        "bg-white",
        "bg-teal-700/80",
        "bg-[#0b6680]",
        "w-[calc(100%-2rem)]",
        "p-[26px]",
        "dark:bg-slate-900",
        "hover:scale-105",
        "focus:outline-2",
        "sm:flex",
        "md:grid",
        "2xl:flex",
        "group-hover/card:text-white",
        "data-[open]:block",
        "has-[:checked]:bg-blue-50",
        "animate-spin",
        "space-y-4",
        "border",
        "rounded-xl",
        "shadow-md",
        "max-w-sm",
        "transition",
        "unknown-token-xyz",
        "[mask-type:luminance]",
        "not-a-valid-!hover:p-4",
    ]
    baseline = resolve_candidates(classes, sheet, theme)
    assert baseline.layer_order == CANONICAL_LAYERS
    assert baseline.preflight_enabled is True
    assert baseline.emit_utilities is True
    assert "unknown-token-xyz" in baseline.unknown_candidates
    assert "not-a-valid-!hover:p-4" in baseline.unknown_candidates

    # used_vars catches normal tokens AND alpha_color() opacity modifiers!
    assert "--color-teal-700" in baseline.used_vars
    assert "--color-white" in baseline.used_vars
    assert "--spacing" in baseline.used_vars
    assert "--radius-xl" in baseline.used_vars
    assert "--animate-spin" in baseline.used_vars
    # used_keyframes tracks animate-spin.
    assert "spin" in baseline.used_keyframes
    # property_refs tracks registered --tw-* properties and omits unregistered ones.
    assert "--tw-shadow" in baseline.property_refs
    assert "--tw-border-style" in baseline.property_refs
    assert "--tw-space-y-reverse" in baseline.property_refs
    assert "--tw-content" not in baseline.property_refs

    # Important utility marks declarations !important.
    imp_rules = [r for r in baseline.rules if r.raw_candidate == "p-4!"]
    assert imp_rules
    assert imp_rules[0].important is True
    assert imp_rules[0].declarations == (("padding", "calc(var(--spacing) * 4) !important"),)

    # Canonical variant order: unvarianted < hover(43) < focus(44) < sm/md/2xl(64) < dark(71).
    def first_order(cand: str) -> int:
        match = next(r for r in baseline.rules if r.raw_candidate == cand)
        return match.order_key[1][0][0] if match.order_key[1] else 0

    assert first_order("flex") == 0
    assert first_order("hover:scale-105") == 43
    assert first_order("focus:outline-2") == 44
    assert first_order("sm:flex") == 64
    assert first_order("dark:bg-slate-900") == 71

    # Byte-for-byte deterministic sorting across 12 distinct input permutations.
    n = len(classes)
    for shift in range(1, 13):
        shuffled = classes[shift:] + classes[:shift]
        if shift % 2 == 0:
            shuffled = list(reversed(shuffled))
        assert len(shuffled) == n
        result = resolve_candidates(shuffled, sheet, theme)
        assert result.rules == baseline.rules
        assert result.unknown_candidates == baseline.unknown_candidates


def test_variant_stacking_left_to_right_and_multi_rule_expansion() -> None:
    theme = Theme.defaults()
    reg = VariantRegistry(theme)

    # Edge Case #16: before:hover: nests &:hover inside ::before; hover:before: flattens.
    p_bh = parse_candidate("before:hover:content-none")
    assert p_bh is not None
    r_bh = apply_variants(resolve_utility(p_bh, theme), p_bh.variants, reg)
    assert r_bh is not None
    assert len(r_bh) == 1
    assert r_bh[0].selector == r".before\:hover\:content-none::before"
    assert r_bh[0].declarations == (("content", "var(--tw-content)"),)
    assert len(r_bh[0].children) == 1
    assert r_bh[0].children[0].selector == "&:hover"
    assert r_bh[0].children[0].wrappers == ("@media (hover: hover)",)

    p_hb = parse_candidate("hover:before:content-none")
    assert p_hb is not None
    r_hb = apply_variants(resolve_utility(p_hb, theme), p_hb.variants, reg)
    assert r_hb is not None
    assert len(r_hb) == 1
    assert r_hb[0].wrappers == ("@media (hover: hover)",)
    assert r_hb[0].selector == r".hover\:before\:content-none:hover::before"
    assert r_hb[0].declarations == (
        ("content", "var(--tw-content)"),
        ("--tw-content", "none"),
        ("content", "none"),
    )

    # Prefix variant before `before:hover:` wraps outer rule properly.
    p_dbh = parse_candidate("dark:before:hover:content-none")
    assert p_dbh is not None
    r_dbh = apply_variants(resolve_utility(p_dbh, theme), p_dbh.variants, reg)
    assert r_dbh is not None
    assert r_dbh[0].wrappers == ("@media (prefers-color-scheme: dark)",)
    assert len(r_dbh[0].children) == 1

    # Escaped `&` in `[&>*]:hover:p-2` is NOT clobbered during inner variant substitution.
    p_child_hover = parse_candidate("[&>*]:hover:p-2")
    assert p_child_hover is not None
    r_ch = apply_variants(resolve_utility(p_child_hover, theme), p_child_hover.variants, reg)
    assert r_ch is not None
    assert r_ch[0].selector == r".\[\&\>\*\]\:hover\:p-2>*:hover"

    # Multi-rule cartesian expansion cap prevents billion-laughs blowup.
    p_bomb = parse_candidate("marker:marker:marker:marker:p-2")
    assert p_bomb is not None
    with pytest.raises(CompileError, match="expansion exceeded limit"):
        apply_variants(resolve_utility(p_bomb, theme), p_bomb.variants, reg)

    # Invalid variant inside apply_variants returns None.
    p_bad = parse_candidate("unknown-var:p-2")
    assert p_bad is not None
    assert apply_variants(resolve_utility(p_bad, theme), p_bad.variants, reg) is None

    # before:content-[''] does not duplicate `content: var(--tw-content)`.
    p_bc = parse_candidate("before:content-['']")
    assert p_bc is not None
    r_bc = apply_variants(resolve_utility(p_bc, theme), p_bc.variants, reg)
    assert r_bc is not None
    assert r_bc[0].declarations == (("--tw-content", "''"), ("content", "var(--tw-content)"))


def test_custom_utilities_multiple_same_name_container_and_dead_elimination() -> None:
    css = """
    @import "pywind";
    @theme {
      --tab-size-github: 8;
    }
    @utility btn {
      padding-inline: 1rem;
      &:hover {
        opacity: 80%;
      }
      @supports (display: grid) {
        @media (min-width: 40rem) {
          display: inline-grid;
        }
      }
    }
    @utility unused-util {
      color: magenta;
    }
    @utility tab-* {
      tab-size: --value(integer);
    }
    @utility tab-* {
      tab-size: --value(--tab-size-*);
    }
    @utility tab-* {
      tab-size: --value([integer]);
    }
    @utility tab-* {
      tab-size: --value("auto", "none");
    }
    @utility container {
      margin-inline: auto;
      padding-inline: 2rem;
    }
    @utility with-variant {
      @variant hover {
        color: red;
      }
    }
    """
    sheet = parse_css(css)
    theme = Theme.from_stylesheet(sheet)
    graph = resolve_candidates(
        ["btn", "tab-4", "tab-github", "tab-[12]", "tab-auto", "container", "with-variant"],
        sheet,
        theme,
    )
    by_cand = {r.raw_candidate: r for r in graph.rules}
    assert "unused-util" not in by_cand
    assert "btn" in by_cand
    assert by_cand["btn"].declarations == (("padding-inline", "1rem"),)
    assert any(c.selector == "&:hover" for c in by_cand["btn"].children)
    # Nested @supports -> @media read from AtRule.children (body == "").
    assert any(c.wrappers == ("@supports (display: grid)",) for c in by_cand["btn"].children)

    assert by_cand["tab-4"].declarations == (("tab-size", "4"),)
    assert by_cand["tab-github"].declarations == (("tab-size", "var(--tab-size-github)"),)
    assert "--tab-size-github" in graph.used_vars
    assert by_cand["tab-[12]"].declarations == (("tab-size", "12"),)
    assert by_cand["tab-auto"].declarations == (("tab-size", "auto"),)

    # @utility container extends built-in container breakpoints.
    cont = by_cand["container"]
    cont_decls = dict(cont.declarations)
    assert cont_decls["width"] == "100%"
    assert cont_decls["margin-inline"] == "auto"
    assert cont_decls["padding-inline"] == "2rem"
    assert len(cont.children) == 5

    # @variant inside @utility expands cleanly.
    assert any(c.selector == "&:hover" for c in by_cand["with-variant"].children)

    # Backward-compat single UtilityBlock mapping in resolve_utility().
    single_sheet = parse_css("@utility solo { color: teal; }")
    single_block = single_sheet.utilities[0]
    p_solo = parse_candidate("solo")
    assert p_solo is not None
    res_solo = resolve_utility(p_solo, theme, {"solo": single_block})
    assert res_solo is not None
    assert res_solo.declarations == (("color", "teal"),)


def test_apply_cycles_diamond_dag_and_unknown_errors() -> None:
    # Multi-class, variant-prefixed, and important @apply in normal CSS rules.
    css = """
    @import "pywind";
    @layer components {
      .card {
        @apply px-4 py-2! hover:bg-blue-600;
        color: --theme(--color-slate-900);
      }
    }
    """
    sheet = parse_css(css)
    theme = Theme.from_stylesheet(sheet)
    graph = resolve_candidates([], sheet, theme)
    card = next(r for r in graph.raw_rules if r.selector == ".card")
    assert ("padding-inline", "calc(var(--spacing) * 4)") in card.declarations
    assert ("padding-block", "calc(var(--spacing) * 2) !important") in card.declarations
    assert any(c.wrappers == ("@media (hover: hover)",) for c in card.children)
    assert "--color-slate-900" in graph.used_vars

    # Unknown utility in @apply raises CompileError.
    bad_sheet = parse_css('@import "pywind"; .x { @apply nonexistent-utility-xyz; }')
    with pytest.raises(CompileError, match="Unknown utility in @apply"):
        resolve_candidates([], bad_sheet, Theme.from_stylesheet(bad_sheet))

    # Invalid variant in @apply raises CompileError.
    bad_var_sheet = parse_css('@import "pywind"; .x { @apply badvar:p-4; }')
    with pytest.raises(CompileError, match="Invalid variant in @apply"):
        resolve_candidates([], bad_var_sheet, Theme.from_stylesheet(bad_var_sheet))

    # Self-cycle raises CompileError.
    self_cyc = parse_css('@import "pywind"; @utility a { @apply a; }')
    with pytest.raises(CompileError, match="Circular @apply"):
        resolve_candidates(["a"], self_cyc, Theme.from_stylesheet(self_cyc))

    # 3-node cycle raises CompileError.
    cyc3 = parse_css(
        '@import "pywind";\n'
        "@utility a { @apply b; }\n"
        "@utility b { @apply c; }\n"
        "@utility c { @apply a; }\n"
    )
    with pytest.raises(CompileError, match="Circular @apply"):
        resolve_candidates(["a"], cyc3, Theme.from_stylesheet(cyc3))

    # Small valid diamond DAG completes fast via memoization.
    small_dag_lines = [
        '@import "pywind";',
        *(f"@utility s{i} {{ @apply s{i + 1} s{i + 1}; }}" for i in range(5)),
        "@utility s5 { @apply p-4 bg-blue-500; }",
    ]
    small_dag_sheet = parse_css("\n".join(small_dag_lines))
    small_dag_graph = resolve_candidates(
        ["s0"], small_dag_sheet, Theme.from_stylesheet(small_dag_sheet)
    )
    assert len(small_dag_graph.rules[0].declarations) == 64
    assert "--color-blue-500" in small_dag_graph.used_vars

    # Billion-laughs diamond DAG (depth 20 & 25) raises CompileError fast (<500ms).
    for depth in (20, 25):
        dag_lines = [
            '@import "pywind";',
            *(f"@utility u{i} {{ @apply u{i + 1} u{i + 1}; }}" for i in range(depth)),
            f"@utility u{depth} {{ @apply p-4 bg-blue-500; }}",
        ]
        dag_sheet = parse_css("\n".join(dag_lines))
        start = time.monotonic()
        with pytest.raises(CompileError, match="declaration budget"):
            resolve_candidates(["u0"], dag_sheet, Theme.from_stylesheet(dag_sheet))
        assert time.monotonic() - start < 0.5

    # Excessive @apply chain depth raises CompileError.
    deep_lines = [
        '@import "pywind";',
        *(f"@utility d{i} {{ @apply d{i + 1}; }}" for i in range(36)),
        "@utility d36 { color: red; }",
    ]
    deep_sheet = parse_css("\n".join(deep_lines))
    with pytest.raises(CompileError, match="maximum nesting depth"):
        resolve_candidates(["d0"], deep_sheet, Theme.from_stylesheet(deep_sheet))


def test_raw_css_directives_source_inline_reference_prefix_and_resets() -> None:
    css = """
    /*! License banner */
    @import "https://example.com/fonts.css";
    @import "pywind" prefix(tw) source(none);
    @layer theme, base, components, utilities, custom;
    @config "./tailwind.config.js";
    @plugin "@tailwindcss/typography";
    @source inline("{hover:,}bg-red-{500,600}");
    @source not inline("hover:bg-red-600");
    @keyframes customPulse { to { opacity: 0.5; } }
    @property --tw-blur { syntax: "*"; inherits: false; }
    @layer custom {
      @supports (display: grid) {
        @media (min-width: 40rem) {
          .box {
            padding: --spacing(4);
            animation: spin 1s linear;
          }
        }
      }
    }
    @layer {
      .anon { color: var(--color-teal-700); }
    }
    """
    sheet = parse_css(css)
    theme = Theme.from_stylesheet(sheet)
    graph = resolve_candidates(["tw:flex", "flex"], sheet, theme)

    # Diagnostics for @config and @plugin.
    assert any("@config" in d for d in graph.diagnostics)
    assert any("@plugin" in d for d in graph.diagnostics)
    assert len(graph.css_imports) == 1
    assert graph.framework_import_options.get("prefix") == "tw"
    assert graph.framework_import_options.get("source") == "none"

    # prefix(tw): tw:flex resolves; bare flex is unknown.
    emitted = {r.raw_candidate for r in graph.rules}
    assert "tw:flex" in emitted
    assert "flex" in graph.unknown_candidates
    # @source inline safelisted tokens are unprefixed so prefix(tw) places them in unknown.
    assert "bg-red-500" not in emitted
    assert "bg-red-500" in graph.unknown_candidates
    assert "hover:bg-red-600" not in emitted
    assert "hover:bg-red-600" not in graph.unknown_candidates

    # Custom @property --tw-blur overrides built-in emission.
    assert "--tw-blur" not in graph.property_refs
    assert any(r.selector == "@property --tw-blur" for r in graph.raw_rules)
    assert len(graph.custom_keyframes) == 1
    # Nested AtRule.children preserved .box with evaluated --spacing(4) and spin keyframe ref.
    box = next(r for r in graph.raw_rules if r.selector == ".box")
    assert box.wrappers == ("@supports (display: grid)", "@media (min-width: 40rem)")
    assert ("padding", "calc(var(--spacing) * 4)") in box.declarations
    assert "spin" in graph.used_keyframes
    assert "--color-teal-700" in graph.used_vars
    assert any(r.important and "License banner" in (r.raw_css or "") for r in graph.raw_rules)

    # Unprefixed @source inline / not inline safelist and blocklist.
    src_sheet = parse_css(
        '@import "pywind";\n'
        '@source inline("{hover:,}bg-red-{500,600}");\n'
        '@source not inline("hover:bg-red-600");\n'
    )
    src_graph = resolve_candidates(["bg-blue-500"], src_sheet, Theme.from_stylesheet(src_sheet))
    src_cands = {r.raw_candidate for r in src_graph.rules}
    assert {"bg-blue-500", "bg-red-500", "bg-red-600", "hover:bg-red-500"} <= src_cands
    assert "hover:bg-red-600" not in src_cands

    # @reference "pywind"; disables preflight & utilities while supporting @apply.
    ref_sheet = parse_css('@reference "pywind"; .btn { @apply px-4 py-2; }')
    ref_graph = resolve_candidates(["flex"], ref_sheet, Theme.from_stylesheet(ref_sheet))
    assert ref_graph.preflight_enabled is False
    assert ref_graph.emit_utilities is False
    assert not ref_graph.rules
    assert any(r.selector == ".btn" for r in ref_graph.raw_rules)

    # Edge Case #22: bare @import "tailwindcss/utilities"; without theme emits no theme colors.
    util_only = parse_css('@import "tailwindcss/utilities";')
    util_theme = Theme.from_stylesheet(util_only)
    util_graph = resolve_candidates(["bg-red-500", "flex"], util_only, util_theme)
    assert util_graph.preflight_enabled is False
    assert util_graph.emit_utilities is True
    assert "bg-red-500" in util_graph.unknown_candidates
    assert any(r.raw_candidate == "flex" for r in util_graph.rules)

    # Full reset `--*: initial;` clears colors and keyframes.
    reset_sheet = parse_css('@import "pywind"; @theme { --*: initial; }')
    reset_graph = resolve_candidates(
        ["bg-red-500", "animate-spin", "flex"],
        reset_sheet,
        Theme.from_stylesheet(reset_sheet),
    )
    assert "bg-red-500" in reset_graph.unknown_candidates
    assert "animate-spin" in reset_graph.unknown_candidates
    assert "spin" not in reset_graph.used_keyframes
    assert any(r.raw_candidate == "flex" for r in reset_graph.rules)

    # Programmatic custom utility with unsafe value raises CompileError.
    unsafe_rule = CSSRule(selector="&", declarations=(("content", "'</style>'"),))
    unsafe_block = UtilityBlock(name="evil", functional=False, body="", nodes=(unsafe_rule,))
    p_evil = parse_candidate("evil")
    assert p_evil is not None
    with pytest.raises(CompileError, match="Unsafe CSS value"):
        resolve_utility(p_evil, Theme.defaults(), {"evil": unsafe_block})

    # Programmatic unknown AtRule inside raw CSS without children stays passthrough.
    raw_at = parse_css('@import "pywind"; @font-face { font-family: Test; }')
    at_graph = resolve_candidates([], raw_at, Theme.from_stylesheet(raw_at))
    assert any(r.raw_css or r.wrappers for r in at_graph.raw_rules)

    # LayerOrderDirective without `properties` gets `properties` prepended when needed.
    lo_sheet = parse_css('@import "pywind"; @layer theme, base, utilities;')
    lo_graph = resolve_candidates(["shadow-md"], lo_sheet, Theme.from_stylesheet(lo_sheet))
    assert lo_graph.layer_order[0] == "properties"

    # Unused programmatic empty @supports block inside @utility is omitted cleanly.
    empty_at = UtilityBlock(
        name="noop",
        functional=False,
        body="",
        nodes=(AtRule(name="supports", params="(display: grid)", children=()),),
    )
    p_noop = parse_candidate("noop")
    assert p_noop is not None
    assert resolve_utility(p_noop, Theme.defaults(), {"noop": empty_at}) is not None


def test_validate_candidate_and_100kb_stress() -> None:
    theme = Theme.defaults()
    for good in (
        "flex",
        "p-4",
        "p-4!",
        "!p-4",
        "hover:p-4!",
        "hover:!p-4",
        "w-[calc(100%-2rem)]",
        "bg-[#0b6680]",
        "bg-teal-700/80",
        "supports-[display:grid]:grid",
        "supports-grid:grid",
        "flex-shrink-0",
        "flex-grow-0",
        "overflow-ellipsis",
        "decoration-slice",
        "break-words",
        "start-4",
        "end-4",
        "bg-left-top",
        "object-left-top",
        "shadow-inner",
        "max-w-prose",
        "max-w-screen-md",
        "[mask-type:luminance]",
        "has-[>img]:p-0",
        "[&>*]:p-2",
    ):
        assert validate_candidate(good, theme) is True, f"Expected valid: {good!r}"

    for bad in (
        "",
        " ",
        "!hover:p-4",
        "p-1/2",
        "supports-(display:grid):grid",
        "mask-linear-to-r",
        "interpolate-size",
        "bg-opacity-50",
        "text-opacity-50",
        "border-opacity-50",
        "divide-opacity-50",
        "ring-opacity-50",
        "placeholder-opacity-50",
        "transform",
        "filter",
        "backdrop-filter",
        "bg-[red;color:blue]",
        "w-[10px",
        "unknown-utility-xyz",
    ):
        assert validate_candidate(bad, theme) is False, f"Expected invalid: {bad!r}"

    # Custom variant cycle returns False safely in validate_candidate().
    cyc = {"a": CustomVariantDirective(name="a", selector=None, body="@variant a { @slot; }")}
    assert validate_candidate("a:flex", theme, custom_variants=cyc) is False

    # Prefix mode in validate_candidate().
    pref_theme = Theme.from_stylesheet(parse_css('@import "pywind" prefix(tw);'))
    assert validate_candidate("tw:flex", pref_theme) is True
    assert validate_candidate("flex", pref_theme) is False

    # 100KB candidate list & single huge candidate finish quickly without RecursionError.
    sheet = parse_css('@import "pywind";')
    base_theme = Theme.from_stylesheet(sheet)
    huge_list = [f"p-{i % 16}" for i in range(10_000)] + ["w-[" + "a" * 100_000 + "]"]
    start = time.monotonic()
    huge_graph = resolve_candidates(huge_list, sheet, base_theme)
    assert time.monotonic() - start < 2.0
    assert len(huge_graph.rules) == 16
    assert len(huge_graph.unknown_candidates) == 1


def test_resolver_additional_branch_coverage() -> None:
    css = """
    @import "pywind" prefix(tw);
    @utility sized-* {
      width: --value(--spacing-*, [length], integer, "half");
      height: --modifier(--spacing-*, [length], integer, "full");
      color: --default("inherit");
    }
    @utility ratio-box-* {
      aspect-ratio: --value(ratio);
    }
    @utility any-box-* {
      content: --value(any);
    }
    @utility num-box-* {
      opacity: --value(number);
      border-width: --value(percentage);
    }
    @utility bad-var {
      @variant nonexistent {
        color: red;
      }
    }
    @utility nested-rule-u {
      &:hover {
        @apply p-4;
      }
    }
    @layer components {
      .with-nested {
        color: red;
        @media (min-width: 40rem) {
          @apply px-2;
          color: blue;
        }
        &:focus {
          color: green;
        }
      }
    }
    """
    sheet = parse_css(css)
    theme = Theme.from_stylesheet(sheet)
    # Apply prefix(tw) in @apply.
    pref_apply = parse_css('@import "pywind" prefix(tw); .p { @apply tw:p-4; }')
    pref_graph = resolve_candidates([], pref_apply, Theme.from_stylesheet(pref_apply))
    assert any(r.selector == ".p" for r in pref_graph.raw_rules)

    # @apply with invalid syntax token raises CompileError.
    inv_apply = parse_css('@import "pywind"; .p { @apply "bad token"; }')
    with pytest.raises(CompileError, match="Unknown or invalid utility"):
        resolve_candidates([], inv_apply, Theme.from_stylesheet(inv_apply))

    # @variant unknown inside @utility raises CompileError.
    with pytest.raises(CompileError, match="Unknown variant"):
        resolve_candidates(["tw:bad-var"], sheet, theme)

    # Functional @utility branches: --value / --modifier / --default / ratio / any / arb / var.
    g = resolve_candidates(
        [
            "tw:sized-[20px]/[10px]",
            "tw:sized-(--my-w)/(--my-h)",
            "tw:ratio-box-16/9",
            "tw:any-box-foo",
            "tw:nested-rule-u",
            "tw:p-4!",
            "tw:bg-teal-700/80!",
        ],
        sheet,
        theme,
    )
    by_c = {r.raw_candidate: r for r in g.rules}
    assert by_c["tw:ratio-box-16/9"].declarations == (("aspect-ratio", "16/9"),)
    assert by_c["tw:any-box-foo"].declarations == (("content", "foo"),)
    assert "tw:sized-[20px]/[10px]" in by_c
    assert "tw:sized-(--my-w)/(--my-h)" in by_c
    assert any(c.selector == "&:hover" for c in by_c["tw:nested-rule-u"].children)
    assert any(r.important for r in by_c["tw:bg-teal-700/80!"].children)

    # Subpath imports: pywind/preflight only, pywind/theme only.
    pf_only = parse_css('@import "pywind/preflight";')
    pf_g = resolve_candidates(["flex"], pf_only, Theme.from_stylesheet(pf_only))
    assert pf_g.preflight_enabled is True
    assert pf_g.emit_utilities is False

    th_only = parse_css('@import "pywind/theme";')
    th_g = resolve_candidates(["flex"], th_only, Theme.from_stylesheet(th_only))
    assert th_g.preflight_enabled is False
    assert th_g.emit_utilities is False

    # Programmatic apply with important + theme.important_mode.
    imp_sheet = parse_css('@import "pywind" important;')
    imp_theme = Theme.from_stylesheet(imp_sheet)
    imp_g = resolve_candidates(["p-4", "[color:red]"], imp_sheet, imp_theme)
    assert all(r.important for r in imp_g.rules)

    # Empty candidate token skipped cleanly; validate_candidate prefix empty/bad.
    assert resolve_candidates([""], parse_css('@import "pywind";'), Theme.defaults()).rules == ()
    assert validate_candidate("", Theme.defaults()) is False
    assert validate_candidate("tw:", pref_theme := Theme.from_stylesheet(pref_apply)) is False
    assert validate_candidate("tw:bad!", pref_theme) is False

    # @apply with invalid prefixed token raises CompileError.
    bad_pref_apply = parse_css('@import "pywind" prefix(tw); .p { @apply tw:!hover:p-4; }')
    with pytest.raises(CompileError, match="Unknown or invalid utility"):
        resolve_candidates([], bad_pref_apply, Theme.from_stylesheet(bad_pref_apply))

    with_nested = next(r for r in pref_graph.raw_rules if r.selector == ".p")
    assert with_nested.declarations == (("padding", "calc(var(--spacing) * 4)"),)

    # Assert .with-nested inside sheet is actually resolved when raw rules are collected.
    nested_sheet = parse_css(
        '@import "pywind";\n'
        "@layer components {\n"
        "  .with-nested {\n"
        "    color: red;\n"
        "    @media (min-width: 40rem) {\n"
        "      @apply px-2;\n"
        "      color: blue;\n"
        "    }\n"
        "    &:focus { color: green; }\n"
        "  }\n"
        "}"
    )
    nested_graph = resolve_candidates([], nested_sheet, Theme.from_stylesheet(nested_sheet))
    wn = next(r for r in nested_graph.raw_rules if r.selector == ".with-nested")
    assert wn.declarations == (("color", "red"),)
    assert any(c.wrappers == ("@media (min-width: 40rem)",) for c in wn.children)
    assert any(c.selector == "&:focus" for c in wn.children)

    # Unknown custom utility directive name -> diagnostic message.
    from pywind.css_parser import Stylesheet, UnsupportedDirective

    unk_dir = Stylesheet(nodes=(UnsupportedDirective(name="legacy", raw="@legacy foo;"),))
    unk_g = resolve_candidates([], unk_dir, Theme.defaults())
    assert any("@legacy" in d for d in unk_g.diagnostics)


def test_apply_memo_modifier_isolation_and_property_keyframe_refs() -> None:
    # H1 / R1-H1 / R2-B3: memo key includes candidate.modifier.
    s_pair = parse_css(
        '@import "pywind"; '
        "@utility pair { "
        "@apply bg-teal-700/80 bg-teal-700/20 text-lg/7 text-lg/tight w-1/2 w-1/4; "
        "}"
    )
    g_pair = resolve_candidates(["pair"], s_pair, Theme.from_stylesheet(s_pair))
    decls = g_pair.rules[0].declarations
    assert (
        "background-color",
        "color-mix(in srgb, oklch(51.1% 0.096 186.391) 80%, transparent)",
    ) in decls
    assert (
        "background-color",
        "color-mix(in srgb, oklch(51.1% 0.096 186.391) 20%, transparent)",
    ) in decls
    assert ("line-height", "calc(var(--spacing) * 7)") in decls
    assert ("line-height", "var(--leading-tight)") in decls
    assert ("width", "calc(1 / 2 * 100%)") in decls
    assert ("width", "calc(1 / 4 * 100%)") in decls
    oklab_vals = [c.declarations[0][1] for c in g_pair.rules[0].children]
    assert any("80%" in v for v in oklab_vals)
    assert any("20%" in v for v in oklab_vals)

    # H1 functional modifier collision + negative memo poisoning check.
    s_badge = parse_css(
        '@import "pywind"; '
        '@utility badge-* { background: --value("a"); opacity: --modifier(integer); } '
        "@utility use-badges { @apply badge-a/10 badge-a/90; }"
    )
    g_badge = resolve_candidates(["use-badges"], s_badge, Theme.from_stylesheet(s_badge))
    assert g_badge.rules[0].declarations == (
        ("background", "a"),
        ("opacity", "10"),
        ("background", "a"),
        ("opacity", "90"),
    )

    from pywind.resolver import _ApplyBudget

    budget = _ApplyBudget()
    assert (
        resolve_utility(
            parse_candidate("w-1/0"),
            Theme.defaults(),
            _apply_stack=("root",),
            _apply_budget=budget,
        )
        is None
    )
    assert (
        resolve_utility(
            parse_candidate("w-1/2"),
            Theme.defaults(),
            _apply_stack=("root",),
            _apply_budget=budget,
        )
        is not None
    )

    # C1-F8 / R2-LOW-1: local_vars / keyframe_refs do not contaminate sibling memo entries.
    s_iso = parse_css(
        '@import "pywind"; '
        "@utility u1 { @apply bg-red-500 animate-spin; } "
        "@utility u2 { color: red; } "
        "@utility combo { @apply u1 u2; }"
    )
    b_iso = _ApplyBudget()
    resolve_utility(
        parse_candidate("combo"),
        Theme.from_stylesheet(s_iso),
        {u.name: u for u in s_iso.utilities},
        _apply_budget=b_iso,
    )
    u2_rule, u2_vars = b_iso.memo[("u2", None, False)]
    assert u2_vars == frozenset()
    assert u2_rule is not None
    assert u2_rule.keyframe_refs == frozenset()

    # Direct resolve_utility call with pre-populated used_keyframes sink does not leak.
    s_h = parse_css("@utility helper { color: teal; }")
    h_rule = resolve_utility(
        parse_candidate("helper"),
        Theme.defaults(),
        {"helper": s_h.utilities[0]},
        used_keyframes={"bounce"},
    )
    assert h_rule is not None
    assert h_rule.keyframe_refs == frozenset()

    # C1-F9: ResolvedRule.property_refs includes child-rule @property refs (e.g. hover:ring-2).
    s_ring = parse_css(
        '@import "pywind"; '
        "@utility u_ring { @apply hover:ring-2; } "
        "@utility u_outer { @apply u_ring; }"
    )
    g_ring = resolve_candidates(["u_outer"], s_ring, Theme.from_stylesheet(s_ring))
    assert "--tw-ring-shadow" in g_ring.rules[0].property_refs
    assert "--tw-shadow" in g_ring.rules[0].property_refs


def test_520_flat_rules_budget_reset_and_functional_utility_fixes() -> None:
    # R2-B6: 520 unrelated flat CSS rules x 8 @apply tokens must not hit per-expansion step cap.
    flat_css = '@import "pywind"; ' + " ".join(
        f".c{i} {{ @apply flex p-1 m-1 text-sm font-bold text-white bg-black rounded; }}"
        for i in range(520)
    )
    flat_sheet = parse_css(flat_css)
    flat_graph = resolve_candidates([], flat_sheet, Theme.from_stylesheet(flat_sheet))
    assert len(flat_graph.raw_rules) == 520

    # H2 / R2-B1: injection attempts in functional @utility modifiers & bare any rejected.
    inj_css = (
        '@import "pywind"; '
        "@utility my-badge-* { color: --value(any); opacity: --modifier([any]); } "
        "@utility my-var2-* { opacity: --modifier([color]); } "
        "@utility tag-* { content: --modifier([any]); } "
        "@utility rawu-* { content: --value(any); }"
    )
    inj_sheet = parse_css(inj_css)
    inj_theme = Theme.from_stylesheet(inj_sheet)
    for bad in (
        "my-badge-foo}body{x/[1;background:red]",
        "my-badge-ok/(--a;background:url(evil))",
        "my-var2-ok/[red;color:blue]",
        "my-badge-ok/[expression(1)]",
        "my-badge-ok/[url(javascript:alert(1))]",
        "tag-x/[a][b]",
        "rawu-a;b",
        "rawu-a}b{c",
        "rawu-a\\b",
    ):
        g = resolve_candidates([bad], inj_sheet, inj_theme)
        assert not g.rules, f"Should reject {bad!r}, got {g.rules}"
        assert bad in g.unknown_candidates

    # Valid arbitrary modifier decoding (`\_` -> `_`, `_` -> space).
    dec_g = resolve_candidates(["tag-x/[foo\\_bar]", "tag-x/[a_b]"], inj_sheet, inj_theme)
    dec_map = {r.raw_candidate: r.declarations for r in dec_g.rules}
    assert dec_map["tag-x/[foo\\_bar]"] == (("content", "foo_bar"),)
    assert dec_map["tag-x/[a_b]"] == (("content", "a b"),)

    # H8: F4 multi-decl fallback, F5 --modifier --default(1.5), F6 span cursor, F14 static mod.
    f_css = (
        '@import "pywind"; '
        "@utility mytab-* { tab-size: --value(integer); tab-size: --value([integer]); } "
        "@utility lead-* { "
        "font-size: --value([length]); line-height: --modifier(number, --default(1.5)); "
        "} "
        '@utility pair-* { --x: --value([any]) " " --value([any]); } '
        "@utility card { padding: 4px; }"
    )
    f_sheet = parse_css(f_css)
    f_graph = resolve_candidates(
        [
            "mytab-4",
            "mytab-[8]",
            "mytab-foo",
            "lead-[16px]",
            "lead-[16px]/2",
            "lead-[16px]/bad",
            "lead-foo",
            "pair-[--value(bar)]",
            "card",
            "card/50",
        ],
        f_sheet,
        Theme.from_stylesheet(f_sheet),
    )
    by_cand = {r.raw_candidate: r.declarations for r in f_graph.rules}
    assert by_cand["mytab-4"] == (("tab-size", "4"),)
    assert by_cand["mytab-[8]"] == (("tab-size", "8"),)
    assert by_cand["lead-[16px]"] == (("font-size", "16px"), ("line-height", "1.5"))
    assert by_cand["lead-[16px]/2"] == (("font-size", "16px"), ("line-height", "2"))
    assert by_cand["pair-[--value(bar)]"] == (("--x", '--value(bar) " " --value(bar)'),)
    assert by_cand["card"] == (("padding", "4px"),)
    assert set(f_graph.unknown_candidates) == {
        "mytab-foo",
        "lead-[16px]/bad",
        "lead-foo",
        "card/50",
    }


def test_raw_rule_sanitization_fanout_catch_before_marker_and_inner_sort_keys() -> None:
    # M4 / C1-F15 / R2-B9: _walk_raw_nodes rejects unsafe </style> in programmatic AST.
    from pywind.css_parser import Stylesheet

    unsafe_raw = Stylesheet(
        nodes=(CSSRule(selector=".x", declarations=(("content", "'</style><script>'"),)),)
    )
    with pytest.raises(CompileError, match="Unsafe CSS value"):
        resolve_candidates([], unsafe_raw, Theme.defaults())

    unsafe_prop = Stylesheet(
        nodes=(
            AtRule(
                name="property",
                params="--tw-foo",
                children=(CSSRule(selector="", declarations=(("initial-value", "</style>"),)),),
            ),
        )
    )
    with pytest.raises(CompileError, match="Unsafe CSS value"):
        resolve_candidates([], unsafe_prop, Theme.defaults())

    # M6 / C1-F13: per-candidate variant fan-out limit lands in unknown_candidates.
    s = parse_css('@import "pywind";')
    g_m6 = resolve_candidates(
        ["marker:marker:marker:marker:text-red-500", "flex"],
        s,
        Theme.from_stylesheet(s),
    )
    assert [r.raw_candidate for r in g_m6.rules] == ["flex"]
    assert g_m6.unknown_candidates == ("marker:marker:marker:marker:text-red-500",)

    # H9: before:marker:flex uses `& *::marker` / `& *::-webkit-details-marker`.
    theme = Theme.defaults()
    reg = VariantRegistry(theme)
    p_bm = parse_candidate("before:marker:flex")
    assert p_bm is not None
    r_bm = apply_variants(resolve_utility(p_bm, theme), p_bm.variants, reg)
    assert r_bm is not None
    assert [c.selector for c in r_bm[0].children] == [
        "& *::marker",
        "&::marker",
        "& *::-webkit-details-marker",
        "&::-webkit-details-marker",
    ]

    # R1-L2 / C1-F16 / R2-LOW-2: preserve full inner sort keys for before:/after: stacks.
    p_sbh = parse_candidate("sm:before:hover:text-red-500")
    p_sbf = parse_candidate("sm:before:focus:text-red-500")
    assert p_sbh is not None
    assert p_sbf is not None
    r_sbh = apply_variants(resolve_utility(p_sbh, theme), p_sbh.variants, reg)
    r_sbf = apply_variants(resolve_utility(p_sbf, theme), p_sbf.variants, reg)
    assert r_sbh is not None
    assert r_sbf is not None
    assert [k[3] for k in r_sbh[0].order_key[1]] == ["sm", "before", "hover"]
    assert [k[3] for k in r_sbf[0].order_key[1]] == ["sm", "before", "focus"]
    assert r_sbh[0].order_key[1] < r_sbf[0].order_key[1]


def test_iteration3_safe_css_quotes_modifiers_and_cumulative_budgets() -> None:
    from pywind.css_parser import RawComment, Stylesheet, UtilityBlock

    # R8 / R4-B1 + C3-N5: uniform _safe_css_fragment() across AST paths.
    unsafe_cases = (
        ("sel", parse_css('@import "pywind"; .a</style><script> { color: red; }'), []),
        (
            "grp_media",
            parse_css('@import "pywind"; @media (min-width: 1px)</style> { .a { color: red; } }'),
            [],
        ),
        (
            "prop",
            parse_css('@import "pywind"; @property --x</style> { syntax: "*"; inherits: false; }'),
            [],
        ),
        (
            "comment",
            Stylesheet(nodes=(RawComment(text="/* </style><script> */", important=False),)),
            [],
        ),
        (
            "util_at",
            Stylesheet(
                nodes=(
                    UtilityBlock(
                        name="u_evil",
                        functional=False,
                        body="",
                        nodes=(
                            AtRule(
                                name="media",
                                params="(min-width:1px)</style>",
                                body="",
                                children=(CSSRule(selector="&", declarations=(("color", "red"),)),),
                            ),
                        ),
                    ),
                )
            ),
            ["u_evil"],
        ),
    )
    for label, ss, cands in unsafe_cases:
        with pytest.raises(CompileError, match="Unsafe"):
            resolve_candidates(cands, ss, Theme.defaults())
        assert label

    valid_ss = parse_css(
        '@import "pywind"; '
        '@media (width >= 40rem) { .ok { content: "a > b"; } } '
        "@container (width >= 20rem) { .c { display: flex; } }"
    )
    valid_graph = resolve_candidates([], valid_ss, Theme.from_stylesheet(valid_ss))
    assert len(valid_graph.raw_rules) == 2

    # R9 / R4-B2 + C3-N2/N3/N4: quote-aware functional calls, escaped quotes, extraneous mod.
    q_ss = parse_css(
        '@import "pywind"; '
        '@utility m4-* { display: flex; content: "--value(foo)"; } '
        '@utility qstr2-* { content: "--value("; tab-size: --value(integer); } '
        '@utility eq3-* { content: "a\\"--value([any])" --value([any]); } '
        "@utility escq-* { content: 'it\\'s' --value(integer); } "
        "@utility stat-* { tab-size: --value(integer); } "
        "@utility nmod-* { tab-size: --value(integer); &:hover { opacity: --modifier(number); } }"
    )
    q_graph = resolve_candidates(
        ["m4-x", "qstr2-4", "eq3-[ok]", "escq-5", "stat-4/50", "nmod-4/50"],
        q_ss,
        Theme.from_stylesheet(q_ss),
    )
    q_map = {r.raw_candidate: r.declarations for r in q_graph.rules}
    assert q_map["m4-x"] == (("display", "flex"), ("content", '"--value(foo)"'))
    assert q_map["qstr2-4"] == (("content", '"--value("'), ("tab-size", "4"))
    assert q_map["eq3-[ok]"] == (("content", '"a\\"--value([any])" ok'),)
    assert q_map["escq-5"] == (("content", "'it\\'s' 5"),)
    assert q_map["nmod-4/50"] == (("tab-size", "4"),)
    assert q_graph.unknown_candidates == ("stat-4/50",)

    # R10 / R4-B3 + C3-N7: nested 520x8 passes, double-count fixed, 200x1024 blocked.
    nested_css = (
        '@import "pywind"; .wrap { '
        + " ".join(
            f".c{i} {{ @apply flex p-1 m-1 text-sm font-bold text-white bg-black rounded; }}"
            for i in range(520)
        )
        + " }"
    )
    nested_ss = parse_css(nested_css)
    nested_graph = resolve_candidates([], nested_ss, Theme.from_stylesheet(nested_ss))
    assert len(nested_graph.raw_rules[0].children) == 520

    d12_css = (
        '@import "pywind"; @utility d0 { @apply d1 d1; } '
        + " ".join(f"@utility d{i} {{ @apply d{i + 1} d{i + 1}; }}" for i in range(1, 12))
        + " @utility d12 { color: red; }"
    )
    d12_ss = parse_css(d12_css)
    d12_graph = resolve_candidates(["d0"], d12_ss, Theme.from_stylesheet(d12_ss))
    assert len(d12_graph.rules[0].declarations) == 4096

    d13_css = (
        '@import "pywind"; @utility d0 { @apply d1 d1; } '
        + " ".join(f"@utility d{i} {{ @apply d{i + 1} d{i + 1}; }}" for i in range(1, 13))
        + " @utility d13 { color: red; }"
    )
    d13_ss = parse_css(d13_css)
    with pytest.raises(CompileError, match=r"declaration budget \(4096\)"):
        resolve_candidates(["d0"], d13_ss, Theme.from_stylesheet(d13_ss))

    amp_css = (
        '@import "pywind"; @utility d0 { @apply d1 d1; } '
        + " ".join(f"@utility d{i} {{ @apply d{i + 1} d{i + 1}; }}" for i in range(1, 10))
        + " @utility d10 { color: red; } "
        + " ".join(f".b{i} {{ @apply d0; }}" for i in range(200))
    )
    amp_ss = parse_css(amp_css)
    with pytest.raises(CompileError, match=r"stylesheet declaration budget \(65536\)"):
        resolve_candidates([], amp_ss, Theme.from_stylesheet(amp_ss))


def test_iteration4_post_variant_budget_and_quote_aware_amp() -> None:
    # V6 / C5-H1: top-level apply_variants() fan-out cannot bypass max_total_decls / children.
    d12_defs = (
        " ".join(f"@utility d{i} {{ @apply d{i + 1} d{i + 1}; }}" for i in range(12))
        + " @utility d12 { color: red; }"
    )
    ss = parse_css('@import "pywind"; ' + d12_defs)
    th = Theme.from_stylesheet(ss)
    with pytest.raises(CompileError, match=r"stylesheet declaration budget \(65536\)"):
        resolve_candidates(["marker:marker:marker:d0"], ss, th, include_preflight=False)

    prefixes = (
        "sm:",
        "md:",
        "lg:",
        "xl:",
        "2xl:",
        "hover:",
        "focus:",
        "active:",
        "visited:",
        "dark:",
        "first:",
        "last:",
        "odd:",
        "even:",
        "open:",
        "enabled:",
    )
    with pytest.raises(CompileError, match=r"stylesheet declaration budget \(65536\)"):
        resolve_candidates(
            [f"{p}marker:marker:marker:d0" for p in prefixes], ss, th, include_preflight=False
        )

    child_defs = (
        '@import "pywind"; @utility ch { '
        + " ".join(f"& .c{i} {{ color: red; }}" for i in range(300))
        + " }"
    )
    ch_ss = parse_css(child_defs)
    with pytest.raises(CompileError, match=r"stylesheet child rule budget \(16384\)"):
        resolve_candidates(
            ["marker:marker:marker:ch"],
            ch_ss,
            Theme.from_stylesheet(ch_ss),
            include_preflight=False,
        )

    # V6 / C5-M4: _replace_unescaped_amp() preserves literal & inside quotes.
    qamp_ss = parse_css('@import "pywind"; @custom-variant qamp (&[data-x="&"]);')
    qamp_graph = resolve_candidates(
        ['[&[data-x="&"]]:flex', '[&[data-x="a&b"]]:flex', "qamp:flex"],
        qamp_ss,
        Theme.from_stylesheet(qamp_ss),
        include_preflight=False,
    )
    sel_map = {r.raw_candidate: r.selector for r in qamp_graph.rules}
    assert sel_map['[&[data-x="&"]]:flex'] == r'.\[\&\[data-x\=\"\&\"\]\]\:flex[data-x="&"]'
    assert sel_map['[&[data-x="a&b"]]:flex'] == r'.\[\&\[data-x\=\"a\&b\"\]\]\:flex[data-x="a&b"]'
    assert sel_map["qamp:flex"] == r'.qamp\:flex[data-x="&"]'


def test_iteration5_dag_fanout_and_nested_variant_budget() -> None:
    from pywind.resolver import ResolvedRule, _count_rule_tree

    ss = parse_css('@import "pywind";')
    th = Theme.from_stylesheet(ss)

    # X1a / X1b: interleaved marker: + before: DAGs stop fast in all entrypoints.
    for reps in (5, 7):
        cand = "marker:marker:before:" * reps + "marker:marker:flex"
        t0 = time.monotonic()
        graph = resolve_candidates([cand], ss, th, include_preflight=False)
        elapsed_res = time.monotonic() - t0
        assert cand in graph.unknown_candidates
        assert graph.rules == ()
        assert elapsed_res < 0.25

        t1 = time.monotonic()
        assert not validate_candidate(cand, th)
        assert time.monotonic() - t1 < 0.25

        apply_ss = parse_css(f'@import "pywind"; .foo {{ @apply {cand}; }}')
        t2 = time.monotonic()
        with pytest.raises(CompileError, match="virtual node limit"):
            resolve_candidates(
                [], apply_ss, Theme.from_stylesheet(apply_ss), include_preflight=False
            )
        assert time.monotonic() - t2 < 0.25

    # Normal multi-variant stacking remains intact.
    normal = (
        "before:hover:content-none",
        "marker:hover:text-red-500",
        "dark:before:hover:content-none",
        "sm:before:marker:text-red-500",
        "marker:marker:marker:text-red-500",
    )
    ok_graph = resolve_candidates(normal, ss, th, include_preflight=False)
    assert ok_graph.unknown_candidates == ()
    resolved_cands = {r.raw_candidate for r in ok_graph.rules}
    assert resolved_cands == set(normal)

    # Direct memoized saturating _count_rule_tree() on a 2^30 shared-child DAG.
    leaf = ResolvedRule(layer="utilities", selector=".leaf", declarations=(("color", "red"),))
    node = leaf
    for idx in range(30):
        node = ResolvedRule(
            layer="utilities",
            selector=f".n{idx}",
            declarations=(),
            children=(node, node),
        )
    t3 = time.monotonic()
    d_cnt, c_cnt = _count_rule_tree(node, max_decls=65_536, max_children=16_384)
    assert time.monotonic() - t3 < 0.1
    assert d_cnt == 65_537
    assert c_cnt == 16_385

    # X1c: nested author @variant and high-branch custom @variant enforce budget & depth caps.
    d12_defs = (
        " ".join(f"@utility d{i} {{ @apply d{i + 1} d{i + 1}; }}" for i in range(12))
        + " @utility d12 { color: red; }"
    )
    for k in (3, 15):
        nested = "@variant marker { " * k + "@apply d0;" + " }" * k
        v_ss = parse_css(f'@import "pywind"; {d12_defs} .w {{ {nested} }}')
        t4 = time.monotonic()
        with pytest.raises(CompileError, match="declaration budget"):
            resolve_candidates([], v_ss, Theme.from_stylesheet(v_ss), include_preflight=False)
        assert time.monotonic() - t4 < 0.25

    cv64_def = "@custom-variant cv64 (" + ", ".join(f"&.b{i}" for i in range(64)) + ");"
    cv64_ss = parse_css(
        f'@import "pywind"; {cv64_def} {d12_defs} .w {{ @variant cv64 {{ @apply d0; }} }}'
    )
    t5 = time.monotonic()
    with pytest.raises(CompileError, match="declaration budget"):
        resolve_candidates([], cv64_ss, Theme.from_stylesheet(cv64_ss), include_preflight=False)
    assert time.monotonic() - t5 < 0.25

    # Literal-CSS exponential @variant marker nesting hits child/decl budget quickly.
    lit_nested = "@variant marker { " * 5 + "color: red;" + " }" * 5
    lit_ss = parse_css(f'@import "pywind"; .w {{ {lit_nested} }}')
    with pytest.raises(CompileError, match="budget"):
        resolve_candidates([], lit_ss, Theme.from_stylesheet(lit_ss), include_preflight=False)

    # Depth cap on nested @variant hover blocks.
    deep_nested = "@variant hover { " * 33 + "color: red;" + " }" * 33
    deep_ss = parse_css(f'@import "pywind"; .w {{ {deep_nested} }}')
    with pytest.raises(CompileError, match=r"maximum nesting depth \(32\)"):
        resolve_candidates([], deep_ss, Theme.from_stylesheet(deep_ss), include_preflight=False)

    # Normal author @variant nesting with @apply continues passing.
    good_ss = parse_css(
        '@import "pywind"; .ok { @variant dark { @variant hover { @apply text-red-500; } } }'
    )
    good_graph = resolve_candidates(
        [], good_ss, Theme.from_stylesheet(good_ss), include_preflight=False
    )
    assert len(good_graph.raw_rules) == 1
    assert len(good_graph.raw_rules[0].children) == 1
    assert good_graph.raw_rules[0].children[0].wrappers == ("@media (prefers-color-scheme: dark)",)


def test_iteration6_dos_budgets_depth_memo_and_apply_registry() -> None:
    from pywind.resolver import ResolvedRule, _count_rule_tree, _VariantFanoutError

    # Y1.2: pre-materialization rejection on cv4096 and cv64 with large bodies (<50ms).
    cv4096_def = "@custom-variant cv4096 (" + ",".join("&" for _ in range(4096)) + ");"
    cv64_def = "@custom-variant cv64 (" + ", ".join(f"&.b{i}" for i in range(64)) + ");"
    ch500 = " ".join(f"& .c{i} {{ color: red; }}" for i in range(500))
    ch5000 = " ".join(f"& .c{i} {{ color: red; }}" for i in range(5000))
    ch100 = " ".join(f"& .c{i} {{ color: red; }}" for i in range(100))
    for css_src, match in (
        (
            f'@import "pywind"; {cv4096_def} .w {{ @variant cv4096 {{ {ch500} }} }}',
            "expansion limit",
        ),
        (
            f'@import "pywind"; {cv4096_def} @utility u500 {{ {ch500} }} '
            ".w { @variant cv4096 { @apply u500; } }",
            "expansion limit",
        ),
        (f'@import "pywind"; {cv64_def} .w {{ @variant cv64 {{ {ch5000} }} }}', "budget"),
        (
            f'@import "pywind"; {cv4096_def} '
            f".w {{ @variant cv4096 {{ @media (min-width: 1px) {{ {ch100} }} }} }}",
            "expansion limit",
        ),
        (
            f'@import "pywind"; {cv64_def} '
            f".w {{ @variant cv64 {{ @media (min-width: 1px) {{ {ch100} }} }} }}",
            "budget",
        ),
    ):
        ss_v = parse_css(css_src)
        th_v = Theme.from_stylesheet(ss_v)
        t0 = time.monotonic()
        with pytest.raises(CompileError, match=match):
            resolve_candidates([], ss_v, th_v, include_preflight=False)
        assert time.monotonic() - t0 < 0.25

    # Y1.3 + C9-M2: prefix fan-out, cv4096 candidate, marker*3:k0, cv64:uc256 OK vs cv64:uc257.
    k0_children = " ".join(f"& .c{i} {{ color: red; }}" for i in range(512))
    uc256_children = " ".join(f"& .c{i} {{ color: red; }}" for i in range(256))
    uc257_children = " ".join(f"& .c{i} {{ color: red; }}" for i in range(257))
    fan_ss = parse_css(
        f'@import "pywind"; {cv64_def} {cv4096_def} '
        f"@utility c500 {{ {ch500} }} "
        f"@utility k0 {{ {k0_children} }} "
        f"@utility uc256 {{ {uc256_children} }} "
        f"@utility uc257 {{ {uc257_children} }}"
    )
    fan_th = Theme.from_stylesheet(fan_ss)
    for cand, match in (
        ("cv64:before:c500", r"stylesheet child rule budget \(16384\)"),
        ("marker:marker:marker:k0", r"stylesheet child rule budget \(16384\)"),
        ("cv64:uc257", r"stylesheet child rule budget \(16384\)"),
    ):
        t1 = time.monotonic()
        with pytest.raises(CompileError, match=match):
            resolve_candidates([cand], fan_ss, fan_th, include_preflight=False)
        assert time.monotonic() - t1 < 0.25

    with pytest.raises(CompileError, match="expansion limit"):
        resolve_candidates(["cv4096:w-[1px]"], fan_ss, fan_th, include_preflight=False)

    exact_graph = resolve_candidates(["cv64:uc256"], fan_ss, fan_th, include_preflight=False)
    assert exact_graph.unknown_candidates == ()
    assert len(exact_graph.rules) == 64

    # Y5 e2e: Turkish dotted capital I preserves @supports (color: lab(from red l a b)).
    sh_i_ss = parse_css(
        '@import "pywind"; @theme { --shadow-t: 0 2px 4px "İ" red, 0 2px 4px var(--c); }'
    )
    sh_a_ss = parse_css(
        '@import "pywind"; @theme { --shadow-t: 0 2px 4px "I" red, 0 2px 4px var(--c); }'
    )
    g_i = resolve_candidates(
        ["shadow-t/50"], sh_i_ss, Theme.from_stylesheet(sh_i_ss), include_preflight=False
    )
    g_a = resolve_candidates(
        ["shadow-t/50"], sh_a_ss, Theme.from_stylesheet(sh_a_ss), include_preflight=False
    )
    assert len(g_i.rules) == 1
    assert len(g_i.rules[0].children) == 1
    assert g_i.rules[0].children[0].wrappers == ("@supports (color: lab(from red l a b))",)
    assert tuple((k, v.replace("İ", "I")) for k, v in g_i.rules[0].declarations) == (
        g_a.rules[0].declarations
    )
    assert tuple((k, v.replace("İ", "I")) for k, v in g_i.rules[0].children[0].declarations) == (
        g_a.rules[0].children[0].declarations
    )

    # Y6.1: nesting depth cap in _apply_variants_bounded().
    base_ss = parse_css('@import "pywind";')
    base_th = Theme.from_stylesheet(base_ss)
    base_reg = VariantRegistry(base_th)
    base_rule = resolve_utility(parse_candidate("content-none"), base_th)
    assert base_rule is not None
    ok32 = apply_variants(base_rule, ["before"] * 32, base_reg)
    assert ok32 is not None
    assert len(ok32) == 1
    depth = 0
    cur = ok32[0]
    while cur.children:
        depth += 1
        cur = cur.children[0]
    assert depth == 31
    for bad_n in (33, 1024, 2000):
        with pytest.raises(_VariantFanoutError, match=r"nesting depth \(32\)"):
            apply_variants(base_rule, ["before"] * bad_n, base_reg)

    # Y6.2: _count_rule_tree() memo distinguishes (id, decl_cap, child_cap).
    deep_leaf = ResolvedRule(
        layer="utilities",
        selector=".l",
        declarations=tuple((f"--p{i}", "1") for i in range(10)),
    )
    root = ResolvedRule(
        layer="utilities",
        selector=".r",
        declarations=(),
        children=tuple(deep_leaf for _ in range(10)),
    )
    shared_memo: dict[tuple[int, int | None, int | None], tuple[int, int]] = {}
    assert _count_rule_tree(root, max_decls=5, max_children=5, memo=shared_memo) == (6, 6)
    assert _count_rule_tree(root, max_decls=1000, max_children=1000, memo=shared_memo) == (100, 10)
    assert _count_rule_tree(root, memo=shared_memo) == (100, 10)
    assert _count_rule_tree(root, max_decls=5, max_children=1000, memo=shared_memo) == (6, 10)
    assert _count_rule_tree(root, max_decls=1000, max_children=1, memo=shared_memo) == (100, 2)

    # Y6.5: @apply forwards variant_registry so custom @variant works inside @utility.
    ap_ss = parse_css(
        '@import "pywind"; '
        "@custom-variant myv (&.my); "
        "@utility ucv { @variant myv { color: red; } } "
        ".w { @apply ucv; }"
    )
    ap_graph = resolve_candidates([], ap_ss, Theme.from_stylesheet(ap_ss), include_preflight=False)
    assert len(ap_graph.raw_rules) == 1
    assert any(ch.selector == "&.my" for ch in ap_graph.raw_rules[0].children)
