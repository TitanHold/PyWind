"""Self-checks for the pure-stdlib ``css_inspect`` helper module."""

from __future__ import annotations

import base64
import json

import css_inspect
import pytest


@pytest.mark.tier1
def test_brace_balance_handles_escaped_tailwind_selectors_and_strings() -> None:
    css = (
        "@layer utilities { .before\\:content-\\[\\'\\'\\]::before { "
        'content: "a } b { ; /* fake */"; } '
        ".w-\\[calc\\(100\\%-2rem\\)\\] { width: calc(100% - 2rem); } }"
    )
    ok, err = css_inspect.check_brace_balance(css)
    assert ok is True
    assert err is None


@pytest.mark.tier2
def test_brace_balance_detects_unbalanced_braces_and_unclosed_comment() -> None:
    ok_extra, err_extra = css_inspect.check_brace_balance(".a { color: red; } }")
    assert ok_extra is False
    assert err_extra is not None
    assert "closing brace" in err_extra

    ok_comment, err_comment = css_inspect.check_brace_balance(".a { /* unclosed ")
    assert ok_comment is False
    assert err_comment is not None
    assert "comment" in err_comment


@pytest.mark.tier1
def test_duplicate_at_blocks_ignores_nested_supports_inside_rules() -> None:
    css = """
    @layer utilities {
      .bg-teal-700\\/80 {
        background-color: color-mix(in srgb, teal 80%, transparent);
        @supports (color: color-mix(in lab, red, red)) {
          background-color: color-mix(in oklab, var(--color-teal-700) 80%, transparent);
        }
      }
      .bg-red-500\\/50 {
        background-color: color-mix(in srgb, red 50%, transparent);
        @supports (color: color-mix(in lab, red, red)) {
          background-color: color-mix(in oklab, var(--color-red-500) 50%, transparent);
        }
      }
    }
    """
    assert css_inspect.find_duplicate_at_blocks(css) == []


@pytest.mark.tier2
def test_duplicate_at_blocks_detects_duplicate_sibling_media() -> None:
    css = """
    @layer utilities {
      @media (width >= 40rem) { .sm\\:flex { display: flex; } }
      @media (width>=40rem) { .sm\\:p-4 { padding: 1rem; } }
    }
    """
    dups = css_inspect.find_duplicate_at_blocks(css)
    assert len(dups) == 1
    scope, header, count = dups[0]
    assert scope == ("@layer utilities",)
    assert header == "@media (width >= 40rem)"
    assert count == 2


@pytest.mark.tier1
def test_layer_order_and_escape_class_selector() -> None:
    css = "@layer properties, theme, base, components, utilities; @layer utilities { .flex {} }"
    assert css_inspect.parse_layer_order(css) == [
        "properties",
        "theme",
        "base",
        "components",
        "utilities",
    ]
    assert css_inspect.escape_class_selector("2xl:flex") == r".\32 xl\:flex"
    assert css_inspect.escape_class_selector("-mt-4") == ".-mt-4"
    assert css_inspect.escape_class_selector("bg-teal-700/80") == r".bg-teal-700\/80"


@pytest.mark.tier1
def test_vlq_decoder_and_sourcemap_v3_validator() -> None:
    assert css_inspect.decode_vlq_segment("AAAA") == [0, 0, 0, 0]
    assert css_inspect.decode_vlq_segment("AACAA") == [0, 0, 1, 0, 0]
    with pytest.raises(ValueError, match="Truncated VLQ"):
        css_inspect.decode_vlq_segment("g")

    smap = {
        "version": 3,
        "sources": ["styles/input.css"],
        "sourcesContent": ['@import "pywind";'],
        "names": ["flex"],
        "mappings": "AAAAA",
    }
    ok, errors = css_inspect.validate_sourcemap_v3(smap, require_nonempty_mappings=True)
    assert ok is True
    assert errors == []

    encoded = base64.b64encode(json.dumps(smap).encode("utf-8")).decode("ascii")
    css = (
        ".flex { display: flex; }\n"
        f"/*# sourceMappingURL=data:application/json;base64,{encoded} */"
    )
    decoded = css_inspect.decode_inline_sourcemap(css)
    assert decoded["version"] == 3
    assert decoded["sources"] == ["styles/input.css"]


@pytest.mark.tier2
def test_detect_css_injection_catches_breakout_and_allows_clean_css() -> None:
    clean = "@layer utilities { .w-\\[calc\\(100\\%-2rem\\)\\] { width: calc(100% - 2rem); } }"
    assert css_inspect.detect_css_injection(clean) == []

    bad = "/* </style><script>alert(1)</script> */ .x { color: red; }"
    issues = css_inspect.detect_css_injection(bad)
    assert any("</style" in msg for msg in issues)
    assert any("<script" in msg for msg in issues)


@pytest.mark.tier2
def test_detect_css_injection_allows_svg_url_with_paren() -> None:
    css = '.icon { background-image: url("data:image/svg+xml,<svg><title>a)b</title></svg>"); }'
    assert css_inspect.detect_css_injection(css) == []


@pytest.mark.tier2
def test_normalize_at_header_and_layer_order_edge_cases() -> None:
    minified = "@media(width>=40rem)and(hover:hover){.a{display:flex}}"
    expanded = "@media (width >= 40rem) and (hover: hover) { .a { display: flex; } }"
    assert css_inspect.normalize_at_header(minified.split("{", 1)[0]) == (
        css_inspect.normalize_at_header(expanded.split("{", 1)[0])
    )
    dup_css = (
        "@media(width>=40rem){.a{display:flex}}"
        "@media (width >= 40rem){.b{display:grid}}"
        "@supports(color:color-mix(in lab,red,red)){.c{color:red}}"
        "@supports (color: color-mix(in lab, red, red)){.d{color:blue}}"
    )
    assert len(css_inspect.find_duplicate_at_blocks(dup_css)) == 2
    assert css_inspect.find_rules(
        "@layer utilities{@media(width>=40rem){.sm\\:flex{display:flex}}}",
        selector_exact=r".sm\:flex",
        layer="utilities",
        wrapper_contains="@media (width >= 40rem)",
    )
    v4_css = (
        "@layer properties;@layer theme, base, components, utilities;"
        "@layer utilities{.flex{display:flex}}"
    )
    assert css_inspect.parse_layer_order(v4_css) == [
        "theme",
        "base",
        "components",
        "utilities",
    ]


@pytest.mark.tier2
def test_unsemicoloned_tail_decl_brace_balance_and_theme_vars_fallback() -> None:
    rules = css_inspect.find_rules('.a { color: red; content: "{" }', selector_exact=".a")
    assert rules
    assert css_inspect.rule_has_decl(rules[0][1], "content", value_exact='"{"')
    assert css_inspect.extract_declaration_pairs('color: red; content: "{"') == [
        ("color", "red"),
        ("content", '"{"'),
    ]

    ok_paren, err_paren = css_inspect.check_brace_balance(".a { width: calc(100%; }")
    assert ok_paren is False
    assert err_paren is not None
    assert "paren" in err_paren

    ok_brack, err_brack = css_inspect.check_brace_balance(".a[data-x { color: red; }")
    assert ok_brack is False
    assert err_brack is not None
    assert "bracket" in err_brack

    assert css_inspect.escape_class_selector("-2xl:flex") == r".-\32 xl\:flex"
    theme_css = (
        "@layer theme { @keyframes spin { to { transform: rotate(360deg); } } }"
        ":root { --color-custom: #123456; }"
    )
    assert css_inspect.get_theme_vars(theme_css) == {"--color-custom": "#123456"}

    deep_css = (
        "@layer utilities { .x { color: red; "
        "@media (hover: hover) { @supports (color: color-mix(in lab, red, red)) { "
        "background-color: color-mix(in oklab, red 80%, transparent); } } } }"
    )
    deep_rule = css_inspect.find_rules(deep_css, selector_exact=".x", layer="utilities")[0][1]
    assert css_inspect.rule_has_decl(
        deep_rule, "background-color", value_contains="oklab", include_nested_supports=True
    )


@pytest.mark.tier2
def test_sourcemap_strict_validation_and_ignores_fake_string_comment() -> None:
    fake_css = (
        '.a { content: "/*# sourceMappingURL='
        'data:application/json;base64,eyJ2ZXJzaW9uIjozfQ== */"; }'
    )
    assert css_inspect.extract_sourcemap_url(fake_css) is None

    ok_float, errs_float = css_inspect.validate_sourcemap_v3(
        {"version": 3.0, "sources": ["a.css"], "names": [], "mappings": "AAAA"}
    )
    assert ok_float is False
    assert any("version" in e for e in errs_float)

    ok_semi, errs_semi = css_inspect.validate_sourcemap_v3(
        {"version": 3, "sources": ["a.css"], "names": [], "mappings": ";;;;"},
        require_nonempty_mappings=True,
    )
    assert ok_semi is False
    assert any("VLQ" in e for e in errs_semi)

    ok_sc, errs_sc = css_inspect.validate_sourcemap_v3(
        {
            "version": 3,
            "sources": ["a.css"],
            "sourcesContent": [123],
            "names": [],
            "mappings": "AAAA",
        }
    )
    assert ok_sc is False
    assert any("sourcesContent" in e for e in errs_sc)


@pytest.mark.tier2
@pytest.mark.parametrize(
    "bad_css",
    [
        ".a { width: ([10px)]; }",
        ".a { width: ({10px)}; }",
        ".a { width: [{10px]}; }",
    ],
)
def test_brace_balance_rejects_cross_nested_delimiters(bad_css: str) -> None:
    ok, err = css_inspect.check_brace_balance(bad_css)
    assert ok is False
    assert err is not None
    assert "mismatched" in err


@pytest.mark.tier2
def test_container_header_normalization_nested_rules_and_vlq_anchor() -> None:
    assert css_inspect.normalize_at_header("@container card(width>=40rem)") == (
        css_inspect.normalize_at_header("@container card (width >= 40rem)")
    )
    nested_css = (
        "@layer utilities { .x { "
        "@container (width >= 20rem) { @supports (color: red) { color: red; } } "
        "@starting-style { opacity: 0; } "
        "} }"
    )
    rule = css_inspect.find_rules(nested_css, selector_exact=".x", layer="utilities")[0][1]
    assert css_inspect.rule_has_decl(rule, "color", value_exact="red", include_nested_supports=True)
    assert css_inspect.rule_has_decl(rule, "opacity", value_exact="0", include_nested_supports=True)
    assert css_inspect._VLQ_CHAR_RE.match("AAAA\n") is None


@pytest.mark.tier2
@pytest.mark.parametrize(
    "valid_css",
    [
        '@layer utilities{.a{content:";}"}}',
        (
            "@layer utilities{.ico{"
            'background-image:url("data:image/svg+xml,<svg><style>.a{x:1;}</style></svg>")}}'
        ),
        (
            "@layer utilities{.ico{"
            "background-image:url(data:image/svg+xml,<svg><style>.a{x:1;}</style></svg>)}}"
        ),
        '@layer utilities{.a{content:"line1\\\nline2"}}',
        '@layer utilities{.a{content:"line1\\\r\nline2"}}',
        "/*! keep\n  banner */\n@layer utilities{.flex{display:flex}}",
        "/*! b1 */\n/*! b2\n  line2 */\n@layer utilities{.flex{display:flex}}",
        "@layer utilities{.flex{display:flex}}/*# sourceMappingURL=app.css.map */",
        "@layer utilities{.drop-shadow-none{--tw-drop-shadow: ;filter:var(--tw-blur, )}}",
        "@layer utilities{.only-empty{--tw-empty: }}",
        "*,:after,:before{--tw-border-style:solid;--tw-drop-shadow: ;--tw-ring-inset: }",
        "@layer utilities{.flex{display:flex}}\n/*# sourceMappingURL=app.css.map */\n",
        r"@layer utilities{.marker\:text-sky-400 ::marker{color:red}}",
        (
            "@supports (color:color-mix(in lab, red, red))"
            "{.a{color:color-mix(in oklab, red 50%, transparent)}}"
        ),
        '@layer utilities{.a{content:"/* not a real comment */"}}',
    ],
)
def test_assert_minified_css_accepts_valid_edge_cases(valid_css: str) -> None:
    from helpers import assert_minified_css

    assert_minified_css(valid_css)


@pytest.mark.tier2
@pytest.mark.parametrize(
    ("invalid_css", "unminified_css"),
    [
        ("@layer utilities { .flex { display: flex; } .p-4 { padding: 1rem; } }", None),
        (".flex { display: flex } .p-4 { padding: 1rem }", None),
        (".a{color:red; }", None),
        ("@layer theme, base, components, utilities;", None),
        ("@layer utilities{}", None),
        ("/*! banner only */", None),
        ("@layer utilities{.flex{display:flex}}/*# not a sourcemap */", None),
        (
            "@layer utilities {\n.flex { display: flex; }\n.p-4 { padding: 1rem; }\n}",
            "@layer utilities {\n\n  .flex {\n    display: flex;\n  }\n\n"
            "  .p-4 {\n    padding: 1rem;\n  }\n}\n",
        ),
        (
            "@layer utilities{.flex{display:flex}\n.p-4{padding:1rem}}",
            "@layer utilities {\n  .flex { display: flex; }\n  .p-4 { padding: 1rem; }\n}\n",
        ),
        ('.a{content:"a\\\\"; color: red; }', None),
        (".a{color:red} .b{color:blue}", None),
        (".a{color:red}  .b{color:blue}", None),
        (".a{color:red}\t.b{color:blue}", None),
        ("@layer a{.x{color:red}} @layer b{.y{color:blue}}", None),
        (".a, .b{color:red}", None),
        (".a{color :red}", None),
        (".a{color:red}\n\n/*# sourceMappingURL=a.map */", None),
        ("/*!*/\n.a{color:red}", None),
        ("@layer utilities{.a{color: }}", None),
        ("@layer utilities{.a{--tw-x:  ;color:red}}", None),
        ("@layer utilities{.a{--tw-empty: ;}}", None),
        ("@layer utilities{.a{content:'ok'}}", "@layer utilities{.a{content:'ok'}}"),
    ],
)
def test_assert_minified_css_rejects_unminified_and_empty_rule_inputs(
    invalid_css: str,
    unminified_css: str | None,
) -> None:
    from helpers import assert_minified_css

    with pytest.raises(AssertionError):
        assert_minified_css(invalid_css, unminified_css=unminified_css)
