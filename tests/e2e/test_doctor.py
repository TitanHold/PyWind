"""Opaque-box E2E tests for ``pywind doctor`` CLI auditing (Feature #21)."""

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import bump_mtime, run_cli


def _make_doctor_project(
    make_project, files: dict[str, str | bytes], *, root: Path | None = None
) -> Path:
    pyproject = (
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html", "src/**/*.py"]\n'
    )
    all_files: dict[str, str | bytes] = {"styles/input.css": '@import "pywind";\n', **files}
    return make_project(root=root, pyproject_toml=pyproject, files=all_files)


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_doctor_clean_project_exits_zero(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    (root / "pyproject.toml").write_text(
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html", "src/**/*.py"]\n',
        encoding="utf-8",
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    doc_proc = run_cli(["doctor"], cwd=root)
    out = (doc_proc.stdout + doc_proc.stderr).lower()
    assert doc_proc.returncode == 0, out
    assert "valid" in out or "0 " in out or "clean" in out or "no issues" in out


@pytest.mark.tier1
def test_doctor_detects_typos_with_suggestion(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {"templates/a.html": '<div class="flx bg-tael-700">oops</div>\n'},
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = (proc.stdout + proc.stderr).lower()
    assert proc.returncode != 0
    assert "flx" in out
    assert "flex" in out
    assert "bg-teal-700" in out


@pytest.mark.tier1
@pytest.mark.parametrize(
    "legacy_cls",
    [
        "bg-opacity-50",
        "text-opacity-75",
        "border-opacity-50",
        "!hover:p-4",
    ],
)
def test_doctor_detects_removed_v3_utilities(make_project, legacy_cls: str) -> None:
    root = _make_doctor_project(
        make_project,
        {"templates/a.html": f'<div class="{legacy_cls} flex">old</div>\n'},
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0
    assert legacy_cls in out


@pytest.mark.tier1
def test_doctor_detects_same_element_conflicts_not_variant_scoped(
    make_project, tmp_path: Path
) -> None:
    bad_root = _make_doctor_project(
        make_project,
        {"templates/bad.html": '<div class="p-2 p-6 flex grid">conflict</div>\n'},
        root=tmp_path / "bad",
    )
    bad_build = run_cli(["build"], cwd=bad_root)
    assert bad_build.returncode == 0, bad_build.stderr
    bad_proc = run_cli(["doctor", "--strict"], cwd=bad_root)
    assert bad_proc.returncode != 0
    assert "conflict" in (bad_proc.stdout + bad_proc.stderr).lower()

    ok_root = _make_doctor_project(
        make_project,
        {"templates/ok.html": '<div class="p-2 hover:p-6">ok</div>\n'},
        root=tmp_path / "ok",
    )
    ok_build = run_cli(["build"], cwd=ok_root)
    assert ok_build.returncode == 0, ok_build.stderr
    ok_proc = run_cli(["doctor", "--strict"], cwd=ok_root)
    assert ok_proc.returncode == 0, ok_proc.stdout + ok_proc.stderr


@pytest.mark.tier1
def test_doctor_detects_dynamic_fstring_and_stale_css(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {
            "templates/a.html": '<div class="flex p-4">hi</div>\n',
            "src/dyn.py": 'def f(color: str) -> str:\n    return f"bg-{color}-500"\n',
        },
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    tpl = root / "templates" / "a.html"
    tpl.write_text('<div class="flex p-4 bg-teal-700">hi</div>\n', encoding="utf-8")
    bump_mtime(tpl)
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = (proc.stdout + proc.stderr).lower()
    assert proc.returncode != 0
    assert "dynamic" in out or "f-string" in out or "bg-{color}-500" in out
    assert "stale" in out


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_doctor_warns_scale_shifted_v3_utilities(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {
            "templates/a.html": (
                '<div class="shadow-sm rounded-sm blur-sm outline-none ring">x</div>\n'
            )
        },
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = (proc.stdout + proc.stderr).lower()
    assert proc.returncode != 0
    for hint in ("shadow-xs", "rounded-xs", "blur-xs", "outline-hidden", "ring-3"):
        assert hint in out, hint


@pytest.mark.tier2
def test_doctor_warns_deprecated_aliases_still_valid(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {
            "templates/a.html": (
                '<div class="flex-shrink-0 flex-grow-0 overflow-ellipsis '
                'break-words bg-gradient-to-r start-4">x</div>\n'
            )
        },
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = (proc.stdout + proc.stderr).lower()
    assert proc.returncode != 0
    for hint in (
        "shrink-0",
        "grow-0",
        "text-ellipsis",
        "wrap-break-word",
        "bg-linear-to-r",
        "inset-s-4",
    ):
        assert hint in out, hint


@pytest.mark.tier2
def test_doctor_strict_mode_fails_on_warnings(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {
            "templates/a.html": '<div class="flex">x</div>\n',
            "src/d.py": 'def g(c: str) -> str:\n    return f"bg-{c}-600"\n',
        },
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    strict_proc = run_cli(["doctor", "--strict"], cwd=root)
    out = (strict_proc.stdout + strict_proc.stderr).lower()
    assert strict_proc.returncode != 0
    assert any(tok in out for tok in ("dynamic", "f-string", "bg-{c}-600", "warning")), out


@pytest.mark.tier2
def test_doctor_ignores_safelisted_theme_and_custom_utilities(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {
            "styles/input.css": (
                '@import "pywind";\n'
                "@theme { --color-brand: #0b6680; }\n"
                "@utility my-card { padding: 1rem; }\n"
                '@source inline("bg-emerald-700");\n'
            ),
            "templates/a.html": (
                '<div class="bg-brand my-card">ok</div><span class="bg-emerald-700">safe</span>\n'
            ),
        },
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    proc = run_cli(["doctor", "--strict"], cwd=root)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.tier2
def test_doctor_handles_missing_output_css_cleanly(make_project) -> None:
    root = _make_doctor_project(
        make_project,
        {"templates/a.html": '<div class="flex">ok</div>\n'},
    )
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = proc.stdout + proc.stderr
    assert "Traceback" not in out
    assert proc.returncode != 0
    assert "missing" in out.lower() or "stale" in out.lower() or "not found" in out.lower()
