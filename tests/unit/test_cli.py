"""Unit tests for ``pywind.cli``."""

from __future__ import annotations

import os
import stat
import sys
import tomllib
import types
from pathlib import Path
from typing import Any

import pytest

from pywind import __version__, cli
from pywind.config import PyWindConfig
from pywind.doctor import DoctorIssue, DoctorReport
from pywind.errors import ConfigError


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


@pytest.mark.parametrize("flag", ["-V", "--version"])
def test_cli_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main([flag]) == 0
    assert capsys.readouterr().out.strip() == f"pywind {__version__}"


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
def test_cli_help(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(argv) == 0
    out = capsys.readouterr().out.lower()
    assert "usage" in out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["bogus"],
        ["build", "--nope"],
        ["watch", "--poll-interval", "0"],
        ["watch", "--poll-interval", "-0.5"],
        ["watch", "--poll-interval", "nan"],
        ["watch", "--poll-interval", "inf"],
        ["watch", "--poll-interval", "1e308"],
        ["watch", "--poll-interval", "86401"],
        ["watch", "--poll-interval", "abc"],
        ["watch", "--backend", "nope"],
    ],
)
def test_cli_argparse_errors_exit_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(argv) == 2


@pytest.mark.parametrize(
    ("dep", "extra_files", "expected_src"),
    [
        ("fastapi>=0.115", {}, "src/**/*.py"),
        ("django>=4.2", {"manage.py": "pass\n"}, "*/forms.py"),
        ("flask>=3.0", {}, "templates/**/*.html"),
        ("python-fasthtml>=0.15", {}, "*.py"),
        (None, {}, "templates/**/*.html"),
    ],
)
def test_cli_init_autodetects_frameworks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dep: str | None,
    extra_files: dict[str, str],
    expected_src: str,
) -> None:
    deps = f'dependencies = ["{dep}"]\n' if dep else "dependencies = []\n"
    _write_files(
        tmp_path,
        {
            "pyproject.toml": f'[project]\nname = "demo"\nversion = "0.1.0"\n{deps}',
            **extra_files,
        },
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init"]) == 0
    parsed = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    pywind_cfg = parsed["tool"]["pywind"]
    assert pywind_cfg["input"] == "styles/input.css"
    assert pywind_cfg["output"] == "static/app.css"
    assert pywind_cfg["minify"] is True
    assert expected_src in pywind_cfg["sources"]
    assert (tmp_path / "styles" / "input.css").read_text(encoding="utf-8") == '@import "pywind";\n'


@pytest.mark.parametrize(
    "existing_toml",
    [
        None,
        "   \n",
        '[project]\nname = "a"',
        '[project]\nname = "a"\n',
        '[project]\nname = "a"\n\n[tool.ruff]\nline-length = 100\n\n',
    ],
)
def test_cli_init_creates_or_appends_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    existing_toml: str | None,
) -> None:
    if existing_toml is not None:
        _write_files(tmp_path, {"pyproject.toml": existing_toml})
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init"]) == 0
    parsed = tomllib.loads((tmp_path / "pyproject.toml").read_text(encoding="utf-8"))
    assert "pywind" in parsed["tool"]
    if existing_toml and "ruff" in existing_toml:
        assert parsed["tool"]["ruff"]["line-length"] == 100


def test_cli_init_idempotent_dotted_and_custom_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init"]) == 0
    custom = '@import "pywind";\n@theme { --color-brand: #123456; }\n'
    (tmp_path / "styles" / "input.css").write_text(custom, encoding="utf-8")
    assert cli.main(["init"]) == 0
    assert (tmp_path / "pyproject.toml").read_text(encoding="utf-8").count("[tool.pywind]") == 1
    assert (tmp_path / "styles" / "input.css").read_text(encoding="utf-8") == custom

    # Dotted [tool] key with missing custom input creates only the missing input file.
    dotted_dir = tmp_path / "dotted"
    _write_files(
        dotted_dir,
        {"pyproject.toml": '[tool]\npywind.input = "custom/in.css"\npywind.minify = false\n'},
    )
    monkeypatch.chdir(dotted_dir)
    assert cli.main(["init"]) == 0
    assert (dotted_dir / "custom" / "in.css").is_file()
    assert (dotted_dir / "pyproject.toml").read_text(encoding="utf-8").count("pywind.") == 2


def test_cli_init_error_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad_toml = tmp_path / "bad_toml"
    _write_files(bad_toml, {"pyproject.toml": "[invalid"})
    monkeypatch.chdir(bad_toml)
    assert cli.main(["init"]) == 1
    assert "error:" in capsys.readouterr().err

    bad_tool = tmp_path / "bad_tool"
    _write_files(bad_tool, {"pyproject.toml": 'tool = "oops"\n'})
    monkeypatch.chdir(bad_tool)
    assert cli.main(["init"]) == 1
    assert "error:" in capsys.readouterr().err

    dir_toml = tmp_path / "dir_toml"
    (dir_toml / "pyproject.toml").mkdir(parents=True)
    monkeypatch.chdir(dir_toml)
    assert cli.main(["init"]) == 1

    dir_in = tmp_path / "dir_in"
    (dir_in / "styles" / "input.css").mkdir(parents=True)
    monkeypatch.chdir(dir_in)
    assert cli.main(["init"]) == 1

    dangling_toml = tmp_path / "dangling_toml"
    dangling_toml.mkdir()
    (dangling_toml / "pyproject.toml").symlink_to(dangling_toml / "nope.toml")
    monkeypatch.chdir(dangling_toml)
    assert cli.main(["init"]) == 1

    dangling_in = tmp_path / "dangling_in"
    (dangling_in / "styles").mkdir(parents=True)
    (dangling_in / "styles" / "input.css").symlink_to(dangling_in / "nope.css")
    monkeypatch.chdir(dangling_in)
    assert cli.main(["init"]) == 1


def test_cli_build_lifecycle_defaults_overrides_and_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_files(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
            "templates/index.html": '<div class="flex bg-brand p-4">hi</div>\n',
        },
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init"]) == 0
    build_argv = ["build", "-i", "styles/input.css", "-o", "static/app.css", "--minify", "--report"]
    assert cli.main(build_argv) == 0
    report = capsys.readouterr().out
    assert "Output: static/app.css" in report
    assert "gzip:" in report
    assert "Top utilities:" in report
    assert cli.main(["build", "--check", "--report"]) == 0
    assert (tmp_path / "static" / "app.css").is_file()

    # Override --no-minify and -o without touching old output.
    before = (tmp_path / "static" / "app.css").read_bytes()
    assert cli.main(["build", "-o", "static/dev.css", "--no-minify"]) == 0
    assert (tmp_path / "static" / "app.css").read_bytes() == before
    assert "\n" in (tmp_path / "static" / "dev.css").read_text(encoding="utf-8")

    # Stdout build (no output configured).
    stdout_dir = tmp_path / "stdout_proj"
    _write_files(
        stdout_dir,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    monkeypatch.chdir(stdout_dir)
    capsys.readouterr()
    assert cli.main(["build", "-i", "styles/input.css", "--report"]) == 0
    captured = capsys.readouterr()
    assert ".flex" in captured.out
    assert "Output: <stdout>" in captured.err

    # External sourcemap without output fails cleanly.
    assert cli.main(["build", "-i", "styles/input.css", "--sourcemap"]) == 1
    assert "External sourcemap" in capsys.readouterr().err


def test_cli_smart_default_sources_respects_explicit_css_source_and_source_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_files(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n@source "../included";\n',
            "included/a.html": '<div class="flex">a</div>\n',
            "excluded/b.html": '<div class="bg-rose-700">b</div>\n',
        },
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["build", "-i", "styles/input.css", "-o", "out.css"]) == 0
    css = (tmp_path / "out.css").read_text(encoding="utf-8")
    assert ".flex" in css
    assert ".bg-rose-700" not in css

    # @source inline only still uses default (".",).
    inline_dir = tmp_path / "inline_only"
    _write_files(
        inline_dir,
        {
            "styles/input.css": '@import "pywind";\n@source inline("bg-emerald-700");\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    monkeypatch.chdir(inline_dir)
    assert cli.main(["build", "-i", "styles/input.css", "-o", "out.css"]) == 0
    css2 = (inline_dir / "out.css").read_text(encoding="utf-8")
    assert ".flex" in css2
    assert ".bg-emerald-700" in css2

    # source(none) suppresses default (".",).
    none_dir = tmp_path / "source_none"
    _write_files(
        none_dir,
        {
            "styles/input.css": '@import "pywind" source(none);\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    monkeypatch.chdir(none_dir)
    assert cli.main(["build", "-i", "styles/input.css", "-o", "out.css"]) == 0
    assert ".flex" not in (none_dir / "out.css").read_text(encoding="utf-8")

    # Broken CSS during peek lets compile_project raise CSSParseError cleanly.
    bad_dir = tmp_path / "bad_css"
    _write_files(bad_dir, {"styles/input.css": '@import "pywind"; .x { color: red;'})
    monkeypatch.chdir(bad_dir)
    assert cli.main(["build", "-i", "styles/input.css", "-o", "out.css"]) == 1


def test_cli_build_sourcemaps_and_check_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_files(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    monkeypatch.chdir(tmp_path)

    # --check without output fails.
    assert cli.main(["build", "--check"]) == 1
    assert "--check requires an output path" in capsys.readouterr().err

    # External sourcemap bare (--sourcemap).
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap"]) == 0
    assert (tmp_path / "static" / "app.css.map").is_file()
    assert (
        cli.main(
            ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap", "--check"]
        )
        == 0
    )

    # Missing, stale, and directory external sourcemap under --check.
    map_path = tmp_path / "static" / "app.css.map"
    map_path.unlink()
    assert (
        cli.main(
            ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap", "--check"]
        )
        == 1
    )
    assert "Source map is missing" in capsys.readouterr().err

    map_path.write_text("stale", encoding="utf-8")
    assert (
        cli.main(
            ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap", "--check"]
        )
        == 1
    )
    assert "Source map is stale" in capsys.readouterr().err

    map_path.unlink()
    map_path.mkdir()
    assert (
        cli.main(
            ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap", "--check"]
        )
        == 1
    )
    assert "directory" in capsys.readouterr().err
    map_path.rmdir()

    # Inline, true, false, custom path, and invalid sourcemap values.
    assert (
        cli.main(["build", "-i", "styles/input.css", "-o", "static/in.css", "--sourcemap=inline"])
        == 0
    )
    assert "data:application/json;charset=utf-8;base64," in (
        tmp_path / "static" / "in.css"
    ).read_text("utf-8")
    assert (
        cli.main(["build", "-i", "styles/input.css", "-o", "static/tr.css", "--sourcemap", "true"])
        == 0
    )
    assert (tmp_path / "static" / "tr.css.map").is_file()
    assert (
        cli.main(["build", "-i", "styles/input.css", "-o", "static/fl.css", "--sourcemap", "false"])
        == 0
    )
    assert not (tmp_path / "static" / "fl.css.map").exists()
    assert (
        cli.main(
            ["build", "-i", "styles/input.css", "-o", "static/cu.css", "--sourcemap", "maps/c.map"]
        )
        == 0
    )
    assert (tmp_path / "maps" / "c.map").is_file()
    assert (
        cli.main(
            [
                "build",
                "-i",
                "styles/input.css",
                "-o",
                "static/cu.css",
                "--sourcemap",
                "maps/c.map",
                "--check",
            ]
        )
        == 0
    )
    assert (
        cli.main(["build", "-i", "styles/input.css", "-o", "static/x.css", "--sourcemap", ""]) == 1
    )
    bad_sm = ["build", "-i", "styles/input.css", "-o", "static/x.css", "--sourcemap", "../e.map"]
    assert cli.main(bad_sm) == 1

    # CSS output missing, stale, directory under --check.
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/miss.css", "--check"]) == 1
    assert "Output CSS is missing" in capsys.readouterr().err
    (tmp_path / "static" / "stale.css").write_text("old", encoding="utf-8")
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/stale.css", "--check"]) == 1
    assert "Output CSS is stale" in capsys.readouterr().err
    (tmp_path / "static" / "adir.css").mkdir()
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/adir.css", "--check"]) == 1
    assert "directory" in capsys.readouterr().err


def test_cli_watch_validation_and_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_files(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["watch", "-i", "styles/missing.css", "-o", "static/app.css"]) == 1
    assert "Input CSS file not found" in capsys.readouterr().err
    assert cli.main(["watch", "-i", "styles/input.css"]) == 1
    assert "watch requires an output path" in capsys.readouterr().err
    (tmp_path / "static" / "dir.css").mkdir(parents=True)
    assert cli.main(["watch", "-i", "styles/input.css", "-o", "static/dir.css"]) == 1
    assert "directory" in capsys.readouterr().err

    called: dict[str, Any] = {}
    fake_watcher: Any = types.ModuleType("pywind.watcher")

    def _fake_watch(
        cfg: PyWindConfig,
        *,
        poll_interval: float,
        on_build: Any,
        backend: str,
    ) -> None:
        called["cfg"] = cfg
        called["poll_interval"] = poll_interval
        called["backend"] = backend
        res = types.SimpleNamespace(stats=types.SimpleNamespace(raw_bytes=123, elapsed_ms=1.5))
        on_build(res)

    fake_watcher.watch_project = _fake_watch
    monkeypatch.setitem(sys.modules, "pywind.watcher", fake_watcher)
    assert (
        cli.main(
            [
                "watch",
                "-i",
                "styles/input.css",
                "-o",
                "static/app.css",
                "--poll-interval",
                "0.1",
                "--backend",
                "poll",
            ]
        )
        == 0
    )
    assert called["poll_interval"] == 0.1
    assert called["backend"] == "poll"
    assert "Built static/app.css (123 bytes, 1.5 ms)" in capsys.readouterr().out

    def _raise_kbi(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    fake_watcher.watch_project = _raise_kbi
    assert cli.main(["watch", "-i", "styles/input.css", "-o", "static/app.css"]) == 0


def test_cli_doctor_and_top_level_error_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_files(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">ok</div>\n',
        },
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/app.css"]) == 0
    capsys.readouterr()
    assert cli.main(["doctor", "-i", "styles/input.css", "-o", "static/app.css", "--strict"]) == 0
    out = capsys.readouterr().out.lower()
    assert "valid" in out
    assert "zero dynamic f-string gaps" in out

    # Stubbed doctor error report.
    fake_doctor: Any = types.ModuleType("pywind.doctor")

    def _fake_diagnose(cfg: PyWindConfig, *, strict: bool = False) -> DoctorReport:
        assert strict is True
        return DoctorReport(
            issues=(
                DoctorIssue(
                    severity="warning",
                    code="stale-css",
                    message="Output CSS is stale.",
                    path=cfg.root / "static" / "app.css",
                ),
            ),
            classes_checked=1,
            stale_css=True,
            exit_code=1,
        )

    fake_doctor.diagnose_project = _fake_diagnose

    def _fake_format(rep: DoctorReport, root: Path | None = None) -> str:
        return f"STUB:{rep.warning_count}:{root is not None}"

    fake_doctor.format_report = _fake_format
    monkeypatch.setitem(sys.modules, "pywind.doctor", fake_doctor)
    assert cli.main(["doctor", "-i", "styles/input.css", "-o", "static/app.css", "--strict"]) == 1
    assert "STUB:1:True" in capsys.readouterr().out

    # KeyboardInterrupt and ConfigError in main().
    def _raise_kbi() -> int:
        raise KeyboardInterrupt

    def _raise_cfg() -> int:
        raise ConfigError("bad config")

    monkeypatch.setattr(cli, "_cmd_init", _raise_kbi)
    assert cli.main(["init"]) == 130
    monkeypatch.setattr(cli, "_cmd_init", _raise_cfg)
    assert cli.main(["init"]) == 1
    assert "error: bad config" in capsys.readouterr().err


def test_atomic_write_preserves_mode_and_cleans_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "file.txt"
    target.write_text("old", encoding="utf-8")
    os.chmod(target, 0o640)
    cli._atomic_write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640

    symlink_target = tmp_path / "sym.txt"
    symlink_target.symlink_to(target)
    cli._atomic_write_text(symlink_target, "replaced-link")
    assert symlink_target.read_text(encoding="utf-8") == "replaced-link"

    def _fail_replace(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(OSError, match="disk full"):
        cli._atomic_write_text(target, "fail")
    leftover = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftover == []

    assert cli._display_path(Path("/outside/x.css"), tmp_path) == "/outside/x.css"
    assert cli._has_explicit_css_sources(None) is False
    assert cli._has_explicit_css_sources(tmp_path / "nope.css") is False
    assert (
        cli._expected_external_map_path(
            PyWindConfig(root=tmp_path, output=None, sourcemap=True), has_source_map=True
        )
        is None
    )


def test_cli_c1_explicit_empty_sources_respected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_files(
        tmp_path,
        {
            "pyproject.toml": (
                "[tool.pywind]\n"
                'input = "styles/input.css"\n'
                'output = "static/app.css"\n'
                "sources = []\n"
            ),
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="bg-teal-700">a</div>\n',
            "junk/b.html": '<div class="bg-rose-500">b</div>\n',
        },
    )
    monkeypatch.chdir(tmp_path)
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/app.css"]) == 0
    css = (tmp_path / "static" / "app.css").read_text(encoding="utf-8")
    assert ".bg-teal-700" not in css
    assert ".bg-rose-500" not in css


def test_cli_c2_init_dangling_symlink_guards_with_existing_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Existing [tool.pywind] omitting input with dangling styles/input.css symlink.
    proj_omit = tmp_path / "omit"
    _write_files(proj_omit, {"pyproject.toml": '[tool.pywind]\noutput = "static/app.css"\n'})
    (proj_omit / "styles").mkdir(parents=True)
    (proj_omit / "styles" / "input.css").symlink_to(proj_omit / "styles" / "missing.css")
    monkeypatch.chdir(proj_omit)
    assert cli.main(["init"]) == 1
    assert not (proj_omit / "styles" / "missing.css").exists()

    # Existing [tool.pywind] with custom input that is a dangling symlink.
    proj_custom = tmp_path / "custom"
    _write_files(
        proj_custom,
        {"pyproject.toml": '[tool.pywind]\ninput = "custom/app.css"\noutput = "static/app.css"\n'},
    )
    (proj_custom / "custom").mkdir(parents=True)
    (proj_custom / "custom" / "app.css").symlink_to(proj_custom / "custom" / "real.css")
    monkeypatch.chdir(proj_custom)
    assert cli.main(["init"]) == 1
    assert not (proj_custom / "custom" / "real.css").exists()


def test_cli_c4_crlf_preserved_watch_dir_error_and_trailing_slash_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # CRLF preservation in init.
    crlf_dir = tmp_path / "crlf"
    crlf_dir.mkdir()
    (crlf_dir / "pyproject.toml").write_bytes(
        b'[project]\r\nname = "demo"\r\nversion = "0.1.0"\r\n'
    )
    monkeypatch.chdir(crlf_dir)
    assert cli.main(["init"]) == 0
    raw_bytes = (crlf_dir / "pyproject.toml").read_bytes()
    assert b"\r\n" in raw_bytes
    assert b"\n" not in raw_bytes.replace(b"\r\n", b"")
    tomllib.loads(raw_bytes.decode("utf-8"))

    # Watch directory input error wording.
    dir_proj = tmp_path / "watchdir"
    _write_files(dir_proj, {"styles/input.css": '@import "pywind";\n'})
    monkeypatch.chdir(dir_proj)
    capsys.readouterr()
    assert cli.main(["watch", "-i", "styles", "-o", "static/app.css"]) == 1
    assert "Input CSS path is a directory: styles" in capsys.readouterr().err

    # Trailing slash on -o rejected.
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static/trailing/"]) == 1
    assert "path separator" in capsys.readouterr().err
    assert cli.main(["build", "-i", "styles/input.css", "-o", "static\\trailing\\"]) == 1
    assert "path separator" in capsys.readouterr().err
    assert not (dir_proj / "static" / "trailing").exists()


def test_cli_c5_init_external_escape_and_dangling_parent_dir_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Out-of-root input is rejected as path escape without probing external symlink.
    ext_proj = tmp_path / "ext_proj"
    _write_files(ext_proj, {"pyproject.toml": '[tool.pywind]\ninput = "../nonexist_sym.css"\n'})
    monkeypatch.chdir(ext_proj)
    capsys.readouterr()
    assert cli.main(["init"]) == 1
    err_ext = capsys.readouterr().err
    assert "escapes project root" in err_ext

    # Absolute out-of-root input is also rejected as path escape without probing.
    abs_proj = tmp_path / "abs_proj"
    outside_target = tmp_path / "outside_nonexist.css"
    _write_files(abs_proj, {"pyproject.toml": f'[tool.pywind]\ninput = "{outside_target}"\n'})
    monkeypatch.chdir(abs_proj)
    capsys.readouterr()
    assert cli.main(["init"]) == 1
    assert "escapes project root" in capsys.readouterr().err

    # In-root dangling parent directory symlink is rejected without creating target dir.
    par_proj = tmp_path / "par_proj"
    _write_files(par_proj, {"pyproject.toml": '[tool.pywind]\ninput = "sub/app.css"\n'})
    (par_proj / "sub").symlink_to(par_proj / "missing_dir")
    monkeypatch.chdir(par_proj)
    capsys.readouterr()
    assert cli.main(["init"]) == 1
    assert "symlink is broken" in capsys.readouterr().err
    assert not (par_proj / "missing_dir").exists()

    # In-root symlink to real directory followed by .. and non-existent target succeeds cleanly.
    ok_proj = tmp_path / "ok_proj"
    _write_files(ok_proj, {"pyproject.toml": '[tool.pywind]\ninput = "alias/../styles/app.css"\n'})
    (ok_proj / "real_dir").mkdir()
    (ok_proj / "alias").symlink_to(ok_proj / "real_dir")
    monkeypatch.chdir(ok_proj)
    assert cli.main(["init"]) == 0
    assert (ok_proj / "styles" / "app.css").is_file()


def test_cli_c6_dir_like_paths_and_build_dir_input_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "c6"
    _write_files(proj, {"styles/input.css": '@import "pywind";\n'})
    monkeypatch.chdir(proj)

    # Reject trailing /. and \. on -o and trailing / and /. on --sourcemap.
    for bad_out in ("static/trailing/.", "static\\trailing\\.", ".", ".."):
        capsys.readouterr()
        assert cli.main(["build", "-i", "styles/input.css", "-o", bad_out]) == 1
        assert "path separator" in capsys.readouterr().err

    for bad_map in ("maps/dir/", "maps/dir/.", "maps\\dir\\"):
        capsys.readouterr()
        assert (
            cli.main(
                ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap", bad_map]
            )
            == 1
        )
        assert "path separator" in capsys.readouterr().err

    # Reject trailing / and /. on TOML output when -o is omitted.
    _write_files(
        proj,
        {
            "pyproject.toml": (
                '[tool.pywind]\ninput = "styles/input.css"\noutput = "static/toml_trailing/"\n'
            )
        },
    )
    capsys.readouterr()
    assert cli.main(["build"]) == 1
    assert "path separator" in capsys.readouterr().err

    # build -i styles prints consistent directory error wording.
    capsys.readouterr()
    assert cli.main(["build", "-i", "styles", "-o", "static/app.css"]) == 1
    assert "Input CSS path is a directory: styles" in capsys.readouterr().err


def test_cli_c4_1_parent_dot_dot_and_toml_sourcemap_dir_like_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "c4_1"
    _write_files(proj, {"styles/input.css": '@import "pywind";\n'})
    monkeypatch.chdir(proj)

    for bad_out in ("static/trailing/..", "static\\trailing\\.."):
        capsys.readouterr()
        assert cli.main(["build", "-i", "styles/input.css", "-o", bad_out]) == 1
        assert "path separator" in capsys.readouterr().err
    assert not (proj / "static").exists()

    for bad_map in ("maps/dir/..", "maps\\dir\\.."):
        capsys.readouterr()
        assert (
            cli.main(
                ["build", "-i", "styles/input.css", "-o", "static/app.css", "--sourcemap", bad_map]
            )
            == 1
        )
        assert "path separator" in capsys.readouterr().err
    assert not (proj / "maps").exists()

    for bad_toml_out in ("static/toml_trailing/..",):
        _write_files(
            proj,
            {
                "pyproject.toml": (
                    f'[tool.pywind]\ninput = "styles/input.css"\noutput = "{bad_toml_out}"\n'
                )
            },
        )
        capsys.readouterr()
        assert cli.main(["build"]) == 1
        assert "path separator" in capsys.readouterr().err
        assert not (proj / "static").exists()

    for bad_toml_sm in ("maps/toml_dir/", "maps/toml_dir/.", "maps/toml_dir/.."):
        _write_files(
            proj,
            {
                "pyproject.toml": (
                    '[tool.pywind]\ninput = "styles/input.css"\n'
                    'output = "static/app.css"\n'
                    f'sourcemap = "{bad_toml_sm}"\n'
                )
            },
        )
        capsys.readouterr()
        assert cli.main(["build"]) == 1
        assert "path separator" in capsys.readouterr().err
        assert not (proj / "maps").exists()

    # CLI --sourcemap override bypasses invalid TOML sourcemap cleanly.
    capsys.readouterr()
    assert cli.main(["build", "--sourcemap", "maps/app.css.map"]) == 0
    assert (proj / "maps" / "app.css.map").is_file()

    # Legitimate filenames still pass cleanly.
    for good_out in ("app.css", ".app.css", "static/.app.css", "static/foo..bar.css"):
        assert (
            cli.main(
                [
                    "build",
                    "-i",
                    "styles/input.css",
                    "-o",
                    good_out,
                    "--sourcemap",
                    "maps/app.css.map",
                ]
            )
            == 0
        )


def test_cli_c4_2_init_not_a_directory_parent_wording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proj = tmp_path / "c4_2"
    _write_files(
        proj,
        {
            "pyproject.toml": '[tool.pywind]\ninput = "styles/sub/app.css"\n',
            "styles": "not a directory\n",
        },
    )
    monkeypatch.chdir(proj)
    capsys.readouterr()
    assert cli.main(["init"]) == 1
    err = capsys.readouterr().err
    assert "Input CSS path parent is not a directory:" in err
    assert "symlink is broken" not in err


def test_cli_watch_fifo_and_symlink_input_classification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo is unavailable on this platform.")
    proj = tmp_path / "watch_fifo"
    _write_files(proj, {"styles/real.css": '@import "pywind";\n'})
    fifo_css = proj / "styles/fifo.css"
    os.mkfifo(fifo_css)
    sym_css = proj / "styles/sym.css"
    sym_css.symlink_to(proj / "styles/real.css")
    monkeypatch.chdir(proj)

    capsys.readouterr()
    assert cli.main(["watch", "-i", "styles/fifo.css", "-o", "out.css"]) == 1
    err = capsys.readouterr().err
    assert "Input CSS path is not a regular file: styles/fifo.css" in err
    assert "not found" not in err

    # Benign in-root symlink to a regular file passes input validation and invokes watch_project.
    called_cfg: list[PyWindConfig] = []

    def _fake_watch(cfg: PyWindConfig, **_kw: Any) -> None:
        called_cfg.append(cfg)

    fake_mod = types.SimpleNamespace(watch_project=_fake_watch)
    monkeypatch.setitem(sys.modules, "pywind.watcher", fake_mod)
    capsys.readouterr()
    assert cli.main(["watch", "-i", "styles/sym.css", "-o", "out.css"]) == 0
    assert len(called_cfg) == 1
