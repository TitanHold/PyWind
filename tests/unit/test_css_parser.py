"""Unit tests for the zero-regex CSS-first parser and @source inline expander."""

from __future__ import annotations

import sys
import time
import tracemalloc
from dataclasses import FrozenInstanceError

import pytest

from pywind.css_parser import (
    ApplyDirective,
    AtRule,
    CSSRule,
    CustomVariantDirective,
    ImportDirective,
    LayerBlock,
    LayerOrderDirective,
    RawComment,
    ReferenceDirective,
    SourceDirective,
    Stylesheet,
    ThemeBlock,
    UnsupportedDirective,
    VariantDirective,
    _Budget,
    _expand_segment,
    expand_source_inline,
    parse_css,
)
from pywind.errors import CSSParseError
from pywind.preflight import PREFLIGHT_CSS
from pywind.theme import Theme
from pywind.tokens import DEFAULT_KEYFRAMES, DEFAULT_THEME_VARS, DEPRECATED_THEME_VARS


def _assert_parse_error_pos(css: str, pattern: str) -> CSSParseError:
    with pytest.raises(CSSParseError, match=pattern) as exc_info:
        parse_css(css, source="t.css")
    err = exc_info.value
    assert err.source == "t.css"
    assert err.line is not None
    assert err.line >= 1
    assert err.column is not None
    assert err.column >= 1
    return err


# ---------------------------------------------------------------------------
# Empty input, preprocessing, positions, comments & tokenizer edge cases
# ---------------------------------------------------------------------------


def test_empty_and_comments_and_semicolons() -> None:
    assert parse_css("").nodes == ()
    assert parse_css("   \t\n\f\r\n; ;;").nodes == ()

    sheet = parse_css("/* normal */ /*! license */ /**/ /*!*/", source="app.css")
    assert sheet.source == "app.css"
    assert sheet.nodes == (
        RawComment("/* normal */", important=False),
        RawComment("/*! license */", important=True),
        RawComment("/**/", important=False),
        RawComment("/*!*/", important=True),
    )


def test_bom_crlf_cr_ff_and_null_byte_preprocessing() -> None:
    css = "\ufeff.a {\r\n  color: red;\r  margin: 0;\f  padding: 0;\r\r\n}\n.b { color: blue; }"
    sheet = parse_css(css, source="norm.css")
    assert len(sheet.nodes) == 2
    assert isinstance(sheet.nodes[0], CSSRule)
    assert sheet.nodes[0].line == 1
    assert sheet.nodes[0].column == 1
    assert isinstance(sheet.nodes[1], CSSRule)
    assert sheet.nodes[1].line == 7
    assert sheet.nodes[1].column == 1

    # Embedded null byte becomes U+FFFD and cannot spoof @import.
    spoof_sheet = parse_css("@im\x00port 'pywind';")
    assert spoof_sheet.imports == ()
    assert isinstance(spoof_sheet.nodes[0], AtRule)
    assert spoof_sheet.nodes[0].name == "im\ufffdport"

    # Stray top-level null byte fails rule parsing.
    with pytest.raises(CSSParseError, match="replacement character"):
        parse_css("\x00 { color: red; }")


def test_tokenizer_escapes_numbers_hash_and_strings() -> None:
    css = (
        r".\32 xl\:flex { width: .25rem; height: 1em; transition-duration: 1e-3s; "
        r"animation-delay: +1.5E+2ms; color: #0b6680; content: 'a\'b\\'; "
        'font-family: "line1\\\nline2"; --raw-null-hex: \\0; --surr: \\d800; --big: \\110000; '
        r"--esc: \32 xl; }"
        "\n:-moz-focusring { outline: auto; }"
        "\n.a { color: # ; }"
        "\n.b { --sym: @ foo; }"
    )
    sheet = parse_css(css)
    assert len(sheet.nodes) == 4
    first = sheet.nodes[0]
    assert isinstance(first, CSSRule)
    assert first.selector == r".\32 xl\:flex"
    decls = dict(first.declarations)
    assert decls["width"] == ".25rem"
    assert decls["height"] == "1em"
    assert decls["transition-duration"] == "1e-3s"
    assert decls["animation-delay"] == "+1.5E+2ms"
    assert decls["color"] == "#0b6680"
    assert decls["content"] == r"'a\'b\\'"
    assert decls["font-family"] == '"line1\\\nline2"'
    assert decls["--raw-null-hex"] == r"\0"
    assert decls["--surr"] == r"\d800"
    assert decls["--big"] == r"\110000"
    assert decls["--esc"] == r"\32 xl"

    pseudo_rule, hash_rule, sym_rule = sheet.nodes[1:]
    assert isinstance(pseudo_rule, CSSRule)
    assert pseudo_rule.selector == ":-moz-focusring"
    assert dict(pseudo_rule.declarations) == {"outline": "auto"}
    assert isinstance(hash_rule, CSSRule)
    assert dict(hash_rule.declarations) == {"color": "#"}
    assert isinstance(sym_rule, CSSRule)
    assert dict(sym_rule.declarations) == {"--sym": "@ foo"}

    # Exercise _decode_css_escapes via decoded @import, @keyframes, and unquoted url() targets.
    esc_sheet = parse_css(
        '@import "a\\32 b\\\\c";\n'
        '@keyframes "k\\0\\d800\\110000" { from { opacity: 0; } }\n'
        '@keyframes "m\\\nn" { to { opacity: 1; } }\n'
        "@import url(x\\y.css);\n"
        ".c { --hex-ident: \\32 xl; --neg-eof: -; --dot: .; --exp-eof: 1e+; }"
    )
    assert esc_sheet.imports[0].target == "a2b\\c"
    assert esc_sheet.imports[1].target == "xy.css"
    assert esc_sheet.keyframes[0].name == "k\ufffd\ufffd\ufffd"
    assert esc_sheet.keyframes[1].name == "mn"
    c_rule = esc_sheet.nodes[-1]
    assert isinstance(c_rule, CSSRule)
    assert dict(c_rule.declarations) == {
        "--hex-ident": r"\32 xl",
        "--neg-eof": "-",
        "--dot": ".",
        "--exp-eof": "1e+",
    }


def test_tokenizer_comment_separator_rules() -> None:
    sheet = parse_css("div/*c*/.a { border: 1px/*c*/solid red; color: rgb(/*c*/0 0 0); }")
    rule = sheet.nodes[0]
    assert isinstance(rule, CSSRule)
    assert rule.selector == "div.a"
    assert dict(rule.declarations) == {
        "border": "1px solid red",
        "color": "rgb(0 0 0)",
    }


def test_tokenizer_error_positions() -> None:
    with pytest.raises(CSSParseError, match="Unclosed comment") as c_err:
        parse_css("/*/\nstill open", source="c.css")
    assert (c_err.value.line, c_err.value.column, c_err.value.source) == (1, 1, "c.css")

    with pytest.raises(CSSParseError, match="Unclosed string") as s_err:
        parse_css('.a {\n  content: "abc', source="s.css")
    assert (s_err.value.line, s_err.value.column) == (2, 12)

    with pytest.raises(CSSParseError, match="Unclosed string") as s_eof:
        parse_css('.a { content: "abc\\')
    assert s_eof.value.line == 1

    with pytest.raises(CSSParseError, match="Unescaped newline") as nl_err:
        parse_css('.a { content: "line1\nline2"; }')
    assert (nl_err.value.line, nl_err.value.column) == (1, 21)

    with pytest.raises(CSSParseError, match="Unexpected closing") as u_err:
        parse_css("/* ok */\r\n}")
    assert (u_err.value.line, u_err.value.column) == (2, 1)

    with pytest.raises(CSSParseError, match=r"Mismatched closing '\]'") as m_err:
        parse_css(".a {\n  width: calc(1px];\n}")
    assert (m_err.value.line, m_err.value.column) == (2, 18)
    assert "line 2:10" in str(m_err.value)

    with pytest.raises(CSSParseError, match=r"Unclosed '\{'") as o_err:
        parse_css("/* head */\n.a {\n  color: red;")
    assert (o_err.value.line, o_err.value.column) == (2, 4)


def test_tokenizer_urls() -> None:
    css = (
        ".a { background-image: url(https://example.com/a/*notcomment*/.png); }\n"
        ".b { background-image: url(data:image/svg+xml;utf8,<svg>{}</svg>); }\n"
        '.c { background-image: url("https://example.com/a)b{c}.png"); }\n'
        ".d { background-image: url(  https://example.com/ok.png  ); }\n"
        ".e { background-image: url(a\\)b.png); }\n"
        ".f { background-image: url(); }\n"
    )
    sheet = parse_css(css)
    assert len(sheet.nodes) == 6
    parsed_urls = [n.declarations[0][1] for n in sheet.nodes if isinstance(n, CSSRule)]
    assert parsed_urls == [
        "url(https://example.com/a/*notcomment*/.png)",
        "url(data:image/svg+xml;utf8,<svg>{}</svg>)",
        'url("https://example.com/a)b{c}.png")',
        "url(  https://example.com/ok.png  )",
        "url(a\\)b.png)",
        "url()",
    ]

    with pytest.raises(CSSParseError, match="Invalid whitespace in unquoted url"):
        parse_css(".a { background: url(a b.png); }")

    with pytest.raises(CSSParseError, match="Invalid character in unquoted url"):
        parse_css(".a { background: url(a(b.png); }")

    with pytest.raises(CSSParseError, match="Invalid character in unquoted url"):
        parse_css(".a { background: url(a'b.png); }")

    with pytest.raises(CSSParseError, match="Invalid character in unquoted url"):
        parse_css(".a { background: url(a\x07b.png); }")

    with pytest.raises(CSSParseError, match="Invalid escape in url"):
        parse_css(".a { background: url(a\\\nb.png); }")

    with pytest.raises(CSSParseError, match="Unclosed url"):
        parse_css(".a { background: url(abc.png")


# ---------------------------------------------------------------------------
# @import and @reference
# ---------------------------------------------------------------------------


def test_import_variants_and_option_order() -> None:
    css = """
    @import "pywind";
    @import 'tailwindcss';
    @import "pywind/theme.css";
    @import url("tailwindcss/utilities") important layer(utils.main) prefix(tw) source("./app");
    @import "pywind" source(none) layer;
    @import url(https://fonts.example.com/f.css)
      supports(display: grid) screen and (min-width: 40rem);
    @import "https://cdn.example.com/base.css" layer(ext);
    """
    sheet = parse_css(css)
    assert len(sheet.imports) == 7
    assert sheet.imports[0] == ImportDirective("pywind", {})
    assert sheet.imports[1] == ImportDirective("tailwindcss", {})
    assert sheet.imports[2] == ImportDirective("pywind/theme.css", {})
    assert sheet.imports[3] == ImportDirective(
        "tailwindcss/utilities",
        {"important": True, "layer": "utils.main", "prefix": "tw", "source": "./app"},
    )
    assert sheet.imports[4] == ImportDirective("pywind", {"source": "none", "layer": True})
    assert sheet.imports[5] == ImportDirective(
        "https://fonts.example.com/f.css",
        {"supports": "display: grid", "media": "screen and (min-width: 40rem)"},
    )
    assert sheet.imports[6] == ImportDirective("https://cdn.example.com/base.css", {"layer": "ext"})


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ("@import ;", "Expected string or url"),
        ("@import 123;", "Expected string or url"),
        ('@import "";', "Empty target"),
        ('@import url("pywind" ;', "Unclosed '\\('"),
        ('@import url("pywind" extra);', "Expected '\\)'"),
        ('@import url("a" "b");', "Expected '\\)'"),
        ('@import "pywind" {}', "block body"),
        ('@import "pywind"', "Expected ';'"),
        ('@import "pywind" source("./a") source("./b");', "Duplicate source"),
        ('@import "pywind" layer layer(base);', "Duplicate layer"),
        ('@import "pywind" important important;', "Duplicate important"),
        ('@import "pywind" source;', "requires parentheses"),
        ('@import "pywind" prefix;', "requires parentheses"),
        ('@import "pywind" prefix();', "Empty prefix"),
        ('@import "pywind" source("");', "Empty source"),
        ('@import "pywind" source(all);', "Expected source\\(none\\)"),
        ('@import "pywind" source(a b);', "Invalid source\\(\\)"),
        ('@import "pywind" prefix(123);', "Invalid prefix\\(\\)"),
        ('@import "pywind" layer(a .b);', "Whitespace is not allowed"),
        ('@import "pywind" layer(a.1);', "Invalid layer\\(\\)"),
        ('@import "pywind" layer(a..b);', "Invalid layer\\(\\)"),
        ('@import "pywind" layer(a.);', "Trailing '\\.'"),
        ('@import "pywind" supports(display: grid);', "Unknown framework @import option"),
        ('@import "pywind" important(true);', "Unknown framework @import option"),
        ('@import "pywind" prefex(tw);', "Unknown framework @import option"),
        ('@import "pywind" 123;', "Unexpected token"),
        ('.a { @import "pywind"; }', "only allowed at top level"),
    ],
)
def test_import_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


def test_reference_directive() -> None:
    sheet = parse_css("@reference \"pywind\"; @reference 'tailwindcss'; @reference url(x.css);")
    assert sheet.references == (
        ReferenceDirective("pywind"),
        ReferenceDirective("tailwindcss"),
        ReferenceDirective("x.css"),
    )
    with pytest.raises(CSSParseError, match="Expected ';'"):
        parse_css('@reference "pywind" extra;')
    with pytest.raises(CSSParseError, match="only allowed at top level"):
        parse_css('.a { @reference "pywind"; }')


# ---------------------------------------------------------------------------
# @layer
# ---------------------------------------------------------------------------


def test_layer_order_and_blocks() -> None:
    css = """
    @layer theme, base, components, utilities;
    @layer framework.base, app.custom;
    @layer {
      .anon { color: red; }
    }
    @layer utilities {
      @layer nested {
        .foo { display: flex; }
      }
    }
    """
    sheet = parse_css(css)
    assert sheet.layer_orders == (
        LayerOrderDirective(("theme", "base", "components", "utilities")),
        LayerOrderDirective(("framework.base", "app.custom")),
    )
    anon = sheet.nodes[2]
    assert isinstance(anon, LayerBlock)
    assert anon.name == ""
    assert len(anon.body) == 1
    named = sheet.nodes[3]
    assert isinstance(named, LayerBlock)
    assert named.name == "utilities"
    assert isinstance(named.body[0], LayerBlock)


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ("@layer;", "Empty @layer"),
        ("@layer", "Expected layer name"),
        ("@layer 123;", "Invalid layer name"),
        ("@layer a .b;", "Unexpected token '\\.'"),
        ("@layer a. b;", "Expected identifier after '\\.'"),
        ("@layer a b;", "Unexpected token"),
        ("@layer a, b { .x { color: red; } }", "single layer name"),
        (".a { @layer b; }", "not allowed inside a rule"),
    ],
)
def test_layer_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


# ---------------------------------------------------------------------------
# @theme & @keyframes
# ---------------------------------------------------------------------------


def test_theme_flags_resets_keyframes_and_empty_custom_prop() -> None:
    css = """
    @theme default inline static reference {
      /* ignored comment */
      ;
      --*: initial;
      --color-*: initial;
      --color-brand: #0b6680;
      --empty-prop:;
      @keyframes spin {
        to {
          transform: rotate(360deg);
        }
      }
    }
    @keyframes "fade-in" {
      0%, 100% { opacity: 0; }
      50% { opacity: 1; }
    }
    @keyframes empty-kf { }
    """
    sheet = parse_css(css)
    assert len(sheet.themes) == 1
    tb = sheet.themes[0]
    assert tb.flags == frozenset({"default", "inline", "static", "reference"})
    assert tb.variables == (
        ("--*", "initial"),
        ("--color-*", "initial"),
        ("--color-brand", "#0b6680"),
        ("--empty-prop", ""),
    )
    assert len(tb.keyframes) == 1
    assert tb.keyframes[0].name == "spin"
    assert "transform: rotate(360deg);" in tb.keyframes[0].raw_body

    assert len(sheet.keyframes) == 2
    assert sheet.keyframes[0].name == "fade-in"
    assert sheet.keyframes[0].rules[0].selector == "0%, 100%"
    assert sheet.keyframes[1].raw_body == ""


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ("@theme bogus { --a: 1; }", "Unknown @theme flag"),
        ("@theme ;", "Expected '\\{'"),
        ("@theme { @media (min-width: 1px) {} }", "not allowed inside @theme"),
        ("@theme { --foo { color: red; } }", "Style rules are not allowed inside @theme"),
        ("@theme { .btn { color: red; } }", "Style rules are not allowed inside @theme"),
        ("@theme { color: red; }", "Only custom properties"),
        ("@theme { --foo* : red; }", "Invalid @theme wildcard"),
        ("@theme { --color- *: initial; }", "Expected ':'"),
        ("@theme { --color-*foo: red; }", "Expected ':'"),
        ("@theme { --a 1; }", "Expected ':'"),
        (".a { @theme { --b: 1; } }", "only allowed at top level"),
        (".a { @keyframes k {} }", "not allowed inside style rules"),
        ("@keyframes {} ", "Expected identifier or string"),
        ('@keyframes "" {}', "Empty @keyframes name"),
        ("@keyframes k ;", "Expected '\\{'"),
        ("@keyframes k { from { &:hover {} } }", "not allowed inside @keyframes"),
        ("@keyframes k { from { @apply p-4; } }", "not allowed inside @keyframes"),
        ("@keyframes k { @layer x {} }", "not allowed inside @keyframes"),
        ("@keyframes k { @media (min-width: 1px) {} }", "not allowed inside @keyframes"),
        ("@keyframes k { @keyframes inner {} }", "Nested @keyframes"),
        ("@keyframes k { @variant hover {} }", "only allowed inside"),
        ("@keyframes k { @property --a {} }", "not allowed inside @keyframes"),
        ("@keyframes k { @unknown {} }", "Unexpected @unknown inside @keyframes"),
    ],
)
def test_theme_and_keyframes_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


# ---------------------------------------------------------------------------
# @utility, @custom-variant, @variant, @slot, @apply
# ---------------------------------------------------------------------------


def test_utility_static_functional_and_multiple_same_name() -> None:
    css = """
    @utility content-auto {
      content-visibility: auto;
    }
    @utility tab-* {
      tab-size: --value(integer);
      tab-size: --value([integer]);
      /* comment splits declaration groups */
      @apply font-mono;
      &:hover {
        tab-size: 8;
      }
    }
    @utility tab-* {
      color: var(--color-red-500);
    }
    @utility tab--* {
      margin: 0;
    }
    @utility empty-util { }
    """
    sheet = parse_css(css)
    assert len(sheet.utilities) == 5
    u0, u1, u2, u3, u4 = sheet.utilities
    assert (u0.name, u0.functional) == ("content-auto", False)
    assert (u1.name, u1.functional) == ("tab", True)
    assert isinstance(u1.nodes[0], CSSRule)
    assert u1.nodes[0].selector == "&"
    assert isinstance(u1.nodes[1], RawComment)
    assert u1.nodes[2] == ApplyDirective(("font-mono",))
    assert isinstance(u1.nodes[3], CSSRule)
    assert u1.nodes[3].selector == "&:hover"
    assert (u2.name, u2.functional) == ("tab", True)
    assert (u3.name, u3.functional) == ("tab-", True)
    assert (u4.body, u4.nodes) == ("", ())


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ("@utility 123 {}", "Invalid @utility name"),
        ("@utility * {}", "Invalid @utility name"),
        ("@utility -* {}", "Invalid @utility name"),
        ("@utility foo* {}", "Invalid functional @utility wildcard"),
        ("@utility foo- * {}", "Expected '\\{'"),
        ("@utility foo;", "Expected '\\{'"),
        (".a { @utility foo {} }", "only allowed at top level"),
    ],
)
def test_utility_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


def test_custom_variant_variant_slot_and_apply() -> None:
    css = """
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
    @custom-variant layered-slot {
      @layer utilities {
        @slot;
      }
    }
    .btn {
      @apply px-4/*c*/py-2 hover:bg-[#0b6680]/80 w-[calc(100%-2rem)]
        before:content-['a b'] 2xl:flex p-4!;
      @variant data-[open] {
        color: white;
      }
      @media (width >= 40rem) {
        @variant hover {
          @apply font-bold;
        }
      }
    }
    """
    sheet = parse_css(css)
    assert len(sheet.custom_variants) == 5
    cv0, cv1, cv2, cv3, cv4 = sheet.custom_variants
    assert cv0 == CustomVariantDirective("dark", selector="&:where(.dark, .dark *)", body=None)
    assert cv1 == CustomVariantDirective("hocus", selector="&:hover, &:focus", body=None)
    assert cv2.selector is None
    assert cv2.body is not None
    assert len(cv2.nodes) == 1
    assert cv3.selector is None
    assert isinstance(cv3.nodes[0], VariantDirective)
    assert cv4.selector is None
    assert isinstance(cv4.nodes[0], LayerBlock)

    btn = sheet.nodes[-1]
    assert isinstance(btn, CSSRule)
    assert btn.applies == (
        ApplyDirective(
            (
                "px-4",
                "py-2",
                "hover:bg-[#0b6680]/80",
                "w-[calc(100%-2rem)]",
                "before:content-['a b']",
                "2xl:flex",
                "p-4!",
            )
        ),
    )
    assert isinstance(btn.children[0], VariantDirective)
    assert btn.children[0].name == "data-[open]"


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ("@custom-variant 123 (&:hover);", "Invalid @custom-variant name"),
        ("@custom-variant dark ();", "Empty selector"),
        ("@custom-variant dark (&:hover) extra;", "Expected ';'"),
        ("@custom-variant dark { &:hover { color: red; } }", "at least one @slot"),
        ("@custom-variant dark ;", "Expected '\\(' or '\\{'"),
        (".a { @custom-variant dark (&:hover); }", "only allowed at top level"),
        ("@slot;", "only allowed inside @custom-variant"),
        ("@custom-variant x { @slot foo; }", "immediately terminated with ';'"),
        ("@variant hover { color: red; }", "only allowed inside"),
        (".a { @variant hover; }", "requires a '\\{ ... \\}' block"),
        (".a { @variant { color: red; } }", "Missing variant name"),
        (".a { @variant hover focus { color: red; } }", "cannot contain whitespace"),
        ("@apply p-4;", "only allowed inside"),
        ("@custom-variant x { @apply p-4; @slot; }", "only allowed inside"),
        (".a { @apply p-4 }", "Expected ';'"),
        (".a { @apply /* only comment */; }", "at least one utility"),
    ],
)
def test_custom_variant_variant_slot_apply_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


# ---------------------------------------------------------------------------
# @source, @config, @plugin, generic/declaration/statement at-rules, CSSRule
# ---------------------------------------------------------------------------


def test_source_directive_all_forms() -> None:
    css = """
    @source "../templates";
    @source not "./legacy";
    @source inline("{hover:,}bg-red-{500,600}");
    @source not inline("focus:bg-red-600");
    @source inline("{a,b}");
    @source inline("");
    """
    sheet = parse_css(css)
    assert sheet.sources == (
        SourceDirective(path="../templates", negated=False, inline=None),
        SourceDirective(path="./legacy", negated=True, inline=None),
        SourceDirective(path=None, negated=False, inline="{hover:,}bg-red-{500,600}"),
        SourceDirective(path=None, negated=True, inline="focus:bg-red-600"),
        SourceDirective(path=None, negated=False, inline="{a,b}"),
        SourceDirective(path=None, negated=False, inline=""),
    )


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ('@source "";', "must not be empty"),
        ('@source "a" extra;', "Expected ';'"),
        ("@source inline(foo);", "single quoted string"),
        ('@source inline("a", "b");', "single quoted string"),
        ('@source inline("a") extra;', "Expected ';'"),
        ('@source not not "a";', "Expected quoted path"),
        ('.a { @source "x"; }', "only allowed at top level"),
    ],
)
def test_source_directive_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


def test_source_inline_eager_validation() -> None:
    with pytest.raises(CSSParseError, match="Empty brace group"):
        parse_css('@source inline("{}");')


def test_unsupported_declaration_statement_and_generic_at_rules() -> None:
    css = """
    @charset "UTF-8";
    @config "./tailwind.config.js";
    @plugin "@tailwindcss/typography" {
      className: wysiwyg;
    }
    @property --tw-angle {
      syntax: "<angle>";
      inherits: false;
      initial-value: 0deg;
    }
    @page {
      margin: 1in;
      @top-center { content: "Hi"; }
    }
    @custom-stmt foo bar;
    @custom-block params { a: 1; }
    """
    sheet = parse_css(css)
    assert sheet.unsupported == (
        UnsupportedDirective("config", '@config "./tailwind.config.js";'),
        UnsupportedDirective(
            "plugin", '@plugin "@tailwindcss/typography" {\n      className: wysiwyg;\n    }'
        ),
    )
    assert isinstance(sheet.nodes[0], AtRule)
    assert sheet.nodes[0].name == "charset"
    prop = sheet.nodes[3]
    assert isinstance(prop, AtRule)
    assert prop.name == "property"
    assert prop.params == "--tw-angle"
    assert isinstance(prop.children[0], CSSRule)
    assert dict(prop.children[0].declarations)["inherits"] == "false"
    page = sheet.nodes[4]
    assert isinstance(page, AtRule)
    assert page.name == "page"
    assert isinstance(page.children[1], AtRule)
    assert page.children[1].name == "top-center"


@pytest.mark.parametrize(
    ("css", "pattern"),
    [
        ("@charset 'UTF-8' {}", "Expected ';'"),
        ("@layer x { @charset 'UTF-8'; }", "only allowed at top level"),
        ("@config './a.js'", "Expected ';' or '\\{'"),
        (".a { @config './a.js'; }", "only allowed at top level"),
        ("@property { syntax: '*'; }", "requires a custom property name"),
        ("@property --x;", "Expected '\\{'"),
        (".a { @property --x {} }", "not allowed inside style rules"),
        ("@media (min-width: 1px);", "Expected '\\{'"),
        ("@unknown foo", "Expected ';' or '\\{'"),
        ("@layer x { color: red; }", "Unexpected declaration outside"),
        ("color: red;", "Expected '\\{' to open style rule"),
        ("{ color: red; }", "Empty selector"),
        (".a { no-colon; }", "Expected ':'"),
        (".a { : red; }", "Empty property name"),
        (".a { bad prop: red; }", "Invalid property name"),
        (".a { color: ; }", "Empty value for property"),
        (".a ;", "Expected '\\{'"),
    ],
)
def test_rule_and_at_rule_errors(css: str, pattern: str) -> None:
    _assert_parse_error_pos(css, pattern)


def test_nested_rules_important_comments_and_quotes() -> None:
    css = """
    .card {
      /* dropped */
      /*! kept */
      content: "a;b {c}";
      background: url("https://x.com/a?b=1");
      color: red !important;
      &:hover {
        color: blue
      }
      div:hover {
        display: block;
      }
    }
    """
    rule = parse_css(css).nodes[0]
    assert isinstance(rule, CSSRule)
    assert dict(rule.declarations) == {
        "content": '"a;b {c}"',
        "background": 'url("https://x.com/a?b=1")',
        "color": "red !important",
    }
    assert isinstance(rule.children[0], RawComment)
    assert rule.children[0].important is True
    assert isinstance(rule.children[1], CSSRule)
    assert rule.children[1].selector == "&:hover"
    assert isinstance(rule.children[2], CSSRule)
    assert rule.children[2].selector == "div:hover"


def test_ast_immutability() -> None:
    sheet = parse_css('@import "pywind"; @theme { --a: 1; } .b { color: red; }')
    with pytest.raises(FrozenInstanceError):
        sheet.source = "mut"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        sheet.imports[0].target = "x"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        sheet.themes[0].variables = ()  # type: ignore[misc]
    rule = sheet.nodes[2]
    assert isinstance(rule, CSSRule)
    with pytest.raises(FrozenInstanceError):
        rule.selector = ".c"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# expand_source_inline & bomb/recursion guards
# ---------------------------------------------------------------------------


def test_expand_source_inline_valid_cases() -> None:
    assert expand_source_inline("") == ()
    assert expand_source_inline("   \t\n  ") == ()
    assert expand_source_inline("{hover:,focus:,}bg-red-{500,600}") == (
        "hover:bg-red-500",
        "hover:bg-red-600",
        "focus:bg-red-500",
        "focus:bg-red-600",
        "bg-red-500",
        "bg-red-600",
    )
    assert expand_source_inline("bg-red-{50,{100..900..100},950}") == (
        "bg-red-50",
        "bg-red-100",
        "bg-red-200",
        "bg-red-300",
        "bg-red-400",
        "bg-red-500",
        "bg-red-600",
        "bg-red-700",
        "bg-red-800",
        "bg-red-900",
        "bg-red-950",
    )
    assert expand_source_inline("{5..1}") == ("5", "4", "3", "2", "1")
    assert expand_source_inline("{-2..2}") == ("-2", "-1", "0", "1", "2")
    assert expand_source_inline("{1..1}") == ("1",)
    assert expand_source_inline("{a..b}") == ("a..b",)
    assert expand_source_inline("grid-cols-[1fr,2fr]") == ("grid-cols-[1fr,2fr]",)
    assert expand_source_inline("{grid-cols-[1fr,2fr],content-['a\\,b']}") == (
        "grid-cols-[1fr,2fr]",
        "content-['a,b']",
    )
    assert expand_source_inline("content-['a\\_b']") == ("content-['a\\_b']",)
    assert expand_source_inline("{a,b} a") == ("a", "b")
    assert expand_source_inline("{,}") == ()
    assert expand_source_inline(r"\{literal\}") == ("{literal}",)
    assert expand_source_inline(r"{a\,b,c}") == ("a,b", "c")


@pytest.mark.parametrize(
    ("expr", "pattern"),
    [
        ("{}", "Empty brace group"),
        ("{a,b", "Unclosed '\\{'"),
        ("a,b}", "Unmatched '\\}'"),
        ("abc\\", "Dangling backslash"),
        ("content-['abc\\", "Dangling backslash"),
        ("content-['abc", "Unclosed quote"),
        ("{1..5..0}", "cannot be 0"),
        ("{1..5..-1}", "moves away from end"),
        ("{5..1..1}", "moves away from end"),
        ("{a,b}" * 20, "max results"),
        ("{,}" * 20, "max results"),
        ("{1..1000000}", "expands to 1000000"),
        ("{" * 20 + "a" + "}" * 20, "max depth"),
        ("{x" + "a" * 600 + ",y}", "max length"),
        (" ".join(f"c{i}" for i in range(10_001)), "max results"),
    ],
)
def test_expand_source_inline_bombs_and_errors(expr: str, pattern: str) -> None:
    with pytest.raises(CSSParseError, match=pattern):
        expand_source_inline(expr)


def test_expand_source_inline_budget_kwargs_and_char_limits() -> None:
    with pytest.raises(ValueError, match="max_results"):
        expand_source_inline("a", max_results=0)
    with pytest.raises(ValueError, match="max_depth"):
        expand_source_inline("a", max_depth=-1)
    with pytest.raises(ValueError, match="max_token_len"):
        expand_source_inline("a", max_token_len=0)
    with pytest.raises(ValueError, match="max_total_chars"):
        expand_source_inline("a", max_total_chars=0)
    with pytest.raises(CSSParseError, match="total character budget"):
        expand_source_inline("{1..20}", max_total_chars=10)
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("{100..105}", max_token_len=2)
    with pytest.raises(CSSParseError, match="total character budget"):
        expand_source_inline("{abcdef,ghijkl}", max_total_chars=8)
    with pytest.raises(CSSParseError, match="total character budget"):
        expand_source_inline("abcd efgh ijkl", max_total_chars=10)
    with pytest.raises(CSSParseError, match="complexity budget"):
        expand_source_inline("{{{{{a}}}}}", max_results=1)


def test_depth_guards_under_low_recursion_limit() -> None:
    old_limit = sys.getrecursionlimit()
    try:
        sys.setrecursionlimit(200)
        for payload in (
            "a{" * 100 + "}" * 100,
            "@media (x) {" * 100 + "}" * 100,
            ".a { width: " + "(" * 100 + "1px" + ")" * 100 + "; }",
            ".a { color: " + "rgb(" * 100 + "0" + ")" * 100 + "; }",
            ".a[" + "[" * 100 + "]" * 100 + "] {}",
        ):
            with pytest.raises(CSSParseError, match="nesting depth"):
                parse_css(payload)
        with pytest.raises(CSSParseError, match="max depth"):
            expand_source_inline("{" * 100 + "a" + "}" * 100)
    finally:
        sys.setrecursionlimit(old_limit)


# ---------------------------------------------------------------------------
# Real-world Tailwind v4.3.5 & PyWind landing-page fixtures
# ---------------------------------------------------------------------------


def test_parse_real_theme_preflight_and_site_snippet() -> None:
    site_snippet = """
    @import "pywind";

    @theme {
      --color-brand: #0b6680;
      --font-display: "Inter", system-ui, sans-serif;
      --radius-card: 0.875rem;
    }

    /* Auto-detected from pyproject.toml; optional override: */
    @source "../templates";
    """
    sheet = parse_css(site_snippet, source="styles/input.css")
    assert isinstance(sheet, Stylesheet)
    assert len(sheet.imports) == 1
    assert len(sheet.themes) == 1
    assert len(sheet.sources) == 1

    # Parse verbatim preflight.css exported by pywind.preflight.
    pf_sheet = parse_css(PREFLIGHT_CSS, source="preflight.css")
    assert any(isinstance(n, CSSRule) for n in pf_sheet.nodes)
    assert any(isinstance(n, AtRule) and n.name == "supports" for n in pf_sheet.nodes)

    # Parse self-contained multiline @theme CSS constructed from pywind.tokens.
    default_entries = [
        f"  {name}:\n    {value};" if name.startswith("--font-") else f"  {name}: {value};"
        for name, value in DEFAULT_THEME_VARS.items()
    ]
    default_entries.extend(DEFAULT_KEYFRAMES.values())
    deprecated_entries = [f"  {name}: {value};" for name, value in DEPRECATED_THEME_VARS.items()]
    theme_css = (
        "@theme default {\n"
        + "\n".join(default_entries)
        + "\n}\n@theme default inline reference {\n"
        + "\n".join(deprecated_entries)
        + "\n}\n"
    )
    theme_sheet = parse_css(theme_css, source="theme.css")
    assert len(theme_sheet.themes) == 2
    assert len(theme_sheet.themes[0].variables) == 413
    assert len(theme_sheet.themes[0].keyframes) == 4
    assert len(theme_sheet.themes[1].variables) == 6
    loaded_theme = Theme.from_stylesheet(theme_sheet)
    assert loaded_theme.resolve_var("--color-red-500") == DEFAULT_THEME_VARS["--color-red-500"]
    assert loaded_theme.resolve_var("--blur") == DEPRECATED_THEME_VARS["--blur"]


# ---------------------------------------------------------------------------
# Iteration-2 regression tests
# ---------------------------------------------------------------------------


def test_nested_grouping_and_layer_preserve_decls_and_apply() -> None:
    css = """
    .card {
      color: red;
      @media (min-width: 40rem) {
        color: blue;
        @apply p-4;
        &:hover { color: green; }
      }
      @supports (display: grid) {
        display: grid;
        @apply gap-2;
      }
      @container (min-width: 20rem) {
        padding: 1rem;
      }
      @scope (.inner) {
        margin: 0;
      }
      @starting-style {
        opacity: 0;
      }
      @layer components {
        padding: 2rem;
        @apply rounded-lg;
      }
      @layer {
        border: 1px solid black;
        @apply flex;
      }
    }
    """
    rule = parse_css(css).nodes[0]
    assert isinstance(rule, CSSRule)
    assert rule.declarations == (("color", "red"),)
    assert len(rule.children) == 7

    media, supports, container, scope, starting, named_layer, anon_layer = rule.children
    assert isinstance(media, AtRule)
    assert media.name == "media"
    assert media.children[0] == CSSRule("&", (("color", "blue"),))
    assert media.children[1] == ApplyDirective(("p-4",))
    assert isinstance(media.children[2], CSSRule)
    assert media.children[2].selector == "&:hover"
    assert media.children[2].declarations == (("color", "green"),)

    assert isinstance(supports, AtRule)
    assert supports.name == "supports"
    assert supports.children == (CSSRule("&", (("display", "grid"),)), ApplyDirective(("gap-2",)))

    assert isinstance(container, AtRule)
    assert container.name == "container"
    assert container.children == (CSSRule("&", (("padding", "1rem"),)),)

    assert isinstance(scope, AtRule)
    assert scope.name == "scope"
    assert scope.children == (CSSRule("&", (("margin", "0"),)),)

    assert isinstance(starting, AtRule)
    assert starting.name == "starting-style"
    assert starting.children == (CSSRule("&", (("opacity", "0"),)),)

    assert isinstance(named_layer, LayerBlock)
    assert named_layer.name == "components"
    assert named_layer.body == (
        CSSRule("&", (("padding", "2rem"),)),
        ApplyDirective(("rounded-lg",)),
    )

    assert isinstance(anon_layer, LayerBlock)
    assert anon_layer.name == ""
    assert anon_layer.body == (
        CSSRule("&", (("border", "1px solid black"),)),
        ApplyDirective(("flex",)),
    )


def test_source_inline_huge_int_ranges_and_char_budget() -> None:
    huge_inputs = (
        "{" + "9" * 5000 + ".." + "9" * 5000 + "}",
        "{" + "0" * 5000 + "..1}",
        "{1..2.." + "1" * 4301 + "}",
    )
    for expr in huge_inputs:
        with pytest.raises(CSSParseError, match="max length"):
            expand_source_inline(expr)
        with pytest.raises(CSSParseError, match="max length"):
            parse_css(f'@source inline("{expr}");')

    # Even if max_token_len exceeds Python's 4300-digit int conversion cap, raise CSSParseError.
    with pytest.raises(CSSParseError, match="integer conversion limit"):
        expand_source_inline("{" + "9" * 5000 + "..1}", max_token_len=5001)

    # Incremental total character budget triggers inside wide brace groups before allocation.
    with pytest.raises(CSSParseError, match="total character budget"):
        expand_source_inline("{" + ",".join("a" * 10 for _ in range(20)) + "}", max_total_chars=50)

    # Quoted backslashes inside brackets keep quotes balanced.
    assert expand_source_inline(r"content-['a\\']{,hover}") == (
        r"content-['a\\']",
        r"content-['a\\']hover",
    )
    assert expand_source_inline(r'content-["a\\"]{c,d}') == (
        r'content-["a\\"]c',
        r'content-["a\\"]d',
    )


def test_escaped_url_tokens_and_directive_keywords() -> None:
    css = (
        r"@import \75 rl(foo.css);"
        "\n"
        r"@import \75\72\6c (bar.css);"
        "\n"
        r'@import \75 rl("baz.css");'
        "\n"
        r'@import "pywind" \6c ayer \69 mportant source(\6e one) prefix(\74w);'
        "\n"
        r'@import "https://cdn.example.com/x.css" layer(\61.b);'
        "\n"
        r'@source \6e ot "./skip";'
        "\n"
        r"@theme \69 nline { --a: 1px; }"
    )
    sheet = parse_css(css)
    assert sheet.imports[0].target == "foo.css"
    assert sheet.imports[1].target == "bar.css"
    assert sheet.imports[2].target == "baz.css"
    assert sheet.imports[3].options == {
        "layer": True,
        "important": True,
        "source": "none",
        "prefix": "tw",
    }
    assert sheet.imports[4].options == {"layer": "a.b"}
    assert sheet.sources == (SourceDirective(path="./skip", negated=True, inline=None),)
    assert sheet.themes[0].flags == frozenset({"inline"})


def test_custom_property_braces_and_theme_wildcard_validation() -> None:
    css = """
    .a { --foo: { color: red; }; }
    .b { --foo: {}; }
    div { color: red; --foo: { a: b; }; }
    @theme { --color-*: initial /* reset */; --tpl: "{a: b}"; --semi: ";"; }
    """
    sheet = parse_css(css)
    rule_a, rule_b, rule_div, theme = sheet.nodes
    assert isinstance(rule_a, CSSRule)
    assert rule_a.declarations == (("--foo", "{ color: red; }"),)
    assert rule_a.children == ()
    assert isinstance(rule_b, CSSRule)
    assert rule_b.declarations == (("--foo", "{}"),)
    assert isinstance(rule_div, CSSRule)
    assert rule_div.declarations == (("color", "red"), ("--foo", "{ a: b; }"))
    assert isinstance(theme, ThemeBlock)
    assert theme.variables == (
        ("--color-*", "initial"),
        ("--tpl", '"{a: b}"'),
        ("--semi", '";"'),
    )

    for bad_css, pattern in (
        ("@theme { --a: { color: red; }; }", "Forbidden token '\\{'"),
        ("@theme { --x: { <style> }; }", "Forbidden token '\\{'"),
        ("@theme { --color-*: red; }", "can only be set to 'initial'"),
        ("@theme { --*: blue; }", "can only be set to 'initial'"),
        ("@theme { --color-*: ; }", "can only be set to 'initial'"),
        ("@theme { --foo { color: red; } }", "Style rules are not allowed inside @theme"),
        ("\x00\x00 { color: red; }", "replacement character"),
        ('@import "ext.css" source("./a");', "Framework-only"),
        ('@import "ext.css" prefix(tw);', "Framework-only"),
        ('@import "ext.css" important;', "Framework-only"),
        ('@import "pywind" layer(a/*c*/.b);', "Comments are not allowed"),
        ("@layer a/*c*/.b;", r"Unexpected token '\.'"),
    ):
        err = _assert_parse_error_pos(bad_css, pattern)
        assert err.line == 1


def test_comment_ident_separation() -> None:
    sheet = parse_css(
        "div/*x*/span { color: red; }\n"
        "a/*x*/#b { color: blue; }\n"
        ".c { @variant /*lead*/dark/*trail*/ { color: green; } @apply px-4/*c*/py-2; }"
    )
    r0, r1, r2 = sheet.nodes
    assert isinstance(r0, CSSRule)
    assert r0.selector == "div span"
    assert isinstance(r1, CSSRule)
    assert r1.selector == "a#b"
    assert isinstance(r2, CSSRule)
    assert isinstance(r2.children[0], VariantDirective)
    assert r2.children[0].name == "dark"
    assert r2.applies == (ApplyDirective(("px-4", "py-2")),)

    with pytest.raises(CSSParseError, match="cannot contain whitespace or comments"):
        parse_css(".c { @variant hover/*c*/focus { color: green; } }")
    with pytest.raises(CSSParseError, match="Invalid property name 'col or'"):
        parse_css(".a { col/*c*/or: red; }")


def test_deep_nested_media_200kb_linear_scaling() -> None:
    unit = "a { color: red; }\n"
    inner = unit * (200_000 // len(unit))
    wrapped = "@media (min-width: 1px) {\n" * 63 + inner + "}" * 63

    t0 = time.perf_counter()
    flat_sheet = parse_css(inner)
    t_flat = time.perf_counter() - t0

    t1 = time.perf_counter()
    nested_sheet = parse_css(wrapped)
    t_nested = time.perf_counter() - t1

    assert len(flat_sheet.nodes) == len(inner.splitlines())
    root_media = nested_sheet.nodes[0]
    assert isinstance(root_media, AtRule)
    assert root_media.name == "media"
    assert isinstance(root_media.children[0], AtRule)
    assert root_media.children[0].body == ""
    # Nested 63x @media must stay close to flat parsing (no O(depth * N) slowdown).
    assert t_nested < max(t_flat * 1.8, 1.0)


# ---------------------------------------------------------------------------
# Iteration-3 regression tests
# ---------------------------------------------------------------------------


def test_theme_value_token_security_and_trailing_backslash() -> None:
    valid_sheet = parse_css(
        '@theme { --q: "{a: b}"; --s: ";"; --ok: "a\\nb"; '
        "--c: /* a\nb */ red; --esc: foo\\\\/* ok */; --semi-esc: foo\\;; "
        "--u: url(https://example.com/a.png); }"
    )
    assert len(valid_sheet.themes[0].variables) == 7
    assert valid_sheet.themes[0].variables[5] == ("--semi-esc", r"foo\;")

    for bad_css, pattern in (
        ("@theme { --a: { color: red; }; }", "Forbidden token '\\{'"),
        ("@theme { --x: { <style> }; }", "Forbidden token '\\{'"),
        ("@theme { --foo: {}; }", "Forbidden token '\\{'"),
        ("@theme { --foo: red { a: 1 }; }", "Forbidden token '\\{'"),
        ("@theme { --foo: fn({ a: 1 }); }", "Forbidden token '\\{'"),
        ("@theme { --foo: { color: red; } }", "Forbidden token '\\{'"),
        ("@theme { --x: (a; b); }", "Forbidden token ';'"),
        ('@theme { --x: "</style>"; }', "Forbidden '<' or '>'"),
        ("@theme { --x: /* </style> */ red; }", "Forbidden '<' or '>'"),
        ("@theme { --x: url(data:image/svg+xml,<svg></svg>); }", "Forbidden '<' or '>'"),
        ("@theme { --x: foo\\\n; }", "Trailing unescaped backslash"),
        ("@theme { --x: foo\\\r\n; }", "Trailing unescaped backslash"),
        ("@theme { --x: foo\\\f; }", "Trailing unescaped backslash"),
    ):
        _assert_parse_error_pos(bad_css, pattern)


def test_escaped_custom_props_and_theme_wildcards() -> None:
    rule = parse_css(r".a { \2d\2d foo: { color: red; }; }").nodes[0]
    assert isinstance(rule, CSSRule)
    assert rule.declarations == ((r"\2d\2d foo", "{ color: red; }"),)
    assert rule.children == ()

    empty_rule = parse_css(r".a { \2d\2d foo:; }").nodes[0]
    assert isinstance(empty_rule, CSSRule)
    assert empty_rule.declarations == ((r"\2d\2d foo", ""),)

    esc_rule = parse_css(r".a { \63 olor: red; \2d\2d bar/*c*/: 1; }").nodes[0]
    assert isinstance(esc_rule, CSSRule)
    assert esc_rule.declarations == ((r"\63 olor", "red"), (r"\2d\2d bar", "1"))

    _assert_parse_error_pos(r".a { \63 olor:; }", "Empty value for property")
    _assert_parse_error_pos(".a { 123: red; }", "Invalid property name '123'")

    theme_sheet = parse_css(r"@theme { \2d\2d foo: 1; }")
    assert theme_sheet.themes[0].variables == (("--foo", "1"),)

    reset_sheet = parse_css(
        r"@theme { --color-*: \69 nitial; } "
        r"@theme { \2d\2d font\2d*: \49 nitial /*c*/; }"
    )
    assert reset_sheet.themes[0].variables == (("--color-*", "initial"),)
    assert reset_sheet.themes[1].variables == (("--font-*", "initial"),)
    loaded = Theme.from_stylesheet(reset_sheet)
    assert loaded.has_namespace_reset("color") is True
    assert loaded.has_namespace_reset("font") is True

    for bad_css, pattern in (
        (r"@theme { \2d\2d foo: { color: red; }; }", "Forbidden token '\\{'"),
        (r"@theme { \2d\2d foo { color: red; } }", "Style rules are not allowed"),
        (r"@theme { --foo\2a: initial; }", "Invalid @theme wildcard token"),
        (r'@theme { --color-*: "initial"; }', "can only be set to 'initial'"),
        (r"@theme { --color-*: init/*c*/ial; }", "can only be set to 'initial'"),
        (r"@theme { --color-*: \69 nitial !important; }", "can only be set to 'initial'"),
        (r"@theme { \2d foo: 1; }", "Only custom properties"),
    ):
        _assert_parse_error_pos(bad_css, pattern)


def test_non_framework_import_trailing_options_and_cascade_order() -> None:
    valid = parse_css(
        '@import "a.css" layer(base) supports(display: grid) screen;\n'
        '@import "b.css" layer supports(display: grid) screen and (min-width: 40rem), print;\n'
        '@import "c.css" not (supports(display: grid));\n'
        '@import "d.css" screen/*c*/and (color);'
    )
    assert valid.imports[0].options == {
        "layer": "base",
        "supports": "display: grid",
        "media": "screen",
    }
    assert valid.imports[1].options == {
        "layer": True,
        "supports": "display: grid",
        "media": "screen and (min-width: 40rem), print",
    }
    assert valid.imports[2].options == {"media": "not (supports(display: grid))"}
    assert valid.imports[3].options == {"media": "screen and (color)"}

    for bad_css, pattern in (
        ('@import "ext.css" screen source("./a") prefix(tw) important;', "Framework-only"),
        ('@import "ext.css" screen prefix(tw);', "Framework-only"),
        (r'@import "ext.css" (min-width: 1px) \69 mportant;', "Framework-only"),
        (r'@import "ext.css" screen and (color) \73 ource("./a");', "Framework-only"),
        ('@import "ext.css" supports(display: grid) layer(base);', "Invalid @import option order"),
        ('@import "ext.css" supports(display: grid) layer;', "Invalid @import option order"),
        ('@import "ext.css" screen layer(base);', "Invalid @import option order"),
        ('@import "ext.css" screen layer;', "Invalid @import option order"),
        ('@import "ext.css" screen supports(display: grid);', "Invalid @import option order"),
    ):
        _assert_parse_error_pos(bad_css, pattern)


def test_alternating_media_and_rule_clears_inner_body() -> None:
    payload = "a { color: red; }\n" * 200
    wrapped = "@media (min-width: 1px) {\n  a {\n" * 31 + payload + "  }\n}" * 31
    sheet = parse_css(wrapped)
    outer_media = sheet.nodes[0]
    assert isinstance(outer_media, AtRule)
    assert outer_media.name == "media"
    assert outer_media.body != ""

    cur = outer_media
    inner_media_count = 0
    while cur.children and isinstance(cur.children[0], CSSRule):
        rule = cur.children[0]
        if rule.children and isinstance(rule.children[0], AtRule):
            nxt = rule.children[0]
            assert nxt.body == ""
            cur = nxt
            inner_media_count += 1
        else:
            break
    assert inner_media_count == 30

    top_rule = parse_css(".a { @media (min-width: 1px) { @media (hover: hover) { color: red; } } }")
    r_node = top_rule.nodes[0]
    assert isinstance(r_node, CSSRule)
    m_outer = r_node.children[0]
    assert isinstance(m_outer, AtRule)
    assert m_outer.body != ""
    m_inner = m_outer.children[0]
    assert isinstance(m_inner, AtRule)
    assert m_inner.body == ""


def test_layer_escapes_nesting_variant_comments_and_inline_budgets() -> None:
    # Single space terminates hex escape `\61`, so `\61 .b` decodes cleanly to `a.b`.
    esc_layer = parse_css(r"@layer \61.\62; @layer \61 .b; @layer \61.\62 { a { color: red; } }")
    assert esc_layer.layer_orders == (
        LayerOrderDirective(("a.b",)),
        LayerOrderDirective(("a.b",)),
    )
    assert isinstance(esc_layer.nodes[2], LayerBlock)
    assert esc_layer.nodes[2].name == "a.b"

    # Valid Cascade L5 sub-layer ordering inside @layer remains allowed.
    sub_layer = parse_css("@layer outer { @layer a, b; }")
    assert isinstance(sub_layer.nodes[0], LayerBlock)
    assert sub_layer.nodes[0].body == (LayerOrderDirective(("a", "b")),)

    for bad_css, pattern in (
        (r"@layer \61  .b;", r"Unexpected token '\.'"),
        ("@utility foo { @layer a, b; }", "not allowed inside a rule"),
        ("@custom-variant foo { @layer a, b; @slot; }", "not allowed inside a rule"),
        ("@media (min-width: 1px) { @layer a, b; }", "not allowed inside a rule"),
        ("@layer outer { @media (min-width: 1px) { @layer a, b; } }", "not allowed inside a rule"),
        (".a { @variant hover/*c*/focus { color: red; } }", "whitespace or comments"),
        (".a { @variant data/*c*/-[open] { color: red; } }", "whitespace or comments"),
    ):
        _assert_parse_error_pos(bad_css, pattern)

    # Comment inside brackets (depth >= 1) in @variant remains valid.
    var_ok = parse_css(".a { @variant data-[a/*c*/b] { color: red; } }")
    assert isinstance(var_ok.nodes[0], CSSRule)
    assert isinstance(var_ok.nodes[0].children[0], VariantDirective)
    assert var_ok.nodes[0].children[0].name == "data-[a b]"

    # Incremental wide-brace budgets fail fast without false positives.
    wide_chars = "{" + ",".join("a" * 512 for _ in range(10_000)) + "}"
    with pytest.raises(CSSParseError, match="total character budget"):
        expand_source_inline(wide_chars)
    wide_empty = "{" + "," * 100_000 + "}"
    with pytest.raises(CSSParseError, match="max results"):
        expand_source_inline(wide_empty)
    assert expand_source_inline("{" + "0" * 512 + "..1}", max_total_chars=10) == ("0", "1")
    assert expand_source_inline("{a{,},b{,}}", max_total_chars=4) == ("a", "b")
    assert expand_source_inline(r"{a\,b,c}", max_total_chars=4) == ("a,b", "c")


@pytest.mark.parametrize(
    "esc",
    [
        r"\3c ",
        r"\3e ",
        r"\3b ",
        r"\7b ",
        r"\7d ",
        r"\3a ",
        r"\2f\2a ",
        r"\2a\2f ",
        r"\22 ",
        r"\27 ",
        r"\5c ",
        r"\28 ",
        r"\29 ",
        r"\20 ",
        r"\a ",
        r"\c ",
        r"\d ",
    ],
)
def test_it4_decoded_escape_ident_validation(esc: str) -> None:
    _assert_parse_error_pos(f"@theme {{ --foo{esc}: red; }}", "Forbidden character")
    _assert_parse_error_pos(rf"@layer \61{esc};", "Forbidden character")
    _assert_parse_error_pos(rf"@layer a.\61{esc};", "Forbidden character")
    _assert_parse_error_pos(rf"@layer \61{esc} {{ .a {{ color: red; }} }}", "Forbidden character")
    _assert_parse_error_pos(rf'@import "ext.css" layer(a{esc});', "Forbidden character")
    _assert_parse_error_pos(rf'@import "ext.css" layer(a.b{esc});', "Forbidden character")
    _assert_parse_error_pos(rf'@import "pywind" prefix(a{esc});', "Forbidden character")


def test_it4_ident_escapes_wildcards_source_and_keyframes() -> None:
    # Escaped '*' in @theme names is rejected with preserved wildcard message.
    for bad_wc in (
        r"@theme { --\2a: initial; }",
        r"@theme { --color-\2a: initial; }",
        r"@theme { --foo\2a: initial; }",
        r"@theme { --\2a: \69 nitial; }",
    ):
        _assert_parse_error_pos(bad_wc, "Invalid @theme wildcard token")
    _assert_parse_error_pos(r"@theme { --foo\2a\2f x: red; }", "Forbidden character '\\*'")
    _assert_parse_error_pos(r"@theme { --foo\2f\2a x: red; }", "Forbidden character '/'")

    # Valid Unicode and escaped idents remain allowed.
    ok_sheet = parse_css(
        r"@theme { --café: #f00; \2d\2d foo: 1; \2d\2d font\2d*: \49 nitial; }"
        r"@layer café.base;"
        r'@import "pywind" source("./app");'
        r'@import "pywind" source("C:\\src\\app");'
        r'@import "ext.css" layer(\61.\62);'
        r'@import "pywind" prefix(\74w);'
    )
    assert ok_sheet.themes[0].variables == (
        ("--café", "#f00"),
        ("--foo", "1"),
        ("--font-*", "initial"),
    )
    assert ok_sheet.imports[0].options == {"source": "./app"}
    assert ok_sheet.imports[1].options == {"source": r"C:\src\app"}
    assert ok_sheet.imports[2].options == {"layer": "a.b"}
    assert ok_sheet.imports[3].options == {"prefix": "tw"}

    # Control / angle-bracket escapes rejected in @import source(...).
    for bad_src in (
        r'@import "pywind" source("\3c");',
        r'@import "pywind" source("\3e");',
        r'@import "pywind" source("a\a b");',
        r'@import "pywind" source("a\1b b");',
        r'@import "pywind" source("a\7f b");',
    ):
        _assert_parse_error_pos(bad_src, "Forbidden character")

    # @keyframes names and body tokens rejected both inside @theme and at top level.
    for kf_css, pattern in (
        ('@keyframes "</style>" { from { opacity: 0; } }', "Forbidden character"),
        (r"@keyframes \3c\2f style\3e { from { opacity: 0; } }", "Forbidden character"),
        ('@keyframes "a;b" { from { opacity: 0; } }', "Forbidden character"),
        ('@keyframes "a/*b" { from { opacity: 0; } }', "Forbidden character"),
        (
            '@keyframes k { from { content: "</style><script>alert(1)</script>"; } }',
            "Forbidden '<' or '>'",
        ),
        ("@keyframes k { from { /* </style> */ color: red; } }", "Forbidden '<' or '>'"),
        ("@keyframes k { from { /*! </style> */ color: red; } }", "Forbidden '<' or '>'"),
        ('@keyframes k { "<style>" { opacity: 0; } }', "Forbidden '<' or '>'"),
        ("@keyframes k { from { background: url(a\n); } }", "Forbidden newline in url"),
        ("@keyframes k { from { content: foo\\\n; } }", "Trailing unescaped backslash"),
        ("@keyframes k { from { content: foo\\\n} }", "Trailing unescaped backslash"),
        ("@keyframes k { from { --x: { color: red; }; } }", "Forbidden token '\\{'"),
        ("@keyframes k { from { --x: fn(a; b); } }", "Forbidden token ';'"),
        ("@keyframes k { from { &:hover {} } }", "not allowed inside @keyframes"),
    ):
        _assert_parse_error_pos(kf_css, pattern)
        if "not allowed inside @keyframes" not in pattern:
            _assert_parse_error_pos(f"@theme {{ {kf_css} }}", pattern)

    # All 4 default keyframes still parse cleanly and keep identical raw formatting.
    for kf_name, kf_text in DEFAULT_KEYFRAMES.items():
        kf_sheet = parse_css(f"@theme {{ {kf_text} }}")
        assert kf_sheet.themes[0].keyframes[0].name == kf_name
        assert kf_sheet.themes[0].keyframes[0].rules


def test_it4_source_inline_memory_and_boundary_guards() -> None:
    def _measure_error(expr: str, pattern: str, max_ratio: float) -> None:
        tracemalloc.start()
        tracemalloc.reset_peak()
        try:
            with pytest.raises(CSSParseError, match=pattern):
                expand_source_inline(expr)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < max(len(expr) * max_ratio, 512 * 1024), f"peak={peak} len={len(expr)}"

    _measure_error("x" * 2_000_000, "max length", 2.5)
    _measure_error("{" + "x" * 500_000 + "}", "max length", 2.5)
    _measure_error("{" + "x" * 2_000_000 + "}", "max length", 2.5)
    _measure_error("{" + "x" * 500_000 + ",y}", "max length", 2.5)
    _measure_error("{" + "0" * 500_000 + "..1}", "max length", 2.5)
    _measure_error("{{" + "x" * 500_000 + "}}", "max length", 3.5)

    # Direct _expand_segment() coverage for nested/EOF and numeric range checks.
    budget = _Budget(
        max_results=10_000,
        max_depth=16,
        max_token_len=512,
        max_total_chars=512_000,
        line=1,
        column=1,
        source="t.css",
    )
    tracemalloc.start()
    tracemalloc.reset_peak()
    try:
        with pytest.raises(CSSParseError, match="max length"):
            _expand_segment("x" * 500_000, 0, budget)
        _, direct_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert direct_peak < 512 * 1024

    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("x" * 513)
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("{" + "0" * 512 + "..1,y}")
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline(r"{" + r"\a" * 300 + r"}")
    with pytest.raises(CSSParseError, match="numeric range literal exceeds max length"):
        expand_source_inline("{" + "0" * 1000 + ".." + "0" * 1000 + "}")
    with pytest.raises(CSSParseError, match="numeric range literal exceeds max length"):
        _expand_segment(
            "{" + "0" * 1000 + ".." + "0" * 1000 + "}",
            0,
            _Budget(10_000, 16, 512, 512_000, 1, 1, None),
        )
    with pytest.raises(CSSParseError, match="total character budget"):
        expand_source_inline("{" + "a" * 500 + "," + "b" * 500 + "}", max_total_chars=600)
    with pytest.raises(CSSParseError, match="total character budget"):
        _expand_segment(
            "{" + "a" * 500 + "," + "b" * 500 + "}",
            0,
            _Budget(10_000, 16, 512, 600, 1, 1, None),
        )
    with pytest.raises(CSSParseError, match="total character budget"):
        _expand_segment("abcdef", 0, _Budget(10_000, 16, 512, 4, 1, 1, None))
    with pytest.raises(CSSParseError, match="total character budget"):
        _expand_segment(r"\a\b\c", 0, _Budget(10_000, 16, 512, 4, 1, 1, None))

    # Zero false positives on valid exact boundaries, escapes, brackets, and leading-zero ranges.
    assert expand_source_inline("x" * 512) == ("x" * 512,)
    assert expand_source_inline("{" + "x" * 512 + "}") == ("x" * 512,)
    assert expand_source_inline("a" * 512 + "{,}") == ("a" * 512,)
    assert expand_source_inline(r"\{" * 512) == ("{" * 512,)
    assert expand_source_inline(r"{" + r"\{" * 512 + r"}") == ("{" * 512,)
    big_zero_range = "{" + "0" * 512 + ".." + "0" * 512 + "..1}"
    assert expand_source_inline(big_zero_range, max_total_chars=10) == ("0",)
    assert len(expand_source_inline(("a" * 512 + " ") * 20)) == 1
    assert expand_source_inline("{[a,b]," + "c" * 500 + "}") == ("[a,b]", "c" * 500)
    assert expand_source_inline("]a") == ("]a",)
    assert expand_source_inline(r"[a'b'] {['x',y],z}") == ("[a'b']", "['x',y]", "z")


def test_it5_source_inline_braces_in_brackets_and_nested_depth_bounds() -> None:
    # Literal braces inside [...] must not stall or OOM _expand_segment().
    assert expand_source_inline("a[{b}]") == ("a[{b}]",)
    assert expand_source_inline("content-[{a,b}]") == ("content-[{a,b}]",)
    assert expand_source_inline("data-[x={1}]:flex") == ("data-[x={1}]:flex",)
    assert expand_source_inline("[{]") == ("[{]",)
    assert expand_source_inline("[{a}]") == ("[{a}]",)
    assert expand_source_inline("[{'a'}]") == ("[{'a'}]",)
    assert expand_source_inline("[{a}b{c}]") == ("[{a}b{c}]",)
    assert expand_source_inline(r"a[{b\]c}]") == (r"a[{b\]c}]",)
    assert expand_source_inline("{[a,{b}],c}") == ("[a,{b}]", "c")
    assert expand_source_inline(r'a[{"b"}]') == (r'a[{"b"}]',)
    sheet = parse_css('@source inline("[{a}]");')
    assert sheet.sources == (SourceDirective(path=None, negated=False, inline="[{a}]"),)

    # All brace depths (2..max_depth) fail fast in _split_inline_words() with tiny peak memory.
    def _measure_inline_error(expr: str, pattern: str, max_peak_bytes: int) -> None:
        tracemalloc.start()
        tracemalloc.reset_peak()
        try:
            with pytest.raises(CSSParseError, match=pattern):
                expand_source_inline(expr)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak <= max_peak_bytes, f"peak={peak} max={max_peak_bytes} len={len(expr)}"

    _measure_inline_error("{" * 15 + "x" * 500_000 + "}" * 15, "max length", 64 * 1024)
    _measure_inline_error("{" * 16 + "x" * 500_000 + "}" * 16, "max length", 64 * 1024)
    _measure_inline_error("{" * 16 + "x" * 2_000_000 + "}" * 16, "max length", 64 * 1024)
    _measure_inline_error("{" * 16 + "," * 50_000 + "}" * 16, "max results", 64 * 1024)
    _measure_inline_error("{" * 16 + "0" * 500_000 + "}" * 16, "max length", 64 * 1024)
    _measure_inline_error(
        "{" * 16 + "0" * 1000 + ".." + "0" * 1000 + "}" * 16,
        "numeric range literal exceeds max length",
        64 * 1024,
    )

    css_d16 = '@source inline("' + "{" * 16 + "x" * 500_000 + "}" * 16 + '");'
    tracemalloc.start()
    tracemalloc.reset_peak()
    try:
        with pytest.raises(CSSParseError, match="max length"):
            parse_css(css_d16, source="d16.css")
        _, parse_peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert parse_peak < len(css_d16) * 4, f"parse_peak={parse_peak} len={len(css_d16)}"

    # Exact depth, digit-only, nested-range, and propagated min-length boundaries.
    assert expand_source_inline("{" * 16 + "a" + "}" * 16) == ("a",)
    with pytest.raises(CSSParseError, match="max depth"):
        expand_source_inline("{" * 17 + "a" + "}" * 17)
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("{" + "0" * 513 + "}")
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("{" + "a" * 512 + "{b}}")
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("a" * 512 + "{b}")
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("{" + "a" * 512 + "}{" + "b" * 512 + "}")
    with pytest.raises(CSSParseError, match="max length"):
        expand_source_inline("x" * 512 + "{0..9}")
    assert expand_source_inline("{{" + "0" * 512 + ".." + "0" * 512 + "..1},y}") == ("0", "y")
    assert expand_source_inline("{abc,de,f}") == ("abc", "de", "f")
    assert expand_source_inline("{f,de,abc}") == ("f", "de", "abc")
    assert expand_source_inline("{a{b,c},d}") == ("ab", "ac", "d")
    assert expand_source_inline("{{[a'\\x'b],c}}") == ("[a'\\x'b]", "c")
    assert expand_source_inline(r"{{a\b}}") == (r"a\b",)
    assert expand_source_inline("{" + "0" * 512 + "{,}}") == ("0" * 512,)


def test_m8a_hex_escape_double_space_and_inline_early_budget() -> None:
    from pywind.css_parser import _ends_with_unterminated_hex_escape

    assert _ends_with_unterminated_hex_escape(r"\32") is True
    assert _ends_with_unterminated_hex_escape(r"\\32") is False
    assert _ends_with_unterminated_hex_escape(r"\32abcdef") is False
    assert _ends_with_unterminated_hex_escape(r"\32 ") is False

    sheet_cmt = parse_css(r".\32/*c*/ /*! keep */ .z { color: red; }")
    assert sheet_cmt.nodes[0].selector == r".\32  .z"

    sheet_digit = parse_css(r".\32/*c*/0 { color: red; }")
    assert sheet_digit.nodes[0].selector == r".\32  0"

    with pytest.raises(CSSParseError, match="max results"):
        expand_source_inline("{,} " * 10_000)


def test_m8a_iter5_backslash_newline_and_ident_dash_comment_sep() -> None:
    # N2: lone backslash DELIM followed by escaped newline emits '\n' instead of '\ '.
    for raw_val, expected in (
        ("calc(10px - \\\r\ncalc(1+2))", "calc(10px - \\\ncalc(1+2))"),
        ("calc(10px - \\\ncalc(1+2))", "calc(10px - \\\ncalc(1+2))"),
        ("calc(10px - \\\r\n(1+2))", "calc(10px - \\\n(1+2))"),
        ("calc(10px - \\\f(1+2))", "calc(10px - \\\n(1+2))"),
        ("calc(10px - \\\r(1+2))", "calc(10px - \\\n(1+2))"),
        ("calc(10px-\\\r\n1+2)", "calc(10px-\\\n1+2)"),
        ("calc(10px\\\r\n+2)", "calc(10px\\\n+2)"),
        ("calc(10px - \\\\\r\ncalc(1+2))", "calc(10px - \\\\ calc(1+2))"),
        ("calc(10px - \\\\\\\r\ncalc(1+2))", "calc(10px - \\\\\\\ncalc(1+2))"),
    ):
        sheet = parse_css(f".a {{ width: {raw_val}; }}")
        rule = sheet.nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.declarations == (("width", expected),), raw_val

    # N3: IDENT + dropped comment(s) + DELIM('-') preserves separator;
    # compound/combinator selectors stay compact.
    for raw_val, expected in (
        ("calc(foo-e/*c*/-(1+2))", "calc(foo-e -(1+2))"),
        ("calc(foo/*c*/-(1+2))", "calc(foo -(1+2))"),
        ("calc(foo-e/*c*//*d*/-(1+2))", "calc(foo-e -(1+2))"),
        ("calc(foo-e/*c*/-/*d*/(1+2))", "calc(foo-e -(1+2))"),
    ):
        sheet = parse_css(f".a {{ width: {raw_val}; }}")
        rule = sheet.nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.declarations == (("width", expected),), raw_val

    for sel_css, expected_sel in (
        (".a/*c*/.b { color: red; }", ".a.b"),
        (".a/*c*/>.b { color: red; }", ".a>.b"),
        ("div/*c*/.a { color: red; }", "div.a"),
        (".a/*c*/:hover { color: red; }", ".a:hover"),
    ):
        sheet = parse_css(sel_css)
        rule = sheet.nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.selector == expected_sel, sel_css

    _assert_parse_error_pos(".a { foo/*c*/-: red; }", "Invalid property name 'foo -'")


def test_m8a_iter6_delim_and_colon_comment_separation() -> None:
    # N3b: prevent dropped comments from pasting '/' + '*' into '/*' or merging
    # attribute matchers, media comparisons, pseudo-elements, and DELIM prefixes.
    for raw_val, expected in (
        ("//*c*/*", "/ *"),
        ("calc(10px//*c*/*2)", "calc(10px/ *2)"),
        ('//*c*/* "*/" red', '/ * "*/" red'),
        ("//*c*/* url(a*/b)", "/ * url(a*/b)"),
        ("//*c*//*d*/*", "/ *"),
        ("-/*c*/foo", "- foo"),
        ("-/*c*/2", "- 2"),
        ("-/*c*/2px", "- 2px"),
        ("-/*c*/50%", "- 50%"),
        ("-/*c*/-2", "- -2"),
        ("-/*c*/.5", "- .5"),
        ("-/*c*/calc(1+2)", "- calc(1+2)"),
        ("calc(10px - -/*c*/calc(1+2))", "calc(10px - - calc(1+2))"),
        ("+/*c*/2", "+ 2"),
        ("+/*c*/.5", "+ .5"),
        ("./*c*/5", ". 5"),
        ("#/*c*/fff", "# fff"),
        ("#/*c*/123", "# 123"),
        ("@/*c*/media", "@ media"),
    ):
        sheet = parse_css(f".a {{ --x: {raw_val}; }}")
        rule = sheet.nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.declarations == (("--x", expected),), raw_val

    theme_sheet = parse_css("@theme { --x: //*c*/*; }")
    assert theme_sheet.themes[0].variables == (("--x", "/ *"),)

    for sel_css, expected_sel in (
        ('.a[data-x~/*c*/="a"] { color: red; }', '.a[data-x~ ="a"]'),
        ('.a[data-x|/*c*/="a"] { color: red; }', '.a[data-x| ="a"]'),
        ('.a[data-x^/*c*/="a"] { color: red; }', '.a[data-x^ ="a"]'),
        ('.a[data-x$/*c*/="a"] { color: red; }', '.a[data-x$ ="a"]'),
        ('.a[data-x*/*c*/="a"] { color: red; }', '.a[data-x* ="a"]'),
        (".a |/*c*/| .b { color: red; }", ".a | | .b"),
        (".a :/*c*/:before { color: red; }", ".a : :before"),
        (".a/*c*/.b { color: red; }", ".a.b"),
        (".a/*c*/>.b { color: red; }", ".a>.b"),
        ("div/*c*/.a { color: red; }", "div.a"),
    ):
        sheet = parse_css(sel_css)
        rule = sheet.nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.selector == expected_sel, sel_css

    media_sheet = parse_css("@media (width >/*c*/= 10px) { .a { color: red; } }")
    media_node = media_sheet.nodes[0]
    assert isinstance(media_node, AtRule)
    assert media_node.params == "(width > = 10px)"


def test_m8a_iter7_cartesian_token_pair_comment_separation() -> None:
    from pywind.css_parser import _normalize_tokens_text, _preprocess_css, _tokenize, _TokenKind

    reps: list[str] = [
        "@media",
        r"@\32",
        "@-a",
        "@--",
        "foo",
        "a",
        "--",
        "-a",
        "url",
        r"\32",
        "e",
        "a-",
        "foo--",
        "calc(",
        "url(",
        r"\75rl(",
        '"s"',
        "'s'",
        "url(a)",
        "#abc",
        r"#\32",
        "#1",
        "#--",
        "#-",
        "10",
        "10.5",
        "10.55",
        ".5",
        "+2",
        "-2",
        "-.5",
        "1e",
        "1E",
        "1.5e",
        "1e2",
        "1e23",
        "1e-2",
        "1e-23",
        "1e+2",
        "2px",
        "2n",
        "2ae",
        "2a1",
        "50%",
        r"2\32",
        "2--",
        ":",
        ";",
        ",",
        "{",
        "}",
        "(",
        ")",
        "[",
        "]",
        "-",
        "+",
        ".",
        "/",
        "*",
        "=",
        "~",
        "|",
        "^",
        "$",
        "<",
        ">",
        "!",
        "#",
        "@",
        "%",
        "&",
        "?",
        "\\",
    ]

    closers = {"{": "}", "(": ")", "[": "]"}
    hex_terminated_kinds = {
        _TokenKind.IDENT,
        _TokenKind.AT_KEYWORD,
        _TokenKind.HASH,
        _TokenKind.NUMBER,
    }

    def _sig(text: str) -> list[tuple[_TokenKind, str]]:
        toks = _tokenize(_preprocess_css(text), source=None)
        out: list[tuple[_TokenKind, str]] = []
        for tok in toks:
            if tok.kind in {_TokenKind.WHITESPACE, _TokenKind.COMMENT, _TokenKind.EOF}:
                continue
            val = (
                tok.value[:-1]
                if tok.kind in hex_terminated_kinds and tok.value.endswith(" ")
                else tok.value
            )
            out.append((tok.kind, val))
        return out

    def _wrap_pair(a: str, b: str) -> str | None:
        stack: list[str] = []
        for part in (a, b):
            if part in closers:
                stack.append(closers[part])
            elif part.endswith("(") and not part.endswith(")"):
                stack.append(")")
            elif part in {"}", ")", "]"}:
                if not stack or stack[-1] != part:
                    return None
                stack.pop()
        return f"{a}/*c*/{b}" + "".join(reversed(stack))

    checked = 0
    for a in reps:
        for b in reps:
            wrapped = _wrap_pair(a, b)
            if wrapped is None:
                continue
            try:
                toks = _tokenize(_preprocess_css(wrapped), source=None)
            except CSSParseError:
                continue
            checked += 1
            orig_sig = _sig(wrapped)
            for kw_name, kw in (
                ("sep_comments", {"sep_comments": True}),
                ("sep_ident_comments", {"sep_ident_comments": True}),
            ):
                norm = _normalize_tokens_text(toks[:-1], **kw)
                assert _sig(norm) == orig_sig, (kw_name, a, b, norm)
    assert checked > 4000

    # Ensure sep_ident_comments keeps valid compound selectors and non-merging pairs compact.
    for src, expected in (
        ("./*c*/foo", ".foo"),
        ("div./*c*/foo", "div.foo"),
        ("div/*c*/.a", "div.a"),
        (".a/*c*/.b", ".a.b"),
        (".a/*c*/>.b", ".a>.b"),
        (".a/*c*/:hover", ".a:hover"),
        (".a/*c*/::before", ".a::before"),
        (".a/*c*/[x]", ".a[x]"),
        ("#a/*c*/.b", "#a.b"),
        ("#a/*c*/:hover", "#a:hover"),
        ("#a/*c*/[x]", "#a[x]"),
        ("div/*c*/#a", "div#a"),
        (".a/*c*/#b", ".a#b"),
        ("div/*c*/+p", "div+p"),
        ("div/*c*/~p", "div~p"),
        ("50%/*c*/a", "50%a"),
        ("50%/*c*/-", "50%-"),
        ("2px/*c*/%", "2px%"),
        ("10/*c*/-", "10-"),
        ("10/*c*/- 1", "10- 1"),
        ("10/*c*/.", "10."),
        ("2a1/*c*/%", "2a1%"),
        ("2ae/*c*/+2", "2ae+2"),
        ("10.5/*c*/.5", "10.5.5"),
        ("10/*c*/+2", "10+2"),
        ("10/*c*/-2", "10-2"),
        ("foo/*c*/.5", "foo.5"),
        ("foo/*c*/+2", "foo+2"),
    ):
        toks = _tokenize(_preprocess_css(src), source=None)
        assert _normalize_tokens_text(toks[:-1], sep_ident_comments=True) == expected, src

    # Targeted selector regressions (reviewer_m8_11 #1, F1/F2, N3b-2).
    for sel_css, expected_sel in (
        ("./*c*/foo { color: red; }", ".foo"),
        ("div./*c*/foo { color: red; }", "div.foo"),
        (".a:nth-child(2n/*c*/- 1) { color: red; }", ".a:nth-child(2n - 1)"),
        ("#a/*c*/b { color: red; }", "#a b"),
        (r"#\32/*c*/b { color: red; }", r"#\32  b"),
        ("#a/*c*/-b { color: red; }", "#a -b"),
        ("#abc/*c*/- { color: red; }", "#abc -"),
        ("#abc/*c*/foo { color: red; }", "#abc foo"),
        ("foo/*c*/(1) { color: red; }", "foo (1)"),
        (".a:not/*c*/(.b) { color: red; }", ".a:not (.b)"),
        ("foo/*c*/url(a) { color: red; }", "foo url(a)"),
        ("@/*c*/url(a) { color: red; }", "@ url(a)"),
    ):
        rule = parse_css(sel_css).nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.selector == expected_sel, sel_css

    # Targeted declaration regressions (including 3-token chains and unmatched DELIM).
    for raw_val, expected_val in (
        ("./*c*/foo", ".foo"),
        ("2px/*c*/- 1", "2px - 1"),
        ("1e/*c*/- 1", "1e - 1"),
        ("10px/*c*/-", "10px -"),
        ("10/*c*/%", "10 %"),
        ("#a/*c*/- 1", "#a - 1"),
        ("@media/*c*/foo", "@media foo"),
        ("--/*c*/>", "-- >"),
        ("-/*c*/url(a)", "- url(a)"),
        ("#/*c*/url(a)", "# url(a)"),
        ("@/*c*/url(a)", "@ url(a)"),
        ("!/*c*/important", "!important"),
        ("10/*c*/./*d*/5", "10. 5"),
        ("10e/*c*/+/*d*/2", "10e+ 2"),
        ("10e/*c*/-/*d*/2", "10e - 2"),
        ("@/*c*/-/*d*/a", "@ - a"),
        ("#/*c*/-/*d*/a", "# - a"),
        ("-/*c*/./*d*/5", "-. 5"),
    ):
        rule = parse_css(f".a {{ --x: {raw_val}; }}").nodes[0]
        assert isinstance(rule, CSSRule)
        assert rule.declarations == (("--x", expected_val),), raw_val
