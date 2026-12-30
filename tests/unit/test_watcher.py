"""Unit tests for ``pywind.watcher``."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from pywind import watcher as watcher_mod
from pywind.cache import CandidateCache
from pywind.compiler import CompileResult
from pywind.config import PyWindConfig
from pywind.errors import ConfigError
from pywind.watcher import (
    _build_watch_scope,
    _CompositeStopEvent,
    _has_symlink_component,
    _IgnoredPaths,
    _install_signal_handlers,
    _make_watch_filter,
    _RawSourceSpec,
    _SignalStopFlag,
    _WatchScope,
    watch_project,
)


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _make_cfg(
    tmp_path: Path,
    files: dict[str, str],
    *,
    sources: tuple[str, ...] = ("templates/**/*.html",),
    input_rel: str | None = "styles/input.css",
    output_rel: str | None = "static/app.css",
    sourcemap: bool | str | Path = False,
    cache_dir: str | None = None,
) -> PyWindConfig:
    root = tmp_path / "proj"
    root.mkdir(parents=True, exist_ok=True)
    data = dict(files)
    if input_rel is not None and input_rel not in data:
        data[input_rel] = '@import "pywind";\n@theme { --color-brand: #0b6680; }\n'
    _write_files(root, data)
    sm_val: Any = (
        root / sourcemap if isinstance(sourcemap, str) and sourcemap != "inline" else sourcemap
    )
    return PyWindConfig(
        root=root,
        input=(root / input_rel) if input_rel is not None else None,
        output=(root / output_rel) if output_rel is not None else None,
        sources=sources,
        sourcemap=sm_val,
        cache_dir=(root / cache_dir) if cache_dir is not None else None,
    )


def _wait_until(predicate: Any, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for watcher condition.")


def _run_bg(
    cfg: PyWindConfig,
    *,
    backend: Any = "poll",
    poll_interval: float = 0.03,
) -> tuple[list[CompileResult], threading.Event, threading.Thread, list[BaseException]]:
    builds: list[CompileResult] = []
    errors: list[BaseException] = []
    stop = threading.Event()

    def _target() -> None:
        try:
            watch_project(
                cfg,
                poll_interval=poll_interval,
                on_build=builds.append,
                stop_event=stop,
                backend=backend,
            )
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    return builds, stop, thread, errors


@pytest.mark.parametrize(
    "bad_interval",
    [True, False, 0, -0.1, float("nan"), float("inf"), float("-inf"), "0.1"],
)
def test_invalid_poll_interval_rejected(tmp_path: Path, bad_interval: Any) -> None:
    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    with pytest.raises(ValueError, match="poll_interval"):
        watch_project(cfg, poll_interval=bad_interval)


@pytest.mark.parametrize("bad_backend", ["bad", "", 123, True])
def test_invalid_backend_rejected(tmp_path: Path, bad_backend: Any) -> None:
    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    with pytest.raises(ValueError, match="backend"):
        watch_project(cfg, backend=bad_backend)


def test_config_path_validation_errors(tmp_path: Path) -> None:
    missing_root = PyWindConfig(root=tmp_path / "missing")
    with pytest.raises(ConfigError, match="directory"):
        watch_project(missing_root)

    file_root = tmp_path / "file_root"
    file_root.write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError, match="directory"):
        watch_project(PyWindConfig(root=file_root))

    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    with pytest.raises(FileNotFoundError, match="Input CSS"):
        watch_project(PyWindConfig(root=cfg.root, input=cfg.root / "styles" / "nope.css"))

    with pytest.raises(IsADirectoryError, match="directory"):
        watch_project(PyWindConfig(root=cfg.root, input=cfg.root / "styles"))

    (cfg.root / "static" / "app.css").mkdir(parents=True)
    with pytest.raises(IsADirectoryError, match="Output CSS"):
        watch_project(cfg)

    (cfg.root / "static" / "app.css").rmdir()
    (cfg.root / "static" / "app.css.map").mkdir(parents=True)
    with pytest.raises(IsADirectoryError, match="Source map"):
        watch_project(
            PyWindConfig(
                root=cfg.root,
                input=cfg.input,
                output=cfg.output,
                sourcemap=True,
            )
        )

    with pytest.raises(ConfigError, match="escapes"):
        watch_project(
            PyWindConfig(
                root=cfg.root,
                input=cfg.input,
                output=cfg.root.parent / "escape.css",
            )
        )


def test_watchfiles_optional_import_and_oserror_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    monkeypatch.setitem(sys.modules, "watchfiles", None)

    with pytest.raises(ConfigError, match=r"pywind-css\[watch\]"):
        watch_project(cfg, backend="watchfiles")

    stop = threading.Event()
    builds: list[CompileResult] = []

    def _on_build(res: CompileResult) -> None:
        builds.append(res)
        stop.set()

    watch_project(cfg, backend="auto", stop_event=stop, on_build=_on_build)
    assert len(builds) == 1

    # Simulate OSError (e.g. Linux inotify limit exhausted).
    fake_wf: Any = types.ModuleType("watchfiles")

    class _FakeChange:
        added = 1
        modified = 2
        deleted = 3

    def _raise_oserror(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("inotify watch limit reached")

    fake_wf.Change = _FakeChange
    fake_wf.watch = _raise_oserror
    monkeypatch.setitem(sys.modules, "watchfiles", fake_wf)

    with pytest.raises(ConfigError, match="watchfiles backend failed"):
        watch_project(cfg, backend="watchfiles", poll_interval=0.03)

    builds2, stop2, thread2, errs2 = _run_bg(cfg, backend="auto", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds2) >= 1)
        tpl = cfg.root / "templates" / "a.html"
        tpl.write_text('<div class="bg-amber-600">x</div>\n', encoding="utf-8")
        _wait_until(lambda: any(".bg-amber-600" in b.css for b in builds2))
    finally:
        stop2.set()
        thread2.join(timeout=3.0)
    assert not errs2


def test_preset_stop_and_signal_handlers_and_on_build_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    preset_stop = threading.Event()
    preset_stop.set()
    builds: list[CompileResult] = []
    watch_project(cfg, stop_event=preset_stop, on_build=builds.append, backend="poll")
    assert builds == []

    # Signal handler installs and restores on exception; preserves SIG_IGN.
    old_sigint = signal.getsignal(signal.SIGINT)
    old_sigterm = signal.getsignal(signal.SIGTERM)
    local_stop = _SignalStopFlag()
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:

        def _exercise_handlers() -> None:
            with _install_signal_handlers(local_stop):
                assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
                handler = signal.getsignal(signal.SIGINT)
                assert callable(handler)
                handler(signal.SIGINT, None)
                assert local_stop.is_set()
                raise RuntimeError("boom")

        with pytest.raises(RuntimeError, match="boom"):
            _exercise_handlers()
        assert signal.getsignal(signal.SIGINT) == old_sigint
        assert signal.getsignal(signal.SIGTERM) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, old_sigint)
        signal.signal(signal.SIGTERM, old_sigterm)

    # _CompositeStopEvent wait behavior.
    ext = threading.Event()
    comp = _CompositeStopEvent(threading.Event(), ext)
    assert comp.wait(0.03) is False
    ext.set()
    assert comp.wait(0.5) is True

    # Real SIGINT exits gracefully in subprocess.
    code = (
        "import sys; from pathlib import Path; "
        "from pywind.config import PyWindConfig; "
        "from pywind.watcher import watch_project; "
        f"root = Path({str(cfg.root)!r}); "
        "cfg = PyWindConfig(root=root, input=root/'styles/input.css', "
        "output=root/'static/app.css', sources=('templates/**/*.html',)); "
        "watch_project(cfg, poll_interval=0.05, backend='poll', "
        "on_build=lambda _r: (sys.stdout.write('READY\\n'), sys.stdout.flush()))"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "READY"
        proc.send_signal(signal.SIGINT)
        _out, err = proc.communicate(timeout=5.0)
    except BaseException:
        proc.kill()
        raise
    assert proc.returncode == 0
    assert "Traceback" not in err


def test_poll_modify_create_delete_and_unrelated_file(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {"notes/readme.txt": "ignored"},
        sources=("templates/**/*.html",),
    )
    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds) == 1)
        # Unrelated file change triggers nothing.
        (cfg.root / "notes" / "readme.txt").write_text("changed", encoding="utf-8")
        time.sleep(0.15)
        assert len(builds) == 1
        # Creating templates/ after startup is detected immediately.
        new_tpl = cfg.root / "templates" / "new.html"
        new_tpl.parent.mkdir(parents=True)
        new_tpl.write_text('<div class="rounded-4xl">new</div>\n', encoding="utf-8")
        _wait_until(lambda: any(".rounded-4xl" in b.css for b in builds))
        # Modify.
        new_tpl.write_text('<div class="bg-sky-700">mod</div>\n', encoding="utf-8")
        _wait_until(lambda: any(".bg-sky-700" in b.css for b in builds))
        # Delete.
        new_tpl.unlink()
        _wait_until(lambda: ".bg-sky-700" not in builds[-1].css)
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def test_poll_same_stat_blake2b_collision_guard_and_cache_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(
        tmp_path,
        {
            "templates/a.html": '<div class="bg-red-500">a</div>\n',
            "templates/b.html": '<div class="flex">b</div>\n',
        },
        cache_dir=".pywind_cache",
    )
    tpl_a = cfg.root / "templates" / "a.html"
    real_lstat = os.lstat
    real_st = real_lstat(tpl_a)
    fake_st = os.stat_result(
        (
            real_st.st_mode,
            real_st.st_ino,
            real_st.st_dev,
            real_st.st_nlink,
            real_st.st_uid,
            real_st.st_gid,
            real_st.st_size,
            real_st.st_atime,
            real_st.st_mtime,
            real_st.st_ctime,
        ),
        {
            "st_atime_ns": real_st.st_atime_ns,
            "st_mtime_ns": real_st.st_mtime_ns,
            "st_ctime_ns": real_st.st_ctime_ns,
        },
    )

    def _frozen_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if Path(path) == tpl_a:
            return fake_st
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _frozen_lstat)

    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds) >= 1)
        assert ".bg-red-500" in builds[-1].css
        # Same exact length ("red" -> "sky") with frozen lstat!
        tpl_a.write_text('<div class="bg-sky-500">a</div>\n', encoding="utf-8")
        _wait_until(lambda: any(".bg-sky-500" in b.css for b in builds))
        assert builds[-1].stats.files_cached >= 1
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs
    assert (cfg.root / ".pywind_cache" / "candidates.json").is_file()


def test_self_write_loop_prevention_and_no_default_cache_dir(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {"templates/a.html": '<div class="flex">a</div>\n'},
        sources=("**/*",),
        output_rel="static/app.css",
        sourcemap=True,
        cache_dir=None,
    )
    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds) == 1)
        time.sleep(0.25)
        assert len(builds) == 1
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs
    assert not (cfg.root / ".pywind_cache").exists()
    assert (cfg.root / "static" / "app.css.map").is_file()


def test_input_css_scope_refresh_and_error_recovery(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _make_cfg(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
            "templates/a.html": '<div class="bg-brand">a</div>\n',
            "extra/e.html": '<div class="bg-lime-600">e</div>\n',
        },
        sources=("templates/**/*.html",),
    )
    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds) == 1 and "#0b6680" in builds[0].css)
        css_in = cfg.root / "styles" / "input.css"
        # Broken CSS syntax stays alive.
        css_in.write_text('@import "pywind"; .broken { color: red;\n', encoding="utf-8")
        time.sleep(0.15)
        assert thread.is_alive()
        # Hostile @source outside root stays alive.
        css_in.write_text('@import "pywind";\n@source "../../outside";\n', encoding="utf-8")
        time.sleep(0.15)
        assert thread.is_alive()
        # Fix CSS and add @source "../extra" to dynamically expand scope.
        css_in.write_text(
            '@import "pywind";\n@source "../extra";\n@theme { --color-brand: #0ea5e9; }\n',
            encoding="utf-8",
        )
        _wait_until(lambda: any("#0ea5e9" in b.css and ".bg-lime-600" in b.css for b in builds))
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs
    err_text = capsys.readouterr().err
    assert "pywind watch:" in err_text


def test_startup_css_parse_error_recovers_and_none_input_output(tmp_path: Path) -> None:
    cfg_none = _make_cfg(
        tmp_path / "none",
        {"templates/a.html": '<div class="flex">a</div>\n'},
        input_rel=None,
        output_rel=None,
    )
    stop_n = threading.Event()
    got: list[CompileResult] = []
    watch_project(
        cfg_none,
        backend="poll",
        stop_event=stop_n,
        on_build=lambda r: (got.append(r), stop_n.set()),
    )
    assert len(got) == 1

    cfg_bad = _make_cfg(
        tmp_path / "badstart",
        {
            "styles/input.css": '@import "pywind"; .broken { color: red;\n',
            "templates/a.html": '<div class="bg-brand">a</div>\n',
        },
    )
    builds, stop, thread, errs = _run_bg(cfg_bad, backend="poll", poll_interval=0.03)
    try:
        time.sleep(0.15)
        assert thread.is_alive()
        assert builds == []
        (cfg_bad.root / "styles" / "input.css").write_text(
            '@import "pywind";\n@theme { --color-brand: #123456; }\n',
            encoding="utf-8",
        )
        _wait_until(lambda: any("#123456" in b.css for b in builds))
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def test_watchfiles_real_backend_and_moved_dir(tmp_path: Path) -> None:
    pytest.importorskip("watchfiles")
    cfg = _make_cfg(
        tmp_path,
        {
            "templates/a.html": '<div class="flex">a</div>\n',
            "templates/b.html": '<div class="grid">b</div>\n',
        },
        cache_dir=".pywind_cache",
    )
    staging = tmp_path / "incoming"
    staging.mkdir()
    (staging / "c.html").write_text('<div class="bg-violet-700">c</div>\n', encoding="utf-8")

    builds, stop, thread, errs = _run_bg(cfg, backend="watchfiles", poll_interval=0.05)
    try:
        _wait_until(lambda: len(builds) >= 1)
        (cfg.root / "templates" / "a.html").write_text(
            '<div class="bg-sky-700">a</div>\n', encoding="utf-8"
        )
        (cfg.root / "templates" / "b.html").write_text(
            '<div class="bg-rose-700">b</div>\n', encoding="utf-8"
        )
        _wait_until(lambda: any(".bg-sky-700" in b.css and ".bg-rose-700" in b.css for b in builds))
        # Move a directory containing a matching file into templates/.
        staging.rename(cfg.root / "templates" / "moved")
        _wait_until(lambda: any(".bg-violet-700" in b.css for b in builds))
        # Edit input CSS.
        (cfg.root / "styles" / "input.css").write_text(
            '@import "pywind";\n@theme { --color-brand: #e11d48; }\n',
            encoding="utf-8",
        )
        (cfg.root / "templates" / "a.html").write_text(
            '<div class="bg-brand">a</div>\n', encoding="utf-8"
        )
        _wait_until(lambda: any("#e11d48" in b.css for b in builds))
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def test_watch_filter_security_and_edge_branches(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n@source not "./ignored";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
            "ignored/x.html": '<div class="hidden">x</div>\n',
            "single.html": '<div class="block">s</div>\n',
        },
        sources=("templates/**/*.html", "single.html"),
        output_rel="static/app.css",
        sourcemap="maps/app.map",
        cache_dir=".pywind_cache",
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.html"
    secret.write_text('<div class="bg-red-900">secret</div>\n', encoding="utf-8")
    linkdir = cfg.root / "templates" / "linkdir"
    linkdir.symlink_to(outside)

    ignored = _IgnoredPaths(
        output=cfg.root / "static" / "app.css",
        source_map=cfg.root / "maps" / "app.map",
        cache_dir=cfg.root / ".pywind_cache",
    )
    scope = _build_watch_scope(cfg, cfg.root, cfg.root / "styles" / "input.css")
    state_ref: list[_WatchScope] = [
        _WatchScope(
            specs=scope.specs,
            exclude_patterns=scope.exclude_patterns,
            exclude_prefixes=scope.exclude_prefixes,
            tracked_files=frozenset({"templates/deleted.html"}),
        )
    ]
    wfilter = _make_watch_filter(
        cfg.root,
        cfg.root / "styles" / "input.css",
        ignored,
        state_ref,
        change_added_value=1,
        change_deleted_value=3,
    )

    assert wfilter(2, "") is False
    assert wfilter(2, "bad\x00path") is False
    assert wfilter(1, str(linkdir / "secret.html")) is False
    assert wfilter(2, str(secret)) is False
    assert wfilter(2, str(cfg.root / "static" / "app.css")) is False
    assert wfilter(2, str(cfg.root / "static" / ".app.css.123.tmp")) is False
    assert wfilter(2, str(cfg.root / "maps" / "app.map")) is False
    assert wfilter(2, str(cfg.root / ".pywind_cache" / "candidates.json")) is False
    assert wfilter(2, str(cfg.root / "styles" / "input.css")) is True
    assert wfilter(3, str(cfg.root / "templates" / "deleted.html")) is True
    assert wfilter(2, str(cfg.root / "ignored" / "x.html")) is False
    assert wfilter(2, str(cfg.root / "single.html")) is True
    assert wfilter(2, str(cfg.root / "templates" / "a.html")) is True
    assert wfilter(3, str(cfg.root / "templates" / "gone.html")) is True
    assert wfilter(2, str(cfg.root / "other.txt")) is False
    assert wfilter(1, str(cfg.root / "templates")) is True
    empty_dir = cfg.root / "templates" / "empty"
    empty_dir.mkdir()
    assert wfilter(1, str(empty_dir)) is False

    assert _has_symlink_component(cfg.root, linkdir / "secret.html") is True
    assert _has_symlink_component(cfg.root, outside / "x.html") is True
    assert _has_symlink_component(cfg.root, cfg.root / "templates" / "a.html") is False


def test_compile_source_specs_rejects_oversized_pattern(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {"templates/a.html": '<div class="flex">a</div>\n'},
        sources=("a" * 5000,),
    )
    with pytest.raises(ConfigError, match="maximum length"):
        watch_project(cfg, backend="poll")


def test_direct_file_literal_and_cache_digest_paths(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {"single.html": '<div class="flex">a</div>\n'},
        sources=("single.html",),
        cache_dir=".pywind_cache",
    )
    cache = CandidateCache(cfg.root / ".pywind_cache", root=cfg.root)
    builds: list[CompileResult] = []
    stop = threading.Event()
    watch_project(
        cfg,
        backend="poll",
        stop_event=stop,
        on_build=lambda r: (builds.append(r), stop.set()),
    )
    cache.load()
    assert len(builds) == 1
    assert ".flex" in builds[0].css
    spec = _build_watch_scope(cfg, cfg.root, cfg.input).specs[0]
    assert isinstance(spec, _RawSourceSpec)
    assert spec.is_literal is True


def test_watcher_helper_edge_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pywind import watcher as watcher_mod

    root = tmp_path / "edge"
    root.mkdir()
    big = root / "big.html"
    big.write_bytes(b"a" * 10)
    assert watcher_mod._safe_hash_file(big, watcher_mod._MAX_HASH_BYTES + 1) is None
    assert watcher_mod._safe_hash_file(root / "missing.html", 10) is None
    # Non-regular file (directory) returns None.
    assert watcher_mod._safe_hash_file(root, 10) is None

    # _CompositeStopEvent without external stop delegates directly.
    local_ev = threading.Event()
    comp_local = _CompositeStopEvent(local_ev, None)
    assert comp_local.wait(0.01) is False
    local_ev.set()
    assert comp_local.wait(0.01) is True

    # Non-main thread skips signal installation cleanly.
    ran = threading.Event()

    def _worker() -> None:
        with _install_signal_handlers(_SignalStopFlag()):
            ran.set()

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=2.0)
    assert ran.is_set()

    # Non-string / expanded-too-long patterns raise ConfigError.
    bad_patterns: list[Any] = [123]
    with pytest.raises(ConfigError, match="string"):
        watcher_mod._compile_source_specs(bad_patterns, root)
    huge_brace = "{" + ",".join(["a" * 300] * 15) + "}"
    with pytest.raises(ConfigError, match="maximum length"):
        watcher_mod._compile_source_specs([huge_brace], root)

    # Bounded glob pruning and excluded dir check in _dir_contains_matching_file.
    _write_files(
        root,
        {
            "styles/input.css": '@import "pywind";\n@source not "./ignored";\n',
            "templates/sub/a.html": '<div class="flex">a</div>\n',
            "templates/other.txt": "no",
            "ignored/x.html": '<div class="hidden">x</div>\n',
            "cache/candidates.json": "{}",
            "static/app.css": "",
        },
    )
    outside = tmp_path / "out_edge"
    outside.mkdir()
    (outside / "s.html").write_text('<div class="block">s</div>\n', encoding="utf-8")
    (root / "templates" / "extlink.html").symlink_to(outside / "s.html")
    cfg = PyWindConfig(
        root=root,
        input=root / "styles" / "input.css",
        output=root / "static" / "app.css",
        sources=("templates/*.html",),
        cache_dir=root / "cache",
    )
    scope = _build_watch_scope(cfg, root, cfg.input)
    ignored = _IgnoredPaths(
        output=root / "static" / "app.css",
        source_map=None,
        cache_dir=root / "cache",
    )
    cache = CandidateCache(None, root=root)
    snap = watcher_mod._collect_watch_snapshot(scope, root, cfg.input, ignored, cache)
    assert "templates/sub/a.html" not in snap
    assert (
        watcher_mod._dir_contains_matching_file(root / "templates" / "sub", scope, root, ignored)
        is False
    )
    assert watcher_mod._dir_contains_matching_file(root / "ignored", scope, root, ignored) is False
    assert watcher_mod._dir_contains_matching_file(root / "static", scope, root, ignored) is False
    assert (
        watcher_mod._dir_contains_matching_file(
            root / "templates" / "extlink.html", scope, root, ignored
        )
        is False
    )

    # _run_build propagates OSError on startup but swallows on rebuild.
    def _boom_compile(*_a: Any, **_kw: Any) -> Any:
        raise OSError("transient io")

    monkeypatch.setattr(watcher_mod, "compile_project", _boom_compile)
    with pytest.raises(OSError, match="transient io"):
        watcher_mod._run_build(cfg, root, cache, save_cache=False, on_build=None, is_initial=True)
    assert (
        watcher_mod._run_build(cfg, root, cache, save_cache=False, on_build=None, is_initial=False)
        is False
    )


def test_watcher_additional_branch_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pywind import watcher as watcher_mod

    root = tmp_path / "more"
    _write_files(
        root,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
            "templates/__pycache__/skip.html": '<div class="hidden">s</div>\n',
            "templates/my_cache/candidates.json": "{}",
            "templates/sub/deep/b.html": '<div class="grid">b</div>\n',
            "static/app.css": "",
            "ignored/x.html": '<div class="block">x</div>\n',
        },
    )
    outside = tmp_path / "ext_more"
    outside.mkdir()
    (outside / "s.html").write_text('<div class="block">s</div>\n', encoding="utf-8")
    link = root / "templates" / "ext.html"
    link.symlink_to(outside / "s.html")

    cfg = PyWindConfig(
        root=root,
        input=root / "styles" / "input.css",
        output=root / "static" / "app.css",
        sources=("templates/**/*.html",),
        cache_dir=root / "templates" / "my_cache",
    )
    scope = _build_watch_scope(cfg, root, cfg.input)
    ignored = _IgnoredPaths(
        output=root / "static" / "app.css",
        source_map=None,
        cache_dir=root / "templates" / "my_cache",
    )
    cache = CandidateCache(None, root=root)
    snap = watcher_mod._collect_watch_snapshot(scope, root, cfg.input, ignored, cache)
    assert "templates/a.html" in snap
    assert "templates/__pycache__/skip.html" not in snap
    assert "templates/ext.html" not in snap

    # _stat_sig returns None for missing and non-regular paths.
    assert watcher_mod._stat_sig(root / "nope", None, cache, 0, use_cache_digest=False) is None
    assert watcher_mod._stat_sig(root, None, cache, 0, use_cache_digest=False) is None
    # _has_symlink_component normalizes relative paths against root (not cwd).
    assert _has_symlink_component(root, Path("templates/a.html")) is False
    assert _has_symlink_component(root, Path("templates/ext.html")) is True
    assert _has_symlink_component(root, Path("../outside/s.html")) is True
    # _dir_contains_matching_file skips symlinked/ignored files and finds real match.
    d_with_link = root / "mix"
    d_with_link.mkdir()
    (d_with_link / "ln.html").symlink_to(outside / "s.html")
    assert watcher_mod._dir_contains_matching_file(d_with_link, scope, root, ignored) is False
    # Fake watchfiles loop batch exercises symlink skip, ignored skip, and invalid path skip.
    fake_wf: Any = types.ModuleType("watchfiles")

    class _Change:
        added = 1
        modified = 2
        deleted = 3

    stop = threading.Event()
    local_stop = threading.Event()
    comp = watcher_mod._CompositeStopEvent(local_stop, stop)

    def _fake_watch(*_args: Any, **_kwargs: Any) -> Any:
        yield {
            (2, str(link)),
            (2, str(root / "static" / "app.css")),
            (2, str(outside / "s.html")),
            (2, str(root / "templates" / "a.html")),
            (2, str(root / "styles" / "input.css")),
        }
        stop.set()
        yield {(2, str(root / "templates" / "a.html"))}

    fake_wf.Change = _Change
    fake_wf.watch = _fake_watch
    builds: list[CompileResult] = []
    # Escaping symlink in templates/ fails closed in compile_project; watcher stays alive.
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        root,
        cfg.input,
        "styles/input.css",
        ignored,
        cache,
        scope,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=comp,
        on_build=builds.append,
    )
    assert builds == []
    # Unlink escaping symlink; next batch succeeds while still skipping link event path.
    link.unlink()
    stop.clear()
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        root,
        cfg.input,
        "styles/input.css",
        ignored,
        cache,
        scope,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=comp,
        on_build=builds.append,
    )
    assert len(builds) == 1

    # Also cover invalid/oserror lstat paths in watch_filter.
    wfilter = _make_watch_filter(
        root,
        cfg.input,
        ignored,
        [scope],
        change_added_value=1,
        change_deleted_value=3,
    )
    assert wfilter(1, str(root / "templates" / "no_such_dir")) is False
    real_lstat = os.lstat

    def _perm_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if Path(path) == root / "templates" / "a.html":
            raise PermissionError("nope")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _perm_lstat)
    assert wfilter(2, str(root / "templates" / "a.html")) is False
    assert _has_symlink_component(root, root / "templates" / "a.html") is True


def test_watcher_w1_cache_dir_dot_still_watches_templates(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {"templates/a.html": '<div class="flex">a</div>\n'},
        cache_dir=".",
    )
    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds) == 1)
        (cfg.root / "templates" / "a.html").write_text(
            '<div class="bg-pink-500">b</div>\n', encoding="utf-8"
        )
        _wait_until(lambda: any(".bg-pink-500" in b.css for b in builds))
        time.sleep(0.12)
        # Saving candidates.json at root does not trigger a self-write loop.
        assert len(builds) == 2
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs
    assert (cfg.root / "candidates.json").is_file()


def test_watcher_w2_watchfiles_dir_rename_out_rebuilds(tmp_path: Path) -> None:
    pytest.importorskip("watchfiles")
    cfg = _make_cfg(
        tmp_path,
        {
            "templates/keep.html": '<div class="flex">k</div>\n',
            "templates/drop_dir/item.html": '<div class="bg-indigo-700">d</div>\n',
        },
    )
    outside_dest = tmp_path / "moved_out"
    builds, stop, thread, errs = _run_bg(cfg, backend="watchfiles", poll_interval=0.05)
    try:
        _wait_until(lambda: len(builds) >= 1 and ".bg-indigo-700" in builds[-1].css)
        os.replace(cfg.root / "templates" / "drop_dir", outside_dest)
        _wait_until(lambda: ".bg-indigo-700" not in builds[-1].css)
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def _run_w3_trial(trial_dir: Path, backend: str) -> None:
    cfg = _make_cfg(trial_dir, {"templates/a.html": '<div class="flex">0</div>\n'})
    builds: list[CompileResult] = []
    stop = threading.Event()
    errors: list[BaseException] = []
    edited = False

    def _on_build(res: CompileResult) -> None:
        nonlocal edited
        builds.append(res)
        if not edited:
            edited = True
            (cfg.root / "templates" / "a.html").write_text(
                '<div class="bg-emerald-600">1</div>\n', encoding="utf-8"
            )
        elif ".bg-emerald-600" in res.css:
            stop.set()

    def _runner() -> None:
        try:
            watch_project(
                cfg,
                poll_interval=0.03,
                on_build=_on_build,
                stop_event=stop,
                backend=cast_backend(backend),
            )
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    try:
        _wait_until(lambda: any(".bg-emerald-600" in b.css for b in builds), timeout=4.0)
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errors


@pytest.mark.parametrize("backend", ["poll", "watchfiles"])
def test_watcher_w3_no_missed_edit_on_initial_on_build(tmp_path: Path, backend: str) -> None:
    if backend == "watchfiles":
        pytest.importorskip("watchfiles")
    for trial in range(5):
        _run_w3_trial(tmp_path / f"{backend}_{trial}", backend)


def cast_backend(name: str) -> Any:
    return name


def test_watcher_w4_invalid_utf8_startup_and_live_recovery(tmp_path: Path) -> None:
    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="bg-brand">a</div>\n'})
    css_in = cfg.root / "styles" / "input.css"
    css_in.write_bytes(b"\x80\x81\x82")
    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        time.sleep(0.12)
        assert thread.is_alive()
        assert builds == []
        css_in.write_text(
            '@import "pywind";\n@theme { --color-brand: #0ea5e9; }\n', encoding="utf-8"
        )
        _wait_until(lambda: any("#0ea5e9" in b.css for b in builds))
        # Live invalid UTF-8 edit stays alive and recovers.
        css_in.write_bytes(b"\xff\xfe\x80")
        time.sleep(0.12)
        assert thread.is_alive()
        css_in.write_text(
            '@import "pywind";\n@theme { --color-brand: #22c55e; }\n', encoding="utf-8"
        )
        _wait_until(lambda: any("#22c55e" in b.css for b in builds))
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def test_watcher_w5_w6_import_oserror_and_max_poll_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins

    from pywind import watcher as watcher_mod

    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    assert watcher_mod.MAX_POLL_INTERVAL == 86_400.0
    with pytest.raises(ValueError, match="poll_interval"):
        watch_project(cfg, poll_interval=1e308)
    with pytest.raises(ValueError, match="poll_interval"):
        watch_project(cfg, poll_interval=watcher_mod.MAX_POLL_INTERVAL + 1.0)

    real_import = builtins.__import__

    def _fail_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "watchfiles":
            raise OSError("lib missing")
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "watchfiles", raising=False)
    monkeypatch.setattr(builtins, "__import__", _fail_import)
    assert watcher_mod._resolve_backend("auto") == ("poll", None)
    with pytest.raises(ConfigError, match=r"pywind-css\[watch\]"):
        watcher_mod._resolve_backend("watchfiles")


def test_watcher_w7_source_removal_single_rebuild(tmp_path: Path) -> None:
    cfg = _make_cfg(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n@source "../extra";\n',
            "templates/a.html": '<div class="p-1">a</div>\n',
            "extra/e.html": '<div class="p-2">e</div>\n',
        },
        sources=("templates/**/*.html",),
    )
    builds, stop, thread, errs = _run_bg(cfg, backend="poll", poll_interval=0.03)
    try:
        _wait_until(lambda: len(builds) == 1 and ".p-2" in builds[0].css)
        (cfg.root / "styles" / "input.css").write_text('@import "pywind";\n', encoding="utf-8")
        _wait_until(lambda: len(builds) >= 2 and ".p-2" not in builds[-1].css)
        time.sleep(0.18)
        assert len(builds) == 2
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def test_watcher_w8_w9_skip_dir_prefix_empty_batch_glob_perf_and_internal_symlink_dir(
    tmp_path: Path,
) -> None:
    from pywind import watcher as watcher_mod

    # F4 linear-time unclosed '[' glob compilation.
    t0 = time.monotonic()
    pat = watcher_mod._compile_watch_tail(("[" * 4000,))
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert elapsed_ms < 50.0
    assert pat.matches(("[" * 4000,)) is True

    # W8 skip-dir prefix subtraction for node_modules/pkg/**/*.html.
    nm_root = tmp_path / "nm"
    _write_files(
        nm_root,
        {
            "styles/input.css": '@import "pywind";\n',
            "node_modules/pkg/a.html": '<div class="flex">a</div>\n',
        },
    )
    nm_cfg = PyWindConfig(
        root=nm_root,
        input=nm_root / "styles" / "input.css",
        output=nm_root / "static" / "app.css",
        sources=("node_modules/pkg/**/*.html",),
    )
    nm_scope = _build_watch_scope(nm_cfg, nm_root, nm_cfg.input)
    nm_ignored = _IgnoredPaths(output=nm_cfg.output, source_map=None, cache_dir=None)
    nm_filter = _make_watch_filter(
        nm_root, nm_cfg.input, nm_ignored, [nm_scope], change_added_value=1, change_deleted_value=3
    )
    assert nm_filter(1, str(nm_root / "node_modules")) is True

    # W9 symlinked root alias handling.
    real_root = tmp_path / "real_proj"
    _write_files(
        real_root,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
            "other/real.html": '<div class="bg-cyan-700">r</div>\n',
        },
    )
    alias_root = tmp_path / "alias_proj"
    alias_root.symlink_to(real_root)
    assert _has_symlink_component(real_root, alias_root / "templates" / "a.html") is False

    # W9 internal symlink directory consistency (poll vs watchfiles).
    (real_root / "templates" / "int_dir").symlink_to(real_root / "other")
    outside_dir = tmp_path / "ext_dir"
    outside_dir.mkdir()
    (outside_dir / "secret.html").write_text('<div class="bg-red-900">s</div>\n', encoding="utf-8")
    (real_root / "other" / "ext.html").symlink_to(outside_dir / "secret.html")
    int_cfg = PyWindConfig(
        root=real_root,
        input=real_root / "styles" / "input.css",
        output=real_root / "static" / "app.css",
        sources=("templates/int_dir/**/*.html",),
    )
    int_scope = _build_watch_scope(int_cfg, real_root, int_cfg.input)
    int_ignored = _IgnoredPaths(output=int_cfg.output, source_map=None, cache_dir=None)
    int_filter = _make_watch_filter(
        real_root,
        int_cfg.input,
        int_ignored,
        [int_scope],
        change_added_value=1,
        change_deleted_value=3,
    )
    assert int_filter(2, str(real_root / "templates" / "int_dir" / "real.html")) is True
    assert int_filter(2, str(real_root / "other" / "real.html")) is True
    assert int_filter(2, str(real_root / "templates" / "int_dir" / "ext.html")) is False

    # W8 empty filtered batch skips rebuild in _run_watchfiles_loop.
    fake_wf: Any = types.ModuleType("watchfiles")

    class _Change:
        added = 1
        modified = 2
        deleted = 3

    stop = threading.Event()
    comp = _CompositeStopEvent(threading.Event(), stop)

    def _only_ignored(*_args: Any, **_kwargs: Any) -> Any:
        yield set()
        yield {(2, str(real_root / "static" / "app.css"))}
        stop.set()

    fake_wf.Change = _Change
    fake_wf.watch = _only_ignored
    builds: list[CompileResult] = []
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        int_cfg,
        real_root,
        int_cfg.input,
        "styles/input.css",
        int_ignored,
        CandidateCache(None, root=real_root),
        int_scope,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=comp,
        on_build=builds.append,
    )
    assert builds == []


def test_watcher_w10_initial_changes_refresh_scope_and_tracked_dirs(tmp_path: Path) -> None:
    from pywind import watcher as watcher_mod

    proj = tmp_path / "init_chg"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
            "extra/e.html": '<div class="bg-emerald-500">e</div>\n',
        },
    )
    cfg = PyWindConfig(
        root=proj,
        input=proj / "styles" / "input.css",
        output=proj / "static" / "app.css",
        sources=("templates/**/*.html",),
        sourcemap=Path("maps/custom.map"),
    )
    scope = _build_watch_scope(cfg, proj, cfg.input)
    ignored = _IgnoredPaths(
        output=cfg.output, source_map=proj / "maps" / "custom.map", cache_dir=None
    )

    fake_wf: Any = types.ModuleType("watchfiles")

    class _Change:
        added = 1
        modified = 2
        deleted = 3

    stop = threading.Event()
    comp = _CompositeStopEvent(threading.Event(), stop)
    captured_filter: list[Any] = []
    builds: list[CompileResult] = []

    def _watch_gen(*_args: Any, **kwargs: Any) -> Any:
        captured_filter.append(kwargs["watch_filter"])
        # Simulate input.css adding @source "../extra" and a new subdir during arming.
        (proj / "styles" / "input.css").write_text(
            '@import "pywind";\n@source "../extra";\n', encoding="utf-8"
        )
        (proj / "templates" / "new_sub").mkdir()
        (proj / "templates" / "new_sub" / "x.html").write_text(
            '<div class="bg-pink-500">p</div>\n', encoding="utf-8"
        )
        yield {
            (2, str(proj / "styles" / "input.css")),
            (1, str(proj / "templates" / "new_sub")),
        }
        # After initial build + state refresh, both extra/e.html and new_sub dir delete match.
        assert captured_filter[0](2, str(proj / "extra" / "e.html")) is True
        assert captured_filter[0](3, str(proj / "templates" / "new_sub")) is True
        (proj / "extra" / "e.html").write_text(
            '<div class="bg-purple-600">u</div>\n', encoding="utf-8"
        )
        yield {(2, str(proj / "extra" / "e.html"))}
        stop.set()

    fake_wf.Change = _Change
    fake_wf.watch = _watch_gen
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        proj,
        cfg.input,
        "styles/input.css",
        ignored,
        CandidateCache(None, root=proj),
        scope,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=comp,
        on_build=builds.append,
        run_initial_build=True,
    )
    assert len(builds) == 2
    assert ".bg-emerald-500" in builds[0].css
    assert ".bg-pink-500" in builds[0].css
    assert ".bg-purple-600" in builds[1].css
    assert (proj / "maps" / "custom.map").is_file()


def test_watcher_w11_internal_symlink_dir_rename_out_and_in(tmp_path: Path) -> None:
    from pywind import watcher as watcher_mod

    proj = tmp_path / "int_sym"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "other/sub/real.html": '<div class="bg-indigo-700">r</div>\n',
        },
    )
    (proj / "templates").mkdir()
    (proj / "templates" / "int_dir").symlink_to(proj / "other")
    stage_sub = tmp_path / "stage_sub"
    _write_files(stage_sub, {"nested.html": '<div class="bg-emerald-600">n</div>\n'})
    bad_stage = tmp_path / "bad_stage"
    bad_stage.mkdir()
    ext_secret = tmp_path / "secret.html"
    ext_secret.write_text('<div class="bg-red-900">s</div>\n', encoding="utf-8")
    (bad_stage / "ext.html").symlink_to(ext_secret)

    cfg = PyWindConfig(
        root=proj,
        input=proj / "styles" / "input.css",
        output=proj / "static" / "app.css",
        sources=("templates/int_dir/**/*.html",),
    )
    ignored = _IgnoredPaths(output=cfg.output, source_map=None, cache_dir=None)
    scope = _build_watch_scope(cfg, proj, cfg.input)
    snap = watcher_mod._collect_watch_snapshot(
        scope, proj, cfg.input, ignored, CandidateCache(None, root=proj)
    )
    scope_tracked = watcher_mod._with_tracked(scope, snap)
    wf = _make_watch_filter(
        proj, cfg.input, ignored, [scope_tracked], change_added_value=1, change_deleted_value=3
    )

    # Rename-out: both target path and logical symlink path match Change.deleted.
    assert wf(3, str(proj / "other" / "sub")) is True
    assert wf(3, str(proj / "templates" / "int_dir" / "sub")) is True
    assert wf(2, str(proj / "other" / "sub")) is False

    # Rename-in: real matching dir matches; symlink-only, skip-dir, or excluded-only dir does not.
    os.replace(stage_sub, proj / "other" / "in_sub")
    assert wf(1, str(proj / "templates" / "int_dir" / "in_sub")) is True
    assert wf(1, str(proj / "other" / "in_sub")) is True
    os.replace(bad_stage, proj / "other" / "bad_sub")
    assert wf(1, str(proj / "templates" / "int_dir" / "bad_sub")) is False
    assert wf(1, str(proj / "other" / "bad_sub")) is False
    nm_sub = proj / "other" / "node_modules"
    _write_files(nm_sub, {"skip.html": '<div class="bg-yellow-500">y</div>\n'})
    assert wf(1, str(proj / "templates" / "int_dir" / "node_modules")) is False
    txt_sub = proj / "other" / "txt_only"
    _write_files(txt_sub, {"note.txt": "bg-yellow-500\n"})
    assert wf(1, str(proj / "templates" / "int_dir" / "txt_only")) is False
    # Literal internal symlink directory rename-out & rename-in.
    lit_cfg = PyWindConfig(
        root=proj,
        input=proj / "styles" / "input.css",
        output=proj / "static" / "app.css",
        sources=("templates/int_dir",),
    )
    lit_scope = _build_watch_scope(lit_cfg, proj, lit_cfg.input)
    lit_snap = watcher_mod._collect_watch_snapshot(
        lit_scope, proj, lit_cfg.input, ignored, CandidateCache(None, root=proj)
    )
    lit_wf = _make_watch_filter(
        proj,
        lit_cfg.input,
        ignored,
        [watcher_mod._with_tracked(lit_scope, lit_snap)],
        change_added_value=1,
        change_deleted_value=3,
    )
    assert lit_wf(3, str(proj / "other" / "sub")) is True
    assert lit_wf(1, str(proj / "templates" / "int_dir" / "in_sub")) is True
    # Excluded file inside internal symlink dir is ignored.
    (proj / "styles" / "input.css").write_text(
        '@import "pywind";\n@source not "../templates/int_dir/excl_sub";\n', encoding="utf-8"
    )
    _write_files(proj / "other" / "excl_sub", {"a.html": '<div class="flex">a</div>\n'})
    excl_scope = _build_watch_scope(cfg, proj, cfg.input)
    assert (
        watcher_mod._internal_symlink_dir_contains_match(
            proj / "other" / "excl_sub",
            ("excl_sub",),
            excl_scope.specs[0],
            proj,
            excl_scope,
            ignored,
        )
        is False
    )


def test_watcher_w11_live_watchfiles_internal_symlink_dir_mv_out_and_in(tmp_path: Path) -> None:
    pytest.importorskip("watchfiles")
    proj = tmp_path / "live_int"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "other/sub/real.html": '<div class="bg-indigo-700">r</div>\n',
        },
    )
    (proj / "templates").mkdir()
    (proj / "templates" / "int_dir").symlink_to(proj / "other")
    stage_out = tmp_path / "moved_out_sub"
    stage_in = tmp_path / "stage_in_sub"
    _write_files(stage_in, {"in.html": '<div class="bg-emerald-600">e</div>\n'})

    cfg = PyWindConfig(
        root=proj,
        input=proj / "styles" / "input.css",
        output=proj / "static" / "app.css",
        sources=("templates/int_dir/**/*.html",),
    )
    builds, stop, thread, errs = _run_bg(cfg, backend="watchfiles", poll_interval=0.05)
    try:
        _wait_until(lambda: len(builds) >= 1 and ".bg-indigo-700" in builds[-1].css)
        os.replace(proj / "other" / "sub", stage_out)
        _wait_until(lambda: ".bg-indigo-700" not in builds[-1].css, timeout=4.0)
        os.replace(stage_in, proj / "other" / "new_sub")
        _wait_until(lambda: ".bg-emerald-600" in builds[-1].css, timeout=4.0)
    finally:
        stop.set()
        thread.join(timeout=3.0)
    assert not errs


def test_watcher_w12_w13_w14_close_order_alias_loop_rust_error_and_per_spec_skip_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pywind import watcher as watcher_mod

    # W13: outer root alias wins over internal symlink-to-root loop.
    real_root = tmp_path / "real_root"
    _write_files(
        real_root,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    (real_root / "templates" / "loop_root").symlink_to(real_root)
    alias_root = tmp_path / "alias_root"
    alias_root.symlink_to(real_root)
    assert (
        _has_symlink_component(
            real_root, alias_root / "templates" / "loop_root" / "templates" / "a.html"
        )
        is True
    )
    assert _has_symlink_component(real_root, alias_root / "templates" / "a.html") is False

    # W12: gen.close() completes BEFORE _run_poll_loop() starts on OSError fallback.
    events: list[str] = []

    class _FakeGen:
        def __iter__(self) -> _FakeGen:
            return self

        def __next__(self) -> Any:
            events.append("next_raises")
            raise OSError("inotify exhausted")

        def close(self) -> None:
            events.append("gen_close")

    class _RustErr(RuntimeError):
        pass

    fake_wf: Any = types.ModuleType("watchfiles")
    fake_rust: Any = types.ModuleType("watchfiles._rust_notify")
    fake_rust.WatchfilesRustInternalError = _RustErr
    fake_wf._rust_notify = fake_rust

    class _Change:
        added = 1
        modified = 2
        deleted = 3

    fake_wf.Change = _Change
    fake_wf.watch = lambda *_a, **_kw: _FakeGen()

    def _fake_poll(*_a: Any, **_kw: Any) -> None:
        events.append("poll_started")

    monkeypatch.setattr(watcher_mod, "_run_poll_loop", _fake_poll)
    cfg = PyWindConfig(
        root=real_root,
        input=real_root / "styles" / "input.css",
        output=real_root / "static" / "app.css",
        sources=("templates/**/*.html",),
    )
    scope = _build_watch_scope(cfg, real_root, cfg.input)
    ignored = _IgnoredPaths(output=cfg.output, source_map=None, cache_dir=None)
    comp = _CompositeStopEvent(threading.Event(), threading.Event())
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        real_root,
        cfg.input,
        "styles/input.css",
        ignored,
        CandidateCache(None, root=real_root),
        scope,
        requested_backend="auto",
        poll_interval=0.05,
        save_cache=False,
        stop=comp,
        on_build=None,
        run_initial_build=True,
    )
    assert events == ["next_raises", "gen_close", "poll_started"]

    # W14a: WatchfilesRustInternalError falls back on auto, raises ConfigError on watchfiles.
    events.clear()

    class _RustFailGen:
        def __iter__(self) -> _RustFailGen:
            return self

        def __next__(self) -> Any:
            events.append("rust_raises")
            raise _RustErr("Unable to decode path")

        def close(self) -> None:
            events.append("gen_close")

    fake_wf.watch = lambda *_a, **_kw: _RustFailGen()
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        real_root,
        cfg.input,
        "styles/input.css",
        ignored,
        CandidateCache(None, root=real_root),
        scope,
        requested_backend="auto",
        poll_interval=0.05,
        save_cache=False,
        stop=comp,
        on_build=None,
        run_initial_build=True,
    )
    assert events == ["rust_raises", "gen_close", "poll_started"]
    with pytest.raises(ConfigError, match="watchfiles backend failed"):
        watcher_mod._run_watchfiles_loop(
            fake_wf,
            cfg,
            real_root,
            cfg.input,
            "styles/input.css",
            ignored,
            CandidateCache(None, root=real_root),
            scope,
            requested_backend="watchfiles",
            poll_interval=0.05,
            save_cache=False,
            stop=comp,
            on_build=None,
            run_initial_build=True,
        )

    # W14b: per-spec skip dirs do not bleed across specs.
    nm_proj = tmp_path / "skip_scope"
    _write_files(
        nm_proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "node_modules/pkg/a.html": '<div class="flex">a</div>\n',
            "templates/node_modules/skip.html": '<div class="bg-red-500">s</div>\n',
        },
    )
    nm_cfg = PyWindConfig(
        root=nm_proj,
        input=nm_proj / "styles" / "input.css",
        output=nm_proj / "static" / "app.css",
        sources=("node_modules/pkg/**/*.html", "templates/**/*.html"),
    )
    nm_scope = _build_watch_scope(nm_cfg, nm_proj, nm_cfg.input)
    nm_ignored = _IgnoredPaths(output=nm_cfg.output, source_map=None, cache_dir=None)
    nm_filter = _make_watch_filter(
        nm_proj, nm_cfg.input, nm_ignored, [nm_scope], change_added_value=1, change_deleted_value=3
    )
    assert nm_filter(1, str(nm_proj / "node_modules")) is True
    assert nm_filter(2, str(nm_proj / "node_modules" / "pkg" / "a.html")) is True
    assert nm_filter(1, str(nm_proj / "templates" / "node_modules")) is False
    assert nm_filter(1, str(nm_proj / "templates" / "node_modules" / "skip.html")) is False
    assert (
        watcher_mod._dir_contains_matching_file(
            nm_proj / "templates" / "node_modules", nm_scope, nm_proj, nm_ignored
        )
        is False
    )


def test_watcher_w4_1_auto_fallback_preserves_concurrent_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "w4_1"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="bg-blue-500">init</div>\n',
        },
    )
    real_root = proj.resolve()
    events: list[str] = []
    builds: list[str] = []
    stop_ev = threading.Event()

    class _Change:
        added = 1
        modified = 2
        deleted = 3

    class _MidFailGen:
        def __init__(self) -> None:
            self.calls = 0

        def __iter__(self) -> _MidFailGen:
            return self

        def __next__(self) -> Any:
            self.calls += 1
            if self.calls == 1:
                return set()
            events.append("mid_edit_and_raise")
            (real_root / "templates" / "a.html").write_text(
                '<div class="bg-emerald-600">edit</div>\n', encoding="utf-8"
            )
            raise OSError("watchfiles mid-loop boom")

        def close(self) -> None:
            events.append("gen_close_raises")
            raise OSError("close boom")

    fake_wf = types.SimpleNamespace(
        Change=_Change,
        watch=lambda *_a, **_kw: _MidFailGen(),
    )
    monkeypatch.setattr(watcher_mod, "_resolve_backend", lambda _b: ("watchfiles", fake_wf))

    def _on_build(res: Any) -> None:
        builds.append(res.css)
        if len(builds) >= 2:
            stop_ev.set()

    cfg = PyWindConfig(
        root=real_root,
        input=real_root / "styles" / "input.css",
        output=real_root / "static" / "app.css",
        sources=("templates/**/*.html",),
    )
    watch_project(cfg, poll_interval=0.05, on_build=_on_build, stop_event=stop_ev, backend="auto")
    assert events == ["mid_edit_and_raise", "gen_close_raises"]
    assert len(builds) == 2
    assert ".bg-blue-500" in builds[0]
    assert ".bg-emerald-600" in builds[1]


def test_watcher_w4_1_live_non_utf8_auto_fallback_catches_edit(tmp_path: Path) -> None:
    pytest.importorskip("watchfiles")
    proj = tmp_path / "w4_1_live"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/ok.html": '<div class="bg-blue-500">init</div>\n',
        },
    )
    bad_path = os.fsdecode(os.fsencode(proj / "templates") + b"/\xff.html")
    with open(bad_path, "wb") as fh:
        fh.write(b"ignored")

    first_done = threading.Event()
    second_done = threading.Event()
    stop_ev = threading.Event()
    builds: list[str] = []

    def _on_build(res: Any) -> None:
        builds.append(res.css)
        if len(builds) == 1:
            first_done.set()
        elif len(builds) >= 2:
            second_done.set()
            stop_ev.set()

    cfg = PyWindConfig(
        root=proj,
        input=proj / "styles" / "input.css",
        output=proj / "static" / "app.css",
        sources=("templates/**/*.html",),
    )
    worker = threading.Thread(
        target=watch_project,
        kwargs={
            "config": cfg,
            "poll_interval": 0.05,
            "on_build": _on_build,
            "stop_event": stop_ev,
            "backend": "auto",
        },
        daemon=True,
    )
    worker.start()
    try:
        assert first_done.wait(timeout=5.0)
        (proj / "templates" / "ok.html").write_text(
            '<div class="bg-emerald-600">updated</div>\n', encoding="utf-8"
        )
        assert second_done.wait(timeout=5.0)
    finally:
        stop_ev.set()
        worker.join(timeout=5.0)
    assert len(builds) >= 2
    assert ".bg-emerald-600" in builds[1]


def test_watcher_w4_2_snapshot_checks_resolved_path_excludes(tmp_path: Path) -> None:
    proj = tmp_path / "w4_2"
    _write_files(
        proj,
        {
            "styles/input.css": (
                '@import "pywind";\n'
                '@source not "../templates/int_dir/excl_log";\n'
                '@source not "../other/excl_res";\n'
                '@source not "../other/sub/skip_one.html";\n'
                '@source not "../other/**/*.skip.html";\n'
                '@source not "../other/lit_excl.html";\n'
            ),
            "other/init.html": '<div class="bg-indigo-500">ok</div>\n',
            "other/excl_log/pre.html": '<div class="bg-red-950">no</div>\n',
            "other/excl_res/pre.html": '<div class="bg-red-900">no</div>\n',
            "other/sub/keep.html": '<div class="bg-teal-500">ok</div>\n',
            "other/sub/skip_one.html": '<div class="bg-red-800">no</div>\n',
            "other/sub/a.skip.html": '<div class="bg-red-700">no</div>\n',
            "other/lit_excl.html": '<div class="bg-red-600">no</div>\n',
        },
    )
    real_root = proj.resolve()
    (real_root / "templates").mkdir()
    (real_root / "templates" / "int_dir").symlink_to(real_root / "other")
    (real_root / "templates" / "int_lit.html").symlink_to(real_root / "other" / "lit_excl.html")

    cfg = PyWindConfig(
        root=real_root,
        input=real_root / "styles" / "input.css",
        output=real_root / "static" / "app.css",
        sources=("templates/int_dir/**/*.html", "templates/int_lit.html"),
    )
    scope = _build_watch_scope(cfg, real_root, cfg.input)
    ignored = _IgnoredPaths(output=cfg.output, source_map=None, cache_dir=None)
    snap = watcher_mod._collect_watch_snapshot(
        scope, real_root, cfg.input, ignored, CandidateCache(None, root=real_root)
    )
    assert sorted(snap.keys()) == [
        "styles/input.css",
        "templates/int_dir/init.html",
        "templates/int_dir/sub/keep.html",
    ]
    tracked = watcher_mod._with_tracked(scope, snap)
    assert "templates/int_dir/excl_log" not in tracked.tracked_dirs
    assert "templates/int_dir/excl_res" not in tracked.tracked_dirs

    # Live poll watcher sees zero spurious rebuilds when excluded files change.
    first_done = threading.Event()
    second_done = threading.Event()
    stop_ev = threading.Event()
    builds: list[str] = []

    def _on_build(res: Any) -> None:
        builds.append(res.css)
        if len(builds) == 1:
            first_done.set()
        elif len(builds) >= 2:
            second_done.set()
            stop_ev.set()

    worker = threading.Thread(
        target=watch_project,
        kwargs={
            "config": cfg,
            "poll_interval": 0.05,
            "on_build": _on_build,
            "stop_event": stop_ev,
            "backend": "poll",
        },
        daemon=True,
    )
    worker.start()
    try:
        assert first_done.wait(timeout=5.0)
        (real_root / "other" / "excl_res" / "pre.html").write_text(
            '<div class="bg-red-500">still excluded</div>\n', encoding="utf-8"
        )
        time.sleep(0.2)
        assert len(builds) == 1
        (real_root / "other" / "sub" / "keep.html").write_text(
            '<div class="bg-sky-500">kept</div>\n', encoding="utf-8"
        )
        assert second_done.wait(timeout=5.0)
    finally:
        stop_ev.set()
        worker.join(timeout=5.0)
    assert len(builds) == 2
    assert ".bg-sky-500" in builds[1]
    assert ".bg-red-500" not in builds[1]


def test_watcher_w4_3_rmtree_and_symlink_swap_same_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "w4_3"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/sub/a.html": '<div class="bg-indigo-500">real</div>\n',
            "other/sub/a.html": '<div class="bg-indigo-500">int</div>\n',
            "untracked/secret.html": '<div class="bg-rose-500">secret</div>\n',
        },
    )
    real_root = proj.resolve()
    (real_root / "templates" / "int_dir").symlink_to(real_root / "other")
    cfg = PyWindConfig(
        root=real_root,
        input=real_root / "styles" / "input.css",
        output=real_root / "static" / "app.css",
        sources=("templates/**/*.html", "templates/int_dir/**/*.html"),
    )
    scope = _build_watch_scope(cfg, real_root, cfg.input)
    ignored = _IgnoredPaths(output=cfg.output, source_map=None, cache_dir=None)
    snap = watcher_mod._collect_watch_snapshot(
        scope, real_root, cfg.input, ignored, CandidateCache(None, root=real_root)
    )
    tracked_scope = watcher_mod._with_tracked(scope, snap)

    # Lexical guard edge checks (never follow symlinks or accept unsafe paths).
    assert watcher_mod._match_deleted_tracked_path("", real_root, tracked_scope) is None
    assert (
        watcher_mod._match_deleted_tracked_path("templates/sub", real_root, tracked_scope) is None
    )
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(real_root / "templates" / ".." / "templates" / "sub"), real_root, tracked_scope
        )
        is None
    )
    assert watcher_mod._match_deleted_tracked_path(str(real_root), real_root, tracked_scope) is None
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(real_root / "other" / "sub"), real_root, tracked_scope
        )
        == "templates/int_dir/sub"
    )
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(real_root / "untracked" / "secret.html"), real_root, tracked_scope
        )
        is None
    )

    # Swap normal templates/sub with symlink to untracked/ in the same batch.
    sub_dir = real_root / "templates" / "sub"
    shutil.rmtree(sub_dir)
    sub_dir.symlink_to(real_root / "untracked")

    wf = _make_watch_filter(
        real_root,
        cfg.input,
        ignored,
        [tracked_scope],
        change_added_value=1,
        change_deleted_value=3,
    )
    resolve_calls: list[Path] = []
    real_resolve = watcher_mod.resolve_safe_path

    def _spy_resolve(root: Path, path: Any) -> Path:
        resolve_calls.append(Path(path))
        return real_resolve(root, path)

    monkeypatch.setattr(watcher_mod, "resolve_safe_path", _spy_resolve)
    assert wf(3, str(sub_dir)) is True
    assert resolve_calls == []
    assert wf(1, str(sub_dir)) is False

    # End-to-end _run_watchfiles_loop drops bg-indigo-500 and never leaks bg-rose-500.
    class _Change:
        added = 1
        modified = 2
        deleted = 3

    other_sub = real_root / "other" / "sub"
    builds: list[str] = []

    class _SwapGen:
        def __init__(self) -> None:
            self.step = 0

        def __iter__(self) -> _SwapGen:
            return self

        def __next__(self) -> Any:
            self.step += 1
            if self.step == 1:
                return set()
            if self.step == 2:
                shutil.rmtree(other_sub)
                other_sub.symlink_to(real_root / "untracked")
                return {
                    (1, str(other_sub)),
                    (3, str(other_sub / "a.html")),
                    (3, str(other_sub)),
                }
            raise StopIteration

        def close(self) -> None:
            return None

    fake_wf = types.SimpleNamespace(Change=_Change, watch=lambda *_a, **_kw: _SwapGen())
    # Restore templates/sub so only other/sub tests the internal-symlink swap path cleanly.
    sub_dir.unlink()
    _write_files(real_root, {"other/sub/a.html": '<div class="bg-indigo-500">int</div>\n'})
    scope2 = _build_watch_scope(cfg, real_root, cfg.input)
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        real_root,
        cfg.input,
        "styles/input.css",
        ignored,
        CandidateCache(None, root=real_root),
        scope2,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=_CompositeStopEvent(threading.Event(), threading.Event()),
        on_build=lambda res: builds.append(res.css),
        run_initial_build=True,
    )
    assert len(builds) == 2
    assert ".bg-indigo-500" in builds[0]
    assert ".bg-indigo-500" not in builds[1]
    assert ".bg-rose-500" not in builds[1]


def test_watcher_w5_deleted_path_zero_lstat_and_other_dir_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "w5_swap_other"
    _write_files(
        proj,
        {
            "styles/input.css": '@import "pywind";\n',
            "other/sub/a.html": '<div class="bg-indigo-500">int</div>\n',
            "untracked/secret.html": '<div class="bg-rose-500">secret</div>\n',
        },
    )
    real_root = proj.resolve()
    other_dir = real_root / "other"
    (real_root / "templates").mkdir(parents=True, exist_ok=True)
    (real_root / "templates" / "int_dir").symlink_to(other_dir)
    cfg = PyWindConfig(
        root=real_root,
        input=real_root / "styles" / "input.css",
        output=real_root / "static" / "app.css",
        sources=("templates/int_dir/**/*.html",),
    )
    scope = _build_watch_scope(cfg, real_root, cfg.input)
    ignored = _IgnoredPaths(output=cfg.output, source_map=None, cache_dir=None)
    snap = watcher_mod._collect_watch_snapshot(
        scope, real_root, cfg.input, ignored, CandidateCache(None, root=real_root)
    )
    tracked_scope = watcher_mod._with_tracked(scope, snap)

    lstat_calls: list[Any] = []
    real_lstat = os.lstat

    def _spy_lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        lstat_calls.append(path)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", _spy_lstat)
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(real_root / "templates" / "int_dir" / "sub"), real_root, tracked_scope
        )
        == "templates/int_dir/sub"
    )
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(other_dir / "sub" / "a.html"), real_root, tracked_scope
        )
        == "templates/int_dir/sub/a.html"
    )
    assert (
        watcher_mod._match_deleted_tracked_path(str(other_dir / "sub"), real_root, tracked_scope)
        == "templates/int_dir/sub"
    )

    outside_spec = _RawSourceSpec(
        prefix_path=tmp_path / "outside",
        prefix_segs=("ext",),
        tail=tracked_scope.specs[0].tail,
        pattern=tracked_scope.specs[0].pattern,
        is_literal=False,
    )
    outside_scope = _WatchScope(
        specs=(outside_spec,),
        exclude_patterns=tracked_scope.exclude_patterns,
        exclude_prefixes=tracked_scope.exclude_prefixes,
        tracked_files=tracked_scope.tracked_files,
        tracked_dirs=tracked_scope.tracked_dirs,
    )
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(other_dir / "sub" / "a.html"), real_root, outside_scope
        )
        is None
    )

    assert lstat_calls == []

    # Swap `other` itself with a symlink to `untracked` and confirm zero lstat calls.
    monkeypatch.undo()
    shutil.rmtree(other_dir)
    other_dir.symlink_to(real_root / "untracked")
    monkeypatch.setattr(os, "lstat", _spy_lstat)
    assert (
        watcher_mod._match_deleted_tracked_path(
            str(other_dir / "sub" / "a.html"), real_root, tracked_scope
        )
        == "templates/int_dir/sub/a.html"
    )
    assert (
        watcher_mod._match_deleted_tracked_path(str(other_dir / "sub"), real_root, tracked_scope)
        == "templates/int_dir/sub"
    )
    assert lstat_calls == []
    monkeypatch.undo()

    # Restore `other/sub/a.html` and run live watchfiles loop swapping `other` itself.
    other_dir.unlink()
    _write_files(real_root, {"other/sub/a.html": '<div class="bg-indigo-500">int</div>\n'})
    scope2 = _build_watch_scope(cfg, real_root, cfg.input)

    class _Change:
        added = 1
        modified = 2
        deleted = 3

    builds: list[str] = []

    class _SwapOtherGen:
        def __init__(self) -> None:
            self.step = 0

        def __iter__(self) -> _SwapOtherGen:
            return self

        def __next__(self) -> Any:
            self.step += 1
            if self.step == 1:
                return set()
            if self.step == 2:
                shutil.rmtree(other_dir)
                other_dir.symlink_to(real_root / "untracked")
                return {
                    (1, str(other_dir)),
                    (3, str(other_dir / "sub" / "a.html")),
                    (3, str(other_dir)),
                }
            raise StopIteration

        def close(self) -> None:
            return None

    fake_wf = types.SimpleNamespace(Change=_Change, watch=lambda *_a, **_kw: _SwapOtherGen())
    watcher_mod._run_watchfiles_loop(
        fake_wf,
        cfg,
        real_root,
        cfg.input,
        "styles/input.css",
        ignored,
        CandidateCache(None, root=real_root),
        scope2,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=_CompositeStopEvent(threading.Event(), threading.Event()),
        on_build=lambda res: builds.append(res.css),
        run_initial_build=True,
    )
    assert len(builds) == 2
    assert ".bg-indigo-500" in builds[0]
    assert ".bg-indigo-500" not in builds[1]
    # Watcher's own snapshot & filter do not follow the replaced `other -> untracked` symlink.
    # (Note: compile_project() calls scanner.py, which resolves the explicit in-root source
    # prefix `templates/int_dir -> other -> untracked`, matching a fresh `pywind build`.)
    post_swap_snap = watcher_mod._collect_watch_snapshot(
        scope2, real_root, cfg.input, ignored, CandidateCache(None, root=real_root)
    )
    assert set(post_swap_snap) == {"styles/input.css"}
    wf_post = _make_watch_filter(
        real_root,
        cfg.input,
        ignored,
        [watcher_mod._with_tracked(scope2, snap)],
        change_added_value=1,
        change_deleted_value=3,
    )
    assert wf_post(1, str(other_dir)) is False

    # Swapping `other` to a directory outside `real_root` fails closed without leaking or crashing.
    ext_dir = tmp_path / "external_escape"
    _write_files(ext_dir, {"escape.html": '<div class="bg-amber-500">ext</div>\n'})
    other_dir.unlink()
    _write_files(real_root, {"other/sub/a.html": '<div class="bg-indigo-500">int</div>\n'})
    scope3 = _build_watch_scope(cfg, real_root, cfg.input)
    ext_builds: list[str] = []

    class _SwapExtGen:
        def __init__(self) -> None:
            self.step = 0

        def __iter__(self) -> _SwapExtGen:
            return self

        def __next__(self) -> Any:
            self.step += 1
            if self.step == 1:
                return set()
            if self.step == 2:
                shutil.rmtree(other_dir)
                other_dir.symlink_to(ext_dir)
                return {
                    (1, str(other_dir)),
                    (3, str(other_dir / "sub" / "a.html")),
                    (3, str(other_dir)),
                }
            raise StopIteration

        def close(self) -> None:
            return None

    fake_wf_ext = types.SimpleNamespace(Change=_Change, watch=lambda *_a, **_kw: _SwapExtGen())
    watcher_mod._run_watchfiles_loop(
        fake_wf_ext,
        cfg,
        real_root,
        cfg.input,
        "styles/input.css",
        ignored,
        CandidateCache(None, root=real_root),
        scope3,
        requested_backend="watchfiles",
        poll_interval=0.05,
        save_cache=False,
        stop=_CompositeStopEvent(threading.Event(), threading.Event()),
        on_build=lambda res: ext_builds.append(res.css),
        run_initial_build=True,
    )
    assert len(ext_builds) == 1
    assert ".bg-indigo-500" in ext_builds[0]
    assert ".bg-amber-500" not in ext_builds[0]


def test_watcher_fifo_input_fails_fast(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo is unavailable on this platform.")
    root = tmp_path / "fifo_proj"
    root.mkdir()
    fifo_css = root / "pipe.css"
    os.mkfifo(fifo_css)
    cfg = PyWindConfig(root=root, input=fifo_css, output=root / "out.css", sources=())
    with pytest.raises(ConfigError, match="not a regular file"):
        watch_project(cfg, backend="poll", poll_interval=0.05)
    with pytest.raises(ConfigError, match="not a regular file"):
        _build_watch_scope(cfg, root, fifo_css)


def test_watcher_invalid_cache_dir_ancestor_fails_fast(tmp_path: Path) -> None:
    root = tmp_path / "cache_blk_proj"
    _write_files(
        root,
        {
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">ok</div>\n',
            "blocker": "not a directory\n",
        },
    )
    cfg = PyWindConfig(
        root=root,
        input=root / "styles/input.css",
        output=root / "out.css",
        cache_dir="blocker/sub",
        sources=("templates/**/*.html",),
    )
    for backend in ("poll", "auto", "watchfiles"):
        with pytest.raises(ConfigError, match="Cache directory path is not a directory"):
            watch_project(cfg, backend=backend, poll_interval=0.05)


def test_signal_stop_flag_edge_cases_and_sigint_during_wait(tmp_path: Path) -> None:
    # Edge cases on timeout values and prompt wakeup for both local and composite stop events.
    flag = _SignalStopFlag()
    assert flag.is_set() is False
    assert flag.wait(0.0) is False
    assert flag.wait(-1.0) is False
    assert flag.wait(float("nan")) is False
    assert flag.wait(0.01) is False

    comp_no_ext = _CompositeStopEvent(flag, None)
    assert comp_no_ext.is_set() is False
    assert comp_no_ext.wait(0.01) is False

    setter = threading.Timer(0.02, flag.set)
    setter.start()
    try:
        start = time.monotonic()
        assert flag.wait(2.0) is True
        assert (time.monotonic() - start) < 0.5
    finally:
        setter.cancel()
        setter.join(timeout=1.0)
    assert flag.is_set() is True
    assert flag.wait(0.0) is True
    assert comp_no_ext.is_set() is True

    # Composite with external event still wakes promptly on either signal flag or external event.
    flag2 = _SignalStopFlag()
    ext = threading.Event()
    comp_ext = _CompositeStopEvent(flag2, ext)
    assert comp_ext.wait(0.01) is False
    sig_setter = threading.Timer(0.02, flag2.set)
    sig_setter.start()
    try:
        start = time.monotonic()
        assert comp_ext.wait(2.0) is True
        assert (time.monotonic() - start) < 0.5
    finally:
        sig_setter.cancel()
        sig_setter.join(timeout=1.0)

    flag3 = _SignalStopFlag()
    ext3 = threading.Event()
    comp_ext3 = _CompositeStopEvent(flag3, ext3)
    ext_setter = threading.Timer(0.02, ext3.set)
    ext_setter.start()
    try:
        start = time.monotonic()
        assert comp_ext3.wait(2.0) is True
        assert (time.monotonic() - start) < 0.5
    finally:
        ext_setter.cancel()
        ext_setter.join(timeout=1.0)

    # Exact regression for the old threading.Event.set() inside SIGINT handler deadlock:
    # rapid SIGINT arriving while wait(0) spins must never deadlock and must restore handler.
    tight_code = (
        "import signal, sys\n"
        "from pywind.watcher import _SignalStopFlag, _install_signal_handlers\n"
        "orig = signal.getsignal(signal.SIGINT)\n"
        "flag = _SignalStopFlag()\n"
        "with _install_signal_handlers(flag):\n"
        "    sys.stdout.write('READY\\n')\n"
        "    sys.stdout.flush()\n"
        "    while not flag.wait(0):\n"
        "        pass\n"
        "assert flag.is_set()\n"
        "assert signal.getsignal(signal.SIGINT) == orig\n"
    )
    for _ in range(10):
        proc = subprocess.Popen(
            [sys.executable, "-c", tight_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline().strip() == "READY"
            proc.send_signal(signal.SIGINT)
            _out, err = proc.communicate(timeout=3.0)
        except BaseException:
            proc.kill()
            proc.wait(timeout=1.0)
            raise
        assert proc.returncode == 0, err
        assert "Traceback" not in err

    # Real SIGINT wakes poll (and watchfiles, when installed) promptly even with large interval.
    import importlib.util

    cfg = _make_cfg(tmp_path, {"templates/a.html": '<div class="flex">a</div>\n'})
    backends = ["poll"]
    if importlib.util.find_spec("watchfiles") is not None:
        backends.append("watchfiles")
    for backend_name in backends:
        watch_code = (
            "import signal, sys; from pathlib import Path; "
            "from pywind.config import PyWindConfig; "
            "from pywind.watcher import watch_project; "
            "orig = signal.getsignal(signal.SIGINT); "
            f"root = Path({str(cfg.root)!r}); "
            "cfg = PyWindConfig(root=root, input=root/'styles/input.css', "
            "output=root/'static/app.css', sources=('templates/**/*.html',)); "
            f"watch_project(cfg, poll_interval=30.0, backend={backend_name!r}, "
            "on_build=lambda _r: (sys.stdout.write('READY\\n'), sys.stdout.flush())); "
            "assert signal.getsignal(signal.SIGINT) == orig"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", watch_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline().strip() == "READY"
            t0 = time.monotonic()
            proc.send_signal(signal.SIGINT)
            _out, err = proc.communicate(timeout=3.0)
            elapsed = time.monotonic() - t0
        except BaseException:
            proc.kill()
            proc.wait(timeout=1.0)
            raise
        assert proc.returncode == 0, f"{backend_name}: {err}"
        assert elapsed < 1.5, f"{backend_name} took {elapsed:.2f}s to exit on SIGINT"
        assert "Traceback" not in err
