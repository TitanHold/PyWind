"""Unit tests for Tailwind v4.3.5 tokens, preflight, and Theme engine."""

from __future__ import annotations

import hashlib
import time
from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

from pywind.css_parser import (
    CSSRule,
    ImportDirective,
    KeyframesBlock,
    Stylesheet,
    ThemeBlock,
    parse_css,
)
from pywind.errors import CompileError, ConfigError, CSSParseError
from pywind.preflight import (
    PREFLIGHT_CSS,
    _collapse_ws_outside_quotes,
    _resolve_theme_calls,
    _split_first_comma,
    render_preflight,
)
from pywind.theme import (
    AlphaColor,
    FunctionalCall,
    Theme,
    ValueArg,
    _find_matching_paren,
    _format_keyframes_block,
    _split_first_top_level,
    _split_top_level,
    _strip_css_comments,
    extract_css_var_refs,
    find_functional_calls,
    format_opacity,
    parse_default_call,
    parse_modifier_call,
    parse_value_args,
    parse_value_call,
)
from pywind.tokens import (
    BARE_NAMESPACE_VARS,
    COLOR_FAMILIES,
    COLOR_KEYWORDS,
    COLOR_SHADES,
    DEFAULT_KEYFRAMES,
    DEFAULT_THEME_VARS,
    DEPRECATED_NAMESPACES,
    DEPRECATED_THEME_VARS,
    NAMESPACE_PREFIXES,
    split_theme_var,
)

# ---------------------------------------------------------------------------
# Tokens & Preflight invariants
# ---------------------------------------------------------------------------


def test_default_token_inventory_and_immutability() -> None:
    assert len(COLOR_FAMILIES) == 26
    assert len(COLOR_SHADES) == 11
    for family in ("mauve", "olive", "mist", "taupe"):
        assert family in COLOR_FAMILIES
    assert len(DEFAULT_THEME_VARS) == 413
    assert len(DEPRECATED_THEME_VARS) == 6
    assert len(DEFAULT_KEYFRAMES) == 4
    assert frozenset({"max-width"}) == DEPRECATED_NAMESPACES

    for family in COLOR_FAMILIES:
        for shade in COLOR_SHADES:
            val = DEFAULT_THEME_VARS[f"--color-{family}-{shade}"]
            assert val.startswith("oklch("), f"{family}-{shade}: {val}"

    assert DEFAULT_THEME_VARS["--color-black"] == "#000"
    assert DEFAULT_THEME_VARS["--color-white"] == "#fff"
    assert DEFAULT_THEME_VARS["--spacing"] == "0.25rem"
    assert DEFAULT_THEME_VARS["--font-sans"].startswith("-apple-system, BlinkMacSystemFont")
    assert DEFAULT_THEME_VARS["--radius-4xl"] == "2rem"
    assert DEFAULT_THEME_VARS["--shadow-2xs"] == "0 1px rgb(0 0 0 / 0.05)"
    assert DEFAULT_THEME_VARS["--inset-shadow-sm"] == "inset 0 2px 4px rgb(0 0 0 / 0.05)"
    assert DEFAULT_THEME_VARS["--text-shadow-lg"].startswith("0px 1px 2px")
    assert DEFAULT_THEME_VARS["--aspect-video"] == "16 / 9"
    assert DEPRECATED_THEME_VARS["--max-width-prose"] == "65ch"
    assert DEPRECATED_THEME_VARS["--shadow-inner"] == "inset 0 2px 4px 0 rgb(0 0 0 / 0.05)"
    assert dict(COLOR_KEYWORDS) == {
        "transparent": "transparent",
        "current": "currentcolor",
        "inherit": "inherit",
    }

    for mapping in (
        DEFAULT_THEME_VARS,
        DEPRECATED_THEME_VARS,
        DEFAULT_KEYFRAMES,
        COLOR_KEYWORDS,
        BARE_NAMESPACE_VARS,
    ):
        assert isinstance(mapping, MappingProxyType)
        with pytest.raises(TypeError):
            mapping["--mutate"] = "1"  # type: ignore[index]


def test_namespace_prefixes_and_split_theme_var() -> None:
    for i, (p1, _) in enumerate(NAMESPACE_PREFIXES):
        for j, (p2, _) in enumerate(NAMESPACE_PREFIXES):
            if i < j:
                assert len(p1) >= len(p2)
                assert not p2.startswith(p1)

    for key in (*DEFAULT_THEME_VARS, *DEPRECATED_THEME_VARS):
        assert split_theme_var(key) is not None, f"Unclassified: {key}"

    assert split_theme_var("--font-weight-bold") == ("font-weight", "bold", None)
    assert split_theme_var("--font-sans") == ("font", "sans", None)
    assert split_theme_var("--font-sans--font-feature-settings") == (
        "font",
        "sans",
        "font-feature-settings",
    )
    assert split_theme_var("--text-shadow-sm") == ("text-shadow", "sm", None)
    assert split_theme_var("--text-xs") == ("text", "xs", None)
    assert split_theme_var("--text-xs--line-height") == ("text", "xs", "line-height")
    assert split_theme_var("--shadow-md") == ("shadow", "md", None)
    assert split_theme_var("--inset-shadow-sm") == ("inset-shadow", "sm", None)
    assert split_theme_var("--drop-shadow-lg") == ("drop-shadow", "lg", None)
    assert split_theme_var("--shadow") == ("shadow", "", None)
    assert split_theme_var("--spacing") == ("spacing", "", None)
    assert split_theme_var("--spacing-18") == ("spacing", "18", None)
    assert split_theme_var("--max-width-prose") == ("max-width", "prose", None)
    assert split_theme_var("--my-custom-var") is None
    assert split_theme_var("--font-") is None
    assert split_theme_var("--text-xs--") is None
    assert split_theme_var("--text---line-height") is None
    assert split_theme_var("--*") is None
    # Iteration-2 malformed key/segment rejections (R2-L3 & C2).
    for malformed in (
        "",
        "--spacing--foo",
        "--color--red",
        "--color-red-",
        "--color--",
        "--color-*",
        "--color-red-500 ",
        " --color-red-500",
        "--text-xs---foo",
        "--text-xs--line-height--extra",
        "--text-shadow",
        "--font-weight",
        "--text-shadow--foo",
        "--font-weight--bar",
    ):
        assert split_theme_var(malformed) is None, f"Should reject {malformed!r}"


def test_preflight_verbatim_sha_and_rendering() -> None:
    assert (
        hashlib.sha256(PREFLIGHT_CSS.encode("utf-8")).hexdigest()
        == "ace8310eed6dc5568a56fc16e1d695cf58da7528d81d66d81649e93cce644df6"
    )
    assert "cursor: pointer" not in PREFLIGHT_CSS
    assert "[hidden]:where(:not([hidden='until-found']))" in PREFLIGHT_CSS
    assert "::backdrop" in PREFLIGHT_CSS
    assert "::file-selector-button" in PREFLIGHT_CSS
    assert "color: currentcolor;" not in PREFLIGHT_CSS
    assert "color-mix(in oklab, currentcolor 50%, transparent)" in PREFLIGHT_CSS

    default_rendered = render_preflight()
    assert "--theme(" not in default_rendered
    assert "/* Not Safari */" in default_rendered
    assert "-apple-system, BlinkMacSystemFont" in default_rendered
    assert "ui-monospace, SFMono-Regular" in default_rendered

    theme = Theme.defaults()
    theme_rendered = render_preflight(theme)
    assert "var(--default-font-family," in theme_rendered
    assert "var(--default-font-feature-settings, normal)" in theme_rendered

    reset_theme = Theme.from_stylesheet(parse_css('@import "pywind"; @theme { --*: initial; }'))
    fallback_rendered = reset_theme.evaluate_css_functions(PREFLIGHT_CSS)
    assert "var(--default-font-family" not in fallback_rendered
    assert "-apple-system," in fallback_rendered
    assert "font-feature-settings: normal;" in fallback_rendered

    # Test edge branches inside _resolve_theme_calls helper (comments, strings, fallbackless).
    class _StubEval:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def evaluate_css_functions(self, value: str) -> str:
            self.calls.append(value)
            return "RESOLVED"

    stub = _StubEval()
    sample = (
        '/* --theme(--ignored) */ "str --theme(--ignored)" '
        "my--theme(--nope) --theme(--a, 'x)y', /*c*/ (1, 2)) "
        "--theme(--no-fallback) --theme(--unclosed"
    )
    out = _resolve_theme_calls(sample, stub)
    assert out.startswith('/* --theme(--ignored) */ "str --theme(--ignored)" ')
    assert "my--theme(--nope)" in out
    assert stub.calls == ["--theme(--a, 'x)y', /*c*/ (1, 2))", "--theme(--no-fallback)"]
    assert _resolve_theme_calls("--theme(--only)", None) == "--theme(--only)"
    assert _resolve_theme_calls("--theme(--a, 'x\\',y', /*c*/ (1, 2))", None) == (
        "'x\\',y', /*c*/ (1, 2)"
    )
    assert (
        _resolve_theme_calls(
            "--theme(/* a, b */ 'x\\',y' (1, 2), fallback)",
            None,
        )
        == "fallback"
    )
    assert _resolve_theme_calls("--theme(/* unclosed, fb)", None) == "--theme(/* unclosed, fb)"
    assert _resolve_theme_calls("/* unclosed comment", None) == "/* unclosed comment"
    assert _resolve_theme_calls('"--theme(--unclosed', None) == '"--theme(--unclosed'
    assert _resolve_theme_calls("--theme(--a, /* unclosed", None) == "--theme(--a, /* unclosed"
    # Quoted whitespace preservation and unclosed outer --theme() guard (R2-L1 & R1-M6).
    assert (
        _resolve_theme_calls("--theme(--missing, 'My  Spaced  Font',   sans-serif)", None)
        == "'My  Spaced  Font', sans-serif"
    )
    assert (
        _resolve_theme_calls("--theme(--a, --theme(--b, c)", None) == "--theme(--a, --theme(--b, c)"
    )
    assert _split_first_comma("/* unclosed, x") is None
    assert _collapse_ws_outside_quotes("  /* a   b */  'x  y'   z  ") == "/* a   b */ 'x  y' z"
    assert _collapse_ws_outside_quotes("a /* unclosed") == "a /* unclosed"


# ---------------------------------------------------------------------------
# Theme flags, resets, from_stylesheet, overrides, immutability
# ---------------------------------------------------------------------------


def test_theme_flags_precedence_and_mode_flags() -> None:
    defaults = Theme.defaults()
    assert len(list(defaults.iter_css_vars())) == 419
    assert defaults.inline_mode is False
    assert defaults.static_mode is False
    assert defaults.reference_mode is False
    assert defaults.source_flags["--radius"] == frozenset({"default", "inline", "reference"})

    css = """
    @import "pywind";
    @theme {
      --color-red-500: #ff0000;
      --radius: 0.5rem;
      --user-only: 10px;
      @keyframes spin { to { transform: rotate(180deg); } }
    }
    @theme default {
      --color-red-500: #00ff00;
      --user-only: 20px;
      --default-new: 30px;
      @keyframes spin { to { transform: rotate(90deg); } }
      @keyframes default-kf { from { opacity: 0; } }
    }
    @theme default {
      --default-new: 35px;
    }
    @theme static {
      --color-red-500: #aa0000;
    }
    @theme inline {
      --inline-tok: 4px;
    }
    @theme reference {
      --ref-tok: 8px;
    }
    """
    theme = Theme.from_stylesheet(parse_css(css))
    assert theme.resolve_var("--color-red-500") == "#aa0000"
    assert theme.source_flags["--color-red-500"] == frozenset({"static"})
    assert theme.resolve_var("--user-only") == "10px"
    assert theme.resolve_var("--default-new") == "35px"
    assert theme.get_value_expr("--radius") == "var(--radius)"
    assert theme.get_value_expr("--inline-tok") == "4px"
    assert theme.get_value_expr("--ref-tok") == "var(--ref-tok)"
    assert theme.get_value_expr("--missing") is None
    assert "rotate(180deg)" in theme.keyframes["spin"]
    assert "default-kf" in theme.keyframes
    assert theme.inline_mode is True
    assert theme.static_mode is True
    assert theme.reference_mode is True

    # Unknown flag injected directly into ThemeBlock raises CSSParseError.
    with pytest.raises(CSSParseError, match="Unknown @theme flag"):
        Theme.from_stylesheet(Stylesheet(nodes=(ThemeBlock(flags=frozenset({"bogus"})),)))


def test_get_emitted_vars_and_keyframes() -> None:
    css = """
    @import "pywind";
    @theme {
      --brand: #0b6680;
      --brand-soft: var(--brand);
      --brand-ref-dep: var(--secret);
      --double-sp: --spacing(8);
    }
    @theme static {
      --always: 1px;
      @keyframes always-kf { to { opacity: 1; } }
    }
    @theme inline {
      --inlined: 2px;
    }
    @theme inline static {
      --inlined-static: 3px;
    }
    @theme reference {
      --secret: #123456;
      @keyframes ref-kf { to { opacity: 0; } }
    }
    @theme static reference {
      --static-ref: #654321;
    }
    """
    theme = Theme.from_stylesheet(parse_css(css))

    default_emitted = Theme.defaults().get_emitted_vars()
    assert len(default_emitted) == 409
    assert "--radius" not in default_emitted
    assert "--default-font-feature-settings" not in default_emitted
    assert default_emitted["--default-font-family"] == "var(--font-sans)"
    assert Theme.defaults().get_emitted_vars(used_vars=set()) == {}

    all_emitted = theme.get_emitted_vars()
    assert list(all_emitted) == sorted(all_emitted)
    assert "--always" in all_emitted
    assert "--inlined-static" in all_emitted
    assert "--inlined" not in all_emitted
    assert "--secret" not in all_emitted
    assert "--static-ref" not in all_emitted
    assert all_emitted["--double-sp"] == "calc(var(--spacing) * 8)"

    used_emitted = theme.get_emitted_vars(
        used_vars={"--brand-soft", "--brand-ref-dep", "--inlined", "--secret", "--brand"}
    )
    assert "--brand-soft" in used_emitted
    assert "--brand" in used_emitted
    assert "--inlined" not in used_emitted
    assert "--always" in used_emitted
    assert "--secret" not in used_emitted
    assert used_emitted["--brand-ref-dep"] == "#123456"

    kfs_all = theme.get_emitted_keyframes()
    assert "always-kf" in kfs_all
    assert "spin" in kfs_all
    assert "ref-kf" not in kfs_all
    kfs_empty = theme.get_emitted_keyframes(used_keyframes=set())
    assert list(kfs_empty) == ["always-kf"]


def test_resets_exclusions_tombstones_and_repopulation() -> None:
    css = """
    @import "pywind";
    @theme {
      --inset-4: 1rem;
      --inset-ring-sm: 1px;
      --color-red-500: initial;
      --font-*: initial;
      --text-*: initial;
      --shadow-*: initial;
      --inset-*: initial;
      --color-red-*: initial;
      --radius-*: initial;
      --spacing-*: initial;
      --color-brand: #0b6680;
    }
    @theme default {
      --color-red-500: #deadbe;
      --color-red-500: initial;
      --font-sans: "ShouldNotEraseUser";
      --color-brand: #000;
      --color-*: initial;
    }
    """
    theme = Theme.from_stylesheet(parse_css(css))
    # --font-weight-* preserved despite --font-*: initial
    assert theme.resolve_var("--font-sans") is None
    assert theme.resolve_var("--font-weight-bold") == "700"
    assert theme.has_namespace_reset("font") is True
    assert theme.has_namespace_reset("font-weight") is False
    # --text-shadow-* preserved despite --text-*: initial
    assert theme.resolve_var("--text-xs") is None
    assert theme.resolve_var("--text-shadow-sm") is not None
    # --inset-shadow-*, --drop-shadow-*, --text-shadow-* preserved despite --shadow-*: initial
    assert theme.resolve_var("--shadow-md") is None
    assert theme.resolve_var("--shadow") is None
    assert theme.resolve_var("--shadow-inner") is None
    assert theme.resolve_var("--inset-shadow-sm") is not None
    assert theme.resolve_var("--drop-shadow-lg") is not None
    # --inset-shadow-* and --inset-ring-* preserved despite --inset-*: initial
    assert theme.resolve_var("--inset-4") is None
    assert theme.resolve_var("--inset-ring-sm") == "1px"
    # --color-red-* wiped, --color-blue-* wiped by default --color-*: initial; user brand kept.
    assert theme.resolve_var("--color-red-500") is None
    assert theme.resolve_var("--color-blue-500") is None
    assert theme.resolve_var("--color-brand") == "#0b6680"
    assert theme.resolve_var("--radius") is None
    assert theme.resolve_var("--spacing") is None

    # Default --*: initial clears defaults and default keyframes but preserves user tokens.
    def_full = Theme.from_stylesheet(
        parse_css(
            """
            @import "pywind";
            @theme { --user-keep: 42px; }
            @theme default { --*: initial; }
            """
        )
    )
    assert def_full.resolve_var("--user-keep") == "42px"
    assert def_full.resolve_var("--font-weight-bold") is None
    assert def_full.keyframes == {}

    # Single-var tombstone blocks subsequent @theme default resurrection; non-default restores.
    tomb = Theme.from_stylesheet(
        parse_css(
            """
            @import "pywind";
            @theme { --color-teal-500: initial; }
            @theme default { --color-teal-500: #111; }
            """
        )
    )
    assert tomb.resolve_var("--color-teal-500") is None
    assert tomb.has_namespace_reset("color") is False
    assert tomb.has_namespace_reset("") is False
    assert tomb.has_namespace_reset("--color-*") is False
    restored = tomb.with_overrides({"--color-teal-500": "#222"})
    assert restored.resolve_var("--color-teal-500") == "#222"

    # Full reset --*: initial clears everything and allows re-population.
    wiped = Theme.from_stylesheet(
        parse_css(
            """
            @import "pywind";
            @theme {
              --*: initial;
              --color-custom: #abc;
              @keyframes custom-kf {}
            }
            """
        )
    )
    assert wiped.has_namespace_reset("*") is True
    assert wiped.has_namespace_reset("color") is True
    assert wiped.resolve_var("--color-red-500") is None
    assert wiped.resolve_var("--color-custom") == "#abc"
    assert wiped.keyframes["custom-kf"] == "@keyframes custom-kf {}"

    # Default single-var initial removes default var only.
    def_rm = Theme.from_stylesheet(
        parse_css(
            """
            @import "pywind";
            @theme { --user-x: 1px; }
            @theme default { --user-x: initial; --color-red-50: initial; }
            """
        )
    )
    assert def_rm.resolve_var("--user-x") == "1px"
    assert def_rm.resolve_var("--color-red-50") is None


def test_from_stylesheet_imports_reference_prefix_important_and_overrides() -> None:
    t_util_only = Theme.from_stylesheet(parse_css('@import "pywind/utilities";'))
    assert t_util_only.resolve_var("--color-red-500") is None

    t_util_and_theme = Theme.from_stylesheet(
        parse_css('@import "pywind/utilities"; @import "tailwindcss/theme.css";')
    )
    assert t_util_and_theme.resolve_var("--color-red-500") is not None

    t_ref = Theme.from_stylesheet(parse_css('@reference "pywind";'))
    assert t_ref.resolve_var("--color-red-500") is not None
    assert t_ref.get_emitted_vars() == {}
    assert t_ref.get_emitted_keyframes() == {}

    t_ext = Theme.from_stylesheet(parse_css('@import "https://example.com/a.css";'))
    assert t_ext.resolve_var("--color-red-500") is None

    t_opts = Theme.from_stylesheet(
        parse_css('@import "pywind" prefix(tw) important;'),
        include_defaults=True,
        overrides={"--color-brand": '"a;b"', "--comment": "/* ok */ red"},
    )
    assert t_opts.prefix == "tw"
    assert t_opts.important_mode is True
    assert t_opts.resolve_var("--color-brand") == '"a;b"'
    assert "Theme(" in repr(t_opts)

    with pytest.raises(CSSParseError, match="Invalid @import prefix"):
        Theme.from_stylesheet(Stylesheet(nodes=(ImportDirective("pywind", {"prefix": True}),)))

    for bad_key, bad_val in (
        (123, "red"),
        ("--ok", 123),
        ("--bad\x00", "red"),
        ("--ok", "red\x00"),
        ("brand", "red"),
        ("--ok", "   "),
        ("--ok", "red; color: blue"),
        ("--ok", "red {}"),
        ("--ok", "/* unclosed"),
        ("--ok", '"unclosed'),
    ):
        with pytest.raises(ConfigError):
            Theme(overrides={bad_key: bad_val})  # type: ignore[dict-item]


def test_lookups_immutability_and_with_overrides() -> None:
    theme = Theme.defaults()
    assert theme.lookup("color", "teal-700") == DEFAULT_THEME_VARS["--color-teal-700"]
    assert theme.lookup("spacing", "") == "0.25rem"
    assert theme.lookup("radius", "") == "0.25rem"
    assert theme.lookup("--color", "red-500") == DEFAULT_THEME_VARS["--color-red-500"]
    assert theme.lookup("", "x") is None
    assert theme.lookup("*", "x") is None
    assert theme.resolve_var("color-red-500") is None
    assert theme.resolve_var("--nope") is None

    fonts = theme.namespace_vars("font")
    assert "sans" in fonts
    assert "weight-bold" not in fonts
    texts = theme.namespace_vars("text")
    assert "xs" in texts
    assert "shadow-sm" not in texts
    assert theme.namespace_vars("spacing") == {"": "0.25rem"}
    assert theme.namespace_vars("") == {}
    assert theme.namespace_vars("*") == {}

    assert (
        theme.resolve_var("--default-font-family", follow_refs=True)
        == DEFAULT_THEME_VARS["--font-sans"]
    )

    with pytest.raises(TypeError):
        theme.keyframes["x"] = ""  # type: ignore[index]
    with pytest.raises(TypeError):
        theme.source_flags["--x"] = frozenset()  # type: ignore[index]
    assert isinstance(theme.resets, frozenset)

    copy = theme.with_overrides({"--color-brand": "#0b6680"})
    assert copy.resolve_var("--color-brand") == "#0b6680"
    assert theme.resolve_var("--color-brand") is None

    with pytest.raises(FrozenInstanceError):
        AlphaColor("a", "b").fallback = "x"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        ValueArg("bare", "integer").value = "x"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        FunctionalCall("--value", ()).name = "--modifier"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# Build-time CSS functions, cycles, and functional @utility helpers
# ---------------------------------------------------------------------------


def test_spacing_alpha_and_opacity_formatting() -> None:
    theme = Theme.defaults()
    used: set[str] = set()
    assert (
        theme.evaluate_css_functions("--spacing(6)", used_vars=used) == "calc(var(--spacing) * 6)"
    )
    assert "--spacing" in used
    assert theme.evaluate_css_functions("--spacing(0)") == "calc(var(--spacing) * 0)"
    assert theme.evaluate_css_functions("--spacing(-4)") == "calc(var(--spacing) * -4)"
    assert theme.evaluate_css_functions("--spacing(0.5)") == "calc(var(--spacing) * 0.5)"
    assert theme.evaluate_css_functions("--spacing(.5)") == "calc(var(--spacing) * .5)"
    assert theme.evaluate_css_functions("--spacing( +3 )") == "calc(var(--spacing) * 3)"

    inline_sp = Theme.from_stylesheet(parse_css("@theme inline { --spacing: 0.25rem; }"))
    used_inline: set[str] = set()
    assert inline_sp.evaluate_css_functions("--spacing(4)", used_vars=used_inline) == (
        "calc(0.25rem * 4)"
    )
    assert used_inline == set()

    for bad in ("--spacing()", "--spacing(abc)", "--spacing(4px)", "--spacing(1/2)"):
        with pytest.raises(CompileError):
            theme.evaluate_css_functions(bad)
    with pytest.raises(CompileError, match="not defined"):
        Theme(include_defaults=False).evaluate_css_functions("--spacing(4)")

    assert format_opacity("50%") == "50%"
    assert format_opacity("12.5%") == "12.5%"
    assert format_opacity("0.37") == "37%"
    assert format_opacity("0") == "0%"
    assert format_opacity("1") == "100%"
    assert format_opacity("var(--a)") == "var(--a)"
    assert format_opacity("calc(100% - 20%)") == "calc(100% - 20%)"
    for bad_op in ("", "80", "-0.2", "1.5", "50px", "abc%", "var(--a) + 1"):
        with pytest.raises(CompileError):
            format_opacity(bad_op)

    used_alpha: set[str] = set()
    assert (
        theme.evaluate_css_functions("--alpha(var(--color-red-500) / 50%)", used_vars=used_alpha)
        == "color-mix(in oklab, var(--color-red-500) 50%, transparent)"
    )
    assert "--color-red-500" in used_alpha
    assert (
        theme.evaluate_css_functions("--alpha(rgb(0 0 0 / 50%) / 0.8)")
        == "color-mix(in oklab, rgb(0 0 0 / 50%) 80%, transparent)"
    )
    assert (
        theme.evaluate_css_functions("--alpha(--theme(--color-red-500 inline) / 50%)")
        == f"color-mix(in oklab, {DEFAULT_THEME_VARS['--color-red-500']} 50%, transparent)"
    )
    with pytest.raises(CompileError, match="Invalid --alpha"):
        theme.evaluate_css_functions("--alpha(red)")

    ac = theme.alpha_color("var(--color-teal-700)", "80%")
    assert ac == AlphaColor(
        fallback=f"color-mix(in srgb, {DEFAULT_THEME_VARS['--color-teal-700']} 80%, transparent)",
        modern="color-mix(in oklab, var(--color-teal-700) 80%, transparent)",
    )
    ac_fb = theme.alpha_color("var(--ext, var(--color-teal-700))", "50%")
    assert DEFAULT_THEME_VARS["--color-teal-700"] in ac_fb.fallback
    assert theme.alpha_color("var(--ext)", "50%").fallback == (
        "color-mix(in srgb, var(--ext) 50%, transparent)"
    )
    assert theme.alpha_color('/* c */ "x" #0b6680', "50%").fallback.startswith("color-mix(in srgb,")


def test_theme_fn_and_legacy_theme_fn() -> None:
    theme = Theme.defaults().with_overrides(
        {
            "--spacing-clamp": "clamp(1px, 2vw, 8px)",
            "--custom-ref": "calc(var(--spacing) + var(--ext, var(--radius)))",
        }
    )
    used: set[str] = set()
    assert (
        theme.evaluate_css_functions("--theme(--color-red-500)", used_vars=used)
        == "var(--color-red-500)"
    )
    assert "--color-red-500" in used
    assert (
        theme.evaluate_css_functions("--theme(--color-red-500 inline)")
        == DEFAULT_THEME_VARS["--color-red-500"]
    )
    assert theme.evaluate_css_functions("--theme(--radius)") == "0.25rem"
    assert theme.evaluate_css_functions("--theme(--missing, #000)") == "#000"
    assert (
        theme.evaluate_css_functions(
            "--theme(--missing-font, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif)"
        )
        == "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
    )
    assert theme.evaluate_css_functions("--theme(--font-sans, initial)") == "var(--font-sans)"
    assert theme.evaluate_css_functions("--theme(--missing, --spacing(4))") == (
        "calc(var(--spacing) * 4)"
    )
    assert (
        theme.evaluate_css_functions("--theme(--color-red-500)", inline_theme_fn=True)
        == DEFAULT_THEME_VARS["--color-red-500"]
    )
    assert theme.resolve_var("--custom-ref", follow_refs=True) == (
        "calc(0.25rem + var(--ext, 0.25rem))"
    )
    assert theme.resolve_var("--ext-missing", follow_refs=True) is None
    assert (
        theme.with_overrides({"--ext-fb": "var(--ext)"}).resolve_var("--ext-fb", follow_refs=True)
        == "var(--ext)"
    )

    for bad in ("--theme(--missing)", "--theme(red)", "--theme(--a bogus)", "--theme()"):
        with pytest.raises(CompileError):
            theme.evaluate_css_functions(bad)

    assert (
        theme.evaluate_css_functions("theme(colors.red.500)")
        == DEFAULT_THEME_VARS["--color-red-500"]
    )
    assert (
        theme.evaluate_css_functions("theme('colors.red.500')")
        == DEFAULT_THEME_VARS["--color-red-500"]
    )
    assert (
        theme.evaluate_css_functions("theme(colors.red[500])")
        == DEFAULT_THEME_VARS["--color-red-500"]
    )
    assert theme.evaluate_css_functions("theme(colors.black)") == "#000"
    assert theme.evaluate_css_functions("theme(colors.transparent)") == "transparent"
    assert theme.evaluate_css_functions("theme(colors.red.500 / 50%)") == (
        f"color-mix(in oklab, {DEFAULT_THEME_VARS['--color-red-500']} 50%, transparent)"
    )
    assert theme.evaluate_css_functions("theme(spacing.4)") == "1rem"
    assert theme.evaluate_css_functions("theme(spacing.0.5)") == "0.125rem"
    assert theme.evaluate_css_functions("theme(spacing[2.5])") == "0.625rem"
    assert theme.evaluate_css_functions("theme(spacing.px)") == "1px"
    assert theme.evaluate_css_functions("theme(spacing.0)") == "0px"
    assert theme.evaluate_css_functions("theme(spacing.clamp)") == "clamp(1px, 2vw, 8px)"
    assert theme.evaluate_css_functions("theme(fontSize.lg)") == "1.125rem"
    assert theme.evaluate_css_functions("theme(fontWeight.bold)") == "700"
    assert theme.evaluate_css_functions("theme(screens.md)") == "48rem"
    assert theme.evaluate_css_functions("theme(maxWidth.prose)") == "65ch"
    assert theme.evaluate_css_functions("theme(borderRadius.DEFAULT)") == "0.25rem"
    assert theme.evaluate_css_functions("theme(borderRadius.full)") == "calc(infinity * 1px)"
    assert theme.evaluate_css_functions("theme(lineHeight.none)") == "1"
    assert theme.evaluate_css_functions("theme(colors.nope.500, red)") == "red"
    assert theme.evaluate_css_functions("theme(colors.nope.500 / 50%, red)") == "red"

    non_dim = Theme(overrides={"--spacing": "clamp(1px, 1vw, 4px)"})
    assert non_dim.evaluate_css_functions("theme(spacing.4)") == "calc(clamp(1px, 1vw, 4px) * 4)"

    for bad_legacy in (
        "theme(colors.nope.500)",
        "theme(unknownRoot.foo)",
        "theme(single)",
        "theme('')",
        "theme(spacing[1][2])",
        "theme(spacing.missing)",
        "theme(colors.red[500)",
        "theme(colors.red[])",
    ):
        with pytest.raises(CompileError):
            theme.evaluate_css_functions(bad_legacy)


def test_scanner_var_refs_functional_helpers_and_cycles() -> None:
    theme = Theme.defaults()
    assert theme.evaluate_css_functions("no-parens") == "no-parens"
    assert (
        theme.evaluate_css_functions(
            '"--spacing(4)" \'a\\"--spacing(4)\' /* --theme(--missing) */ '
            "my-theme(colors.red.500) foo--spacing(4)"
        )
        == '"--spacing(4)" \'a\\"--spacing(4)\' /* --theme(--missing) */ '
        "my-theme(colors.red.500) foo--spacing(4)"
    )
    assert (
        theme.evaluate_css_functions("--value(--color-*) / --modifier(integer) / --default(1)")
        == "--value(--color-*) / --modifier(integer) / --default(1)"
    )
    for bad_expr in ('"unclosed (', "/* unclosed (", "--spacing(4", "--theme(--a"):
        with pytest.raises(CompileError):
            theme.evaluate_css_functions(bad_expr)

    assert extract_css_var_refs("red") == ()
    assert extract_css_var_refs(
        '/* var(--c) */ "var(--d)" my-var(--e) var(--a, var(--b, var(--a))) var(invalid)'
    ) == ("--a", "--b")

    assert parse_value_args('--color-*, [length], integer, "a, b", --default(rgb(0, 0, 0))') == (
        ValueArg(kind="theme", value="--color-*", namespace="color"),
        ValueArg(kind="arbitrary", value="length"),
        ValueArg(kind="bare", value="integer"),
        ValueArg(kind="literal", value="a, b"),
        ValueArg(kind="default", value="rgb(0, 0, 0)"),
    )
    assert parse_value_args("--spacing, 'x\\'y'") == (
        ValueArg(kind="theme", value="--spacing", namespace="spacing"),
        ValueArg(kind="literal", value="x'y"),
    )
    assert parse_default_call("--default(1rem)") == "1rem"
    assert parse_default_call("1rem") is None
    assert parse_default_call("--default(1) + 2") is None
    assert parse_value_call("--value(integer)") == FunctionalCall(
        "--value", (ValueArg("bare", "integer"),)
    )
    assert parse_value_call("--value(integer) extra") is None
    assert parse_value_call("other") is None
    assert parse_modifier_call("--modifier([percentage])") == FunctionalCall(
        "--modifier", (ValueArg("arbitrary", "percentage"),)
    )
    assert find_functional_calls("plain") == ()
    assert find_functional_calls(
        '/* --value(a) */ "x" --alpha(--value(--color-*) / --modifier(integer)) --default(0)'
    ) == (
        FunctionalCall("--value", (ValueArg("theme", "--color-*", "color"),)),
        FunctionalCall("--modifier", (ValueArg("bare", "integer"),)),
        FunctionalCall("--default", (ValueArg("default", "0"),)),
    )

    for bad_args in (
        "",
        "integer,",
        "--default()",
        "--default(1) x",
        '"a" trailing',
        "[unclosed",
        "[]",
        "--",
        "--*",
        "123bad",
    ):
        with pytest.raises(CompileError):
            parse_value_args(bad_args)
    with pytest.raises(CompileError, match="Empty --default"):
        parse_default_call("--default()")
    with pytest.raises(CompileError, match="Empty --default"):
        find_functional_calls("--default()")

    # Cycle detection (direct, mutual, non-inline check, var() cycle)
    with pytest.raises(CompileError, match="Circular"):
        Theme(overrides={"--a": "--theme(--a)"}).evaluate_css_functions("--theme(--a)")
    with pytest.raises(CompileError, match="Circular"):
        Theme(overrides={"--a": "var(--a)"}).resolve_var("--a", follow_refs=True)
    with pytest.raises(CompileError, match="Circular"):
        Theme(overrides={"--a": "--theme(--b)", "--b": "--theme(--a)"}).evaluate_css_functions(
            "--theme(--a)"
        )
    with pytest.raises(CompileError, match="Circular"):
        Theme(overrides={"--a": "var(--b)", "--b": "var(--a)"}).evaluate_css_functions(
            "--theme(--a)"
        )

    # Diamond DAG succeeds
    dag = Theme(
        overrides={
            "--c": "1rem",
            "--a": "--theme(--c inline)",
            "--b": "--theme(--c inline)",
            "--d": "calc(--theme(--a inline) + --theme(--b inline))",
        }
    )
    assert dag.resolve_var("--d", follow_refs=True) == "calc(1rem + 1rem)"

    # Max resolution depth guard
    deep_overrides = {f"--v{i}": f"--theme(--v{i + 1} inline)" for i in range(40)}
    deep_overrides["--v40"] = "1px"
    with pytest.raises(CompileError, match="depth"):
        Theme(overrides=deep_overrides).resolve_var("--v0", follow_refs=True)
    with pytest.raises(CompileError, match="depth"):
        Theme(overrides=deep_overrides).evaluate_css_functions("--theme(--v0)")
    deep_var = {f"--v{i}": f"var(--v{i + 1})" for i in range(40)}
    deep_var["--v40"] = "1px"
    with pytest.raises(CompileError, match="depth"):
        Theme(overrides=deep_var).evaluate_css_functions("--theme(--v0)")


# ---------------------------------------------------------------------------
# Iteration-2 regression tests
# ---------------------------------------------------------------------------


def test_dag_cycle_check_linear_and_billion_laughs_protection() -> None:
    # 2-branch diamond DAG depth 26: must run in linear O(V+E) time (<0.1s).
    diamond = {}
    for i in range(26):
        diamond[f"--a{i}"] = f"var(--a{i + 1}) var(--b{i + 1})"
        diamond[f"--b{i}"] = f"var(--a{i + 1}) var(--b{i + 1})"
    diamond["--a26"] = "1px"
    diamond["--b26"] = "2px"
    t_diamond = Theme(include_defaults=False, overrides=diamond)
    t0 = time.perf_counter()
    assert t_diamond.evaluate_css_functions("--theme(--a0)") == "var(--a0)"
    assert time.perf_counter() - t0 < 0.1

    # Billion-laughs expansion (branch=10, depth=6 and branch=2, depth=16) must fail fast.
    bl10 = {f"--v{i}": " ".join([f"var(--v{i + 1})"] * 10) for i in range(6)}
    bl10["--v6"] = "AAAAAAAA"
    t_bl10 = Theme(include_defaults=False, overrides=bl10)
    t1 = time.perf_counter()
    with pytest.raises(CompileError, match=r"output length|step budget"):
        t_bl10.resolve_var("--v0", follow_refs=True)
    assert time.perf_counter() - t1 < 0.1

    bl2 = {f"--v{i}": f"var(--v{i + 1}) var(--v{i + 1})" for i in range(16)}
    bl2["--v16"] = "x"
    t_bl2 = Theme(include_defaults=False, overrides=bl2)
    t2 = time.perf_counter()
    with pytest.raises(CompileError, match=r"output length|step budget"):
        t_bl2.resolve_var("--v0", follow_refs=True)
    assert time.perf_counter() - t2 < 0.1

    # Step budget check: 4,094 memoized refs fit (4,096 steps); 4,095 exceed max_steps.
    at_limit = {"--l": "x", "--root": " ".join(["var(--l)"] * 4094)}
    resolved_limit = Theme(include_defaults=False, overrides=at_limit).resolve_var(
        "--root", follow_refs=True
    )
    assert resolved_limit is not None
    assert len(resolved_limit) == 8187
    over_limit = {"--l": "x", "--root": " ".join(["var(--l)"] * 4095)}
    with pytest.raises(CompileError, match=r"step budget \(4096\)"):
        Theme(include_defaults=False, overrides=over_limit).resolve_var("--root", follow_refs=True)


def test_deep_nested_var_no_recursion_error() -> None:
    nested = "var(--m, " * 1500 + "red" + ")" * 1500
    assert extract_css_var_refs(nested) == ("--m",)
    assert extract_css_var_refs("var(--a, calc(1px, 2px)) var(--b)") == ("--a", "--b")
    with pytest.raises(CompileError, match="Unbalanced parentheses"):
        extract_css_var_refs("var(--a, var(--b)")
    with pytest.raises(CompileError, match="depth"):
        Theme.defaults().alpha_color(nested, "50%")


def test_keyframes_not_resurrected_after_full_reset() -> None:
    css = """
    @import "pywind";
    @theme { --*: initial; }
    @theme default {
      --color-blue-500: #00f;
      @keyframes spin { to { transform: rotate(360deg); } }
    }
    @theme {
      --color-brand: #abc;
      @keyframes wave { to { opacity: 0; } }
    }
    """
    theme = Theme.from_stylesheet(parse_css(css))
    assert theme.resolve_var("--color-blue-500") is None
    assert theme.resolve_var("--color-brand") == "#abc"
    assert sorted(theme.keyframes) == ["wave"]


def test_override_and_alpha_color_security_and_regex_hardening() -> None:
    for bad_key, bad_val in (
        ("--color-*", "red"),
        ("--*", "blue"),
        ("--color-", "red"),
        ("---a", "red"),
        ("--color--*", "initial"),
        ("--a", "red\\"),
        ("--a", "red\\\\\\"),
        ("--a", "red</style><script>alert(1)</script>"),
        ("--a", "'</style>'"),
        ("--a", "/* </style> */ red"),
        ("--a", "red\n@import 'evil'"),
        ("--a", "red\r@import 'evil'"),
        ("--a", "a < b"),
        ("--a", "a > b"),
    ):
        with pytest.raises(ConfigError):
            Theme(overrides={bad_key: bad_val})

    # Allowed edge cases: wildcard initial, even trailing backslashes.
    ok_theme = Theme(overrides={"--color-*": "initial", "--esc": "red\\\\"})
    assert ok_theme.resolve_var("--esc") == "red\\\\"

    for bad_prefix in ("tw-", "tw_", "-tw"):
        with pytest.raises(CSSParseError, match="Invalid @import prefix"):
            Theme.from_stylesheet(parse_css(f'@import "pywind" prefix({bad_prefix});'))
    with pytest.raises(CSSParseError, match=r"Invalid prefix\(\) value"):
        Theme.from_stylesheet(parse_css('@import "pywind" prefix(1tw);'))

    theme = Theme.defaults()
    for bad_color in (
        "red; background: url(evil) }",
        "red { color: blue; }",
        "red\\",
        "red\n@import 'evil'",
        "</style><script>alert(1)</script>",
        "red\x00",
    ):
        with pytest.raises(CompileError):
            theme.alpha_color(bad_color, "50%")


def test_inline_and_reference_get_emitted_vars_reconciliation() -> None:
    # (a) inline-only var is never emitted even when explicitly requested.
    t_a = Theme.from_stylesheet(parse_css("@theme inline { --a: #123; }"))
    assert t_a.get_emitted_vars() == {}
    assert t_a.get_emitted_vars(["--a"]) == {}

    # (b) normal var referencing inline-only var inlines value without leaking or dangling.
    t_b = Theme.from_stylesheet(parse_css("@theme inline { --a: #123; } @theme { --b: var(--a); }"))
    assert t_b.get_emitted_vars() == {"--b": "#123"}
    assert t_b.get_emitted_vars(["--b"]) == {"--b": "#123"}

    # (c) normal var referencing reference-only var inlines value without leaking or dangling.
    t_c = Theme.from_stylesheet(
        parse_css("@theme reference { --s: #f00; } @theme { --p: var(--s); }")
    )
    assert t_c.get_emitted_vars() == {"--p": "#f00"}
    assert t_c.get_emitted_vars(["--p"]) == {"--p": "#f00"}
    assert t_c.get_emitted_vars(["--s"]) == {}

    # Normal emittable dependency stays as var(--c) and is transitively enqueued.
    t_d = Theme.from_stylesheet(parse_css("@theme { --c: #789; --d: var(--c); }"))
    assert t_d.get_emitted_vars(["--d"]) == {"--c": "#789", "--d": "var(--c)"}
    assert t_d.get_emitted_vars() == {"--c": "#789", "--d": "var(--c)"}

    # Cycle involving an inline-only var raises CompileError.
    t_cyc = Theme.from_stylesheet(
        parse_css("@theme inline { --a: var(--b); } @theme { --b: var(--a); }")
    )
    with pytest.raises(CompileError, match="Circular"):
        t_cyc.get_emitted_vars()


def test_format_opacity_legacy_theme_and_value_args_hardening() -> None:
    assert format_opacity("+50%") == "50%"
    assert format_opacity("-0%") == "0%"
    assert format_opacity("100.0%") == "100%"
    assert format_opacity("var(--a, 50%)") == "var(--a, 50%)"
    for bad_op in (
        "-10%",
        "-50%",
        "150%",
        "100.1%",
        "var()",
        "var(not-a-var)",
        "var(--a; evil)",
        "var(--a, )",
        "var(--a, 50%; evil)",
        "calc()",
        "calc(100%; evil)",
        "calc(100% < 50%)",
        "calc(100% \\)",
        "calc('a\\')",
    ):
        with pytest.raises(CompileError):
            format_opacity(bad_op)

    theme = Theme.defaults()
    expected_red = f"color-mix(in oklab, {DEFAULT_THEME_VARS['--color-red-500']} 50%, transparent)"
    assert theme.evaluate_css_functions("theme('colors.red.500 / 50%')") == expected_red
    assert theme.evaluate_css_functions('theme("colors.red.500 / 50%")') == expected_red
    assert theme.evaluate_css_functions("theme('colors.red.500' / 50%)") == expected_red
    assert theme.evaluate_css_functions("theme(spacing['2.5'])") == "0.625rem"
    assert (
        theme.evaluate_css_functions("theme(colors['red']['500'])")
        == (DEFAULT_THEME_VARS["--color-red-500"])
    )
    assert (
        theme.evaluate_css_functions("THEME(colors.red.500)")
        == (DEFAULT_THEME_VARS["--color-red-500"])
    )
    with pytest.raises(CompileError, match="Empty bracket"):
        theme.evaluate_css_functions("theme(colors[''])")
    with pytest.raises(CompileError, match="Invalid bracket"):
        theme.evaluate_css_functions("theme(colors['red'extra])")

    # --theme() strict var name, empty fallback, case-insensitive initial, comment stripping.
    for bad_theme_fn in (
        "--theme(--a!b, red)",
        "--theme(--a/b)",
        "--theme(--a;b, red)",
        "--theme(--, red)",
        "--theme(--missing, )",
    ):
        with pytest.raises(CompileError):
            theme.evaluate_css_functions(bad_theme_fn)
    assert theme.evaluate_css_functions("--theme(--font-sans, INITIAL)") == "var(--font-sans)"
    assert (
        theme.evaluate_css_functions("--theme(--missing /* don't */, 'Good', sans-serif)")
        == "'Good', sans-serif"
    )
    # Scientific notation supported in --spacing(), still rejects NaN/inf.
    assert theme.evaluate_css_functions("--spacing(1e2)") == "calc(var(--spacing) * 1e2)"
    assert theme.evaluate_css_functions("--spacing(1.5e-2)") == "calc(var(--spacing) * 1.5e-2)"
    with pytest.raises(CompileError):
        theme.evaluate_css_functions("--spacing(NaN)")
    with pytest.raises(CompileError):
        theme.evaluate_css_functions("--spacing(inf)")

    # parse_value_args rejects [a][b], accepts --2xl and --text-*-line-height.
    with pytest.raises(CompileError, match="Malformed arbitrary"):
        parse_value_args("[a][b]")
    assert parse_value_args("--2xl, --text-*-line-height") == (
        ValueArg(kind="theme", value="--2xl", namespace="2xl"),
        ValueArg(kind="theme", value="--text-*-line-height", namespace="text"),
    )


# ---------------------------------------------------------------------------
# Iteration-3 regression tests
# ---------------------------------------------------------------------------


def test_tokenizer_backed_value_safety_and_escape_desync() -> None:
    bad_payloads = (
        r"red\/*; } body { background: url(evil); } .x { --y: /*x*/",
        r'\"; } body { background: red } "',
        r"\'; } body { background: red } '",
        r'a\"b;evil"',
        r'foo\\\"bar;baz"',
        r"red\'; } body { background: url(evil); } /*x*/'",
        "url(x/*); } body { background: red; } .z { --y: /*x*/",
        "URL(x/*); } body { background: red; } .z { --y: /*x*/",
        r"\75 rl(x/*); } body { background: red; } .z { --y: /*x*/",
        r"u\72 l(x/*); } body { background: red; } .z { --y: /*x*/",
        '"a\n} body { background: red } "',
        '"a\r} body { background: red } "',
        '"a\x0c} body { background: red } "',
        '"a\\\\\nb"',
        "red\x0cblue",
        "red\\\nblue",
        "red\\\r\nblue",
        "red\\\fblue",
        "red\x00blue",
        '"\x00"',
        "/* \x00 */ red",
        "</style>",
        '"</style>"',
        "/* </style> */ red",
        "{ <style> }",
        "red\\",
        "red\\\\\\",
        '"foo"\\',
        '"foo\\\\\\"',
        '"a\\"',
        "/* unclosed",
        "/*/",
        "red\\\\/* unclosed",
        'foo"bar',
        "url(a\nb)",
        "url(a\\\nb)",
        "url(a\n )",
    )
    theme = Theme.defaults()
    for payload in bad_payloads:
        with pytest.raises(ConfigError):
            Theme(overrides={"--a": payload})
        with pytest.raises(CompileError):
            theme.alpha_color(payload, "50%")
        with pytest.raises(CompileError):
            format_opacity(f"var(--a, {payload})")

    valid_payloads = (
        '";"',
        '"{a: b}"',
        '"a;b"',
        r'"a\" ; } body { color: red } "',
        '"a\\\nb"',
        '"a\\\r\nb"',
        '"a\\\fb"',
        '"a\\\\\\\nb"',
        '"a\\nb"',
        '"a\\\\n"',
        "red\\\\",
        '"foo\\\\"',
        '"foo\\\\" "bar"',
        'foo\\\\"bar;baz"',
        "/* c */ red",
        "/* a\nb */ red",
        "red\\\\/* ok */ blue",
        "url('https://example.com/a.png')",
        "url(https://example.com/a/*notcomment*/.png)",
        "url(a\\)b.png)",
        "oklch(63.7% 0.237 25.331 / 0.5)",
        "var(--other, red)",
        "calc(100% - 2rem)",
    )
    for ok in valid_payloads:
        t = Theme(overrides={"--ok": ok})
        assert t.resolve_var("--ok") == ok.strip()

    # All 419 default + deprecated tokens must validate cleanly.
    all_default_overrides = {**DEFAULT_THEME_VARS, **DEPRECATED_THEME_VARS}
    assert len(all_default_overrides) == 419
    assert (
        Theme(include_defaults=False, overrides=all_default_overrides).resolve_var(
            "--color-red-500"
        )
        == DEFAULT_THEME_VARS["--color-red-500"]
    )

    # Defense-in-depth inside Theme._apply_theme_block() for manually constructed ThemeBlock.
    bad_block = ThemeBlock(flags=frozenset(), variables=(("--x", "{ <style> }"),), keyframes=())
    with pytest.raises(CompileError):
        Theme.from_stylesheet(Stylesheet(nodes=(bad_block,)))
    bad_name_block = ThemeBlock(flags=frozenset(), variables=(("--x\n", "red"),), keyframes=())
    with pytest.raises(CompileError, match="Forbidden character"):
        Theme.from_stylesheet(Stylesheet(nodes=(bad_name_block,)))
    multiline_block = ThemeBlock(
        flags=frozenset(),
        variables=(("--font-test", "\n  'Inter', sans-serif"),),
        keyframes=(),
    )
    ml_theme = Theme.from_stylesheet(Stylesheet(nodes=(multiline_block,)))
    assert ml_theme.resolve_var("--font-test") == "\n  'Inter', sans-serif"


def test_alpha_color_and_alpha_fn_post_eval_and_comment_checks() -> None:
    theme = Theme.defaults()
    for expr in (
        "--alpha(red; evil / 50%)",
        "--alpha(red { color: blue; } / 50%)",
        "--alpha(red\\ / 50%)",
        "--alpha(red\n@import 'evil' / 50%)",
        "--alpha(red\f / 50%)",
        r'--alpha(\"; } body { color: red } " / 50%)',
        r"--alpha(\"; } body { color: red } \" / 50%)",
        "--alpha(</style><script>alert(1)</script> / 50%)",
        "--alpha(/* c */ / 50%)",
    ):
        with pytest.raises(CompileError):
            theme.evaluate_css_functions(expr)

    # Poisoned internal token must be rejected after _substitute_vars() / _evaluate().
    poisoned = Theme.defaults()
    poisoned._tokens["--x"] = "{ <style> }"
    with pytest.raises(CompileError):
        poisoned.alpha_color("var(--x)", "50%")
    with pytest.raises(CompileError):
        poisoned.evaluate_css_functions("--alpha(--theme(--x inline) / 50%)")
    with pytest.raises(CompileError):
        poisoned.alpha_color("/* c */", "50%")
    with pytest.raises(CompileError):
        poisoned.alpha_color("/* </style> */", "50%")
    with pytest.raises(CompileError):
        poisoned.alpha_color("", "50%")


def test_extract_css_var_refs_escapes_comments_and_depth() -> None:
    assert extract_css_var_refs(r"\" var(--secret) \"") == ("--secret",)
    assert extract_css_var_refs(r'\" var(--secret) "ok"') == ("--secret",)
    assert extract_css_var_refs(r"\/* var(--secret) */") == ("--secret",)
    assert extract_css_var_refs(r'foo\\" var(--ignored) "') == ()
    assert extract_css_var_refs(r"\\/* var(--ignored) */ var(--ok)") == ("--ok",)
    assert extract_css_var_refs("var(/* c */ --b)") == ("--b",)
    assert extract_css_var_refs("var(--a /* c */, var(--b))") == ("--a", "--b")
    assert extract_css_var_refs("var(--a/*c*/b, var(--c))") == ("--c",)

    with pytest.raises(CompileError, match="Unterminated string"):
        extract_css_var_refs(r'\" var(--secret) "')
    with pytest.raises(CompileError, match="Unescaped newline"):
        extract_css_var_refs('"a\nvar(--secret)"')
    with pytest.raises(CompileError, match="Unescaped newline"):
        extract_css_var_refs("'a\rvar(--secret)'")

    # Sibling scanner in _evaluate() also skips unquoted escapes properly.
    t = Theme.defaults()
    assert t.evaluate_css_functions(r"\" --spacing(4) \"") == r"\" calc(var(--spacing) * 4) \""
    with pytest.raises(CompileError, match="Unterminated string"):
        t.evaluate_css_functions(r'\" --spacing(4) "')

    # Iterative O(n) paren_stack still handles 1500-deep var() without RecursionError.
    nested = "var(--m, " * 1500 + "red" + ")" * 1500
    assert extract_css_var_refs(nested) == ("--m",)
    # Adversarial nested var(var(.../*...*/...)) stays O(n).
    adv = "var(" * 500 + "/* c */ --x" + ")" * 500
    assert extract_css_var_refs(adv) == ("--x",)


def test_format_opacity_it3_hardening() -> None:
    assert format_opacity("var(--a /* c */, 50%)") == "var(--a /* c */, 50%)"
    assert format_opacity("calc(50% + 10%)") == "calc(50% + 10%)"

    for bad in (
        "var(--a\n, 50%)",
        "var(--a\r, 50%)",
        "var(--a\f, 50%)",
        "var(--a\n)",
        "var(--a, /* c */)",
        "calc(/* c */)",
        "var(--a, 'a\nb')",
        "var(--a, red\x0cblue)",
        'calc("a\n} ...")',
        'calc("a\r} ...")',
        'calc("a\x0c} ...")',
        "calc(100%\f - 20%)",
        "calc(1\\2)",
        "var(--a) /* trailing */",
    ):
        with pytest.raises(CompileError):
            format_opacity(bad)

    for oversized in (
        "0." + "0" * 100_000 + "1%",
        "0." + "0" * 100_000 + "1",
        "0.5" + "0" * 100_000 + "%",
    ):
        with pytest.raises(CompileError, match=r"maximum length \(64 chars\)"):
            format_opacity(oversized)

    # 33-char decimal stays under 64 and preserves exact Decimal range error.
    with pytest.raises(CompileError, match="between 0% and 100%"):
        format_opacity("100.0000000000000000000000000001%")

    nested = "var(--m, " * 1500 + "red" + ")" * 1500
    t0 = time.perf_counter()
    with pytest.raises(CompileError, match="depth"):
        format_opacity(nested)
    assert time.perf_counter() - t0 < 0.05


def test_used_vars_propagation_inline_memo_and_legacy() -> None:
    t = Theme.from_stylesheet(
        parse_css(
            "@theme { --spacing: 0.25rem; --a: #123; }\n"
            "@theme inline {\n"
            "  --pad: --spacing(4);\n"
            "  --outer: calc(--theme(--pad) + 1px);\n"
            "  --b: var(--a);\n"
            "  --color-pad: --spacing(4);\n"
            "  --spacing-custom: --spacing(4);\n"
            "}"
        )
    )
    uv: set[str] = set()
    assert t.evaluate_css_functions("--theme(--pad)", used_vars=uv) == "calc(var(--spacing) * 4)"
    assert uv == {"--spacing"}
    assert t.get_emitted_vars(uv) == {"--spacing": "0.25rem"}

    uv_memo: set[str] = set()
    assert (
        t.evaluate_css_functions("calc(--theme(--pad) + --theme(--pad))", used_vars=uv_memo)
        == "calc(calc(var(--spacing) * 4) + calc(var(--spacing) * 4))"
    )
    assert uv_memo == {"--spacing"}

    uv_outer: set[str] = set()
    assert (
        t.evaluate_css_functions("calc(--theme(--outer) + --theme(--pad))", used_vars=uv_outer)
        == "calc(calc(calc(var(--spacing) * 4) + 1px) + calc(var(--spacing) * 4))"
    )
    assert uv_outer == {"--spacing"}

    uv_fb: set[str] = set()
    assert (
        t.evaluate_css_functions("--theme(--missing, --theme(--pad))", used_vars=uv_fb)
        == "calc(var(--spacing) * 4)"
    )
    assert uv_fb == {"--spacing"}

    uv_inline_var: set[str] = set()
    assert t.evaluate_css_functions("--theme(--b)", used_vars=uv_inline_var) == "#123"
    assert uv_inline_var == set()

    uv_legacy_c: set[str] = set()
    assert t.evaluate_css_functions("theme(colors.pad)", used_vars=uv_legacy_c) == (
        "calc(var(--spacing) * 4)"
    )
    assert uv_legacy_c == {"--spacing"}

    uv_legacy_op: set[str] = set()
    assert t.evaluate_css_functions("theme(colors.pad / 50%)", used_vars=uv_legacy_op) == (
        "color-mix(in oklab, calc(var(--spacing) * 4) 50%, transparent)"
    )
    assert uv_legacy_op == {"--spacing"}

    uv_legacy_sp: set[str] = set()
    assert t.evaluate_css_functions("theme(spacing.custom)", used_vars=uv_legacy_sp) == (
        "calc(var(--spacing) * 4)"
    )
    assert uv_legacy_sp == {"--spacing"}

    uv_bad_op: set[str] = set()
    with pytest.raises(CompileError):
        t.evaluate_css_functions("theme(colors.pad / 150%)", used_vars=uv_bad_op)
    assert uv_bad_op == set()

    uv_expr: set[str] = set()
    assert t.get_value_expr("--pad", used_vars=uv_expr) == "calc(var(--spacing) * 4)"
    assert uv_expr == {"--spacing"}

    t_normal = Theme.from_stylesheet(
        parse_css("@theme { --spacing: 0.25rem; --pad: --spacing(4); }")
    )
    uv_req: set[str] = set()
    assert t_normal.evaluate_css_functions("--theme(--pad inline)", used_vars=uv_req) == (
        "calc(var(--spacing) * 4)"
    )
    assert uv_req == {"--spacing"}
    uv_kw: set[str] = set()
    assert (
        t_normal.evaluate_css_functions("--theme(--pad)", used_vars=uv_kw, inline_theme_fn=True)
        == "calc(var(--spacing) * 4)"
    )
    assert uv_kw == {"--spacing"}

    # Reference-only dependency is never added to used_vars or emitted.
    t_ref = Theme.from_stylesheet(
        parse_css(
            "@theme reference { --spacing: 0.25rem; --ref: #abc; }\n"
            "@theme inline { --pad: --spacing(4); }"
        )
    )
    uv_ref: set[str] = set()
    assert t_ref.evaluate_css_functions("--theme(--pad)", used_vars=uv_ref) == (
        "calc(var(--spacing) * 4)"
    )
    assert uv_ref == set()
    assert t_ref.get_emitted_vars(uv_ref) == {}
    uv_ref_expr: set[str] = set()
    assert t_ref.get_value_expr("--ref", used_vars=uv_ref_expr) == "var(--ref)"
    assert uv_ref_expr == set()


def test_mixed_case_theme_cycle_legacy_errors_and_animate_reset() -> None:
    c1 = Theme(
        include_defaults=False,
        overrides={"--a": "Theme(colors.a)", "--color-a": "--theme(--a)"},
    )
    with pytest.raises(CompileError, match="Circular"):
        c1.evaluate_css_functions("--theme(--a)")
    with pytest.raises(CompileError, match="Circular"):
        c1.evaluate_css_functions("--theme(--color-a)")

    c2 = Theme(include_defaults=False, overrides={"--color-a": "Theme(colors.a)"})
    with pytest.raises(CompileError, match="Circular"):
        c2.evaluate_css_functions("--theme(--color-a)")

    c3 = Theme(
        include_defaults=False,
        overrides={"--color-a": "var(--a)", "--a": "tHeMe(colors.a)"},
    )
    with pytest.raises(CompileError, match="Circular"):
        c3.evaluate_css_functions("--theme(--color-a)")

    theme = Theme.defaults()
    for empty_fb in (
        "theme(colors.missing, )",
        "theme(colors.missing,   )",
        "theme(colors.red.500, )",
    ):
        with pytest.raises(CompileError, match="Empty fallback"):
            theme.evaluate_css_functions(empty_fb)

    for bad_path in (
        "theme(colors['red']500)",
        "theme(colors.red[500]extra)",
        "theme(spacing[2]5)",
        "theme(colors['red'] foo)",
        "theme(colors['red']500, red)",
    ):
        with pytest.raises(CompileError, match=r"Expected '\.' or '\[' after '\]'"):
            theme.evaluate_css_functions(bad_path)

    # --animate-*: initial clears --animate-* vars while keeping reusable @keyframes;
    # --*: initial clears both.
    anim_reset = Theme.from_stylesheet(
        parse_css('@import "pywind"; @theme { --animate-*: initial; }')
    )
    assert anim_reset.resolve_var("--animate-spin") is None
    assert anim_reset.has_namespace_reset("animate") is True
    assert sorted(anim_reset.keyframes) == ["bounce", "ping", "pulse", "spin"]
    assert anim_reset.get_emitted_keyframes(used_keyframes=set()) == {}

    full_reset = Theme.from_stylesheet(parse_css('@import "pywind"; @theme { --*: initial; }'))
    assert full_reset.resolve_var("--animate-spin") is None
    assert full_reset.keyframes == {}


def test_it4_theme_url_comment_and_scanner_safety() -> None:
    # Unquoted url(.../*...) and escaped/uppercase forms are skipped as URL tokens across scanners.
    for url_expr in (
        "url(x/*)",
        "URL(x/*)",
        "Url(x/*)",
        r"\75 rl(x/*)",
        r"u\72 l(x/*)",
        r"\75\72\6c (x/*)",
        "\\75\r\nrl(x/*)",
        "url(/*)",
        "url(  x/*  )",
        "url(data:text/plain;base64,/*)",
        r"url(a\29 /*)",
    ):
        assert _strip_css_comments(url_expr) == url_expr
        assert _find_matching_paren(f"({url_expr})", 0) == len(url_expr) + 1
        assert _split_first_top_level(f"{url_expr}, rest", ",") == (url_expr, " rest")
        assert _split_top_level(f"{url_expr}, b", ",") == [url_expr, " b"]
        assert extract_css_var_refs(url_expr) == ()

    # End-to-end Theme parsing, emission, resolution, and alpha_color on url(x/*).
    url_theme = Theme.from_stylesheet(
        parse_css(
            "@theme { --x: url(x/*); --y: url(a/*) var(--secret) url(b*/); } "
            "@theme inline { --secret: red; }"
        )
    )
    assert url_theme.get_emitted_vars(used_vars={"--x"}) == {"--x": "url(x/*)"}
    assert url_theme.resolve_var("--x", follow_refs=True) == "url(x/*)"
    assert url_theme.alpha_color("var(--x)", "50%").fallback == (
        "color-mix(in srgb, url(x/*) 50%, transparent)"
    )
    assert url_theme.get_emitted_vars(used_vars={"--y"}) == {"--y": "url(a/*) red url(b*/)"}

    # Adjacent var(), comments between unquoted URLs, and functional calls.
    assert extract_css_var_refs("url(a/*)var(--secret)") == ("--secret",)
    assert extract_css_var_refs("url(a/*) var(--secret) url(b*/)") == ("--secret",)
    assert extract_css_var_refs('url("http://x/var(--fake)")') == ()
    assert extract_css_var_refs("url(http://x/var--fake)") == ()
    assert extract_css_var_refs("var(url(x/*))") == ()
    assert _strip_css_comments("url(a/*) /* c */ url(b*/)") == "url(a/*)   url(b*/)"
    assert len(find_functional_calls("url(a/*) --value(length) url(b*/)")) == 1
    assert Theme.defaults().evaluate_css_functions("url(a/*) --spacing(4) url(b*/)") == (
        "url(a/*) calc(var(--spacing) * 4) url(b*/)"
    )

    # Quoted url("a" /* c */) and non-url/escaped negative cases.
    assert _strip_css_comments('url("a" /* c */)') == 'url("a"  )'
    assert extract_css_var_refs(r"\\var(--secret)") == ()
    assert extract_css_var_refs(r"\var(--secret)") == ()
    assert extract_css_var_refs("my-var(--secret)") == ()
    for non_url in ("my-url(x/*)", "2url(x/*)", r"\\url(x/*)"):
        with pytest.raises(CompileError, match="Unterminated CSS comment"):
            _strip_css_comments(non_url)
    for bad_url in ("url(x/* ", "url(a b)", 'url(a"b)', "url(a\x01b)", "url(a\\\nb)"):
        with pytest.raises(CompileError):
            _find_matching_paren(f"({bad_url})", 0)
    with pytest.raises(CompileError):
        _strip_css_comments("url(x/* ")


def test_it4_case_insensitive_var_comment_heads_opacity_and_alpha_used_vars() -> None:
    assert format_opacity("VAR(--a)") == "VAR(--a)"
    assert format_opacity("VaR(--a, 50%)") == "VaR(--a, 50%)"
    assert extract_css_var_refs("VAR(--secret)") == ("--secret",)
    assert extract_css_var_refs("VaR(--secret)") == ("--secret",)

    inline_var_theme = Theme.from_stylesheet(
        parse_css("@theme inline { --b: #123; } @theme { --a: VAR(--b); }")
    )
    assert inline_var_theme.get_emitted_vars(["--a"]) == {"--a": "#123"}

    emit_var_theme = Theme.from_stylesheet(parse_css("@theme { --b: #123; --a: VAR(--b); }"))
    assert emit_var_theme.get_emitted_vars(["--a"]) == {"--a": "VAR(--b)", "--b": "#123"}
    assert emit_var_theme.resolve_var("--a", follow_refs=True) == "#123"
    assert emit_var_theme.alpha_color("VAR(--b)", "50%").fallback == (
        "color-mix(in srgb, #123 50%, transparent)"
    )

    cyc_inline = Theme.from_stylesheet(
        parse_css("@theme inline { --b: VAR(--a); } @theme { --a: VAR(--b); }")
    )
    with pytest.raises(CompileError, match="Circular"):
        cyc_inline.get_emitted_vars(["--a"])

    cyc_self = Theme.from_stylesheet(parse_css("@theme { --a: VAR(--a); }"))
    with pytest.raises(CompileError, match="Circular"):
        cyc_self.evaluate_css_functions("--theme(--a)")
    with pytest.raises(CompileError, match="Circular"):
        cyc_self.evaluate_css_functions("--theme(--a inline)")

    # Comment-stripped var() heads in _substitute_vars() and _evaluate().
    cmt_theme = Theme(
        include_defaults=False,
        overrides={"--a": "var(/* c */ --b)", "--b": "#123"},
    )
    assert cmt_theme.resolve_var("--a", follow_refs=True) == "#123"
    assert cmt_theme.alpha_color("var(/* c */ --b)", "50%").fallback == (
        "color-mix(in srgb, #123 50%, transparent)"
    )
    cmt_emitted = Theme.from_stylesheet(parse_css("@theme inline { --b: #123; }")).with_overrides(
        {"--a": "var(/* c */ --b)", "--d": "VAR(/* c */ --undef, red)"}
    )
    assert cmt_emitted.get_emitted_vars(["--a", "--d"]) == {
        "--a": "#123",
        "--d": "var(--undef, red)",
    }
    assert cmt_emitted.resolve_var("--d", follow_refs=True) == "var(--undef, red)"
    cyc_cmt = Theme.from_stylesheet(parse_css("@theme inline { --b: var(--a); }")).with_overrides(
        {"--a": "var(/* c */ --b)"}
    )
    with pytest.raises(CompileError, match="Circular"):
        cyc_cmt.get_emitted_vars(["--a"])

    # format_opacity() pre-strips only ASCII space/tab and enforces ASCII digits.
    for bad_op in (
        "50%\f",
        "50%\n",
        "50%\r",
        "\f50%",
        "var(--a, 50%)\f",
        "calc(50%)\f",
        "\u0665\u0660%",
        "\u0660.\u0665",
    ):
        with pytest.raises(CompileError):
            format_opacity(bad_op)
    with pytest.raises(CompileError):
        Theme.defaults().evaluate_css_functions("--spacing(\u0664)")

    # --alpha() used_vars matches legacy theme() by recording only emittable refs.
    alpha_used_theme = Theme.from_stylesheet(
        parse_css("@theme { --op: 50%; } @theme inline { --inl: #111; }")
    )
    used_vars: set[str] = set()
    assert (
        alpha_used_theme.evaluate_css_functions(
            "--alpha(var(--undef) / var(--op))", used_vars=used_vars
        )
        == "color-mix(in oklab, var(--undef) var(--op), transparent)"
    )
    assert used_vars == {"--op"}
    used_inl: set[str] = set()
    alpha_used_theme.evaluate_css_functions("--alpha(var(--inl) / 50%)", used_vars=used_inl)
    assert used_inl == set()


def test_it4_theme_block_ident_and_keyframes_defense_in_depth() -> None:
    for bad_var in (
        "--a: red",
        "--a/*",
        "--a*/",
        '--a"',
        "--a'",
        "--a\\",
        "--a(",
        "--a)",
        "--foo*",
        "--color-**",
        "--a/-*",
        "color",
    ):
        blk = ThemeBlock(flags=frozenset(), variables=((bad_var, "initial"),), keyframes=())
        with pytest.raises(CompileError):
            Theme.from_stylesheet(Stylesheet(nodes=(blk,)))

    ok_blk = ThemeBlock(
        flags=frozenset(),
        variables=(("--*", "initial"), ("--café", "#f00"), ("--color-*", "initial")),
        keyframes=(),
    )
    ok_theme = Theme.from_stylesheet(Stylesheet(nodes=(ok_blk,)))
    assert ok_theme.resolve_var("--café") == "#f00"

    bad_kfs = (
        KeyframesBlock(name="", rules=(), raw_body=""),
        KeyframesBlock(name="</style>", rules=(), raw_body=""),
        KeyframesBlock(name="a;b", rules=(), raw_body=""),
        KeyframesBlock(name="k", rules=(), raw_body="from { content: '</style>'; }"),
        KeyframesBlock(name="k", rules=(), raw_body="from { content: 'a\x00b'; }"),
        KeyframesBlock(name="k", rules=(), raw_body="from { background: url(a\n); }"),
        KeyframesBlock(name="k", rules=(), raw_body="from { content: foo\\\n; }"),
        KeyframesBlock(name="k", rules=(), raw_body="/* unclosed"),
        KeyframesBlock(
            name="k",
            rules=(CSSRule(selector="<style>", declarations=(("opacity", "0"),)),),
            raw_body="",
        ),
        KeyframesBlock(
            name="k",
            rules=(CSSRule(selector="from", declarations=(("<p>", "0"),)),),
            raw_body="",
        ),
        KeyframesBlock(
            name="k",
            rules=(CSSRule(selector="from", declarations=(("content", "</style>"),)),),
            raw_body="",
        ),
    )
    for bad_kf in bad_kfs:
        kf_blk = ThemeBlock(flags=frozenset({"default"}), variables=(), keyframes=(bad_kf,))
        with pytest.raises(CompileError):
            Theme.from_stylesheet(Stylesheet(nodes=(kf_blk,)))
        with pytest.raises(CompileError):
            _format_keyframes_block(bad_kf)


def test_m8a_alpha_100_percent_and_calc_case_insensitive() -> None:
    theme = Theme.defaults()
    used_full: set[str] = set()
    assert (
        theme.evaluate_css_functions("--alpha(var(--color-teal-700) / 100%)", used_vars=used_full)
        == "var(--color-teal-700)"
    )
    assert "--color-teal-700" in used_full

    used_unit: set[str] = set()
    assert (
        theme.evaluate_css_functions("--alpha(var(--color-teal-700) / 1)", used_vars=used_unit)
        == "var(--color-teal-700)"
    )
    assert "--color-teal-700" in used_unit

    assert (
        theme.evaluate_css_functions("--alpha(#0b6680 / 0%)")
        == "color-mix(in oklab, #0b6680 0%, transparent)"
    )
    assert format_opacity("CALC(1 / 2)") == "CALC(1 / 2)"
    assert format_opacity("Calc(0.5)") == "Calc(0.5)"
