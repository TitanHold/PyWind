"""Opaque-box E2E tests for Source Map v3 emission (Feature #17)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import css_inspect
import pytest
from helpers import run_cli

_VLQ_CHARSET_RE = re.compile(r"^[A-Za-z0-9+/=;,]*$")


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_inline_sourcemap_data_uri() -> None:
    import pywind

    res = pywind.compile(classes="flex p-4", sourcemap="inline", preflight=False)
    url = css_inspect.extract_sourcemap_url(res.css)
    assert url is not None
    assert url.startswith("data:application/json;")
    smap = css_inspect.decode_inline_sourcemap(res.css)
    ok, errors = css_inspect.validate_sourcemap_v3(smap, require_nonempty_mappings=True)
    assert ok is True, errors


@pytest.mark.tier1
def test_external_sourcemap_via_compile_file(tmp_path: Path) -> None:
    import pywind

    in_css = tmp_path / "styles" / "input.css"
    out_css = tmp_path / "dist" / "app.css"
    in_css.parent.mkdir(parents=True)
    in_css.write_text('@import "pywind";\n.btn { color: red; }\n', encoding="utf-8")
    res = pywind.compile_file(in_css, out_css, classes="flex p-4", sourcemap=True)
    map_path = out_css.with_name(f"{out_css.name}.map")
    assert map_path.is_file()
    url = css_inspect.extract_sourcemap_url(out_css.read_text(encoding="utf-8"))
    assert url == map_path.name
    assert res.source_map is not None
    ok, errors = css_inspect.validate_sourcemap_v3(
        map_path.read_text(encoding="utf-8"), require_nonempty_mappings=True
    )
    assert ok is True, errors


@pytest.mark.tier1
def test_explicit_sourcemap_path(tmp_path: Path) -> None:
    import pywind

    in_css = tmp_path / "input.css"
    out_css = tmp_path / "out.css"
    custom_map = tmp_path / "maps" / "custom.css.map"
    in_css.write_text('@import "pywind";\n', encoding="utf-8")
    pywind.compile_file(in_css, out_css, classes="flex", sourcemap=custom_map)
    assert custom_map.is_file()
    url = css_inspect.extract_sourcemap_url(out_css.read_text(encoding="utf-8"))
    assert url is not None
    assert "custom.css.map" in url
    ok, errors = css_inspect.validate_sourcemap_v3(custom_map.read_text(encoding="utf-8"))
    assert ok is True, errors


@pytest.mark.tier1
def test_sourcemap_via_cli_build(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    proc = run_cli(
        ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap"],
        cwd=root,
    )
    assert proc.returncode == 0, proc.stderr
    out_css = (root / "static" / "app.css").read_text(encoding="utf-8")
    url = css_inspect.extract_sourcemap_url(out_css)
    assert url is not None
    if url.startswith("data:"):
        smap = css_inspect.decode_inline_sourcemap(out_css)
    else:
        map_file = (root / "static" / url).resolve()
        assert map_file.is_file()
        smap = json.loads(map_file.read_text(encoding="utf-8"))
    ok, errors = css_inspect.validate_sourcemap_v3(smap, require_nonempty_mappings=True)
    assert ok is True, errors


@pytest.mark.tier1
def test_sourcemap_vlq_mappings_are_valid_charset() -> None:
    import pywind

    res = pywind.compile(classes="flex grid p-4 bg-teal-700", sourcemap="inline", preflight=False)
    smap = css_inspect.decode_inline_sourcemap(res.css)
    assert smap["mappings"]
    assert _VLQ_CHARSET_RE.match(smap["mappings"])


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_sourcemap_false_emits_no_comment_or_map() -> None:
    import pywind

    res = pywind.compile(classes="flex p-4", sourcemap=False)
    assert res.source_map is None
    assert "sourceMappingURL" not in res.css
    assert css_inspect.find_rules(res.css, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(res.css, selector_exact=".p-4", layer="utilities")


@pytest.mark.tier2
def test_sourcemap_with_minify_true() -> None:
    import pywind

    res = pywind.compile(classes="flex p-4 bg-white", minify=True, sourcemap="inline")
    assert css_inspect.check_brace_balance(res.css) == (True, None)
    smap = css_inspect.decode_inline_sourcemap(res.css)
    ok, errors = css_inspect.validate_sourcemap_v3(smap, require_nonempty_mappings=True)
    assert ok is True, errors


@pytest.mark.tier2
def test_sourcemap_sources_content_matches_input_css(tmp_path: Path) -> None:
    import pywind

    source_css = '@import "pywind";\n@theme { --color-brand: #0b6680; }\n.x { color: black; }\n'
    in_css = tmp_path / "styles" / "input.css"
    out_css = tmp_path / "dist" / "app.css"
    in_css.parent.mkdir(parents=True)
    in_css.write_text(source_css, encoding="utf-8")
    pywind.compile_file(in_css, out_css, classes="bg-brand", sourcemap=True)
    map_path = out_css.with_name(f"{out_css.name}.map")
    smap = json.loads(map_path.read_text(encoding="utf-8"))
    assert "sourcesContent" in smap
    assert any("--color-brand: #0b6680" in (item or "") for item in smap["sourcesContent"])


@pytest.mark.tier2
def test_sourcemap_path_traversal_rejected(make_project) -> None:
    import pywind
    from pywind.errors import ConfigError

    root = make_project(
        pyproject_toml='[tool.pywind]\ninput="styles/input.css"\nsourcemap="../evil.map"\n'
    )
    with pytest.raises(ConfigError, match=r"escape|traversal|outside|sourcemap|invalid"):
        pywind.load_config(root)


@pytest.mark.tier2
def test_sourcemap_deterministic_across_runs() -> None:
    import pywind

    css_input = '@import "pywind";\n.box { padding: 4px; }\n'
    first = pywind.compile(css=css_input, classes="flex p-4", sourcemap="inline", preflight=False)
    second = pywind.compile(css=css_input, classes="flex p-4", sourcemap="inline", preflight=False)
    assert first.source_map is not None
    assert css_inspect.find_rules(first.css, selector_exact=".flex", layer="utilities")
    smap = css_inspect.decode_inline_sourcemap(first.css)
    ok, errors = css_inspect.validate_sourcemap_v3(smap, require_nonempty_mappings=True)
    assert ok is True, errors
    assert first.css == second.css
    assert first.source_map == second.source_map
