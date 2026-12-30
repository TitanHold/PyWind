"""Incremental JSON-backed scan cache and shared scanner data contracts."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import NoReturn, TypeGuard

from pywind.config import resolve_safe_path
from pywind.errors import ConfigError

CACHE_SCHEMA_VERSION: int = 1
DEFAULT_CACHE_DIR: str = ".pywind_cache"
DEFAULT_CACHE_FILENAME: str = "candidates.json"

_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{128}$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_MAX_CACHE_BYTES: int = 64 * 1024 * 1024
_TOP_LEVEL_KEYS: frozenset[str] = frozenset({"schema_version", "path_mode", "entries"})
_ENTRY_KEYS: frozenset[str] = frozenset(
    {"blake2b", "candidates", "dynamic_findings", "elements", "mtime_ns", "size"}
)
_ELEMENT_KEYS: frozenset[str] = frozenset({"path", "line", "classes", "source_kind"})
_FINDING_KEYS: frozenset[str] = frozenset({"path", "line", "column", "snippet", "reason"})


@dataclass(frozen=True, slots=True)
class DynamicPatternFinding:
    """A dynamic class-name expression flagged for ``pywind doctor``."""

    path: Path
    line: int
    column: int
    snippet: str
    reason: str


@dataclass(frozen=True, slots=True)
class ElementClasses:
    """Classes extracted from a single element, branch, or call site."""

    path: Path
    line: int
    classes: tuple[str, ...]
    source_kind: str


@dataclass(frozen=True, slots=True)
class FileScanResult:
    """Incremental scan output and cache record for a single source file."""

    path: Path
    candidates: frozenset[str]
    elements: tuple[ElementClasses, ...]
    dynamic_findings: tuple[DynamicPatternFinding, ...]
    mtime_ns: int
    size: int
    blake2b: str


@dataclass(slots=True)
class ScanResult:
    """Aggregated scan output across all matched source files."""

    candidates: frozenset[str]
    elements: tuple[ElementClasses, ...]
    dynamic_findings: tuple[DynamicPatternFinding, ...]
    files_scanned: int
    files_cached: int
    file_results: dict[str, FileScanResult]


def compute_blake2b(data: bytes) -> str:
    """Return the lowercase 128-character hexadecimal BLAKE2b digest for ``data``."""
    return hashlib.blake2b(data).hexdigest()


def _is_nonneg_int(value: object) -> TypeGuard[int]:
    """Return ``True`` when ``value`` is an exact non-negative ``int`` (not ``bool``)."""
    return type(value) is int and value >= 0


def _open_flag(name: str) -> int:
    """Return an ``os.O_*`` bitflag when supported on the current platform, else ``0``."""
    value: object = getattr(os, name, 0)
    return value if isinstance(value, int) else 0


def _reject_json_constant(token: str) -> NoReturn:
    """Reject non-standard JSON constants (``NaN``, ``Infinity``, ``-Infinity``)."""
    raise ValueError(f"Non-standard JSON constant: {token!r}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Build a dict from JSON object pairs while rejecting duplicate exact keys."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _coerce_path_str(value: str | PathLike[str], *, label: str) -> str:
    """Validate and coerce ``value`` into a non-empty, non-null ``str`` path."""
    try:
        raw = os.fspath(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{label} must be a path string or str PathLike.") from exc
    if not isinstance(raw, str):
        raise ConfigError(f"{label} must be a str path, not bytes.")
    if "\x00" in raw:
        raise ConfigError(f"{label} contains a null byte.")
    if not raw or not raw.strip():
        raise ConfigError(f"{label} must not be empty.")
    return raw


def _validate_filename(filename: str) -> str:
    """Ensure cache filename is a single safe path component."""
    if not isinstance(filename, str):
        raise ConfigError("Cache filename must be a str.")
    if "\x00" in filename:
        raise ConfigError("Cache filename contains a null byte.")
    if not filename or not filename.strip():
        raise ConfigError("Cache filename must not be empty.")
    if "/" in filename or "\\" in filename or filename in (".", ".."):
        raise ConfigError(f"Cache filename must be a single file name: {filename!r}")
    if _WINDOWS_DRIVE_RE.match(filename):
        raise ConfigError(f"Cache filename must not use a drive prefix: {filename!r}")
    return filename


def _is_valid_str_no_null(value: object) -> TypeGuard[str]:
    """Return ``True`` for a ``str`` containing no null byte."""
    return isinstance(value, str) and "\x00" not in value


def _validate_str_list(value: object) -> list[str] | None:
    """Validate a JSON list of non-null strings."""
    if not isinstance(value, list):
        return None
    out: list[str] = []
    for item in value:
        if not _is_valid_str_no_null(item):
            return None
        out.append(item)
    return out


def _validate_cached_path(raw: object, root: Path | None) -> Path | None:
    """Validate a path string read from cache JSON against ``root`` containment."""
    if not _is_valid_str_no_null(raw) or not raw.strip():
        return None
    if root is not None:
        if raw.startswith("/") or "\\" in raw:
            return None
        if os.name == "nt":
            if _WINDOWS_DRIVE_RE.match(raw):
                return None
        elif _WINDOWS_DRIVE_RE.match(raw):
            rest = raw[2:]
            if rest.startswith(("/", "\\")) or ".." in rest.split("/"):
                return None
        if ".." in raw.split("/"):
            return None
        # Join root / raw on POSIX so legitimate root-level names like "a:b.html"
        # pass resolve_safe_path while drive-rooted and traversal paths stay rejected.
        target: str | Path = (
            root / raw if (os.name != "nt" and _WINDOWS_DRIVE_RE.match(raw)) else raw
        )
        try:
            return resolve_safe_path(root, target)
        except ConfigError:
            return None
    if os.name != "nt" and _WINDOWS_DRIVE_RE.match(raw):
        return None
    if raw.startswith("\\\\"):
        return None
    portable = raw.replace("\\", "/")
    if ".." in portable.split("/") or ("\\" in raw and portable.startswith("/")):
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        return None
    return candidate


def _resolve_cached_path_memo(
    raw: object,
    root: Path | None,
    memo: dict[str, Path],
) -> Path | None:
    if not _is_valid_str_no_null(raw):
        return None
    hit = memo.get(raw)
    if hit is not None:
        return hit
    resolved = _validate_cached_path(raw, root)
    if resolved is not None:
        memo[raw] = resolved
    return resolved


def _deserialize_entry(
    raw_key: object,
    raw_entry: object,
    root: Path | None,
    path_memo: dict[str, Path],
) -> tuple[str, FileScanResult] | None:
    """Validate and deserialize a single cache entry dict."""
    resolved_path = _resolve_cached_path_memo(raw_key, root, path_memo)
    if resolved_path is None or not isinstance(raw_entry, dict):
        return None
    if raw_entry.keys() != _ENTRY_KEYS:
        return None

    mtime_ns = raw_entry["mtime_ns"]
    size = raw_entry["size"]
    blake2b = raw_entry["blake2b"]
    if not _is_nonneg_int(mtime_ns) or not _is_nonneg_int(size):
        return None
    if not isinstance(blake2b, str) or _HEX_DIGEST_RE.fullmatch(blake2b) is None:
        return None

    candidates_list = _validate_str_list(raw_entry["candidates"])
    if candidates_list is None:
        return None

    raw_elements = raw_entry["elements"]
    if not isinstance(raw_elements, list):
        return None
    elements: list[ElementClasses] = []
    for item in raw_elements:
        if not isinstance(item, dict) or item.keys() != _ELEMENT_KEYS:
            return None
        item_path = item["path"]
        elem_path = (
            resolved_path
            if item_path == raw_key
            else _resolve_cached_path_memo(item_path, root, path_memo)
        )
        elem_line = item["line"]
        elem_classes = _validate_str_list(item["classes"])
        elem_kind = item["source_kind"]
        if (
            elem_path is None
            or not _is_nonneg_int(elem_line)
            or elem_classes is None
            or not _is_valid_str_no_null(elem_kind)
        ):
            return None
        elements.append(
            ElementClasses(
                path=elem_path,
                line=elem_line,
                classes=tuple(elem_classes),
                source_kind=elem_kind,
            )
        )

    raw_findings = raw_entry["dynamic_findings"]
    if not isinstance(raw_findings, list):
        return None
    findings: list[DynamicPatternFinding] = []
    for item in raw_findings:
        if not isinstance(item, dict) or item.keys() != _FINDING_KEYS:
            return None
        item_path = item["path"]
        finding_path = (
            resolved_path
            if item_path == raw_key
            else _resolve_cached_path_memo(item_path, root, path_memo)
        )
        finding_line = item["line"]
        finding_col = item["column"]
        snippet = item["snippet"]
        reason = item["reason"]
        if (
            finding_path is None
            or not _is_nonneg_int(finding_line)
            or not _is_nonneg_int(finding_col)
            or not _is_valid_str_no_null(snippet)
            or not _is_valid_str_no_null(reason)
        ):
            return None
        findings.append(
            DynamicPatternFinding(
                path=finding_path,
                line=finding_line,
                column=finding_col,
                snippet=snippet,
                reason=reason,
            )
        )

    key = (
        resolved_path.relative_to(root).as_posix() if root is not None else resolved_path.as_posix()
    )
    result = FileScanResult(
        path=resolved_path,
        candidates=frozenset(candidates_list),
        elements=tuple(elements),
        dynamic_findings=tuple(findings),
        mtime_ns=mtime_ns,
        size=size,
        blake2b=blake2b,
    )
    return key, result


def _deserialize_cache(
    raw_data: object,
    root: Path | None,
) -> tuple[dict[str, FileScanResult], dict[str, set[str]]] | None:
    """Validate and deserialize the full JSON cache payload."""
    if not isinstance(raw_data, dict) or raw_data.keys() != _TOP_LEVEL_KEYS:
        return None
    version = raw_data["schema_version"]
    if not _is_nonneg_int(version) or version != CACHE_SCHEMA_VERSION:
        return None
    expected_mode = "relative" if root is not None else "absolute"
    if raw_data["path_mode"] != expected_mode:
        return None
    raw_entries = raw_data["entries"]
    if not isinstance(raw_entries, dict):
        return None

    entries: dict[str, FileScanResult] = {}
    by_digest: dict[str, set[str]] = {}
    path_memo: dict[str, Path] = {}
    for raw_key, raw_entry in raw_entries.items():
        parsed = _deserialize_entry(raw_key, raw_entry, root, path_memo)
        if parsed is None:
            return None
        key, result = parsed
        if key in entries:
            return None
        entries[key] = result
        by_digest.setdefault(result.blake2b, set()).add(key)
    return entries, by_digest


class CandidateCache:
    """Incremental scan cache keyed by normalized path and BLAKE2b content digest.

    When ``cache_dir`` is ``None``, the cache operates purely in memory and
    ``load()`` / ``save()`` are no-ops. When ``cache_dir`` is provided, cache
    persistence uses deterministic atomic JSON writes and fails closed on
    symlinks or path escapes.
    """

    __slots__ = ("_by_digest", "_cache_dir", "_cache_path", "_entries", "_filename", "_root")

    def __init__(
        self,
        cache_dir: str | PathLike[str] | None = None,
        *,
        root: str | PathLike[str] | None = None,
        filename: str = DEFAULT_CACHE_FILENAME,
    ) -> None:
        self._filename = _validate_filename(filename)

        if root is not None:
            raw_root = _coerce_path_str(root, label="Cache root")
            try:
                resolved_root = Path(raw_root).resolve(strict=False)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ConfigError(f"Failed to resolve cache root {raw_root!r}: {exc}") from exc
            if resolved_root.exists() and not resolved_root.is_dir():
                raise ConfigError(f"Cache root must be a directory: {resolved_root}")
            self._root: Path | None = resolved_root
        else:
            self._root = None

        if cache_dir is None:
            self._cache_dir: Path | None = None
            self._cache_path: Path | None = None
        elif self._root is not None:
            self._cache_dir = resolve_safe_path(self._root, cache_dir)
            self._cache_path = self._cache_dir / self._filename
        else:
            raw_cache_dir = _coerce_path_str(cache_dir, label="Cache directory")
            try:
                resolved_cache_dir = Path(raw_cache_dir).resolve(strict=False)
            except (OSError, RuntimeError, ValueError) as exc:
                raise ConfigError(
                    f"Failed to resolve cache directory {raw_cache_dir!r}: {exc}"
                ) from exc
            self._cache_dir = resolved_cache_dir
            self._cache_path = resolved_cache_dir / self._filename

        self._entries: dict[str, FileScanResult] = {}
        self._by_digest: dict[str, set[str]] = {}

    @property
    def cache_dir(self) -> Path | None:
        """Return the resolved cache directory, or ``None`` for in-memory mode."""
        return self._cache_dir

    @property
    def cache_path(self) -> Path | None:
        """Return the cache JSON file path, or ``None`` for in-memory mode."""
        return self._cache_path

    @property
    def root(self) -> Path | None:
        """Return the resolved project root used for relative keys, if set."""
        return self._root

    def __len__(self) -> int:
        return len(self._entries)

    @staticmethod
    def compute_blake2b(data: bytes) -> str:
        """Return the lowercase 128-character hexadecimal BLAKE2b digest for ``data``."""
        return compute_blake2b(data)

    def _reset(self) -> None:
        self._entries = {}
        self._by_digest = {}

    def _make_key_and_path(self, path: Path) -> tuple[str, Path]:
        if self._root is not None:
            resolved = resolve_safe_path(self._root, path)
            return resolved.relative_to(self._root).as_posix(), resolved
        raw = _coerce_path_str(path, label="Cached file path")
        try:
            resolved = Path(raw).resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"Failed to resolve cached file path {raw!r}: {exc}") from exc
        return resolved.as_posix(), resolved

    def _make_key(self, path: Path) -> str:
        key, _ = self._make_key_and_path(path)
        return key

    def _serialize_item_path(self, path: Path) -> str:
        return self._make_key(path)

    def _validate_result_fields(self, result: FileScanResult) -> None:
        if not _is_nonneg_int(result.mtime_ns) or not _is_nonneg_int(result.size):
            raise ValueError("FileScanResult mtime_ns and size must be non-negative integers.")
        if not isinstance(result.blake2b, str) or _HEX_DIGEST_RE.fullmatch(result.blake2b) is None:
            raise ValueError(f"Invalid BLAKE2b digest: {result.blake2b!r}")
        for cand in result.candidates:
            if not _is_valid_str_no_null(cand):
                raise ValueError(f"Invalid candidate string: {cand!r}")
        for elem in result.elements:
            if not _is_nonneg_int(elem.line):
                raise ValueError("ElementClasses line must be a non-negative integer.")
            if not _is_valid_str_no_null(elem.source_kind):
                raise ValueError(f"Invalid ElementClasses source_kind: {elem.source_kind!r}")
            for cls in elem.classes:
                if not _is_valid_str_no_null(cls):
                    raise ValueError(f"Invalid ElementClasses class string: {cls!r}")
        for finding in result.dynamic_findings:
            if not _is_nonneg_int(finding.line) or not _is_nonneg_int(finding.column):
                raise ValueError("DynamicPatternFinding line and column must be non-negative ints.")
            if not _is_valid_str_no_null(finding.snippet):
                raise ValueError(f"Invalid DynamicPatternFinding snippet: {finding.snippet!r}")
            if not _is_valid_str_no_null(finding.reason):
                raise ValueError(f"Invalid DynamicPatternFinding reason: {finding.reason!r}")

    def _store_normalized(self, key: str, normalized: FileScanResult) -> None:
        old = self._entries.get(key)
        if old is not None and old.blake2b != normalized.blake2b:
            old_bucket = self._by_digest.get(old.blake2b)
            if old_bucket is not None:
                old_bucket.discard(key)
                if not old_bucket:
                    del self._by_digest[old.blake2b]

        self._entries[key] = normalized
        self._by_digest.setdefault(normalized.blake2b, set()).add(key)

    def _get_validated(self, key: str, mtime_ns: int, size: int) -> FileScanResult | None:
        """Fast-path lookup for callers that already validated ``key`` against ``self.root``."""
        if not _is_nonneg_int(mtime_ns) or not _is_nonneg_int(size):
            return None
        entry = self._entries.get(key)
        if entry is not None and entry.mtime_ns == mtime_ns and entry.size == size:
            return entry
        return None

    def _get_by_digest_validated(self, key: str, blake2b: str) -> FileScanResult | None:
        """Fast-path digest lookup for callers that already validated ``key``."""
        if not isinstance(blake2b, str) or not blake2b:
            return None
        entry = self._entries.get(key)
        if entry is not None and entry.blake2b == blake2b:
            return entry
        return None

    def _find_by_digest_for_kind(
        self,
        blake2b: str,
        kind_fn: Callable[[Path], str],
        target_kind: str,
    ) -> FileScanResult | None:
        """Return the lexicographically smallest entry matching ``blake2b`` and source kind."""
        if not isinstance(blake2b, str) or not blake2b:
            return None
        keys = self._by_digest.get(blake2b)
        if not keys:
            return None
        for key in sorted(keys):
            entry = self._entries[key]
            if entry.blake2b == blake2b and kind_fn(entry.path) == target_kind:
                return entry
        return None

    def _put_validated(self, key: str, result: FileScanResult) -> None:
        """Fast-path store for callers that already validated ``result.path`` as ``key``."""
        self._validate_result_fields(result)
        resolved_path = result.path
        norm_elements = tuple(
            elem
            if elem.path == resolved_path
            else ElementClasses(
                path=self._make_key_and_path(elem.path)[1],
                line=elem.line,
                classes=elem.classes,
                source_kind=elem.source_kind,
            )
            for elem in result.elements
        )
        norm_findings = tuple(
            finding
            if finding.path == resolved_path
            else DynamicPatternFinding(
                path=self._make_key_and_path(finding.path)[1],
                line=finding.line,
                column=finding.column,
                snippet=finding.snippet,
                reason=finding.reason,
            )
            for finding in result.dynamic_findings
        )
        normalized = (
            result
            if norm_elements == result.elements and norm_findings == result.dynamic_findings
            else FileScanResult(
                path=resolved_path,
                candidates=result.candidates,
                elements=norm_elements,
                dynamic_findings=norm_findings,
                mtime_ns=result.mtime_ns,
                size=result.size,
                blake2b=result.blake2b,
            )
        )
        self._store_normalized(key, normalized)

    def get(self, path: Path, mtime_ns: int, size: int) -> FileScanResult | None:
        """Return a cached ``FileScanResult`` when ``path``, ``mtime_ns``, and ``size`` match."""
        if not _is_nonneg_int(mtime_ns) or not _is_nonneg_int(size):
            return None
        key = self._make_key(path)
        entry = self._entries.get(key)
        if entry is not None and entry.mtime_ns == mtime_ns and entry.size == size:
            return entry
        return None

    def get_by_digest(self, blake2b: str, *, path: Path | None = None) -> FileScanResult | None:
        """Return a cached ``FileScanResult`` matching ``blake2b``.

        When ``path`` is supplied, only the entry for that path is checked. When
        ``path`` is omitted, the lexicographically smallest matching cache key
        is returned for determinism.
        """
        if not isinstance(blake2b, str) or not blake2b:
            return None
        if path is not None:
            key = self._make_key(path)
            entry = self._entries.get(key)
            if entry is not None and entry.blake2b == blake2b:
                return entry
            return None
        keys = self._by_digest.get(blake2b)
        if not keys:
            return None
        for key in sorted(keys):
            entry = self._entries[key]
            if entry.blake2b == blake2b:
                return entry
        return None

    def put(self, result: FileScanResult) -> None:
        """Validate and store ``result`` in the cache."""
        self._validate_result_fields(result)
        key, resolved_path = self._make_key_and_path(result.path)
        path_memo: dict[Path, Path] = {result.path: resolved_path}

        def _norm_item_path(item_path: Path) -> Path:
            if item_path == result.path:
                return resolved_path
            cached = path_memo.get(item_path)
            if cached is not None:
                return cached
            resolved = self._make_key_and_path(item_path)[1]
            path_memo[item_path] = resolved
            return resolved

        norm_elements = tuple(
            ElementClasses(
                path=_norm_item_path(elem.path),
                line=elem.line,
                classes=elem.classes,
                source_kind=elem.source_kind,
            )
            for elem in result.elements
        )
        norm_findings = tuple(
            DynamicPatternFinding(
                path=_norm_item_path(finding.path),
                line=finding.line,
                column=finding.column,
                snippet=finding.snippet,
                reason=finding.reason,
            )
            for finding in result.dynamic_findings
        )
        normalized = FileScanResult(
            path=resolved_path,
            candidates=result.candidates,
            elements=norm_elements,
            dynamic_findings=norm_findings,
            mtime_ns=result.mtime_ns,
            size=result.size,
            blake2b=result.blake2b,
        )
        self._store_normalized(key, normalized)

    def invalidate(self, path: Path) -> bool:
        """Remove ``path`` from the cache and return whether an entry existed."""
        key = self._make_key(path)
        entry = self._entries.pop(key, None)
        if entry is None:
            return False
        bucket = self._by_digest.get(entry.blake2b)
        if bucket is not None:
            bucket.discard(key)
            if not bucket:
                del self._by_digest[entry.blake2b]
        return True

    def clear(self) -> None:
        """Clear all in-memory cache entries without deleting the file on disk."""
        self._reset()

    def load(self) -> None:
        """Load cached entries from disk, resetting cleanly on corrupt or missing files.

        No-op in in-memory mode (``cache_dir=None``). Raises ``ConfigError`` if
        ``cache_dir`` escapes ``root`` or if the cache file is a symlink.
        """
        if self._cache_dir is None:
            return
        if self._root is not None:
            resolve_safe_path(self._root, self._cache_dir)

        raw_cache_path = self._cache_dir / self._filename
        try:
            lst = os.lstat(raw_cache_path)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            self._reset()
            return
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ConfigError(f"Cache path must not be a symlink: {raw_cache_path}") from exc
            self._reset()
            return

        if stat.S_ISLNK(lst.st_mode):
            raise ConfigError(f"Cache path must not be a symlink: {raw_cache_path}")
        if not stat.S_ISREG(lst.st_mode):
            self._reset()
            return

        resolved_cache_path = resolve_safe_path(self._cache_dir, self._filename)
        if self._root is not None:
            resolve_safe_path(self._root, resolved_cache_path)

        flags = (
            os.O_RDONLY
            | _open_flag("O_NOFOLLOW")
            | _open_flag("O_NONBLOCK")
            | _open_flag("O_CLOEXEC")
            | _open_flag("O_BINARY")
        )
        try:
            fd = os.open(raw_cache_path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ConfigError(f"Cache path must not be a symlink: {raw_cache_path}") from exc
            self._reset()
            return

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_CACHE_BYTES:
                self._reset()
                return
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                raw_bytes = fh.read(_MAX_CACHE_BYTES + 1)
        except OSError:
            self._reset()
            return
        finally:
            if fd != -1:
                os.close(fd)

        if len(raw_bytes) > _MAX_CACHE_BYTES:
            self._reset()
            return

        try:
            text = raw_bytes.decode("utf-8")
            raw_data: object = json.loads(
                text,
                parse_constant=_reject_json_constant,
                object_pairs_hook=_reject_duplicate_json_keys,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
            self._reset()
            return

        deserialized = _deserialize_cache(raw_data, self._root)
        if deserialized is None:
            self._reset()
            return
        self._entries, self._by_digest = deserialized

    def _build_payload(self) -> bytes:
        entries_payload: dict[str, object] = {}
        path_memo: dict[Path, str] = {}

        def _fast_serialize(item_path: Path, entry_path: Path, entry_key: str) -> str:
            if item_path == entry_path:
                return entry_key
            hit = path_memo.get(item_path)
            if hit is not None:
                return hit
            serialized = self._serialize_item_path(item_path)
            path_memo[item_path] = serialized
            return serialized

        for key in sorted(self._entries):
            entry = self._entries[key]
            entry_path = entry.path
            entries_payload[key] = {
                "blake2b": entry.blake2b,
                "candidates": sorted(entry.candidates),
                "dynamic_findings": [
                    {
                        "column": finding.column,
                        "line": finding.line,
                        "path": _fast_serialize(finding.path, entry_path, key),
                        "reason": finding.reason,
                        "snippet": finding.snippet,
                    }
                    for finding in entry.dynamic_findings
                ],
                "elements": [
                    {
                        "classes": list(elem.classes),
                        "line": elem.line,
                        "path": _fast_serialize(elem.path, entry_path, key),
                        "source_kind": elem.source_kind,
                    }
                    for elem in entry.elements
                ],
                "mtime_ns": entry.mtime_ns,
                "size": entry.size,
            }
        payload: dict[str, object] = {
            "entries": entries_payload,
            "path_mode": "relative" if self._root is not None else "absolute",
            "schema_version": CACHE_SCHEMA_VERSION,
        }
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")

    def save(self) -> None:
        """Atomically persist cached entries as deterministic compact UTF-8 JSON.

        No-op in in-memory mode (``cache_dir=None``). Raises ``ConfigError`` if
        ``cache_dir`` escapes ``root``, if ``cache_path`` is a symlink, or if
        the cache path or directory has an invalid file type.
        """
        if self._cache_dir is None:
            return
        if self._root is not None:
            resolve_safe_path(self._root, self._cache_dir)

        raw_cache_path = self._cache_dir / self._filename
        if raw_cache_path.is_symlink():
            raise ConfigError(f"Cache path must not be a symlink: {raw_cache_path}")

        resolved_cache_path = resolve_safe_path(self._cache_dir, self._filename)
        if self._root is not None:
            resolve_safe_path(self._root, resolved_cache_path)

        if self._cache_dir.exists() and not self._cache_dir.is_dir():
            raise ConfigError(f"Cache directory path is not a directory: {self._cache_dir}")
        if raw_cache_path.exists() and not raw_cache_path.is_file():
            raise ConfigError(f"Cache path is not a regular file: {raw_cache_path}")

        payload = self._build_payload()
        self._cache_dir.mkdir(parents=True, exist_ok=True)

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=self._cache_dir,
                prefix=f".{self._filename}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(payload)
                tmp_file.flush()
            if raw_cache_path.is_symlink():
                raise ConfigError(f"Cache path must not be a symlink: {raw_cache_path}")
            os.replace(tmp_path, raw_cache_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)


__all__ = [
    "CACHE_SCHEMA_VERSION",
    "DEFAULT_CACHE_DIR",
    "DEFAULT_CACHE_FILENAME",
    "CandidateCache",
    "DynamicPatternFinding",
    "ElementClasses",
    "FileScanResult",
    "ScanResult",
    "compute_blake2b",
]
