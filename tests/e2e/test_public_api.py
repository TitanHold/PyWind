"""Opaque-box E2E tests for public Python API compile/compile_file/compile_project (#19)."""

from __future__ import annotations

import re
from pathlib import Path

import css_inspect
import pytest

# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_compile_defaults_with_classes_only() -> None:
    import pywind

    res = pywind.compile(classes="flex gap-3 p-6 bg-white")
    css = str(res)
    assert css_inspect.parse_layer_order(css)
    for cls in (".flex", ".gap-3", ".p-6", ".bg-white"):
        assert css_inspect.find_rules(css, selector_exact=cls, layer="utilities")
    assert res.unknown_candidates == ()


@pytest.mark.tier1
def test_compile_result_str_equals_css_attr() -> None:
    import pywind

    res = pywind.compile(classes="flex p-4")
    assert str(res) == res.css
    assert isinstance(res.diagnostics, tuple)
    assert isinstance(res.candidates, frozenset)
    assert "flex" in res.candidates


@pytest.mark.tier1
def test_compile_file_reads_input_and_writes_output(tmp_path: Path) -> None:
    import pywind

    in_css = tmp_path / "styles" / "input.css"
    out_css = tmp_path / "nested" / "dist" / "app.css"
    in_css.parent.mkdir(parents=True)
    in_css.write_text('@import "pywind";\n@theme { --color-brand: #0b6680; }\n', encoding="utf-8")
    res = pywind.compile_file(in_css, out_css, classes="flex bg-brand")
    assert out_css.is_file()
    assert out_css.read_text(encoding="utf-8") == res.css
    assert css_inspect.find_rules(res.css, selector_exact=".bg-brand", layer="utilities")


@pytest.mark.tier1
def test_compile_project_reads_pyproject_and_writes_output(make_project) -> None:
    import pywind

    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/dist/app.css"\n'
            'sources = ["templates/**/*.html", "src/**/*.py"]\n'
            "minify = true\n"
        ),
        files={
            "styles/input.css": '@import "pywind";\n',
            "templates/index.html": '<div class="flex p-4 bg-white">hi</div>',
            "src/ui.py": 'from pywind import tw\nBTN = tw("rounded-lg bg-teal-700 text-white")\n',
        },
    )
    res = pywind.compile_project(root=root)
    out_path = root / "static" / "dist" / "app.css"
    assert out_path.is_file()
    assert out_path.read_text(encoding="utf-8") == res.css
    assert css_inspect.find_rules(res.css, selector_exact=".rounded-lg", layer="utilities")


@pytest.mark.tier1
@pytest.mark.parametrize(
    "preset",
    [
        "flex flex-col gap-3 p-6 bg-white dark:bg-slate-900 border rounded-xl shadow-md max-w-sm",
        (
            "flex flex-col gap-3 p-5 bg-white border rounded-xl shadow-md "
            "w-full max-w-sm transition hover:scale-105"
        ),
        "flex flex-col gap-2 p-5 bg-teal-700 text-white rounded-xl shadow-lg w-full max-w-sm",
        (
            "flex flex-col gap-3 p-6 bg-slate-900 text-white border border-slate-700 "
            "rounded-2xl shadow-xl w-full max-w-xs"
        ),
    ],
)
def test_all_index_html_hero_and_playground_presets(preset: str) -> None:
    import pywind

    res = pywind.compile(classes=preset, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert res.stats.utilities_emitted >= len(preset.split())
    ok, err = css_inspect.check_brace_balance(css)
    assert ok is True, err
    utility_rules = css_inspect.find_rules(css, layer="utilities")
    for token in preset.split():
        sel = css_inspect.escape_class_selector(token)
        token_re = re.compile(r"(?<!\\)" + re.escape(sel) + r"(?![A-Za-z0-9_-]|\\.)")
        rules = [
            match
            for match in utility_rules
            if token_re.search(css_inspect.normalize_ws(match[1].header))
        ]
        assert rules, f"Missing utility rule for {token!r} (selector {sel!r})"


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_compile_project_write_false_does_not_create_output_file(make_project) -> None:
    import pywind

    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/dist/app.css"\n'
            'sources = ["templates/**/*.html"]\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n',
            "templates/index.html": '<div class="flex">ok</div>',
        },
    )
    res = pywind.compile_project(root=root, write=False)
    assert css_inspect.find_rules(res.css, selector_exact=".flex", layer="utilities")
    assert not (root / "static" / "dist" / "app.css").exists()


@pytest.mark.tier2
def test_compile_classes_accepts_list_tuple_set_and_generator() -> None:
    import pywind

    tokens = ["flex", "p-4", "bg-white", "hover:text-teal-700"]
    baseline = str(pywind.compile(classes=" ".join(tokens), preflight=False))
    assert css_inspect.find_rules(baseline, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(baseline, selector_exact=".p-4", layer="utilities")
    assert css_inspect.find_rules(
        baseline, selector_contains=r"hover\:text-teal-700", layer="utilities"
    )
    assert str(pywind.compile(classes=list(tokens), preflight=False)) == baseline
    assert str(pywind.compile(classes=tuple(reversed(tokens)), preflight=False)) == baseline
    assert str(pywind.compile(classes=set(tokens), preflight=False)) == baseline
    assert str(pywind.compile(classes=(t for t in tokens), preflight=False)) == baseline


@pytest.mark.tier2
def test_compile_tracks_unknown_candidates_without_crashing() -> None:
    import pywind

    res = pywind.compile(classes="flex not-a-real-tw-class-xyz", preflight=False)
    assert "not-a-real-tw-class-xyz" in res.unknown_candidates
    assert css_inspect.find_rules(res.css, selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_compile_css_as_path_reads_file(tmp_path: Path) -> None:
    import pywind

    in_css = tmp_path / "input.css"
    in_css.write_text('@import "pywind";\n@theme { --color-brand: #0b6680; }\n', encoding="utf-8")
    via_compile = pywind.compile(in_css, classes="bg-brand", preflight=False)
    via_file = pywind.compile_file(in_css, classes="bg-brand", preflight=False)
    assert css_inspect.find_rules(str(via_compile), selector_exact=".bg-brand", layer="utilities")
    assert str(via_compile) == str(via_file)


@pytest.mark.tier2
def test_compile_file_missing_input_raises_error(tmp_path: Path) -> None:
    import pywind
    from pywind.errors import PyWindError

    missing = tmp_path / "does_not_exist.css"
    with pytest.raises((PyWindError, FileNotFoundError)):
        pywind.compile_file(missing, classes="flex")
