"""Configuration loading, framework detection, and path-safety helpers for PyWind."""

from __future__ import annotations

import ast
import errno
import os
import re
import tomllib
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from typing import Literal, TypeAlias

from pywind.errors import ConfigError

Framework: TypeAlias = Literal["fastapi", "django", "flask", "fasthtml", "generic"]
SourceMapMode: TypeAlias = Literal[False, True, "inline"] | Path

_ALLOWED_CONFIG_KEYS: frozenset[str] = frozenset(
    {"input", "output", "sources", "minify", "sourcemap", "cache_dir"}
)
_GLOB_META_CHARS: frozenset[str] = frozenset({"*", "?", "[", "{"})
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_DEP_NAME_RE = re.compile(
    r"^[ \t]*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(?:[ \t]*(?:\Z|[<>=!~;@\[])|[ \t]+#)"
)
_POETRY_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_PEP508_NORMALIZE_RE = re.compile(r"[-_.]+")
_MAX_GLOB_BRACE_DEPTH = 32
_DOT_ZERO: frozenset[int] = frozenset({0})
_DOT_ONE: frozenset[int] = frozenset({1})
_DOT_EMPTY: frozenset[int] = frozenset()

_FRAMEWORK_PRIORITY: tuple[Framework, ...] = ("fasthtml", "django", "fastapi", "flask")
_DIST_TO_FRAMEWORK: dict[str, Framework] = {
    "python-fasthtml": "fasthtml",
    "fasthtml": "fasthtml",
    "django": "django",
    "fastapi": "fastapi",
    "flask": "flask",
}
_IMPORT_TO_FRAMEWORK: dict[str, Framework] = {
    "fasthtml": "fasthtml",
    "django": "django",
    "fastapi": "fastapi",
    "flask": "flask",
}
_AST_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        "tests",
        "venv",
    }
)
_AST_MAX_DEPTH = 4
_AST_MAX_FILES = 100
_AST_MAX_BYTES = 262_144  # 256 KiB per file


@dataclass(frozen=True, slots=True)
class PyWindConfig:
    """Resolved PyWind project configuration."""

    input: Path | None = None
    output: Path | None = None
    sources: tuple[str, ...] = ()
    minify: bool = False
    sourcemap: Literal[False, True, "inline"] | Path = False
    cache_dir: Path | None = None
    root: Path = Path(".")


def _coerce_str_path(value: str | PathLike[str], *, label: str) -> str:
    """Validate and coerce a path argument into a non-null ``str``."""
    try:
        raw = os.fspath(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{label} must be a path string or str PathLike.") from exc
    if not isinstance(raw, str):
        raise ConfigError(f"{label} must be a str path, not bytes.")
    if "\x00" in raw:
        raise ConfigError(f"{label} contains a null byte.")
    return raw


def _resolve_path_strict_loops(path: Path) -> Path:
    """Resolve ``path`` like ``resolve(strict=False)``, but still fail on symlink loops.

    On CPython 3.13+, ``Path.resolve(strict=False)`` returns unresolved symlink-loop
    paths instead of raising, whereas ``strict=True`` raises ``OSError(errno.ELOOP)``
    (and ``RuntimeError`` on CPython 3.11/3.12). Non-loop ``OSError`` failures fall
    back to ``strict=False`` to preserve missing-path, dangling-symlink,
    ``NotADirectoryError``, ``PermissionError``, and ``ENAMETOOLONG`` behavior, and a
    trailing ``os.stat`` catches loops exposed after collapsing ``..`` segments.
    """
    try:
        return path.resolve(strict=True)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise
        resolved = path.resolve(strict=False)
    try:
        os.stat(resolved)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise
    return resolved


def resolve_safe_path(base: Path, target: str | PathLike[str]) -> Path:
    """Resolve ``target`` relative to ``base`` and reject escapes outside ``base``.

    On POSIX systems ``\\`` is legally a filename character rather than a directory
    separator, so Windows-style drive prefixes (``C:\\...``), UNC paths (``\\\\server\\...``),
    and backslash ``..`` or rooted traversal (``..\\outside.css``, ``\\etc\\passwd``) are
    explicitly rejected as a cross-platform portability and security guard.
    """
    raw_base = _coerce_str_path(base, label="Base path")
    if not raw_base or not raw_base.strip():
        raise ConfigError("Base path must not be empty.")
    raw_target = _coerce_str_path(target, label="Target path")
    if not raw_target or not raw_target.strip():
        raise ConfigError("Target path must not be empty.")

    if os.name != "nt":
        if _WINDOWS_DRIVE_RE.match(raw_target):
            raise ConfigError(f"Windows drive path is not allowed: {raw_target!r}")
        if raw_target.startswith("\\\\"):
            raise ConfigError(f"UNC path is not allowed: {raw_target!r}")
    if "\\" in raw_target:
        portable = raw_target.replace("\\", "/")
        if ".." in portable.split("/") or portable.startswith("/"):
            raise ConfigError(
                f"Path uses backslash traversal or rooted backslash syntax: {raw_target!r}"
            )

    try:
        resolved_base = _resolve_path_strict_loops(Path(raw_base))
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to resolve base path {raw_base!r}: {exc}") from exc

    candidate = Path(raw_target)
    joined = candidate if candidate.is_absolute() else resolved_base / candidate
    try:
        resolved_target = _resolve_path_strict_loops(joined)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to resolve path {raw_target!r}: {exc}") from exc

    if not resolved_target.is_relative_to(resolved_base):
        raise ConfigError(
            f"Path {raw_target!r} resolves to {resolved_target}, "
            f"which escapes project root {resolved_base}."
        )
    return resolved_target


def _combine_dot_lengths(left: frozenset[int], right: frozenset[int]) -> frozenset[int]:
    """Combine possible dot-atom lengths up to 2 for parent-directory detection."""
    if not left or not right:
        return _DOT_EMPTY
    return frozenset(a + b for a in left for b in right if a + b <= 2)


def _bracket_matches_dot(body: str) -> bool:
    """Return ``True`` when a glob bracket class body can match ASCII ``'.'``.

    Handles POSIX/``fnmatch`` ``!`` negation and mirrors regex/bash ``^`` negation.
    """
    if not body:
        return False
    negated = body.startswith(("!", "^"))
    inner = body[1:] if negated else body
    matched = False
    i = 0
    n = len(inner)
    while i < n:
        if i + 2 < n and inner[i + 1] == "-":
            if ord(inner[i]) <= ord(".") <= ord(inner[i + 2]):
                matched = True
                break
            i += 3
        else:
            if inner[i] == ".":
                matched = True
                break
            i += 1
    return (not matched) if negated else matched


def _replay_braces(
    text: str,
    start: int,
    end: int,
    brace_stack: list[int],
    brace_map: dict[int, int],
) -> None:
    """Replay ``{``/``}`` over an aborted bracket span into ``brace_stack``/``brace_map``."""
    for j in range(start, end):
        ch = text[j]
        if ch == "{":
            brace_stack.append(j)
        elif ch == "}" and brace_stack:
            brace_map[brace_stack.pop()] = j


def _build_glob_match_maps(text: str) -> tuple[dict[int, int], dict[int, int]]:
    """Precompute matching ``{...}`` and ``[...]`` closing indices in O(n) time."""
    brace_map: dict[int, int] = {}
    bracket_map: dict[int, int] = {}
    brace_stack: list[int] = []
    bracket_start: int | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if bracket_start is not None:
            if ch == "/":
                # A bracket class cannot span a '/' path separator; replay any
                # braces seen since '[' so outer '{...}' pairing stays intact.
                _replay_braces(text, bracket_start + 1, i, brace_stack, brace_map)
                bracket_start = None
                i += 1
                continue
            if ch == "]":
                first_body = bracket_start + 1
                if i == first_body:
                    i += 1
                    continue
                if i == first_body + 1 and text[first_body] in ("!", "^"):
                    i += 1
                    continue
                bracket_map[bracket_start] = i
                bracket_start = None
            i += 1
            continue
        if ch == "[":
            bracket_start = i
        elif ch == "{":
            brace_stack.append(i)
        elif ch == "}" and brace_stack:
            brace_map[brace_stack.pop()] = i
        i += 1

    if bracket_start is not None:
        # Unclosed '[' has no valid closing ']' after it, so scan the tail once
        # for balanced '{...}' without losing outer brace pairing.
        _replay_braces(text, bracket_start + 1, n, brace_stack, brace_map)

    return brace_map, bracket_map


def _split_top_level(
    text: str,
    start: int,
    end: int,
    sep: str,
    brace_map: dict[int, int],
    bracket_map: dict[int, int],
) -> list[tuple[int, int]]:
    """Return ``(start, end)`` spans splitting ``text[start:end]`` on ``sep`` outside groups."""
    parts: list[tuple[int, int]] = []
    part_start = start
    i = start
    while i < end:
        ch = text[i]
        if ch == "[":
            close = bracket_map.get(i)
            if close is not None and close < end:
                i = close + 1
                continue
        elif ch == "{":
            close = brace_map.get(i)
            if close is not None and close < end:
                i = close + 1
                continue
        elif ch == sep:
            parts.append((part_start, i))
            part_start = i + 1
        i += 1
    parts.append((part_start, end))
    return parts


def _validate_brace_alt_guards(alt: str, raw_pattern: str) -> None:
    """Reject UNC, Windows-drive, or rooted brace alternatives."""
    if os.name != "nt":
        if alt.startswith("//"):
            raise ConfigError(
                f"UNC path in source glob brace alternative is not allowed: {raw_pattern!r}"
            )
        if _WINDOWS_DRIVE_RE.match(alt):
            raise ConfigError(
                f"Windows drive path in source glob brace alternative is not allowed: "
                f"{raw_pattern!r}"
            )
    if alt.startswith("/"):
        raise ConfigError(f"Source glob brace alternative must not be rooted: {raw_pattern!r}")


def _segment_dot_lengths(
    text: str,
    start: int,
    end: int,
    brace_map: dict[int, int],
    bracket_map: dict[int, int],
    raw_pattern: str,
    depth: int = 0,
) -> frozenset[int]:
    """Validate brace/bracket traversal inside a slash-free segment and return dot lengths."""
    if depth > _MAX_GLOB_BRACE_DEPTH:
        raise ConfigError(f"Source glob brace nesting is too deep: {raw_pattern!r}")

    current: frozenset[int] = _DOT_ZERO
    i = start
    while i < end:
        ch = text[i]
        if ch == ".":
            current = _combine_dot_lengths(current, _DOT_ONE)
            i += 1
        elif ch == "[":
            close = bracket_map.get(i)
            if close is not None and close < end:
                atom = _DOT_ONE if _bracket_matches_dot(text[i + 1 : close]) else _DOT_EMPTY
                current = _combine_dot_lengths(current, atom)
                i = close + 1
            else:
                current = _DOT_EMPTY
                i += 1
        elif ch == "{":
            close = brace_map.get(i)
            if close is not None and close < end:
                alt_spans = _split_top_level(text, i + 1, close, ",", brace_map, bracket_map)
                next_current: set[int] = set()
                for alt_start, alt_end in alt_spans:
                    _validate_brace_alt_guards(text[alt_start:alt_end], raw_pattern)
                    alt_segs = _split_top_level(
                        text, alt_start, alt_end, "/", brace_map, bracket_map
                    )
                    if len(alt_segs) == 1:
                        alt_dots = _segment_dot_lengths(
                            text,
                            alt_segs[0][0],
                            alt_segs[0][1],
                            brace_map,
                            bracket_map,
                            raw_pattern,
                            depth + 1,
                        )
                        next_current.update(_combine_dot_lengths(current, alt_dots))
                    else:
                        first_dots = _segment_dot_lengths(
                            text,
                            alt_segs[0][0],
                            alt_segs[0][1],
                            brace_map,
                            bracket_map,
                            raw_pattern,
                            depth + 1,
                        )
                        if 2 in _combine_dot_lengths(current, first_dots):
                            raise ConfigError(
                                f"Source glob pattern must not contain '..' traversal: "
                                f"{raw_pattern!r}"
                            )
                        for mid_start, mid_end in alt_segs[1:-1]:
                            _segment_dot_lengths(
                                text,
                                mid_start,
                                mid_end,
                                brace_map,
                                bracket_map,
                                raw_pattern,
                                depth + 1,
                            )
                        last_dots = _segment_dot_lengths(
                            text,
                            alt_segs[-1][0],
                            alt_segs[-1][1],
                            brace_map,
                            bracket_map,
                            raw_pattern,
                            depth + 1,
                        )
                        next_current.update(last_dots)
                current = frozenset(next_current)
                i = close + 1
            else:
                current = _DOT_EMPTY
                i += 1
        else:
            current = _DOT_EMPTY
            i += 1

    if 2 in current:
        raise ConfigError(f"Source glob pattern must not contain '..' traversal: {raw_pattern!r}")
    return current


def _validate_source_pattern(pattern: object, resolved_root: Path) -> str:
    """Validate a ``[tool.pywind].sources`` glob pattern against ``resolved_root``."""
    if not isinstance(pattern, str):
        raise ConfigError("[tool.pywind].sources entries must be strings.")
    if "\x00" in pattern:
        raise ConfigError("Source glob pattern contains a null byte.")
    if not pattern.strip():
        raise ConfigError("Source glob pattern must not be empty.")

    if os.name != "nt":
        if _WINDOWS_DRIVE_RE.match(pattern):
            raise ConfigError(f"Windows drive source pattern is not allowed: {pattern!r}")
        if pattern.startswith("\\\\"):
            raise ConfigError(f"UNC source pattern is not allowed: {pattern!r}")

    portable = pattern.replace("\\", "/")
    brace_map, bracket_map = _build_glob_match_maps(portable)
    part_spans = _split_top_level(portable, 0, len(portable), "/", brace_map, bracket_map)
    for part_start, part_end in part_spans:
        _segment_dot_lengths(portable, part_start, part_end, brace_map, bracket_map, pattern)
    if "\\" in pattern and portable.startswith("/"):
        raise ConfigError(f"Source glob pattern uses rooted backslash syntax: {pattern!r}")

    parts = [portable[part_start:part_end] for part_start, part_end in part_spans]
    prefix_parts: list[str] = []
    for part in parts:
        if any(ch in _GLOB_META_CHARS for ch in part):
            break
        prefix_parts.append(part)

    if Path(pattern).is_absolute() or portable.startswith("/"):
        prefix = "/".join(prefix_parts) or "/"
        resolve_safe_path(resolved_root, prefix)
    else:
        prefix = "/".join(prefix_parts)
        if prefix:
            resolve_safe_path(resolved_root, prefix)

    return pattern


def _parse_optional_path(
    table: dict[str, object],
    key: str,
    resolved_root: Path,
) -> Path | None:
    """Parse an optional path field from ``[tool.pywind]`` safely."""
    if key not in table:
        return None
    val = table[key]
    if not isinstance(val, str):
        raise ConfigError(f"[tool.pywind].{key} must be a string.")
    if not val.strip():
        raise ConfigError(f"[tool.pywind].{key} must not be empty.")
    return resolve_safe_path(resolved_root, val)


def _parse_sourcemap(raw_sm: object, resolved_root: Path) -> SourceMapMode:
    """Parse and validate ``[tool.pywind].sourcemap``."""
    if isinstance(raw_sm, bool):
        return raw_sm
    if isinstance(raw_sm, str):
        if not raw_sm.strip():
            raise ConfigError("[tool.pywind].sourcemap must not be empty.")
        if raw_sm == "inline":
            return "inline"
        sm_norm = raw_sm.strip().lower()
        if sm_norm in {"true", "false"} or sm_norm == "inline":
            raise ConfigError(
                "[tool.pywind].sourcemap must be a TOML boolean, exact 'inline', or a file path, "
                f"not string {raw_sm!r}."
            )
        return resolve_safe_path(resolved_root, raw_sm)
    raise ConfigError("[tool.pywind].sourcemap must be a boolean, 'inline', or a file path string.")


def load_config(
    root: str | PathLike[str] | None = None,
    pyproject_path: str | PathLike[str] | None = None,
) -> PyWindConfig:
    """Load and validate ``[tool.pywind]`` from ``pyproject.toml``."""
    if root is None:
        resolved_root = _resolve_path_strict_loops(Path.cwd())
    else:
        raw_root = _coerce_str_path(root, label="root")
        if not raw_root or not raw_root.strip():
            raise ConfigError("Project root must not be empty.")
        try:
            resolved_root = _resolve_path_strict_loops(Path(raw_root))
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"Failed to resolve project root {raw_root!r}: {exc}") from exc

    if resolved_root.exists() and not resolved_root.is_dir():
        raise ConfigError(f"Project root is not a directory: {resolved_root}")

    if pyproject_path is None:
        cfg_path = resolved_root / "pyproject.toml"
        if not cfg_path.exists() and not cfg_path.is_symlink():
            return PyWindConfig(root=resolved_root)
        if cfg_path.is_symlink() and not cfg_path.exists():
            raise ConfigError(f"Config symlink is broken or unreadable: {cfg_path}")
        try:
            resolved_cfg = _resolve_path_strict_loops(cfg_path)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"Failed to resolve config path {cfg_path}: {exc}") from exc
        if not resolved_cfg.is_relative_to(resolved_root):
            raise ConfigError(
                f"Default config path {cfg_path} resolves to {resolved_cfg}, "
                f"which escapes project root {resolved_root}."
            )
    else:
        raw_cfg = _coerce_str_path(pyproject_path, label="pyproject_path")
        if not raw_cfg.strip():
            raise ConfigError("pyproject_path must not be empty.")
        candidate_cfg = Path(raw_cfg)
        cfg_path = candidate_cfg if candidate_cfg.is_absolute() else resolved_root / candidate_cfg
        if not cfg_path.exists():
            raise ConfigError(f"Config file not found: {cfg_path}")

    if not cfg_path.is_file():
        raise ConfigError(f"Config path is not a file: {cfg_path}")

    try:
        with cfg_path.open("rb") as fh:
            data = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {cfg_path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"Invalid UTF-8 in {cfg_path}: {exc}") from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to read {cfg_path}: {exc}") from exc

    tool = data.get("tool")
    if tool is None:
        return PyWindConfig(root=resolved_root)
    if not isinstance(tool, dict):
        raise ConfigError("[tool] in pyproject.toml must be a table.")

    table = tool.get("pywind")
    if table is None:
        return PyWindConfig(root=resolved_root)
    if not isinstance(table, dict):
        raise ConfigError("[tool.pywind] in pyproject.toml must be a table.")

    unknown = sorted(k for k in table if k not in _ALLOWED_CONFIG_KEYS)
    if unknown:
        allowed = ", ".join(sorted(_ALLOWED_CONFIG_KEYS))
        raise ConfigError(
            f"Unknown [tool.pywind] key(s): {', '.join(unknown)}. Allowed keys: {allowed}."
        )

    input_path = _parse_optional_path(table, "input", resolved_root)
    output_path = _parse_optional_path(table, "output", resolved_root)
    cache_dir = _parse_optional_path(table, "cache_dir", resolved_root)

    minify = False
    if "minify" in table:
        raw_minify = table["minify"]
        if not isinstance(raw_minify, bool):
            raise ConfigError("[tool.pywind].minify must be a boolean.")
        minify = raw_minify

    sourcemap: SourceMapMode = False
    if "sourcemap" in table:
        sourcemap = _parse_sourcemap(table["sourcemap"], resolved_root)

    sources: tuple[str, ...] = ()
    if "sources" in table:
        raw_sources = table["sources"]
        if not isinstance(raw_sources, list):
            raise ConfigError("[tool.pywind].sources must be a list of strings.")
        sources = tuple(_validate_source_pattern(item, resolved_root) for item in raw_sources)

    return PyWindConfig(
        input=input_path,
        output=output_path,
        sources=sources,
        minify=minify,
        sourcemap=sourcemap,
        cache_dir=cache_dir,
        root=resolved_root,
    )


def _normalize_dist_name(name: str) -> str:
    """Normalize a Python distribution name per PEP 503."""
    return _PEP508_NORMALIZE_RE.sub("-", name).lower()


def _extract_framework_from_spec(spec: str) -> Framework | None:
    """Extract a matching framework identifier from a PEP 508 requirement string."""
    if "\x00" in spec:
        return None
    match = _DEP_NAME_RE.match(spec)
    if match is None:
        return None
    return _DIST_TO_FRAMEWORK.get(_normalize_dist_name(match.group(1)))


def _pick_framework(found: set[Framework]) -> Framework | None:
    """Select the highest-priority framework from a set of detected matches."""
    for candidate in _FRAMEWORK_PRIORITY:
        if candidate in found:
            return candidate
    return None


def _detect_pyproject_deps(root_path: Path) -> tuple[set[Framework], set[Framework]]:
    """Inspect ``pyproject.toml`` for primary and optional framework dependencies."""
    primary: set[Framework] = set()
    optional: set[Framework] = set()
    pyproj = root_path / "pyproject.toml"
    try:
        if not _resolve_path_strict_loops(pyproj).is_relative_to(root_path) or not pyproj.is_file():
            return primary, optional
        with pyproj.open("rb") as fh:
            data = tomllib.load(fh)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError, RuntimeError, ValueError):
        return primary, optional

    project = data.get("project")
    if isinstance(project, dict):
        deps = project.get("dependencies")
        if isinstance(deps, list):
            for item in deps:
                if isinstance(item, str) and (fw := _extract_framework_from_spec(item)):
                    primary.add(fw)

        opt_deps = project.get("optional-dependencies")
        if isinstance(opt_deps, dict):
            for group in opt_deps.values():
                if isinstance(group, list):
                    for item in group:
                        if isinstance(item, str) and (fw := _extract_framework_from_spec(item)):
                            optional.add(fw)

    tool = data.get("tool")
    if isinstance(tool, dict):
        poetry = tool.get("poetry")
        if isinstance(poetry, dict):
            poetry_deps = poetry.get("dependencies")
            if isinstance(poetry_deps, dict):
                for key in poetry_deps:
                    if not isinstance(key, str) or not _POETRY_NAME_RE.fullmatch(key):
                        continue
                    normalized = _normalize_dist_name(key)
                    if normalized == "python":
                        continue
                    if fw := _DIST_TO_FRAMEWORK.get(normalized):
                        primary.add(fw)

    dep_groups = data.get("dependency-groups")
    if isinstance(dep_groups, dict):
        for group in dep_groups.values():
            if isinstance(group, list):
                for item in group:
                    if isinstance(item, str) and (fw := _extract_framework_from_spec(item)):
                        optional.add(fw)

    return primary, optional


def _detect_requirements_deps(root_path: Path) -> set[Framework]:
    """Inspect ``requirements*.txt`` and ``requirements/*.txt`` for frameworks."""
    found: set[Framework] = set()
    req_files = sorted(root_path.glob("requirements*.txt"))
    req_dir = root_path / "requirements"
    try:
        if _resolve_path_strict_loops(req_dir).is_relative_to(root_path) and req_dir.is_dir():
            req_files.extend(sorted(req_dir.glob("*.txt")))
    except (OSError, RuntimeError, ValueError):
        pass

    for req_file in req_files:
        try:
            if not _resolve_path_strict_loops(req_file).is_relative_to(root_path):
                continue
            if not req_file.is_file():
                continue
            text = req_file.read_bytes().decode("utf-8-sig")
        except (OSError, RuntimeError, UnicodeDecodeError, ValueError):
            continue

        for line in text.splitlines():
            if "\x00" in line:
                continue
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped.startswith("-"):
                continue
            if fw := _extract_framework_from_spec(stripped):
                found.add(fw)

    return found


def _has_manage_py(root_path: Path) -> bool:
    """Return ``True`` when a safe ``manage.py`` file exists at ``root_path``."""
    manage_py = root_path / "manage.py"
    try:
        return (
            _resolve_path_strict_loops(manage_py).is_relative_to(root_path) and manage_py.is_file()
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _extract_frameworks_from_ast(tree: ast.AST) -> set[Framework]:
    """Extract absolute top-level framework imports from a parsed Python AST."""
    found: set[Framework] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                if fw := _IMPORT_TO_FRAMEWORK.get(top):
                    found.add(fw)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            top = node.module.split(".", 1)[0]
            if fw := _IMPORT_TO_FRAMEWORK.get(top):
                found.add(fw)
    return found


def _detect_ast_imports(root_path: Path) -> set[Framework]:
    """Run a bounded AST scan for top-level framework imports under ``root_path``."""
    found: set[Framework] = set()
    files_scanned = 0

    for dirpath, dirnames, filenames in os.walk(root_path, topdown=True, followlinks=False):
        dirnames.sort()
        filenames.sort()
        depth = len(Path(dirpath).relative_to(root_path).parts)
        if depth >= _AST_MAX_DEPTH:
            dirnames[:] = []
        else:
            dirnames[:] = [
                name
                for name in dirnames
                if name not in _AST_SKIP_DIRS and not name.endswith(".egg-info")
            ]

        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            if files_scanned >= _AST_MAX_FILES:
                return found

            fpath = Path(dirpath) / fname
            try:
                if not _resolve_path_strict_loops(fpath).is_relative_to(root_path):
                    continue
                if not fpath.is_file():
                    continue
                if fpath.stat().st_size > _AST_MAX_BYTES:
                    continue
                files_scanned += 1
                source = fpath.read_bytes().decode("utf-8-sig")
                tree = ast.parse(source, filename=str(fpath))
            except (OSError, RuntimeError, UnicodeDecodeError, SyntaxError, ValueError):
                continue

            found.update(_extract_frameworks_from_ast(tree))

    return found


def detect_framework(root: str | PathLike[str]) -> Framework:
    """Detect the primary Python web framework used in ``root``.

    Detection precedence:
    1. ``pyproject.toml`` primary dependencies (``[project.dependencies]``,
       ``[tool.poetry.dependencies]``)
    2. ``requirements*.txt`` and ``requirements/*.txt``
    3. ``manage.py`` presence (Django)
    4. Bounded Python AST import scan
    5. ``pyproject.toml`` optional/dev dependencies (``[project.optional-dependencies]``,
       ``[dependency-groups]``)
    6. Fallback: ``"generic"``
    """
    raw_root = _coerce_str_path(root, label="root")
    try:
        root_path = _resolve_path_strict_loops(Path(raw_root))
    except (OSError, RuntimeError, ValueError):
        return "generic"

    if not root_path.is_dir():
        return "generic"

    primary_deps, optional_deps = _detect_pyproject_deps(root_path)
    if (detected := _pick_framework(primary_deps)) is not None:
        return detected

    if (detected := _pick_framework(_detect_requirements_deps(root_path))) is not None:
        return detected

    if _has_manage_py(root_path):
        return "django"

    if (detected := _pick_framework(_detect_ast_imports(root_path))) is not None:
        return detected

    if (detected := _pick_framework(optional_deps)) is not None:
        return detected

    return "generic"


__all__ = [
    "Framework",
    "PyWindConfig",
    "SourceMapMode",
    "detect_framework",
    "load_config",
    "resolve_safe_path",
]
