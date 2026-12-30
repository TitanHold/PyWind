"""Unit tests for Pass 03 deterministic layered emitter, minifier, and Source Map v3."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import pytest

from pywind.css_parser import CSSRule, ImportDirective, KeyframesBlock, parse_css
from pywind.emitter import (
    _compute_external_map_url,
    _encode_vlq,
    _escape_import_target,
    _is_raw_comment,
    _minify_css,
    _neutralize_comment_text,
    _render_declaration,
    emit_css,
)
from pywind.errors import CompileError
from pywind.resolver import ResolvedGraph, ResolvedRule, resolve_candidates
from pywind.theme import Theme

_VLQ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_VLQ_INDEX = {ch: idx for idx, ch in enumerate(_VLQ_CHARS)}


def _decode_vlq_segment(seg: str) -> list[int]:
    values: list[int] = []
    i = 0
    n = len(seg)
    while i < n:
        result = 0
        shift = 0
        while True:
            assert i < n, f"Truncated VLQ segment: {seg!r}"
            digit = _VLQ_INDEX[seg[i]]
            i += 1
            result |= (digit & 0x1F) << shift
            shift += 5
            if (digit & 0x20) == 0:
                break
        negative = (result & 1) == 1
        magnitude = result >> 1
        values.append(-magnitude if negative else magnitude)
    return values


def _decode_mappings(mappings: str) -> list[list[list[int]]]:
    if not mappings:
        return []
    lines: list[list[list[int]]] = []
    prev_src = 0
    prev_orig_line = 0
    prev_orig_col = 0
    prev_name = 0
    for line in mappings.split(";"):
        prev_gen_col = 0
        row: list[list[int]] = []
        if line:
            for seg in line.split(","):
                deltas = _decode_vlq_segment(seg)
                assert len(deltas) in (1, 4, 5)
                gen_col = prev_gen_col + deltas[0]
                prev_gen_col = gen_col
                if len(deltas) == 1:
                    row.append([gen_col])
                    continue
                src_idx = prev_src + deltas[1]
                orig_line = prev_orig_line + deltas[2]
                orig_col = prev_orig_col + deltas[3]
                prev_src, prev_orig_line, prev_orig_col = src_idx, orig_line, orig_col
                if len(deltas) == 5:
                    name_idx = prev_name + deltas[4]
                    prev_name = name_idx
                    row.append([gen_col, src_idx, orig_line, orig_col, name_idx])
                else:
                    row.append([gen_col, src_idx, orig_line, orig_col])
        lines.append(row)
    return lines


def _resolve(css: str, candidates: list[str], *, preflight: bool = True) -> ResolvedGraph:
    sheet = parse_css(css)
    theme = Theme.from_stylesheet(sheet)
    return resolve_candidates(candidates, sheet, theme, include_preflight=preflight)


# ---------------------------------------------------------------------------
# Layer ordering & canonical structure
# ---------------------------------------------------------------------------


def test_layer_order_omits_properties_when_unused() -> None:
    graph = _resolve('@import "pywind";', ["flex", "p-4"], preflight=True)
    css, smap = emit_css(graph)
    assert smap is None
    assert css.startswith("@layer theme, base, components, utilities;\n")
    assert "@layer properties" not in css
    assert "@property " not in css


def test_layer_order_includes_properties_and_margin_trim_when_used() -> None:
    graph = _resolve('@import "pywind";', ["border", "rotate-x-45"], preflight=False)
    css, _ = emit_css(graph)
    assert css.startswith("@layer properties, theme, base, components, utilities;\n")
    assert "@layer properties {" in css
    assert "margin-trim: block" in css
    assert "@property --tw-border-style {" in css
    assert "@property --tw-rotate-x {" in css
    assert css.index("@layer properties {") < css.index("@layer utilities {")
    assert css.index("@layer utilities {") < css.index("@property --tw-border-style {")


def test_preserved_imports_custom_layers_and_unlayered_rules() -> None:
    source = (
        '@import "https://example.com/a.css" layer(vendor) supports(display: grid) '
        "(width < 48rem);\n"
        '@import "pywind";\n'
        "@layer components { .card { padding: 1rem; } }\n"
        "@layer overrides { .special { color: red; } }\n"
        ".unlayered { color: blue; }\n"
        "@keyframes customPulse { from { opacity: 0; } to { opacity: 1; } }\n"
    )
    graph = _resolve(source, ["flex"], preflight=False)
    css, _ = emit_css(graph)
    imp_pos = css.index('@import "https://example.com/a.css"')
    order_pos = css.index("@layer theme, base, components, utilities;")
    comp_pos = css.index("@layer components {")
    util_pos = css.index("@layer utilities {")
    ovr_pos = css.index("@layer overrides {")
    unlay_pos = css.index(".unlayered {")
    kf_pos = css.index("@keyframes customPulse {")
    assert imp_pos < order_pos < comp_pos < util_pos < ovr_pos < unlay_pos < kf_pos
    assert "(width < 48rem)" in css
    assert "layer(vendor)" in css
    assert "supports(display: grid)" in css


def test_preflight_captures_used_theme_font_vars_and_placeholder_fallback() -> None:
    source = (
        '@import "pywind";\n'
        '@theme { --font-sans: "Inter", sans-serif; --font-mono: "JetBrains Mono", monospace; }\n'
    )
    graph = _resolve(source, [], preflight=True)
    css, _ = emit_css(graph)
    assert "--default-font-family: var(--font-sans);" in css
    assert '--font-sans: "Inter", sans-serif;' in css
    assert "--default-mono-font-family: var(--font-mono);" in css
    assert '--font-mono: "JetBrains Mono", monospace;' in css
    assert (
        "      color: currentcolor;\n"
        "      color: color-mix(in oklab, currentcolor 50%, transparent);" in css
    )


def test_theme_keyframes_not_double_wrapped_and_tree_shaken() -> None:
    graph = _resolve('@import "pywind";', ["animate-spin"], preflight=False)
    css, _ = emit_css(graph)
    assert "@keyframes spin {" in css
    assert "@keyframes spin {\n    @keyframes" not in css
    assert "@keyframes bounce" not in css


def test_custom_layer_order_with_property_refs_prepends_properties() -> None:
    theme = Theme(include_defaults=False)
    graph = ResolvedGraph(
        layer_order=("components", "utilities"),
        preflight_enabled=True,
        emit_utilities=True,
        theme=theme,
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".x",
                declarations=(("color", "red"),),
            ),
            ResolvedRule(
                layer="extra",
                selector=".e",
                declarations=(("color", "green"),),
            ),
            ResolvedRule(
                layer=None,
                selector=".u",
                declarations=(("color", "blue"),),
            ),
        ),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset({"--tw-border-style"}),
    )
    css, _ = emit_css(graph)
    assert css.startswith("@layer properties, components, utilities;\n")
    assert "@layer extra {" in css
    assert "@layer base {" in css
    assert "\n.u {\n  color: blue;\n}" in css


# ---------------------------------------------------------------------------
# DAG-safe iterative traversal, cycle detection, and budget guards
# ---------------------------------------------------------------------------


def test_dag_shared_children_all_emitted() -> None:
    graph = _resolve('@import "pywind";', ["marker:before:hover:text-sky-400"], preflight=False)
    css, _ = emit_css(graph)
    for sel in (
        r".marker\:before\:hover\:text-sky-400 ::marker::before",
        r".marker\:before\:hover\:text-sky-400::marker::before",
        r".marker\:before\:hover\:text-sky-400 ::-webkit-details-marker::before",
        r".marker\:before\:hover\:text-sky-400::-webkit-details-marker::before",
    ):
        assert sel in css
    assert css.count("&:hover {") == 4


def test_cyclic_resolved_rule_raises_compile_error() -> None:
    a = ResolvedRule(layer="utilities", selector=".a", declarations=(("color", "red"),))
    b = ResolvedRule(layer="utilities", selector=".b", children=(a,))
    object.__setattr__(a, "children", (b,))
    graph = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=Theme(include_defaults=False),
        rules=(a,),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    with pytest.raises(CompileError, match="Cyclic"):
        emit_css(graph)


def test_deep_nested_rules_no_recursion_error() -> None:
    node = ResolvedRule(layer="utilities", selector=".leaf", declarations=(("color", "red"),))
    for i in range(1500):
        node = ResolvedRule(layer="utilities", selector=f".n{i}", children=(node,))
    graph = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=Theme(include_defaults=False),
        rules=(node,),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    css, _ = emit_css(graph)
    assert ".leaf {" in css
    assert ".n1499 {" in css


def test_dag_bomb_hits_byte_budget_guard() -> None:
    node = ResolvedRule(
        layer="utilities",
        selector=".l",
        declarations=(("content", '"0123456789abcdef0123456789abcdef"'),),
    )
    for _ in range(25):
        node = ResolvedRule(layer="utilities", selector=".d", children=(node, node))
    graph = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=Theme(include_defaults=False),
        rules=(node,),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    with pytest.raises(CompileError, match="budget"):
        emit_css(graph)


# ---------------------------------------------------------------------------
# Contiguous wrapper merging (cascade-safe)
# ---------------------------------------------------------------------------


def test_contiguous_wrapper_merging_preserves_barriers() -> None:
    rules = (
        ResolvedRule(
            layer="utilities",
            selector=".a",
            declarations=(("display", "flex"),),
            wrappers=("@media (width >= 40rem)", "@supports (display: grid)"),
        ),
        ResolvedRule(
            layer="utilities",
            selector=".b",
            declarations=(("display", "grid"),),
            wrappers=("@media (width >= 40rem)", "@supports (display: grid)"),
        ),
        ResolvedRule(
            layer="utilities",
            selector=".barrier",
            declarations=(("color", "black"),),
        ),
        ResolvedRule(
            layer="utilities",
            selector=".c",
            declarations=(("display", "block"),),
            wrappers=("@media (width >= 40rem)",),
        ),
    )
    graph = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=Theme(include_defaults=False),
        rules=rules,
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    css, _ = emit_css(graph)
    assert css.count("@media (width >= 40rem) {") == 2
    assert css.count("@supports (display: grid) {") == 1
    assert css.index(".a {") < css.index(".b {") < css.index(".barrier {") < css.index(".c {")


def test_contiguous_child_wrapper_merging() -> None:
    parent = ResolvedRule(
        layer="utilities",
        selector=".box",
        declarations=(("color", "red"),),
        children=(
            ResolvedRule(
                layer="utilities",
                selector="",
                wrappers=("@supports (color: color-mix(in lab, red, red))",),
                declarations=(("color", "blue"),),
            ),
            ResolvedRule(
                layer="utilities",
                selector="",
                wrappers=("@supports (color: color-mix(in lab, red, red))",),
                declarations=(("background", "green"),),
            ),
            ResolvedRule(
                layer="utilities",
                selector="&:hover",
                wrappers=("@media (hover: hover)",),
                declarations=(("opacity", "0.5"),),
            ),
        ),
    )
    graph = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=Theme(include_defaults=False),
        rules=(parent,),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    css, _ = emit_css(graph)
    assert css.count("@supports (color: color-mix(in lab, red, red)) {") == 1
    minified, _ = emit_css(graph, minify=True)
    assert minified.count("@supports (color:color-mix(in lab,red,red)){") == 1
    assert "opacity:.5" in minified


# ---------------------------------------------------------------------------
# Token-aware minifier
# ---------------------------------------------------------------------------


def test_minifier_handles_comments_urls_escapes_calc_and_empty_props() -> None:
    raw = (
        "/*! keep me */ /*!*/ /* drop me */ "
        ".a, .b { color : red; margin: -0.5rem 0.25rem 10.5px; "
        "content: '/* keep */ ;} 0.5rem'; "
        "background: url(data:image/svg+xml;utf8,<svg/>); "
        "width: calc(50% - 1rem); grid-template-columns: 1fr 2fr; "
        "--tw-drop-shadow: ; --tw-empty: ; }\n"
        ".\\32 xl\\:flex ::marker { display: flex; }\n"
        "@media (hover: hover) { .c { opacity: 0.5; } }\n"
        "@supports (color: color-mix(in lab, red, red)) { .v0.1 { color: green; } }\n"
        "p /* sep */ span { color: blue; }\n"
    )
    out = _minify_css(raw)
    assert "/*! keep me */" in out
    assert "/*!*/" not in out
    assert "drop me" not in out
    assert ".a,.b{" in out
    assert "color:red;" in out
    assert "margin:-.5rem .25rem 10.5px" in out
    assert "'/* keep */ ;} 0.5rem'" in out
    assert "url(data:image/svg+xml;utf8,<svg/>)" in out
    assert "calc(50% - 1rem)" in out
    assert "1fr 2fr" in out
    assert "--tw-drop-shadow: ;" in out
    assert "--tw-empty: }" in out
    assert r".\32 xl\:flex ::marker{display:flex}" in out
    assert "@media (hover:hover){.c{opacity:.5}}" in out
    assert "@supports (color:color-mix(in lab,red,red)){.v0.1{color:green}}" in out
    assert "p span{color:blue}" in out
    assert _minify_css("*, ::after, ::before, ::backdrop { box-sizing: border-box; }") == (
        "*,::after,::before,::backdrop{box-sizing:border-box}"
    )
    assert "\n" not in out
    assert ";}" not in out.replace("'/* keep */ ;} 0.5rem'", "")


def test_minifier_empty_and_hex_escape_crlf_and_quoted_url() -> None:
    assert _minify_css("   /* only */  ") == ""
    assert _minify_css("a{content:'foo\\\r\nbar';background:url(\"a;b)c\");}") == (
        "a{content:'foo\\\r\nbar';background:url(\"a;b)c\")}"
    )
    assert _minify_css(".\\32\r\nxl{display:flex}") == ".\\32 xl{display:flex}"
    assert _minify_css(".a{background:URL(a(b)c)}") == ".a{background:URL(a(b)c)}"
    assert _minify_css(".a{--tw-x: }") == ".a{--tw-x: }"


def test_emit_css_minified_strips_non_important_raw_comments_and_empty_banners() -> None:
    base = _resolve(
        '@import "pywind";\n/* remove this */\n/*!*/\n/*! license 1 */\n',
        ["p-1", "2xl:flex", "basis-[calc(50%_-_1rem)]"],
        preflight=False,
    )
    graph = ResolvedGraph(
        layer_order=base.layer_order,
        preflight_enabled=base.preflight_enabled,
        emit_utilities=base.emit_utilities,
        theme=base.theme,
        rules=base.rules,
        raw_rules=(
            *base.raw_rules,
            ResolvedRule(
                layer=None,
                selector="",
                raw_css="/* </style><script>alert(1)</script> */",
            ),
        ),
        used_vars=base.used_vars,
        used_keyframes=base.used_keyframes,
        property_refs=base.property_refs,
    )
    minified, _ = emit_css(graph, minify=True)
    assert "remove this" not in minified
    assert "/*!*/" not in minified
    assert "/*! license 1 */" in minified
    assert "</style" not in minified.lower()
    assert "<script" not in minified.lower()
    assert ".25rem" in minified
    assert r".\32 xl\:flex" in minified
    assert "calc(50% - 1rem)" in minified
    assert "\n" not in minified

    expanded, _ = emit_css(graph, minify=False)
    assert "<\\/style>" in expanded
    assert "<\\/script>" in expanded
    assert "</style" not in expanded.lower()
    assert "<script" not in expanded.lower()


# ---------------------------------------------------------------------------
# Source Map v3 & ECMA-426 Base64 VLQ
# ---------------------------------------------------------------------------


def test_vlq_known_vectors_and_round_trip() -> None:
    assert _encode_vlq(0) == "A"
    assert _encode_vlq(1) == "C"
    assert _encode_vlq(-1) == "D"
    assert _encode_vlq(16) == "gB"
    for val in (-1000, -33, -16, -1, 0, 1, 15, 16, 31, 32, 1024):
        assert _decode_vlq_segment(_encode_vlq(val)) == [val]


def test_emit_css_inline_sourcemap_expanded_and_minified() -> None:
    source = '@import "pywind";\n@theme { --color-brand: #0b6680; }\n.x { color: red; }\n'
    graph = _resolve(source, ["flex", "bg-brand"], preflight=False)
    for mini in (False, True):
        css, smap_json = emit_css(
            graph,
            minify=mini,
            sourcemap="inline",
            sources_content={"styles/input.css": source},
        )
        assert smap_json is not None
        match = re.search(
            r"/\*# sourceMappingURL=data:application/json;charset=utf-8;base64,"
            r"([A-Za-z0-9+/=]+) \*/\Z",
            css,
        )
        assert match is not None
        decoded = base64.b64decode(match.group(1), validate=True).decode("utf-8")
        assert decoded == smap_json
        data = json.loads(smap_json)
        assert data["version"] == 3
        assert data["sourceRoot"] == ""
        assert data["sources"] == ["styles/input.css"]
        assert data["sourcesContent"] == [source]
        rows = _decode_mappings(data["mappings"])
        assert any(rows)
        for row in rows:
            for seg in row:
                assert seg[0] >= 0
                if len(seg) >= 4:
                    assert 0 <= seg[1] < len(data["sources"])
                    assert seg[2] >= 0
                    assert seg[3] >= 0
                if len(seg) == 5:
                    assert 0 <= seg[4] < len(data["names"])


def test_emit_css_external_sourcemap_urls_and_json_html_escaping(tmp_path: Path) -> None:
    source = '@import "pywind";\n/* </style><script> */'
    graph = _resolve('@import "pywind";', ["flex"], preflight=False)
    out_css = tmp_path / "dist" / "app.css"
    custom_map = tmp_path / "maps" / "custom.css.map"
    css_true, smap_true = emit_css(
        graph,
        sourcemap=True,
        output_path=out_css,
        sources_content={"input.css": source},
    )
    assert smap_true is not None
    assert "/*# sourceMappingURL=app.css.map */" in css_true
    assert "</style" not in smap_true.lower()
    assert "<script" not in smap_true.lower()
    assert "\\u003c" in smap_true
    assert json.loads(smap_true)["file"] == "app.css"

    css_no_out, _ = emit_css(graph, sourcemap=True)
    assert "/*# sourceMappingURL=pywind.css.map */" in css_no_out

    css_path, _ = emit_css(
        graph,
        sourcemap=custom_map,
        output_path=out_css,
    )
    assert "/*# sourceMappingURL=../maps/custom.css.map */" in css_path

    css_path_no_out, smap_path_no_out = emit_css(graph, sourcemap=custom_map)
    assert "/*# sourceMappingURL=custom.css.map */" in css_path_no_out
    assert smap_path_no_out is not None
    assert "file" not in json.loads(smap_path_no_out)

    css_empty_graph, smap_empty = emit_css(
        _resolve("", [], preflight=False),
        sourcemap="inline",
    )
    assert smap_empty is not None
    empty_data = json.loads(smap_empty)
    assert empty_data == {
        "version": 3,
        "sourceRoot": "",
        "sources": ["<input>"],
        "sourcesContent": [None],
        "names": ["@layer theme, base, components, utilities"],
        "mappings": "AAAAA",
    }
    expected_b64 = base64.b64encode(smap_empty.encode("utf-8")).decode("ascii")
    assert css_empty_graph.endswith(
        f"/*# sourceMappingURL=data:application/json;charset=utf-8;base64,{expected_b64} */"
    )

    truly_empty_css, truly_empty_sm = emit_css(_bare_graph(layer_order=()), sourcemap="inline")
    assert truly_empty_sm is not None
    assert json.loads(truly_empty_sm)["mappings"] == ""
    assert truly_empty_css.startswith("/*# sourceMappingURL=data:application/json;")


def test_invalid_sourcemap_mode_and_url_sanitization() -> None:
    graph = _resolve('@import "pywind";', ["flex"], preflight=False)
    with pytest.raises(CompileError, match="Invalid sourcemap mode"):
        emit_css(graph, sourcemap="invalid")  # type: ignore[arg-type]
    with pytest.raises(CompileError, match="control character"):
        _compute_external_map_url(Path("bad\n.map"), None)
    with pytest.raises(CompileError, match="Unsafe sequence"):
        _compute_external_map_url(Path("a/bad*/x.map"), Path("a/app.css"))
    with pytest.raises(CompileError, match="Unsafe sequence"):
        _compute_external_map_url(Path("<script.map"), None)
    with pytest.raises(CompileError, match="Unsafe sequence"):
        _compute_external_map_url(Path("a/b</style.map"), Path("a/app.css"))
    assert _compute_external_map_url(Path("a b<c>.map"), None) == "a%20b%3Cc%3E.map"


# ---------------------------------------------------------------------------
# Security: </style, <script, null bytes across programmatic IR
# ---------------------------------------------------------------------------


def test_escape_import_target_and_comment_neutralization() -> None:
    escaped = _escape_import_target('a"b\\c\nd\re\ff\x00</style>')
    assert '\\"' in escaped
    assert "\\\\" in escaped
    assert "\\a " in escaped
    assert "\\d " in escaped
    assert "\\c " in escaped
    assert "\ufffd" in escaped
    assert "\\3c /style>" in escaped
    assert "</style" not in escaped.lower()
    assert _neutralize_comment_text("/* </STYLE> <Script> <datalist> */") == (
        "/* <\\/STYLE> <\\/Script> <datalist> */"
    )
    with pytest.raises(CompileError, match="null byte"):
        _neutralize_comment_text("a\x00b")


def test_programmatic_ir_security_validations() -> None:
    base_theme = Theme(include_defaults=False)

    bad_selector = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=base_theme,
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".a</STYLE>",
                declarations=(("color", "red"),),
            ),
        ),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    with pytest.raises(CompileError, match="HTML breakout"):
        emit_css(bad_selector)

    bad_import = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=base_theme,
        rules=(),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
        css_imports=(ImportDirective(target="a.css", options={"media": "</style>"}),),
    )
    with pytest.raises(CompileError, match="HTML breakout"):
        emit_css(bad_import)

    bad_kf = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=base_theme,
        rules=(),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
        custom_keyframes=(
            KeyframesBlock(name="k", rules=(), raw_body="from { content: '<script>'; }"),
        ),
    )
    with pytest.raises(CompileError, match="HTML breakout"):
        emit_css(bad_kf)

    bad_null_decl = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=base_theme,
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".a",
                declarations=(("color", "r\x00d"),),
            ),
        ),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    with pytest.raises(CompileError, match="null byte"):
        emit_css(bad_null_decl)

    raw_kf_only = ResolvedGraph(
        layer_order=("utilities",),
        preflight_enabled=False,
        emit_utilities=True,
        theme=base_theme,
        rules=(),
        raw_rules=(),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
        custom_keyframes=(
            KeyframesBlock(name="rawkf", rules=(), raw_body="from { opacity: 0; }"),
            KeyframesBlock(
                name="structured",
                rules=(CSSRule(selector="to", declarations=(("opacity", "1"),)),),
                raw_body="",
            ),
            KeyframesBlock(name="emptykf", rules=(), raw_body=""),
        ),
    )
    kf_css, _ = emit_css(raw_kf_only)
    assert "@keyframes rawkf {" in kf_css
    assert "@keyframes structured {" in kf_css
    assert "@keyframes emptykf {" in kf_css
    kf_min, _ = emit_css(raw_kf_only, minify=True)
    assert "@keyframes rawkf{from{opacity:0}}" in kf_min
    assert "@keyframes structured{to{opacity:1}}" in kf_min
    assert "@keyframes emptykf{}" in kf_min


def test_raw_css_child_and_important_no_double_important() -> None:
    graph = _resolve('@import "pywind";', ["p-4!"], preflight=False)
    css, _ = emit_css(graph)
    assert "!important !important" not in css
    assert "!important;" in css

    raw_child_graph = ResolvedGraph(
        layer_order=("components",),
        preflight_enabled=False,
        emit_utilities=False,
        theme=Theme(include_defaults=False),
        rules=(),
        raw_rules=(
            ResolvedRule(
                layer="components",
                selector=".parent",
                children=(
                    ResolvedRule(layer="components", selector="", raw_css="/* inner note */"),
                    ResolvedRule(
                        layer="components",
                        selector="",
                        raw_css="@starting-style { opacity: 0; }",
                    ),
                ),
            ),
        ),
        used_vars=frozenset(),
        used_keyframes=frozenset(),
        property_refs=frozenset(),
    )
    out, _ = emit_css(raw_child_graph)
    assert "/* inner note */" in out
    assert "@starting-style { opacity: 0; }" in out
    out_min, _ = emit_css(raw_child_graph, minify=True)
    assert "inner note" not in out_min
    assert "@starting-style{opacity:0}" in out_min


# ---------------------------------------------------------------------------
# Iteration 2 regression tests (F1-F14, R1/R2 review findings)
# ---------------------------------------------------------------------------


def _bare_graph(**overrides: object) -> ResolvedGraph:
    defaults: dict[str, object] = {
        "layer_order": ("utilities",),
        "preflight_enabled": False,
        "emit_utilities": True,
        "theme": Theme(include_defaults=False),
        "rules": (),
        "raw_rules": (),
        "used_vars": frozenset(),
        "used_keyframes": frozenset(),
        "property_refs": frozenset(),
    }
    defaults.update(overrides)
    return ResolvedGraph(**defaults)  # type: ignore[arg-type]


def test_minifier_comment_separators_compound_selectors_and_banners() -> None:
    # F1: operators and at-rule keywords around stripped comments keep required spaces.
    assert _minify_css(".a{width:calc((10px)/*c*/- 2px)}") == ".a{width:calc((10px) - 2px)}"
    assert (
        _minify_css(".a{width:calc((100% - 1rem)/*c*/+ 2rem)}")
        == ".a{width:calc((100% - 1rem) + 2rem)}"
    )
    assert _minify_css(".a{width:calc((100%)/*c*/+ (2rem))}") == ".a{width:calc((100%) + (2rem))}"
    assert (
        _minify_css("@media (hover: hover) and/*c*/(min-width: 40rem){.a{color:red}}")
        == "@media (hover:hover) and (min-width:40rem){.a{color:red}}"
    )
    assert (
        _minify_css("@supports not/*c*/(display: grid){.a{color:red}}")
        == "@supports not (display:grid){.a{color:red}}"
    )
    assert (
        _minify_css("@media (width < 40rem) or/*c*/(hover: hover){.a{color:red}}")
        == "@media (width < 40rem) or (hover:hover){.a{color:red}}"
    )
    assert (
        _minify_css("@media (width < 40rem)/*c*/and (hover: hover){.a{color:red}}")
        == "@media (width < 40rem) and (hover:hover){.a{color:red}}"
    )
    assert (
        _minify_css(".a{width:calc(calc(1px + 2px)/*c*/+ 3px)}")
        == ".a{width:calc(calc(1px + 2px) + 3px)}"
    )
    assert _minify_css("div/*c*/span{color:red}") == "div span{color:red}"
    assert _minify_css(".\\32/*c*/0{color:red}") == ".\\32  0{color:red}"

    # R2-MAJOR-3: compound selectors stay compound; kept /*! preserves preceding descendant ws.
    assert _minify_css(".a/*c*/.b{color:red}") == ".a.b{color:red}"
    assert _minify_css("div/*c*/.foo{color:red}") == "div.foo{color:red}"
    assert _minify_css("a/*c*/#b{color:red}") == "a#b{color:red}"
    assert _minify_css('[a="1"]/*c*/[b="2"]{color:red}') == '[a="1"][b="2"]{color:red}'
    assert _minify_css("div:not(.a)/*c*/.b{color:red}") == "div:not(.a).b{color:red}"
    assert _minify_css("p /*! keep */span{color:blue}") == "p /*! keep */span{color:blue}"
    assert _minify_css("p /*! keep */ span{color:blue}") == "p /*! keep */span{color:blue}"

    # F11: no stray space after leading or rule-start kept /*! banners.
    assert _minify_css("/*! banner */\n.a{color:red}") == "/*! banner */.a{color:red}"
    assert _minify_css("/*! b1\nline2 */\n.a{color:red}") == "/*! b1\nline2 */.a{color:red}"
    assert _minify_css(".a { /*! b1 */ color: red; }") == ".a{/*! b1 */color:red}"
    assert (
        _minify_css("a{color:red /*! x */ ;background:blue}")
        == "a{color:red/*! x */;background:blue}"
    )
    assert _minify_css("a{margin:1rem /*! n */ 2rem}") == "a{margin:1rem /*! n */2rem}"


def test_minifier_semicolon_after_kept_comment_and_empty_custom_props() -> None:
    # R1-MAJOR-1 / R2-MAJOR-2 / F9: ';' preserved after decl ending in /*! comment.
    g_decl_cmt = _bare_graph(
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".x",
                declarations=(("color", "red /*! important note */"), ("background", "blue")),
            ),
            ResolvedRule(
                layer="utilities",
                selector=".a",
                declarations=(("--tw-x", "/*! k */"), ("color", "blue")),
            ),
            ResolvedRule(
                layer="utilities",
                selector=".b",
                declarations=(("--tw-y", "/* drop */"), ("color", "green")),
            ),
        ),
    )
    out, _ = emit_css(g_decl_cmt, minify=True)
    assert (
        out == "@layer utilities;@layer utilities{"
        ".x{color:red/*! important note */;background:blue}"
        ".a{--tw-x: /*! k */;color:blue}"
        ".b{--tw-y: ;color:green}}"
    )
    assert _render_declaration("--foo", "/* drop */", indent="", minify=True) == "--foo: "
    assert _minify_css(".a{.b{--tw-x: ;}--tw-y: ;}") == ".a{.b{--tw-x: }--tw-y: }"
    assert (
        _minify_css(".a { .b { color: red; } --tw-x: ; color: blue; }")
        == ".a{.b{color:red}--tw-x: ;color:blue}"
    )
    assert (
        _minify_css(".a { @media (min-width: 1px) { color: red; } --tw-x: ; }")
        == ".a{@media (min-width:1px){color:red}--tw-x: }"
    )

    # R2-MINOR-2: theme var minification uses declaration mode (trailing ';').
    class _StubTheme(Theme):
        def get_emitted_vars(self, used_vars: object = None) -> dict[str, str]:
            return {
                "--x": "/* drop */",
                "--y": "a : b",
                "--z": "red/*! keep */",
                "--w": "blue",
            }

    g_theme = _bare_graph(layer_order=("theme",), theme=_StubTheme(include_defaults=False))
    theme_min, _ = emit_css(g_theme, minify=True)
    assert (
        theme_min
        == "@layer theme;@layer theme{:root,:host{--x: ;--y:a:b;--z:red/*! keep */;--w:blue}}"
    )


def test_security_layers_single_comment_split_tags_structure_and_wrappers() -> None:
    # F2: layer names validated on graph.layer_order and rule.layer.
    for bad_layer in (
        "l_</style><script>alert(1)</script>",
        "</STYLE><SCRIPT>alert(1)</SCRIPT>",
        "l_foo\x00bar",
        "   ",
        "bad{layer}",
    ):
        with pytest.raises(CompileError):
            emit_css(_bare_graph(layer_order=(bad_layer,)), minify=True)
        with pytest.raises(CompileError):
            emit_css(
                _bare_graph(
                    rules=(
                        ResolvedRule(
                            layer=bad_layer,
                            selector=".a",
                            declarations=(("color", "red"),),
                        ),
                    ),
                ),
                minify=True,
            )

    # F3 / R1-MINOR-2: _is_raw_comment verifies exactly ONE closed CSS comment.
    assert (
        _is_raw_comment(
            ResolvedRule(layer=None, selector="", raw_css="/* a */ .secret { color: red; } /* b */")
        )
        is False
    )
    assert _is_raw_comment(ResolvedRule(layer=None, selector="", raw_css="/*/")) is False
    assert _is_raw_comment(ResolvedRule(layer=None, selector="", raw_css="/* ok */")) is True
    assert _is_raw_comment(ResolvedRule(layer=None, selector="", raw_css="/**/")) is True
    non_cmt_css, _ = emit_css(
        _bare_graph(
            raw_rules=(
                ResolvedRule(
                    layer=None,
                    selector="",
                    raw_css="/* a */ .secret { color: red; } /* b */",
                ),
            ),
        ),
        minify=True,
    )
    assert ".secret{color:red}" in non_cmt_css
    for bad_raw in ("/* a */ </style><script>alert(1)</script> /* b */", "/*/"):
        with pytest.raises(CompileError):
            emit_css(
                _bare_graph(
                    raw_rules=(
                        ResolvedRule(layer=None, selector="", raw_css=bad_raw, important=True),
                    ),
                ),
                minify=True,
            )

    # F8: </script neutralized in comments & split raw_rules caught by whole-output scan.
    assert _neutralize_comment_text("/*! </script> */") == "/*! <\\/script> */"
    split_g = _bare_graph(
        raw_rules=(
            ResolvedRule(layer=None, selector="", raw_css="/*x*/</sty", source_order=0),
            ResolvedRule(layer=None, selector="", raw_css="le><scr", source_order=1),
            ResolvedRule(layer=None, selector="", raw_css="ipt>alert(1)</script>", source_order=2),
        ),
    )
    with pytest.raises(CompileError, match="HTML breakout"):
        emit_css(split_g, minify=True)

    # F13: unbalanced delimiters, unclosed comments/url(), and javascript: rejected.
    evil_val = "red; } .evil { background: url(javascript:alert(1)); } .x { color: red"
    bad_graphs = [
        _bare_graph(
            rules=(
                ResolvedRule(layer="utilities", selector=".a", declarations=(("color", evil_val),)),
            ),
        ),
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    wrappers=("@media (a",),
                    declarations=(("color", "red"),),
                ),
            ),
        ),
        _bare_graph(
            raw_rules=(
                ResolvedRule(
                    layer=None,
                    selector="",
                    raw_css=".a { color: url('JAVASCRIPT:alert(1)'); }",
                ),
            ),
        ),
        _bare_graph(
            raw_rules=(
                ResolvedRule(layer=None, selector="", raw_css=".a { background: url(unclosed"),
            ),
        ),
        _bare_graph(
            raw_rules=(
                ResolvedRule(layer=None, selector="", raw_css=".a { color: javascript:alert(1); }"),
            ),
        ),
        _bare_graph(
            css_imports=(ImportDirective(target="a.css", options={"layer": True, "media": "(a"}),),
        ),
        _bare_graph(
            custom_keyframes=(
                KeyframesBlock(name="k", rules=(), raw_body="from { color: red; } }"),
            ),
        ),
        # R2-MINOR-4: merged duplicate wrapper header validated.
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    wrappers=("@media (hover: hover)",),
                    declarations=(("color", "red"),),
                ),
                ResolvedRule(
                    layer="utilities",
                    selector=".b",
                    wrappers=("@media (hover: hover) /* </style>\x00 */",),
                    declarations=(("color", "blue"),),
                ),
            ),
        ),
    ]
    for bg in bad_graphs:
        with pytest.raises(CompileError):
            emit_css(bg, minify=True)

    # Valid quoted brace and SVG data URI still pass.
    valid_g = _bare_graph(
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".a",
                declarations=(
                    ("content", '"a}b"'),
                    ("background", 'url("data:image/svg+xml,<svg/>")'),
                ),
            ),
        ),
    )
    valid_out, _ = emit_css(valid_g, minify=True)
    assert 'content:"a}b"' in valid_out
    assert 'url("data:image/svg+xml,<svg/>")' in valid_out

    # F14: child raw_css rule preserves non-empty wrappers (and skips empty stripped comment).
    wrapped_raw = _bare_graph(
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".p",
                children=(
                    ResolvedRule(
                        layer="utilities",
                        selector="",
                        raw_css=".wrapped-raw { color: red; }",
                        wrappers=("@media (min-width: 40rem)",),
                    ),
                    ResolvedRule(
                        layer="utilities",
                        selector="",
                        raw_css="/* dropped */",
                        wrappers=("@media (min-width: 50rem)",),
                    ),
                ),
            ),
        ),
    )
    wr_min, _ = emit_css(wrapped_raw, minify=True)
    assert "@media (min-width:40rem){.wrapped-raw{color:red}}" in wr_min
    assert "50rem" not in wr_min
    wr_exp, _ = emit_css(wrapped_raw, minify=False)
    assert "    @media (min-width: 40rem) {\n      .wrapped-raw { color: red; }\n    }" in wr_exp


def test_budget_accuracy_empty_memo_and_transparent_dag_children() -> None:
    # R2-MAJOR-4: empty DAG child memo hit emits no ';;', no ';}', and no blank lines.
    empty_child = ResolvedRule(layer="utilities", selector="")
    transparent_decl = ResolvedRule(
        layer="utilities",
        selector="",
        declarations=(("opacity", "0.5"),),
    )
    nested_transparent = ResolvedRule(
        layer="utilities",
        selector="",
        children=(transparent_decl,),
    )
    non_empty_child = ResolvedRule(
        layer="utilities",
        selector="&:hover",
        declarations=(("color", "blue"),),
    )
    p_dag2 = ResolvedRule(
        layer="utilities",
        selector=".p",
        declarations=(("color", "red"),),
        children=(
            empty_child,
            empty_child,
            nested_transparent,
            nested_transparent,
            non_empty_child,
        ),
    )
    out_dag2, _ = emit_css(_bare_graph(rules=(p_dag2,)), minify=True)
    assert out_dag2 == (
        "@layer utilities;@layer utilities{.p{color:red;opacity:.5;opacity:.5;&:hover{color:blue}}}"
    )
    out_dag2_exp, _ = emit_css(_bare_graph(rules=(p_dag2,)), minify=False)
    assert "\n\n" not in out_dag2_exp
    p_dag3 = ResolvedRule(
        layer="utilities",
        selector=".p",
        declarations=(("color", "red"),),
        children=(empty_child, empty_child),
    )
    out_dag3, _ = emit_css(_bare_graph(rules=(p_dag3,)), minify=True)
    assert out_dag3 == "@layer utilities;@layer utilities{.p{color:red}}"

    # F4: 300 nested wrappers succeed without false-positive 32 MiB budget error.
    w300 = tuple(f"@media (min-width: {i}px)" for i in range(300))
    w300_out, _ = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    declarations=(("color", "red"),),
                    wrappers=w300,
                ),
            ),
        ),
        minify=False,
    )
    assert len(w300_out) < 300_000
    assert ".a {" in w300_out

    # R2-MAJOR-5 & F5: unlayered 34 MiB selector and 150 x 300 KB selectors hit budget guard.
    with pytest.raises(CompileError, match="budget"):
        emit_css(_bare_graph(rules=(ResolvedRule(layer=None, selector=".a" * (17 * 1024 * 1024)),)))
    sel_300k = ".x" * 150_000
    with pytest.raises(CompileError, match="budget"):
        emit_css(
            _bare_graph(
                rules=tuple(ResolvedRule(layer="utilities", selector=sel_300k) for _ in range(150)),
            ),
            minify=True,
        )

    # F10: contiguous @media wrappers differing only in paren-internal whitespace merge.
    merged_media, _ = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    wrappers=("@media (width >= 40rem)",),
                    declarations=(("color", "red"),),
                ),
                ResolvedRule(
                    layer="utilities",
                    selector=".b",
                    wrappers=("@media  ( width >= 40rem )",),
                    declarations=(("color", "blue"),),
                ),
            ),
        ),
        minify=True,
    )
    assert merged_media.count("@media ") == 1

    # R2-MINOR-5: leading important banner hoisted before @layer, trailing stays after.
    banner_g = _bare_graph(
        raw_rules=(
            ResolvedRule(
                layer=None, selector="", raw_css="/*! top */", important=True, source_order=0
            ),
            ResolvedRule(
                layer="components", selector=".c", declarations=(("color", "red"),), source_order=1
            ),
            ResolvedRule(
                layer=None, selector="", raw_css="/*! foot */", important=True, source_order=2
            ),
        ),
    )
    banner_min, _ = emit_css(banner_g, minify=True)
    assert banner_min.startswith("/*! top */@layer ")
    assert banner_min.endswith("/*! foot */")


def test_sourcemap_cross_line_state_utf16_columns_and_linear_scaling() -> None:
    # F7: multi-line /*! banner and \\\n quoted string preserve exact names and mappings.
    ml_src = "/*! line1\nline2 */ .after { color: red; }"
    ml_graph = _resolve(ml_src, [], preflight=False)
    _, ml_sm_json = emit_css(
        ml_graph, minify=True, sourcemap="inline", sources_content={"b.css": ml_src}
    )
    assert ml_sm_json is not None
    assert json.loads(ml_sm_json)["names"] == [".after"]

    ml_str_g = _bare_graph(
        raw_rules=(
            ResolvedRule(
                layer=None,
                selector="",
                raw_css='.a { content: "line1\\\nline2"; } .b { color: red; }',
            ),
        ),
    )
    _, ml_str_sm_json = emit_css(ml_str_g, minify=True, sourcemap="inline")
    assert ml_str_sm_json is not None
    assert json.loads(ml_str_sm_json)["names"] == [".a", ".b"]

    # Expanded multi-line comment does not leak comment lines as mappings.
    exp_cmt_g = _bare_graph(
        raw_rules=(
            ResolvedRule(layer=None, selector="", raw_css="/* line1\nline2\n*/", source_order=0),
            ResolvedRule(
                layer=None, selector=".after", declarations=(("color", "red"),), source_order=1
            ),
        ),
    )
    _, exp_cmt_sm = emit_css(exp_cmt_g, minify=False, sourcemap="inline")
    assert exp_cmt_sm is not None
    assert json.loads(exp_cmt_sm)["names"] == ["@layer utilities", ".after", "color"]

    # F12: ECMA-426 UTF-16 code-unit columns for astral emoji in orig_col and gen_col.
    astral_src = '/* \U0001f680\U0001f680\U0001f680 */ .uni { content: "caf\xe9"; }'
    g_astral = _bare_graph(
        layer_order=(),
        rules=(
            ResolvedRule(layer=None, selector=".uni", declarations=(("content", '"caf\xe9"'),)),
        ),
    )
    _, sm_json = emit_css(
        g_astral,
        minify=False,
        sourcemap="inline",
        sources_content={"a.css": astral_src},
    )
    assert sm_json is not None
    sm = json.loads(sm_json)
    rows = _decode_mappings(sm["mappings"])
    orig_by_name = {sm["names"][seg[4]]: (seg[2], seg[3]) for row in rows for seg in row}
    assert orig_by_name[".uni"] == (0, 13)
    assert orig_by_name["content"] == (0, 20)

    g_astral_gen = _bare_graph(
        layer_order=(),
        rules=(ResolvedRule(layer=None, selector=".uni", declarations=(("color", "red"),)),),
        raw_rules=(
            ResolvedRule(
                layer=None,
                selector="",
                raw_css="/*! \U0001f680\U0001f680\U0001f680 */",
                important=True,
                source_order=0,
            ),
        ),
    )
    _, sm_gen_json = emit_css(
        g_astral_gen,
        minify=True,
        sourcemap="inline",
        sources_content={"a.css": astral_src},
    )
    assert sm_gen_json is not None
    gen_rows = _decode_mappings(json.loads(sm_gen_json)["mappings"])
    assert gen_rows[0][0][0] == 13

    # F6 / R2-MINOR-3: verify layer bucket dedup and sourcemap miss index complete cleanly.
    layers = tuple(f"l{i}" for i in range(1000))
    layer_rules = tuple(
        ResolvedRule(layer=f"l{i}", selector=f".c{i}", declarations=(("color", "red"),))
        for i in range(1000)
    )
    many_out, _ = emit_css(_bare_graph(layer_order=layers, rules=layer_rules), minify=True)
    assert "@layer l999{.c999{color:red}}" in many_out

    miss_src = "\n".join(f".s{i} {{ color: red; }}" for i in range(4000))
    miss_rules = tuple(
        ResolvedRule(layer="utilities", selector=f".u{i}", declarations=(("color", "blue"),))
        for i in range(1000)
    )
    _, miss_sm = emit_css(
        _bare_graph(rules=miss_rules),
        minify=True,
        sourcemap="inline",
        sources_content={"big.css": miss_src},
    )
    assert miss_sm is not None
    assert len(json.loads(miss_sm)["names"]) == 1001


# ---------------------------------------------------------------------------
# Iteration 3 regression tests (NEW-1..NEW-6, MAJOR-1, MINOR-2..MINOR-5)
# ---------------------------------------------------------------------------


def test_dag_memo_pending_semi_isolation_and_empty_wrappers() -> None:
    # NEW-1: caller-dependent ';' never baked into or dropped from memoized transparent slices.
    t_cmt_decl = ResolvedRule(
        layer=None,
        selector="",
        children=(
            ResolvedRule(layer=None, selector="", raw_css="/*! c */", important=True),
            ResolvedRule(layer=None, selector="", declarations=(("color", "red"),)),
        ),
    )
    p_with_decl = ResolvedRule(
        layer="utilities",
        selector=".p",
        declarations=(("margin", "0"),),
        children=(t_cmt_decl,),
    )
    p_no_decl = ResolvedRule(
        layer="utilities",
        selector=".q",
        declarations=(),
        children=(t_cmt_decl,),
    )

    def _emit_children(children: tuple[ResolvedRule, ...]) -> str:
        root = ResolvedRule(layer="utilities", selector=".root", children=children)
        return emit_css(_bare_graph(rules=(root,)), minify=True)[0]

    assert _emit_children((p_with_decl, p_no_decl)) == (
        "@layer utilities;@layer utilities{"
        ".root{.p{margin:0;/*! c */color:red}.q{/*! c */color:red}}}"
    )
    assert _emit_children((p_no_decl, p_with_decl)) == (
        "@layer utilities;@layer utilities{"
        ".root{.q{/*! c */color:red}.p{margin:0;/*! c */color:red}}}"
    )

    # Memo B: no_decl then with_decl + nested &:hover.
    p_r = ResolvedRule(
        layer="utilities",
        selector=".r",
        declarations=(("margin", "0"),),
        children=(
            t_cmt_decl,
            ResolvedRule(layer=None, selector="&:hover", declarations=(("opacity", "1"),)),
        ),
    )
    assert _emit_children((p_no_decl, p_r)) == (
        "@layer utilities;@layer utilities{"
        ".root{.q{/*! c */color:red}.r{margin:0;/*! c */color:red;&:hover{opacity:1}}}}"
    )

    # Memo C: empty + stripped + /*! k */ + &:focus.
    t_c = ResolvedRule(
        layer=None,
        selector="",
        children=(
            ResolvedRule(layer=None, selector=""),
            ResolvedRule(layer=None, selector="", raw_css="/* strip */"),
            ResolvedRule(layer=None, selector="", raw_css="/*! k */", important=True),
            ResolvedRule(layer=None, selector="&:focus", declarations=(("outline", "none"),)),
        ),
    )
    ca = ResolvedRule(
        layer="utilities", selector=".a", declarations=(("color", "red"),), children=(t_c,)
    )
    cb = ResolvedRule(layer="utilities", selector=".b", children=(t_c,))
    cc = ResolvedRule(
        layer="utilities", selector=".c", declarations=(("padding", "1px"),), children=(t_c, t_c)
    )
    cd = ResolvedRule(layer="utilities", selector=".d", children=(t_c,))
    out_c = _emit_children((ca, cb, cc, cd))
    assert "{;" not in out_c
    assert ";;" not in out_c
    assert ";}" not in out_c
    assert out_c == (
        "@layer utilities;@layer utilities{.root{"
        ".a{color:red;/*! k */&:focus{outline:none}}"
        ".b{/*! k */&:focus{outline:none}}"
        ".c{padding:1px;/*! k */&:focus{outline:none}/*! k */&:focus{outline:none}}"
        ".d{/*! k */&:focus{outline:none}}}}"
    )

    # Memo G1/G2, H, K/L + trailing comment-only child (no ';') + middle comment-only child.
    t_raw = ResolvedRule(
        layer=None,
        selector="",
        children=(
            ResolvedRule(layer=None, selector="", raw_css="/*! k */", important=True),
            ResolvedRule(layer=None, selector="", raw_css="color: red"),
        ),
    )
    pg1 = ResolvedRule(
        layer="utilities", selector=".p", declarations=(("margin", "0"),), children=(t_raw,)
    )
    pg2 = ResolvedRule(layer="utilities", selector=".q", children=(t_raw,))
    assert _emit_children((pg1, pg2)) == (
        "@layer utilities;@layer utilities{"
        ".root{.p{margin:0;/*! k */color:red}.q{/*! k */color:red}}}"
    )
    assert _emit_children((pg2, pg1)) == (
        "@layer utilities;@layer utilities{"
        ".root{.q{/*! k */color:red}.p{margin:0;/*! k */color:red}}}"
    )
    t_outer = ResolvedRule(layer=None, selector="", children=(t_cmt_decl,))
    ph1 = ResolvedRule(
        layer="utilities", selector=".p", declarations=(("margin", "0"),), children=(t_outer,)
    )
    ph2 = ResolvedRule(layer="utilities", selector=".q", children=(t_outer,))
    assert _emit_children((ph1, ph2)) == (
        "@layer utilities;@layer utilities{"
        ".root{.p{margin:0;/*! c */color:red}.q{/*! c */color:red}}}"
    )
    memo_b = ResolvedRule(layer=None, selector="", declarations=(("b", "2"),))
    ot_kl = ResolvedRule(
        layer=None,
        selector="",
        children=(
            ResolvedRule(layer=None, selector="", raw_css="/*! k */", important=True),
            memo_b,
        ),
    )
    pkl1 = ResolvedRule(
        layer="utilities", selector=".p1", declarations=(("a", "1"),), children=(ot_kl,)
    )
    pkl2 = ResolvedRule(layer="utilities", selector=".p2", children=(ot_kl,))
    assert _emit_children((pkl1, pkl2)) == (
        "@layer utilities;@layer utilities{.root{.p1{a:1;/*! k */b:2}.p2{/*! k */b:2}}}"
    )
    assert _emit_children((pkl2, pkl1)) == (
        "@layer utilities;@layer utilities{.root{.p2{/*! k */b:2}.p1{a:1;/*! k */b:2}}}"
    )
    t_cmt_only = ResolvedRule(
        layer=None,
        selector="",
        children=(ResolvedRule(layer=None, selector="", raw_css="/*! k */", important=True),),
    )
    assert (
        _emit_children(
            (
                ResolvedRule(
                    layer="utilities",
                    selector=".x",
                    declarations=(("color", "red"),),
                    children=(t_cmt_only,),
                ),
            )
        )
        == "@layer utilities;@layer utilities{.root{.x{color:red/*! k */}}}"
    )
    assert (
        _emit_children(
            (
                ResolvedRule(
                    layer="utilities",
                    selector=".x",
                    declarations=(("color", "red"),),
                    children=(
                        t_cmt_only,
                        ResolvedRule(layer=None, selector="", declarations=(("display", "block"),)),
                    ),
                ),
            )
        )
        == "@layer utilities;@layer utilities{.root{.x{color:red/*! k */;display:block}}}"
    )

    # NEW-6 item 2: stripped-only wrapped child & top-level wrapper emit no empty @media{}.
    assert (
        _emit_children(
            (
                ResolvedRule(
                    layer=None,
                    selector="",
                    raw_css="/* strip */",
                    wrappers=("@media (min-width: 1px)",),
                ),
            )
        )
        == "@layer utilities;@layer utilities{.root{}}"
    )
    assert (
        _emit_children(
            (
                ResolvedRule(
                    layer=None,
                    selector="",
                    wrappers=("@media (min-width: 1px)",),
                    children=(ResolvedRule(layer=None, selector="", raw_css="/* strip */"),),
                ),
            )
        )
        == "@layer utilities;@layer utilities{.root{}}"
    )
    top_empty = ResolvedRule(
        layer="utilities",
        selector="",
        wrappers=("@media (min-width: 1px)",),
        children=(ResolvedRule(layer=None, selector="", raw_css="/* strip */"),),
    )
    assert emit_css(_bare_graph(rules=(top_empty,)), minify=True)[0] == "@layer utilities;"

    # MINOR-2 raw_css custom prop + NEW-6 item 1 trailing /*! after rule block.
    r_cp = ResolvedRule(
        layer="utilities",
        selector=".p",
        declarations=(("color", "red"),),
        children=(
            ResolvedRule(layer=None, selector="", raw_css="--tw-x: /* drop */"),
            ResolvedRule(layer=None, selector="", declarations=(("display", "block"),)),
        ),
    )
    assert emit_css(_bare_graph(rules=(r_cp,)), minify=True)[0] == (
        "@layer utilities;@layer utilities{.p{color:red;--tw-x: ;display:block}}"
    )
    r_tail = ResolvedRule(
        layer="utilities",
        selector=".root",
        children=(
            ResolvedRule(layer=None, selector="", raw_css=".a { color: red; } /*! k */"),
            ResolvedRule(layer=None, selector=".b", declarations=(("color", "blue"),)),
        ),
    )
    assert emit_css(_bare_graph(rules=(r_tail,)), minify=True)[0] == (
        "@layer utilities;@layer utilities{.root{.a{color:red}/*! k */.b{color:blue}}}"
    )


def test_minifier_inline_kept_comment_spacing_separators_and_banner_parity() -> None:
    # MAJOR-1: inline kept /*! retains trailing separator when no leading space was emitted.
    assert _minify_css("/*! b1\nline2 */\n.a { color: red; }") == "/*! b1\nline2 */.a{color:red}"
    assert _minify_css("p/*! keep */ span{color:blue}") == "p/*! keep */ span{color:blue}"
    assert (
        _minify_css(".a{width:calc(10px/*! keep */ - 2px)}")
        == ".a{width:calc(10px/*! keep */ - 2px)}"
    )
    assert (
        _minify_css("div:not(.a)/*! keep */ span{color:red}")
        == "div:not(.a)/*! keep */ span{color:red}"
    )
    assert _minify_css(".a{margin:1rem/*! keep */ 2rem}") == ".a{margin:1rem/*! keep */ 2rem}"
    assert _minify_css("p /*! keep */span{color:blue}") == "p /*! keep */span{color:blue}"
    assert _minify_css("p/*! a */ /*! b */ q{color:red}") == "p/*! a *//*! b */ q{color:red}"
    assert _minify_css("p/*! k */ :hover{color:red}") == "p/*! k */ :hover{color:red}"

    # MINOR-2 + NEW-6 item 5: escape compound selectors, [a="1"] span, hex escape before '{'.
    assert _minify_css(".\\32/*c*/.b{color:red}") == ".\\32.b{color:red}"
    assert _minify_css(".\\32/*c*/0{color:red}") == ".\\32  0{color:red}"
    assert _minify_css('[a="1"]/*c*/span{color:red}') == '[a="1"] span{color:red}'
    assert _minify_css('[a="1"]/*c*/[b="2"]{color:red}') == '[a="1"][b="2"]{color:red}'
    assert _minify_css('[a="1"]/*c*/.b{color:red}') == '[a="1"].b{color:red}'
    assert _minify_css(r".\32\33 { color: red; }") == r".\32\33{color:red}"
    assert _minify_css(r"div/*c*/\32 { color: red; }") == r"div \32{color:red}"
    assert _minify_css(r".\32 :hover { color: red; }") == r".\32 :hover{color:red}"

    # MINOR-5: banner hoisting matches between minify=True and minify=False with normal preamble.
    b_g = _bare_graph(
        raw_rules=(
            ResolvedRule(
                layer=None,
                selector="",
                raw_css="/* normal preamble */",
                important=False,
                source_order=0,
            ),
            ResolvedRule(
                layer=None, selector="", raw_css="/*! license */", important=True, source_order=1
            ),
            ResolvedRule(
                layer="components", selector=".c", declarations=(("color", "red"),), source_order=2
            ),
        ),
    )
    b_min, _ = emit_css(b_g, minify=True)
    b_exp, _ = emit_css(b_g, minify=False)
    assert b_min.startswith("/*! license */@layer ")
    assert b_exp.startswith("/*! license */\n@layer ")
    assert "/* normal preamble */" in b_exp


def test_unified_sourcemap_lexer_cross_line_and_linear_utf16() -> None:
    from pywind.emitter import _build_sourcemap_v3, _SourceIndex

    # NEW-2 / MINOR-4 / MINOR-5: expanded mode handles \\\n strings, inline /*, and post-*/ rules.
    g_str = _bare_graph(
        raw_rules=(
            ResolvedRule(
                layer=None,
                selector="",
                raw_css='.a { content: "line1\\\n/* fake"; }\n.real { color: red; }',
            ),
        ),
    )
    _, sm_str = emit_css(g_str, minify=False, sourcemap=True)
    assert sm_str is not None
    assert ".real" in json.loads(sm_str)["names"]

    g_ml = _bare_graph(
        raw_rules=(
            ResolvedRule(
                layer=None, selector="", raw_css="/*! line1\nline2 */ .after { color: red; }"
            ),
        ),
    )
    _, sm_ml = emit_css(g_ml, minify=False, sourcemap=True)
    assert sm_ml is not None
    assert ".after" in json.loads(sm_ml)["names"]

    g_inl = _bare_graph(
        raw_rules=(
            ResolvedRule(
                layer=None,
                selector="",
                raw_css=(
                    ".a { color: red; /* line1\n.fake { color: blue; }\n*/ }\n.b { color: green; }"
                ),
            ),
        ),
    )
    _, sm_inl = emit_css(g_inl, minify=False, sourcemap=True)
    assert sm_inl is not None
    inl_names = json.loads(sm_inl)["names"]
    assert ".a" in inl_names
    assert ".b" in inl_names
    assert ".fake" not in inl_names

    g_lead = _bare_graph(
        raw_rules=(ResolvedRule(layer=None, selector="", raw_css="/* c */ .a { color: red; }"),),
    )
    _, sm_lead = emit_css(g_lead, minify=False, sourcemap=True)
    assert sm_lead is not None
    assert ".a" in json.loads(sm_lead)["names"]

    sm_cmt_only = json.loads(
        _build_sourcemap_v3("/* a\nb\nc */", output_path=None, sources_content=None, minify=False)
    )
    assert sm_cmt_only["mappings"] == "AAAA;;"

    # NEW-6 item 6: inline /*! inside selector keeps prefix and col 0.
    sm_inline_sel = json.loads(
        _build_sourcemap_v3(
            ".a/*! c */.b{color:red}", output_path=None, sources_content=None, minify=True
        )
    )
    assert sm_inline_sel["names"] == [".a/*! c */.b"]
    assert _decode_mappings(sm_inline_sel["mappings"])[0][0][0] == 0

    # NEW-3 & MAJOR-1: linear _SourceIndex on repeated colons and astral emoji single-line CSS.
    colon_idx = _SourceIndex("a:" * 4000)
    assert colon_idx.locate("a") == (0, 0)
    emoji_src = "\U0001f680" + " ".join(f".u{i}" for i in range(4000))
    emoji_idx = _SourceIndex(emoji_src)
    assert emoji_idx.locate(".u0") == (0, 2)
    assert emoji_idx.locate(".u1") == (0, 6)
    sm_emoji = json.loads(
        _build_sourcemap_v3(
            "/*! \U0001f680 */" + "".join(f".u{i}{{color:red}}" for i in range(2000)),
            output_path=None,
            sources_content=None,
            minify=True,
        )
    )
    assert _decode_mappings(sm_emoji["mappings"])[0][0][0] == 9


def test_strict_validation_layers_keyframes_props_wrappers_urls_and_budget() -> None:
    from pywind.css_parser import CSSRule
    from pywind.emitter import (
        _scan_output_for_html_breakout,
        _validate_layer_name,
        _validate_safe_css_fragment,
    )

    # MINOR-3: strict CSS <layer-name>.
    for bad_layer in ("foo/*bar", "foo*/bar", "a b", "a:b", 'a"b', "1bad", "", " ", "a{b}"):
        with pytest.raises(CompileError):
            _validate_layer_name(bad_layer)
    for good_layer in ("utilities", "framework.base", "my-layer", "_priv", "th\xe8me"):
        _validate_layer_name(good_layer)

    # NEW-6: whole-output scan catches null byte; /*\x00*/ fails in both modes.
    with pytest.raises(CompileError, match="null byte"):
        _scan_output_for_html_breakout("a\x00b")
    for mf in (True, False):
        with pytest.raises(CompileError, match="null byte"):
            emit_css(
                _bare_graph(
                    raw_rules=(
                        ResolvedRule(layer=None, selector="", raw_css="/*\x00*/", important=False),
                    ),
                ),
                minify=mf,
            )

    # NEW-4: balanced delimiter injection blocked in keyframes names, selectors, props, wrappers.
    bad_graphs = (
        _bare_graph(
            custom_keyframes=(
                KeyframesBlock(name="x{from{opacity:0}}.evil{color:red}@keyframes z", rules=()),
            ),
        ),
        _bare_graph(custom_keyframes=(KeyframesBlock(name="x{}y", rules=()),)),
        _bare_graph(custom_keyframes=(KeyframesBlock(name="x; .evil{color:red}", rules=()),)),
        _bare_graph(
            custom_keyframes=(
                KeyframesBlock(
                    name="spin",
                    rules=(
                        CSSRule(selector="from", declarations=(("color:red;background", "blue"),)),
                    ),
                ),
            ),
        ),
        _bare_graph(
            custom_keyframes=(
                KeyframesBlock(
                    name="spin", rules=(CSSRule(selector="from{opacity:0}", declarations=()),)
                ),
            ),
        ),
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    wrappers=("@media (min-width:1px); .evil{color:red} @media (min-width:1px)",),
                    declarations=(("color", "red"),),
                ),
            ),
        ),
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities", selector=".a", declarations=(("content", '"unclosed'),)
                ),
            ),
        ),
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities", selector=".a", declarations=(("content", "'unclosed"),)
                ),
            ),
        ),
    )
    for bg in bad_graphs:
        with pytest.raises(CompileError):
            emit_css(bg, minify=True)

    # NEW-5: unclosed quotes, trailing garbage in quoted url(), escaped/newline/comment javascript:.
    for bad_frag in (
        '"unclosed',
        "'unclosed",
        r'"abc\"',
        'url("foo.png" garbage',
        'url("foo.png" /* hi */',
        "url('foo' ; color: red",
        "url('unclosed)",
        "url(foo /* unclosed",
        r"url(\6a avascript:alert(1))",
        r'url("java\73 cript:alert(1)")',
        'url("java\\\nscript:alert(1)")',
        'url("java\\\r\nscript:alert(1)")',
        'url("java\nscript:alert(1)")',
        "url(java/*c*/script:alert(1))",
        'url("  javascript:alert(1)")',
        r'url("a\"b") url("c"',
    ):
        with pytest.raises(CompileError):
            _validate_safe_css_fragment(bad_frag, label="t", check_structure=True)

    # Valid quoted URL with whitespace before ')' and balanced string inside wrapper pass.
    _validate_safe_css_fragment(
        'url("https://example.com/a.png"   )', label="t", check_structure=True
    )
    _validate_safe_css_fragment("url(a\\ b.png)", label="t", check_structure=True)
    wrapped_str = _bare_graph(
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".a",
                wrappers=('@supports (content: "a;b{c}")',),
                declarations=(("color", "red"),),
            ),
        ),
    )
    assert '@supports (content:"a;b{c}")' in emit_css(wrapped_str, minify=True)[0]

    # NEW-6 item 3: 34 MiB KeyframesBlock.raw_body trips budget immediately.
    with pytest.raises(CompileError, match="budget"):
        emit_css(
            _bare_graph(
                custom_keyframes=(
                    KeyframesBlock(name="big", rules=(), raw_body="a" * (34 * 1024 * 1024)),
                ),
            ),
            minify=True,
        )


def test_iter4_non_hex_escape_and_wrapper_memo_dag() -> None:
    import copy

    # MAJOR-1: non-hex escaped literal space '\ ' must not be trimmed before delimiters.
    assert _minify_css(r".a\ { color: red; }") == r".a\ {color:red}"
    assert _minify_css(r".a\32\ { color: red; }") == r".a\32\ {color:red}"
    assert _minify_css(r".a{content:\ ;color:red}") == r".a{content:\ ;color:red}"
    assert _minify_css(r".a{font-family:foo\ ,bar}") == r".a{font-family:foo\ ,bar}"
    assert _minify_css(r".a{background:url(a) var(--x\ )}") == r".a{background:url(a) var(--x\ )}"
    assert (
        emit_css(
            _bare_graph(
                raw_rules=(
                    ResolvedRule(layer="utilities", selector="", raw_css=r".a\ { color: red; }"),
                )
            ),
            minify=True,
        )[0]
        == r"@layer utilities;@layer utilities{.a\ {color:red}}"
    )
    # Valid hex escapes still trim before delimiters and keep space before word chars.
    assert _minify_css(r".\32 { color: red; }") == r".\32{color:red}"
    assert _minify_css(r".\32\33 { color: red; }") == r".\32\33{color:red}"
    assert _minify_css(r".\32 0{color:red}") == r".\32 0{color:red}"

    # MAJOR-2: TRANS_WRAP_IN_PA_PC
    p0 = ResolvedRule(layer=None, selector="", declarations=(("p0", "0px"),))
    w_trans = ResolvedRule(
        layer=None, selector="", wrappers=("@supports (display:grid)",), children=(p0,)
    )
    trans_wrap = ResolvedRule(layer=None, selector="", children=(w_trans,))
    p_a = ResolvedRule(layer="utilities", selector=".a", children=(trans_wrap, p0))
    p_c = ResolvedRule(
        layer="utilities", selector=".c", declarations=(("m", "0"),), children=(trans_wrap, p0)
    )
    root = ResolvedRule(layer="utilities", selector=".r2", children=(p_a, p_c))
    out_pa_pc = emit_css(_bare_graph(rules=(root,)), minify=True)[0]
    assert "};" not in out_pa_pc
    assert (
        out_pa_pc == "@layer utilities;@layer utilities{"
        ".r2{.a{@supports (display:grid){p0:0px}p0:0px}"
        ".c{m:0;@supports (display:grid){p0:0px}p0:0px}}}"
    )

    # MAJOR-2: trial=1103 shape
    p_1103_a = ResolvedRule(layer=None, selector="", children=(w_trans, w_trans, p0))
    p_1103_b = ResolvedRule(
        layer="utilities",
        selector=".p1",
        declarations=(("m", "0"),),
        children=(w_trans, w_trans, w_trans),
    )
    out_1103 = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(layer="utilities", selector=".p2", children=(p_1103_a,)),
                p_1103_b,
            )
        ),
        minify=True,
    )[0]
    assert "};" not in out_1103

    # MAJOR-2: trial=1785 shape (raw_css empty custom prop inside @media)
    raw_v2 = ResolvedRule(layer=None, selector="", raw_css="--v2: /* drop */")
    raw_k0 = ResolvedRule(layer=None, selector="", raw_css="/*! k0 */")
    w_media_raw = ResolvedRule(
        layer=None, selector="", wrappers=("@media (min-width:1px)",), children=(raw_v2, raw_k0)
    )
    t_media_raw = ResolvedRule(layer=None, selector="", children=(w_media_raw,))
    root_1785 = ResolvedRule(
        layer="utilities",
        selector=".p1",
        declarations=(("m", "0"),),
        children=(raw_k0, raw_v2, t_media_raw, raw_v2),
    )
    out_1785 = emit_css(_bare_graph(rules=(root_1785,)), minify=True)[0]
    assert "};" not in out_1785

    # MAJOR-2: memo-hit inside _WrapperFrame
    leaf_red = ResolvedRule(layer=None, selector="", declarations=(("color", "red"),))
    pre_rule = ResolvedRule(
        layer=None, selector=".pre", declarations=(("a", "1"),), children=(leaf_red,)
    )
    w_hit = ResolvedRule(
        layer=None,
        selector="",
        wrappers=("@media (min-width:1px)",),
        declarations=(("b", "2"),),
        children=(leaf_red,),
    )
    t_hit = ResolvedRule(layer=None, selector="", children=(w_hit,))
    x_rule = ResolvedRule(
        layer=None,
        selector=".x",
        children=(
            t_hit,
            t_hit,
            ResolvedRule(layer=None, selector="", declarations=(("display", "block"),)),
        ),
    )
    out_hit = emit_css(
        _bare_graph(
            rules=(ResolvedRule(layer="utilities", selector=".root", children=(pre_rule, x_rule)),)
        ),
        minify=True,
    )[0]
    assert "};" not in out_hit
    assert out_hit.endswith("{b:2;color:red}display:block}}}")

    # MAJOR-2: nested transparent wrapper
    w_inner = ResolvedRule(
        layer=None, selector="", wrappers=("@media (min-width:1px)",), children=(leaf_red,)
    )
    tw_inner = ResolvedRule(layer=None, selector="", children=(w_inner,))
    outer_t = ResolvedRule(layer=None, selector="", children=(tw_inner,))
    disp = ResolvedRule(layer=None, selector="", declarations=(("display", "block"),))
    out_nested = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities", selector=".root", children=(outer_t, outer_t, disp)
                ),
            )
        ),
        minify=True,
    )[0]
    assert "};" not in out_nested

    # MAJOR-2: raw + wrapper mix
    raw_x = ResolvedRule(layer=None, selector="", raw_css="x:1")
    w_y = ResolvedRule(
        layer=None,
        selector="",
        wrappers=("@media (min-width:1px)",),
        declarations=(("y", "2"),),
    )
    tw_mix = ResolvedRule(layer=None, selector="", children=(raw_x, w_y))
    z_decl = ResolvedRule(layer=None, selector="", declarations=(("z", "3"),))
    out_mix = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".r",
                    declarations=(("a", "1"),),
                    children=(tw_mix, tw_mix, z_decl),
                ),
            )
        ),
        minify=True,
    )[0]
    assert "};" not in out_mix
    assert out_mix == (
        "@layer utilities;@layer utilities{"
        ".r{a:1;x:1;@media (min-width:1px){y:2}x:1;@media (min-width:1px){y:2}z:3}}"
    )

    # Deterministic seeded DAG-vs-deep-clone fuzz (600 small DAGs).
    seed = 42

    def _next_int(bound: int) -> int:
        nonlocal seed
        seed = (seed * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        return (seed >> 32) % bound

    wrappers_pool = ((), ("@media (min-width:1px)",), ("@supports (display:grid)",))
    decls_pool = ((), (("a", "1"),), (("b", "2"), ("c", "3")))
    bad_seqs = ("};", "{;", ";;", ";}")
    for _trial in range(600):
        pool: list[ResolvedRule] = [
            ResolvedRule(layer=None, selector="", declarations=(("p0", "0px"),)),
            ResolvedRule(layer=None, selector="", raw_css="/*! k */"),
            ResolvedRule(layer=None, selector="", raw_css="--v: /* d */"),
        ]
        for idx in range(5):
            k = _next_int(4)
            kids = tuple(pool[_next_int(len(pool))] for _ in range(k))
            sel = "" if _next_int(10) < 7 else f".n{idx}"
            wrap = wrappers_pool[_next_int(len(wrappers_pool))]
            decls = decls_pool[_next_int(len(decls_pool))]
            pool.append(
                ResolvedRule(
                    layer=None, selector=sel, wrappers=wrap, declarations=decls, children=kids
                )
            )
        top_kids = tuple(pool[_next_int(len(pool))] for _ in range(1 + _next_int(4)))
        dag_root = ResolvedRule(layer="utilities", selector=".root", children=top_kids)
        cloned_root = copy.deepcopy(dag_root)

        # Break sharing in cloned_root recursively so memoization never hits.
        def _unshare(node: ResolvedRule) -> ResolvedRule:
            return ResolvedRule(
                layer=node.layer,
                selector=node.selector,
                declarations=node.declarations,
                wrappers=node.wrappers,
                raw_css=node.raw_css,
                important=node.important,
                source_order=node.source_order,
                children=tuple(_unshare(c) for c in node.children),
            )

        ref_root = _unshare(cloned_root)
        memo_css = emit_css(_bare_graph(rules=(dag_root,)), minify=True)[0]
        ref_css = emit_css(_bare_graph(rules=(ref_root,)), minify=True)[0]
        assert memo_css == ref_css
        for seq in bad_seqs:
            assert seq not in memo_css


def test_iter4_sourcemap_url_import_and_minor_validators() -> None:
    import pywind
    from pywind.css_parser import ImportDirective
    from pywind.emitter import (
        _build_sourcemap_v3,
        _skip_url_token,
        _validate_keyframes_name,
        _validate_layer_name,
        _validate_property_name,
        _validate_safe_css_fragment,
    )

    # MAJOR-3: _utf16_col across multi-line minified headers and URLs.
    sm_cmt = json.loads(
        _build_sourcemap_v3(
            ".a/*! line1\nline2 */.b{color:red}.c{color:blue}",
            output_path=None,
            sources_content=None,
            minify=True,
        )
    )
    lines_cmt = _decode_mappings(sm_cmt["mappings"])
    assert len(lines_cmt) == 2
    assert lines_cmt[0][0][0] == 0
    assert sm_cmt["names"][lines_cmt[0][0][4]] == ".a/*! line1\nline2 */.b"
    assert lines_cmt[1][0][0] == 21
    assert sm_cmt["names"][lines_cmt[1][0][4]] == ".c"

    sm_url = json.loads(
        _build_sourcemap_v3(
            "@supports (background:url('a\nb')){.x{color:red}}.y{color:blue}",
            output_path=None,
            sources_content=None,
            minify=True,
        )
    )
    lines_url = _decode_mappings(sm_url["mappings"])
    assert len(lines_url) == 2
    assert lines_url[0][0][0] == 0
    assert sm_url["names"][lines_url[0][0][4]] == "@supports (background:url('a\nb'))"
    assert lines_url[1][0][0] == 5
    assert sm_url["names"][lines_url[1][0][4]] == ".x"
    assert lines_url[1][1][0] == 19
    assert sm_url["names"][lines_url[1][1][4]] == ".y"

    # MINOR: expanded-mode closing-quote resets line_started_in_state so .after maps cleanly.
    exp_src = '.a { content: "line1\\\nline2"; } .after { color: red; }'
    sm_exp = json.loads(
        _build_sourcemap_v3(
            exp_src,
            output_path=None,
            sources_content={"in.css": exp_src},
            minify=False,
        )
    )
    lines_exp = _decode_mappings(sm_exp["mappings"])
    assert len(lines_exp) == 2
    assert len(lines_exp[1]) == 1
    assert sm_exp["names"][lines_exp[1][0][4]] == ".after"

    # MAJOR-4: C0 controls and escaped space before javascript: blocked end-to-end.
    for payload in (
        'url("\x01javascript:alert(1)")',
        'url("\x0bjavascript:alert(1)")',
        'url("\x1fjavascript:alert(1)")',
        r'url("\ javascript:alert(1)")',
        r'url("\1 javascript:alert(1)")',
        r'url("  \ javascript:alert(1)")',
    ):
        with pytest.raises(CompileError):
            _validate_safe_css_fragment(payload, label="t", check_structure=True)
        with pytest.raises(CompileError):
            pywind.compile(f".a {{ background: {payload}; }}", preflight=False)
    for ok_url in (
        'url("data:image/svg+xml;charset=utf-8,<svg/>")',
        'url("https://example.com/a.png")',
        'url("a.png")',
        "url(a.png)",
    ):
        _validate_safe_css_fragment(ok_url, label="t", check_structure=True)

    # MAJOR-5: @import layer/supports/media option delimiter injection blocked.
    with pytest.raises(CompileError):
        pywind.compile(
            '@import "a.css" supports(display:grid; .evil{color:red});',
            preflight=False,
        )
    for bad_imp in (
        ImportDirective(target="a.css", options={"layer": "a; .evil{color:red} .x"}),
        ImportDirective(target="a.css", options={"supports": "display:grid; .evil{color:red}"}),
        ImportDirective(target="a.css", options={"media": "screen; .evil{color:red}"}),
    ):
        with pytest.raises(CompileError):
            emit_css(_bare_graph(css_imports=(bad_imp,)), minify=True)
    ok_imps = (
        ImportDirective(target="a.css", options={"layer": "foo.bar"}),
        ImportDirective(target="b.css", options={"supports": "display: grid"}),
        ImportDirective(target="c.css", options={"supports": '(content: "a;b{c}")'}),
        ImportDirective(target="d.css", options={"media": "screen and (min-width: 40rem)"}),
    )
    ok_imp_css = emit_css(_bare_graph(css_imports=ok_imps), minify=False)[0]
    assert "layer(foo.bar)" in ok_imp_css
    assert "supports(display: grid)" in ok_imp_css
    assert 'supports((content: "a;b{c}"))' in ok_imp_css
    assert "screen and (min-width: 40rem);" in ok_imp_css

    # MINOR: _validate_property_name rejects trailing \, !, *, surrogates, leading digits.
    for bad_prop in ("color\\", "--foo\\", "color!important", "*zoom", "123abc", "a\ud800b"):
        with pytest.raises(CompileError):
            _validate_property_name(bad_prop)
    for good_prop in ("--foo", "--123", "-webkit-foo", "color"):
        _validate_property_name(good_prop)

    # MINOR: _validate_layer_name / _validate_keyframes_name reject surrogates, bidi, BOM, lone -.
    for bad_id in ("a\ud800b", "a\u202ab", "a\u202eb", "a\u2066b", "a\u2069b", "\ufeffa", "-"):
        with pytest.raises(CompileError):
            _validate_layer_name(bad_id)
        with pytest.raises(CompileError):
            _validate_keyframes_name(bad_id)
    with pytest.raises(CompileError):
        _validate_layer_name("a.-.b")
    _validate_layer_name("components.buttons")
    for good_id in ("fade-in", "--foo", "-spin"):
        _validate_keyframes_name(good_id)

    # MINOR: theme variable name validated with _validate_property_name.
    class _StubTheme:
        def __init__(self, mapping: dict[str, str]) -> None:
            self._mapping = mapping

        def get_emitted_vars(self, _used: set[str]) -> dict[str, str]:
            return self._mapping

        def get_emitted_keyframes(self, _used: set[str]) -> dict[str, str]:
            return {}

    with pytest.raises(CompileError):
        emit_css(
            ResolvedGraph(
                theme=_StubTheme({"--x:1;position": "fixed"}),  # type: ignore[arg-type]
                layer_order=("theme", "utilities"),
                rules=(),
                raw_rules=(),
                css_imports=(),
                used_vars=frozenset(),
                used_keyframes=frozenset(),
                property_refs=frozenset(),
                custom_keyframes=(),
                preflight_enabled=False,
                emit_utilities=False,
                diagnostics=(),
                unknown_candidates=(),
            ),
            minify=True,
        )
    with pytest.raises(CompileError):
        emit_css(
            ResolvedGraph(
                theme=_StubTheme({"--ok": "red; position: fixed"}),  # type: ignore[arg-type]
                layer_order=("theme", "utilities"),
                rules=(),
                raw_rules=(),
                css_imports=(),
                used_vars=frozenset(),
                used_keyframes=frozenset(),
                property_refs=frozenset(),
                custom_keyframes=(),
                preflight_enabled=False,
                emit_utilities=False,
                diagnostics=(),
                unknown_candidates=(),
            ),
            minify=True,
        )

    # MINOR: node.selector rejects unquoted block delims; quoted/escaped pass.
    with pytest.raises(CompileError):
        emit_css(
            _bare_graph(
                rules=(
                    ResolvedRule(
                        layer="utilities",
                        selector=".a { color: red; } .b",
                        declarations=(("color", "blue"),),
                    ),
                )
            ),
            minify=True,
        )
    sel_ok = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector='[data-x="a;b{c}"].\\;foo',
                    declarations=(("color", "blue"),),
                ),
            )
        ),
        minify=True,
    )[0]
    assert '[data-x="a;b{c}"].\\;foo{color:blue}' in sel_ok

    # MINOR: declaration value rejects unquoted top-level ';'; quoted/escaped/url pass.
    with pytest.raises(CompileError):
        emit_css(
            _bare_graph(
                rules=(
                    ResolvedRule(
                        layer="utilities",
                        selector=".a",
                        declarations=(("color", "red; position: fixed"),),
                    ),
                )
            ),
            minify=True,
        )
    val_ok = emit_css(
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    declarations=(
                        ("content", '"a;b"'),
                        ("--bg", "url(data:image/svg+xml;utf8,<svg/>)"),
                        ("--esc", r"a\;b"),
                    ),
                ),
            )
        ),
        minify=True,
    )[0]
    assert 'content:"a;b"' in val_ok
    assert "url(data:image/svg+xml;utf8,<svg/>)" in val_ok

    # MINOR: empty / comment-only wrapper header rejected.
    for bad_wrap in ("", "   ", "/* only comment */", "/*! keep */"):
        with pytest.raises(CompileError):
            emit_css(
                _bare_graph(
                    rules=(
                        ResolvedRule(
                            layer="utilities",
                            selector=".x",
                            wrappers=(bad_wrap,),
                            declarations=(("color", "red"),),
                        ),
                    )
                ),
                minify=True,
            )

    # MINOR: _skip_url_token consistent with _scan_url_for_validation on /* ... */ and \\\r\n.
    sample_url = "url(foo/* ) */bar.png).after{color:red}"
    assert _skip_url_token(sample_url, 0) == sample_url.index(".after")
    crlf_url = "url(foo\\\r\n)bar.png"
    assert _skip_url_token(crlf_url, 0) == crlf_url.index("bar.png")
    crlf_esc_url = "url(foo\\\r\n\\)bar.png).after"
    assert _skip_url_token(crlf_esc_url, 0) == crlf_esc_url.index(".after")
    assert _skip_url_token("url(foo/*unclosed)", 0) == len("url(foo/*unclosed)")


def test_iteration5_emitter_fixes() -> None:
    import pywind
    from pywind.emitter import (
        _validate_keyframes_name,
        _validate_layer_name,
        _validate_no_block_delims,
        _validate_no_top_level_semi,
        _validate_property_name,
        _validate_safe_css_fragment,
    )

    # MINOR-2: balanced (), [], {} allow ';' in values; url() allows ';' in supports/wrappers.
    for valid_css in (
        ":root { --my-fn: (a; b); }",
        ":root { --my-arr: [a; b]; }",
        ":root { --my-mixin: { color: red; }; }",
        '@import "a.css" supports(background: url(data:image/svg+xml;utf8,<svg/>));',
        "@supports (background: url(data:image/svg+xml;utf8,<svg/>)) { .a { color: red; } }",
    ):
        expanded = pywind.compile(valid_css, preflight=False, minify=False).css
        minified = pywind.compile(valid_css, preflight=False, minify=True).css
        assert expanded
        assert minified

    for bad_semi in ("red; position: fixed", "(a; b); evil: 1", "a) ; b ("):
        with pytest.raises(CompileError):
            _validate_no_top_level_semi(bad_semi, label="t")
    with pytest.raises(CompileError):
        _validate_no_block_delims(
            "url(data:image/svg+xml;utf8,<svg/>); } .evil { color: red",
            label="t",
            allow_url=True,
        )
    with pytest.raises(CompileError):
        _validate_no_block_delims("url(a;b)", label="selector", allow_url=False)

    # NEW-EMIT-1: unterminated hex escape before comment/ws emits 2 spaces (no fusion or triple).
    for raw, expected in (
        (r".\32/*c*/g{color:red}", r".\32  g{color:red}"),
        (r".\000032/*c*/g{color:red}", r".\000032  g{color:red}"),
        (r".a{content:\32/*c*/px}", r".a{content:\32  px}"),
        (r".a{p:\32/*c*/\33}", r".a{p:\32  \33}"),
        (r".a{p:\32/*c*/0}", r".a{p:\32  0}"),
        (r".a{p:\32/*c*/-a}", r".a{p:\32  -a}"),
        (r".\31\32 /*c*/ .z", r".\31\32  .z"),
        (r".\32/*c*/ .hover{color:red}", r".\32  .hover{color:red}"),
        (r".\32/*c*/ :hover{color:red}", r".\32  :hover{color:red}"),
        (r".\32/*c*/:hover{color:red}", r".\32:hover{color:red}"),
        (r".\32/*c*/(a)", r".\32  (a)"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    # NEW-EMIT-2: reject quote/paren smuggling inside unquoted url() while keeping /* test contract.
    for bad_url in (
        'url(a");position:fixed;color:red/*")',
        'url(a");background:url(javascript:alert(1))/*")',
        "url(a')x)",
        "url(a(b)c)",
    ):
        with pytest.raises(CompileError):
            _validate_safe_css_fragment(bad_url, label="t", check_structure=True)

    # NEW-EMIT-3: unpaired UTF-16 surrogates replaced with U+FFFD in @import targets.
    for sm in (False, True, "inline"):
        res = pywind.compile('@import "a\ud800.css";', preflight=False, sourcemap=sm)
        assert "\ufffd" in res.css
        assert "\ud800" not in res.css
    assert _escape_import_target("x\udfffy") == "x\ufffdy"

    # NEW-EMIT-3: reject -<digit> idents while keeping --123 valid.
    for bad_dash in ("-0", "-1", "-9x"):
        with pytest.raises(CompileError):
            _validate_property_name(bad_dash)
        with pytest.raises(CompileError):
            _validate_layer_name(f"a.{bad_dash}")
        with pytest.raises(CompileError):
            _validate_keyframes_name(bad_dash)
    _validate_property_name("--123")
    _validate_layer_name("a.--123")
    _validate_keyframes_name("--123")

    # NEW-EMIT-3: odd trailing backslash rejected, even trailing backslash allowed.
    for bad_graph in (
        _bare_graph(css_imports=(ImportDirective(target="a.css", options={"supports": "grid\\"}),)),
        _bare_graph(css_imports=(ImportDirective(target="a.css", options={"media": "screen\\"}),)),
        _bare_graph(
            rules=(
                ResolvedRule(layer="utilities", selector=".a\\", declarations=(("color", "red"),)),
            )
        ),
        _bare_graph(
            rules=(
                ResolvedRule(
                    layer="utilities",
                    selector=".a",
                    wrappers=("@media (min-width:1px)\\",),
                    declarations=(("color", "red"),),
                ),
            )
        ),
        _bare_graph(
            rules=(
                ResolvedRule(layer="utilities", selector=".a", declarations=(("color", "red\\"),)),
            )
        ),
        _bare_graph(
            custom_keyframes=(
                KeyframesBlock(name="x", rules=(CSSRule(selector="from\\", declarations=()),)),
            )
        ),
        _bare_graph(
            custom_keyframes=(
                KeyframesBlock(name="x", rules=(), raw_body="from{opacity:0}; .evil{color:red}"),
            )
        ),
        _bare_graph(
            custom_keyframes=(KeyframesBlock(name="x", rules=(), raw_body="from{opacity:0}\\"),)
        ),
    ):
        with pytest.raises(CompileError):
            emit_css(bad_graph, minify=True)

    ok_graph = _bare_graph(
        rules=(
            ResolvedRule(
                layer="utilities",
                selector=".a",
                declarations=(("--esc", r"red\\"),),
            ),
        ),
        custom_keyframes=(
            KeyframesBlock(name="spin", rules=(), raw_body="from{opacity:0}to{opacity:1}"),
        ),
    )
    ok_out = emit_css(ok_graph, minify=True)[0]
    assert r"--esc:red\\" in ok_out
    assert "@keyframes spin{from{opacity:0}to{opacity:1}}" in ok_out


def test_iteration6_emitter_fixes() -> None:
    import pywind
    from pywind.emitter import _build_sourcemap_v3

    # ITER5-EMIT-1: unterminated hex escape before kept /*! ... */ preserves 2-space separator.
    for raw, expected in (
        (r".\32/*c*/ /*! keep */ .z{color:red}", r".\32  /*! keep */.z{color:red}"),
        (r".\32/*c*//*! keep */ .z{color:red}", r".\32  /*! keep */.z{color:red}"),
        (r".\32 /*c*/ /*! keep */ .z{color:red}", r".\32  /*! keep */.z{color:red}"),
        (
            ".\\31\\320/*c*//*! k */\t\\32\\32\\32 {color:/*! k */\\000032/*! k */}",
            r".\31\320  /*! k */\32\32\32{color:/*! k */\000032/*! k */}",
        ),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    # ITER5-EMIT-2: hex escape + whitespace/comment + _ESCAPE_TRIM_DELIMS is idempotent.
    for raw, expected in (
        (r".a { content: var(--\32  ); }", r".a{content:var(--\32)}"),
        (r":not(.\32  ) { color: red; }", r":not(.\32){color:red}"),
        (r":not(.\32   ) { color: red; }", r":not(.\32){color:red}"),
        (r":not(.\32/*c*/ ) { color: red; }", r":not(.\32){color:red}"),
        (r".a { --x: \32  ; }", r".a{--x:\32}"),
        (r".a { --x: \32  , b; }", r".a{--x:\32,b}"),
        (r".\32  { color: red; }", r".\32{color:red}"),
        (r".a { --x: \32  }", r".a{--x:\32}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    # ITER5-EMIT-3: +/- before digit or .digit keeps separator; +.b stays compact.
    for raw, expected in (
        (r".a +/*!*/0 { color: red; }", r".a + 0{color:red}"),
        (r".a +/*c*/0 { color: red; }", r".a + 0{color:red}"),
        (r".a +/*c*/.5 { color: red; }", r".a + .5{color:red}"),
        (r".a -/*c*/.5 { color: red; }", r".a - .5{color:red}"),
        (r".a +/*c*/.b { color: red; }", r".a +.b{color:red}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    # ITER5-SMAP-1: cross-line minified headers map to their true start line & UTF-16 column.
    res_smap = pywind.compile(
        '@supports (content: "a\\\nb") { .c0 { color: green; } }',
        preflight=False,
        minify=True,
        sourcemap=True,
    )
    assert res_smap.source_map is not None
    sm_data = json.loads(res_smap.source_map)
    dec_smap = _decode_mappings(sm_data["mappings"])
    assert len(dec_smap) == 2
    assert sm_data["names"][dec_smap[0][0][4]] == '@supports (content:"a\\\nb")'
    assert dec_smap[0][0][0] == 39
    assert sm_data["names"][dec_smap[1][0][4]] == ".c0"
    assert dec_smap[1][0][0] == 4

    prefixed = (
        "@layer theme,base,components,unit;"
        "@supports (background:url('a\nb')){.x{color:red}}.y{color:blue}"
    )
    sm_pref = json.loads(
        _build_sourcemap_v3(prefixed, output_path=None, sources_content=None, minify=True)
    )
    dec_pref = _decode_mappings(sm_pref["mappings"])
    assert dec_pref[0][0][0] == 34
    assert sm_pref["names"][dec_pref[0][0][4]] == "@supports (background:url('a\nb'))"
    assert dec_pref[1][0][0] == 5
    assert sm_pref["names"][dec_pref[1][0][4]] == ".x"
    assert dec_pref[1][1][0] == 19
    assert sm_pref["names"][dec_pref[1][1][4]] == ".y"

    # §5.3 residuals: unpaired surrogates rejected everywhere except @import target replacement.
    for bad_css in (
        ".a { content: '\ud800'; }",
        "@supports (content: '\ud800') { .a { color: red; } }",
        "@media (min-width: 1px) { /* \ud800 */ .a { color: red; } }",
        ".\ud800 { color: red; }",
    ):
        with pytest.raises(CompileError):
            pywind.compile(bad_css, preflight=False)
    for minify in (True, False):
        with pytest.raises(CompileError):
            emit_css(
                _bare_graph(
                    raw_rules=(ResolvedRule(layer=None, selector="", raw_css="/* \ud800 */"),)
                ),
                minify=minify,
            )
        with pytest.raises(CompileError):
            emit_css(
                _bare_graph(
                    raw_rules=(
                        ResolvedRule(
                            layer=None, selector="", raw_css="/*! \udfff */", important=True
                        ),
                    )
                ),
                minify=minify,
            )

    # §5.3 residuals: odd trailing backslash in raw_css rejected.
    with pytest.raises(CompileError):
        emit_css(
            _bare_graph(
                layer_order=("utilities",),
                rules=(
                    ResolvedRule(
                        layer="utilities", selector=".b", declarations=(("color", "blue"),)
                    ),
                ),
                raw_rules=(
                    ResolvedRule(layer="utilities", selector="", raw_css=".a{color:red}\\"),
                ),
            ),
            minify=True,
        )

    # §5.3 residuals: theme.get_emitted_keyframes() rejects top-level ';' and trailing '\'.
    class _StubTheme(Theme):
        def get_emitted_keyframes(self, used_keyframes: frozenset[str]) -> dict[str, str]:
            return {"spin": "@keyframes spin{from{opacity:0}}; .evil{color:red}"}

    with pytest.raises(CompileError):
        emit_css(
            _bare_graph(
                layer_order=("theme",),
                used_keyframes=frozenset({"spin"}),
                theme=_StubTheme(),
            ),
            minify=True,
        )


def test_m8a_normalize_math_fn_spacing() -> None:
    from pywind.emitter import _normalize_math_fn_spacing

    assert _normalize_math_fn_spacing("calc(100%-2rem)") == "calc(100% - 2rem)"
    assert _normalize_math_fn_spacing("calc(100%+2rem)") == "calc(100% + 2rem)"
    assert _normalize_math_fn_spacing("calc(1px+1px)") == "calc(1px + 1px)"
    assert _normalize_math_fn_spacing("calc(var(--my_var)+1px)") == "calc(var(--my_var) + 1px)"
    assert _normalize_math_fn_spacing("calc(var(--a-b)-2rem)") == "calc(var(--a-b) - 2rem)"
    assert _normalize_math_fn_spacing("calc(1e-2+1e+2)") == "calc(1e-2 + 1e+2)"
    assert _normalize_math_fn_spacing("calc(100%- -2rem)") == "calc(100% - -2rem)"
    assert _normalize_math_fn_spacing("min(100%-2px,500px)") == "min(100% - 2px,500px)"
    assert _normalize_math_fn_spacing("clamp(1rem,100%-2rem,3rem)") == (
        "clamp(1rem,100% - 2rem,3rem)"
    )
    assert _normalize_math_fn_spacing('url("calc(100%-2rem)")') == 'url("calc(100%-2rem)")'
    assert _normalize_math_fn_spacing("calc(100% - 2rem)") == "calc(100% - 2rem)"


def test_m8a_iter2_math_spacing_constants_and_nested_minus() -> None:
    import time

    import pywind
    from pywind.emitter import _normalize_math_fn_spacing

    cases = {
        # F1: unary/binary minus directly before nested math functions
        "calc(100%-calc(10px+20px))": "calc(100% - calc(10px + 20px))",
        "calc(-calc(10px+20px))": "calc(-calc(10px + 20px))",
        "calc(100%-min(10px,2rem-5px))": "calc(100% - min(10px,2rem - 5px))",
        "calc(100%-clamp(1rem,2vw+0.5rem,3rem))": "calc(100% - clamp(1rem,2vw + 0.5rem,3rem))",
        "calc(100%--calc(10px+20px))": "calc(100% - -calc(10px + 20px))",
        "calc(100% -calc(10px+20px))": "calc(100% - calc(10px + 20px))",
        "calc(var(--a)-calc(10px+20px))": "calc(var(--a) - calc(10px + 20px))",
        "calc(10px-calc(1px+2px))": "calc(10px - calc(1px + 2px))",
        "calc(100%-calc(50%-calc(10px+20px)))": "calc(100% - calc(50% - calc(10px + 20px)))",
        # Vendor prefixes and custom idents must remain untouched
        "-webkit-calc(10px+20px)": "-webkit-calc(10px+20px)",
        "my-calc(10px+20px)": "my-calc(10px+20px)",
        "calc(my-calc(10px+20px))": "calc(my-calc(10px+20px))",
        "calc(-webkit-calc(10px+20px))": "calc(-webkit-calc(10px+20px))",
        "calc(foo--calc(10px+20px))": "calc(foo--calc(10px+20px))",
        "--calc(10px+20px)": "--calc(10px+20px)",
        # F3: CSS Values Level 4 math constants
        "calc(e-1px)": "calc(e - 1px)",
        "calc(pi-1px)": "calc(pi - 1px)",
        "calc(PI+2)": "calc(PI + 2)",
        "calc(infinity-1)": "calc(infinity - 1)",
        "calc(-infinity-1)": "calc(-infinity - 1)",
        "calc(NaN+1)": "calc(NaN + 1)",
        "calc(10px-pi-1px)": "calc(10px - pi - 1px)",
        "calc(var(--pi-val))": "calc(var(--pi-val))",
        "calc(foo-bar-1px)": "calc(foo-bar-1px)",
        "calc(my_pi-1px)": "calc(my_pi-1px)",
        "calc(100%-foo-e-1)": "calc(100% - foo-e-1)",
        "calc(100%-e-1)": "calc(100% - e - 1)",
        "calc(10px-calc(e-1px))": "calc(10px - calc(e - 1px))",
        # F4: CSS Values Level 4 math functions
        "round(nearest,100%-2rem,10px)": "round(nearest,100% - 2rem,10px)",
        "mod(100%-2rem,10px)": "mod(100% - 2rem,10px)",
        "rem(100%-2rem,10px)": "rem(100% - 2rem,10px)",
        "abs(10px-20px)": "abs(10px - 20px)",
        "sign(10px-20px)": "sign(10px - 20px)",
        "pow(2,3+1)": "pow(2,3 + 1)",
        "sqrt(4px+5px)": "sqrt(4px + 5px)",
        "hypot(3px+1px,4px-1px)": "hypot(3px + 1px,4px - 1px)",
        "log(100-1,e)": "log(100 - 1,e)",
        "exp(1+2)": "exp(1 + 2)",
        "sin(1deg+2deg)": "sin(1deg + 2deg)",
        "atan2(100%-10px,50%+5px)": "atan2(100% - 10px,50% + 5px)",
    }
    for raw, expected in cases.items():
        first = _normalize_math_fn_spacing(raw)
        assert first == expected, f"{raw!r} -> {first!r} != {expected!r}"
        assert _normalize_math_fn_spacing(first) == first, f"non-idempotent on {raw!r}: {first!r}"

    res = pywind.compile(
        classes=[
            "w-[calc(100%-calc(10px+20px))]",
            "w-[calc(-calc(10px+20px))]",
            "w-[calc(e-1px)]",
            "w-[calc(pi-1px)]",
            "w-[round(nearest,100%-2rem,10px)]",
            "w-[mod(100%-2rem,10px)]",
        ],
        preflight=False,
    )
    css = str(res)
    assert "calc(100% - calc(10px + 20px))" in css
    assert "calc(-calc(10px + 20px))" in css
    assert "calc(e - 1px)" in css
    assert "calc(pi - 1px)" in css
    assert "round(nearest,100% - 2rem,10px)" in css
    assert "mod(100% - 2rem,10px)" in css

    # Verify linear O(n) scaling on large nested/repeated math expressions.
    big = "calc(" + "-calc(".join(["10px+1px"] * 500) + ")" * 500
    t0 = time.monotonic()
    norm_big = _normalize_math_fn_spacing(big)
    assert time.monotonic() - t0 < 0.5
    assert _normalize_math_fn_spacing(norm_big) == norm_big


def test_m8a_iter3_math_spacing_parens_neg_and_dashed() -> None:
    import time

    import pywind
    from pywind.emitter import _normalize_math_fn_spacing

    cases = {
        # F1: -(...) inside math functions inherits active math frame
        "calc(100%-(10px+20px))": "calc(100% - (10px + 20px))",
        "calc(10px-(10px+20px))": "calc(10px - (10px + 20px))",
        "calc(-(-5px+2px))": "calc(-(-5px + 2px))",
        "calc(10px-(-5px+2px))": "calc(10px - (-5px + 2px))",
        "calc(10px-(-calc(1+2)))": "calc(10px - (-calc(1 + 2)))",
        "calc(100%-(-calc(1+2)))": "calc(100% - (-calc(1 + 2)))",
        "calc(100%-(e-1px))": "calc(100% - (e - 1px))",
        "calc(100%-(1+2)-calc(3+4))": "calc(100% - (1 + 2) - calc(3 + 4))",
        "calc(100%-(10px-calc(1+2)))": "calc(100% - (10px - calc(1 + 2)))",
        "calc(100%--(1+2))": "calc(100% - -(1 + 2))",
        "calc(100%---(1+2))": "calc(100% - --(1 + 2))",
        # F2: top-level and non-math-context negated math functions
        "-calc(10px+20px)": "-calc(10px + 20px)",
        "-min(10px,2rem-5px)": "-min(10px,2rem - 5px)",
        "-clamp(1rem,2vw+0.5rem,3rem)": "-clamp(1rem,2vw + 0.5rem,3rem)",
        "10px -calc(10px+20px)": "10px -calc(10px + 20px)",
        "translateX(-calc(10px+20px))": "translateX(-calc(10px + 20px))",
        "translate(-calc(10px+20px),-min(5px,10px-2px))": (
            "translate(-calc(10px + 20px),-min(5px,10px - 2px))"
        ),
        "100%-calc(1+2)": "100%-calc(1 + 2)",
        "100% -calc(1+2)": "100% -calc(1 + 2)",
        "100%+-calc(1+2)": "100%+-calc(1 + 2)",
        # F4: dashed custom functions stay untouched (CSS Syntax Level 3)
        "--calc(1+2)": "--calc(1+2)",
        "calc(--calc(1+2))": "calc(--calc(1+2))",
        "calc(10px---calc(1+2))": "calc(10px - --calc(1+2))",
        "calc(10px - --calc(1+2))": "calc(10px - --calc(1+2))",
        "calc(10px --calc(1+2))": "calc(10px --calc(1+2))",
        "calc(100%---calc(10px+20px))": "calc(100% - --calc(10px+20px))",
        "calc(100% --calc(10px+20px))": "calc(100% --calc(10px+20px))",
        "foo--calc(1+2)": "foo--calc(1+2)",
        "my-calc(1+2)": "my-calc(1+2)",
        # F5: vendor-prefixed functions at token boundaries stay unsplit
        "calc(10px -webkit-calc(1+2))": "calc(10px -webkit-calc(1+2))",
        "calc(100% -webkit-calc(1+2))": "calc(100% -webkit-calc(1+2))",
        "calc(10px -my-calc(1+2))": "calc(10px -my-calc(1+2))",
        "calc(10px/*c*/-webkit-calc(1+2))": "calc(10px/*c*/-webkit-calc(1+2))",
        "calc(10px -webkit-calc(calc(1+2)))": "calc(10px -webkit-calc(calc(1 + 2)))",
    }
    for raw, expected in cases.items():
        first = _normalize_math_fn_spacing(raw)
        assert first == expected, f"{raw!r} -> {first!r} != {expected!r}"
        assert _normalize_math_fn_spacing(first) == first, f"non-idempotent on {raw!r}: {first!r}"

    res = pywind.compile(
        classes=[
            "w-[calc(100%-(10px+20px))]",
            "w-[calc(-(-5px+2px))]",
            "w-[-calc(10px+20px)]",
            "top-[-min(10px,2rem-5px)]",
            "m-[10px_-calc(10px+20px)]",
            "[transform:translateX(-calc(10px+20px))]",
            "[rotate:-calc(10deg+5deg)]",
            "w-[calc(10px_-webkit-calc(1+2))]",
        ],
        preflight=False,
    )
    css = str(res)
    assert "width: calc(100% - (10px + 20px));" in css
    assert "width: calc(-(-5px + 2px));" in css
    assert "width: -calc(10px + 20px);" in css
    assert "top: -min(10px,2rem - 5px);" in css
    assert "margin: 10px -calc(10px + 20px);" in css
    assert "transform: translateX(-calc(10px + 20px));" in css
    assert "rotate: -calc(10deg + 5deg);" in css
    assert "width: calc(10px -webkit-calc(1+2));" in css

    # Verify linear scaling on repeated token-start hyphenated functions.
    vendor_big = "calc(" + "10px -webkit-calc(1+2) + " * 1000 + "1px)"
    t0 = time.monotonic()
    norm_vendor = _normalize_math_fn_spacing(vendor_big)
    assert time.monotonic() - t0 < 0.5
    assert norm_vendor == vendor_big


def test_m8a_iter4_math_spacing_escapes_constants_ws_and_bare_dashes() -> None:
    import time

    import pywind
    from pywind.emitter import _normalize_math_fn_spacing

    cases = {
        # F1: unquoted CSS backslash escapes outside quotes
        r"calc(10px - var(--x, \") - calc(1+2))": r"calc(10px - var(--x, \") - calc(1 + 2))",
        r"calc(10px - var(--x, \)) + 1+2)": r"calc(10px - var(--x, \)) + 1 + 2)",
        r"calc(10px - \"a+b\" - 1+2)": r"calc(10px - \"a+b\" - 1 + 2)",
        r"calc(10px-\"a+b)-calc(1+2)": r"calc(10px - \"a+b)-calc(1 + 2)",
        r"calc(10px-\'a+b)-calc(1+2)": r"calc(10px - \'a+b)-calc(1 + 2)",
        r"calc(10px-\(1+2)-3px)": r"calc(10px - \(1 + 2)-3px)",
        r"calc(10px-\\(1+2))": r"calc(10px - \\(1 + 2))",
        r"calc(10px - \)-1+2)": r"calc(10px - \)-1 + 2)",
        "calc(10px-\\\r\n(1+2))": "calc(10px - \\\r\n(1 + 2))",
        "calc(1+2)\\": "calc(1 + 2)\\",
        r"calc(10px - \\calc(1+2))": r"calc(10px - \\calc(1+2))",
        # F2: hyphenated constants across whitespace/comments & non-ASCII idents
        "calc(foo-e -1)": "calc(foo-e -1)",
        "calc(foo-e +1)": "calc(foo-e +1)",
        "calc(foo-e/*c*/-1)": "calc(foo-e/*c*/-1)",
        "calc(foo-e/*c*/-(1+2))": "calc(foo-e/*c*/-(1 + 2))",
        "calc(my-pi -1)": "calc(my-pi -1)",
        "calc(my-pi/*c*/-1)": "calc(my-pi/*c*/-1)",
        "calc(--e -1)": "calc(--e -1)",
        "calc(--e/*c*/-1)": "calc(--e/*c*/-1)",
        "calc(a-b-e -1)": "calc(a-b-e -1)",
        "calc(foo-infinity -1)": "calc(foo-infinity -1)",
        "calc(foo-nan -1)": "calc(foo-nan -1)",
        "calc(foo-e -calc(1+2))": "calc(foo-e -calc(1 + 2))",
        "calc(é-e-1)": "calc(é-e-1)",
        "calc(é-e -1)": "calc(é-e -1)",
        "calc(π-pi-1)": "calc(π-pi-1)",
        "calc(épi-1)": "calc(épi-1)",
        "calc(\u03b1-nan-1)": "calc(\u03b1-nan-1)",
        r"calc(foo\ e -1)": r"calc(foo\ e -1)",
        "calc(e -1)": "calc(e - 1)",
        "calc(pi -1)": "calc(pi - 1)",
        "calc(e/*c*/-1)": "calc(e/*c*/ - 1)",
        "calc(infinity -1)": "calc(infinity - 1)",
        "calc(NaN +1)": "calc(NaN + 1)",
        "calc(-infinity +1)": "calc(-infinity + 1)",
        "calc(e-calc(1+2))": "calc(e - calc(1 + 2))",
        "calc(10px-e)": "calc(10px - e)",
        "calc(10px+pi)": "calc(10px + pi)",
        "calc(10px-e -1)": "calc(10px - e - 1)",
        "calc(10px--e -1)": "calc(10px - -e - 1)",
        "calc(10px---e -1)": "calc(10px - --e -1)",
        "calc(10px - -e -1)": "calc(10px - -e - 1)",
        "calc(-e -1)": "calc(-e - 1)",
        "calc(-e/*c*/-1)": "calc(-e/*c*/ - 1)",
        # F3: CSS Syntax Level 3 whitespace only (_WS_CHARS)
        "calc(1\xa0+ 2)": "calc(1\xa0 + 2)",
        "calc(1\xa0+2)": "calc(1\xa0 + 2)",
        "calc(1\xa0-2)": "calc(1\xa0 - 2)",
        "calc(1\u2003+2)": "calc(1\u2003 + 2)",
        "calc(1\u3000+2)": "calc(1\u3000 + 2)",
        "calc(1\x0b+2)": "calc(1\x0b+2)",
        "calc(1\x0b+ 2)": "calc(1\x0b+ 2)",
        # F4: bare --( / ---( inherit enclosing math_stack frame
        "calc(--(1+2))": "calc(--(1 + 2))",
        "calc(---(1+2))": "calc(---(1 + 2))",
        "calc(10px---(1+2))": "calc(10px - --(1 + 2))",
        "calc(10px+--(1+2))": "calc(10px + --(1 + 2))",
        "calc(10px - --(1+2))": "calc(10px - --(1 + 2))",
        "calc(10px --(1+2))": "calc(10px - -(1 + 2))",
        "--(1+2)": "--(1+2)",
        "calc(--calc(1+2))": "calc(--calc(1+2))",
        "calc(--my-fn(1+2))": "calc(--my-fn(1+2))",
        "calc(10px - ---calc(1+2))": "calc(10px - ---calc(1+2))",
    }
    for raw, expected in cases.items():
        first = _normalize_math_fn_spacing(raw)
        assert first == expected, f"{raw!r} -> {first!r} != {expected!r}"
        assert _normalize_math_fn_spacing(first) == first, f"non-idempotent on {raw!r}: {first!r}"

    # Verify compiled CSS (expanded and minified) for F1, F2, F3, F4.
    css_f1_a = '@import "pywind";\n.a { width: calc(10px - var(--x, \\") - calc(1+2)); }'
    assert 'width: calc(10px - var(--x, \\") - calc(1 + 2));' in str(
        pywind.compile(css=css_f1_a, preflight=False)
    )
    assert r"calc(10px - var(--x,\") - calc(1 + 2))" in str(
        pywind.compile(css=css_f1_a, preflight=False, minify=True)
    )

    css_f1_b = '@import "pywind";\n.b { width: calc(10px - var(--x, \\)) + 1+2); }'
    assert "width: calc(10px - var(--x, \\)) + 1 + 2);" in str(
        pywind.compile(css=css_f1_b, preflight=False)
    )
    assert "calc(10px - var(--x,\\)) + 1 + 2)" in str(
        pywind.compile(css=css_f1_b, preflight=False, minify=True)
    )

    css_f2 = '@import "pywind";\n.c { width: calc(foo-e/*c*/-1); }'
    assert "width: calc(foo-e -1);" in str(pywind.compile(css=css_f2, preflight=False))

    css_f2_uni = '@import "pywind";\n.u { width: calc(é-e-1); }'
    assert "width: calc(é-e-1);" in str(pywind.compile(css=css_f2_uni, preflight=False))

    css_f3 = '@import "pywind";\n.w { width: calc(1\u00a0+ 2); }'
    assert "width: calc(1\u00a0 + 2);" in str(pywind.compile(css=css_f3, preflight=False))

    css_f4 = pywind.compile(
        classes=[
            "w-[calc(--(1+2))]",
            "w-[calc(---(1+2))]",
            "w-[calc(10px---(1+2))]",
            "w-[calc(10px+--(1+2))]",
            "w-[calc(10px_-_--(1+2))]",
        ],
        preflight=False,
    ).css
    assert "width: calc(--(1 + 2));" in css_f4
    assert "width: calc(---(1 + 2));" in css_f4
    assert "width: calc(10px - --(1 + 2));" in css_f4
    assert "width: calc(10px + --(1 + 2));" in css_f4

    # Linear O(n) scaling on repeated backslash-paren and hyphenated-constant tokens.
    esc_big = "calc(" + r"\(" * 5000 + "1+2)"
    t0 = time.monotonic()
    norm_esc = _normalize_math_fn_spacing(esc_big)
    assert time.monotonic() - t0 < 0.5
    assert _normalize_math_fn_spacing(norm_esc) == norm_esc

    const_big = "calc(" + "foo-e " * 2000 + "-1)"
    t0 = time.monotonic()
    norm_const = _normalize_math_fn_spacing(const_big)
    assert time.monotonic() - t0 < 0.5
    assert norm_const == const_big


def test_m8a_iter5_kept_comment_colon_escapes_and_sci_notation() -> None:
    import time

    import pywind
    from pywind.emitter import _normalize_math_fn_spacing

    # M1 (R2-MAJOR-3): selector context keeps descendant space before ':' after kept /*! comment;
    # declaration context still trims before ':'.
    for raw, expected in (
        (r".\32/*c*/ /*! keep */:hover{color:red}", r".\32  /*! keep */:hover{color:red}"),
        (r".\32  /*! keep */:hover{color:red}", r".\32  /*! keep */:hover{color:red}"),
        (".a /*! keep */:hover{color:red}", ".a /*! keep */:hover{color:red}"),
        (".a /*c*/ /*! keep */:hover{color:red}", ".a /*! keep */:hover{color:red}"),
        (".a /*! keep */::before{color:red}", ".a /*! keep */::before{color:red}"),
        (".a:hover /*! keep */:focus{color:red}", ".a:hover /*! keep */:focus{color:red}"),
        (".a { color /*! keep */: red; }", ".a{color/*! keep */:red}"),
        (r".\32/*c*/:hover{color:red}", r".\32:hover{color:red}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    raw_graph = _bare_graph(
        raw_rules=(
            ResolvedRule(
                selector="",
                raw_css=".a /*! keep */:hover { color: red; }",
                layer="components",
                source_order=1,
            ),
        ),
        layer_order=("components",),
    )
    assert (
        emit_css(raw_graph, minify=True)[0]
        == "@layer components;@layer components{.a /*! keep */:hover{color:red}}"
    )

    # N1 + N4: generalized even backslash runs before '(', unary-negated \\(, and strict
    # scientific-notation guard requiring adjacency and an ASCII digit exponent.
    cases = {
        r"calc(10px-\\(1+2))": r"calc(10px - \\(1 + 2))",
        r"calc(10px-\\\\(1+2))": r"calc(10px - \\\\(1 + 2))",
        r"calc(10px-\\\\\\(1+2))": r"calc(10px - \\\\\\(1 + 2))",
        r"calc(\\\\(1+2))": r"calc(\\\\(1 + 2))",
        r"calc(10px - -\\(1+2))": r"calc(10px - -\\(1 + 2))",
        r"calc(10px - --\\(1+2))": r"calc(10px - --\\(1 + 2))",
        r"calc(10px---\\(1+2))": r"calc(10px - --\\(1 + 2))",
        r"calc(10px-\\calc(1+2))": r"calc(10px - \\calc(1+2))",
        r"calc(10px-\\\\calc(1+2))": r"calc(10px - \\\\calc(1+2))",
        r"calc(10px-foo\\(1+2))": r"calc(10px - foo\\(1+2))",
        r"calc(10px-\\\(1+2))": r"calc(10px - \\\(1 + 2))",
        r"calc(10px-\\\\\(1+2))": r"calc(10px - \\\\\(1 + 2))",
        r"\\(1+2)": r"\\(1+2)",
        "calc(1e-2)": "calc(1e-2)",
        "calc(10E+3)": "calc(10E+3)",
        "calc(1e-2+1e+2)": "calc(1e-2 + 1e+2)",
        "calc(1e -2)": "calc(1e - 2)",
        "calc(1e +2)": "calc(1e + 2)",
        "calc(1e/*c*/-2)": "calc(1e/*c*/ - 2)",
        "calc(1e/*c*/+2)": "calc(1e/*c*/ + 2)",
        "calc(10E -2)": "calc(10E - 2)",
        "calc(1e -.5)": "calc(1e - .5)",
        "calc(1e-.5)": "calc(1e - .5)",
        "calc(1e+.5)": "calc(1e + .5)",
        "calc(10px - 10e/*c*/-2)": "calc(10px - 10e/*c*/ - 2)",
        "calc(10px - 1.5e/*c*/+2)": "calc(10px - 1.5e/*c*/ + 2)",
    }
    for raw, expected in cases.items():
        first = _normalize_math_fn_spacing(raw)
        assert first == expected, f"{raw!r} -> {first!r} != {expected!r}"
        assert _normalize_math_fn_spacing(first) == first, f"non-idempotent on {raw!r}: {first!r}"

    # Verify N2 & N3 end-to-end through pywind.compile() (expanded and minified).
    for raw_val, exp_val in (
        ("calc(10px - \\\r\ncalc(1+2))", "calc(10px - \\\ncalc(1 + 2))"),
        ("calc(10px - \\\r\n(1+2))", "calc(10px - \\\n(1 + 2))"),
        ("calc(10px-\\\r\n1+2)", "calc(10px - \\\n1 + 2)"),
        ("calc(foo-e/*c*/-(1+2))", "calc(foo-e -(1 + 2))"),
        ("calc(foo/*c*/-(1+2))", "calc(foo -(1 + 2))"),
        ("calc(1e/*c*/-2)", "calc(1e - 2)"),
        ("calc(1e/*c*/+2)", "calc(1e + 2)"),
    ):
        css_in = f'@import "pywind";\n.a {{ width: {raw_val}; }}'
        exp_css = pywind.compile(css=css_in, preflight=False, minify=False).css
        min_css = pywind.compile(css=css_in, preflight=False, minify=True).css
        assert f"width: {exp_val};" in exp_css, (raw_val, exp_css)
        assert f".a{{width:{exp_val}}}" in min_css, (raw_val, min_css)
        assert _minify_css(min_css) == min_css, (raw_val, min_css)

    # Linear O(n) check on long backslash prefix before '('.
    bs_big = "calc(" + r"\\" * 10_000 + "(1+2))"
    t0 = time.monotonic()
    norm_bs = _normalize_math_fn_spacing(bs_big)
    assert time.monotonic() - t0 < 0.5
    assert "(1 + 2)" in norm_bs


def test_m8a_iter6_kept_comment_chains_and_trailing_semis() -> None:
    import time

    # M1b: consecutive kept /*! ... */ comments retain a single separator when needed.
    for raw, expected in (
        (
            r".\32/*! keep */ /*! keep2 */:hover{color:red}",
            r".\32/*! keep */ /*! keep2 */:hover{color:red}",
        ),
        (
            r".\32 /*! keep */ /*! keep2 */:hover{color:red}",
            r".\32 /*! keep */ /*! keep2 */:hover{color:red}",
        ),
        (
            r".\32/*c*/ /*! keep */ /*! keep2 */:hover{color:red}",
            r".\32  /*! keep *//*! keep2 */:hover{color:red}",
        ),
        (
            ".a/*! keep */ /*! keep2 */:hover{color:red}",
            ".a/*! keep */ /*! keep2 */:hover{color:red}",
        ),
        (
            ".a/*! keep */ /*c*/ /*! keep2 */:hover{color:red}",
            ".a/*! keep */ /*! keep2 */:hover{color:red}",
        ),
        (".a/*! keep */ /*! keep2 */.b{color:red}", ".a/*! keep */ /*! keep2 */.b{color:red}"),
        ("div/*! keep */ /*! keep2 */p{color:red}", "div/*! keep */ /*! keep2 */p{color:red}"),
        (
            ".a{margin:1px/*! keep */ /*! keep2 */2px}",
            ".a{margin:1px/*! keep */ /*! keep2 */2px}",
        ),
        (
            ".a /*! keep */ /*! keep2 */:hover{color:red}",
            ".a /*! keep *//*! keep2 */:hover{color:red}",
        ),
        (".a{color: red /*! keep */ /*! keep2 */;}", ".a{color:red/*! keep *//*! keep2 */}"),
        (
            ".a{color: red /*! keep */ /*! keep2 */ ;background:blue}",
            ".a{color:red/*! keep *//*! keep2 */;background:blue}",
        ),
        ("p/*! a */ /*! b */ q{color:red}", "p/*! a *//*! b */ q{color:red}"),
        ("p/*! a */ /*! b */ /*! c */q{color:red}", "p/*! a */ /*! b *//*! c */q{color:red}"),
        ("p/*! a *//*! b */ /*! c */q{color:red}", "p/*! a *//*! b */ /*! c */q{color:red}"),
        ("p/*! a */ /*! b */ /*! c */ q{color:red}", "p/*! a *//*! b *//*! c */ q{color:red}"),
        ("/*! banner */ /*! keep2 */.a{color:red}", "/*! banner *//*! keep2 */.a{color:red}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    raw_graph = _bare_graph(
        raw_rules=(
            ResolvedRule(
                selector="",
                raw_css=r".\32/*! keep */ /*! keep2 */:hover { color: red; }",
                layer="components",
                source_order=1,
            ),
        ),
        layer_order=("components",),
    )
    assert emit_css(raw_graph, minify=True)[0] == (
        r"@layer components;@layer components{.\32/*! keep */ /*! keep2 */:hover{color:red}}"
    )

    # MIN-SEMI: collapse any run of trailing ';' before '}' in a single pass.
    for raw, expected in (
        (".a{color:red;;}", ".a{color:red}"),
        (".a{color:red;;;;}", ".a{color:red}"),
        (".a{color:red; ;}", ".a{color:red}"),
        (".a{color:red;/*! k */;;}", ".a{color:red;/*! k */}"),
        (".a{color:red;;/*! k */;;}", ".a{color:red;;/*! k */}"),
        (r"\\( /*c*/p{.\32 /*d*/;;}", r"\\( p{.\32}"),
        (".a{--x: ;;}", ".a{--x: }"),
        (".a{--x:;;}", ".a{--x: }"),
        (".a{--x:/*! k */;;}", ".a{--x: /*! k */}"),
        (".a{;;;}", ".a{}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, raw
        assert _minify_css(minified) == minified, raw

    # Linear O(n) check on long kept-comment chain and trailing semicolon run.
    cmt_big = "div" + "/*! k */ " * 10_000 + "p{color:red}"
    t0 = time.monotonic()
    cmt_out = _minify_css(cmt_big)
    assert time.monotonic() - t0 < 1.0
    assert cmt_out.endswith("/*! k */ p{color:red}")

    semi_big = ".a{color:red" + ";" * 10_000 + "}"
    t1 = time.monotonic()
    assert _minify_css(semi_big) == ".a{color:red}"
    assert time.monotonic() - t1 < 1.0


def test_m8a_iter7_colon_sep_and_cmt_adj() -> None:
    import pywind

    prefix = "@layer theme,base,components,utilities;"

    # End-to-end compile(..., minify=True) preserving ': :' and N3b fixes while staying compact.
    for css_in, expected_body in (
        (".a :/*c*/:before { color: red; }", ".a : :before{color:red}"),
        (".a:/*c*/:before { color: red; }", ".a: :before{color:red}"),
        (".a:not(:/*c*/:before) { color: red; }", ".a:not(: :before){color:red}"),
        (".a { --x: :/*c*/: ; }", ".a{--x: : :}"),
        ("./*c*/foo { color: red; }", ".foo{color:red}"),
        ("div./*c*/foo { color: red; }", "div.foo{color:red}"),
        (".a { --x: ./*c*/foo; }", ".a{--x:.foo}"),
        (".a:nth-child(2n/*c*/- 1) { color: red; }", ".a:nth-child(2n - 1){color:red}"),
        (".a { width: 10/*c*/%; }", ".a{width:10 %}"),
        (".a { --x: -/*c*/url(a); }", ".a{--x:- url(a)}"),
        (".a { --x: #/*c*/url(a); }", ".a{--x:# url(a)}"),
        (".a { --x: @/*c*/url(a); }", ".a{--x:@ url(a)}"),
        (".a:hover { color: red; }", ".a:hover{color:red}"),
        (".a::before { color: red; }", ".a::before{color:red}"),
        (".a ::before { color: red; }", ".a ::before{color:red}"),
    ):
        compiled = str(pywind.compile(css=css_in, minify=True, preflight=False))
        assert compiled == prefix + expected_body, (css_in, compiled)
        assert _minify_css(compiled) == compiled, compiled

    # Direct _minify_css() checks for ': :' preservation and MIN-CMT-ADJ.
    for raw, expected in (
        (".a{--x:a : :b}", ".a{--x:a: :b}"),
        (".a :/*c*/:before{color:red}", ".a : :before{color:red}"),
        (".a:/*c*/:before{color:red}", ".a: :before{color:red}"),
        (".a{--x: :/*c*/:}", ".a{--x: : :}"),
        (".a{--x:/*c*/:}", ".a{--x: :}"),
        (".a{--x: ::b}", ".a{--x: ::b}"),
        (".a{--x:::b}", ".a{--x:::b}"),
        (".a :/*! k1 */ :before{color:red}", ".a :/*! k1 */ :before{color:red}"),
        (".a :/*! k1 */ /*! k2 */ :before{color:red}", ".a :/*! k1 *//*! k2 */ :before{color:red}"),
        (".a{--x: : /*! k1 */ :}", ".a{--x: :/*! k1 */ :}"),
        (r".\32 :/*c*/:before{color:red}", r".\32 : :before{color:red}"),
        (r".\32/*c*/ :/*d*/:before{color:red}", r".\32  : :before{color:red}"),
        (".a/*c*//*! k1 */.b{color:red}", ".a/*! k1 */.b{color:red}"),
        (".a/*c*//*! k1 */:hover{color:red}", ".a/*! k1 */:hover{color:red}"),
        ("p/*c*//*! k1 */q{color:red}", "p/*! k1 */q{color:red}"),
        (r".\32/*c*//*! k1 */0{color:red}", r".\32  /*! k1 */0{color:red}"),
        (r".\32/*c*//*! k1 */:hover{color:red}", r".\32  /*! k1 */:hover{color:red}"),
        (".a{margin:1px/*c*//*! k1 */2px}", ".a{margin:1px/*! k1 */2px}"),
        (".a/*! k1 *//*c*//*! k2 */.b{color:red}", ".a/*! k1 *//*! k2 */.b{color:red}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, (raw, minified)
        assert _minify_css(minified) == minified, (raw, minified)


def test_m8a_iter8_theme_colon_and_escape_leading_zero() -> None:
    import pywind
    from pywind.css_parser import _decode_css_escapes, _tokenize, _TokenKind

    def _sig_tokens(css: str) -> list[tuple[_TokenKind, str]]:
        out: list[tuple[_TokenKind, str]] = []
        for tok in _tokenize(css, source="<test>"):
            if tok.kind in {_TokenKind.WHITESPACE, _TokenKind.COMMENT, _TokenKind.EOF}:
                continue
            val = _decode_css_escapes(tok.value) if tok.kind == _TokenKind.IDENT else tok.value
            out.append((tok.kind, val))
        return out

    prefix = "@layer theme,base,components,utilities;"

    # F1: @theme / @theme static variables starting with ':' stay idempotent and preserve ': :'.
    for css_in, expected_exp_part, expected_min in (
        (
            "@theme static { --foo: :/*c*/: ; }",
            "--foo: : :;",
            prefix + "@layer theme{:root,:host{--foo: : :}}",
        ),
        (
            "@theme static { --foo: :/*c*/: !important; }",
            "--foo: : : !important;",
            prefix + "@layer theme{:root,:host{--foo: : :!important}}",
        ),
        (
            "@theme static { --foo: : : ; }",
            "--foo: : :;",
            prefix + "@layer theme{:root,:host{--foo: : :}}",
        ),
        (
            "@theme static { --foo: :b; }",
            "--foo: :b;",
            prefix + "@layer theme{:root,:host{--foo: :b}}",
        ),
        (
            "@theme static { --foo: ::b; }",
            "--foo: ::b;",
            prefix + "@layer theme{:root,:host{--foo: ::b}}",
        ),
        (
            "@theme { --bar: :/*c*/: ; } .u { color: var(--bar); }",
            "--bar: : :;",
            prefix + "@layer theme{:root,:host{--bar: : :}}.u{color:var(--bar)}",
        ),
        (
            "@theme static { --baz: red; }",
            "--baz: red;",
            prefix + "@layer theme{:root,:host{--baz:red}}",
        ),
        (
            "@theme static { --empty: ; }",
            "--empty: ;",
            prefix + "@layer theme{:root,:host{--empty: }}",
        ),
    ):
        expanded = str(pywind.compile(css=css_in, minify=False, preflight=False))
        m1 = str(pywind.compile(css=css_in, minify=True, preflight=False))
        m2 = str(pywind.compile(css=m1, minify=True, preflight=False))
        assert expected_exp_part in expanded, (css_in, expanded)
        assert m1 == expected_min, (css_in, m1)
        assert m2 == m1, (css_in, m1, m2)
        assert _minify_css(m1) == m1, (css_in, m1)

    # F2: compile() preserves leading '0' when a word token directly follows an escape token.
    for css_in, classes, expected_min in (
        (r".a { --x: \32 0.5rem; }", "", prefix + r".a{--x:\32 0.5rem}"),
        (r".a { --x: \32 -0.5rem; }", "", prefix + r".a{--x:\32 -0.5rem}"),
        (r".a { --x: \-0.5rem; }", "", prefix + r".a{--x:\-0.5rem}"),
        (r".a { --x: \g0.5rem; }", "", prefix + r".a{--x:\g0.5rem}"),
        (r".a { --x: \32 0.5; }", "", prefix + r".a{--x:\32 0.5}"),
        (r".\32 0.5rem { color: red; }", "", prefix + r".\32 0.5rem{color:red}"),
        (
            r"@theme static { --foo: \32 0.5rem; }",
            "",
            prefix + r"@layer theme{:root,:host{--foo:\32 0.5rem}}",
        ),
        (
            r"@utility my-u9 { --x: \32 0.5rem; }",
            "my-u9",
            prefix + r"@layer utilities{.my-u9{--x:\32 0.5rem}}",
        ),
        (r".a { --x: foo\32 0.5rem; }", "", prefix + r".a{--x:foo\32 0.5rem}"),
        (r".a { --x: \123456 0.5rem; }", "", prefix + r".a{--x:\123456 0.5rem}"),
        (r".a { --x: \1234560.5rem; }", "", prefix + r".a{--x:\1234560.5rem}"),
        (r".a { --x: \32\33 0.5rem; }", "", prefix + r".a{--x:\32\33 0.5rem}"),
        (r".a { --x: \32-0.5rem; }", "", prefix + r".a{--x:\32-0.5rem}"),
    ):
        expanded = str(pywind.compile(css=css_in, classes=classes, minify=False, preflight=False))
        m1 = str(pywind.compile(css=css_in, classes=classes, minify=True, preflight=False))
        m2 = str(pywind.compile(css=m1, classes=classes, minify=True, preflight=False))
        assert m1 == expected_min, (css_in, m1)
        assert m2 == m1, (css_in, m1, m2)
        exp_no_semi = [t for t in _sig_tokens(expanded) if t[0] != _TokenKind.SEMICOLON]
        min_no_semi = [t for t in _sig_tokens(m1) if t[0] != _TokenKind.SEMICOLON]
        assert min_no_semi == exp_no_semi, (css_in, exp_no_semi, min_no_semi)

    # F2 direct _minify_css(): glued escape-word cases preserve '0', separated ones still shorten.
    for raw, expected in (
        (r".a{--x:foo\32 0.5rem}", r".a{--x:foo\32 0.5rem}"),
        (r".a{--x:\123456 0.5rem}", r".a{--x:\123456 0.5rem}"),
        (r".a{--x:\1234560.5rem}", r".a{--x:\1234560.5rem}"),
        (r".a{--x:\32 0.5rem 0.5rem}", r".a{--x:\32 0.5rem .5rem}"),
        (r".a{margin: 0.5rem}", r".a{margin:.5rem}"),
        (r".a{--x:\32  0.5rem}", r".a{--x:\32  .5rem}"),
        (r".a{--x:\32  -0.5rem}", r".a{--x:\32  -.5rem}"),
        (r".a{--x:\32/*c*/0.5rem}", r".a{--x:\32  .5rem}"),
        (r".a{--x:\32/*! k */0.5rem}", r".a{--x:\32/*! k */.5rem}"),
        (r".a{--x:\32+0.5rem}", r".a{--x:\32+0.5rem}"),
    ):
        minified = _minify_css(raw)
        assert minified == expected, (raw, minified)
        assert _minify_css(minified) == minified, (raw, minified)
        if r"\32  " not in raw and r"\32/*c*/" not in raw and r"\32/*! k */" not in raw:
            if raw not in {r".a{margin: 0.5rem}", r".a{--x:\32 0.5rem 0.5rem}"}:
                assert _sig_tokens(minified) == _sig_tokens(raw), (raw, minified)
        else:
            raw_idents = [v for k, v in _sig_tokens(raw) if k == _TokenKind.IDENT]
            min_idents = [v for k, v in _sig_tokens(minified) if k == _TokenKind.IDENT]
            assert min_idents == raw_idents, (raw, raw_idents, min_idents)


def test_theme_math_fn_spacing_idempotent() -> None:
    import pywind

    prefix = "@layer theme,base,components,utilities;"
    cases = (
        (
            "@theme static { --foo: calc(1px+2px); }",
            "--foo: calc(1px + 2px);",
            prefix + "@layer theme{:root,:host{--foo:calc(1px + 2px)}}",
        ),
        (
            "@theme static { --foo: calc(100%-0.5rem); }",
            "--foo: calc(100% - 0.5rem);",
            prefix + "@layer theme{:root,:host{--foo:calc(100% - .5rem)}}",
        ),
        (
            "@theme static { --foo: calc(10px/*c*/+20px); }",
            "--foo: calc(10px + 20px);",
            prefix + "@layer theme{:root,:host{--foo:calc(10px + 20px)}}",
        ),
        (
            "@theme static { --foo: calc(100%-/*c*/2rem); }",
            "--foo: calc(100% - 2rem);",
            prefix + "@layer theme{:root,:host{--foo:calc(100% - 2rem)}}",
        ),
        (
            "@theme static { --foo: calc(1px+var(--bar)); }",
            "--foo: calc(1px + var(--bar));",
            prefix + "@layer theme{:root,:host{--foo:calc(1px + var(--bar))}}",
        ),
        (
            "@theme static { --foo: -calc(1px+2px); }",
            "--foo: -calc(1px + 2px);",
            prefix + "@layer theme{:root,:host{--foo:-calc(1px + 2px)}}",
        ),
        (
            "@theme { --foo: calc(1px+2px); } .u { width: var(--foo); }",
            "--foo: calc(1px + 2px);",
            prefix + "@layer theme{:root,:host{--foo:calc(1px + 2px)}}.u{width:var(--foo)}",
        ),
        (
            "@theme static { --foo: min(1px+2px, 10px); }",
            "--foo: min(1px + 2px, 10px);",
            prefix + "@layer theme{:root,:host{--foo:min(1px + 2px,10px)}}",
        ),
        (
            "@theme static { --foo: max(1px-2px, 10px); }",
            "--foo: max(1px - 2px, 10px);",
            prefix + "@layer theme{:root,:host{--foo:max(1px - 2px,10px)}}",
        ),
        (
            "@theme static { --foo: clamp(0.5rem, 1vw+2px, 2rem); }",
            "--foo: clamp(0.5rem, 1vw + 2px, 2rem);",
            prefix + "@layer theme{:root,:host{--foo:clamp(.5rem,1vw + 2px,2rem)}}",
        ),
        (
            "@theme static { --foo: round(nearest, 50%-10px, 5px); }",
            "--foo: round(nearest, 50% - 10px, 5px);",
            prefix + "@layer theme{:root,:host{--foo:round(nearest,50% - 10px,5px)}}",
        ),
        (
            "@theme static { --foo: mod(10px+5px, 3px); }",
            "--foo: mod(10px + 5px, 3px);",
            prefix + "@layer theme{:root,:host{--foo:mod(10px + 5px,3px)}}",
        ),
        (
            "@theme static { --foo: rem(10px-5px, 3px); }",
            "--foo: rem(10px - 5px, 3px);",
            prefix + "@layer theme{:root,:host{--foo:rem(10px - 5px,3px)}}",
        ),
        (
            "@theme static { --foo: calc(1px+2px) !important; }",
            "--foo: calc(1px + 2px) !important;",
            prefix + "@layer theme{:root,:host{--foo:calc(1px + 2px) !important}}",
        ),
        (
            "@theme static { --foo: calc(1px+2px); } "
            "@layer theme { :root { --bar: calc(1px+2px); } }",
            "--foo: calc(1px + 2px);",
            prefix + "@layer theme{:root,:host{--foo:calc(1px + 2px)}:root{--bar:calc(1px + 2px)}}",
        ),
    )
    for css_in, expected_exp_part, expected_min in cases:
        e1 = pywind.compile(css=css_in, minify=False, preflight=False).css
        e2 = pywind.compile(css=e1, minify=False, preflight=False).css
        m1 = pywind.compile(css=css_in, minify=True, preflight=False).css
        m2 = pywind.compile(css=m1, minify=True, preflight=False).css
        assert expected_exp_part in e1, (css_in, e1)
        assert e1 == e2, (css_in, e1, e2)
        assert m1 == expected_min, (css_in, m1)
        assert m1 == m2, (css_in, m1, m2)
        assert _minify_css(m1) == m1, (css_in, m1)


def test_theme_keyframes_and_raw_keyframes_math_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pywind
    import pywind.emitter as emitter_mod

    prefix = "@layer theme,base,components,utilities;"
    cases = (
        (
            "@theme static { --animate-x: x 1s; "
            "@keyframes x { from { width: calc(1px+2px); } to { width: calc(100%-0.5rem); } } }",
            (
                "@layer theme, base, components, utilities;\n"
                "@layer theme {\n"
                "  :root, :host {\n"
                "    --animate-x: x 1s;\n"
                "  }\n"
                "}\n"
                "@keyframes x {\n"
                "  from {\n"
                "    width: calc(1px + 2px);\n"
                "  }\n"
                "  to {\n"
                "    width: calc(100% - 0.5rem);\n"
                "  }\n"
                "}\n"
            ),
            prefix
            + "@layer theme{:root,:host{--animate-x:x 1s}}"
            + "@keyframes x{from{width:calc(1px + 2px)}to{width:calc(100% - .5rem)}}",
        ),
        (
            "@theme static { @keyframes x { from { width: calc(1px+2px); } } }",
            (
                "@layer theme, base, components, utilities;\n"
                "@keyframes x {\n"
                "  from {\n"
                "    width: calc(1px + 2px);\n"
                "  }\n"
                "}\n"
            ),
            prefix + "@keyframes x{from{width:calc(1px + 2px)}}",
        ),
        (
            "@theme static { --animate-x: x 1s; @keyframes x { from { width: 0.5rem; } } }",
            (
                "@layer theme, base, components, utilities;\n"
                "@layer theme {\n"
                "  :root, :host {\n"
                "    --animate-x: x 1s;\n"
                "  }\n"
                "}\n"
                "@keyframes x {\n"
                "  from {\n"
                "    width: 0.5rem;\n"
                "  }\n"
                "}\n"
            ),
            prefix + "@layer theme{:root,:host{--animate-x:x 1s}}@keyframes x{from{width:.5rem}}",
        ),
        (
            '@import "pywind"; '
            "@theme static { --animate-x: x 1s; @keyframes x { from { width: calc(1px+2px); } } }",
            (
                "@layer theme, base, components, utilities;\n"
                "@layer theme {\n"
                "  :root, :host {\n"
                "    --animate-x: x 1s;\n"
                "  }\n"
                "}\n"
                "@keyframes x {\n"
                "  from {\n"
                "    width: calc(1px + 2px);\n"
                "  }\n"
                "}\n"
            ),
            prefix
            + "@layer theme{:root,:host{--animate-x:x 1s}}"
            + "@keyframes x{from{width:calc(1px + 2px)}}",
        ),
        (
            '@import "pywind" source(none); '
            "@theme static { --animate-myk: myk 1s; @keyframes myk { "
            "from { width: sqrt(nan*\\32+1px) /*! k */; } "
            "to { --v: calc(infinity+2e-foo) /*! k */; } } } "
            ".u { animation: var(--animate-myk); }",
            (
                "@layer theme, base, components, utilities;\n"
                "@layer theme {\n"
                "  :root, :host {\n"
                "    --animate-myk: myk 1s;\n"
                "  }\n"
                "}\n"
                ".u {\n"
                "  animation: var(--animate-myk);\n"
                "}\n"
                "@keyframes myk {\n"
                "  from {\n"
                "    width: sqrt(nan*\\32 + 1px);\n"
                "  }\n"
                "  to {\n"
                "    --v: calc(infinity + 2e - foo);\n"
                "  }\n"
                "}\n"
            ),
            prefix
            + "@layer theme{:root,:host{--animate-myk:myk 1s}}"
            + ".u{animation:var(--animate-myk)}"
            + "@keyframes myk{from{width:sqrt(nan*\\32 + 1px)}to{--v:calc(infinity + 2e - foo)}}",
        ),
        (
            "@theme static { --animate-empty: empty 1s; @keyframes empty {} }",
            (
                "@layer theme, base, components, utilities;\n"
                "@layer theme {\n"
                "  :root, :host {\n"
                "    --animate-empty: empty 1s;\n"
                "  }\n"
                "}\n"
                "@keyframes empty {\n"
                "}\n"
            ),
            prefix + "@layer theme{:root,:host{--animate-empty:empty 1s}}@keyframes empty{}",
        ),
    )
    for css_in, expected_exp, expected_min in cases:
        e1 = pywind.compile(css=css_in, minify=False, preflight=False).css
        e2 = pywind.compile(css=e1, minify=False, preflight=False).css
        m1 = pywind.compile(css=css_in, minify=True, preflight=False).css
        m2 = pywind.compile(css=m1, minify=True, preflight=False).css
        assert e1 == expected_exp, (css_in, e1)
        assert e1 == e2, (css_in, e1, e2)
        assert m1 == expected_min, (css_in, m1)
        assert m1 == m2, (css_in, m1, m2)
        assert _minify_css(m1) == m1, (css_in, m1)

    # Direct KeyframesBlock(rules=(), raw_body=...) normalizes math-fn spacing.
    raw_graph = _bare_graph(
        layer_order=("theme",),
        custom_keyframes=(
            KeyframesBlock(name="rawk", rules=(), raw_body="from { width: calc(1px+2px); }"),
        ),
    )
    raw_exp, _ = emit_css(raw_graph, minify=False)
    raw_min, _ = emit_css(raw_graph, minify=True)
    assert raw_exp == "@layer theme;\n@keyframes rawk {\n  from { width: calc(1px + 2px); }\n}\n"
    assert raw_min == "@layer theme;@keyframes rawk{from{width:calc(1px + 2px)}}"

    # Budget guard on oversized theme @keyframes block before parse_css().
    class _HugeKfTheme(Theme):
        def get_emitted_keyframes(self, used_keyframes: frozenset[str]) -> dict[str, str]:
            return {"big": "@keyframes big { from { width: " + ("1px " * 200) + "; } }"}

    orig_budget = emitter_mod._Budget
    monkeypatch.setattr(emitter_mod, "_Budget", lambda: orig_budget(limit=128))
    with pytest.raises(CompileError, match="maximum size budget"):
        emit_css(
            _bare_graph(
                layer_order=("theme",),
                used_keyframes=frozenset({"big"}),
                theme=_HugeKfTheme(),
            ),
        )
    monkeypatch.setattr(emitter_mod, "_Budget", orig_budget)

    # Fallback normalization if a Theme subclass returns multiple @keyframes in one value.
    class _MultiKfTheme(Theme):
        def get_emitted_keyframes(self, used_keyframes: frozenset[str]) -> dict[str, str]:
            return {
                "pair": (
                    "@keyframes a { from { width: calc(1px+2px); } } "
                    "@keyframes b { to { height: calc(4px-1px); } }"
                )
            }

    multi_graph = _bare_graph(
        layer_order=("theme",),
        used_keyframes=frozenset({"pair"}),
        theme=_MultiKfTheme(),
    )
    multi_exp, _ = emit_css(multi_graph, minify=False)
    multi_min, _ = emit_css(multi_graph, minify=True)
    assert "calc(1px + 2px)" in multi_exp
    assert "calc(4px - 1px)" in multi_exp
    assert multi_min == (
        "@layer theme;@keyframes a{from{width:calc(1px + 2px)}}"
        "@keyframes b{to{height:calc(4px - 1px)}}"
    )
