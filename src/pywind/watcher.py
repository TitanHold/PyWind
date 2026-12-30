"""Incremental file watcher with optional ``watchfiles`` and pure-Python poll fallback."""

from __future__ import annotations

import contextlib
import math
import os
import signal
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any, Literal, Protocol, TypeAlias, cast

from pywind.cache import DEFAULT_CACHE_FILENAME, CandidateCache, compute_blake2b
from pywind.compiler import (
    CompileResult,
    _extract_source_directives,
    _GlobAtom,
    _match_glob_segment,
    _normalize_framework_imports,
    _parse_glob_segment,
    _read_css_file_safe,
    _resolve_directives_and_scan_root,
    _resolve_map_output_path,
    _validate_cache_dir,
    _validate_sourcemap_mode,
    compile_project,
)
from pywind.config import PyWindConfig, resolve_safe_path
from pywind.css_parser import parse_css
from pywind.errors import CompileError, ConfigError, CSSParseError, PyWindError
from pywind.scanner import (
    _DEFAULT_SCAN_EXTENSIONS,
    _DEFAULT_SKIP_DIRS,
    _collapse_dstar,
    _expand_braces,
    _is_dir_safe,
    _is_file_safe,
    _open_flag,
    _validate_and_split_pattern,
)

WatchBackend: TypeAlias = Literal["auto", "watchfiles", "poll"]
_FileSig: TypeAlias = tuple[int, int, int, int, str | None]

MAX_POLL_INTERVAL: float = 86_400.0
_VALID_BACKENDS: frozenset[str] = frozenset({"auto", "watchfiles", "poll"})
_COARSE_MTIME_WINDOW_NS: int = 2_000_000_000
_MAX_HASH_BYTES: int = 256 * 1024
_MAX_PATTERN_LEN: int = 4096
_POLL_EVENT_SLICE_S: float = 0.02
_WATCHFILES_MAX_RUST_TIMEOUT_MS: int = 100


@dataclass(frozen=True, slots=True)
class _WatcherPattern:
    tail_segs: tuple[str, ...]
    tail_atoms: tuple[tuple[_GlobAtom, ...] | None, ...]
    first_dstar: int
    ext_filter: frozenset[str] | None = None

    def matches(self, path_segs: Sequence[str]) -> bool:
        if self.ext_filter is not None and path_segs:
            dot = path_segs[-1].rfind(".")
            ext = path_segs[-1][dot:].lower() if dot > 0 else ""
            if ext not in self.ext_filter:
                return False
        pi = 0
        si = 0
        dstar_pi = -1
        dstar_si = -1
        plen = len(self.tail_segs)
        slen = len(path_segs)
        while si < slen:
            if pi < plen and self.tail_segs[pi] == "**":
                dstar_pi = pi
                dstar_si = si
                pi += 1
            elif pi < plen:
                atoms = self.tail_atoms[pi]
                if atoms is not None and _match_glob_segment(atoms, path_segs[si]):
                    pi += 1
                    si += 1
                elif dstar_pi != -1:
                    pi = dstar_pi + 1
                    dstar_si += 1
                    si = dstar_si
                else:
                    return False
            elif dstar_pi != -1:
                pi = dstar_pi + 1
                dstar_si += 1
                si = dstar_si
            else:
                return False
        while pi < plen and self.tail_segs[pi] == "**":
            pi += 1
        return pi == plen


def _compile_watch_tail(
    tail_segs: Sequence[str],
    *,
    ext_filter: frozenset[str] | None = None,
) -> _WatcherPattern:
    collapsed = _collapse_dstar(tail_segs)
    atoms: tuple[tuple[_GlobAtom, ...] | None, ...] = tuple(
        None if seg == "**" else _parse_glob_segment(seg) for seg in collapsed
    )
    first_dstar = collapsed.index("**") if "**" in collapsed else len(collapsed) + 1
    return _WatcherPattern(collapsed, atoms, first_dstar, ext_filter)


def _compile_watch_excludes(
    exclude: Sequence[str],
    effective_root: Path,
) -> tuple[list[_WatcherPattern], set[str]]:
    patterns: list[_WatcherPattern] = []
    dir_prefixes: set[str] = set()
    for raw in exclude:
        for expanded in _expand_braces(raw):
            _, prefix_segs, tail = _validate_and_split_pattern(
                expanded, effective_root, label="Exclude pattern"
            )
            if not tail:
                if prefix_segs:
                    dir_prefixes.add("/".join(prefix_segs))
                else:
                    patterns.append(_compile_watch_tail(("**", "*")))
            else:
                patterns.append(_compile_watch_tail((*prefix_segs, *tail)))
    return patterns, dir_prefixes


def _is_watch_excluded(
    rel_posix: str,
    rel_segs: Sequence[str],
    exclude_patterns: Sequence[_WatcherPattern],
    exclude_prefixes: set[str],
) -> bool:
    for prefix in exclude_prefixes:
        if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
            return True
    return any(pattern.matches(rel_segs) for pattern in exclude_patterns)


@dataclass(frozen=True, slots=True)
class _IgnoredPaths:
    output: Path | None
    source_map: Path | None
    cache_dir: Path | None
    cache_file: Path | None = None


@dataclass(frozen=True, slots=True)
class _RawSourceSpec:
    prefix_path: Path
    prefix_segs: tuple[str, ...]
    tail: tuple[str, ...]
    pattern: _WatcherPattern
    is_literal: bool


@dataclass(frozen=True, slots=True)
class _WatchScope:
    specs: tuple[_RawSourceSpec, ...]
    exclude_patterns: tuple[_WatcherPattern, ...]
    exclude_prefixes: frozenset[str]
    tracked_files: frozenset[str] = frozenset()
    tracked_dirs: frozenset[str] = frozenset()


def _compute_tracked_dirs(tracked_files: Iterable[str]) -> frozenset[str]:
    dirs: set[str] = set()
    for rel in tracked_files:
        idx = rel.rfind("/")
        while idx > 0:
            parent = rel[:idx]
            if parent in dirs:
                break
            dirs.add(parent)
            idx = parent.rfind("/")
    return frozenset(dirs)


def _with_tracked(scope: _WatchScope, tracked_files: Iterable[str]) -> _WatchScope:
    tracked = frozenset(tracked_files)
    return replace(scope, tracked_files=tracked, tracked_dirs=_compute_tracked_dirs(tracked))


def _spec_allows_dir(dir_segs: tuple[str, ...], spec: _RawSourceSpec) -> bool:
    plen = len(spec.prefix_segs)
    dlen = len(dir_segs)
    if dlen <= plen:
        return spec.prefix_segs[:dlen] == dir_segs
    if dir_segs[:plen] != spec.prefix_segs:
        return False
    skip_dirs = _DEFAULT_SKIP_DIRS - set(spec.prefix_segs)
    return not any(seg in skip_dirs for seg in dir_segs[plen:])


class _StopFlag(Protocol):
    def is_set(self) -> bool: ...
    def wait(self, timeout: float) -> bool: ...


class _SignalStopFlag:
    """Lock-free stop flag safe to mutate inside Python signal handlers."""

    __slots__ = ("_flag",)

    def __init__(self) -> None:
        self._flag = False

    def is_set(self) -> bool:
        return self._flag

    def set(self) -> None:
        self._flag = True

    def wait(self, timeout: float = 0.0) -> bool:
        if self._flag:
            return True
        if not (timeout > 0.0):
            return self._flag
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return self._flag
            time.sleep(min(_POLL_EVENT_SLICE_S, remaining))
            if self._flag:
                return True


class _CompositeStopEvent:
    """Combines an internal signal flag with an optional caller-supplied stop event."""

    __slots__ = ("_external", "_local")

    def __init__(self, local_stop: _StopFlag, external_stop: threading.Event | None) -> None:
        self._local = local_stop
        self._external = external_stop

    def is_set(self) -> bool:
        return self._local.is_set() or (self._external is not None and self._external.is_set())

    def wait(self, timeout: float) -> bool:
        if self._external is None:
            return self._local.wait(timeout)
        deadline = time.monotonic() + timeout
        while True:
            if self.is_set():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return self.is_set()
            if self._local.wait(min(_POLL_EVENT_SLICE_S, remaining)):
                return True


def _validate_poll_interval(poll_interval: float) -> float:
    if isinstance(poll_interval, bool) or not isinstance(poll_interval, (int, float)):
        raise ValueError("poll_interval must be a positive finite number.")
    interval = float(poll_interval)
    if not math.isfinite(interval) or interval <= 0.0 or interval > MAX_POLL_INTERVAL:
        raise ValueError(
            f"poll_interval must be a positive finite number <= {MAX_POLL_INTERVAL:g}."
        )
    return interval


def _validate_backend(backend: str) -> WatchBackend:
    if not isinstance(backend, str) or backend not in _VALID_BACKENDS:
        raise ValueError(
            f"Invalid watch backend {backend!r}; expected one of 'auto', 'watchfiles', or 'poll'."
        )
    return cast(WatchBackend, backend)


def _resolve_backend(
    backend: WatchBackend,
) -> tuple[Literal["watchfiles", "poll"], ModuleType | None]:
    if backend == "poll":
        return ("poll", None)
    try:
        import watchfiles
    except (ImportError, OSError) as exc:
        if backend == "watchfiles":
            raise ConfigError(
                'watchfiles is required for backend="watchfiles". '
                'Install it with: pip install "pywind-css[watch]"'
            ) from exc
        return ("poll", None)
    return ("watchfiles", watchfiles)


@contextmanager
def _install_signal_handlers(local_stop: _SignalStopFlag) -> Any:
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    previous: list[tuple[int, Any]] = []

    def _handle(_signum: int, _frame: FrameType | None) -> None:
        local_stop.set()

    signals: list[int] = [signal.SIGINT]
    sigterm = getattr(signal, "SIGTERM", None)
    if isinstance(sigterm, int):
        signals.append(sigterm)

    try:
        for signum in signals:
            try:
                old_handler = signal.getsignal(signum)
                if old_handler is signal.SIG_IGN:
                    continue
                signal.signal(signum, _handle)
                previous.append((signum, old_handler))
            except (OSError, ValueError):
                continue
        yield
    finally:
        for signum, old_handler in reversed(previous):
            with contextlib.suppress(OSError, ValueError):
                signal.signal(signum, old_handler)


def _relative_to_root_alias(root: Path, candidate: Path) -> Path | None:
    """Return ``candidate`` relative to ``root`` (supporting relative and root-alias paths)."""
    normalized = candidate if candidate.is_absolute() else (root / candidate)
    if normalized.is_relative_to(root):
        rel = normalized.relative_to(root)
    else:
        matched: Path | None = None
        for ancestor in reversed((normalized, *normalized.parents)):
            try:
                resolved_anc = Path(os.path.realpath(ancestor))
            except (OSError, ValueError):
                return None
            if resolved_anc == root:
                matched = normalized.relative_to(ancestor)
                break
        if matched is None:
            return None
        rel = matched
    if ".." in rel.parts:
        return None
    return rel


def _has_symlink_component(root: Path, candidate: Path) -> bool:
    rel = _relative_to_root_alias(root, candidate)
    if rel is None:
        return True

    current = root
    for part in rel.parts:
        if part in ("", "."):
            continue
        current = current / part
        try:
            st = os.lstat(current)
        except (FileNotFoundError, NotADirectoryError):
            return False
        except OSError:
            return True
        if stat.S_ISLNK(st.st_mode):
            return True
    return False


def _is_tmp_sibling(candidate: Path, target: Path | None) -> bool:
    return (
        target is not None
        and candidate.parent == target.parent
        and candidate.name.startswith(f".{target.name}.")
        and candidate.name.endswith(".tmp")
    )


def _is_ignored_path(resolved: Path, ignored: _IgnoredPaths) -> bool:
    if ignored.cache_file is not None and (
        resolved == ignored.cache_file or _is_tmp_sibling(resolved, ignored.cache_file)
    ):
        return True
    if ignored.cache_dir is not None and resolved.is_relative_to(ignored.cache_dir):
        return True
    if ignored.output is not None and (
        resolved == ignored.output or _is_tmp_sibling(resolved, ignored.output)
    ):
        return True
    return ignored.source_map is not None and (
        resolved == ignored.source_map or _is_tmp_sibling(resolved, ignored.source_map)
    )


def _compile_source_specs(
    patterns: list[str],
    effective_root: Path,
) -> tuple[_RawSourceSpec, ...]:
    specs: list[_RawSourceSpec] = []
    for raw in patterns:
        if not isinstance(raw, str):
            raise ConfigError("Source pattern must be a string.")
        if len(raw) > _MAX_PATTERN_LEN:
            raise ConfigError(f"Source pattern exceeds maximum length ({_MAX_PATTERN_LEN}).")
        for expanded in _expand_braces(raw):
            if len(expanded) > _MAX_PATTERN_LEN:
                raise ConfigError(
                    f"Expanded source pattern exceeds maximum length ({_MAX_PATTERN_LEN})."
                )
            prefix_path, prefix_segs, tail = _validate_and_split_pattern(
                expanded, effective_root, label="Source pattern"
            )
            if not tail:
                compiled = _compile_watch_tail(("**", "*"), ext_filter=_DEFAULT_SCAN_EXTENSIONS)
                specs.append(
                    _RawSourceSpec(
                        prefix_path=prefix_path,
                        prefix_segs=prefix_segs,
                        tail=(),
                        pattern=compiled,
                        is_literal=True,
                    )
                )
            else:
                specs.append(
                    _RawSourceSpec(
                        prefix_path=prefix_path,
                        prefix_segs=prefix_segs,
                        tail=tail,
                        pattern=_compile_watch_tail(tail),
                        is_literal=False,
                    )
                )
    return tuple(specs)


def _build_watch_scope(
    config: PyWindConfig,
    effective_root: Path,
    resolved_input: Path | None,
    *,
    allow_css_parse_error: bool = False,
) -> _WatchScope:
    source_none = False
    directive_includes: list[str] = []
    directive_excludes: list[str] = []
    if resolved_input is not None:
        try:
            css_text = _read_css_file_safe(resolved_input, raw_label=resolved_input)
            stylesheet = _normalize_framework_imports(
                parse_css(css_text, source=str(resolved_input))
            )
        except (CSSParseError, UnicodeDecodeError):
            if not allow_css_parse_error:
                raise
        else:
            source_none, dir_entries = _extract_source_directives(stylesheet)
            _scan_root, directive_includes, directive_excludes = _resolve_directives_and_scan_root(
                dir_entries,
                input_path=resolved_input,
                explicit_root=effective_root,
            )

    combined_patterns = ([] if source_none else list(config.sources)) + directive_includes
    exclude_patterns, exclude_prefixes = _compile_watch_excludes(directive_excludes, effective_root)
    specs = _compile_source_specs(combined_patterns, effective_root)
    return _WatchScope(
        specs=specs,
        exclude_patterns=tuple(exclude_patterns),
        exclude_prefixes=frozenset(exclude_prefixes),
    )


def _safe_hash_file(path: Path, expected_size: int) -> str | None:
    if expected_size > _MAX_HASH_BYTES:
        return None
    open_flags = (
        os.O_RDONLY
        | _open_flag("O_NOFOLLOW")
        | _open_flag("O_NONBLOCK")
        | _open_flag("O_CLOEXEC")
        | _open_flag("O_BINARY")
    )
    fd = -1
    try:
        fd = os.open(path, open_flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_HASH_BYTES:
            return None
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(_MAX_HASH_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd != -1:
            os.close(fd)
    if len(data) > _MAX_HASH_BYTES:
        return None
    return compute_blake2b(data)


def _stat_sig(
    path: Path,
    prev: _FileSig | None,
    cache: CandidateCache,
    now_ns: int,
    *,
    use_cache_digest: bool,
) -> _FileSig | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    mtime_ns = st.st_mtime_ns
    ctime_ns = st.st_ctime_ns
    size = st.st_size
    ino = st.st_ino
    stat4 = (mtime_ns, ctime_ns, size, ino)
    if prev is not None and prev[:4] == stat4:
        if (
            prev[4] is not None
            and size <= _MAX_HASH_BYTES
            and (now_ns - mtime_ns) <= _COARSE_MTIME_WINDOW_NS
        ):
            refreshed = _safe_hash_file(path, size)
            digest: str | None = refreshed if refreshed is not None else prev[4]
        else:
            digest = prev[4]
        return (mtime_ns, ctime_ns, size, ino, digest)

    digest = None
    if use_cache_digest:
        cached = cache.get(path, mtime_ns, size)
        if cached is not None:
            digest = cached.blake2b
    if (
        digest is None
        and size <= _MAX_HASH_BYTES
        and (now_ns - mtime_ns) <= _COARSE_MTIME_WINDOW_NS
    ):
        digest = _safe_hash_file(path, size)
    return (mtime_ns, ctime_ns, size, ino, digest)


def _matches_specs(rel_segs: tuple[str, ...], specs: tuple[_RawSourceSpec, ...]) -> bool:
    for spec in specs:
        plen = len(spec.prefix_segs)
        if len(rel_segs) < plen or rel_segs[:plen] != spec.prefix_segs:
            continue
        rem = rel_segs[plen:]
        if spec.is_literal:
            if not rem:
                return True
            skip_dirs = _DEFAULT_SKIP_DIRS - set(spec.prefix_segs)
            if not any(seg in skip_dirs for seg in rem[:-1]) and spec.pattern.matches(rem):
                return True
        elif rem:
            skip_dirs = _DEFAULT_SKIP_DIRS - set(spec.prefix_segs)
            if not any(seg in skip_dirs for seg in rem[:-1]) and spec.pattern.matches(rem):
                return True
    return False


def _collect_watch_snapshot(
    scope: _WatchScope,
    effective_root: Path,
    resolved_input: Path | None,
    ignored: _IgnoredPaths,
    cache: CandidateCache,
    *,
    prev_snapshot: dict[str, _FileSig] | None = None,
    use_cache_digest: bool = False,
) -> dict[str, _FileSig]:
    snapshot: dict[str, _FileSig] = {}
    now_ns = time.time_ns()
    excl_prefixes = set(scope.exclude_prefixes)

    def _record(candidate: Path, rel_posix: str, *, check_excludes: bool = True) -> None:
        if _has_symlink_component(effective_root, candidate):
            return
        try:
            resolved = resolve_safe_path(effective_root, candidate)
        except ConfigError:
            return
        if _is_ignored_path(resolved, ignored):
            return
        if check_excludes:
            resolved_segs = resolved.relative_to(effective_root).parts
            resolved_posix = "/".join(resolved_segs)
            if resolved_posix != rel_posix and _is_watch_excluded(
                resolved_posix, resolved_segs, scope.exclude_patterns, excl_prefixes
            ):
                return
        prev = prev_snapshot.get(rel_posix) if prev_snapshot is not None else None
        sig = _stat_sig(resolved, prev, cache, now_ns, use_cache_digest=use_cache_digest)
        if sig is not None:
            snapshot[rel_posix] = sig

    if resolved_input is not None and not _is_ignored_path(resolved_input, ignored):
        input_rel = resolved_input.relative_to(effective_root).as_posix()
        _record(resolved_input, input_rel, check_excludes=False)

    for spec in scope.specs:
        if _has_symlink_component(effective_root, spec.prefix_path):
            continue
        skip_dirs = _DEFAULT_SKIP_DIRS - set(spec.prefix_segs)
        if spec.is_literal and _is_file_safe(spec.prefix_path):
            rel_posix = "/".join(spec.prefix_segs)
            if not _is_watch_excluded(
                rel_posix, spec.prefix_segs, scope.exclude_patterns, excl_prefixes
            ):
                _record(spec.prefix_path, rel_posix)
            continue
        if not _is_dir_safe(spec.prefix_path):
            continue

        bounded = spec.pattern.first_dstar > len(spec.pattern.tail_segs)
        max_depth = (len(spec.pattern.tail_segs) - 1) if bounded else -1
        for dirpath, dirnames, filenames in os.walk(
            spec.prefix_path, topdown=True, followlinks=False
        ):
            current_dir = Path(dirpath)
            rel_dir = current_dir.relative_to(spec.prefix_path)
            rel_dir_segs = () if rel_dir == Path(".") else rel_dir.parts
            rel_depth = len(rel_dir_segs)

            dirnames.sort()
            filenames.sort()

            if bounded and rel_depth >= max_depth:
                dirnames[:] = []
            elif dirnames:
                filtered_dirs: list[str] = []
                for dname in dirnames:
                    if dname in skip_dirs:
                        continue
                    child_dir = current_dir / dname
                    if ignored.cache_dir is not None and child_dir == ignored.cache_dir:
                        continue
                    if rel_depth < spec.pattern.first_dstar:
                        if rel_depth >= len(spec.pattern.tail_segs) - 1:
                            continue
                        atoms = spec.pattern.tail_atoms[rel_depth]
                        if atoms is None or not _match_glob_segment(atoms, dname):
                            continue
                    filtered_dirs.append(dname)
                dirnames[:] = filtered_dirs

            for fname in filenames:
                rel_file_segs = (*rel_dir_segs, fname)
                if not spec.pattern.matches(rel_file_segs):
                    continue
                full_segs = (*spec.prefix_segs, *rel_file_segs)
                rel_posix = "/".join(full_segs)
                if _is_watch_excluded(rel_posix, full_segs, scope.exclude_patterns, excl_prefixes):
                    continue
                _record(current_dir / fname, rel_posix)

    return snapshot


def _internal_symlink_dir_contains_match(
    directory: Path,
    base_tail: tuple[str, ...],
    spec: _RawSourceSpec,
    effective_root: Path,
    scope: _WatchScope,
    ignored: _IgnoredPaths,
) -> bool:
    skip_dirs = _DEFAULT_SKIP_DIRS - set(spec.prefix_segs)
    if any(seg in skip_dirs for seg in base_tail):
        return False
    excl_prefixes = set(scope.exclude_prefixes)
    for dirpath, dirnames, filenames in os.walk(directory, topdown=True, followlinks=False):
        current_dir = Path(dirpath)
        dirnames[:] = [
            dname
            for dname in sorted(dirnames)
            if dname not in skip_dirs
            and (ignored.cache_dir is None or (current_dir / dname) != ignored.cache_dir)
        ]
        for fname in sorted(filenames):
            fpath = current_dir / fname
            if _has_symlink_component(spec.prefix_path, fpath):
                continue
            try:
                fresolved = resolve_safe_path(effective_root, fpath)
            except ConfigError:
                continue
            if _is_ignored_path(fresolved, ignored):
                continue
            if not _is_file_safe(fresolved):
                continue
            sub_rel_segs = fpath.relative_to(directory).parts
            full_tail = (*base_tail, *sub_rel_segs)
            if not spec.pattern.matches(full_tail):
                continue
            logical_segs = (*spec.prefix_segs, *full_tail)
            logical_posix = "/".join(logical_segs)
            fresolved_segs = fresolved.relative_to(effective_root).parts
            fresolved_posix = "/".join(fresolved_segs)
            if _is_watch_excluded(
                logical_posix, logical_segs, scope.exclude_patterns, excl_prefixes
            ) or _is_watch_excluded(
                fresolved_posix, fresolved_segs, scope.exclude_patterns, excl_prefixes
            ):
                continue
            return True
    return False


def _match_internal_symlink_spec(
    candidate: Path,
    resolved: Path,
    effective_root: Path,
    scope: _WatchScope,
    *,
    allow_tracked_dir: bool = False,
    allow_added_dir: bool = False,
    ignored: _IgnoredPaths | None = None,
) -> tuple[str, ...] | None:
    """Match an event traversing an internal symlinked source prefix, preserving file safety."""
    cand_rel = _relative_to_root_alias(effective_root, candidate)
    if cand_rel is None:
        return None
    cand_segs = cand_rel.parts
    resolved_segs = resolved.relative_to(effective_root).parts
    excl_prefixes = set(scope.exclude_prefixes)
    resolved_is_dir = False
    if allow_added_dir:
        try:
            resolved_is_dir = stat.S_ISDIR(os.lstat(resolved).st_mode)
        except OSError:
            resolved_is_dir = False

    for spec in scope.specs:
        if _has_symlink_component(effective_root, spec.prefix_path):
            continue
        resolved_prefix_segs = spec.prefix_path.relative_to(effective_root).parts
        if resolved_prefix_segs == spec.prefix_segs:
            continue
        plen = len(spec.prefix_segs)
        rlen = len(resolved_prefix_segs)
        tail: tuple[str, ...] | None = None
        if len(cand_segs) >= plen and cand_segs[:plen] == spec.prefix_segs:
            tail = cand_segs[plen:]
        elif len(resolved_segs) >= rlen and resolved_segs[:rlen] == resolved_prefix_segs:
            tail = resolved_segs[rlen:]
        if tail is None:
            continue
        if tail and _has_symlink_component(spec.prefix_path, spec.prefix_path.joinpath(*tail)):
            continue
        logical_segs = (*spec.prefix_segs, *tail)
        logical_posix = "/".join(logical_segs)
        resolved_posix = "/".join(resolved_segs)
        if _is_watch_excluded(
            logical_posix, logical_segs, scope.exclude_patterns, excl_prefixes
        ) or _is_watch_excluded(
            resolved_posix, resolved_segs, scope.exclude_patterns, excl_prefixes
        ):
            continue
        if allow_tracked_dir and (
            logical_posix in scope.tracked_dirs or logical_posix in scope.tracked_files
        ):
            return logical_segs
        if resolved_is_dir and ignored is not None:
            if _internal_symlink_dir_contains_match(
                resolved, tail, spec, effective_root, scope, ignored
            ):
                return logical_segs
            continue
        if spec.is_literal:
            if not tail or spec.pattern.matches(tail):
                return logical_segs
        elif tail and spec.pattern.matches(tail):
            return logical_segs
    return None


def _resolve_watch_event(
    raw_path: str,
    effective_root: Path,
    resolved_input: Path | None,
    ignored: _IgnoredPaths,
    scope: _WatchScope,
    *,
    allow_tracked_dir: bool = False,
    allow_added_dir: bool = False,
) -> tuple[Path, str, tuple[str, ...], bool] | None:
    """Validate an event path and return ``(resolved, logical_posix, segs, via_symlink)``."""
    if not raw_path or "\x00" in raw_path:
        return None
    candidate = Path(raw_path)
    try:
        resolved = resolve_safe_path(effective_root, candidate)
    except (ConfigError, OSError, ValueError):
        return None
    if _is_ignored_path(resolved, ignored):
        return None
    if not _has_symlink_component(effective_root, candidate):
        rel_posix = resolved.relative_to(effective_root).as_posix()
        rel_segs = tuple(rel_posix.split("/"))
        if (resolved_input is None or resolved != resolved_input) and not _matches_specs(
            rel_segs, scope.specs
        ):
            logical_segs = _match_internal_symlink_spec(
                candidate,
                resolved,
                effective_root,
                scope,
                allow_tracked_dir=allow_tracked_dir,
                allow_added_dir=allow_added_dir,
                ignored=ignored,
            )
            if logical_segs is not None:
                return (resolved, "/".join(logical_segs), logical_segs, True)
        return (resolved, rel_posix, rel_segs, False)
    if resolved_input is not None and resolved == resolved_input:
        return None
    logical_segs = _match_internal_symlink_spec(
        candidate,
        resolved,
        effective_root,
        scope,
        allow_tracked_dir=allow_tracked_dir,
        allow_added_dir=allow_added_dir,
        ignored=ignored,
    )
    if logical_segs is None:
        return None
    return (resolved, "/".join(logical_segs), logical_segs, True)


def _dir_contains_matching_file(
    directory: Path,
    scope: _WatchScope,
    effective_root: Path,
    ignored: _IgnoredPaths,
) -> bool:
    if _has_symlink_component(effective_root, directory):
        return False
    base_specs = tuple(
        spec for spec in scope.specs if not _has_symlink_component(effective_root, spec.prefix_path)
    )
    if not base_specs:
        return False
    excl_prefixes = set(scope.exclude_prefixes)
    for dirpath, dirnames, filenames in os.walk(directory, topdown=True, followlinks=False):
        current_dir = Path(dirpath)
        curr_rel = current_dir.relative_to(effective_root)
        curr_segs = () if curr_rel == Path(".") else curr_rel.parts
        active_specs = tuple(spec for spec in base_specs if _spec_allows_dir(curr_segs, spec))
        if not active_specs:
            dirnames[:] = []
            continue
        dirnames[:] = [
            dname
            for dname in sorted(dirnames)
            if (ignored.cache_dir is None or (current_dir / dname) != ignored.cache_dir)
            and any(_spec_allows_dir((*curr_segs, dname), spec) for spec in active_specs)
        ]
        for fname in sorted(filenames):
            fpath = current_dir / fname
            if _has_symlink_component(effective_root, fpath):
                continue
            try:
                resolved = resolve_safe_path(effective_root, fpath)
            except ConfigError:
                continue
            if _is_ignored_path(resolved, ignored):
                continue
            rel_posix = resolved.relative_to(effective_root).as_posix()
            rel_segs = tuple(rel_posix.split("/"))
            if _is_watch_excluded(rel_posix, rel_segs, scope.exclude_patterns, excl_prefixes):
                continue
            if _matches_specs(rel_segs, active_specs):
                return True
    return False


def _match_deleted_tracked_path(
    raw_path: str,
    effective_root: Path,
    scope: _WatchScope,
) -> str | None:
    """Lexically match a deletion event against tracked paths without touching the path."""
    if not raw_path or "\x00" in raw_path:
        return None
    candidate = Path(raw_path)
    if (
        not candidate.is_absolute()
        or ".." in candidate.parts
        or not candidate.is_relative_to(effective_root)
    ):
        return None
    rel_segs = candidate.relative_to(effective_root).parts
    if not rel_segs:
        return None
    rel_posix = "/".join(rel_segs)
    if rel_posix in scope.tracked_dirs or rel_posix in scope.tracked_files:
        return rel_posix
    for spec in scope.specs:
        if not spec.prefix_path.is_relative_to(effective_root):
            continue
        resolved_prefix_segs = spec.prefix_path.relative_to(effective_root).parts
        if resolved_prefix_segs == spec.prefix_segs:
            continue
        rlen = len(resolved_prefix_segs)
        if len(rel_segs) >= rlen and rel_segs[:rlen] == resolved_prefix_segs:
            logical_posix = "/".join((*spec.prefix_segs, *rel_segs[rlen:]))
            if logical_posix in scope.tracked_dirs or logical_posix in scope.tracked_files:
                return logical_posix
    return None


def _make_watch_filter(
    effective_root: Path,
    resolved_input: Path | None,
    ignored: _IgnoredPaths,
    state_ref: list[_WatchScope],
    *,
    change_added_value: Any,
    change_deleted_value: Any,
) -> Callable[[Any, str], bool]:
    def _watch_filter(change: Any, raw_path: str) -> bool:
        scope = state_ref[0]
        is_added = change == change_added_value
        is_deleted = change == change_deleted_value
        if is_deleted and _match_deleted_tracked_path(raw_path, effective_root, scope) is not None:
            return True
        event = _resolve_watch_event(
            raw_path,
            effective_root,
            resolved_input,
            ignored,
            scope,
            allow_tracked_dir=is_deleted,
            allow_added_dir=is_added,
        )
        if event is None:
            return False
        resolved, rel_posix, rel_segs, via_symlink = event
        if resolved_input is not None and resolved == resolved_input:
            return True
        if is_deleted and (rel_posix in scope.tracked_files or rel_posix in scope.tracked_dirs):
            return True
        if via_symlink:
            try:
                st = os.lstat(resolved)
            except FileNotFoundError:
                return True
            except OSError:
                return False
            if stat.S_ISREG(st.st_mode):
                return True
            return is_added and stat.S_ISDIR(st.st_mode)
        excl_prefixes = set(scope.exclude_prefixes)
        if _is_watch_excluded(rel_posix, rel_segs, scope.exclude_patterns, excl_prefixes):
            return False
        if _matches_specs(rel_segs, scope.specs):
            try:
                st = os.lstat(resolved)
            except FileNotFoundError:
                return True
            except OSError:
                return False
            return stat.S_ISREG(st.st_mode)
        if is_added:
            try:
                st = os.lstat(resolved)
            except OSError:
                return False
            if stat.S_ISDIR(st.st_mode) and any(
                _spec_allows_dir(rel_segs, spec)
                for spec in scope.specs
                if not _has_symlink_component(effective_root, spec.prefix_path)
            ):
                return _dir_contains_matching_file(resolved, scope, effective_root, ignored)
        return False

    return _watch_filter


def _report_watch_error(exc: BaseException) -> None:
    sys.stderr.write(f"pywind watch: {exc}\n")
    sys.stderr.flush()


def _invalidate_paths(
    cache: CandidateCache,
    effective_root: Path,
    rel_paths: set[str],
    input_rel: str | None,
) -> None:
    for rel_posix in rel_paths:
        if input_rel is not None and rel_posix == input_rel:
            continue
        with contextlib.suppress(ConfigError):
            cache.invalidate(effective_root / rel_posix)


def _run_build(
    config: PyWindConfig,
    effective_root: Path,
    cache: CandidateCache,
    *,
    save_cache: bool,
    on_build: Callable[[CompileResult], None] | None,
    is_initial: bool,
) -> bool:
    try:
        result = compile_project(config, root=effective_root, cache=cache, write=True)
        if save_cache:
            cache.save()
    except (CSSParseError, CompileError, UnicodeDecodeError) as exc:
        _report_watch_error(exc)
        return False
    except (PyWindError, OSError) as exc:
        if is_initial:
            raise
        _report_watch_error(exc)
        return False

    if on_build is not None:
        on_build(result)
    return True


def _run_poll_loop(
    config: PyWindConfig,
    effective_root: Path,
    resolved_input: Path | None,
    input_rel: str | None,
    ignored: _IgnoredPaths,
    cache: CandidateCache,
    scope: _WatchScope,
    *,
    poll_interval: float,
    save_cache: bool,
    stop: _CompositeStopEvent,
    on_build: Callable[[CompileResult], None] | None,
    run_initial_build: bool = False,
    initial_snapshot: dict[str, _FileSig] | None = None,
) -> None:
    last_snapshot = (
        initial_snapshot
        if initial_snapshot is not None
        else _collect_watch_snapshot(
            scope,
            effective_root,
            resolved_input,
            ignored,
            cache,
            use_cache_digest=True,
        )
    )
    if run_initial_build:
        if stop.is_set():
            return
        _run_build(
            config,
            effective_root,
            cache,
            save_cache=save_cache,
            on_build=on_build,
            is_initial=True,
        )
        if stop.is_set():
            return

    while not stop.wait(poll_interval):
        current = _collect_watch_snapshot(
            scope,
            effective_root,
            resolved_input,
            ignored,
            cache,
            prev_snapshot=last_snapshot,
            use_cache_digest=False,
        )
        changed_keys = {
            key
            for key in (current.keys() | last_snapshot.keys())
            if current.get(key) != last_snapshot.get(key)
        }
        if not changed_keys:
            continue

        _invalidate_paths(cache, effective_root, changed_keys, input_rel)
        input_changed = input_rel is not None and input_rel in changed_keys
        _run_build(
            config,
            effective_root,
            cache,
            save_cache=save_cache,
            on_build=on_build,
            is_initial=False,
        )
        if stop.is_set():
            break

        if input_changed:
            try:
                refreshed = _build_watch_scope(config, effective_root, resolved_input)
            except (CSSParseError, UnicodeDecodeError, ConfigError, OSError):
                last_snapshot = current
            else:
                scope = refreshed
                post_snapshot = _collect_watch_snapshot(
                    scope,
                    effective_root,
                    resolved_input,
                    ignored,
                    cache,
                    prev_snapshot=current,
                    use_cache_digest=False,
                )
                last_snapshot = {key: current.get(key, sig) for key, sig in post_snapshot.items()}
        else:
            last_snapshot = current


def _watchfiles_error_types(watch_mod: ModuleType) -> tuple[type[BaseException], ...]:
    errors: list[type[BaseException]] = [OSError]
    errors.extend(
        candidate
        for candidate in (
            getattr(watch_mod, "WatchfilesRustInternalError", None),
            getattr(getattr(watch_mod, "_rust_notify", None), "WatchfilesRustInternalError", None),
        )
        if isinstance(candidate, type) and issubclass(candidate, BaseException)
    )
    return tuple(dict.fromkeys(errors))


def _refresh_watch_state(
    config: PyWindConfig,
    effective_root: Path,
    resolved_input: Path | None,
    ignored: _IgnoredPaths,
    cache: CandidateCache,
    active_scope: _WatchScope,
    *,
    input_changed: bool,
) -> tuple[_WatchScope, dict[str, _FileSig]]:
    if input_changed:
        with contextlib.suppress(CSSParseError, UnicodeDecodeError, ConfigError, OSError):
            active_scope = _build_watch_scope(config, effective_root, resolved_input)
    refreshed_snapshot = _collect_watch_snapshot(
        active_scope,
        effective_root,
        resolved_input,
        ignored,
        cache,
        use_cache_digest=False,
    )
    return (_with_tracked(active_scope, refreshed_snapshot), refreshed_snapshot)


def _run_watchfiles_loop(
    watch_mod: ModuleType,
    config: PyWindConfig,
    effective_root: Path,
    resolved_input: Path | None,
    input_rel: str | None,
    ignored: _IgnoredPaths,
    cache: CandidateCache,
    scope: _WatchScope,
    *,
    requested_backend: WatchBackend,
    poll_interval: float,
    save_cache: bool,
    stop: _CompositeStopEvent,
    on_build: Callable[[CompileResult], None] | None,
    run_initial_build: bool = False,
) -> None:
    initial_snapshot = _collect_watch_snapshot(
        scope,
        effective_root,
        resolved_input,
        ignored,
        cache,
        use_cache_digest=True,
    )
    last_snapshot = initial_snapshot
    state_ref = [_with_tracked(scope, initial_snapshot)]
    change_enum = watch_mod.Change
    watch_filter = _make_watch_filter(
        effective_root,
        resolved_input,
        ignored,
        state_ref,
        change_added_value=change_enum.added,
        change_deleted_value=change_enum.deleted,
    )
    caught_errors = _watchfiles_error_types(watch_mod)

    poll_ms = max(20, round(poll_interval * 1000))
    debounce_ms = min(1600, poll_ms)
    step_ms = max(10, min(50, debounce_ms // 2))
    rust_timeout_ms = max(25, min(_WATCHFILES_MAX_RUST_TIMEOUT_MS, debounce_ms))

    initial_done = not run_initial_build
    fallback_to_poll = False
    gen: Any = None
    try:
        gen = iter(
            watch_mod.watch(
                effective_root,
                watch_filter=watch_filter,
                debounce=debounce_ms,
                step=step_ms,
                stop_event=stop,
                rust_timeout=rust_timeout_ms,
                yield_on_timeout=True,
                raise_interrupt=False,
                poll_delay_ms=poll_ms,
                ignore_permission_denied=True,
            )
        )
        if run_initial_build:
            if stop.is_set():
                return
            initial_changes = next(gen, None)
            if stop.is_set():
                return
            _run_build(
                config,
                effective_root,
                cache,
                save_cache=save_cache,
                on_build=on_build,
                is_initial=True,
            )
            initial_done = True
            if stop.is_set():
                return
            if initial_changes:
                active_scope = state_ref[0]
                init_input_changed = False
                for ch, raw_p in initial_changes:
                    event = _resolve_watch_event(
                        raw_p,
                        effective_root,
                        resolved_input,
                        ignored,
                        active_scope,
                        allow_tracked_dir=(ch == change_enum.deleted),
                        allow_added_dir=(ch == change_enum.added),
                    )
                    if (
                        event is not None
                        and resolved_input is not None
                        and event[0] == resolved_input
                    ):
                        init_input_changed = True
                        break
                state_ref[0], last_snapshot = _refresh_watch_state(
                    config,
                    effective_root,
                    resolved_input,
                    ignored,
                    cache,
                    active_scope,
                    input_changed=init_input_changed,
                )

        for changes in gen:
            if stop.is_set():
                break
            if not changes:
                continue
            active_scope = state_ref[0]
            rel_changed: set[str] = set()
            input_changed = False
            for ch, raw_p in changes:
                if ch == change_enum.deleted:
                    deleted_rel = _match_deleted_tracked_path(raw_p, effective_root, active_scope)
                    if deleted_rel is not None:
                        if input_rel is not None and deleted_rel == input_rel:
                            input_changed = True
                        else:
                            rel_changed.add(deleted_rel)
                        continue
                event = _resolve_watch_event(
                    raw_p,
                    effective_root,
                    resolved_input,
                    ignored,
                    active_scope,
                    allow_tracked_dir=(ch == change_enum.deleted),
                    allow_added_dir=(ch == change_enum.added),
                )
                if event is None:
                    continue
                resolved, rel_posix, _rel_segs, _via_symlink = event
                if resolved_input is not None and resolved == resolved_input:
                    input_changed = True
                else:
                    rel_changed.add(rel_posix)

            if not rel_changed and not input_changed:
                continue

            _invalidate_paths(cache, effective_root, rel_changed, input_rel)
            _run_build(
                config,
                effective_root,
                cache,
                save_cache=save_cache,
                on_build=on_build,
                is_initial=False,
            )
            if stop.is_set():
                break

            state_ref[0], last_snapshot = _refresh_watch_state(
                config,
                effective_root,
                resolved_input,
                ignored,
                cache,
                active_scope,
                input_changed=input_changed,
            )
    except caught_errors as exc:
        if requested_backend == "auto":
            fallback_to_poll = True
        else:
            raise ConfigError(f"watchfiles backend failed: {exc}") from exc
    finally:
        if gen is not None:
            close = getattr(gen, "close", None)
            if callable(close):
                if fallback_to_poll:
                    with contextlib.suppress(*caught_errors):
                        close()
                else:
                    close()
    if fallback_to_poll:
        _run_poll_loop(
            config,
            effective_root,
            resolved_input,
            input_rel,
            ignored,
            cache,
            state_ref[0],
            poll_interval=poll_interval,
            save_cache=save_cache,
            stop=stop,
            on_build=on_build,
            run_initial_build=not initial_done,
            initial_snapshot=last_snapshot if initial_done else None,
        )


def watch_project(
    config: PyWindConfig,
    *,
    poll_interval: float = 0.25,
    on_build: Callable[[CompileResult], None] | None = None,
    stop_event: threading.Event | None = None,
    backend: WatchBackend = "auto",
) -> None:
    """Watch project sources and CSS input, rebuilding incrementally until stopped."""
    interval = _validate_poll_interval(poll_interval)
    requested_backend = _validate_backend(backend)

    effective_root = resolve_safe_path(config.root, ".")
    if not effective_root.exists() or not effective_root.is_dir():
        raise ConfigError(f"Project root is not a directory: {effective_root}")

    resolved_input = (
        resolve_safe_path(effective_root, config.input) if config.input is not None else None
    )
    resolved_output = (
        resolve_safe_path(effective_root, config.output) if config.output is not None else None
    )
    resolved_cache_dir = (
        resolve_safe_path(effective_root, config.cache_dir)
        if config.cache_dir is not None
        else None
    )
    if resolved_cache_dir is not None:
        _validate_cache_dir(resolved_cache_dir)
    validated_sm = _validate_sourcemap_mode(config.sourcemap)
    _effective_sm, map_output_path = _resolve_map_output_path(
        validated_sm,
        resolved_output,
        effective_root,
    )
    if map_output_path is not None:
        resolved_map: Path | None = map_output_path
    elif validated_sm is True and resolved_output is not None:
        resolved_map = resolve_safe_path(
            effective_root,
            resolved_output.with_name(f"{resolved_output.name}.map"),
        )
    else:
        resolved_map = None

    if resolved_input is not None:
        try:
            _read_css_file_safe(resolved_input, raw_label=resolved_input)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Input CSS file not found: {resolved_input}") from exc
        except UnicodeDecodeError:
            pass
    if resolved_output is not None and resolved_output.is_dir():
        raise IsADirectoryError(f"Output CSS path is a directory: {resolved_output}")
    if resolved_map is not None and resolved_map.is_dir():
        raise IsADirectoryError(f"Source map output path is a directory: {resolved_map}")

    save_cache = resolved_cache_dir is not None
    cache = CandidateCache(resolved_cache_dir, root=effective_root)
    if save_cache:
        cache.load()

    if resolved_cache_dir is not None and resolved_cache_dir == effective_root:
        ignored_cache_dir: Path | None = None
        ignored_cache_file: Path | None = (
            cache.cache_path
            if cache.cache_path is not None
            else (resolved_cache_dir / DEFAULT_CACHE_FILENAME)
        )
    else:
        ignored_cache_dir = resolved_cache_dir
        ignored_cache_file = None

    ignored = _IgnoredPaths(
        output=resolved_output,
        source_map=resolved_map,
        cache_dir=ignored_cache_dir,
        cache_file=ignored_cache_file,
    )
    input_rel = (
        resolved_input.relative_to(effective_root).as_posix()
        if resolved_input is not None
        else None
    )

    if stop_event is not None and stop_event.is_set():
        return

    chosen_backend, watch_mod = _resolve_backend(requested_backend)
    scope = _build_watch_scope(
        config,
        effective_root,
        resolved_input,
        allow_css_parse_error=True,
    )

    local_stop = _SignalStopFlag()
    stop = _CompositeStopEvent(local_stop, stop_event)
    with _install_signal_handlers(local_stop):
        if stop.is_set():
            return
        if chosen_backend == "watchfiles" and watch_mod is not None:
            _run_watchfiles_loop(
                watch_mod,
                config,
                effective_root,
                resolved_input,
                input_rel,
                ignored,
                cache,
                scope,
                requested_backend=requested_backend,
                poll_interval=interval,
                save_cache=save_cache,
                stop=stop,
                on_build=on_build,
                run_initial_build=True,
            )
        else:
            _run_poll_loop(
                config,
                effective_root,
                resolved_input,
                input_rel,
                ignored,
                cache,
                scope,
                poll_interval=interval,
                save_cache=save_cache,
                stop=stop,
                on_build=on_build,
                run_initial_build=True,
            )


__all__ = [
    "MAX_POLL_INTERVAL",
    "WatchBackend",
    "watch_project",
]
