"""Unit tests for pywind.variants: all 88 built-in variants, stacking, custom variants, safety."""

from __future__ import annotations

import time

import pytest

from pywind.css_parser import (
    AtRule,
    CSSRule,
    CustomVariantDirective,
    LayerBlock,
    VariantDirective,
    parse_css,
)
from pywind.errors import CompileError
from pywind.theme import Theme
from pywind.variants import (
    BUILTIN_VARIANT_MAP,
    BUILTIN_VARIANTS,
    ORDER_SENSITIVE_MODIFIERS,
    VariantRegistry,
    parse_variant_token,
    validate_arbitrary_variant,
)


def test_builtin_variants_count_orders_and_kinds() -> None:
    assert len(BUILTIN_VARIANTS) == 88
    assert len(BUILTIN_VARIANT_MAP) == 88
    orders = [v.order for v in BUILTIN_VARIANTS]
    assert set(orders) == set(range(1, 83))
    assert orders == sorted(orders)

    static_count = sum(1 for v in BUILTIN_VARIANTS if v.kind == "static")
    functional_count = sum(1 for v in BUILTIN_VARIANTS if v.kind == "functional")
    compound_count = sum(1 for v in BUILTIN_VARIANTS if v.kind == "compound")
    assert static_count == 71
    assert functional_count == 12
    assert compound_count == 5

    # Exact shared canonical orders: 64 (min-width responsive) and 66 (min-width container).
    order_64 = {v.name for v in BUILTIN_VARIANTS if v.order == 64}
    assert order_64 == {"sm", "md", "lg", "xl", "2xl", "min"}
    order_66 = {v.name for v in BUILTIN_VARIANTS if v.order == 66}
    assert order_66 == {"@", "@min"}
    assert BUILTIN_VARIANT_MAP["max"].order == 63
    assert BUILTIN_VARIANT_MAP["@max"].order == 65
    assert BUILTIN_VARIANT_MAP["hover"].order == 43
    assert BUILTIN_VARIANT_MAP["focus"].order == 44
    assert BUILTIN_VARIANT_MAP["dark"].order == 71
    assert BUILTIN_VARIANT_MAP["noscript"].order == 82
    assert len(ORDER_SENSITIVE_MODIFIERS) == 12


@pytest.mark.parametrize(
    ("variant", "expected_sel", "expected_wrappers", "expected_prepend"),
    [
        ("*", ":is(& > *)", (), ()),
        ("**", ":is(& *)", (), ()),
        ("first-letter", "&::first-letter", (), ()),
        ("first-line", "&::first-line", (), ()),
        ("file", "&::file-selector-button", (), ()),
        ("placeholder", "&::placeholder", (), ()),
        ("backdrop", "&::backdrop", (), ()),
        ("details-content", "&::details-content", (), ()),
        ("before", "&::before", (), (("content", "var(--tw-content)"),)),
        ("after", "&::after", (), (("content", "var(--tw-content)"),)),
        ("first", "&:first-child", (), ()),
        ("last", "&:last-child", (), ()),
        ("only", "&:only-child", (), ()),
        ("odd", "&:nth-child(odd)", (), ()),
        ("even", "&:nth-child(even)", (), ()),
        ("first-of-type", "&:first-of-type", (), ()),
        ("last-of-type", "&:last-of-type", (), ()),
        ("only-of-type", "&:only-of-type", (), ()),
        ("visited", "&:visited", (), ()),
        ("target", "&:target", (), ()),
        ("open", "&:is([open], :popover-open, :open)", (), ()),
        ("default", "&:default", (), ()),
        ("checked", "&:checked", (), ()),
        ("indeterminate", "&:indeterminate", (), ()),
        ("placeholder-shown", "&:placeholder-shown", (), ()),
        ("autofill", "&:autofill", (), ()),
        ("optional", "&:optional", (), ()),
        ("required", "&:required", (), ()),
        ("valid", "&:valid", (), ()),
        ("invalid", "&:invalid", (), ()),
        ("user-valid", "&:user-valid", (), ()),
        ("user-invalid", "&:user-invalid", (), ()),
        ("in-range", "&:in-range", (), ()),
        ("out-of-range", "&:out-of-range", (), ()),
        ("read-only", "&:read-only", (), ()),
        ("empty", "&:empty", (), ()),
        ("focus-within", "&:focus-within", (), ()),
        ("hover", "&:hover", ("@media (hover: hover)",), ()),
        ("focus", "&:focus", (), ()),
        ("focus-visible", "&:focus-visible", (), ()),
        ("active", "&:active", (), ()),
        ("enabled", "&:enabled", (), ()),
        ("disabled", "&:disabled", (), ()),
        ("inert", "&:is([inert], [inert] *)", (), ()),
        ("motion-safe", "&", ("@media (prefers-reduced-motion: no-preference)",), ()),
        ("motion-reduce", "&", ("@media (prefers-reduced-motion: reduce)",), ()),
        ("contrast-more", "&", ("@media (prefers-contrast: more)",), ()),
        ("contrast-less", "&", ("@media (prefers-contrast: less)",), ()),
        ("portrait", "&", ("@media (orientation: portrait)",), ()),
        ("landscape", "&", ("@media (orientation: landscape)",), ()),
        ("ltr", '&:where(:dir(ltr), [dir="ltr"], [dir="ltr"] *)', (), ()),
        ("rtl", '&:where(:dir(rtl), [dir="rtl"], [dir="rtl"] *)', (), ()),
        ("dark", "&", ("@media (prefers-color-scheme: dark)",), ()),
        ("starting", "&", ("@starting-style",), ()),
        ("print", "&", ("@media print",), ()),
        ("forced-colors", "&", ("@media (forced-colors: active)",), ()),
        ("inverted-colors", "&", ("@media (inverted-colors: inverted)",), ()),
        ("pointer-none", "&", ("@media (pointer: none)",), ()),
        ("pointer-coarse", "&", ("@media (pointer: coarse)",), ()),
        ("pointer-fine", "&", ("@media (pointer: fine)",), ()),
        ("any-pointer-none", "&", ("@media (any-pointer: none)",), ()),
        ("any-pointer-coarse", "&", ("@media (any-pointer: coarse)",), ()),
        ("any-pointer-fine", "&", ("@media (any-pointer: fine)",), ()),
        ("noscript", "&", ("@media (scripting: none)",), ()),
    ],
)
def test_static_variants_exact_transforms(
    variant: str,
    expected_sel: str,
    expected_wrappers: tuple[str, ...],
    expected_prepend: tuple[tuple[str, str], ...],
) -> None:
    reg = VariantRegistry(Theme.defaults())
    res = reg.resolve(variant)
    assert res is not None
    assert len(res) == 1
    tr = res[0]
    assert tr.selector_template == expected_sel
    assert tr.wrappers == expected_wrappers
    assert tr.prepend_declarations == expected_prepend


def test_multi_rule_variants_marker_selection_not_hover() -> None:
    reg = VariantRegistry(Theme.defaults())

    marker = reg.resolve("marker")
    assert marker is not None
    assert [t.selector_template for t in marker] == [
        "& ::marker",
        "&::marker",
        "& ::-webkit-details-marker",
        "&::-webkit-details-marker",
    ]

    selection = reg.resolve("selection")
    assert selection is not None
    assert [t.selector_template for t in selection] == ["& ::selection", "&::selection"]

    not_hover = reg.resolve("not-hover")
    assert not_hover is not None
    assert len(not_hover) == 2
    assert not_hover[0].selector_template == "&:not(:hover)"
    assert not_hover[0].wrappers == ()
    assert not_hover[1].selector_template == "&"
    assert not_hover[1].wrappers == ("@media not (hover: hover)",)


def test_responsive_and_container_variants_and_resets() -> None:
    theme = Theme.defaults()
    reg = VariantRegistry(theme)

    assert reg.resolve("sm") is not None
    assert reg.resolve("sm")[0].wrappers == ("@media (width >= 40rem)",)
    assert reg.resolve("md")[0].wrappers == ("@media (width >= 48rem)",)
    assert reg.resolve("lg")[0].wrappers == ("@media (width >= 64rem)",)
    assert reg.resolve("xl")[0].wrappers == ("@media (width >= 80rem)",)
    assert reg.resolve("2xl")[0].wrappers == ("@media (width >= 96rem)",)
    assert reg.resolve("max-md")[0].wrappers == ("@media (width < 48rem)",)
    assert reg.resolve("min-[600px]")[0].wrappers == ("@media (width >= 600px)",)
    assert reg.resolve("max-[600px]")[0].wrappers == ("@media (width < 600px)",)
    assert reg.resolve("min-(--bp)") is None
    assert reg.resolve("max-(600px)") is None
    assert reg.resolve("min-[--bp]") is None

    # Sort keys: order 64 ascending, order 63 descending, order 66 ascending, order 65 descending.
    sm_key = reg.resolve("sm")[0].sort_key
    md_key = reg.resolve("md")[0].sort_key
    min_600 = reg.resolve("min-[600px]")[0].sort_key
    assert min_600 < sm_key < md_key

    max_lg = reg.resolve("max-lg")[0].sort_key
    max_md = reg.resolve("max-md")[0].sort_key
    assert max_lg < max_md

    # Container queries (note @md = 28rem vs viewport md = 48rem).
    assert reg.resolve("@sm")[0].wrappers == ("@container (width >= 24rem)",)
    assert reg.resolve("@md")[0].wrappers == ("@container (width >= 28rem)",)
    assert reg.resolve("@7xl")[0].wrappers == ("@container (width >= 80rem)",)
    assert reg.resolve("@sm/card")[0].wrappers == ("@container card (width >= 24rem)",)
    assert reg.resolve("@max-md")[0].wrappers == ("@container (width < 28rem)",)
    assert reg.resolve("@max-md/card")[0].wrappers == ("@container card (width < 28rem)",)
    assert reg.resolve("@min-[400px]")[0].wrappers == ("@container (width >= 400px)",)
    assert reg.resolve("@max-[600px]")[0].wrappers == ("@container (width < 600px)",)
    assert reg.resolve("@[400px]")[0].wrappers == ("@container (width >= 400px)",)
    assert reg.resolve("@max-card") is None
    assert reg.resolve("@(400px)") is None
    assert reg.resolve("@[20cqw]")[0].sort_key[0] == 66
    assert reg.resolve("@max-[20cqw]")[0].sort_key[0] == 65
    assert reg.resolve("@max-lg")[0].sort_key < reg.resolve("@max-md")[0].sort_key
    assert reg.resolve("@sm")[0].sort_key < reg.resolve("@md")[0].sort_key

    # Breakpoint and container namespace resets remove defaults and add custom tokens.
    sheet = parse_css(
        "@import 'pywind';\n"
        "@theme {\n"
        "  --breakpoint-*: initial;\n"
        "  --breakpoint-tablet: 50rem;\n"
        "  --container-*: initial;\n"
        "  --container-card: 30rem;\n"
        "}\n"
    )
    custom_theme = Theme.from_stylesheet(sheet)
    creg = VariantRegistry.from_stylesheet(sheet, custom_theme)
    assert creg.resolve("sm") is None
    assert creg.resolve("md") is None
    assert creg.resolve("tablet")[0].wrappers == ("@media (width >= 50rem)",)
    assert creg.resolve("max-tablet")[0].wrappers == ("@media (width < 50rem)",)
    assert creg.has_variant("tablet")
    assert not creg.has_variant("nonexistent-bp")
    assert creg.resolve("@sm") is None
    assert creg.resolve("@card")[0].wrappers == ("@container (width >= 30rem)",)
    assert creg.resolve("@max-card")[0].wrappers == ("@container (width < 30rem)",)


def test_compound_functional_and_arbitrary_variants() -> None:
    reg = VariantRegistry(Theme.defaults())

    # group / peer / in / has / not
    assert reg.resolve("group-hover")[0].wrappers == ("@media (hover: hover)",)
    assert reg.resolve("group-hover")[0].selector_template == ":is(:where(.group):hover &)"
    assert (
        reg.resolve("group-hover/card")[0].selector_template == ":is(:where(.group\\/card):hover &)"
    )
    assert reg.resolve("group-data-open")[0].selector_template == ":is(:where(.group)[data-open] &)"
    assert (
        reg.resolve("group-aria-expanded")[0].selector_template
        == ':is(:where(.group)[aria-expanded="true"] &)'
    )
    assert (
        reg.resolve("group-has-[:checked]")[0].selector_template
        == ":is(:where(.group):has(:is(:checked)) &)"
    )
    assert (
        reg.resolve("group-[.is-active]/nav")[0].selector_template
        == ":is(:where(.group\\/nav):is(.is-active) &)"
    )
    assert reg.resolve("group-[&>svg]")[0].selector_template == ":is(:where(.group)>svg &)"
    assert reg.resolve("peer-checked")[0].selector_template == ":is(:where(.peer):checked ~ &)"
    assert (
        reg.resolve("peer-checked/draft")[0].selector_template
        == ":is(:where(.peer\\/draft):checked ~ &)"
    )
    assert (
        reg.resolve("peer-data-[state=open]")[0].selector_template
        == ':is(:where(.peer)[data-state="open"] ~ &)'
    )
    assert reg.resolve("in-[.card]")[0].selector_template == ":where(:is(.card)) &"
    assert reg.resolve("in-[&>div]")[0].selector_template == ":where(:where(*)>div) &"
    assert reg.resolve("in-data-open")[0].selector_template == ":where([data-open]) &"
    assert reg.resolve("in-hover")[0].wrappers == ("@media (hover: hover)",)
    assert reg.resolve("in-hover")[0].selector_template == ":where(:hover) &"
    assert reg.resolve("has-[:checked]")[0].selector_template == "&:has(:is(:checked))"
    assert reg.resolve("has-checked")[0].selector_template == "&:has(:checked)"
    assert reg.resolve("has-[>img]")[0].selector_template == "&:has( > img)"
    assert reg.resolve("has-[&:focus]")[0].selector_template == "&:has(:focus)"
    assert reg.resolve("has-checked/foo") is None
    assert reg.resolve("not-checked/foo") is None
    assert reg.resolve("not-supports-[display:grid]")[0].wrappers == (
        "@supports not (display:grid)",
    )
    assert reg.resolve("not-has-[:checked]")[0].selector_template == "&:not(:has(:is(:checked)))"
    assert reg.resolve("not-[.active]")[0].selector_template == "&:not(:is(.active))"
    assert reg.resolve("not-[&:disabled]")[0].selector_template == "&:not(:disabled)"
    assert reg.resolve("not-starting") is None
    assert reg.resolve("not-before") is None
    assert reg.resolve("not-marker") is None
    assert reg.resolve("not-print")[0].wrappers == ("@media not print",)
    assert reg.resolve("not-[@media(print)]") is None
    assert reg.resolve("not-supports-[not_(display:grid)]")[0].wrappers == (
        "@supports (display:grid)",
    )
    assert reg.resolve("not-in-range")[0].selector_template == "&:not(:in-range)"
    assert reg.resolve("not-@sm")[0].wrappers == ("@container not (width >= 24rem)",)
    assert reg.resolve("not-@sm/card") is None

    # aria / data / nth / supports
    assert reg.resolve("aria-expanded")[0].selector_template == '&[aria-expanded="true"]'
    assert reg.resolve("aria-custom")[0].selector_template == '&[aria-custom="true"]'
    assert reg.resolve("aria-[sort=ascending]")[0].selector_template == '&[aria-sort="ascending"]'
    assert reg.resolve("aria-[label='a\"b']")[0].selector_template == "&[aria-label='a\"b']"
    assert reg.resolve('aria-[foo="bar"]')[0].selector_template == '&[aria-foo="bar"]'
    assert reg.resolve("aria-[expanded]")[0].selector_template == "&[aria-expanded]"
    assert reg.resolve("aria-[sort=]") is None
    assert reg.resolve("aria-[bad!name]") is None
    assert reg.resolve("aria-123bad") is None
    assert reg.resolve("data-open")[0].selector_template == "&[data-open]"
    assert reg.resolve("data-[open]")[0].selector_template == "&[data-open]"
    assert reg.resolve("data-[size=large]")[0].selector_template == '&[data-size="large"]'
    assert reg.resolve("data-[size='a\"b']")[0].selector_template == "&[data-size='a\"b']"
    assert reg.resolve("data-[size=] ") is None
    assert reg.resolve("data-[bad!name]") is None
    assert reg.resolve("data-123bad") is None
    assert reg.resolve("nth-2")[0].selector_template == "&:nth-child(2)"
    assert reg.resolve("nth-[2n+1]")[0].selector_template == "&:nth-child(2n+1)"
    assert reg.resolve("nth-last-2")[0].selector_template == "&:nth-last-child(2)"
    assert reg.resolve("nth-of-type-3")[0].selector_template == "&:nth-of-type(3)"
    assert reg.resolve("nth-last-of-type-odd")[0].selector_template == "&:nth-last-of-type(odd)"
    assert reg.resolve("nth-foo") is None
    assert reg.resolve("nth-[]") is None
    assert reg.resolve("nth-last-2/card") is None
    assert reg.resolve("supports-grid")[0].wrappers == ("@supports (grid: var(--tw))",)
    assert reg.resolve("supports-[display:grid]")[0].wrappers == ("@supports (display:grid)",)
    assert reg.resolve("supports-[backdrop-filter]")[0].wrappers == (
        "@supports (backdrop-filter: var(--tw))",
    )
    assert reg.resolve("supports-[not_(display:grid)]")[0].wrappers == (
        "@supports not (display:grid)",
    )
    # Edge Case #12: parenthesis form rejected.
    assert reg.resolve("supports-(display:grid)") is None
    assert parse_variant_token("supports-(display:grid)") is None
    assert reg.resolve("supports-[123bad]") is None
    assert reg.resolve("supports-123bad") is None

    # Arbitrary variants
    assert validate_arbitrary_variant("[&_p]") == "& p"
    assert validate_arbitrary_variant("[&>*]") == "&>*"
    assert validate_arbitrary_variant("[&[data-open]]") == "&[data-open]"
    assert validate_arbitrary_variant("[@supports(display:grid)]") == "@supports (display:grid)"
    assert validate_arbitrary_variant("[@media(min-width:900px)]") == "@media (min-width:900px)"
    assert validate_arbitrary_variant("[@starting-style]") == "@starting-style"
    assert validate_arbitrary_variant("[@starting-style_foo]") is None
    assert validate_arbitrary_variant("[@import_'evil']") is None
    assert validate_arbitrary_variant("[@media]") is None
    assert validate_arbitrary_variant("[p]") is None
    assert validate_arbitrary_variant("[a]_[b]") is None
    assert validate_arbitrary_variant("[]") is None
    assert reg.resolve("[&_p]")[0].selector_template == "& p"
    assert reg.resolve("[@media(min-width:900px)]")[0].wrappers == ("@media (min-width:900px)",)
    assert reg.resolve("[@media(print)]")[0].sort_key[0] == 101
    assert reg.resolve("[&_p]")[0].sort_key[0] == 100
    assert reg.resolve("group-" * 20 + "hover") is None


def test_parse_variant_token_edge_cases_and_security() -> None:
    assert parse_variant_token("") is None
    assert parse_variant_token("!hover") is None
    assert parse_variant_token("group-") is None
    assert parse_variant_token("aria-") is None
    assert parse_variant_token("group-hover/a/b") is None
    assert parse_variant_token("group-hover/") is None
    assert parse_variant_token("group-hover/1bad!") is None
    assert parse_variant_token("group-[.a:b]/nav") is not None
    assert parse_variant_token("data-[label='a/b']") is not None
    assert parse_variant_token("data-[unclosed") is None
    assert parse_variant_token("[" * 40 + "]" * 40) is None
    assert parse_variant_token("data-['unterminated]") is None
    assert parse_variant_token("data-[)]") is None

    for bad in (
        "[&;color:red]",
        "[&{color:red}]",
        "[&</style><script>]",
        "[&\\3c]",
        "[&/*comment*/]",
        "[&\x00]",
        "[&\n]",
        "[&[a='unclosed]]",
    ):
        assert validate_arbitrary_variant(bad) is None

    # 100KB pathological arbitrary variant returns None in linear time.
    start = time.monotonic()
    big = "[" + "&" * 100_000 + "]"
    assert validate_arbitrary_variant(big) is None
    assert time.monotonic() - start < 0.2


def test_custom_variants_shorthand_slot_compose_override_and_cycles() -> None:
    css = """
    @import "pywind";
    @custom-variant dark (&:where(.dark, .dark *));
    @custom-variant hocus (&:hover, &:focus);
    @custom-variant any-hover {
      @media (any-hover: hover) {
        &:hover {
          @slot;
        }
      }
    }
    @custom-variant hover-focus {
      @variant hover {
        @variant focus {
          @slot;
        }
      }
    }
    @custom-variant child (& > *);
    """
    sheet = parse_css(css)
    theme = Theme.from_stylesheet(sheet)
    reg = VariantRegistry.from_stylesheet(sheet, theme)

    # Override inherits canonical order 71 for dark.
    dark = reg.resolve("dark")
    assert dark is not None
    assert dark[0].selector_template == "&:where(.dark, .dark *)"
    assert dark[0].wrappers == ()
    assert dark[0].sort_key[0] == 71

    # not-dark negates the overridden selector, not @media prefers-color-scheme.
    not_dark = reg.resolve("not-dark")
    assert not_dark is not None
    assert not_dark[0].selector_template == "&:not(:where(.dark, .dark *))"

    hocus = reg.resolve("hocus")
    assert hocus is not None
    assert [t.selector_template for t in hocus] == ["&:hover", "&:focus"]

    any_hover = reg.resolve("any-hover")
    assert any_hover is not None
    assert any_hover[0].wrappers == ("@media (any-hover: hover)",)
    assert any_hover[0].selector_template == "&:hover"

    hf = reg.resolve("hover-focus")
    assert hf is not None
    assert hf[0].wrappers == ("@media (hover: hover)",)
    assert hf[0].selector_template == "&:hover:focus"

    child = reg.resolve("child")
    assert child is not None
    assert child[0].selector_template == "& > *"

    # Programmatic LayerBlock containing CustomVariantDirective is discovered by from_stylesheet().
    from pywind.css_parser import Stylesheet

    layered_sheet = Stylesheet(
        nodes=(
            LayerBlock(
                name="utilities",
                body=(
                    CustomVariantDirective(
                        name="layered-custom",
                        selector="&.layered",
                        body=None,
                    ),
                ),
            ),
        )
    )
    layered_reg = VariantRegistry.from_stylesheet(layered_sheet, theme)
    layered = layered_reg.resolve("layered-custom")
    assert layered is not None
    assert layered[0].selector_template == "&.layered"

    # Programmatic CustomVariantDirective fallback when nodes == () and body is provided.
    reg_prog = VariantRegistry(theme)
    reg_prog.register_custom_variant(
        CustomVariantDirective(
            name="prog",
            selector=None,
            body="@media (scripting: enabled) { @slot; }",
        )
    )
    prog_res = reg_prog.resolve("prog")
    assert prog_res is not None
    assert prog_res[0].wrappers == ("@media (scripting: enabled)",)

    # Programmatic bad body without @slot raises CompileError.
    with pytest.raises(CompileError):
        reg_prog.register_custom_variant(
            CustomVariantDirective(name="badprog", selector=None, body="@media print { }")
        )

    # Unsafe shorthand selector raises CompileError.
    with pytest.raises(CompileError):
        reg_prog.register_custom_variant(
            CustomVariantDirective(name="evil", selector="&;color:red", body=None)
        )

    # Self-cycle raises CompileError eagerly.
    cyc_self = parse_css("@custom-variant a { @variant a { @slot; } }")
    with pytest.raises(CompileError, match="Circular @custom-variant"):
        VariantRegistry.from_stylesheet(cyc_self, Theme.defaults())

    # Override built-in referencing itself raises CompileError.
    cyc_override = parse_css("@custom-variant hover { @variant hover { @slot; } }")
    with pytest.raises(CompileError, match="Circular @custom-variant"):
        VariantRegistry.from_stylesheet(cyc_override, Theme.defaults())

    # 3-node cycle raises CompileError eagerly.
    cyc3 = parse_css(
        "@custom-variant a { @variant b { @slot; } }\n"
        "@custom-variant b { @variant c { @slot; } }\n"
        "@custom-variant c { @variant a { @slot; } }\n"
    )
    with pytest.raises(CompileError, match="Circular @custom-variant"):
        VariantRegistry.from_stylesheet(cyc3, Theme.defaults())

    # Indirect cycle through compound prefix (`not-b`).
    cyc_compound = parse_css(
        "@custom-variant a { @variant not-b { @slot; } }\n"
        "@custom-variant b { @variant a { @slot; } }\n"
    )
    with pytest.raises(CompileError, match="Circular @custom-variant"):
        VariantRegistry.from_stylesheet(cyc_compound, Theme.defaults())

    # Deep chain exceeding nesting cap raises CompileError.
    deep_css = "\n".join(
        f"@custom-variant v{i} {{ @variant v{i + 1} {{ @slot; }} }}" for i in range(18)
    )
    deep_css += "\n@custom-variant v18 (&.end);"
    deep_sheet = parse_css(deep_css)
    deep_reg = VariantRegistry.from_stylesheet(deep_sheet, Theme.defaults())
    with pytest.raises(CompileError, match="nesting depth"):
        deep_reg.resolve("v0")

    # Unknown @variant inside @custom-variant raises CompileError.
    unk_sheet = parse_css("@custom-variant u { @variant does-not-exist { @slot; } }")
    unk_reg = VariantRegistry.from_stylesheet(unk_sheet, Theme.defaults())
    with pytest.raises(CompileError, match="Unknown @variant"):
        unk_reg.resolve("u")

    # Multi-slot fan-out DoS cap raises CompileError.
    fan_reg = VariantRegistry(Theme.defaults())
    fan_reg.register_custom_variant(
        CustomVariantDirective(
            name="dbl",
            selector=None,
            body=None,
            nodes=(
                LayerBlock(
                    name="utilities",
                    body=(
                        VariantDirective(name="marker", body=(AtRule(name="slot"),)),
                        VariantDirective(name="marker", body=(AtRule(name="slot"),)),
                    ),
                ),
            ),
        )
    )
    fan_reg.register_custom_variant(
        CustomVariantDirective(
            name="boom",
            selector=None,
            body=None,
            nodes=tuple(
                CSSRule(
                    selector=f"&.c{i}",
                    children=(VariantDirective(name="dbl", body=(AtRule(name="slot"),)),),
                )
                for i in range(10)
            ),
        )
    )
    with pytest.raises(CompileError, match="expansion limit"):
        fan_reg.resolve("boom")


def test_variants_additional_branches_and_edge_cases() -> None:
    reg = VariantRegistry(Theme.defaults())
    assert reg.resolve("max-md/card") is None
    assert reg.resolve("min-md/card") is None
    assert reg.resolve("aria-expanded/card") is None
    assert reg.resolve("data-open/card") is None
    assert reg.resolve("supports-grid/card") is None
    assert reg.resolve("@sm/1bad") is None
    assert reg.resolve("@[") is None
    assert reg.resolve("@max-[") is None
    assert reg.resolve("@max-(--bp)") is None
    assert reg.resolve("@max-[--bp]") is None
    assert reg.resolve("min-[") is None
    assert reg.resolve("min-[]") is None
    assert reg.resolve("aria-[") is None
    assert reg.resolve("aria-[]") is None
    assert reg.resolve("data-[") is None
    assert reg.resolve("data-[]") is None
    assert reg.resolve("nth-[") is None
    assert reg.resolve("supports-[") is None
    assert reg.resolve("supports-[]") is None
    assert reg.resolve("supports-[a_b_c]") is None
    assert reg.resolve("group-[") is None
    assert reg.resolve("group-[]") is None
    assert reg.resolve("group-[@media(print)]") is None
    assert reg.resolve("group-does-not-exist") is None
    assert reg.resolve("group-hover/card") is not None
    assert reg.resolve("group-hover/1bad") is None
    assert reg.resolve("in-does-not-exist") is None
    assert reg.resolve("has-does-not-exist") is None
    assert reg.resolve("not-does-not-exist") is None
    assert reg.resolve("not-marker") is None
    assert reg.resolve("not-starting") is None
    assert reg.resolve("not-[@supports(display:grid)]") is None
    assert reg.resolve("[@media_]") is None
    assert reg.resolve("[@media(width>=40rem)]")[0].wrappers == ("@media (width>=40rem)",)
    assert reg.resolve("[@container(min-width:20rem)]") is not None
    assert reg.resolve("[@scope(.card)]") is not None
    assert validate_arbitrary_variant("[&_a,b]:") is None
    assert validate_arbitrary_variant("[&[data-x='a,b']]") == "&[data-x='a,b']"
    assert validate_arbitrary_variant("[&_p/*c*/]") is None
    assert validate_arbitrary_variant("[&_[a)]") is None
    assert validate_arbitrary_variant("[   ]") is None
    assert validate_arbitrary_variant("x") is None

    # Named group/peer with non-ident modifier starting with digit gets escaped cleanly.
    reg_re = VariantRegistry(Theme.defaults())
    reg_re.register_custom_variant(CustomVariantDirective(name="cv", selector="&.a", body=None))
    # Re-registering existing custom variant keeps its order.
    reg_re.register_custom_variant(CustomVariantDirective(name="cv", selector="&.b", body=None))
    assert reg_re.resolve("cv")[0].selector_template == "&.b"
    assert reg_re.has_variant("cv")
    # Block custom variant with empty slot-free AST raises CompileError on resolve.
    reg_re._custom["empty_cv"] = (99, CustomVariantDirective("empty_cv", None, None), ())
    with pytest.raises(CompileError, match="did not produce any @slot"):
        reg_re.resolve("empty_cv")
    # Shorthand empty selector raises CompileError on resolve.
    reg_re._custom["blank_cv"] = (100, CustomVariantDirective("blank_cv", " , ", None), ())
    with pytest.raises(CompileError, match="empty selector"):
        reg_re.resolve("blank_cv")
    # Unsafe CSSRule selector inside block custom variant raises CompileError.
    reg_re._custom["bad_sel_cv"] = (
        101,
        CustomVariantDirective(
            "bad_sel_cv",
            None,
            None,
            nodes=(CSSRule(selector="&;evil", children=(AtRule(name="slot"),)),),
        ),
        (CSSRule(selector="&;evil", children=(AtRule(name="slot"),)),),
    )
    with pytest.raises(CompileError, match="Unsafe selector"):
        reg_re.resolve("bad_sel_cv")
    # Direct cycle check when bypassing registration via internal dict.
    reg_re._custom["direct_cyc"] = (
        102,
        CustomVariantDirective(
            "direct_cyc",
            None,
            None,
            nodes=(VariantDirective(name="direct_cyc", body=(AtRule(name="slot"),)),),
        ),
        (VariantDirective(name="direct_cyc", body=(AtRule(name="slot"),)),),
    )
    with pytest.raises(CompileError, match="Circular @custom-variant"):
        reg_re.resolve("direct_cyc")

    # _negate_wrapper & compound helper checks.
    from pywind.variants import _escape_marker_name, _negate_wrapper, _quote_attr_value

    assert _escape_marker_name("2nav") == r"\32 nav"
    assert _escape_marker_name("nav.item") == r"nav\.item"
    assert _quote_attr_value("a'b\"c") == "'a\\'b\"c'"
    assert _negate_wrapper("@media not print") == "@media print"
    assert _negate_wrapper("@container card not (width >= 24rem)") == (
        "@container card (width >= 24rem)"
    )
    assert _negate_wrapper("@container invalid") is None
    assert _negate_wrapper("@unknown foo") is None
    assert _negate_wrapper("@starting-style") is None

    # not-hover negated via custom variant with 2 wrappers returns None.
    reg_re._custom["multi_wrap"] = (
        103,
        CustomVariantDirective(
            "multi_wrap",
            None,
            None,
            nodes=(
                AtRule(
                    name="media",
                    params="print",
                    children=(
                        AtRule(
                            name="supports",
                            params="(display: grid)",
                            children=(AtRule(name="slot"),),
                        ),
                    ),
                ),
            ),
        ),
        (
            AtRule(
                name="media",
                params="print",
                children=(
                    AtRule(
                        name="supports",
                        params="(display: grid)",
                        children=(AtRule(name="slot"),),
                    ),
                ),
            ),
        ),
    )
    assert reg_re.resolve("not-multi_wrap") is None
    # not-dark when dark is @media not print returns @media print.
    assert reg_re.resolve("multi_wrap")[0].wrappers == (
        "@media print",
        "@supports (display: grid)",
    )
    assert reg_re.resolve("has-multi_wrap") is None
    assert reg_re.resolve("in-multi_wrap") is None


def test_custom_variant_empty_branch_dag_and_nest_inner() -> None:
    # C1 / C1-F1 / R2-B4: empty @variant branches must not trigger exponential recursion.
    css_k2 = (
        '@import "pywind"; '
        + " ".join(
            f"@custom-variant e{i} {{ @variant e{i + 1} {{}} @variant e{i + 1} {{}} "
            f"@variant e{i + 1} {{ @slot; }} }}"
            for i in range(15)
        )
        + " @custom-variant e15 { &:is(.x) { @slot; } }"
    )
    s_k2 = parse_css(css_k2)
    reg_k2 = VariantRegistry.from_stylesheet(s_k2, Theme.from_stylesheet(s_k2))
    start = time.monotonic()
    res_k2 = reg_k2.resolve("e0")
    assert time.monotonic() - start < 0.2
    assert res_k2 is not None
    assert res_k2[0].selector_template == "&:is(.x)"

    css_k10 = (
        '@import "pywind"; '
        + " ".join(
            f"@custom-variant q{i} {{ "
            + " ".join(f"@variant q{i + 1} {{}}" for _ in range(10))
            + f" @variant q{i + 1} {{ @slot; }} }}"
            for i in range(8)
        )
        + " @custom-variant q8 { &:is(.x) { @slot; } }"
    )
    s_k10 = parse_css(css_k10)
    reg_k10 = VariantRegistry.from_stylesheet(s_k10, Theme.from_stylesheet(s_k10))
    start = time.monotonic()
    res_k10 = reg_k10.resolve("q0")
    assert time.monotonic() - start < 0.2
    assert res_k10 is not None
    assert res_k10[0].selector_template == "&:is(.x)"

    # R2-LOW-10: _resolve_custom preserves nest_inner from inner variants like `before`.
    s_ni = parse_css("@custom-variant mybefore { @variant before { @slot; } }")
    reg_ni = VariantRegistry.from_stylesheet(s_ni, Theme.defaults())
    res_ni = reg_ni.resolve("mybefore")
    assert res_ni is not None
    assert res_ni[0].nest_inner is True
    assert res_ni[0].selector_template == "&::before"
    assert res_ni[0].prepend_declarations == (("content", "var(--tw-content)"),)


def test_media_container_range_queries_and_programmatic_at_rule_safety() -> None:
    reg = VariantRegistry(Theme.defaults())
    assert reg.resolve("[@media(width>=500px)]")[0].wrappers == ("@media (width>=500px)",)
    assert reg.resolve("[@media(width>500px)]")[0].wrappers == ("@media (width>500px)",)
    assert reg.resolve("[@media(width<=500px)]")[0].wrappers == ("@media (width<=500px)",)
    assert reg.resolve("[@media(400px<=width<=800px)]")[0].wrappers == (
        "@media (400px<=width<=800px)",
    )
    assert reg.resolve("[@media(width_>=_500px)]")[0].wrappers == ("@media (width >= 500px)",)
    assert reg.resolve("[@container(width>=400px)]")[0].wrappers == ("@container (width>=400px)",)
    assert reg.resolve("[@media(width>=500px)_and_(height<800px)]")[0].wrappers == (
        "@media (width>=500px) and (height<800px)",
    )

    for unsafe in (
        "[@media(</style>)]",
        "[@media(a<script>)]",
        "[@media(a>b)]",
        "[@media(width>>500px)]",
        "[@media_width>=500px]",
        "[@supports(width>=500px)]",
        "[@media(width>=500px);color:red]",
        "[&a\ud800b]",
        "[&a\x80b]",
        "[&a\x9bb]",
        "[&a\ufeffb]",
        "[&a\u202eb]",
        "[&a\u2028b]",
    ):
        assert validate_arbitrary_variant(unsafe) is None, f"Should reject {unsafe!r}"

    # M4 / C1-F12 / R2-B9: programmatic @custom-variant AtRule validation.
    with pytest.raises(CompileError, match="Unsafe @import"):
        reg.register_custom_variant(
            CustomVariantDirective(
                name="badimp",
                selector=None,
                body=None,
                nodes=(
                    AtRule(
                        name="import",
                        params='"https://evil.test/x.css"',
                        children=(AtRule(name="slot"),),
                    ),
                ),
            )
        )
    with pytest.raises(CompileError, match="Unsafe @media"):
        reg.register_custom_variant(
            CustomVariantDirective(
                name="badmed",
                selector=None,
                body=None,
                nodes=(
                    AtRule(
                        name="media",
                        params="print) { } body { color:red; } @media (x",
                        children=(AtRule(name="slot"),),
                    ),
                ),
            )
        )
    # Valid Media Queries L4 range inside programmatic @custom-variant stays allowed.
    reg.register_custom_variant(
        CustomVariantDirective(
            name="wide",
            selector=None,
            body=None,
            nodes=(
                AtRule(
                    name="media",
                    params="(width >= 40rem)",
                    children=(AtRule(name="slot"),),
                ),
            ),
        )
    )
    assert reg.resolve("wide")[0].wrappers == ("@media (width >= 40rem)",)
    # Direct _custom injection is also rejected during _expand_custom_nodes.
    reg._custom["bypass"] = (
        200,
        CustomVariantDirective("bypass", None, None),
        (AtRule(name="import", params='"evil.css"', children=(AtRule(name="slot"),)),),
    )
    with pytest.raises(CompileError, match="Unsafe @import"):
        reg.resolve("bypass")


def test_compound_variant_parity_supports_functions_and_low_fixes() -> None:
    reg = VariantRegistry(Theme.defaults())

    # H9 / C1-F7: not-group-hover and not-group-hover/card.
    ngh = reg.resolve("not-group-hover")
    assert ngh is not None
    assert len(ngh) == 2
    assert ngh[0].selector_template == "&:not(:is(:where(.group):hover *))"
    assert ngh[1].wrappers == ("@media not (hover: hover)",)

    nghc = reg.resolve("not-group-hover/card")
    assert nghc is not None
    assert len(nghc) == 2
    assert nghc[0].selector_template == r"&:not(:is(:where(.group\/card):hover *))"
    assert nghc[1].wrappers == ("@media not (hover: hover)",)

    npc = reg.resolve("not-peer-checked/draft")
    assert npc is not None
    assert npc[0].selector_template == r"&:not(:is(:where(.peer\/draft):checked ~ *))"

    # Invalid compound variants return None matching live TW4.
    for invalid in (
        "not-not-hover",
        "in-data-[theme=dark]/card",
        "in-hover/card",
        "group-marker",
        "peer-before",
        "in-before",
        "has-before",
        "peer-[~div]",
        "group-[~div]",
        "not-[&_p]",
        "not-[.a_&_b]",
        'data-[x="a"_"b"]',
        'aria-[x="a"_"b"]',
    ):
        assert reg.resolve(invalid) is None, f"Should reject {invalid!r}"

    # M3 / R1-M3: functional @supports tests emit without extra parens.
    assert reg.resolve("supports-[selector(:has(*))]")[0].wrappers == (
        "@supports selector(:has(*))",
    )
    assert reg.resolve("supports-[font-tech(color-COLRv1)]")[0].wrappers == (
        "@supports font-tech(color-COLRv1)",
    )
    assert reg.resolve("supports-[font-format(woff2)]")[0].wrappers == (
        "@supports font-format(woff2)",
    )

    # R1-L8 & R2-LOW-11: escape/quote-aware _safe_replace_amp and bounded comma splitting.
    from pywind.variants import _safe_replace_amp, _split_top_level_commas

    assert _safe_replace_amp(r"\&[data-x='&'] &", ".cls") == r"\&[data-x='&'] .cls"
    assert _split_top_level_commas("(" * 40 + "," + ")" * 40) == []
    assert _split_top_level_commas("a, b(1, 2), c") == ["a", "b(1, 2)", "c"]
    assert reg.resolve("[@starting-style]") is not None
    assert reg.resolve("[@media(min-width:10px)]") is not None
    assert reg.resolve("[@media_]") is None


def test_nested_compound_selectors_and_guards() -> None:
    from pywind.resolver import apply_variants, resolve_utility
    from pywind.utilities import parse_candidate

    theme = Theme.defaults()
    reg = VariantRegistry(theme)

    # R1 / C3-N1: all 14 empirical nested compound selectors vs live tailwindcss@4.3.5.
    nested_cases = (
        (
            "group-group-hover:flex",
            "@media (hover: hover)",
            r":is(:is(:where(.group):hover :where(.group)) .group-group-hover\:flex)",
        ),
        (
            "group-group-hover/card:flex",
            "@media (hover: hover)",
            r":is(:is(:where(.group):hover :where(.group\/card)) .group-group-hover\/card\:flex)",
        ),
        (
            "group-peer-hover:flex",
            "@media (hover: hover)",
            r":is(:is(:where(.peer):hover ~ :where(.group)) .group-peer-hover\:flex)",
        ),
        (
            "peer-peer-hover:flex",
            "@media (hover: hover)",
            r":is(:is(:where(.peer):hover ~ :where(.peer)) ~ .peer-peer-hover\:flex)",
        ),
        (
            "group-in-hover:flex",
            "@media (hover: hover)",
            r":is(:where(:hover) :where(.group) .group-in-hover\:flex)",
        ),
        (
            "group-in-data-[open]:flex",
            None,
            r":is(:where([data-open]) :where(.group) .group-in-data-\[open\]\:flex)",
        ),
        (
            "peer-in-hover:flex",
            "@media (hover: hover)",
            r":is(:where(:hover) :where(.peer) ~ .peer-in-hover\:flex)",
        ),
        (
            "in-in-hover:flex",
            "@media (hover: hover)",
            r":where(:where(:hover) *) .in-in-hover\:flex",
        ),
        (
            "has-group-hover:flex",
            "@media (hover: hover)",
            r".has-group-hover\:flex:has(:is(:where(.group):hover *))",
        ),
        (
            "has-in-hover:flex",
            "@media (hover: hover)",
            r".has-in-hover\:flex:has(:where(:hover) *)",
        ),
        (
            "in-group-hover:flex",
            "@media (hover: hover)",
            r":where(:is(:where(.group):hover *)) .in-group-hover\:flex",
        ),
        (
            "in-peer-hover:flex",
            "@media (hover: hover)",
            r":where(:is(:where(.peer):hover ~ *)) .in-peer-hover\:flex",
        ),
        (
            "not-group-in-hover:flex",
            None,
            r".not-group-in-hover\:flex:not(:is(:where(:hover) :where(.group) *))",
        ),
        (
            "not-peer-in-hover:flex",
            None,
            r".not-peer-in-hover\:flex:not(:is(:where(:hover) :where(.peer) ~ *))",
        ),
    )
    for cand, exp_wrap, exp_sel in nested_cases:
        parsed = parse_candidate(cand)
        assert parsed is not None
        out = apply_variants(resolve_utility(parsed, theme), parsed.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"
        got_wrap = out[0].wrappers[0] if out[0].wrappers else None
        assert got_wrap == exp_wrap, f"{cand}: {got_wrap!r}"
        if cand.startswith("not-"):
            assert len(out) == 2
            assert out[1].wrappers == ("@media not (hover: hover)",)

    # R2 / C4-N-03 + C3-N6 + R4-LOW-7: arbitrary pseudo-element & leading combinator guards.
    for bad in (
        "group-[::before]:flex",
        "peer-[::after]:flex",
        "in-[::before]:flex",
        "has-[::before]:flex",
        "not-[::before]:flex",
        "not-[>p]:flex",
        "not-[+p]:flex",
        "not-[~p]:flex",
        "not-[>div]:flex",
        "group-[.a,>div]:flex",
        "peer-[.a,>div]:flex",
        "not-[.a,>div]:flex",
        "group-not-hover:flex",
        "group-not-hover/card:flex",
        "peer-not-hover:flex",
        "not-*:flex",
        "not-**:flex",
    ):
        parsed = parse_candidate(bad)
        out = (
            apply_variants(resolve_utility(parsed, theme), parsed.variants, reg) if parsed else None
        )
        assert out is None, f"Should reject {bad!r}, got {out}"

    p_in = parse_candidate("in-[>div]:flex")
    p_nin = parse_candidate("not-in-[>div]:flex")
    p_pnc = parse_candidate("peer-not-checked/draft:flex")
    p_hnc = parse_candidate("has-not-checked:flex")
    assert p_in is not None
    assert p_nin is not None
    assert p_pnc is not None
    assert p_hnc is not None
    assert apply_variants(resolve_utility(p_in, theme), p_in.variants, reg)[0].selector == (
        r":where( > div) .in-\[\>div\]\:flex"
    )
    assert apply_variants(resolve_utility(p_nin, theme), p_nin.variants, reg)[0].selector == (
        r".not-in-\[\>div\]\:flex:not(:where( > div) *)"
    )
    assert apply_variants(resolve_utility(p_pnc, theme), p_pnc.variants, reg)[0].selector == (
        r":is(:where(.peer\/draft):not(:checked) ~ .peer-not-checked\/draft\:flex)"
    )
    assert apply_variants(resolve_utility(p_hnc, theme), p_hnc.variants, reg)[0].selector == (
        r".has-not-checked\:flex:has(:not(:checked))"
    )


def test_supports_selector_range_math_and_registration_hygiene() -> None:
    from pywind.variants import _safe_replace_amp

    reg = VariantRegistry(Theme.defaults())
    for raw, exp_wrap in (
        ("supports-[selector(:has(>_img))]", ("@supports selector(:has(> img))",)),
        ("supports-[selector(:has(>img))]", ("@supports selector(:has(>img))",)),
        ("[@supports(selector(:has(>img)))]", ("@supports (selector(:has(>img)))",)),
        ("[@supports(selector(:has(>_img)))]", ("@supports (selector(:has(> img)))",)),
        ("[@media(width>=min(40rem,100%))]", ("@media (width>=min(40rem,100%))",)),
        ("[@media(width>=max(40rem,50%))]", ("@media (width>=max(40rem,50%))",)),
        ("[@media(width>=clamp(20rem,50vw,60rem))]", ("@media (width>=clamp(20rem,50vw,60rem))",)),
        (
            "[@media(width>=env(safe-area-inset-left))]",
            ("@media (width>=env(safe-area-inset-left))",),
        ),
    ):
        res = reg.resolve(raw)
        assert res is not None, raw
        assert res[0].wrappers == exp_wrap, f"{raw}: {res[0].wrappers}"

    for bad in (
        "[@supports(width>=10px)]",
        "[@supports(a>b)]",
        "supports-[selector(:has(<script>))]",
        "supports-[selector(:has(</style>))]",
        "supports-[selector(:has(>>a))]",
        "supports-[selector(:has(>a);color:red)]",
        "supports-[selector(:has(>_a\\b))]",
        "supports-[selector(unclosed(>a))",
    ):
        assert reg.resolve(bad) is None, f"Should reject {bad!r}"

    # R4-LOW-6: registration-time validation of directive.name and CSSRule.selector.
    with pytest.raises(CompileError, match="Invalid @custom-variant name"):
        reg.register_custom_variant(CustomVariantDirective("evil{body{}}", "&:hover", None))
    with pytest.raises(CompileError, match="Unsafe selector"):
        reg.register_custom_variant(
            CustomVariantDirective(
                "badsel",
                None,
                None,
                nodes=(CSSRule(selector="a</style>", children=(AtRule(name="slot"),)),),
            )
        )

    # R4-LOW-8: escaped quotes inside quoted attributes in _safe_replace_amp().
    assert _safe_replace_amp(r'[a="x\"&y"] &', ".X") == r'[a="x\"&y"] .X'


def test_iteration4_supports_has_in_group_attr_and_amp_fixes() -> None:
    from pywind.resolver import apply_variants, resolve_utility
    from pywind.utilities import parse_candidate
    from pywind.variants import _mask_supports_selector_ops, _safe_replace_amp

    theme = Theme.defaults()
    reg = VariantRegistry(theme)

    # V1: unescaped _ acts as space boundary before selector( in raw arbitrary @supports.
    for raw, exp_wrap in (
        ("supports-[not_selector(:has(>_img))]", ("@supports not selector(:has(> img))",)),
        ("supports-[not_selector(:has(>img))]", ("@supports not selector(:has(>img))",)),
        ("[@supports(not_selector(:has(>_img)))]", ("@supports (not selector(:has(> img)))",)),
        ("[@supports(not_selector(:has(>img)))]", ("@supports (not selector(:has(>img)))",)),
        (
            "supports-[selector(a>_b)_and_selector(c_>_d)]",
            ("@supports selector(a> b) and selector(c > d)",),
        ),
        (
            "supports-[selector(a>_b)_or_selector(c_>_d)]",
            ("@supports selector(a> b) or selector(c > d)",),
        ),
        (
            "[@supports(selector(:has(a>b))_and_selector(:is(c>d)))]",
            ("@supports (selector(:has(a>b)) and selector(:is(c>d)))",),
        ),
        (
            "[@supports(selector(:has(a>b))_or_selector(:is(c>d)))]",
            ("@supports (selector(:has(a>b)) or selector(:is(c>d)))",),
        ),
        (
            "supports-[selector(:has(a_>_b))_and_selector(:is(c_>_d))]",
            ("@supports selector(:has(a > b)) and selector(:is(c > d))",),
        ),
    ):
        res = reg.resolve(raw)
        assert res is not None, raw
        assert res[0].wrappers == exp_wrap, f"{raw}: {res[0].wrappers}"
    for bad in (
        "[@supports(selector(a>b)and(width>10px))]",
        "supports-[my\\_selector(a>b)]",
        "supports-[selector(a>b)</style>]",
        "supports-[selector(<script>)]",
        "supports-[selector(a<b>c)]",
    ):
        assert reg.resolve(bad) is None, bad
    assert _mask_supports_selector_ops("not_selector(:has(>img))") is None
    assert _mask_supports_selector_ops("not_selector(:has(>img))", underscores_as_spaces=True)

    # V2: has-[...] replaces & with * (no self-ref / empty :has()), and multi-branch leading comb.
    for bad in (
        "has-[&]:flex",
        "has-[_&_]:flex",
        "not-has-[&]:flex",
        "in-[.a,>p]:flex",
        "has-[.a,>p]:flex",
        "not-in-[.a,>p]:flex",
        "not-has-[.a,>p]:flex",
        "in-[>p,.a]:flex",
        "has-[>p,.a]:flex",
    ):
        p = parse_candidate(bad)
        assert p is not None, bad
        assert apply_variants(resolve_utility(p, theme), p.variants, reg) is None, bad

    for cand, exp_sel in (
        ("has-[.foo_&]:flex", r".has-\[\.foo_\&\]\:flex:has(.foo *)"),
        ("has-[.a_&_p]:flex", r".has-\[\.a_\&_p\]\:flex:has(.a * p)"),
        ("has-[.a,&>p]:flex", r".has-\[\.a\,\&\>p\]\:flex:has(.a,*>p)"),
        ("has-[&:is(&:hover)]:flex", r".has-\[\&\:is\(\&\:hover\)\]\:flex:has(:is(*:hover))"),
        ("has-[&:focus]:flex", r".has-\[\&\:focus\]\:flex:has(:focus)"),
        ("has-[&_p]:flex", r".has-\[\&_p\]\:flex:has(* p)"),
        ("has-[>div]:flex", r".has-\[\>div\]\:flex:has( > div)"),
        ("has-[>div_&]:flex", r".has-\[\>div_\&\]\:flex:has( > div *)"),
        ("in-[>div_&]:flex", r":where( > div :where(*)) .in-\[\>div_\&\]\:flex"),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"

    # V3: comma-separated group-[...] / peer-[...] with & wrap substituted cond in :is(...).
    for cand, exp_sel in (
        (
            "group-[&.a,&.b]:flex",
            r":is(:is(:where(.group).a,:where(.group).b) .group-\[\&\.a\,\&\.b\]\:flex)",
        ),
        (
            "peer-[&.a,&.b]:flex",
            r":is(:is(:where(.peer).a,:where(.peer).b) ~ .peer-\[\&\.a\,\&\.b\]\:flex)",
        ),
        (
            'group-[&[data-x="a,>b"],.c]:flex',
            r':is(:is(:where(.group)[data-x="a,>b"],.c) '
            r".group-\[\&\[data-x\=\"a\,\>b\"\]\,\.c\]\:flex)",
        ),
        (
            'peer-[&[data-x="a,>b"],.c]:flex',
            r':is(:is(:where(.peer)[data-x="a,>b"],.c) '
            r"~ .peer-\[\&\[data-x\=\"a\,\>b\"\]\,\.c\]\:flex)",
        ),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"

    # V4: quoted > allowed in data-[...] / aria-[...] / group-data-[...] / peer-data-[...].
    for cand, exp_sel in (
        ('data-[x="a,>b"]:flex', r'.data-\[x\=\"a\,\>b\"\]\:flex[data-x="a,>b"]'),
        ("data-[x='a,>b']:flex", r".data-\[x\=\'a\,\>b\'\]\:flex[data-x='a,>b']"),
        ('aria-[label="a,>b"]:flex', r'.aria-\[label\=\"a\,\>b\"\]\:flex[aria-label="a,>b"]'),
        (
            'group-data-[x="a,>b"]:flex',
            r':is(:where(.group)[data-x="a,>b"] .group-data-\[x\=\"a\,\>b\"\]\:flex)',
        ),
        (
            'peer-data-[x="a,>b"]:flex',
            r':is(:where(.peer)[data-x="a,>b"] ~ .peer-data-\[x\=\"a\,\>b\"\]\:flex)',
        ),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"
    for bad in (
        "data-[x=a>b]",
        'data-[x="a"</style>]',
        'data-[x="a,</style>b"]',
        'data-[x="<script>"]',
        'aria-[label="a">b]',
        'data-[x="unclosed>]',
    ):
        assert reg.resolve(bad) is None, bad
    assert reg.resolve(r'data-[x="a\_>b"]') is not None

    # V5: reject wrapper-bearing / nested compound group-not-* and peer-not-*.
    for bad in (
        "group-not-dark",
        "peer-not-dark",
        "group-not-group-hover",
        "group-not-in-hover",
        "peer-not-in-hover",
        "group-not-supports-[display:grid]",
    ):
        assert reg.resolve(bad) is None, bad
    assert reg.resolve("group-not-checked") is not None
    assert reg.resolve("peer-not-checked/draft") is not None

    # C5-L4: consecutive backslash counting in _safe_replace_amp().
    assert _safe_replace_amp(r"\\&", ".X") == r"\\.X"
    assert _safe_replace_amp(r"\&", ".X") == r"\&"
    assert _safe_replace_amp(r"\\\&", ".X") == r"\\\&"
    assert _safe_replace_amp(r"\"&", ".X") == r"\".X"
    assert _safe_replace_amp(r'[a="x\\"&y"]', ".X") == r'[a="x\\".Xy"]'
    assert _safe_replace_amp(r"[a='x\'&y']&", ".X") == r"[a='x\'&y'].X"
    assert _safe_replace_amp(r"[a='x\\'&y]&", ".X") == r"[a='x\\'.Xy].X"
    assert _safe_replace_amp(r"a\\", ".X") == r"a\\"
    # Shorthand multi-branch custom variant emits separate transforms for each branch.
    cv_reg = VariantRegistry(theme)
    cv_reg._custom["multi_amp"] = (
        90,
        CustomVariantDirective("multi_amp", "&.a,&.b", None),
        (),
    )
    res_ma = cv_reg.resolve("group-multi_amp")
    assert res_ma is not None
    assert [t.selector_template for t in res_ma] == [
        ":is(:where(.group).a &)",
        ":is(:where(.group).b &)",
    ]


def test_iteration5_has_symmetric_branches_and_strict_commas() -> None:
    from pywind.resolver import apply_variants, resolve_utility
    from pywind.utilities import parse_candidate
    from pywind.variants import _split_top_level_commas, _split_top_level_commas_strict

    theme = Theme.defaults()
    reg = VariantRegistry(theme)

    # X2 (Y4 locked): uniform TW4 * semantics across all has-[...], has-cv_*, and in-cv_* branches.
    for cand, exp_sel in (
        ("has-[&>img,&>svg]:flex", r".has-\[\&\>img\,\&\>svg\]\:flex:has(*>img,*>svg)"),
        ("has-[&>p,&>span]:flex", r".has-\[\&\>p\,\&\>span\]\:flex:has(*>p,*>span)"),
        ("has-[&+p,&+span]:flex", r".has-\[\&\+p\,\&\+span\]\:flex:has(*+p,*+span)"),
        ("has-[&~p,&~span]:flex", r".has-\[\&\~p\,\&\~span\]\:flex:has(*~p,*~span)"),
        ("has-[&_>_p]:flex", r".has-\[\&_\>_p\]\:flex:has(* > p)"),
        ("has-[.a,&>p]:flex", r".has-\[\.a\,\&\>p\]\:flex:has(.a,*>p)"),
        ("has-[&.a,&.b]:flex", r".has-\[\&\.a\,\&\.b\]\:flex:has(.a,.b)"),
        (
            "has-[&:focus,&:hover]:flex",
            r".has-\[\&\:focus\,\&\:hover\]\:flex:has(:focus,:hover)",
        ),
        (
            'has-[&[data-x="a,b"],&>p]:flex',
            r'.has-\[\&\[data-x\=\"a\,b\"\]\,\&\>p\]\:flex:has([data-x="a,b"],*>p)',
        ),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"

    # X2 + X3: reject empty comma-separated branches and bare & branches across compound variants.
    for bad in (
        "has-[&]:flex",
        "has-[_&_]:flex",
        "not-has-[&]:flex",
        "has-[.a,&]:flex",
        "has-[&>p,]:flex",
        "has-[,&>p]:flex",
        "has-[.a,]:flex",
        "in-[.a,]:flex",
        "group-[&.a,]:flex",
        "peer-[&.a,]:flex",
        "not-group-[&.a,]:flex",
        "not-peer-[&.a,]:flex",
        "group-[,&.a]:flex",
        "group-[&.a,,&.b]:flex",
        "group-[.a,]:flex",
    ):
        p = parse_candidate(bad)
        assert p is not None, bad
        assert apply_variants(resolve_utility(p, theme), p.variants, reg) is None, bad

    # Quote-aware comma splitting stays intact for commas inside quotes & escaped quotes.
    p_ok = parse_candidate('data-[x="a,"]:flex')
    assert p_ok is not None
    out_ok = apply_variants(resolve_utility(p_ok, theme), p_ok.variants, reg)
    assert out_ok is not None
    assert out_ok[0].selector == r'.data-\[x\=\"a\,\"\]\:flex[data-x="a,"]'

    assert _split_top_level_commas(r'[data-x="a\",b"],.c') == [r'[data-x="a\",b"]', ".c"]
    assert _split_top_level_commas(r'[data-x="a\\"],.c') == [r'[data-x="a\\"]', ".c"]
    assert _split_top_level_commas(r"a\,b,c") == [r"a\,b", "c"]
    assert _split_top_level_commas(r"a\\,b") == [r"a\\", "b"]
    assert _split_top_level_commas_strict(r'[data-x="a\",b"],.c') == [r'[data-x="a\",b"]', ".c"]
    assert _split_top_level_commas_strict(r"a\,b,c") == [r"a\,b", "c"]
    assert _split_top_level_commas_strict("a,") is None
    assert _split_top_level_commas_strict(",a") is None
    assert _split_top_level_commas_strict("a,,b") is None
    assert _split_top_level_commas_strict("[a") is None


def test_iteration6_variants_y1_y2_y3_y4_y6() -> None:
    from pywind.resolver import apply_variants, resolve_utility
    from pywind.utilities import parse_candidate
    from pywind.variants import (
        _has_trailing_combinator,
        _split_top_level_commas_strict,
    )

    theme = Theme.defaults()

    # Y1.1: shorthand and block @custom-variant strict comma splitting and transform cap (64).
    cv65_sel = ", ".join(f"&.b{i}" for i in range(65))
    cv4096_sel = ", ".join(f"&.b{i}" for i in range(4096))
    for bad_name, bad_sel, match in (
        ("cv65", cv65_sel, "expansion limit"),
        ("cv4096", cv4096_sel, "expansion limit"),
        ("tcs1", "&.a,", "empty selector"),
        ("tcs2", "&.a, , &.b", "empty selector"),
    ):
        r_bad = VariantRegistry(theme)
        r_bad._custom[bad_name] = (90, CustomVariantDirective(bad_name, bad_sel, None), ())
        with pytest.raises(CompileError, match=match):
            r_bad.resolve(bad_name)

    ss_ok_cv = parse_css("@custom-variant okdark (&:where(.dark, .dark *));")
    reg_ok_cv = VariantRegistry.from_stylesheet(ss_ok_cv, theme)
    assert reg_ok_cv.resolve("okdark") is not None

    ss_blk_trail = parse_css("@custom-variant tcb { &.a, { @slot; } }")
    with pytest.raises(CompileError, match="Unsafe selector"):
        VariantRegistry.from_stylesheet(ss_blk_trail, theme)

    ss_blk_65 = parse_css(f"@custom-variant cvb65 {{ {cv65_sel} {{ @slot; }} }}")
    reg_blk_65 = VariantRegistry.from_stylesheet(ss_blk_65, theme)
    with pytest.raises(CompileError, match="expansion limit"):
        reg_blk_65.resolve("cvb65")

    cv33_sel = ", ".join(f"&.c{i}" for i in range(33))
    ss_blk_loop = parse_css(
        f"@custom-variant cv33 ({cv33_sel}); "
        "@custom-variant cvloop { @variant cv33 { &.x, &.y { @slot; } } }"
    )
    reg_blk_loop = VariantRegistry.from_stylesheet(ss_blk_loop, theme)
    with pytest.raises(CompileError, match="expansion limit"):
        reg_blk_loop.resolve("cvloop")

    # Y2: strict commas and per-branch checks in not-[...].
    reg = VariantRegistry(theme)
    for bad in (
        "not-[&.a,]:flex",
        "not-[&.a,>p]:flex",
        "not-[,]:flex",
        "not-[.a,]:flex",
        "not-[.a,,]:flex",
        'group-not-[&[data-x="a,"],]:flex',
        'peer-not-[&[data-x="a,"],]:flex',
        "not-[&]:flex",
        "not-[&>p]:flex",
        "not-[.a,&>p]:flex",
        "not-[>p]:flex",
        "not-[.a,.b_&]:flex",
        "not-[&_p]:flex",
        "not-[&.a,.b_&]:flex",
    ):
        p = parse_candidate(bad)
        assert p is not None, bad
        assert apply_variants(resolve_utility(p, theme), p.variants, reg) is None, bad

    for cand, exp_sel in (
        ("not-[.a,.b]:flex", r".not-\[\.a\,\.b\]\:flex:not(:is(.a,.b))"),
        ('not-[[data-x="&"]]:flex', r'.not-\[\[data-x\=\"\&\"\]\]\:flex:not(:is([data-x="&"]))'),
        ('not-[&[data-x="&"]]:flex', r'.not-\[\&\[data-x\=\"\&\"\]\]\:flex:not([data-x="&"])'),
        (
            'not-[&[data-x="a&b"]]:flex',
            r'.not-\[\&\[data-x\=\"a\&b\"\]\]\:flex:not([data-x="a&b"])',
        ),
        (
            'not-[&[data-x="a,b"],&.c]:flex',
            r'.not-\[\&\[data-x\=\"a\,b\"\]\,\&\.c\]\:flex:not([data-x="a,b"],.c)',
        ),
        (
            'not-[&.a,[data-x="&"]]:flex',
            r'.not-\[\&\.a\,\[data-x\=\"\&\"\]\]\:flex:not(.a,[data-x="&"])',
        ),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"

    # Y3: zero-sentinel unquoted & detection across arbitrary, group, peer, in, has.
    assert validate_arbitrary_variant('[[data-x="&"]]') is None
    for cand, exp_sel in (
        (
            'group-[[data-x="&"]]:flex',
            r':is(:where(.group):is([data-x="&"]) .group-\[\[data-x\=\"\&\"\]\]\:flex)',
        ),
        (
            'group-[[data-x="&"],.b]:flex',
            r':is(:where(.group):is([data-x="&"],.b) .group-\[\[data-x\=\"\&\"\]\,\.b\]\:flex)',
        ),
        (
            'peer-[[data-x="&"]]:flex',
            r':is(:where(.peer):is([data-x="&"]) ~ .peer-\[\[data-x\=\"\&\"\]\]\:flex)',
        ),
        (
            'peer-[[data-x="&"],.b]:flex',
            r':is(:where(.peer):is([data-x="&"],.b) ~ .peer-\[\[data-x\=\"\&\"\]\,\.b\]\:flex)',
        ),
        (
            'not-group-[[data-x="&"]]:flex',
            r'.not-group-\[\[data-x\=\"\&\"\]\]\:flex:not(:is(:where(.group):is([data-x="&"]) *))',
        ),
        (
            'not-peer-[[data-x="&"]]:flex',
            r".not-peer-\[\[data-x\=\"\&\"\]\]\:flex"
            r':not(:is(:where(.peer):is([data-x="&"]) ~ *))',
        ),
        (
            'group-[[data-x="a&b"]]:flex',
            r':is(:where(.group):is([data-x="a&b"]) .group-\[\[data-x\=\"a\&b\"\]\]\:flex)',
        ),
        (
            'group-[[data-x="a&b"],&[data-y="c"]]:flex',
            r':is(:is([data-x="a&b"],:where(.group)[data-y="c"]) '
            r".group-\[\[data-x\=\"a\&b\"\]\,\&\[data-y\=\"c\"\]\]\:flex)",
        ),
        (
            'group-[&[data-x="&"]]:flex',
            r':is(:where(.group)[data-x="&"] .group-\[\&\[data-x\=\"\&\"\]\]\:flex)',
        ),
        (
            'in-[[data-x="&"]]:flex',
            r':where(:is([data-x="&"])) .in-\[\[data-x\=\"\&\"\]\]\:flex',
        ),
        (
            'has-[[data-x="&"]]:flex',
            r'.has-\[\[data-x\=\"\&\"\]\]\:flex:has(:is([data-x="&"]))',
        ),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"

    # Y4 (Model A) + custom variants under has-*/in-*/group-*.
    cv_ss = parse_css(
        """
        @custom-variant cv_desc (& p);
        @custom-variant cv_child (& > p);
        @custom-variant cv_multi (& > p, & > span);
        @custom-variant cv_bare (&);
        @custom-variant cv_space (& );
        @custom-variant cv_trail (& >);
        @custom-variant cv_qamp ([data-x="&"]);
        @custom-variant cv_mid (.a & p);
        """
    )
    cv_reg = VariantRegistry.from_stylesheet(cv_ss, theme)
    for cand, exp_sel in (
        ("has-[&_.a]:flex", r".has-\[\&_\.a\]\:flex:has(* .a)"),
        ("has-[&__p]:flex", r".has-\[\&__p\]\:flex:has(*  p)"),
        ("has-[&>p,&_p]:flex", r".has-\[\&\>p\,\&_p\]\:flex:has(*>p,* p)"),
        (
            "has-[&:is(&:hover,&:focus)]:flex",
            r".has-\[\&\:is\(\&\:hover\,\&\:focus\)\]\:flex:has(:is(*:hover,*:focus))",
        ),
        ('has-[&[data-x="&"]]:flex', r'.has-\[\&\[data-x\=\"\&\"\]\]\:flex:has([data-x="&"])'),
        ("has-[&p]:flex", r".has-\[\&p\]\:flex:has(p)"),
        ("has-cv_desc:flex", r".has-cv_desc\:flex:has(* p)"),
        ("has-cv_child:flex", r".has-cv_child\:flex:has(* > p)"),
        ("has-cv_qamp:flex", r'.has-cv_qamp\:flex:has([data-x="&"])'),
        ("has-cv_mid:flex", r".has-cv_mid\:flex:has(.a * p)"),
        ("in-cv_desc:flex", r":where(* p) .in-cv_desc\:flex"),
        ("in-cv_child:flex", r":where(* > p) .in-cv_child\:flex"),
        ("group-cv_qamp:flex", r':is(:where(.group):is([data-x="&"]) .group-cv_qamp\:flex)'),
        ('has-[&[data-x=">"]]:flex', r'.has-\[\&\[data-x\=\"\>\"\]\]\:flex:has([data-x=">"])'),
        ('has-[&[data-x="+"]]:flex', r'.has-\[\&\[data-x\=\"\+\"\]\]\:flex:has([data-x="+"])'),
        ('has-[&[data-x="~"]]:flex', r'.has-\[\&\[data-x\=\"\~\"\]\]\:flex:has([data-x="~"])'),
        ('has-[&[data-x="a>"]]:flex', r'.has-\[\&\[data-x\=\"a\>\"\]\]\:flex:has([data-x="a>"])'),
        ("has-[&>p_]:flex", r".has-\[\&\>p_\]\:flex:has(*>p)"),
    ):
        p = parse_candidate(cand)
        assert p is not None, cand
        out = apply_variants(resolve_utility(p, theme), p.variants, cv_reg)
        assert out is not None, cand
        assert out[0].selector == exp_sel, f"{cand}: {out[0].selector!r}"

    has_multi = cv_reg.resolve("has-cv_multi")
    assert has_multi is not None
    assert [t.selector_template for t in has_multi] == ["&:has(* > p)", "&:has(* > span)"]
    in_multi = cv_reg.resolve("in-cv_multi")
    assert in_multi is not None
    assert [t.selector_template for t in in_multi] == [":where(* > p) &", ":where(* > span) &"]

    for bad in (
        "has-[&&]:flex",
        "has-[&_&]:flex",
        "has-[&>]:flex",
        "has-[&_>_]:flex",
        "has-[&_]:flex",
        "has-[&]:flex",
        "has-[_&_]:flex",
        "has-[&>p,&]:flex",
        "has-[&>p,&>]:flex",
        "has-[&+]:flex",
        "has-[&~]:flex",
        "has-[>]:flex",
        "has-[>p&]:flex",
        "has-[>p&>]:flex",
        "has-[&>p+]:flex",
        "has-[div&]:flex",
        "has-[&>p&]:flex",
        "has-[&:is(&p)]:flex",
        "has-[.a,.b>]:flex",
        "in-[&>]:flex",
        "in-[>]:flex",
        "in-[&>p,&>]:flex",
        "in-[&_>_]:flex",
        "has-cv_bare:flex",
        "has-cv_space:flex",
        "has-cv_trail:flex",
    ):
        p = parse_candidate(bad)
        assert p is not None, bad
        assert apply_variants(resolve_utility(p, theme), p.variants, cv_reg) is None, bad

    # Y6.3: reject unmatched/mismatched closing delimiters in strict comma splitter.
    for bad_split in ("a]b,c", "a)b,c", "[a),b]", "(a],b)", "a]b", "a)b"):
        assert _split_top_level_commas_strict(bad_split) is None, bad_split
    assert _split_top_level_commas_strict(r'[data-x="a)"],b') == [r'[data-x="a)"]', "b"]
    assert _split_top_level_commas_strict(r"a\),b") == [r"a\)", "b"]

    # Y6.4: trailing combinator helper parity for escaped vs unescaped combinators.
    assert _has_trailing_combinator(r"a\>") is False
    assert _has_trailing_combinator(r"a\\>") is True
    assert _has_trailing_combinator(r"a > ") is True
    assert _has_trailing_combinator(r"a") is False


def test_m8a_trailing_combinators_and_in_branch_rewriting() -> None:
    from pywind.css_parser import parse_css
    from pywind.theme import Theme
    from pywind.variants import VariantRegistry

    css = "@custom-variant bad-trail (.a >);\n@custom-variant bad-group (.a +);\n"
    reg = VariantRegistry.from_stylesheet(parse_css(css), Theme.defaults())

    for bad in (
        "not-[&.a>]:flex",
        "not-[.a>]:flex",
        "not-[.a+]:flex",
        "not-[.a~]:flex",
        "not-[&.a,.b>]:flex",
        "not-bad-trail:flex",
        "group-[.a>]:flex",
        "group-[&.a>]:flex",
        "group-bad-group:flex",
        "peer-[.a>]:flex",
        "peer-[&.a~]:flex",
        "in-[&:is(&p)]:flex",
        "in-[&]:flex",
    ):
        assert reg.resolve(bad.rsplit(":", 1)[0]) is None, bad

    quoted = reg.resolve('group-[&[data-x="a>"],.c]')
    assert quoted is not None

    in_p = reg.resolve("in-[&p]")
    assert in_p is not None
    assert in_p[0].selector_template == ":where(p) &"
    in_cls = reg.resolve("in-[&.a]")
    assert in_cls is not None
    assert in_cls[0].selector_template == ":where(.a) &"


def test_m8a_iter2_in_leading_combinator_invalid_amp() -> None:
    from pywind.theme import Theme
    from pywind.variants import VariantRegistry

    reg = VariantRegistry(Theme.defaults())
    for bad in (
        "in-[>&]:flex",
        "in-[>+]:flex",
        "in-[>~]:flex",
        "in-[>div&]:flex",
        "in-[>&p]:flex",
        "in-[+&]:flex",
        "in-[~&]:flex",
    ):
        assert reg.resolve(bad.rsplit(":", 1)[0]) is None, bad

    good_desc = reg.resolve("in-[>div_&]")
    assert good_desc is not None
    assert good_desc[0].selector_template == ":where( > div :where(*)) &"

    good_quoted = reg.resolve('in-[&[data-x="&"]]')
    assert good_quoted is not None
    assert '[data-x="&"]' in good_quoted[0].selector_template
