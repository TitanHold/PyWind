"""Opaque-box E2E tests for ``pywind`` CLI workflows (Feature #23)."""

from __future__ import annotations

import tomllib

import css_inspect
import pytest
from helpers import assert_minified_css, bump_mtime, run_cli

# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["init", "--help"],
        ["build", "--help"],
        ["watch", "--help"],
        ["doctor", "--help"],
    ],
)
def test_cli_help_and_subcommand_help(tmp_path, argv: list[str]) -> None:
    proc = run_cli(argv, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "usage" in (proc.stdout + proc.stderr).lower()


@pytest.mark.tier1
@pytest.mark.parametrize(
    ("dep", "extra_files"),
    [
        ("fastapi>=0.115", {}),
        ("django>=4.2", {"manage.py": "print('django')\n"}),
        ("flask>=3.0", {}),
        ("python-fasthtml>=0.15", {}),
        (None, {}),
    ],
)
def test_cli_init_autodetects_frameworks_and_creates_scaffold(
    make_project,
    dep: str | None,
    extra_files: dict[str, str],
) -> None:
    deps_line = f'dependencies = ["{dep}"]\n' if dep else "dependencies = []\n"
    root = make_project(
        pyproject_toml=f'[project]\nname = "demo"\nversion = "0.1.0"\n{deps_line}',
        files=extra_files,
    )
    proc = run_cli(["init"], cwd=root)
    assert proc.returncode == 0, proc.stderr
    input_css = root / "styles" / "input.css"
    assert input_css.is_file()
    assert '@import "pywind";' in input_css.read_text(encoding="utf-8")
    parsed = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "pywind" in parsed.get("tool", {})


@pytest.mark.tier1
def test_cli_build_with_explicit_flags_and_minify(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    proc = run_cli(
        ["build", "-i", "styles/input.css", "-o", "static/app.css", "--minify"],
        cwd=root,
    )
    assert proc.returncode == 0, proc.stderr
    out_file = root / "static" / "app.css"
    assert out_file.is_file()
    css = out_file.read_text(encoding="utf-8")
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.find_rules(css, selector_exact=".bg-brand", layer="utilities")
    assert_minified_css(css)


@pytest.mark.tier1
def test_cli_build_reads_pyproject_defaults_and_report(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("design_system")
    proc = run_cli(["build", "--report"], cwd=root)
    assert proc.returncode == 0, proc.stderr
    out_file = root / "static" / "dist" / "app.css"
    assert out_file.is_file()
    report = proc.stdout.lower()
    assert "gzip" in report or "bytes" in report or "kb" in report


@pytest.mark.tier1
def test_cli_build_check_passes_when_fresh(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("design_system")
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    out_file = root / "static" / "dist" / "app.css"
    before_bytes = out_file.read_bytes()
    check_proc = run_cli(["build", "--check"], cwd=root)
    assert check_proc.returncode == 0, check_proc.stderr
    assert out_file.read_bytes() == before_bytes


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_cli_init_preserves_existing_pyproject_tables(make_project) -> None:
    root = make_project(
        pyproject_toml=(
            '[project]\nname = "keep-me"\nversion = "1.2.3"\n\n[tool.ruff]\nline-length = 120\n'
        )
    )
    proc = run_cli(["init"], cwd=root)
    assert proc.returncode == 0, proc.stderr
    parsed = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert parsed["project"]["name"] == "keep-me"
    assert parsed["project"]["version"] == "1.2.3"
    assert parsed["tool"]["ruff"]["line-length"] == 120
    assert "pywind" in parsed["tool"]


@pytest.mark.tier2
def test_cli_init_idempotent_when_already_configured(make_project) -> None:
    root = make_project(pyproject_toml='[project]\nname = "idem"\nversion = "0.1.0"\n')
    first = run_cli(["init"], cwd=root)
    assert first.returncode == 0, first.stderr
    input_css = root / "styles" / "input.css"
    custom = '@import "pywind";\n@theme { --color-brand: #123456; }\n'
    input_css.write_text(custom, encoding="utf-8")
    second = run_cli(["init"], cwd=root)
    toml_text = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert toml_text.count("[tool.pywind]") == 1
    assert input_css.read_text(encoding="utf-8") == custom
    assert second.returncode in (0, 1)


@pytest.mark.tier2
def test_cli_build_check_fails_on_stale_without_overwriting(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("design_system")
    assert run_cli(["build"], cwd=root).returncode == 0
    out_file = root / "static" / "dist" / "app.css"
    stale_bytes = out_file.read_bytes()
    tpl = root / "templates" / "index.html"
    tpl.write_text('<div class="bg-pink-500">changed</div>\n', encoding="utf-8")
    bump_mtime(tpl)
    check_proc = run_cli(["build", "--check"], cwd=root)
    assert check_proc.returncode != 0
    assert out_file.read_bytes() == stale_bytes


@pytest.mark.tier2
def test_cli_build_invalid_input_and_traversal_exit_nonzero(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    missing = run_cli(["build", "-i", "styles/missing.css", "-o", "static/out.css"], cwd=root)
    assert missing.returncode != 0
    assert "Traceback" not in missing.stderr

    traversal = run_cli(["build", "-i", "styles/input.css", "-o", "../escape.css"], cwd=root)
    assert traversal.returncode != 0
    assert not (root.parent / "escape.css").exists()


@pytest.mark.tier2
def test_cli_unknown_command_and_invalid_flag_exit_nonzero(tmp_path) -> None:
    bad_cmd = run_cli(["bogus"], cwd=tmp_path)
    assert bad_cmd.returncode == 2
    bad_flag = run_cli(["build", "--nope"], cwd=tmp_path)
    assert bad_flag.returncode == 2
