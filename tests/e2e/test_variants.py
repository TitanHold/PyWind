"""Opaque-box E2E tests for the Tailwind v4.3.5 variant engine (Feature #13)."""

from __future__ import annotations

import css_inspect
import pytest

# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (16 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_hover_focus_focus_visible_active_states() -> None:
    import pywind

    classes = (
        "hover:bg-sky-700 focus:outline-2 focus-visible:outline-2 active:bg-sky-800 "
        "disabled:opacity-50 enabled:opacity-100 checked:bg-blue-500 focus-within:ring-2"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    hover = css_inspect.find_rules(
        css,
        selector_contains="hover\\:bg-sky-700",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    assert hover
    assert ":hover" in hover[0][1].header
    focus = css_inspect.find_rules(css, selector_contains="focus\\:outline-2", layer="utilities")
    assert focus
    assert focus[0][1].header.endswith(":focus")
    assert ":focus-visible" not in focus[0][1].header
    fv = css_inspect.find_rules(
        css, selector_contains="focus-visible\\:outline-2", layer="utilities"
    )
    assert fv
    assert fv[0][1].header.endswith(":focus-visible")
    for needle in (":active", ":disabled", ":enabled", ":checked", ":focus-within"):
        assert css_inspect.find_rules(css, selector_contains=needle, layer="utilities"), needle


@pytest.mark.tier1
def test_dark_default_and_custom_variant_override() -> None:
    import pywind

    default_css = str(pywind.compile(classes="dark:bg-slate-900", preflight=False))
    default_dark = css_inspect.find_rules(
        default_css,
        selector_contains="dark\\:bg-slate-900",
        layer="utilities",
        wrapper_contains="prefers-color-scheme: dark",
    )
    assert default_dark

    custom_css = str(
        pywind.compile(
            css='@import "pywind"; @custom-variant dark (&:where(.dark, .dark *));',
            classes="dark:bg-slate-900",
            preflight=False,
        )
    )
    custom_dark = css_inspect.find_rules(
        custom_css, selector_contains="dark\\:bg-slate-900", layer="utilities"
    )
    assert custom_dark
    assert not any("prefers-color-scheme" in w for w in custom_dark[0][0])
    assert ":where(.dark, .dark *)" in custom_dark[0][1].header


@pytest.mark.tier1
def test_responsive_breakpoints_sm_to_2xl_range_syntax() -> None:
    import pywind

    res = pywind.compile(classes="sm:flex md:flex lg:flex xl:flex 2xl:flex", preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    for bp, width in (
        ("sm", "40rem"),
        ("md", "48rem"),
        ("lg", "64rem"),
        ("xl", "80rem"),
        ("2xl", "96rem"),
    ):
        sel = css_inspect.escape_class_selector(f"{bp}:flex")
        matches = css_inspect.find_rules(
            css, selector_exact=sel, layer="utilities", wrapper_contains=f"width >= {width}"
        )
        assert matches, f"Missing {bp}:flex under @media (width >= {width})"


@pytest.mark.tier1
def test_max_and_arbitrary_min_max_breakpoints() -> None:
    import pywind

    res = pywind.compile(
        classes="max-md:hidden max-lg:flex min-[600px]:flex max-[600px]:block",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_all_blocks_matching(css, "width < 48rem", layer="utilities")
    assert css_inspect.find_all_blocks_matching(css, "width < 64rem", layer="utilities")
    assert css_inspect.find_all_blocks_matching(css, "width >= 600px", layer="utilities")
    assert css_inspect.find_all_blocks_matching(css, "width < 600px", layer="utilities")


@pytest.mark.tier1
def test_group_and_peer_anon_and_named() -> None:
    import pywind

    classes = (
        "group-hover:opacity-100 group-hover/card:opacity-100 group-data-open:flex "
        "group-aria-expanded:block group-has-[:checked]:bg-blue-50 group-[.is-active]:block "
        "group-[.is-active]/nav:block peer-checked:block peer-checked/draft:block "
        "peer-focus:ring-2 peer-data-[state=open]:block peer-[.is-error]:text-red-500"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    gh = css_inspect.find_rules(
        css,
        selector_contains=":where(.group):hover",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    assert gh
    assert css_inspect.find_rules(
        css, selector_contains=r":where(.group\/card):hover", layer="utilities"
    )
    assert css_inspect.find_rules(
        css, selector_contains=":where(.peer):checked ~", layer="utilities"
    )
    assert css_inspect.find_rules(
        css, selector_contains=r":where(.peer\/draft):checked ~", layer="utilities"
    )


@pytest.mark.tier1
def test_data_aria_has_variants() -> None:
    import pywind

    classes = (
        "data-open:block data-[open]:block data-[size=large]:p-8 aria-expanded:rotate-180 "
        "aria-checked:bg-sky-500 aria-[sort=ascending]:font-bold has-[:checked]:bg-blue-50 "
        "has-checked:bg-blue-50 has-[>img]:p-0"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_rules(css, selector_contains="[data-open]", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains='[data-size="large"]', layer="utilities")
    assert css_inspect.find_rules(
        css, selector_contains='[aria-expanded="true"]', layer="utilities"
    )
    assert css_inspect.find_rules(
        css, selector_contains='[aria-sort="ascending"]', layer="utilities"
    )
    assert css_inspect.find_rules(css, selector_contains=":has(", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains=":checked", layer="utilities")


@pytest.mark.tier1
def test_not_variants_including_not_hover_dual_rule() -> None:
    import pywind

    res = pywind.compile(
        classes="not-hover:opacity-50 not-supports-[display:grid]:block not-has-[:checked]:hidden",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    not_hover_pseudo = css_inspect.find_rules(
        css, selector_contains=r".not-hover\:opacity-50:not(:hover)", layer="utilities"
    )
    not_hover_media = css_inspect.find_rules(
        css,
        selector_exact=r".not-hover\:opacity-50",
        layer="utilities",
        wrapper_contains="@media not (hover: hover)",
    )
    assert not_hover_pseudo
    assert not_hover_media
    assert css_inspect.find_all_blocks_matching(
        css, "@supports not (display:grid)", layer="utilities"
    )
    assert css_inspect.find_rules(css, selector_contains=":not(:has(", layer="utilities")


@pytest.mark.tier1
def test_in_and_nth_variants() -> None:
    import pywind

    classes = (
        "in-[.card]:p-2 in-data-open:block in-hover:underline nth-2:bg-gray-100 "
        "nth-[2n+1]:bg-gray-100 nth-last-2:mb-0 nth-of-type-2:mt-2 nth-last-of-type-2:mb-2"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_rules(css, selector_contains=":where(:is(.card))", layer="utilities")
    assert css_inspect.find_rules(
        css,
        selector_contains="in-hover",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    for pseudo in (
        ":nth-child(2)",
        ":nth-child(2n+1)",
        ":nth-last-child(2)",
        ":nth-of-type(2)",
        ":nth-last-of-type(2)",
    ):
        assert css_inspect.find_rules(css, selector_contains=pseudo, layer="utilities"), pseudo


@pytest.mark.tier1
def test_supports_brackets_and_bare() -> None:
    import pywind

    res = pywind.compile(
        classes=(
            "supports-[display:grid]:grid supports-grid:grid supports-[backdrop-filter]:bg-white/50"
        ),
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_all_blocks_matching(css, "@supports (display:grid)", layer="utilities")
    assert css_inspect.find_all_blocks_matching(
        css, "@supports (grid:var(--tw))", layer="utilities"
    )
    assert css_inspect.find_all_blocks_matching(
        css, "@supports (backdrop-filter:var(--tw))", layer="utilities"
    )


@pytest.mark.tier1
def test_container_query_variants() -> None:
    import pywind

    classes = (
        "@sm:flex @7xl:flex @sm/card:flex @max-md:hidden @max-md/card:hidden "
        "@min-[400px]:grid @max-[600px]:block @[400px]:flex"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    for query in (
        "@container (width >= 24rem)",
        "@container (width >= 80rem)",
        "@container card (width >= 24rem)",
        "@container (width < 28rem)",
        "@container card (width < 28rem)",
        "@container (width >= 400px)",
        "@container (width < 600px)",
    ):
        assert css_inspect.find_all_blocks_matching(css, query, layer="utilities"), query


@pytest.mark.tier1
def test_marker_4_rules_and_selection_2_rules() -> None:
    import pywind

    res = pywind.compile(classes="marker:text-sky-400 selection:bg-pink-500", preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    marker_rules = css_inspect.find_rules(
        css, selector_contains=r"marker\:text-sky-400", layer="utilities"
    )
    assert len(marker_rules) == 4
    marker_headers = " ".join(r.header for _, r in marker_rules)
    assert "::marker" in marker_headers
    assert "::-webkit-details-marker" in marker_headers

    sel_rules = css_inspect.find_rules(
        css, selector_contains=r"selection\:bg-pink-500", layer="utilities"
    )
    assert len(sel_rules) == 2
    assert all("::selection" in r.header for _, r in sel_rules)


@pytest.mark.tier1
def test_pseudo_elements_before_after_placeholder_file_backdrop_details() -> None:
    import pywind

    classes = (
        "before:content-[''] after:block first-letter:text-7xl first-line:uppercase "
        "file:mr-4 placeholder:text-gray-400 backdrop:bg-black/50 details-content:p-4"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    before = css_inspect.find_rules(css, selector_contains="::before", layer="utilities")
    assert before
    assert css_inspect.rule_has_decl(before[0][1], "content", value_contains="--tw-content")
    for pseudo in (
        "::after",
        "::first-letter",
        "::first-line",
        "::file-selector-button",
        "::placeholder",
        "::backdrop",
        "::details-content",
    ):
        assert css_inspect.find_rules(css, selector_contains=pseudo, layer="utilities"), pseudo


@pytest.mark.tier1
def test_environment_and_media_variants() -> None:
    import pywind

    classes = (
        "starting:opacity-0 print:hidden forced-colors:border inverted-colors:invert "
        "pointer-none:hidden pointer-coarse:p-4 pointer-fine:p-2 any-pointer-coarse:p-4 "
        "noscript:block motion-safe:animate-spin motion-reduce:animate-none "
        "contrast-more:border-black contrast-less:border-gray-300 portrait:hidden landscape:flex"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    for needle in (
        "@starting-style",
        "@media print",
        "forced-colors:active",
        "inverted-colors:inverted",
        "pointer:coarse",
        "any-pointer:coarse",
        "scripting:none",
        "prefers-reduced-motion:no-preference",
        "prefers-contrast:more",
        "orientation:portrait",
    ):
        assert css_inspect.find_all_blocks_matching(css, needle, layer="utilities"), needle


@pytest.mark.tier1
def test_rtl_ltr_open_inert_child_variants() -> None:
    import pywind

    classes = (
        "ltr:text-left rtl:text-right open:bg-white inert:opacity-50 "
        "*:p-2 **:text-sm first:pt-0 last:pb-0 odd:bg-white even:bg-gray-50"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_rules(css, selector_contains=":dir(ltr)", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains=":dir(rtl)", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains=":popover-open", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains="[inert]", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains=r":is(.\*\:p-2 > *)", layer="utilities")
    assert css_inspect.find_rules(
        css, selector_contains=r":is(.\*\*\:text-sm *)", layer="utilities"
    )


@pytest.mark.tier1
def test_arbitrary_variants() -> None:
    import pywind

    classes = "[&_p]:mt-4 [&>*]:p-2 [@supports(display:grid)]:grid [@media(min-width:900px)]:flex"
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    arb_p = css_inspect.find_rules(css, selector_contains=r"\[\&_p\]\:mt-4", layer="utilities")
    assert arb_p
    assert any(" p" in r.header for _, r in arb_p)
    assert css_inspect.find_rules(
        css,
        selector_exact=css_inspect.escape_class_selector("[&>*]:p-2") + ">*",
        layer="utilities",
    )
    assert css_inspect.find_all_blocks_matching(css, "@supports (display:grid)", layer="utilities")
    assert css_inspect.find_all_blocks_matching(css, "@media (min-width:900px)", layer="utilities")


@pytest.mark.tier1
def test_custom_variants_shorthand_slot_and_composed() -> None:
    import pywind

    css_input = """
    @import "pywind";
    @custom-variant hocus (&:hover, &:focus);
    @custom-variant any-hover { @media (any-hover: hover) { &:hover { @slot; } } }
    @custom-variant hover-focus { @variant hover { @variant focus { @slot; } } }
    """
    res = pywind.compile(
        css=css_input,
        classes="hocus:underline any-hover:opacity-80 hover-focus:ring-2",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    hocus = css_inspect.find_rules(css, selector_contains=r"hocus\:underline", layer="utilities")
    assert hocus
    assert any(":hover" in r.header for _, r in hocus)
    assert any(":focus" in r.header for _, r in hocus)
    assert css_inspect.find_rules(
        css,
        selector_contains=r"any-hover\:opacity-80",
        layer="utilities",
        wrapper_contains="any-hover:hover",
    )
    hf = css_inspect.find_rules(css, selector_contains=r"hover-focus\:ring-2", layer="utilities")
    assert hf
    assert ":hover" in hf[0][1].header
    assert ":focus" in hf[0][1].header


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (12 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_left_to_right_stacking_before_hover_vs_hover_before() -> None:
    import pywind

    res = pywind.compile(
        classes="before:hover:content-none hover:before:content-none",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    bh = css_inspect.find_rules(
        css,
        selector_contains=r"before\:hover\:content-none",
        layer="utilities",
        include_nested=False,
    )
    hb = css_inspect.find_rules(
        css,
        selector_contains=r"hover\:before\:content-none",
        layer="utilities",
        wrapper_contains="@media (hover: hover)",
    )
    assert bh
    assert bh[0][1].header.endswith("::before")

    def _has_hover_content_none(block: css_inspect.CSSBlock) -> bool:
        if ":hover" in block.header and css_inspect.rule_has_decl(
            block, "content", value_exact="none", include_nested_supports=True
        ):
            return True
        return any(_has_hover_content_none(child) for child in block.children)

    assert _has_hover_content_none(bh[0][1]) or any(
        ":hover" in r.header and css_inspect.rule_has_decl(r, "content", value_exact="none")
        for _, r in css_inspect.find_rules(
            css,
            selector_contains=r"before\:hover\:content-none",
            layer="utilities",
            wrapper_contains="@media (hover: hover)",
        )
    )
    assert hb
    assert ":hover::before" in hb[0][1].header
    assert bh[0][1].header != hb[0][1].header


@pytest.mark.tier2
def test_left_to_right_star_hover_vs_hover_star() -> None:
    import pywind

    res = pywind.compile(
        classes="*:hover:text-red-500 hover:*:text-red-500",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_rules(
        css, selector_contains=r":is(.\*\:hover\:text-red-500 > *):hover", layer="utilities"
    )
    assert css_inspect.find_rules(
        css, selector_contains=r":is(.hover\:\*\:text-red-500:hover > *)", layer="utilities"
    )


@pytest.mark.tier2
def test_stacking_sm_and_md_and_dark_hover() -> None:
    import pywind

    res = pywind.compile(
        classes="sm:md:p-4 dark:sm:hover:bg-red-500 md:max-xl:flex",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    sm_md = css_inspect.find_rules(css, selector_contains=r"sm\:md\:p-4", layer="utilities")
    assert sm_md
    sm_md_wrap = " ".join(sm_md[0][0])
    assert "40rem" in sm_md_wrap
    assert "48rem" in sm_md_wrap

    dsh = css_inspect.find_rules(
        css, selector_contains=r"dark\:sm\:hover\:bg-red-500", layer="utilities"
    )
    assert dsh
    dsh_wrap = " ".join(dsh[0][0])
    assert "prefers-color-scheme" in dsh_wrap
    assert "40rem" in dsh_wrap
    assert "hover:hover" in css_inspect.normalize_at_header(dsh_wrap)


@pytest.mark.tier2
def test_supports_parens_rejected() -> None:
    import pywind

    res = pywind.compile(classes="supports-(display:grid):grid flex", preflight=False)
    assert "supports-(display:grid):grid" in res.unknown_candidates
    assert css_inspect.find_rules(str(res), selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_bracket_and_paren_aware_variant_splitting() -> None:
    import pywind

    classes = (
        "data-[open]:bg-teal-700 has-[:checked]:flex supports-[display:grid]:grid "
        "[@media(min-width:900px)]:flex hover:bg-[url('https://example.com/a:b.png')]"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert "https://example.com/a:b.png" in css


@pytest.mark.tier2
def test_duplicate_media_blocks_merged() -> None:
    import pywind

    res = pywind.compile(
        classes="sm:flex sm:p-2 sm:gap-4 md:flex md:grid md:p-4",
        preflight=False,
    )
    css = str(res)
    assert css_inspect.find_duplicate_at_blocks(css) == []
    assert len(css_inspect.find_all_blocks_matching(css, "width >= 40rem", layer="utilities")) == 1
    assert len(css_inspect.find_all_blocks_matching(css, "width >= 48rem", layer="utilities")) == 1


@pytest.mark.tier2
def test_canonical_variant_sort_order() -> None:
    import pywind

    scrambled = (
        "print:hidden dark:bg-slate-900 sm:flex hover:bg-sky-700 focus:outline-2 "
        "*:p-2 md:grid lg:block xl:inline 2xl:hidden max-md:flex"
    )
    css = str(pywind.compile(classes=scrambled, preflight=False))
    css_inspect.assert_rule_order(
        css,
        [
            r".\*\:p-2",
            r".hover\:bg-sky-700",
            r".focus\:outline-2",
            r".max-md\:flex",
            r".sm\:flex",
            r".md\:grid",
            r".lg\:block",
            r".xl\:inline",
            r".\32 xl\:hidden",
            r".dark\:bg-slate-900",
            r".print\:hidden",
        ],
        layer="utilities",
    )


@pytest.mark.tier2
def test_leading_digit_hex_escaping() -> None:
    import pywind

    res = pywind.compile(classes="2xl:flex 2xl:hover:p-4", preflight=False)
    css = str(res)
    assert css_inspect.find_rules(css, selector_exact=r".\32 xl\:flex", layer="utilities")
    assert css_inspect.find_rules(css, selector_contains=r".\32 xl\:hover\:p-4", layer="utilities")


@pytest.mark.tier2
def test_unknown_variant_graceful_skip() -> None:
    import pywind

    res = pywind.compile(classes="bogusvariant:p-4 flex", preflight=False)
    assert "bogusvariant:p-4" in res.unknown_candidates
    assert css_inspect.find_rules(str(res), selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_group_with_unknown_compound_graceful_skip() -> None:
    import pywind

    res = pywind.compile(classes="group-bogus:flex flex", preflight=False)
    assert "group-bogus:flex" in res.unknown_candidates
    assert css_inspect.find_rules(str(res), selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_structural_form_validation_variants() -> None:
    import pywind

    classes = (
        "user-valid:border-green-500 user-invalid:border-red-500 in-range:border-green-500 "
        "out-of-range:border-red-500 read-only:bg-gray-100 empty:hidden "
        "placeholder-shown:border-gray-500 autofill:bg-yellow-200 indeterminate:bg-gray-300"
    )
    res = pywind.compile(classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    for pseudo in (
        ":user-valid",
        ":user-invalid",
        ":in-range",
        ":out-of-range",
        ":read-only",
        ":empty",
        ":placeholder-shown",
        ":autofill",
        ":indeterminate",
    ):
        assert css_inspect.find_rules(css, selector_contains=pseudo, layer="utilities"), pseudo


@pytest.mark.tier2
def test_deeply_stacked_variant_chain() -> None:
    import pywind

    candidate = "dark:lg:group-hover/card:focus:aria-expanded:bg-teal-700/80"
    res = pywind.compile(classes=candidate, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert "prefers-color-scheme" in css
    assert "64rem" in css
    assert css_inspect.find_all_blocks_matching(css, "@media (hover: hover)", layer="utilities")
    assert r":where(.group\/card):hover" in css
    assert ":focus" in css
    assert '[aria-expanded="true"]' in css
    assert "color-mix(" in css
