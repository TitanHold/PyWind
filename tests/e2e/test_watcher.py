"""Opaque-box E2E tests for ``pywind watch`` CLI watcher (Feature #22)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from helpers import bump_mtime, find_pywind_cli, stop_watcher, wait_for_text


def _make_watch_project(make_project) -> Path:
    return make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/app.css"\n'
            'sources = ["templates/**/*.html"]\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
            "templates/index.html": '<div class="flex p-4">initial</div>\n',
        },
    )


def _start_watcher(root: Path, *extra_args: str) -> subprocess.Popen[str]:
    exe = find_pywind_cli()
    return subprocess.Popen(
        [str(exe), "watch", *extra_args],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_text(path: Path, needle: str, *, timeout: float = 8.0) -> str:
    return wait_for_text(path, needle, timeout=timeout)


def _stop_watcher(proc: subprocess.Popen[str]) -> tuple[int, str, str]:
    return stop_watcher(proc)


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.tier1
def test_watch_poll_backend_triggers_initial_and_edit_rebuild(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "poll")
    try:
        _wait_for_text(out, ".flex")
        tpl = root / "templates" / "index.html"
        tpl.write_text('<div class="flex bg-amber-600">edited</div>\n', encoding="utf-8")
        bump_mtime(tpl)
        updated = _wait_for_text(out, ".bg-amber-600")
        assert ".bg-amber-600" in updated
    finally:
        rc, _, stderr = _stop_watcher(proc)
    assert "Traceback" not in stderr
    assert rc in (0, -signal.SIGINT, 130)


@pytest.mark.slow
@pytest.mark.tier1
def test_watch_auto_backend_rebuilds_on_edit(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "auto")
    try:
        _wait_for_text(out, ".flex")
        tpl = root / "templates" / "index.html"
        tpl.write_text('<div class="flex bg-teal-700">auto</div>\n', encoding="utf-8")
        bump_mtime(tpl)
        assert ".bg-teal-700" in _wait_for_text(out, ".bg-teal-700")
    finally:
        _, _, stderr = _stop_watcher(proc)
    assert "Traceback" not in stderr


@pytest.mark.slow
@pytest.mark.tier1
def test_watch_watchfiles_backend_rebuilds_on_edit(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "watchfiles")
    try:
        _wait_for_text(out, ".flex")
        tpl = root / "templates" / "index.html"
        tpl.write_text('<div class="flex bg-sky-700">wf</div>\n', encoding="utf-8")
        bump_mtime(tpl)
        assert ".bg-sky-700" in _wait_for_text(out, ".bg-sky-700")
    finally:
        _, _, stderr = _stop_watcher(proc)
    assert "Traceback" not in stderr


@pytest.mark.slow
@pytest.mark.tier1
def test_watch_rebuilds_on_input_css_change(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    tpl = root / "templates" / "index.html"
    tpl.write_text('<div class="bg-brand">brand</div>\n', encoding="utf-8")
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "poll")
    try:
        _wait_for_text(out, "#0b6680")
        css_in = root / "styles" / "input.css"
        css_in.write_text(
            '@import "pywind";\n@theme { --color-brand: #e11d48; }\n', encoding="utf-8"
        )
        bump_mtime(css_in)
        assert "#e11d48" in _wait_for_text(out, "#e11d48")
    finally:
        _, _, stderr = _stop_watcher(proc)
    assert "Traceback" not in stderr


@pytest.mark.slow
@pytest.mark.tier1
def test_watch_cli_poll_interval_and_graceful_sigint(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    proc = _start_watcher(root, "--poll-interval", "0.1")
    try:
        _wait_for_text(out, ".flex")
    finally:
        rc, _, stderr = _stop_watcher(proc)
    assert "Traceback" not in stderr
    assert rc in (0, -signal.SIGINT, 130)


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.tier2
def test_watch_fallback_when_watchfiles_unavailable(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    # Invoke the installed console_scripts entry point with watchfiles blocked in sys.modules.
    runner = (
        "import importlib.metadata, sys; "
        "sys.modules['watchfiles'] = None; "
        "eps = [e for e in importlib.metadata.entry_points(group='console_scripts') "
        "if e.name == 'pywind']; "
        "assert eps, 'pywind console_script not registered'; "
        "sys.argv = ['pywind', 'watch', '--poll-interval', '0.05', '--backend', 'auto']; "
        "raise SystemExit(eps[0].load()())"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", runner],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_for_text(out, ".flex")
        tpl = root / "templates" / "index.html"
        tpl.write_text('<div class="flex bg-emerald-700">fallback</div>\n', encoding="utf-8")
        bump_mtime(tpl)
        assert ".bg-emerald-700" in _wait_for_text(out, ".bg-emerald-700")
    finally:
        _, _, stderr = _stop_watcher(proc)
    assert "ModuleNotFoundError" not in stderr
    assert "Traceback" not in stderr


@pytest.mark.slow
@pytest.mark.tier2
def test_watch_ignores_output_file_self_write_loop(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "poll")
    try:
        _wait_for_text(out, ".flex")
        initial_mtime = out.stat().st_mtime_ns
        time.sleep(0.4)
        later_mtime = out.stat().st_mtime_ns
        assert later_mtime == initial_mtime
    finally:
        _stop_watcher(proc)


@pytest.mark.slow
@pytest.mark.tier2
def test_watch_recovers_from_transient_css_syntax_error(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    css_in = root / "styles" / "input.css"
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "poll")
    try:
        _wait_for_text(out, ".flex")
        css_in.write_text('@import "pywind"; .broken { color: red;\n', encoding="utf-8")
        bump_mtime(css_in, seconds=2.0)
        time.sleep(0.25)
        assert proc.poll() is None
        css_in.write_text(
            '@import "pywind"; @theme { --color-brand: #0ea5e9; }\n', encoding="utf-8"
        )
        bump_mtime(css_in, seconds=4.0)
        tpl = root / "templates" / "index.html"
        tpl.write_text('<div class="bg-brand">fixed</div>\n', encoding="utf-8")
        bump_mtime(tpl, seconds=4.0)
        assert "#0ea5e9" in _wait_for_text(out, "#0ea5e9")
    finally:
        _stop_watcher(proc)


@pytest.mark.slow
@pytest.mark.tier2
def test_watch_detects_new_and_deleted_template_files(make_project) -> None:
    root = _make_watch_project(make_project)
    out = root / "static" / "app.css"
    proc = _start_watcher(root, "--poll-interval", "0.05", "--backend", "poll")
    try:
        _wait_for_text(out, ".flex")
        extra = root / "templates" / "new.html"
        extra.write_text('<div class="rounded-4xl">new</div>\n', encoding="utf-8")
        _wait_for_text(out, ".rounded-4xl")
        extra.unlink()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if out.is_file() and ".rounded-4xl" not in out.read_text(encoding="utf-8"):
                break
            time.sleep(0.05)
        assert out.is_file()
        assert ".rounded-4xl" not in out.read_text(encoding="utf-8")
    finally:
        _stop_watcher(proc)


@pytest.mark.slow
@pytest.mark.tier2
def test_watch_handles_missing_input_css_exits_nonzero(make_project) -> None:
    root = make_project(
        pyproject_toml='[tool.pywind]\ninput="styles/nope.css"\noutput="static/app.css"\n',
        files={},
    )
    exe = find_pywind_cli()
    env = os.environ.copy()
    proc = subprocess.run(
        [str(exe), "watch", "--poll-interval", "0.05"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    assert proc.returncode != 0
    assert "Traceback" not in proc.stderr
