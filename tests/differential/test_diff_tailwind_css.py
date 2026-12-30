"""Differential parity tests comparing pywind.compile() against live tailwindcss@4.3.5.

Compares normalized CSS rule maps (wrapper chain + whitespace-normalized selector ->
declaration map) rather than raw byte order, and keeps an explicit separate test for
PyWind's documented intentional safety allowlist.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

from diff_oracle import DiffNodeEnv, run_tailwindcss_oracle

import pywind


def _load_css_inspect() -> Any:
    path = Path(__file__).resolve().parent.parent / "e2e" / "css_inspect.py"
    spec = importlib.util.spec_from_file_location("pywind_e2e_css_inspect", path)
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


css_inspect = _load_css_inspect()

_WS_RE = re.compile(r"\s+")
_COMB_WS_RE = re.compile(r"\s*([>+~])\s*")
_COMMA_WS_RE = re.compile(r"\s*,\s*")


def _norm_sel(selector: str) -> str:
    s = _WS_RE.sub(" ", selector.strip())
    s = s.replace(":where(*)", "*")
    s = _COMB_WS_RE.sub(r"\1", s)
    return _COMMA_WS_RE.sub(",", s)


def _norm_val(value: str) -> str:
    return _WS_RE.sub(" ", value.strip()).replace("'", '"')


def _walk_blocks(
    blocks: list[Any], ancestors: tuple[str, ...] = ()
) -> list[tuple[tuple[str, ...], Any]]:
    out: list[tuple[tuple[str, ...], Any]] = []
    for block in blocks:
        out.append((ancestors, block))
        if block.children:
            next_anc = (*ancestors, css_inspect.normalize_at_header(block.header))
            out.extend(_walk_blocks(list(block.children), next_anc))
    return out


def _rule_map(
    css: str, *, layer: str | None = "utilities"
) -> dict[tuple[tuple[str, ...], str], dict[str, str]]:
    out: dict[tuple[tuple[str, ...], str], dict[str, str]] = {}
    layer_tag = f"@layer {layer}" if layer is not None else None
    _, top_blocks = css_inspect.parse_blocks(css)
    for ancestors, block in _walk_blocks(top_blocks):
        if block.is_at_rule:
            continue
        if layer_tag is not None and layer_tag not in ancestors:
            continue
        if layer is None and any(a.startswith("@layer ") for a in ancestors):
            continue
        wrappers = tuple(a for a in ancestors if a != layer_tag)
        key = (wrappers, _norm_sel(block.header))
        decls = out.setdefault(key, {})
        for prop, values in css_inspect.extract_declarations(block).items():
            decls[prop] = _norm_val(values[-1])
    return out


def _find_matching_rule(
    rules: dict[tuple[tuple[str, ...], str], dict[str, str]],
    selector: str,
) -> dict[tuple[str, ...], dict[str, str]]:
    target = _norm_sel(selector)
    return {wrap: decls for (wrap, sel), decls in rules.items() if sel == target}


def test_diff_tailwind_core_utilities_and_values(diff_node_env: DiffNodeEnv) -> None:
    candidates = [
        "block",
        "flex",
        "hidden",
        "sticky",
        "z-50",
        "box-border",
        "float-start",
        "p-4",
        "px-6",
        "mt-2",
        "-mt-4",
        "w-1/2",
        "w-[calc(100%-2rem)]",
        "bg-[#0b6680]",
        "p-[26px]",
        "bg-[calc(100%-20px)]",
        "bg-[size:200%_100%]",
        "bg-[position:10px_20px]",
        "text-[length:var(--sz)]",
        "text-[color:var(--c)]",
        "font-[weight:600]",
        "font-[family-name:Inter]",
        "content-['foo\\_bar']",
        "object-top-left",
        "object-top-right",
        "object-bottom-left",
        "object-bottom-right",
        "shadow-2xs",
        "shadow-xs",
        "shadow-sm",
        "shadow-xl",
        "inset-shadow-sm",
        "drop-shadow-md",
        "text-shadow-lg",
        "rounded-xs",
        "rounded-4xl",
        "ring-offset-2",
        "decoration-2",
        "mask-t-from-10",
        "mask-t-from-[50%]",
        "aspect-4/3",
        "bg-teal-700/80",
        "2xl:flex",
        "dark:hover:bg-slate-900",
        "data-[open]:flex",
        "has-[:checked]:block",
        "[&>*]:p-2",
        "@container/sidebar",
        "in-[&_p]:flex",
        "in-[&_>_p]:flex",
        "in-[&>p,&>span]:flex",
        "in-[&p]:flex",
        "in-[&.a]:flex",
        "has-[&_p]:flex",
        "has-[&_>_p]:flex",
        "has-[&>p,&>span]:flex",
        "text-[10cap]",
        "text-[10ic]",
        "text-[10rcap]",
        "text-[10rch]",
        "text-[10rex]",
        "text-[10ric]",
        "text-[0.5rch]",
        "text-[.5rcap]",
        "text-[+1rex]",
        "text-[-1ic]",
        "text-[10CAP]",
        "text-[10RIC]",
        "border-[2ric]",
        "border-[2ic]",
        "ring-[0.5rch]",
        "outline-[0.5rch]",
        "stroke-[0.5rch]",
    ]

    pw_res = pywind.compile(classes=candidates, preflight=False)
    assert pw_res.unknown_candidates == ()
    pw_map = _rule_map(str(pw_res), layer="utilities")
    tw_css = run_tailwindcss_oracle(diff_node_env, candidates)
    tw_map = _rule_map(tw_css, layer="utilities")

    tw_sels = {sel for _, sel in tw_map}
    pw_sels = {sel for _, sel in pw_map}

    missing_sels = sorted(tw_sels - pw_sels)
    assert missing_sels == [], f"Missing selectors vs tailwindcss@4.3.5: {missing_sels}"
    extra_sels = sorted(pw_sels - tw_sels)
    assert extra_sels == [], f"Extra selectors vs tailwindcss@4.3.5: {extra_sels}"

    mismatches: list[tuple[str, dict[str, str], dict[str, str]]] = []
    for (tw_wrap, tw_sel), tw_decls in tw_map.items():
        pw_hits = _find_matching_rule(pw_map, tw_sel)
        if tw_wrap not in pw_hits:
            mismatches.append((f"{tw_wrap} {tw_sel}", {}, tw_decls))
            continue
        pw_decls = pw_hits[tw_wrap]
        if set(pw_decls) != set(tw_decls):
            mismatches.append((f"{tw_wrap} {tw_sel} [keys]", pw_decls, tw_decls))
            continue
        for prop, tw_val in tw_decls.items():
            pw_val = pw_decls[prop]
            if pw_val != tw_val:
                mismatches.append((f"{tw_wrap} {tw_sel} [{prop}]", {prop: pw_val}, {prop: tw_val}))
    assert set(pw_map) == set(tw_map), (
        "Rule key mismatch vs tailwindcss@4.3.5: "
        f"extra={sorted(set(pw_map) - set(tw_map))[:10]} "
        f"missing={sorted(set(tw_map) - set(pw_map))[:10]}"
    )
    assert mismatches == [], f"Rule mismatches vs tailwindcss@4.3.5: {mismatches[:10]}"


def test_diff_tailwind_theme_tokens_and_preflight(diff_node_env: DiffNodeEnv) -> None:
    candidates = ["bg-teal-700", "rounded-xs", "rounded-4xl", "drop-shadow-md", "shadow-sm"]
    pw_css = str(pywind.compile(classes=candidates, preflight=True))
    tw_css = run_tailwindcss_oracle(diff_node_env, candidates)

    pw_theme = css_inspect.get_theme_vars(pw_css)
    tw_theme = css_inspect.get_theme_vars(tw_css)
    for var_name, tw_val in tw_theme.items():
        assert _norm_val(pw_theme.get(var_name, "")) == _norm_val(tw_val), (
            f"Theme var {var_name}: pw={pw_theme.get(var_name)!r} tw={tw_val!r}"
        )

    for inlined in ("--shadow-2xs", "--shadow-xs", "--shadow-sm", "--shadow-xl"):
        assert inlined not in tw_theme
        assert inlined not in pw_theme

    pw_base = {sel for _, sel in _rule_map(pw_css, layer="base")}
    tw_base = {sel for _, sel in _rule_map(tw_css, layer="base")}
    for required_base in (
        "*, ::after, ::before, ::backdrop, ::file-selector-button",
        "html, :host",
        "img, svg, video, canvas, audio, iframe, embed, object",
    ):
        norm_req = _norm_sel(required_base)
        assert norm_req in tw_base
        assert norm_req in pw_base


def test_diff_tailwind_directives_utility_custom_variant_theme_source(
    diff_node_env: DiffNodeEnv,
) -> None:
    tw_input = """@import "tailwindcss";
@theme {
  --color-brand: #0b6680;
}
@theme inline {
  --color-inlined: #778899;
  --color-ink: var(--color-slate-900);
}
@custom-variant hocus (&:hover, &:focus);
@utility card-pad {
  padding: 1.5rem;
}
@source inline("bg-emerald-700");
.a2 { color: --alpha(#0b6680 / 0%); }
.a3 { color: --alpha(var(--color-teal-700) / 100%); }
"""
    pw_input = tw_input.replace('@import "tailwindcss";', '@import "pywind";')
    candidates = ["bg-brand", "text-inlined", "text-ink", "hocus:flex", "card-pad"]
    pw_res = pywind.compile(css=pw_input, classes=candidates, preflight=False)
    assert pw_res.unknown_candidates == ()
    pw_css = str(pw_res)
    tw_css = run_tailwindcss_oracle(diff_node_env, candidates, css_input=tw_input)

    pw_util = _rule_map(pw_css, layer="utilities")
    tw_util = _rule_map(tw_css, layer="utilities")
    for (tw_wrap, tw_sel), tw_decls in tw_util.items():
        if tw_sel in {".bg-emerald-700", ".bg-brand", ".text-inlined", ".card-pad"}:
            pw_hits = _find_matching_rule(pw_util, tw_sel)
            assert tw_wrap in pw_hits, f"Missing {tw_wrap} {tw_sel} in PyWind"
            assert pw_hits[tw_wrap] == tw_decls, (tw_sel, pw_hits[tw_wrap], tw_decls)

    # Known divergence locked by tests/unit/test_theme.py:1322: @theme inline recursively
    # resolves var() chains (oklch(...)) rather than TW4's one-level var(--color-slate-900).
    assert _find_matching_rule(tw_util, ".text-ink")[()] == {"color": "var(--color-slate-900)"}
    assert _find_matching_rule(pw_util, ".text-ink")[()] == {"color": "oklch(20.8% 0.042 265.755)"}

    assert _find_matching_rule(pw_util, r".hocus\:flex:hover")[()] == {"display": "flex"}
    assert _find_matching_rule(pw_util, r".hocus\:flex:focus")[()] == {"display": "flex"}

    pw_top = _rule_map(pw_css, layer=None)
    tw_top = _rule_map(tw_css, layer=None)
    for sel in (".a2", ".a3"):
        tw_hits = _find_matching_rule(tw_top, sel)
        pw_hits = _find_matching_rule(pw_top, sel)
        assert tw_hits == pw_hits, (sel, pw_hits, tw_hits)


def test_intentional_safety_allowlist(diff_node_env: DiffNodeEnv) -> None:
    """Explicitly guard PyWind safety hardenings where TW4.3.5 emits invalid/unsafe CSS."""
    quoted_cases = [
        'has-[&[data-x="&"]]:flex',
        'group-[&[data-x="&"]]:flex',
        'not-[&[data-x="&"]]:flex',
    ]
    res_q = pywind.compile(classes=quoted_cases, preflight=False)
    assert res_q.unknown_candidates == ()
    assert '[data-x="&"]' in str(res_q)

    rejected_cases = [
        "has-[&]:flex",
        "has-[&&]:flex",
        "has-[&_&]:flex",
        "has-[div&]:flex",
        "has-[&:is(&p)]:flex",
        "in-[&:is(&p)]:flex",
        "has-[&>]:flex",
        "in-[&>]:flex",
        "not-[&.a>]:flex",
        "not-[.a>]:flex",
        "group-[.a>]:flex",
        "peer-[.a>]:flex",
    ]
    res_rej = pywind.compile(classes=rejected_cases, preflight=False)
    assert set(res_rej.unknown_candidates) == set(rejected_cases)
    tw_css = run_tailwindcss_oracle(diff_node_env, ["not-[&.a>]:flex", "group-[.a>]:flex"])
    assert ".a >" in tw_css


def test_diff_tailwind_math_values4(diff_node_env: DiffNodeEnv) -> None:
    """Compare nested math functions, unary -calc, and Values 4 constants vs live TW4.3.5."""
    candidates = [
        "w-[calc(100%-calc(10px+20px))]",
        "w-[calc(-calc(10px+20px))]",
        "w-[calc(10px-(-calc(1+2)))]",
        "w-[calc(100%--calc(10px+20px))]",
        "w-[calc(10px-CALC(1+2))]",
        "w-[calc(10px-1e-2-calc(1+2))]",
        "w-[calc(100%-round(nearest,50%-10px,5px))]",
        "w-[calc(100%-min(10px,2rem-5px))]",
        "w-[calc(100%-clamp(1rem,2vw+0.5rem,3rem))]",
        "w-[calc(100%-(10px+20px))]",
        "w-[calc(-(-5px+2px))]",
        "w-[-calc(10px+20px)]",
        "top-[-min(10px,2rem-5px)]",
        "m-[10px_-calc(10px+20px)]",
        "[transform:translateX(-calc(10px+20px))]",
        "[rotate:-calc(10deg+5deg)]",
        "[--x:-calc(1px+2px)]",
        "w-[round(nearest,100%-2rem,10px)]",
        "w-[mod(100%-2rem,10px)]",
        "w-[calc(e-1px)]",
        "w-[calc(pi-1px)]",
    ]
    pw_res = pywind.compile(classes=candidates, preflight=False)
    assert pw_res.unknown_candidates == ()
    pw_map = _rule_map(str(pw_res), layer="utilities")
    tw_css = run_tailwindcss_oracle(diff_node_env, candidates)
    tw_map = _rule_map(tw_css, layer="utilities")

    tw_sels = {sel for _, sel in tw_map}
    pw_sels = {sel for _, sel in pw_map}
    missing_sels = sorted(tw_sels - pw_sels)
    assert missing_sels == [], f"Missing selectors vs tailwindcss@4.3.5: {missing_sels}"
    extra_sels = sorted(pw_sels - tw_sels)
    assert extra_sels == [], f"Extra selectors vs tailwindcss@4.3.5: {extra_sels}"
    for (tw_wrap, tw_sel), tw_decls in tw_map.items():
        pw_hits = _find_matching_rule(pw_map, tw_sel)
        assert tw_wrap in pw_hits, f"Missing {tw_wrap} {tw_sel}"
        pw_decls = pw_hits[tw_wrap]
        assert set(pw_decls) == set(tw_decls), (tw_sel, pw_decls, tw_decls)
        for prop, tw_val in tw_decls.items():
            # Only normalize whitespace after commas; binary +/- operator spacing stays exact.
            assert _COMMA_WS_RE.sub(",", pw_decls[prop]) == _COMMA_WS_RE.sub(",", tw_val), (
                tw_sel,
                prop,
                pw_decls[prop],
                tw_val,
            )
    assert set(pw_map) == set(tw_map), (
        "Rule key mismatch vs tailwindcss@4.3.5: "
        f"extra={sorted(set(pw_map) - set(tw_map))[:10]} "
        f"missing={sorted(set(tw_map) - set(pw_map))[:10]}"
    )
