"""Pass 1 source scanner: glob resolution, markup/Markdown lexers, and Python AST extraction.

Extracts deduplicated utility candidates, element-scoped class lists (for same-element
conflict checks), and dynamic interpolation findings (for ``pywind doctor``) across
HTML, Jinja, SVG, XML, Markdown/MDX, plain text, and Python files.

Note:
    Python AST ``column`` values follow CPython's ``node.col_offset + 1`` convention
    (1-indexed UTF-8 byte offset), which equals the character column on ASCII lines.
"""

from __future__ import annotations

import ast
import bisect
import errno
import html
import os
import re
import stat
import string
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from os import PathLike
from pathlib import Path
from typing import TypeAlias

from pywind.cache import (
    CandidateCache,
    DynamicPatternFinding,
    ElementClasses,
    FileScanResult,
    ScanResult,
    compute_blake2b,
)
from pywind.config import resolve_safe_path
from pywind.errors import ConfigError

# ---------------------------------------------------------------------------
# Resource bounds & shared constants
# ---------------------------------------------------------------------------

_MAX_PATTERN_LEN = 4096
_MAX_BRACE_DEPTH = 32
_MAX_BRACE_EXPANSIONS = 1024
_MAX_EXPANDED_PATTERN_LEN = 4096
_MAX_FILE_BYTES = 16 * 1024 * 1024
_MAX_CANDIDATE_LEN = 512
_MAX_JINJA_NESTING = 64
_MAX_JS_NESTING = 64
_MAX_BRANCH_COMBOS = 16
_MAX_SNIPPET_LEN = 120
_MAX_AST_DEPTH = 256

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_NEWLINE_RE = re.compile(r"\r\n|\r|\n")
_GLOB_META_CHARS: frozenset[str] = frozenset({"*", "?", "[", "{"})
_DEFAULT_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".mypy_cache",
        ".pytest_cache",
        ".pywind_cache",
        ".ruff_cache",
        ".svn",
        ".tox",
        ".venv",
        "__pycache__",
        "node_modules",
        "venv",
    }
)
_DEFAULT_SCAN_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".htm",
        ".html",
        ".j2",
        ".jinja",
        ".jinja2",
        ".md",
        ".mdx",
        ".py",
        ".pyi",
        ".pyw",
        ".rst",
        ".svg",
        ".txt",
        ".xhtml",
        ".xml",
    }
)
_BOUND_CLASS_ATTRS: frozenset[str] = frozenset({":class", "x-bind:class", "v-bind:class"})
_MD_EXTRA_ATTRS: frozenset[str] = frozenset({"cls", "classname"})
_HTML_KINDS: frozenset[str] = frozenset({"html", "htm", "xhtml"})
_JINJA_KINDS: frozenset[str] = frozenset({"jinja", "jinja2", "j2"})
_XML_KINDS: frozenset[str] = frozenset({"svg", "xml"})
_MD_KINDS: frozenset[str] = frozenset({"md", "markdown", "mdx"})
_TEXT_KINDS: frozenset[str] = frozenset({"txt", "text", "rst"})
_PY_KINDS: frozenset[str] = frozenset({"py", "python", "pyi", "pyw"})

_MARKUP_FENCE_LANGS: frozenset[str] = frozenset(
    {
        "astro",
        "htm",
        "html",
        "j2",
        "jinja",
        "jinja2",
        "jsx",
        "mdx",
        "svelte",
        "svg",
        "tsx",
        "vue",
        "xml",
    }
)
_PY_FENCE_LANGS: frozenset[str] = frozenset({"py", "pycon", "python"})

_FORBIDDEN_CANDIDATE_CHARS: frozenset[str] = frozenset({"{", "}", ";", "<", "`"})
_FORBIDDEN_TEMPLATE_DELIMS: tuple[str, ...] = (
    "{{",
    "}}",
    "{%",
    "%}",
    "{#",
    "#}",
    "${",
    "<%",
    "%>",
    "<?",
    "?>",
    "<!--",
    "-->",
)
_FORBIDDEN_OUTSIDE_BRACKET_CHARS: frozenset[str] = frozenset(
    {"'", '"', ">", "=", "?", "+", "|", "^", "~", "$", "\\", "%", "&"}
)
_LEADING_BAD_CHARS: frozenset[str] = frozenset({":", "/", ",", "=", ".", "#", "("})
_TRAILING_BAD_CHARS: frozenset[str] = frozenset({":", "/", ",", "="})
_GLUE_CONNECTORS: frozenset[str] = frozenset({"-", ":", "/", "[", "("})

_DYNAMIC_REASON_JINJA = (
    "Dynamic Jinja interpolation splits a utility class token; static scanning cannot infer "
    'runtime values. Use a literal lookup dict or safelist values via @source inline("...").'
)
_DYNAMIC_REASON_JS = (
    "Dynamic JavaScript expression splits a utility class token; static scanning cannot infer "
    'runtime values. Use a literal lookup dict or safelist values via @source inline("...").'
)
_DYNAMIC_REASON_FSTRING = (
    "Dynamic f-string splits a utility class token; static scanning cannot infer runtime values. "
    'Use a literal lookup dict (e.g. COLORS = {"ok": "bg-emerald-700"}) or safelist values '
    'via @source inline("...").'
)
_DYNAMIC_REASON_FORMAT = (
    "Dynamic str.format() expression splits a utility class token; static scanning cannot infer "
    'runtime values. Use a literal lookup dict or safelist values via @source inline("...").'
)
_DYNAMIC_REASON_MOD = (
    "Dynamic %-formatting expression splits a utility class token; static scanning cannot infer "
    'runtime values. Use a literal lookup dict or safelist values via @source inline("...").'
)
_DYNAMIC_REASON_ADD = (
    "Dynamic string concatenation splits a utility class token; static scanning cannot infer "
    'runtime values. Use a literal lookup dict or safelist values via @source inline("...").'
)


def infer_source_kind(path: Path) -> str:
    """Return the canonical scanner kind inferred from ``path``'s file extension."""
    suffix = path.suffix.lower()
    if suffix in (".py", ".pyi", ".pyw"):
        return "py"
    if suffix in (".jinja", ".jinja2", ".j2"):
        return "jinja"
    if suffix == ".mdx":
        return "mdx"
    if suffix in (".md", ".markdown"):
        return "md"
    if suffix == ".svg":
        return "svg"
    if suffix == ".xml":
        return "xml"
    if suffix in (".txt", ".rst"):
        return "txt"
    return "html"


# ---------------------------------------------------------------------------
# Path validation, brace expansion, linear glob matcher & safe traversal
# ---------------------------------------------------------------------------


def _coerce_str_path(value: str | PathLike[str], *, label: str) -> str:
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


def _check_cross_platform_path(raw: str, *, label: str) -> None:
    """Reject Windows drive, UNC, and backslash traversal syntax on POSIX."""
    if os.name != "nt":
        if _WINDOWS_DRIVE_RE.match(raw):
            raise ConfigError(f"{label} must not use a Windows drive prefix: {raw!r}")
        if raw.startswith("\\\\"):
            raise ConfigError(f"{label} must not use a UNC path: {raw!r}")
    if "\\" in raw:
        portable = raw.replace("\\", "/")
        if ".." in portable.split("/") or portable.startswith("/"):
            raise ConfigError(
                f"{label} uses backslash traversal or rooted backslash syntax: {raw!r}"
            )


def resolve_source_path(base: Path, target: str | PathLike[str], root: Path) -> Path:
    """Resolve ``target`` relative to ``base`` while confining the result within ``root``.

    Intended for CSS ``@source`` paths resolved relative to ``input_css.parent`` while
    preventing escapes outside the project root. Cross-platform drive, UNC, and backslash
    traversal checks execute on raw ``target`` before joining onto ``base``.
    """
    raw_target = _coerce_str_path(target, label="Source target")
    _check_cross_platform_path(raw_target, label="Source target")
    resolved_root = resolve_safe_path(root, ".")
    resolved_base = resolve_safe_path(resolved_root, base)
    target_path = Path(raw_target)
    candidate = target_path if target_path.is_absolute() else resolved_base / target_path
    return resolve_safe_path(resolved_root, candidate)


@dataclass(frozen=True, slots=True)
class _BraceGroup:
    alternatives: tuple[tuple[_BraceNode, ...], ...]


_BraceNode: TypeAlias = str | _BraceGroup


def _append_brace_node(seq: list[_BraceNode], node: _BraceNode) -> None:
    if isinstance(node, str) and seq and isinstance(seq[-1], str):
        seq[-1] += node
    elif node != "":
        seq.append(node)


def _expand_brace_seq(
    seq: Sequence[_BraceNode],
    *,
    collapse_leading_slash: bool = False,
) -> list[str]:
    acc: list[tuple[str, bool]] = [("", False)]
    for node in seq:
        if isinstance(node, _BraceGroup):
            is_group = True
            opts = _expand_brace_group(node)
        else:
            is_group = False
            opts = [node]
        if len(acc) * len(opts) > _MAX_BRACE_EXPANSIONS:
            raise ConfigError("Glob brace expansion exceeds maximum allowed combinations.")
        next_acc: list[tuple[str, bool]] = []
        for prefix, from_empty_brace in acc:
            for opt in opts:
                if (
                    collapse_leading_slash
                    and not is_group
                    and from_empty_brace
                    and opt.startswith("/")
                ):
                    eff_opt = opt.lstrip("/")
                    next_from_empty = not prefix and not eff_opt
                else:
                    eff_opt = opt
                    next_from_empty = (
                        collapse_leading_slash and prefix == "" and is_group and eff_opt == ""
                    )
                if len(prefix) + len(eff_opt) > _MAX_EXPANDED_PATTERN_LEN:
                    raise ConfigError("Expanded glob pattern exceeds maximum allowed length.")
                next_acc.append((prefix + eff_opt, next_from_empty))
        acc = next_acc
    return [item for item, _ in acc]


def _expand_brace_group(group: _BraceGroup) -> list[str]:
    seen: dict[str, None] = {}
    for alt in group.alternatives:
        for item in _expand_brace_seq(alt):
            seen[item] = None
            if len(seen) > _MAX_BRACE_EXPANSIONS:
                raise ConfigError("Glob brace expansion exceeds maximum allowed combinations.")
    return list(seen)


def _expand_braces(pattern: str) -> list[str]:
    """Expand bash-style ``{a,b}`` braces in pure Python without invoking a shell.

    Bracket ``[`` characters are intentionally ignored so malformed patterns such as
    ``templates/{a[b,../d}`` cannot hide ``..`` traversal inside an unclosed class.
    """
    if len(pattern) > _MAX_PATTERN_LEN:
        raise ConfigError(f"Glob pattern exceeds maximum length ({_MAX_PATTERN_LEN}).")
    if "{" not in pattern:
        return [pattern]

    root: list[_BraceNode] = []
    stack: list[list[list[_BraceNode]]] = []
    for ch in pattern:
        target = stack[-1][-1] if stack else root
        if ch == "{":
            if len(stack) >= _MAX_BRACE_DEPTH:
                raise ConfigError(f"Glob brace nesting exceeds maximum depth ({_MAX_BRACE_DEPTH}).")
            stack.append([[]])
        elif ch == "," and stack:
            stack[-1].append([])
        elif ch == "}" and stack:
            alts = stack.pop()
            parent = stack[-1][-1] if stack else root
            if len(alts) == 1:
                _append_brace_node(parent, "{")
                for node in alts[0]:
                    _append_brace_node(parent, node)
                _append_brace_node(parent, "}")
            else:
                _append_brace_node(
                    parent,
                    _BraceGroup(tuple(tuple(alt) for alt in alts)),
                )
        else:
            _append_brace_node(target, ch)

    while stack:
        alts = stack.pop()
        parent = stack[-1][-1] if stack else root
        _append_brace_node(parent, "{")
        for idx, alt in enumerate(alts):
            if idx > 0:
                _append_brace_node(parent, ",")
            for node in alt:
                _append_brace_node(parent, node)

    return _expand_brace_seq(root, collapse_leading_slash=True)


class _StarAtom:
    __slots__ = ()


class _AnyAtom:
    __slots__ = ()


@dataclass(frozen=True, slots=True)
class _CharClassAtom:
    negated: bool
    singles: frozenset[str]
    ranges: tuple[tuple[str, str], ...]

    def matches(self, ch: str) -> bool:
        hit = ch in self.singles
        if not hit:
            for lo, hi in self.ranges:
                if lo <= ch <= hi:
                    hit = True
                    break
        return (not hit) if self.negated else hit


_STAR_ATOM = _StarAtom()
_ANY_ATOM = _AnyAtom()
_Atom: TypeAlias = _StarAtom | _AnyAtom | _CharClassAtom | str


def _parse_segment_atoms(segment: str) -> tuple[_Atom, ...]:
    """Compile a slash-free glob segment into linear-time matcher atoms.

    Negation (``!`` or ``^``) is always parsed before character ranges, eliminating
    the ``fnmatch`` reversed-range-before-``!`` quirk.
    """
    atoms: list[_Atom] = []
    i = 0
    n = len(segment)
    last_rbracket = segment.rfind("]")
    while i < n:
        ch = segment[i]
        if ch == "*":
            if not atoms or not isinstance(atoms[-1], _StarAtom):
                atoms.append(_STAR_ATOM)
            i += 1
        elif ch == "?":
            atoms.append(_ANY_ATOM)
            i += 1
        elif ch == "[" and i < last_rbracket:
            j = i + 1
            negated = False
            if j < n and segment[j] in ("!", "^"):
                negated = True
                j += 1
            if j >= last_rbracket:
                atoms.append("[")
                i += 1
                continue
            singles: set[str] = set()
            ranges: list[tuple[str, str]] = []
            first = True
            closed = False
            while j < n:
                if segment[j] == "]" and not first:
                    closed = True
                    j += 1
                    break
                first = False
                if j + 2 < n and segment[j + 1] == "-" and segment[j + 2] != "]":
                    ranges.append((segment[j], segment[j + 2]))
                    j += 3
                else:
                    singles.add(segment[j])
                    j += 1
            if closed:
                atoms.append(_CharClassAtom(negated, frozenset(singles), tuple(ranges)))
                i = j
            else:
                atoms.append("[")
                i += 1
        else:
            atoms.append(ch)
            i += 1
    return tuple(atoms)


def _match_atom(atom: _Atom, ch: str) -> bool:
    if isinstance(atom, _AnyAtom):
        return True
    if isinstance(atom, _CharClassAtom):
        return atom.matches(ch)
    if isinstance(atom, str):
        return atom == ch
    return False


def _match_segment(atoms: tuple[_Atom, ...], text: str) -> bool:
    """Match a single path segment using a non-backtracking two-pointer algorithm."""
    pi = 0
    si = 0
    star_pi = -1
    star_si = -1
    plen = len(atoms)
    slen = len(text)
    while si < slen:
        if pi < plen and isinstance(atoms[pi], _StarAtom):
            star_pi = pi
            star_si = si
            pi += 1
        elif pi < plen and _match_atom(atoms[pi], text[si]):
            pi += 1
            si += 1
        elif star_pi != -1:
            pi = star_pi + 1
            star_si += 1
            si = star_si
        else:
            return False
    while pi < plen and isinstance(atoms[pi], _StarAtom):
        pi += 1
    return pi == plen


def _collapse_dstar(segments: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for seg in segments:
        if seg == "**" and out and out[-1] == "**":
            continue
        out.append(seg)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class _CompiledPattern:
    tail_segs: tuple[str, ...]
    tail_atoms: tuple[tuple[_Atom, ...] | None, ...]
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
                if atoms is not None and _match_segment(atoms, path_segs[si]):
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


def _compile_tail(
    tail_segs: Sequence[str],
    *,
    ext_filter: frozenset[str] | None = None,
) -> _CompiledPattern:
    collapsed = _collapse_dstar(tail_segs)
    atoms: tuple[tuple[_Atom, ...] | None, ...] = tuple(
        None if seg == "**" else _parse_segment_atoms(seg) for seg in collapsed
    )
    first_dstar = collapsed.index("**") if "**" in collapsed else len(collapsed) + 1
    return _CompiledPattern(collapsed, atoms, first_dstar, ext_filter)


def _has_glob_meta(segment: str) -> bool:
    return any(ch in _GLOB_META_CHARS for ch in segment)


def _validate_and_split_pattern(
    expanded: str,
    resolved_root: Path,
    *,
    label: str,
) -> tuple[Path, tuple[str, ...], tuple[str, ...]]:
    """Validate an expanded glob pattern and split it into ``(prefix_path, prefix_segs, tail)``."""
    if not expanded or not expanded.strip():
        raise ConfigError(f"{label} must not be empty.")
    if "\x00" in expanded:
        raise ConfigError(f"{label} contains a null byte.")
    _check_cross_platform_path(expanded, label=label)

    portable = expanded.replace("\\", "/")
    if ".." in portable.split("/"):
        raise ConfigError(f"{label} must not contain '..' segments: {expanded!r}")

    is_abs = Path(expanded).is_absolute()
    if is_abs:
        abs_parts = Path(expanded).parts
        split_idx = 0
        for idx, part in enumerate(abs_parts):
            if idx == 0:
                split_idx = 1
                continue
            if _has_glob_meta(part):
                break
            split_idx = idx + 1
        static_path = Path(*abs_parts[:split_idx])
        tail = tuple(seg for seg in abs_parts[split_idx:] if seg not in ("", "."))
        resolved_prefix = resolve_safe_path(resolved_root, static_path)
        rel_prefix = resolved_prefix.relative_to(resolved_root)
        prefix_segs = tuple(seg for seg in rel_prefix.parts if seg not in ("", "."))
        return resolved_prefix, prefix_segs, tail

    raw_segs = [seg for seg in portable.split("/") if seg not in ("", ".")]
    split_idx = 0
    for seg in raw_segs:
        if _has_glob_meta(seg):
            break
        split_idx += 1
    prefix_segs = tuple(raw_segs[:split_idx])
    tail = tuple(raw_segs[split_idx:])
    if prefix_segs:
        resolved_prefix = resolve_safe_path(resolved_root, resolved_root.joinpath(*prefix_segs))
    else:
        resolved_prefix = resolved_root
    return resolved_prefix, prefix_segs, tail


def _compile_excludes(
    exclude: Sequence[str],
    resolved_root: Path,
) -> tuple[list[_CompiledPattern], set[str]]:
    patterns: list[_CompiledPattern] = []
    dir_prefixes: set[str] = set()
    for raw in exclude:
        raw_str = _coerce_str_path(raw, label="Exclude pattern")
        for expanded in _expand_braces(raw_str):
            _, prefix_segs, tail = _validate_and_split_pattern(
                expanded, resolved_root, label="Exclude pattern"
            )
            if not tail:
                if prefix_segs:
                    dir_prefixes.add("/".join(prefix_segs))
                else:
                    patterns.append(_compile_tail(("**", "*")))
            else:
                patterns.append(_compile_tail((*prefix_segs, *tail)))
    return patterns, dir_prefixes


def _is_excluded(
    rel_posix: str,
    rel_segs: Sequence[str],
    exclude_patterns: Sequence[_CompiledPattern],
    exclude_prefixes: set[str],
) -> bool:
    for prefix in exclude_prefixes:
        if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
            return True
    return any(pat.matches(rel_segs) for pat in exclude_patterns)


def _rewrite_result_path(
    result: FileScanResult, target_path: Path, mtime_ns: int, size: int
) -> FileScanResult:
    """Return a copy of ``result`` rebound to ``target_path`` with refreshed stat metadata."""
    elements = tuple(
        ElementClasses(
            path=target_path,
            line=elem.line,
            classes=elem.classes,
            source_kind=elem.source_kind,
        )
        for elem in result.elements
    )
    findings = tuple(
        DynamicPatternFinding(
            path=target_path,
            line=finding.line,
            column=finding.column,
            snippet=finding.snippet,
            reason=finding.reason,
        )
        for finding in result.dynamic_findings
    )
    return FileScanResult(
        path=target_path,
        candidates=result.candidates,
        elements=elements,
        dynamic_findings=findings,
        mtime_ns=mtime_ns,
        size=size,
        blake2b=result.blake2b,
    )


def _open_flag(name: str) -> int:
    value: object = getattr(os, name, 0)
    return value if isinstance(value, int) else 0


def _is_file_safe(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError as exc:
        if exc.errno in (errno.ENAMETOOLONG, errno.EINVAL):
            return False
        raise


def _is_dir_safe(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError as exc:
        if exc.errno in (errno.ENAMETOOLONG, errno.EINVAL):
            return False
        raise


def scan_sources(
    patterns: Sequence[str],
    *,
    root: Path,
    exclude: Sequence[str] = (),
    cache: CandidateCache | None = None,
) -> ScanResult:
    """Scan files matching ``patterns`` within ``root`` and return aggregated results.

    Performs pure-Python brace expansion and linear-time glob matching, validates every
    matched file against ``root`` with ``resolve_safe_path``, and uses ``cache`` (when
    supplied) for stat and BLAKE2b content hits without calling ``cache.save()``.
    """
    resolved_root = resolve_safe_path(root, ".")
    if resolved_root.exists() and not resolved_root.is_dir():
        raise ConfigError(f"Scan root must be a directory: {resolved_root}")

    exclude_patterns, exclude_prefixes = _compile_excludes(exclude, resolved_root)
    walk_groups: dict[tuple[Path, tuple[str, ...]], list[_CompiledPattern]] = {}
    direct_files: list[Path] = []

    for raw in patterns:
        raw_str = _coerce_str_path(raw, label="Source pattern")
        for expanded in _expand_braces(raw_str):
            prefix_path, prefix_segs, tail = _validate_and_split_pattern(
                expanded, resolved_root, label="Source pattern"
            )
            if not tail:
                if _is_file_safe(prefix_path):
                    direct_files.append(prefix_path)
                elif _is_dir_safe(prefix_path):
                    walk_groups.setdefault((prefix_path, prefix_segs), []).append(
                        _compile_tail(("**", "*"), ext_filter=_DEFAULT_SCAN_EXTENSIONS)
                    )
            elif _is_dir_safe(prefix_path):
                walk_groups.setdefault((prefix_path, prefix_segs), []).append(_compile_tail(tail))

    matched_by_key: dict[str, Path] = {}

    def _record_match(candidate_path: Path, lexical_rel: str | None = None) -> None:
        resolved_file = resolve_safe_path(resolved_root, candidate_path)
        rel_posix = resolved_file.relative_to(resolved_root).as_posix()
        rel_segs = rel_posix.split("/")
        if _is_excluded(rel_posix, rel_segs, exclude_patterns, exclude_prefixes):
            return
        if lexical_rel is not None and _is_excluded(
            lexical_rel, lexical_rel.split("/"), exclude_patterns, exclude_prefixes
        ):
            return
        matched_by_key[rel_posix] = resolved_file

    for fpath in direct_files:
        lexical_rel = fpath.relative_to(resolved_root).as_posix()
        _record_match(fpath, lexical_rel)

    for (walk_dir, prefix_segs), group in sorted(
        walk_groups.items(), key=lambda item: item[0][0].as_posix()
    ):
        skip_dirs = _DEFAULT_SKIP_DIRS - set(prefix_segs)
        bounded = all(p.first_dstar > len(p.tail_segs) for p in group)
        max_depth = (max(len(p.tail_segs) for p in group) - 1) if bounded else -1
        for dirpath, dirnames, filenames in os.walk(walk_dir, topdown=True, followlinks=False):
            current_dir = Path(dirpath)
            rel_dir = current_dir.relative_to(walk_dir)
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
                    if all(rel_depth < p.first_dstar for p in group):
                        keep = False
                        for pat in group:
                            if rel_depth < len(pat.tail_segs) - 1:
                                atoms = pat.tail_atoms[rel_depth]
                                if atoms is not None and _match_segment(atoms, dname):
                                    keep = True
                                    break
                        if not keep:
                            continue
                    filtered_dirs.append(dname)
                dirnames[:] = filtered_dirs

            for fname in filenames:
                rel_file_segs = (*rel_dir_segs, fname)
                if any(pat.matches(rel_file_segs) for pat in group):
                    full_path = current_dir / fname
                    lexical_rel = "/".join((*prefix_segs, *rel_file_segs))
                    _record_match(full_path, lexical_rel)

    file_results: dict[str, FileScanResult] = {}
    files_scanned = 0
    files_cached = 0
    all_candidates: set[str] = set()
    all_elements: list[ElementClasses] = []
    all_findings: list[DynamicPatternFinding] = []

    use_fast_cache = cache is not None and cache.root == resolved_root
    open_flags = (
        os.O_RDONLY
        | _open_flag("O_NOFOLLOW")
        | _open_flag("O_NONBLOCK")
        | _open_flag("O_CLOEXEC")
        | _open_flag("O_BINARY")
    )

    for rel_posix in sorted(matched_by_key):
        resolved_path = matched_by_key[rel_posix]
        try:
            st = os.lstat(resolved_path)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_FILE_BYTES:
            continue

        if cache is not None:
            cached = (
                cache._get_validated(rel_posix, st.st_mtime_ns, st.st_size)
                if use_fast_cache
                else cache.get(resolved_path, st.st_mtime_ns, st.st_size)
            )
            if cached is not None:
                files_cached += 1
                file_results[rel_posix] = cached
                all_candidates.update(cached.candidates)
                all_elements.extend(cached.elements)
                all_findings.extend(cached.dynamic_findings)
                continue

        fd = -1
        try:
            fd = os.open(resolved_path, open_flags)
            st_actual = os.fstat(fd)
            if not stat.S_ISREG(st_actual.st_mode) or st_actual.st_size > _MAX_FILE_BYTES:
                continue
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                raw_bytes = fh.read(_MAX_FILE_BYTES + 1)
        except OSError:
            continue
        finally:
            if fd != -1:
                os.close(fd)
        if len(raw_bytes) > _MAX_FILE_BYTES or b"\x00" in raw_bytes:
            continue

        digest = compute_blake2b(raw_bytes)
        kind = infer_source_kind(resolved_path)
        if cache is not None:
            by_digest = (
                cache._get_by_digest_validated(rel_posix, digest)
                if use_fast_cache
                else cache.get_by_digest(digest, path=resolved_path)
            )
            if by_digest is not None:
                updated = replace(by_digest, mtime_ns=st_actual.st_mtime_ns, size=len(raw_bytes))
                if use_fast_cache:
                    cache._put_validated(rel_posix, updated)
                else:
                    cache.put(updated)
                files_cached += 1
                file_results[rel_posix] = updated
                all_candidates.update(updated.candidates)
                all_elements.extend(updated.elements)
                all_findings.extend(updated.dynamic_findings)
                continue
            cross_hit = cache._find_by_digest_for_kind(digest, infer_source_kind, kind)
            if cross_hit is not None:
                rebound = _rewrite_result_path(
                    cross_hit, resolved_path, st_actual.st_mtime_ns, len(raw_bytes)
                )
                if use_fast_cache:
                    cache._put_validated(rel_posix, rebound)
                else:
                    cache.put(rebound)
                files_cached += 1
                file_results[rel_posix] = rebound
                all_candidates.update(rebound.candidates)
                all_elements.extend(rebound.elements)
                all_findings.extend(rebound.dynamic_findings)
                continue

        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            continue

        is_default_extractor = extract_candidates_from_text is _DEFAULT_EXTRACT_CANDIDATES
        if is_default_extractor:
            parsed = _extract_candidates_from_text(
                text,
                path=resolved_path,
                kind=kind,
                size=len(raw_bytes),
                blake2b=digest,
            )
            result = replace(parsed, mtime_ns=st_actual.st_mtime_ns)
        else:
            parsed = extract_candidates_from_text(text, path=resolved_path, kind=kind)
            result = replace(
                parsed,
                mtime_ns=st_actual.st_mtime_ns,
                size=len(raw_bytes),
                blake2b=digest,
            )
        if cache is not None:
            if use_fast_cache and is_default_extractor:
                cache._put_validated(rel_posix, result)
            else:
                cache.put(result)
        files_scanned += 1
        file_results[rel_posix] = result
        all_candidates.update(result.candidates)
        all_elements.extend(result.elements)
        all_findings.extend(result.dynamic_findings)

    return ScanResult(
        candidates=frozenset(all_candidates),
        elements=tuple(all_elements),
        dynamic_findings=tuple(all_findings),
        files_scanned=files_scanned,
        files_cached=files_cached,
        file_results=file_results,
    )


# ---------------------------------------------------------------------------
# Candidate tokenization & syntactic validation
# ---------------------------------------------------------------------------


def _is_valid_candidate_token(token: str) -> bool:
    """Return ``True`` if ``token`` is syntactically plausible as a utility class candidate.

    Acts as a delimiter/noise filter rather than a utility whitelist so typos and
    deprecated v3 utilities still reach ``pywind doctor``.
    """
    n = len(token)
    if n == 0 or n > _MAX_CANDIDATE_LEN:
        return False
    if token[0] in _LEADING_BAD_CHARS or token[-1] in _TRAILING_BAD_CHARS:
        return False

    has_alnum = False
    for ch in token:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in _FORBIDDEN_CANDIDATE_CHARS:
            return False
        if ch.isascii() and ch.isalnum():
            has_alnum = True
    if not has_alnum:
        return False

    for delim in _FORBIDDEN_TEMPLATE_DELIMS:
        if delim in token:
            return False

    bracket_depth = 0
    paren_depth = 0
    quote_in_bracket: str | None = None
    i = 0
    while i < n:
        ch = token[i]
        if quote_in_bracket is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote_in_bracket:
                quote_in_bracket = None
            i += 1
            continue

        if bracket_depth > 0:
            if ch in ("'", '"'):
                quote_in_bracket = ch
            elif ch == "[":
                bracket_depth += 1
            elif ch == "]":
                if token[i - 1] == "[":
                    return False
                bracket_depth -= 1
            elif ch == "(":
                paren_depth += 1
            elif ch == ")":
                if token[i - 1] == "(":
                    return False
                paren_depth -= 1
                if paren_depth < 0:
                    return False
            i += 1
            continue

        if ch in _FORBIDDEN_OUTSIDE_BRACKET_CHARS:
            return False
        if ch == "/" and i + 1 < n and token[i + 1] == "/":
            return False
        if ch == "," and paren_depth == 0:
            return False
        if ch == "*":
            prev_ok = i == 0 or token[i - 1] in (":", "*", "!")
            next_ok = i + 1 < n and token[i + 1] in (":", "*")
            if not (prev_ok and next_ok):
                return False
        elif ch == "@":
            if i != 0 and token[i - 1] not in (":", "!"):
                return False
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]":
            return False
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            if token[i - 1] == "(":
                return False
            paren_depth -= 1
            if paren_depth < 0:
                return False
        i += 1

    return bracket_depth == 0 and paren_depth == 0 and quote_in_bracket is None


def _tokenize_classes(raw: str) -> tuple[str, ...]:
    """Split ``raw`` on whitespace and keep syntactically valid candidate tokens."""
    if not raw:
        return ()
    return tuple(tok for tok in raw.split() if _is_valid_candidate_token(tok))


# ---------------------------------------------------------------------------
# Lazy line mapper & shared collector
# ---------------------------------------------------------------------------


class _LineMapper:
    """Lazily maps character offsets in ``text`` to 1-indexed ``(line, column)``."""

    __slots__ = ("_line_starts", "_text")

    def __init__(self, text: str) -> None:
        self._text = text
        self._line_starts: list[int] | None = None

    def line_col(self, offset: int) -> tuple[int, int]:
        if self._line_starts is None:
            self._line_starts = [0, *(m.end() for m in _NEWLINE_RE.finditer(self._text))]
        idx = bisect.bisect_right(self._line_starts, max(0, offset))
        return idx, max(0, offset) - self._line_starts[idx - 1] + 1


def _collapse_snippet(raw: str) -> str:
    collapsed = " ".join(raw.replace("\x00", "\ufffd").split())
    if len(collapsed) > _MAX_SNIPPET_LEN:
        return collapsed[: _MAX_SNIPPET_LEN - 3] + "..."
    return collapsed


class _ScanCollector:
    """Collects candidates, element groups, and dynamic findings for one file."""

    __slots__ = ("candidates", "dynamic_findings", "elements", "line_offset", "mapper", "path")

    def __init__(
        self,
        path: Path,
        text: str,
        *,
        line_offset: int = 0,
        mapper: _LineMapper | None = None,
    ) -> None:
        self.path = path
        self.mapper = mapper if mapper is not None else _LineMapper(text)
        self.line_offset = line_offset
        self.candidates: set[str] = set()
        self.elements: list[ElementClasses] = []
        self.dynamic_findings: list[DynamicPatternFinding] = []

    def add_element(
        self,
        tokens: Sequence[str],
        offset: int,
        source_kind: str,
        *,
        emit_element: bool = True,
    ) -> None:
        if not tokens:
            return
        self.candidates.update(tokens)
        if emit_element:
            line, _ = self.mapper.line_col(offset)
            self.elements.append(
                ElementClasses(
                    path=self.path,
                    line=line + self.line_offset,
                    classes=tuple(tokens),
                    source_kind=source_kind,
                )
            )

    def add_finding(self, offset: int, snippet: str, reason: str) -> None:
        line, col = self.mapper.line_col(offset)
        self.dynamic_findings.append(
            DynamicPatternFinding(
                path=self.path,
                line=line + self.line_offset,
                column=col,
                snippet=_collapse_snippet(snippet),
                reason=reason,
            )
        )


_HTML_ENTITY_RE = re.compile(r"&(?:#[0-9]+;?|#[xX][0-9a-fA-F]+;?|[^\t\n\f <&#;]{1,32};?)")


def _unescape_if_needed(raw: str) -> str:
    return html.unescape(raw) if "&" in raw else raw


def _unescape_with_offsets(raw: str) -> tuple[str, list[int]]:
    """Unescape HTML entities while returning a monotonic map to raw char offsets."""
    if "&" not in raw:
        return raw, []
    parts: list[str] = []
    offsets: list[int] = []
    pos = 0
    for match in _HTML_ENTITY_RE.finditer(raw):
        mstart, mend = match.span()
        if mstart > pos:
            parts.append(raw[pos:mstart])
            offsets.extend(range(pos, mstart))
        token = match.group(0)
        repl = html.unescape(token)
        if repl == token:
            parts.append(token)
            offsets.extend(range(mstart, mend))
        else:
            parts.append(repl)
            offsets.extend(mstart for _ in repl)
        pos = mend
    if pos < len(raw):
        parts.append(raw[pos:])
        offsets.extend(range(pos, len(raw)))
    offsets.append(len(raw))
    return "".join(parts), offsets


def _raw_off(offsets: list[int], idx: int) -> int:
    return offsets[idx] if offsets else idx


def _is_connector_boundary_end(text: str) -> bool:
    return bool(text) and text[-1] in _GLUE_CONNECTORS


# ---------------------------------------------------------------------------
# Jinja & JavaScript bound-class linear lexers
# ---------------------------------------------------------------------------


class _SubstrFindCache:
    """Cached multi-interval substring finder matching ``str.find`` semantics.

    Stores disjoint intervals ``[start, end]`` in an iterative AVL tree backed
    by parallel ``int`` lists (``-1`` denotes an empty child), guaranteeing
    worst-case ``O(log k)`` lookup and insertion across arbitrary probe orders.
    """

    __slots__ = (
        "_dead_from",
        "_ends",
        "_height",
        "_left",
        "_right",
        "_root",
        "_starts",
        "_sub",
        "_sub_overlap",
    )

    def __init__(self, sub: str) -> None:
        self._sub = sub
        self._sub_overlap = len(sub) - 1
        self._dead_from: int | None = None
        # Disjoint intervals ordered in-order by _starts:
        # 0 <= _starts[u] <= _ends[u] < _starts[v] for adjacent in-order nodes,
        # and for every s in [_starts[u], _ends[u]], text.find(sub, s) == _ends[u].
        self._root = -1
        self._starts: list[int] = []
        self._ends: list[int] = []
        self._left: list[int] = []
        self._right: list[int] = []
        self._height: list[int] = []

    def _insert(self, start: int, end: int) -> None:
        starts = self._starts
        ends = self._ends
        left = self._left
        right = self._right
        height = self._height

        idx = len(starts)
        starts.append(start)
        ends.append(end)
        left.append(-1)
        right.append(-1)
        height.append(1)

        cur = self._root
        if cur == -1:
            self._root = idx
            return

        path: list[int] = []
        while True:
            path.append(cur)
            if start < starts[cur]:
                nxt = left[cur]
                if nxt == -1:
                    left[cur] = idx
                    break
                cur = nxt
            else:
                nxt = right[cur]
                if nxt == -1:
                    right[cur] = idx
                    break
                cur = nxt

        for i in range(len(path) - 1, -1, -1):
            node = path[i]
            ln = left[node]
            rn = right[node]
            lh = height[ln] if ln != -1 else 0
            rh = height[rn] if rn != -1 else 0
            old_h = height[node]
            bal = lh - rh

            if bal > 1:
                ll = left[ln]
                lr = right[ln]
                llh = height[ll] if ll != -1 else 0
                lrh = height[lr] if lr != -1 else 0
                if llh >= lrh:
                    # Single right rotation (LL).
                    left[node] = lr
                    right[ln] = node
                    nh = (lrh if lrh > rh else rh) + 1
                    height[node] = nh
                    height[ln] = (llh if llh > nh else nh) + 1
                    new_top = ln
                else:
                    # Double left-right rotation (LR).
                    lrl = left[lr]
                    lrr = right[lr]
                    lrlh = height[lrl] if lrl != -1 else 0
                    lrrh = height[lrr] if lrr != -1 else 0
                    right[ln] = lrl
                    left[node] = lrr
                    left[lr] = ln
                    right[lr] = node
                    l_new = (llh if llh > lrlh else lrlh) + 1
                    n_new = (lrrh if lrrh > rh else rh) + 1
                    height[ln] = l_new
                    height[node] = n_new
                    height[lr] = (l_new if l_new > n_new else n_new) + 1
                    new_top = lr
            elif bal < -1:
                rl = left[rn]
                rr = right[rn]
                rlh = height[rl] if rl != -1 else 0
                rrh = height[rr] if rr != -1 else 0
                if rrh >= rlh:
                    # Single left rotation (RR).
                    right[node] = rl
                    left[rn] = node
                    nh = (lh if lh > rlh else rlh) + 1
                    height[node] = nh
                    height[rn] = (nh if nh > rrh else rrh) + 1
                    new_top = rn
                else:
                    # Double right-left rotation (RL).
                    rll = left[rl]
                    rlr = right[rl]
                    rllh = height[rll] if rll != -1 else 0
                    rlrh = height[rlr] if rlr != -1 else 0
                    left[rn] = rlr
                    right[node] = rll
                    right[rl] = rn
                    left[rl] = node
                    n_new = (lh if lh > rllh else rllh) + 1
                    r_new = (rlrh if rlrh > rrh else rrh) + 1
                    height[node] = n_new
                    height[rn] = r_new
                    height[rl] = (n_new if n_new > r_new else r_new) + 1
                    new_top = rl
            else:
                new_h = (lh if lh > rh else rh) + 1
                if new_h == old_h:
                    return
                height[node] = new_h
                continue

            if i == 0:
                self._root = new_top
            else:
                parent = path[i - 1]
                if left[parent] == node:
                    left[parent] = new_top
                else:
                    right[parent] = new_top
            return

    def find(self, text: str, start: int) -> int:
        sub = self._sub
        n = len(text)
        if start < 0:
            return text.find(sub, start)
        if not sub:
            return start if start <= n else -1
        if start >= n:
            return -1
        dead = self._dead_from
        if dead is not None and start >= dead:
            return -1

        starts = self._starts
        ends = self._ends
        left = self._left
        right = self._right
        succ = -1
        cur = self._root
        while cur != -1:
            if starts[cur] <= start:
                if start <= ends[cur]:
                    return ends[cur]
                cur = right[cur]
            else:
                succ = cur
                cur = left[cur]

        overlap = self._sub_overlap
        if succ != -1:
            found = text.find(sub, start, min(n, starts[succ] + overlap))
            if found == -1:
                starts[succ] = start
                return ends[succ]
            self._insert(start, found)
            return found

        limit = n if dead is None else min(n, dead + overlap)
        found = text.find(sub, start, limit)
        if found == -1:
            self._dead_from = start
            return -1
        self._insert(start, found)
        return found


def _skip_js_quoted_span(
    text: str,
    start: int,
    q: str,
    q_memo: dict[int, int] | None,
) -> int:
    """Return index right after closing ``q`` (``1..len(text)``), or ``-1`` if unclosed."""
    if q_memo is not None:
        cached = q_memo.get(start)
        if cached is not None:
            return cached
    n = len(text)
    seen: list[int] | None = [start] if q_memo is not None else None
    i = start + 1
    res = -1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if q_memo is not None and text[i + 1] == q:
                hit = q_memo.get(i + 1)
                if hit is not None:
                    res = hit
                    break
                if seen is not None:
                    seen.append(i + 1)
            i += 2
            continue
        if ch == q:
            res = i + 1
            break
        i += 1
    if q_memo is not None and seen is not None:
        for qp in seen:
            q_memo[qp] = res
    return res


class _JinjaCloserCache:
    """Tracks unclosed and matched Jinja delimiters per buffer to guarantee O(n) scan time."""

    __slots__ = (
        "_brace_exit",
        "_brace_pairs",
        "_comment_cache",
        "_dead_from",
        "_matched_span",
        "_neutral_results",
        "_quote_end",
        "_text",
        "_unclosed_braces",
    )

    def __init__(self, text: str | None = None) -> None:
        self._text = text
        self._dead_from: dict[str, int] = {}
        self._matched_span: dict[str, tuple[int, int]] = {}
        self._neutral_results: dict[str, dict[int, int]] = {}
        self._quote_end: dict[str, dict[int, int]] = {}
        self._brace_pairs: dict[int, int] = {}
        self._brace_exit: dict[int, int] = {}
        self._unclosed_braces: set[int] = set()
        self._comment_cache: _SubstrFindCache | None = None

    def find_close(self, text: str, start: int, closer: str) -> int:
        use_cache = self._text is text and start >= 0
        # Jinja comments ignore quotes and nested braces.
        if closer == "#}":
            if not use_cache:
                return text.find("#}", start)
            cc = self._comment_cache
            if cc is None:
                cc = _SubstrFindCache("#}")
                self._comment_cache = cc
            return cc.find(text, start)

        neutral_res: dict[int, int] | None = None
        if use_cache:
            dead = self._dead_from.get(closer)
            if dead is not None and start >= dead:
                return -1
            span = self._matched_span.get(closer)
            if span is not None and span[0] <= start <= span[1]:
                return span[1]
            neutral_res = self._neutral_results.get(closer)
            if neutral_res is not None:
                cached = neutral_res.get(start)
                if cached is not None:
                    return cached

        brace_pairs = self._brace_pairs
        brace_exit = self._brace_exit
        unclosed_braces = self._unclosed_braces
        open_stack: list[int] | None = [] if use_cache else None
        pending_open: list[list[int]] | None = [] if use_cache else None
        visited_neutral: list[int] | None = [] if use_cache else None
        brace_depth = 0
        in_quote: str | None = None
        saw_quote = False
        saw_brace = False
        broke_unclosed = False
        just_jumped = True
        i = start
        n = len(text)
        clen = len(closer)

        def _commit_neutral(result: int) -> None:
            nonlocal neutral_res
            if visited_neutral:
                if neutral_res is None:
                    neutral_res = {}
                    self._neutral_results[closer] = neutral_res
                for pos in visited_neutral:
                    neutral_res[pos] = result

        while i < n:
            ch = text[i]
            if in_quote is not None:
                if ch == "\\":
                    i += 2
                    continue
                if ch == in_quote:
                    in_quote = None
                i += 1
                continue
            was_jumped = just_jumped
            just_jumped = False
            if use_cache:
                if brace_depth == 0:
                    if (
                        was_jumped
                        or ch in ("'", '"', "{", "}")
                        or (i >= 2 and text[i - 1] in ("{", "%") and text[i - 2] == "{")
                    ):
                        if neutral_res is not None:
                            cached = neutral_res.get(i)
                            if cached is not None:
                                _commit_neutral(cached)
                                return cached
                        if visited_neutral is not None:
                            visited_neutral.append(i)
                elif (
                    open_stack is not None
                    and pending_open is not None
                    and (was_jumped or ch in ("'", '"', "{", "}"))
                ):
                    cached_b = brace_exit.get(i)
                    if cached_b == -1:
                        broke_unclosed = True
                        break
                    if cached_b is not None:
                        brace_pairs[open_stack.pop()] = cached_b
                        for p in pending_open.pop():
                            brace_exit[p] = cached_b
                        brace_depth -= 1
                        i = cached_b + 1
                        just_jumped = True
                        continue
                    pending_open[-1].append(i)
            if ch in ("'", '"'):
                saw_quote = True
                if use_cache:
                    q_memo = self._quote_end.get(ch)
                    if q_memo is None:
                        q_memo = {}
                        self._quote_end[ch] = q_memo
                    end_q = _skip_js_quoted_span(text, i, ch, q_memo)
                    if end_q == -1:
                        broke_unclosed = True
                        break
                    i = end_q
                    just_jumped = True
                    continue
                in_quote = ch
                i += 1
                continue
            if ch == "{":
                saw_brace = True
                if use_cache:
                    matched_close = brace_pairs.get(i)
                    if matched_close is not None:
                        i = matched_close + 1
                        just_jumped = True
                        continue
                    if i in unclosed_braces:
                        broke_unclosed = True
                        break
                    if open_stack is not None and pending_open is not None:
                        open_stack.append(i)
                        pending_open.append([])
                brace_depth += 1
                i += 1
                continue
            if ch == "}":
                if brace_depth == 0 and text[i : i + clen] == closer:
                    if use_cache:
                        if not saw_quote and not saw_brace:
                            self._matched_span[closer] = (start, i)
                        else:
                            _commit_neutral(i)
                    return i
                if brace_depth > 0:
                    brace_depth -= 1
                    if open_stack is not None and pending_open is not None and open_stack:
                        brace_pairs[open_stack.pop()] = i
                        for p in pending_open.pop():
                            brace_exit[p] = i
                    just_jumped = True
                i += 1
                continue
            if brace_depth == 0 and text[i : i + clen] == closer:
                if use_cache:
                    if not saw_quote and not saw_brace:
                        self._matched_span[closer] = (start, i)
                    else:
                        _commit_neutral(i)
                return i
            i += 1
        if use_cache:
            if open_stack and pending_open is not None:
                for open_i, pending_b in zip(open_stack, pending_open, strict=True):
                    unclosed_braces.add(open_i)
                    for p in pending_b:
                        brace_exit[p] = -1
            if not broke_unclosed and not saw_quote and not saw_brace:
                dead = self._dead_from.get(closer)
                self._dead_from[closer] = start if dead is None else min(dead, start)
            else:
                _commit_neutral(-1)
        return -1


@dataclass(frozen=True, slots=True)
class _JToken:
    kind: str  # "str" | "ident" | "num" | "punct"
    value: str
    offset: int


def _tokenize_jinja_expr(expr: str, base_offset: int) -> list[_JToken]:
    tokens: list[_JToken] = []
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch.isspace():
            i += 1
            continue
        if ch in ("'", '"'):
            q = ch
            j = i + 1
            buf: list[str] = []
            while j < n:
                cj = expr[j]
                if cj == "\\" and j + 1 < n:
                    buf.append(expr[j + 1])
                    j += 2
                    continue
                if cj == q:
                    j += 1
                    break
                buf.append(cj)
                j += 1
            tokens.append(_JToken("str", "".join(buf), base_offset + i))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (expr[j].isalnum() or expr[j] == "_"):
                j += 1
            tokens.append(_JToken("ident", expr[i:j], base_offset + i))
            i = j
            continue
        if ch.isdigit():
            j = i + 1
            while j < n and (expr[j].isdigit() or expr[j] == "."):
                j += 1
            tokens.append(_JToken("num", expr[i:j], base_offset + i))
            i = j
            continue
        two = expr[i : i + 2]
        if two in ("==", "!=", "<=", ">=", "//", "**"):
            tokens.append(_JToken("punct", two, base_offset + i))
            i += 2
            continue
        tokens.append(_JToken("punct", ch, base_offset + i))
        i += 1
    return tokens


def _build_jinja_delim_map(tokens: Sequence[_JToken]) -> dict[int, int]:
    """Precompute matching ``()``, ``[]``, and ``{}`` token indices in one O(n) pass."""
    stacks: dict[str, list[int]] = {"(": [], "[": [], "{": []}
    close_to_open = {")": "(", "]": "[", "}": "{"}
    matches: dict[int, int] = {}
    for idx, tok in enumerate(tokens):
        if tok.kind != "punct":
            continue
        val = tok.value
        if val in stacks:
            stacks[val].append(idx)
        elif val in close_to_open:
            stack = stacks[close_to_open[val]]
            if stack:
                matches[stack.pop()] = idx
    return matches


def _split_top_level_spans(
    tokens: Sequence[_JToken],
    start: int,
    end: int,
    sep: str,
) -> list[tuple[int, int]]:
    parts: list[tuple[int, int]] = []
    seg_start = start
    depth = 0
    for idx in range(start, end):
        tok = tokens[idx]
        if tok.kind == "punct":
            if tok.value in ("(", "[", "{"):
                depth += 1
            elif tok.value in (")", "]", "}"):
                depth = max(0, depth - 1)
            elif depth == 0 and tok.value == sep:
                parts.append((seg_start, idx))
                seg_start = idx + 1
    parts.append((seg_start, end))
    return parts


def _split_jinja_ternary_spans(
    tokens: Sequence[_JToken],
    start: int,
    end: int,
) -> list[tuple[int, int]] | None:
    """Split a Jinja ``A if cond else B`` span at depth 0, dropping ``cond``."""
    depth = 0
    if_idx = -1
    for i in range(start, end):
        tok = tokens[i]
        if tok.kind == "punct":
            if tok.value in ("(", "[", "{"):
                depth += 1
            elif tok.value in (")", "]", "}"):
                depth = max(0, depth - 1)
        elif depth == 0 and tok.kind == "ident" and tok.value == "if":
            if_idx = i
            break
    if if_idx == -1:
        return None
    depth = 0
    nested_if = 0
    else_idx = -1
    for i in range(if_idx + 1, end):
        tok = tokens[i]
        if tok.kind == "punct":
            if tok.value in ("(", "[", "{"):
                depth += 1
            elif tok.value in (")", "]", "}"):
                depth = max(0, depth - 1)
        elif depth == 0 and tok.kind == "ident":
            if tok.value == "if":
                nested_if += 1
            elif tok.value == "else":
                if nested_if == 0:
                    else_idx = i
                    break
                nested_if -= 1
    if else_idx == -1:
        return [(start, if_idx)]
    return [(start, if_idx), (else_idx + 1, end)]


def _has_connector_edge(s: str, *, left: bool) -> bool:
    if not s:
        return False
    ch = s[0] if left else s[-1]
    return ch in _GLUE_CONNECTORS or ch in ("]", ")")


def _extract_jinja_call_kind(
    tokens: Sequence[_JToken],
    open_paren_idx: int,
) -> str | None:
    """Identify ``tw``/``tw_merge`` call preceding ``open_paren_idx``."""
    if open_paren_idx <= 0:
        return None
    callee = tokens[open_paren_idx - 1]
    if callee.kind != "ident" or callee.value not in ("tw", "tw_merge"):
        return None
    if (
        open_paren_idx >= 2
        and tokens[open_paren_idx - 2].kind == "punct"
        and tokens[open_paren_idx - 2].value == "."
    ):
        j = open_paren_idx - 3
        while j >= 0 and tokens[j].kind == "ident":
            if j >= 1 and tokens[j - 1].kind == "punct" and tokens[j - 1].value == ".":
                j -= 2
            else:
                if callee.value == "tw_merge" or tokens[j].value in _TW_RECEIVER_ROOTS:
                    return callee.value
                return None
        return None
    return callee.value


def _extract_jinja_tokens(
    tokens: Sequence[_JToken],
    start: int,
    end: int,
    delim_map: dict[int, int],
    collector: _ScanCollector,
    *,
    mode: str,
    source_kind: str,
    emit_element: bool,
    raw_expr: str,
    depth: int = 0,
) -> None:
    if start >= end or depth > _MAX_JINJA_NESTING:
        return

    if mode == "class_expr":
        branches = _split_jinja_ternary_spans(tokens, start, end)
        if branches is not None:
            for b_start, b_end in branches:
                _extract_jinja_tokens(
                    tokens,
                    b_start,
                    b_end,
                    delim_map,
                    collector,
                    mode=mode,
                    source_kind=source_kind,
                    emit_element=emit_element,
                    raw_expr=raw_expr,
                    depth=depth + 1,
                )
            return

        # Filter pipeline: extract from base expression and default/d/format filters only.
        pipe_spans = _split_top_level_spans(tokens, start, end, "|")
        if len(pipe_spans) > 1:
            base_start, base_end = pipe_spans[0]
            flagged_format = False
            for f_start, f_end in pipe_spans[1:]:
                if f_start >= f_end:
                    continue
                if tokens[f_start].kind == "ident" and tokens[f_start].value == "format":
                    if (
                        base_start < base_end
                        and tokens[base_start].kind == "str"
                        and "%" in tokens[base_start].value
                    ):
                        collector.add_finding(
                            tokens[base_start].offset, raw_expr, _DYNAMIC_REASON_JINJA
                        )
                        flagged_format = True
                elif (
                    tokens[f_start].kind == "ident"
                    and tokens[f_start].value in ("default", "d")
                    and f_end - f_start >= 3
                    and tokens[f_start + 1].kind == "punct"
                    and tokens[f_start + 1].value == "("
                ):
                    close = delim_map.get(f_start + 1, -1)
                    if close != -1 and close < f_end:
                        args = _split_top_level_spans(tokens, f_start + 2, close, ",")
                        if args:
                            _extract_jinja_tokens(
                                tokens,
                                args[0][0],
                                args[0][1],
                                delim_map,
                                collector,
                                mode="class_expr",
                                source_kind=source_kind,
                                emit_element=emit_element,
                                raw_expr=raw_expr,
                                depth=depth + 1,
                            )
            if not flagged_format:
                _extract_jinja_tokens(
                    tokens,
                    base_start,
                    base_end,
                    delim_map,
                    collector,
                    mode="class_expr",
                    source_kind=source_kind,
                    emit_element=emit_element,
                    raw_expr=raw_expr,
                    depth=depth + 1,
                )
            return

        # Concatenation via ~: detect connector-glued dynamic parts.
        tilde_spans = _split_top_level_spans(tokens, start, end, "~")
        if len(tilde_spans) > 1:
            all_static = all(
                p_end - p_start == 1 and tokens[p_start].kind == "str"
                for p_start, p_end in tilde_spans
            )
            if all_static:
                combined = "".join(tokens[p_start].value for p_start, _ in tilde_spans)
                collector.add_element(
                    _tokenize_classes(combined),
                    tokens[tilde_spans[0][0]].offset,
                    source_kind,
                    emit_element=emit_element,
                )
                return
            glued_dynamic = False
            for idx, (p_start, p_end) in enumerate(tilde_spans):
                if p_end - p_start == 1 and tokens[p_start].kind == "str":
                    s = tokens[p_start].value
                    if idx > 0 and _has_connector_edge(s, left=True):
                        glued_dynamic = True
                    if idx + 1 < len(tilde_spans) and _has_connector_edge(s, left=False):
                        glued_dynamic = True
            if glued_dynamic:
                collector.add_finding(tokens[start].offset, raw_expr, _DYNAMIC_REASON_JINJA)
                return
            for p_start, p_end in tilde_spans:
                _extract_jinja_tokens(
                    tokens,
                    p_start,
                    p_end,
                    delim_map,
                    collector,
                    mode="class_expr",
                    source_kind=source_kind,
                    emit_element=emit_element,
                    raw_expr=raw_expr,
                    depth=depth + 1,
                )
            return

        # Single literal % formatting or .format(...) call inside class_expr.
        span_len = end - start
        if (
            span_len >= 3
            and tokens[start].kind == "str"
            and tokens[start + 1].kind == "punct"
            and tokens[start + 1].value == "%"
            and "%" in tokens[start].value
        ):
            collector.add_finding(tokens[start].offset, raw_expr, _DYNAMIC_REASON_JINJA)
            return
        if (
            span_len >= 4
            and tokens[start].kind == "str"
            and tokens[start + 1].kind == "punct"
            and tokens[start + 1].value == "."
            and tokens[start + 2].kind == "ident"
            and tokens[start + 2].value in ("format", "format_map")
            and "{" in tokens[start].value
        ):
            collector.add_finding(tokens[start].offset, raw_expr, _DYNAMIC_REASON_JINJA)
            return

    # Walk calls, dicts, lists, and plain literals using precomputed delim_map.
    i = start
    while i < end:
        tok = tokens[i]
        if tok.kind == "punct" and tok.value == "(":
            close = delim_map.get(i, -1)
            if close == -1 or close >= end:
                i += 1
                continue
            call_kind = _extract_jinja_call_kind(tokens, i)
            arg_spans = _split_top_level_spans(tokens, i + 1, close, ",")
            if call_kind is not None:
                is_merge = call_kind == "tw_merge"
                if is_merge or not emit_element:
                    for a_start, a_end in arg_spans:
                        if (
                            a_end - a_start >= 2
                            and tokens[a_start].kind == "ident"
                            and tokens[a_start + 1].kind == "punct"
                            and tokens[a_start + 1].value == "="
                        ):
                            continue
                        _extract_jinja_tokens(
                            tokens,
                            a_start,
                            a_end,
                            delim_map,
                            collector,
                            mode="class_expr",
                            source_kind="tw_merge" if is_merge else "tw",
                            emit_element=False,
                            raw_expr=raw_expr,
                            depth=depth + 1,
                        )
                else:
                    combos: list[list[str]] = [[]]
                    overflow = False
                    for a_start, a_end in arg_spans:
                        if (
                            a_end - a_start >= 2
                            and tokens[a_start].kind == "ident"
                            and tokens[a_start + 1].kind == "punct"
                            and tokens[a_start + 1].value == "="
                        ):
                            continue
                        sub = _ScanCollector(
                            collector.path,
                            "",
                            line_offset=collector.line_offset,
                            mapper=collector.mapper,
                        )
                        _extract_jinja_tokens(
                            tokens,
                            a_start,
                            a_end,
                            delim_map,
                            sub,
                            mode="class_expr",
                            source_kind="tw",
                            emit_element=True,
                            raw_expr=raw_expr,
                            depth=depth + 1,
                        )
                        collector.candidates.update(sub.candidates)
                        collector.dynamic_findings.extend(sub.dynamic_findings)
                        arg_branches = [list(e.classes) for e in sub.elements if e.classes]
                        if not arg_branches:
                            continue
                        if overflow or len(combos) * len(arg_branches) > _MAX_BRANCH_COMBOS:
                            overflow = True
                            combos.extend(arg_branches)
                        else:
                            combos = [[*prefix, *b] for prefix in combos for b in arg_branches]
                    for branch in combos:
                        if branch:
                            collector.add_element(branch, tok.offset, "tw", emit_element=True)
            else:
                for a_start, a_end in arg_spans:
                    if (
                        a_end - a_start >= 2
                        and tokens[a_start].kind == "ident"
                        and tokens[a_start + 1].kind == "punct"
                        and tokens[a_start + 1].value == "="
                    ):
                        if a_end - a_start >= 3 and tokens[a_start].value.lower() in (
                            "class",
                            "cls",
                            "classname",
                        ):
                            _extract_jinja_tokens(
                                tokens,
                                a_start + 2,
                                a_end,
                                delim_map,
                                collector,
                                mode="class_expr",
                                source_kind="jinja-call",
                                emit_element=emit_element,
                                raw_expr=raw_expr,
                                depth=depth + 1,
                            )
                        continue
                    _extract_jinja_tokens(
                        tokens,
                        a_start,
                        a_end,
                        delim_map,
                        collector,
                        mode="standalone" if mode == "standalone" else "class_expr",
                        source_kind=source_kind,
                        emit_element=emit_element,
                        raw_expr=raw_expr,
                        depth=depth + 1,
                    )
            i = close + 1
            continue

        if mode == "class_expr":
            if tok.kind == "punct" and tok.value == "{":
                close = delim_map.get(i, -1)
                if close != -1 and close < end:
                    entries = _split_top_level_spans(tokens, i + 1, close, ",")
                    for e_start, e_end in entries:
                        kv = _split_top_level_spans(tokens, e_start, e_end, ":")
                        v_start, v_end = kv[1] if len(kv) >= 2 else (e_start, e_end)
                        _extract_jinja_tokens(
                            tokens,
                            v_start,
                            v_end,
                            delim_map,
                            collector,
                            mode="class_expr",
                            source_kind=source_kind,
                            emit_element=emit_element,
                            raw_expr=raw_expr,
                            depth=depth + 1,
                        )
                    i = close + 1
                    continue
            if tok.kind == "punct" and tok.value == "[":
                close = delim_map.get(i, -1)
                if close != -1 and close < end:
                    for e_start, e_end in _split_top_level_spans(tokens, i + 1, close, ","):
                        _extract_jinja_tokens(
                            tokens,
                            e_start,
                            e_end,
                            delim_map,
                            collector,
                            mode="class_expr",
                            source_kind=source_kind,
                            emit_element=emit_element,
                            raw_expr=raw_expr,
                            depth=depth + 1,
                        )
                    i = close + 1
                    continue
            if tok.kind == "str":
                prev_tok = tokens[i - 1] if i > start else None
                next_tok = tokens[i + 1] if i + 1 < end else None
                cmp_ops = {"==", "!=", "<=", ">=", "<", ">"}
                if (prev_tok and prev_tok.kind == "punct" and prev_tok.value in cmp_ops) or (
                    next_tok and next_tok.kind == "punct" and next_tok.value in cmp_ops
                ):
                    i += 1
                    continue
                collector.add_element(
                    _tokenize_classes(tok.value),
                    tok.offset,
                    source_kind,
                    emit_element=emit_element,
                )
        i += 1


def _extract_jinja_expr_classes(
    expr_body: str,
    base_offset: int,
    collector: _ScanCollector,
    *,
    mode: str,
    source_kind: str,
    emit_element: bool = True,
) -> None:
    unescaped = _unescape_if_needed(expr_body)
    tokens = _tokenize_jinja_expr(unescaped, base_offset)
    delim_map = _build_jinja_delim_map(tokens)
    _extract_jinja_tokens(
        tokens,
        0,
        len(tokens),
        delim_map,
        collector,
        mode=mode,
        source_kind=source_kind,
        emit_element=emit_element,
        raw_expr=unescaped,
    )


_JINJA_BLOCK_OPENERS: frozenset[str] = frozenset({"if", "for", "block", "macro"})
_JINJA_BLOCK_BRANCHES: frozenset[str] = frozenset({"else", "elif"})
_JINJA_BLOCK_CLOSERS: frozenset[str] = frozenset({"endif", "endfor", "endblock", "endmacro"})


def _stmt_starts_glued_run(chunks: Sequence[tuple[str, str, int]], start_idx: int) -> bool:
    """Return ``True`` when a Jinja block statement opens with content glued to its boundary."""
    num = len(chunks)
    stmt_depth = 0
    j = start_idx
    while j < num:
        skind, sval, _ = chunks[j]
        if skind == "comment":
            j += 1
            continue
        if skind == "expr":
            return True
        if skind == "text":
            stext = _unescape_if_needed(sval)
            if not stext:
                j += 1
                continue
            return not stext[0].isspace()
        head = sval.split(None, 1)[0] if sval.strip() else ""
        if head in _JINJA_BLOCK_OPENERS:
            stmt_depth += 1
        elif head in _JINJA_BLOCK_BRANCHES and stmt_depth == 0:
            return False
        elif head in _JINJA_BLOCK_CLOSERS:
            if stmt_depth == 0:
                return False
            stmt_depth -= 1
        j += 1
    return False


def _consume_jinja_glued_run(
    chunks: Sequence[tuple[str, str, int]],
    raw_value: str,
    value_offset: int,
    start_j: int,
    run_start: int,
    collector: _ScanCollector,
) -> tuple[int, str, int, bool]:
    """Consume a glued dynamic Jinja run and emit one finding.

    Returns ``(next_i, remainder_raw, remainder_offset, should_flush)`` where
    ``remainder_raw`` is a raw slice of ``chunks[next_i][1]`` starting at
    ``remainder_offset`` (relative to ``raw_value``).
    """
    num = len(chunks)
    stmt_depth = 0
    j = start_j
    while j < num:
        skind, sval, soff = chunks[j]
        if skind == "comment":
            j += 1
            continue
        if skind == "text":
            stext, s_offsets = _unescape_with_offsets(sval)
            if stmt_depth == 0:
                if not stext or stext[0].isspace():
                    break
                sp = 0
                while sp < len(stext) and not stext[sp].isspace():
                    sp += 1
                if (
                    sp == len(stext)
                    and j + 1 < num
                    and chunks[j + 1][0] in ("expr", "stmt", "comment")
                ):
                    if chunks[j + 1][0] == "stmt":
                        nval = chunks[j + 1][1]
                        nhead = nval.split(None, 1)[0] if nval.strip() else ""
                        if nhead in _JINJA_BLOCK_BRANCHES or nhead in _JINJA_BLOCK_CLOSERS:
                            run_end = soff + _raw_off(s_offsets, sp)
                            collector.add_finding(
                                value_offset + run_start,
                                raw_value[run_start:run_end],
                                _DYNAMIC_REASON_JINJA,
                            )
                            return j + 1, "", 0, True
                    j += 1
                    continue
                raw_sp = _raw_off(s_offsets, sp)
                run_end = soff + raw_sp
                collector.add_finding(
                    value_offset + run_start,
                    raw_value[run_start:run_end],
                    _DYNAMIC_REASON_JINJA,
                )
                if sp < len(stext):
                    return j, sval[raw_sp:], soff + raw_sp, False
                return j + 1, "", 0, False
        elif skind == "stmt":
            head = sval.split(None, 1)[0] if sval.strip() else ""
            if head in _JINJA_BLOCK_OPENERS:
                stmt_depth += 1
            elif head in _JINJA_BLOCK_BRANCHES and stmt_depth == 0:
                break
            elif head in _JINJA_BLOCK_CLOSERS:
                if stmt_depth == 0:
                    break
                stmt_depth -= 1
        j += 1

    run_end = chunks[j][2] if j < num else len(raw_value)
    collector.add_finding(
        value_offset + run_start,
        raw_value[run_start:run_end],
        _DYNAMIC_REASON_JINJA,
    )
    return j, "", 0, False


def _extract_jinja_attr_value(
    raw_value: str,
    value_offset: int,
    collector: _ScanCollector,
    closer_cache: _JinjaCloserCache,
    source_kind: str,
) -> None:
    """Parse a plain ``class=`` attribute value containing Jinja ``{{`` / ``{%`` / ``{#``."""
    del closer_cache  # Use a buffer-scoped cache so attribute slices never poison document state.
    if "{{" not in raw_value and "{%" not in raw_value and "{#" not in raw_value:
        collector.add_element(
            _tokenize_classes(_unescape_if_needed(raw_value)),
            value_offset,
            source_kind,
        )
        return

    attr_cache = _JinjaCloserCache(raw_value)
    chunks: list[tuple[str, str, int]] = []  # ("text"|"expr"|"stmt"|"comment", content, offset)
    pos = 0
    n = len(raw_value)
    while pos < n:
        idx = raw_value.find("{", pos)
        if idx == -1:
            chunks.append(("text", raw_value[pos:], pos))
            break
        if idx > pos:
            chunks.append(("text", raw_value[pos:idx], pos))
        two = raw_value[idx : idx + 2]
        if two == "{#":
            end = attr_cache.find_close(raw_value, idx + 2, "#}")
            chunks.append(("comment", "", idx))
            pos = n if end == -1 else end + 2
        elif two == "{{":
            end = attr_cache.find_close(raw_value, idx + 2, "}}")
            body = raw_value[idx + 2 :] if end == -1 else raw_value[idx + 2 : end]
            chunks.append(("expr", body.strip(" \t\r\n-+"), idx))
            pos = n if end == -1 else end + 2
        elif two == "{%":
            end = attr_cache.find_close(raw_value, idx + 2, "%}")
            body = raw_value[idx + 2 :] if end == -1 else raw_value[idx + 2 : end]
            chunks.append(("stmt", body.strip(" \t\r\n-+"), idx))
            pos = n if end == -1 else end + 2
        else:
            chunks.append(("text", "{", idx))
            pos = idx + 1

    branch_tokens: list[str] = []
    branch_offset = value_offset
    i = 0
    num = len(chunks)

    def _flush_branch() -> None:
        nonlocal branch_tokens
        if branch_tokens:
            collector.add_element(branch_tokens, branch_offset, source_kind)
            branch_tokens = []

    pending_text: tuple[str, int] | None = None
    while i < num:
        if pending_text is not None:
            ckind = "text"
            cval, coff = pending_text
            pending_text = None
        else:
            ckind, cval, coff = chunks[i]
        if ckind == "comment":
            i += 1
            continue

        if ckind == "text":
            text, offsets = _unescape_with_offsets(cval)
            pk = i + 1
            if text and not text[-1].isspace():
                while pk < num and chunks[pk][0] == "comment":
                    pk += 1
            if pk < num and chunks[pk][0] in ("expr", "stmt") and text and not text[-1].isspace():
                ws_idx = len(text) - 1
                while ws_idx >= 0 and not text[ws_idx].isspace():
                    ws_idx -= 1
                prefix_clean = text[: ws_idx + 1]
                glued_prefix = text[ws_idx + 1 :]
                next_kind = chunks[pk][0]
                is_glued = (
                    next_kind == "expr"
                    or _is_connector_boundary_end(glued_prefix)
                    or _stmt_starts_glued_run(chunks, pk)
                )
                if is_glued:
                    if prefix_clean.strip():
                        if not branch_tokens:
                            branch_offset = value_offset + coff
                        branch_tokens.extend(_tokenize_classes(prefix_clean))
                    run_start = coff + _raw_off(offsets, ws_idx + 1)
                    i, rem, rem_off, should_flush = _consume_jinja_glued_run(
                        chunks, raw_value, value_offset, pk, run_start, collector
                    )
                    pending_text = (rem, rem_off) if rem else None
                    if should_flush:
                        _flush_branch()
                    continue

            if text.strip():
                if not branch_tokens:
                    branch_offset = value_offset + coff
                branch_tokens.extend(_tokenize_classes(text))
            i += 1
            continue

        if ckind == "expr":
            if i + 1 < num:
                nkind, nval, _ = chunks[i + 1]
                glued_after = False
                if nkind == "text":
                    ntext = _unescape_if_needed(nval)
                    glued_after = bool(ntext) and not ntext[0].isspace()
                elif nkind == "stmt":
                    glued_after = _stmt_starts_glued_run(chunks, i + 1)
                elif nkind == "comment":
                    pk = i + 2
                    while pk < num and chunks[pk][0] == "comment":
                        pk += 1
                    if pk < num:
                        if chunks[pk][0] == "text":
                            after_c = _unescape_if_needed(chunks[pk][1])
                            glued_after = bool(after_c) and not after_c[0].isspace()
                        elif chunks[pk][0] == "stmt":
                            glued_after = _stmt_starts_glued_run(chunks, pk)
                        elif chunks[pk][0] == "expr":
                            glued_after = True
                if glued_after:
                    i, rem, rem_off, should_flush = _consume_jinja_glued_run(
                        chunks, raw_value, value_offset, i + 1, coff, collector
                    )
                    pending_text = (rem, rem_off) if rem else None
                    if should_flush:
                        _flush_branch()
                    continue
            _flush_branch()
            _extract_jinja_expr_classes(
                cval,
                value_offset + coff + 2,
                collector,
                mode="class_expr",
                source_kind="jinja-expr",
            )
            i += 1
            continue

        # Standalone stmt: flush branch so if/else alternatives never falsely conflict.
        _flush_branch()
        if cval:
            _extract_jinja_expr_classes(
                cval,
                value_offset + coff + 2,
                collector,
                mode="standalone",
                source_kind="jinja-call",
            )
        i += 1

    _flush_branch()


_JS_CMP_OPS: frozenset[str] = frozenset({"===", "!==", "==", "!=", "<=", ">=", "<", ">"})
_JS_REGEX_KEYWORDS: frozenset[str] = frozenset(
    {
        "return",
        "case",
        "throw",
        "delete",
        "void",
        "typeof",
        "in",
        "instanceof",
        "new",
        "of",
        "await",
        "yield",
        "else",
        "do",
    }
)
_JS_REGEX_OP_CHARS: frozenset[str] = frozenset("([,{;:?=!&|^~+-*%<>")


_BOUND_ATTR_MEMO_THRESHOLD = 32


@dataclass(slots=True)
class _JsScanMemo:
    """Buffer-scoped JS/JSX lexer memo guaranteeing strictly amortized O(n) scans.

    Every reader/writer MUST verify ``memo.text is text`` before touching any field.
    """

    text: str
    brace_memo: dict[int, int] = field(default_factory=dict)
    unclosed_braces: set[int] = field(default_factory=set)
    # Subsumes dead_class_starts: maps unescaped '[' -> end_idx_after_flags (>= 0) or -1.
    regex_class_memo: dict[int, int] = field(default_factory=dict)
    # Subsumes dead_in_quote["'"]/['"']: maps quote pos -> close+1 (1..len(text)) or -1.
    # Safe to share between _scan_jsx_braces() and _find_bound_attr_quote_end().
    quote_end: dict[str, dict[int, int]] = field(default_factory=dict)
    # Strictly separate from tmpl_state_exit: _find_bound_attr_quote_end() ignores ${...}.
    flat_backtick_end: dict[int, int] = field(default_factory=dict)
    # Maps active-frame top-of-loop state -> closing '}' / '`' index or -1 (unclosed).
    # brace_state_exit key = i * 3 + r_state (0=(F,F), 1=(T,F), 2=(F,T)); tmpl key = i.
    brace_state_exit: dict[int, int] = field(default_factory=dict)
    tmpl_state_exit: dict[int, int] = field(default_factory=dict)
    # (quote, has_jinja) -> {(pos << 2) | (prev_dot << 1) | can_regex: outcome}
    # outcome >= 0: closing quote index; -1: EOF (in_js_q is None); -2: EOF (in_js_q is not None).
    bound_attr_results: dict[tuple[str, bool], dict[int, int]] = field(default_factory=dict)
    _block_comment_cache: _SubstrFindCache | None = None
    _line_comment_cache: _SubstrFindCache | None = None

    def find_block_comment_end(self, text: str, start: int) -> int:
        if self.text is not text:
            return text.find("*/", start)
        cache = self._block_comment_cache
        if cache is None:
            cache = _SubstrFindCache("*/")
            self._block_comment_cache = cache
        return cache.find(text, start)

    def find_line_comment_end(self, text: str, start: int) -> int:
        if self.text is not text:
            return text.find("\n", start)
        cache = self._line_comment_cache
        if cache is None:
            cache = _SubstrFindCache("\n")
            self._line_comment_cache = cache
        return cache.find(text, start)


def _skip_js_regex_literal(
    text: str,
    slash_pos: int,
    js_memo: _JsScanMemo | None = None,
) -> int | None:
    """Return index after a JS regex literal starting at ``slash_pos``, or ``None``."""
    n = len(text)
    i = slash_pos + 1
    if i >= n or text[i] in ("/", "*", "\r", "\n"):
        return None
    class_memo = js_memo.regex_class_memo if js_memo is not None and js_memo.text is text else None
    in_class = False
    class_opens: list[int] = []
    while i < n:
        ch = text[i]
        if ch in ("\r", "\n"):
            if class_memo is not None and class_opens:
                for cp in class_opens:
                    class_memo[cp] = -1
            return None
        if ch == "\\":
            if i + 1 >= n or text[i + 1] in ("\r", "\n"):
                if class_memo is not None and class_opens:
                    for cp in class_opens:
                        class_memo[cp] = -1
                return None
            i += 2
            continue
        if in_class:
            if ch == "]":
                in_class = False
            elif ch == "[" and class_memo is not None:
                cached = class_memo.get(i)
                if cached is not None:
                    for cp in class_opens:
                        class_memo[cp] = cached
                    return None if cached == -1 else cached
                class_opens.append(i)
        elif ch == "[":
            if class_memo is not None:
                cached = class_memo.get(i)
                if cached is not None:
                    for cp in class_opens:
                        class_memo[cp] = cached
                    return None if cached == -1 else cached
                class_opens.append(i)
            in_class = True
        elif ch == "/":
            j = i + 1
            while j < n and text[j].isascii() and text[j].isalpha():
                j += 1
            if class_memo is not None and class_opens:
                for cp in class_opens:
                    class_memo[cp] = j
            return j
        i += 1
    if class_memo is not None and class_opens:
        for cp in class_opens:
            class_memo[cp] = -1
    return None


def _scan_js_class_expr(
    raw: str,
    base_offset: int,
    collector: _ScanCollector,
    closer_cache: _JinjaCloserCache,
    *,
    source_kind: str = "bound-class",
    emit_element: bool = True,
    depth: int = 0,
) -> None:
    """Linearly extract class strings and dynamic gaps from JS/JSX bound class expressions."""
    del closer_cache  # Scope Jinja closer cache to the unescaped JS buffer.
    if depth > _MAX_JS_NESTING:
        return
    text, offsets = _unescape_with_offsets(raw)
    js_cache = _JinjaCloserCache(text) if "{" in text else None
    stack: list[str] = ["root"]
    merge_depth = 0
    last_op = ""
    last_ident = ""
    chain_flagged = False
    can_regex = True
    prev_dot = False
    local_js_memo: _JsScanMemo | None = None
    i = 0
    n = len(text)

    def _peek_next_op(start: int) -> str:
        j = start
        while j < n and text[j].isspace():
            j += 1
        for op in ("===", "!==", "==", "!=", "<=", ">=", "<", ">", "+"):
            if text.startswith(op, j):
                return op
        return ""

    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        two = text[i : i + 2]
        if two == "//":
            if local_js_memo is None:
                local_js_memo = _JsScanMemo(text)
            nl = local_js_memo.find_line_comment_end(text, i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if two == "/*":
            if local_js_memo is None:
                local_js_memo = _JsScanMemo(text)
            end = local_js_memo.find_block_comment_end(text, i + 2)
            i = n if end == -1 else end + 2
            continue
        if js_cache is not None and two in ("{{", "{%", "{#"):
            closer = "}}" if two == "{{" else ("%}" if two == "{%" else "#}")
            end = js_cache.find_close(text, i + 2, closer)
            i = n if end == -1 else end + 2
            if two == "{{":
                can_regex = False
                prev_dot = False
            continue
        if two in ("++", "--"):
            last_op = ""
            last_ident = ""
            can_regex = False
            prev_dot = False
            i += 2
            continue
        if ch == "/":
            if can_regex:
                if local_js_memo is None:
                    local_js_memo = _JsScanMemo(text)
                r_end = _skip_js_regex_literal(text, i, local_js_memo)
                if r_end is not None:
                    last_op = ""
                    last_ident = ""
                    can_regex = False
                    prev_dot = False
                    i = r_end
                    continue
            last_op = ""
            last_ident = ""
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch == ".":
            last_op = ""
            last_ident = ""
            can_regex = False
            prev_dot = True
            i += 1
            continue

        ctx = stack[-1]
        cur_emit = emit_element and merge_depth == 0
        if ch in ("'", '"'):
            q = ch
            j = i + 1
            buf: list[str] = []
            while j < n:
                cj = text[j]
                if cj == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                    continue
                if cj == q:
                    j += 1
                    break
                buf.append(cj)
                j += 1
            lit = "".join(buf)
            next_op = _peek_next_op(j)
            if ctx == "obj_val":
                chain_flagged = False
            elif ctx == "obj_key":
                collector.add_element(
                    _tokenize_classes(lit),
                    base_offset + _raw_off(offsets, i),
                    source_kind,
                    emit_element=cur_emit,
                )
                chain_flagged = False
            elif last_op in _JS_CMP_OPS or next_op in _JS_CMP_OPS:
                chain_flagged = False
            elif (last_op == "+" and _has_connector_edge(lit, left=True)) or (
                next_op == "+" and _has_connector_edge(lit, left=False)
            ):
                if not chain_flagged:
                    collector.add_finding(
                        base_offset + _raw_off(offsets, i),
                        text[i : min(n, j + 24)],
                        _DYNAMIC_REASON_JS,
                    )
                chain_flagged = next_op == "+"
            elif chain_flagged and (last_op == "+" or next_op == "+"):
                chain_flagged = next_op == "+"
            else:
                collector.add_element(
                    _tokenize_classes(lit),
                    base_offset + _raw_off(offsets, i),
                    source_kind,
                    emit_element=cur_emit,
                )
                chain_flagged = False
            last_op = ""
            last_ident = ""
            can_regex = False
            prev_dot = False
            i = j
            continue

        if ch == "`":
            j = i + 1
            static_parts: list[str] = []
            expr_spans: list[tuple[int, int]] = []
            has_glued = False
            seg_buf: list[str] = []
            while j < n:
                cj = text[j]
                if cj == "\\" and j + 1 < n:
                    seg_buf.append(text[j + 1])
                    j += 2
                    continue
                if cj == "`":
                    j += 1
                    break
                if cj == "$" and j + 1 < n and text[j + 1] == "{":
                    prev_text = "".join(seg_buf)
                    left_glued = bool(prev_text) and not prev_text[-1].isspace()
                    if local_js_memo is None:
                        local_js_memo = _JsScanMemo(text)
                    end_brace = _find_jsx_brace_end(text, j + 2, js_memo=local_js_memo)
                    expr_end = n if end_brace == -1 else end_brace
                    k = n if end_brace == -1 else end_brace + 1
                    next_ch = text[k] if k < n else "`"
                    right_glued = next_ch != "`" and not next_ch.isspace()
                    if left_glued or right_glued:
                        has_glued = True
                        ws = len(prev_text) - 1
                        while ws >= 0 and not prev_text[ws].isspace():
                            ws -= 1
                        static_parts.append(prev_text[: ws + 1])
                        while k < n and text[k] != "`" and not text[k].isspace():
                            if text[k] == "$" and k + 1 < n and text[k + 1] == "{":
                                break
                            k += 1
                    else:
                        static_parts.append(prev_text)
                        expr_spans.append((j + 2, expr_end))
                    seg_buf = []
                    j = k
                    continue
                seg_buf.append(cj)
                j += 1
            static_parts.append("".join(seg_buf))
            if ctx != "obj_val":
                joined_static = " ".join(static_parts)
                collector.add_element(
                    _tokenize_classes(joined_static),
                    base_offset + _raw_off(offsets, i),
                    source_kind,
                    emit_element=cur_emit,
                )
                if has_glued:
                    collector.add_finding(
                        base_offset + _raw_off(offsets, i), text[i:j], _DYNAMIC_REASON_JS
                    )
                for e_start, e_end in expr_spans:
                    _scan_js_class_expr(
                        text[e_start:e_end],
                        base_offset + _raw_off(offsets, e_start),
                        collector,
                        _JinjaCloserCache(),
                        source_kind=source_kind,
                        emit_element=cur_emit,
                        depth=depth + 1,
                    )
            last_op = ""
            last_ident = ""
            chain_flagged = False
            can_regex = False
            prev_dot = False
            i = j
            continue

        if ch == "{":
            if len(stack) < _MAX_JS_NESTING:
                stack.append("obj_key")
            last_op = ""
            last_ident = ""
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch == "}":
            if len(stack) > 1:
                popped = stack.pop()
                if popped == "tw_merge":
                    merge_depth = max(0, merge_depth - 1)
            last_op = ""
            last_ident = ""
            chain_flagged = False
            can_regex = False
            prev_dot = False
            i += 1
            continue
        if ch == "[":
            if len(stack) < _MAX_JS_NESTING:
                stack.append("array")
            last_op = ""
            last_ident = ""
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch == "(":
            if len(stack) < _MAX_JS_NESTING:
                if last_ident == "tw_merge":
                    stack.append("tw_merge")
                    merge_depth += 1
                else:
                    stack.append("paren")
            last_op = ""
            last_ident = ""
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch in ("]", ")"):
            if len(stack) > 1:
                popped = stack.pop()
                if popped == "tw_merge":
                    merge_depth = max(0, merge_depth - 1)
            last_op = ""
            last_ident = ""
            can_regex = False
            prev_dot = False
            if _peek_next_op(i + 1) != "+":
                chain_flagged = False
            i += 1
            continue
        if ch == ":" and ctx == "obj_key":
            stack[-1] = "obj_val"
            last_op = ""
            last_ident = ""
            chain_flagged = False
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch == "," and ctx in ("obj_val", "obj_key"):
            stack[-1] = "obj_key"
            last_op = ""
            last_ident = ""
            chain_flagged = False
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch in (",", ";", "?"):
            last_op = ""
            last_ident = ""
            chain_flagged = False
            can_regex = True
            prev_dot = False
            i += 1
            continue

        three = text[i : i + 3]
        if three in ("===", "!=="):
            last_op = three
            last_ident = ""
            chain_flagged = False
            can_regex = True
            prev_dot = False
            i += 3
            continue
        if two in ("==", "!=", "<=", ">=", "&&", "||"):
            last_op = two
            last_ident = ""
            chain_flagged = False
            can_regex = True
            prev_dot = False
            i += 2
            continue
        if ch in ("<", ">", "+"):
            last_op = ch
            last_ident = ""
            if ch != "+":
                chain_flagged = False
            can_regex = True
            prev_dot = False
            i += 1
            continue
        if ch.isalnum() or ch in ("_", "$"):
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in ("_", "$")):
                j += 1
            last_ident = text[i:j]
            last_op = ""
            can_regex = (not prev_dot) and (last_ident in _JS_REGEX_KEYWORDS)
            prev_dot = False
            i = j
            continue
        last_op = ""
        last_ident = ""
        can_regex = ch in _JS_REGEX_OP_CHARS
        prev_dot = False
        i += 1


# ---------------------------------------------------------------------------
# HTML / Jinja / SVG / XML linear markup lexer
# ---------------------------------------------------------------------------

_END_RAW_TAG_RE_CACHE: dict[str, re.Pattern[str]] = {
    "iframe": re.compile(r"</iframe(?=[\s/>])", re.IGNORECASE),
    "noscript": re.compile(r"</noscript(?=[\s/>])", re.IGNORECASE),
    "script": re.compile(r"</script(?=[\s/>])", re.IGNORECASE),
    "style": re.compile(r"</style(?=[\s/>])", re.IGNORECASE),
    "textarea": re.compile(r"</textarea(?=[\s/>])", re.IGNORECASE),
    "title": re.compile(r"</title(?=[\s/>])", re.IGNORECASE),
    "xmp": re.compile(r"</xmp(?=[\s/>])", re.IGNORECASE),
}
_END_RAW_JINJA_RE = re.compile(r"\{%-?\s*endraw\s*-?%\}")


def _skip_jinja_block(
    text: str,
    pos: int,
    collector: _ScanCollector,
    closer_cache: _JinjaCloserCache,
    *,
    in_tag: bool,
) -> int:
    n = len(text)
    two = text[pos : pos + 2]
    if two == "{#":
        end = closer_cache.find_close(text, pos + 2, "#}")
        return n if end == -1 else end + 2
    if two == "{{":
        end = closer_cache.find_close(text, pos + 2, "}}")
        body = text[pos + 2 :] if end == -1 else text[pos + 2 : end]
        lead_strip = len(body) - len(body.lstrip(" \t\r\n-+"))
        _extract_jinja_expr_classes(
            body.strip(" \t\r\n-+"),
            pos + 2 + lead_strip,
            collector,
            mode="standalone",
            source_kind="jinja-call",
        )
        return n if end == -1 else end + 2
    if two == "{%":
        end = closer_cache.find_close(text, pos + 2, "%}")
        body = text[pos + 2 :] if end == -1 else text[pos + 2 : end]
        lead_strip = len(body) - len(body.lstrip(" \t\r\n-+"))
        stripped = body.strip(" \t\r\n-+")
        if not in_tag and stripped == "raw":
            after = n if end == -1 else end + 2
            endraw = _END_RAW_JINJA_RE.search(text, after)
            return n if endraw is None else endraw.end()
        if stripped:
            _extract_jinja_expr_classes(
                stripped,
                pos + 2 + lead_strip,
                collector,
                mode="standalone",
                source_kind="jinja-call",
            )
        return n if end == -1 else end + 2
    return pos + 1


def _scan_jsx_braces(
    text: str,
    start: int,
    *,
    target_open_indices: frozenset[int] | None,
    single_open_idx: int | None,
    unclosed_braces: set[int] | None = None,
    brace_memo: dict[int, int] | None = None,
    js_memo: _JsScanMemo | None = None,
) -> dict[int, int]:
    """Shared O(n) JS/JSX brace matcher backing single-brace and multi-target scans.

    When ``target_open_indices`` is provided (multi-target mode), JS quote,
    template, comment, and regex lexing activates only inside active target
    ``{`` frames (``jsx_depth > 0``) so prose apostrophes outside attrs cannot
    hide later attrs.
    """
    use_memo = js_memo is not None and js_memo.text is text and start >= 0
    active_memo: _JsScanMemo | None = js_memo if use_memo else None
    # Multi-target mode (_build_jsx_brace_map) is already single-pass O(n) and must never skip
    # nested targets, so only track/read exit-state tables in single-brace mode.
    track_exit = active_memo is not None and target_open_indices is None
    eff_brace_memo = (
        active_memo.brace_memo if track_exit and active_memo is not None else brace_memo
    )
    eff_unclosed = (
        active_memo.unclosed_braces if track_exit and active_memo is not None else unclosed_braces
    )
    regex_memo: _JsScanMemo | None = active_memo
    matches: dict[int, int] = {}
    pending_stack: list[list[int]] | None
    if single_open_idx is not None:
        stack: list[tuple[str, int, bool]] = [("brace", single_open_idx, True)]
        jsx_depth = 1
        pending_stack = [[]] if track_exit else None
    else:
        stack = []
        jsx_depth = 0
        pending_stack = None
    can_regex = True
    prev_dot = False
    just_jumped = True
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if jsx_depth > 0:
            mode = stack[-1][0]
            if mode == "tmpl":
                if pending_stack is not None and active_memo is not None:
                    was_jumped = just_jumped
                    if just_jumped:
                        just_jumped = False
                    if was_jumped or ch in ("`", "$", "\\") or (i > 0 and text[i - 1] == "`"):
                        cached_exit = active_memo.tmpl_state_exit.get(i)
                        if cached_exit == -1:
                            break
                        if cached_exit is not None:
                            stack.pop()
                            pending = pending_stack.pop()
                            if pending:
                                for p in pending:
                                    active_memo.tmpl_state_exit[p] = cached_exit
                            can_regex = False
                            prev_dot = False
                            i = cached_exit + 1
                            just_jumped = True
                            continue
                        pending_stack[-1].append(i)
                if ch == "\\" and i + 1 < n:
                    i += 2
                    just_jumped = True
                    continue
                if ch == "`":
                    stack.pop()
                    if pending_stack is not None and active_memo is not None:
                        pending = pending_stack.pop()
                        if pending:
                            for p in pending:
                                active_memo.tmpl_state_exit[p] = i
                    can_regex = False
                    prev_dot = False
                    i += 1
                    just_jumped = True
                    continue
                if ch == "$" and i + 1 < n and text[i + 1] == "{":
                    open_pos = i + 1
                    if target_open_indices is None:
                        if eff_brace_memo is not None and open_pos in eff_brace_memo:
                            i = eff_brace_memo[open_pos] + 1
                            just_jumped = True
                            continue
                        if eff_unclosed is not None and open_pos in eff_unclosed:
                            break
                    stack.append(("brace", open_pos, False))
                    if pending_stack is not None:
                        pending_stack.append([])
                    can_regex = True
                    prev_dot = False
                    i += 2
                    just_jumped = True
                    continue
                i += 1
                continue
            if pending_stack is not None and active_memo is not None:
                was_jumped = just_jumped
                if just_jumped:
                    just_jumped = False
                if (
                    was_jumped
                    or ch in ("'", '"', "`", "/", "{", "}")
                    or (i > 0 and text[i - 1] == "{")
                ):
                    state_key = i * 3 + (1 if can_regex else (2 if prev_dot else 0))
                    cached_exit = active_memo.brace_state_exit.get(state_key)
                    if cached_exit == -1:
                        break
                    if cached_exit is not None:
                        _, open_i, is_target = stack.pop()
                        pending = pending_stack.pop()
                        if pending:
                            for sk in pending:
                                active_memo.brace_state_exit[sk] = cached_exit
                        active_memo.brace_memo[open_i] = cached_exit
                        if is_target:
                            jsx_depth -= 1
                            matches[open_i] = cached_exit
                            if single_open_idx is not None and not stack:
                                return matches
                        if jsx_depth > 0:
                            can_regex = False
                            prev_dot = False
                        i = cached_exit + 1
                        just_jumped = True
                        continue
                    pending_stack[-1].append(state_key)
            if ch.isspace():
                i += 1
                continue
            if ch in ("'", '"'):
                q_memo: dict[int, int] | None = None
                if active_memo is not None:
                    q_memo = active_memo.quote_end.setdefault(ch, {})
                end_q = _skip_js_quoted_span(text, i, ch, q_memo)
                if end_q == -1:
                    break
                can_regex = False
                prev_dot = False
                i = end_q
                just_jumped = True
                continue
            if ch == "`":
                stack.append(("tmpl", i, False))
                if pending_stack is not None:
                    pending_stack.append([])
                i += 1
                just_jumped = True
                continue
            two = text[i : i + 2]
            if two == "//":
                nl = (
                    active_memo.find_line_comment_end(text, i + 2)
                    if active_memo is not None
                    else text.find("\n", i + 2)
                )
                if nl == -1:
                    break
                i = nl + 1
                just_jumped = True
                continue
            if two == "/*":
                end_c = (
                    active_memo.find_block_comment_end(text, i + 2)
                    if active_memo is not None
                    else text.find("*/", i + 2)
                )
                if end_c == -1:
                    break
                i = end_c + 2
                just_jumped = True
                continue
            if two in ("++", "--"):
                can_regex = False
                prev_dot = False
                i += 2
                continue
            if ch == "/":
                if can_regex:
                    if regex_memo is None:
                        regex_memo = _JsScanMemo(text)
                    r_end = _skip_js_regex_literal(text, i, regex_memo)
                    if r_end is not None:
                        can_regex = False
                        prev_dot = False
                        i = r_end
                        just_jumped = True
                        continue
                can_regex = True
                prev_dot = False
                i += 1
                continue
            if ch == ".":
                can_regex = False
                prev_dot = True
                i += 1
                continue
            if ch.isalnum() or ch in ("_", "$"):
                j = i + 1
                while j < n and (text[j].isalnum() or text[j] in ("_", "$")):
                    j += 1
                can_regex = (not prev_dot) and (text[i:j] in _JS_REGEX_KEYWORDS)
                prev_dot = False
                i = j
                continue
        if ch == "{":
            if jsx_depth > 0 and target_open_indices is None:
                if eff_brace_memo is not None and i in eff_brace_memo:
                    can_regex = False
                    prev_dot = False
                    i = eff_brace_memo[i] + 1
                    just_jumped = True
                    continue
                if eff_unclosed is not None and i in eff_unclosed:
                    break
            is_target = target_open_indices is not None and i in target_open_indices
            stack.append(("brace", i, is_target))
            if is_target:
                jsx_depth += 1
            if pending_stack is not None:
                pending_stack.append([])
            if jsx_depth > 0:
                can_regex = True
                prev_dot = False
                just_jumped = True
        elif ch == "}" and stack:
            mode, open_i, is_target = stack.pop()
            if pending_stack is not None and active_memo is not None:
                pending = pending_stack.pop()
                for sk in pending:
                    active_memo.brace_state_exit[sk] = i
                active_memo.brace_memo[open_i] = i
            elif eff_brace_memo is not None and mode == "brace" and jsx_depth > 0:
                eff_brace_memo[open_i] = i
            if is_target:
                jsx_depth -= 1
                matches[open_i] = i
                if single_open_idx is not None and not stack:
                    return matches
            if jsx_depth > 0:
                can_regex = False
                prev_dot = False
                just_jumped = True
        elif jsx_depth > 0:
            can_regex = ch in _JS_REGEX_OP_CHARS
            prev_dot = False
        i += 1
    if pending_stack is not None and active_memo is not None:
        for (mode, pos, _), pending in zip(stack, pending_stack, strict=True):
            if mode == "brace":
                active_memo.unclosed_braces.add(pos)
                for sk in pending:
                    active_memo.brace_state_exit[sk] = -1
            else:
                for p in pending:
                    active_memo.tmpl_state_exit[p] = -1
    elif eff_unclosed is not None:
        for mode, pos, _ in stack:
            if mode == "brace":
                eff_unclosed.add(pos)
    return matches


def _find_jsx_brace_end(
    text: str,
    start: int,
    unclosed_braces: set[int] | None = None,
    brace_memo: dict[int, int] | None = None,
    js_memo: _JsScanMemo | None = None,
) -> int:
    """Iteratively find the matching ``}`` for ``{`` preceding ``start`` in JS/JSX code."""
    open_idx = start - 1
    use_memo = js_memo is not None and js_memo.text is text and start >= 0
    active_memo: _JsScanMemo | None = js_memo if use_memo else None
    eff_unclosed = active_memo.unclosed_braces if active_memo is not None else unclosed_braces
    eff_brace_memo = active_memo.brace_memo if active_memo is not None else brace_memo
    if eff_unclosed is not None and open_idx in eff_unclosed:
        return -1
    if eff_brace_memo is not None and open_idx in eff_brace_memo:
        return eff_brace_memo[open_idx]
    matches = _scan_jsx_braces(
        text,
        start,
        target_open_indices=None,
        single_open_idx=open_idx,
        unclosed_braces=eff_unclosed,
        brace_memo=eff_brace_memo,
        js_memo=active_memo,
    )
    return matches.get(open_idx, -1)


def _build_jsx_brace_map(
    text: str,
    target_open_indices: frozenset[int],
    start: int = 0,
    js_memo: _JsScanMemo | None = None,
) -> dict[int, int]:
    """Build an ``open_idx -> close_idx`` map for target ``{`` attrs in one O(n) pass."""
    active_memo = js_memo if (js_memo is not None and js_memo.text is text) else _JsScanMemo(text)
    return _scan_jsx_braces(
        text,
        start,
        target_open_indices=target_open_indices,
        single_open_idx=None,
        unclosed_braces=None,
        js_memo=active_memo,
    )


def _find_bound_attr_quote_end(
    text: str,
    val_start: int,
    quote: str,
    closer_cache: _JinjaCloserCache | None,
    *,
    fallback_unclosed: bool = True,
    js_memo: _JsScanMemo | None = None,
) -> int:
    """Return index of closing ``quote`` for a JS-bound class attr (or ``-1``/``len(text)``)."""
    n = len(text)
    memo = js_memo if (js_memo is not None and js_memo.text is text and val_start >= 0) else None
    memo_key = (quote, closer_cache is not None)
    res_map: dict[int, int] | None = None
    visited: list[int] | None = None
    if memo is not None:
        res_map = memo.bound_attr_results.get(memo_key)
        visited = []

    def _finish_unclosed_quote() -> int:
        if fallback_unclosed:
            fallback_q = text.find(quote, val_start)
            if fallback_q != -1:
                return fallback_q
            return n
        return -1

    def _commit_results(outcome: int, *, end_pos: int | None = None, force: bool = False) -> None:
        nonlocal res_map
        if memo is None or not visited:
            return
        if (
            not force
            and res_map is None
            and (end_pos is None or end_pos - val_start < _BOUND_ATTR_MEMO_THRESHOLD)
        ):
            return
        if res_map is None:
            res_map = {}
            memo.bound_attr_results[memo_key] = res_map
        for key in visited:
            res_map[key] = outcome

    pos = val_start
    in_js_q: str | None = None
    can_regex = True
    prev_dot = False
    just_jumped = True
    regex_memo: _JsScanMemo | None = memo
    while pos < n:
        c = text[pos]
        was_jumped = just_jumped
        just_jumped = False
        if memo is not None and (was_jumped or pos == val_start or c in ("'", '"', "`", "/", "{")):
            state_key = (pos << 2) | (2 if prev_dot else 0) | (1 if can_regex else 0)
            if res_map is not None:
                cached = res_map.get(state_key)
                if cached is not None:
                    _commit_results(cached, force=True)
                    if cached >= 0:
                        return cached
                    if cached == -2:
                        return _finish_unclosed_quote()
                    return n if fallback_unclosed else -1
            if visited is not None:
                visited.append(state_key)
        if c == quote:
            _commit_results(pos, end_pos=pos)
            return pos
        if c.isspace():
            pos += 1
            continue
        if c in ("'", '"', "`"):
            q_memo: dict[int, int] | None = None
            if memo is not None:
                q_memo = memo.flat_backtick_end if c == "`" else memo.quote_end.setdefault(c, {})
            end_q = _skip_js_quoted_span(text, pos, c, q_memo)
            if end_q == -1:
                in_js_q = c
                break
            can_regex = False
            prev_dot = False
            pos = end_q
            just_jumped = True
            continue
        if (
            closer_cache is not None
            and c == "{"
            and pos + 1 < n
            and text[pos + 1] in ("#", "{", "%")
        ):
            two = text[pos : pos + 2]
            closer = "}}" if two == "{{" else ("%}" if two == "{%" else "#}")
            end = closer_cache.find_close(text, pos + 2, closer)
            pos = pos + 2 if end == -1 else end + 2
            if two == "{{":
                can_regex = False
                prev_dot = False
            just_jumped = True
            continue
        if text[pos : pos + 2] in ("++", "--"):
            can_regex = False
            prev_dot = False
            pos += 2
            continue
        if c == "/":
            if can_regex:
                if regex_memo is None:
                    regex_memo = _JsScanMemo(text)
                r_end = _skip_js_regex_literal(text, pos, regex_memo)
                if r_end is not None:
                    can_regex = False
                    prev_dot = False
                    pos = r_end
                    just_jumped = True
                    continue
            can_regex = True
            prev_dot = False
            pos += 1
            continue
        if c == ".":
            can_regex = False
            prev_dot = True
            pos += 1
            continue
        if c.isalnum() or c in ("_", "$"):
            end_w = pos + 1
            while end_w < n and (text[end_w].isalnum() or text[end_w] in ("_", "$")):
                end_w += 1
            can_regex = (not prev_dot) and (text[pos:end_w] in _JS_REGEX_KEYWORDS)
            prev_dot = False
            pos = end_w
            continue
        can_regex = c in _JS_REGEX_OP_CHARS
        prev_dot = False
        pos += 1
    if in_js_q is not None:
        _commit_results(-2, force=True)
        return _finish_unclosed_quote()
    _commit_results(-1, force=True)
    return n if fallback_unclosed else -1


def _scan_opening_tag(
    text: str,
    start: int,
    collector: _ScanCollector,
    closer_cache: _JinjaCloserCache,
    *,
    source_kind: str,
    case_sensitive: bool,
    extra_plain_attrs: frozenset[str],
    enable_jsx: bool,
    js_memo: _JsScanMemo | None = None,
) -> tuple[int, str, bool]:
    """Parse ``<tag ...>`` right after ``<`` and return ``(next_pos, tag_name, self_closing)``."""
    n = len(text)
    pos = start
    while pos < n and (text[pos].isalnum() or text[pos] in ("-", "_", ":", ".")):
        pos += 1
    tag_name = text[start:pos]
    self_closing = False

    while pos < n:
        while pos < n and text[pos] in " \t\n\r\f":
            pos += 1
        if pos >= n:
            return n, tag_name, self_closing
        ch = text[pos]
        if ch == ">":
            return pos + 1, tag_name, self_closing
        if ch == "/" and pos + 1 < n and text[pos + 1] == ">":
            return pos + 2, tag_name, True
        if ch == "{" and pos + 1 < n and text[pos + 1] in ("#", "{", "%"):
            pos = _skip_jinja_block(text, pos, collector, closer_cache, in_tag=True)
            continue
        if enable_jsx and ch == "{":
            end_brace = _find_jsx_brace_end(text, pos + 1, js_memo=js_memo)
            pos = n if end_brace == -1 else end_brace + 1
            continue

        attr_start = pos
        while pos < n and text[pos] not in " \t\n\r\f=>\"'{/":
            pos += 1
        if pos == attr_start:
            pos += 1
            continue
        attr_name = text[attr_start:pos]

        while pos < n and text[pos] in " \t\n\r\f":
            pos += 1
        if pos >= n or text[pos] != "=":
            continue
        pos += 1
        while pos < n and text[pos] in " \t\n\r\f":
            pos += 1
        if pos >= n:
            return n, tag_name, self_closing

        lower_name = attr_name.lower()
        is_bound = lower_name in _BOUND_CLASS_ATTRS
        val_ch = text[pos]
        is_jsx_value = False
        if val_ch in ("'", '"'):
            quote = val_ch
            val_start = pos + 1
            pos = val_start
            if is_bound:
                pos = _find_bound_attr_quote_end(
                    text, val_start, quote, closer_cache, fallback_unclosed=True, js_memo=js_memo
                )
            else:
                while pos < n:
                    c = text[pos]
                    if c == "{" and pos + 1 < n and text[pos + 1] in ("#", "{", "%"):
                        closer = (
                            "}}"
                            if text[pos + 1] == "{"
                            else ("%}" if text[pos + 1] == "%" else "#}")
                        )
                        end = closer_cache.find_close(text, pos + 2, closer)
                        pos = pos + 2 if end == -1 else end + 2
                        continue
                    if c == quote:
                        break
                    pos += 1
            raw_val = text[val_start:pos]
            if pos < n and text[pos] == quote:
                pos += 1
        elif (
            enable_jsx and val_ch == "{" and not (pos + 1 < n and text[pos + 1] in ("#", "{", "%"))
        ):
            val_start = pos + 1
            end_brace = _find_jsx_brace_end(text, val_start, js_memo=js_memo)
            raw_val = text[val_start:] if end_brace == -1 else text[val_start:end_brace]
            pos = n if end_brace == -1 else end_brace + 1
            is_jsx_value = True
        else:
            val_start = pos
            while pos < n:
                c = text[pos]
                if c == "{" and pos + 1 < n and text[pos + 1] in ("#", "{", "%"):
                    closer = (
                        "}}" if text[pos + 1] == "{" else ("%}" if text[pos + 1] == "%" else "#}")
                    )
                    end = closer_cache.find_close(text, pos + 2, closer)
                    pos = n if end == -1 else end + 2
                    continue
                if c in " \t\n\r\f>":
                    break
                if c == "/" and pos + 1 < n and text[pos + 1] == ">":
                    break
                pos += 1
            raw_val = text[val_start:pos]

        is_plain = (attr_name == "class") if case_sensitive else (lower_name == "class")
        if not is_plain and extra_plain_attrs and lower_name in extra_plain_attrs:
            is_plain = True

        if is_plain and is_jsx_value:
            _scan_js_class_expr(
                raw_val, val_start, collector, closer_cache, source_kind=source_kind
            )
        elif is_plain:
            _extract_jinja_attr_value(raw_val, val_start, collector, closer_cache, source_kind)
        elif is_bound:
            _scan_js_class_expr(
                raw_val, val_start, collector, closer_cache, source_kind="bound-class"
            )

    return n, tag_name, self_closing


def _scan_markup(
    text: str,
    collector: _ScanCollector,
    *,
    source_kind: str,
    case_sensitive: bool = False,
    extra_plain_attrs: frozenset[str] = frozenset(),
    enable_jsx: bool = False,
    closer_cache: _JinjaCloserCache | None = None,
    js_memo: _JsScanMemo | None = None,
) -> None:
    """Linearly scan HTML, Jinja, SVG, XML, or MDX inline markup."""
    active_closer_cache = (
        closer_cache
        if (closer_cache is not None and closer_cache._text is text)
        else _JinjaCloserCache(text)
    )
    active_js_memo = (
        js_memo if (js_memo is not None and js_memo.text is text) else _JsScanMemo(text)
    )
    pos = 0
    n = len(text)
    next_lt = -2
    next_brace = -2
    while pos < n:
        if next_lt != -1 and next_lt < pos:
            next_lt = text.find("<", pos)
        if next_brace != -1 and next_brace < pos:
            next_brace = text.find("{", pos)
        if next_lt == -1 and next_brace == -1:
            break
        if next_lt == -1:
            pos = next_brace
        elif next_brace == -1:
            pos = next_lt
        else:
            pos = min(next_lt, next_brace)

        ch = text[pos]
        if ch == "{":
            if enable_jsx and text.startswith("{/*", pos):
                end = text.find("*/}", pos + 3)
                pos = n if end == -1 else end + 3
                continue
            if pos + 1 < n and text[pos + 1] in ("#", "{", "%"):
                pos = _skip_jinja_block(text, pos, collector, active_closer_cache, in_tag=False)
                continue
            pos += 1
            continue

        # ch == "<"
        if text.startswith("<!--", pos):
            end = text.find("-->", pos + 4)
            pos = n if end == -1 else end + 3
            continue
        if text.startswith("<![CDATA[", pos):
            end = text.find("]]>", pos + 9)
            pos = n if end == -1 else end + 3
            continue
        if text.startswith("<!", pos):
            i = pos + 2
            in_q: str | None = None
            while i < n:
                ci = text[i]
                if in_q is not None:
                    if ci == in_q:
                        in_q = None
                elif ci in ("'", '"'):
                    in_q = ci
                elif ci == ">":
                    i += 1
                    break
                i += 1
            pos = i
            continue
        if text.startswith("<?", pos):
            end = text.find("?>", pos + 2)
            pos = n if end == -1 else end + 2
            continue
        if text.startswith("</", pos):
            end = text.find(">", pos + 2)
            pos = n if end == -1 else end + 1
            continue
        if pos + 1 < n and text[pos + 1].isascii() and text[pos + 1].isalpha():
            pos, tag_name, self_closing = _scan_opening_tag(
                text,
                pos + 1,
                collector,
                active_closer_cache,
                source_kind=source_kind,
                case_sensitive=case_sensitive,
                extra_plain_attrs=extra_plain_attrs,
                enable_jsx=enable_jsx,
                js_memo=active_js_memo,
            )
            tag_lower = tag_name.lower()
            if not self_closing and tag_lower in _END_RAW_TAG_RE_CACHE:
                match = _END_RAW_TAG_RE_CACHE[tag_lower].search(text, pos)
                if match is None:
                    break
                end_gt = text.find(">", match.end())
                pos = n if end_gt == -1 else end_gt + 1
            continue
        pos += 1


# ---------------------------------------------------------------------------
# Markdown / MDX / TXT scanner (zero prose noise)
# ---------------------------------------------------------------------------

_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})(.*)$")
_STANDALONE_ATTR_RE = re.compile(
    r"(?:^|[\s<(,;`])(?P<attr>:class|x-bind:class|v-bind:class|className|class|cls)\s*=\s*(?P<lead>[\"'\{])"
)
_STANDALONE_TW_RE = re.compile(r"(?:^|[^\w.])(?P<fn>tw_merge|tw)\s*\(")
_FRONTMATTER_END_RE = re.compile(r"^(?:---|\.\.\.)[ \t]*\r?\n?$")


def _split_lines_keepends(text: str) -> list[str]:
    """Split ``text`` strictly on ``\\r\\n``, ``\\r``, or ``\\n`` (matching ``_LineMapper``)."""
    lines: list[str] = []
    start = 0
    for match in _NEWLINE_RE.finditer(text):
        end = match.end()
        lines.append(text[start:end])
        start = end
    if start < len(text):
        lines.append(text[start:])
    return lines


def _blank_delimited_spans(text: str, opener: str, closer: str) -> str:
    """Replace closed ``opener...closer`` spans with spaces in O(n), keeping newlines."""
    if opener not in text:
        return text
    buf = list(text)
    pos = 0
    n = len(text)
    olen = len(opener)
    clen = len(closer)
    while pos < n:
        start = text.find(opener, pos)
        if start == -1:
            break
        end = text.find(closer, start + olen)
        if end == -1:
            break
        stop = end + clen
        for k in range(start, stop):
            if buf[k] not in ("\r", "\n"):
                buf[k] = " "
        pos = stop
    return "".join(buf)


_MD_ATTR_NAME_START: frozenset[str] = frozenset("_:@#.")
_MD_ATTR_NAME_CONT: frozenset[str] = frozenset("_:-.@#")


def _match_md_opening_tag(
    text: str,
    lt_pos: int,
    *,
    enable_jsx: bool = False,
    closer_cache: _JinjaCloserCache | None = None,
    unclosed_braces: set[int] | None = None,
    brace_memo: dict[int, int] | None = None,
    dead_unquoted: set[int] | None = None,
    dead_attr_pos: set[int] | None = None,
    js_memo: _JsScanMemo | None = None,
) -> tuple[int, str, bool] | None:
    """Match a closed HTML/JSX opening tag at ``lt_pos`` or return ``None``."""
    n = len(text)
    if lt_pos + 1 >= n or not (text[lt_pos + 1].isascii() and text[lt_pos + 1].isalpha()):
        return None
    j = lt_pos + 1
    while j < n and (text[j].isalnum() or text[j] in ("-", "_", ":", ".")):
        j += 1
    tag_name = text[lt_pos + 1 : j]
    if j >= n or text[j] not in " \t\n\r\f>/":
        return None
    pending_unquoted: list[int] | None = [] if dead_unquoted is not None else None
    pending_attr_pos: list[int] | None = [] if dead_attr_pos is not None else None
    matched_tag = False
    try:
        while j < n:
            if dead_attr_pos is not None and j in dead_attr_pos:
                return None
            if pending_attr_pos is not None:
                pending_attr_pos.append(j)
            ws_start = j
            while j < n and text[j] in " \t\n\r\f":
                j += 1
            if j >= n:
                return None
            if j != ws_start:
                if dead_attr_pos is not None and j in dead_attr_pos:
                    return None
                if pending_attr_pos is not None:
                    pending_attr_pos.append(j)
            cj = text[j]
            if cj == ">":
                matched_tag = True
                return j + 1, tag_name, False
            if cj == "/":
                if j + 1 < n and text[j + 1] == ">":
                    matched_tag = True
                    return j + 2, tag_name, True
                return None
            if (
                closer_cache is not None
                and cj == "{"
                and j + 1 < n
                and text[j + 1] in ("#", "{", "%")
            ):
                closer = "}}" if text[j + 1] == "{" else ("%}" if text[j + 1] == "%" else "#}")
                end = closer_cache.find_close(text, j + 2, closer)
                if end == -1:
                    return None
                j = end + 2
                continue
            if enable_jsx and cj == "{":
                end_brace = _find_jsx_brace_end(
                    text, j + 1, unclosed_braces, brace_memo, js_memo=js_memo
                )
                if end_brace == -1:
                    return None
                j = end_brace + 1
                continue
            if not (cj.isascii() and (cj.isalpha() or cj in _MD_ATTR_NAME_START)):
                return None
            attr_start = j
            j += 1
            while (
                j < n and text[j].isascii() and (text[j].isalnum() or text[j] in _MD_ATTR_NAME_CONT)
            ):
                j += 1
            attr_lower = text[attr_start:j].lower()
            while j < n and text[j] in " \t\n\r\f":
                j += 1
            if j >= n:
                return None
            if text[j] != "=":
                continue
            j += 1
            while j < n and text[j] in " \t\n\r\f":
                j += 1
            if j >= n:
                return None
            vj = text[j]
            if vj in ("'", '"'):
                if attr_lower in _BOUND_CLASS_ATTRS:
                    end_q = _find_bound_attr_quote_end(
                        text, j + 1, vj, closer_cache, fallback_unclosed=False, js_memo=js_memo
                    )
                else:
                    end_q = text.find(vj, j + 1)
                if end_q == -1:
                    return None
                j = end_q + 1
                if j < n and text[j] not in " \t\n\r\f>/":
                    return None
            elif enable_jsx and vj == "{" and not (j + 1 < n and text[j + 1] in ("#", "{", "%")):
                end_brace = _find_jsx_brace_end(
                    text, j + 1, unclosed_braces, brace_memo, js_memo=js_memo
                )
                if end_brace == -1:
                    return None
                j = end_brace + 1
                if j < n and text[j] not in " \t\n\r\f>/":
                    return None
            else:
                val_start = j
                while j < n and text[j] not in " \t\n\r\f>\"'=<`":
                    if text[j] == "/" and j + 1 < n and text[j + 1] == ">":
                        break
                    if dead_unquoted is not None and j in dead_unquoted:
                        return None
                    if pending_unquoted is not None:
                        pending_unquoted.append(j)
                    if (
                        closer_cache is not None
                        and text[j] == "{"
                        and j + 1 < n
                        and text[j + 1] in ("#", "{", "%")
                    ):
                        closer = (
                            "}}" if text[j + 1] == "{" else ("%}" if text[j + 1] == "%" else "#}")
                        )
                        end = closer_cache.find_close(text, j + 2, closer)
                        if end == -1:
                            return None
                        j = end + 2
                        continue
                    j += 1
                if j == val_start or (j < n and text[j] in "\"'=<`"):
                    return None
        return None
    finally:
        if not matched_tag:
            if dead_unquoted is not None and pending_unquoted:
                dead_unquoted.update(pending_unquoted)
            if dead_attr_pos is not None and pending_attr_pos:
                dead_attr_pos.update(pending_attr_pos)


def _blank_inline_code_spans(text: str, *, enable_jsx: bool = False) -> str:
    """Replace CommonMark inline backtick code spans with spaces, preserving live HTML/JSX tags."""
    if "`" not in text:
        return text
    n = len(text)
    by_len: dict[int, list[int]] = {}
    pos = 0
    while True:
        found = text.find("`", pos)
        if found == -1:
            break
        end = found + 1
        while end < n and text[end] == "`":
            end += 1
        by_len.setdefault(end - found, []).append(found)
        pos = end

    buf: list[str] | None = None
    next_idx: dict[int, int] = {}
    has_brace = "{" in text
    closer_cache = _JinjaCloserCache(text) if has_brace else None
    js_memo = _JsScanMemo(text)
    dead_unquoted: set[int] = set()
    dead_attr_pos: set[int] = set()
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("`", "\\"):
            i += 2
            continue
        if ch == "<":
            matched = _match_md_opening_tag(
                text,
                i,
                enable_jsx=enable_jsx,
                closer_cache=closer_cache,
                dead_unquoted=dead_unquoted,
                dead_attr_pos=dead_attr_pos,
                js_memo=js_memo,
            )
            if matched is not None:
                tag_end, tag_name, self_closing = matched
                tag_lower = tag_name.lower()
                if not self_closing and tag_lower in _END_RAW_TAG_RE_CACHE:
                    raw_match = _END_RAW_TAG_RE_CACHE[tag_lower].search(text, tag_end)
                    if raw_match is None:
                        return text if buf is None else "".join(buf)
                    end_gt = text.find(">", raw_match.end())
                    i = n if end_gt == -1 else end_gt + 1
                else:
                    i = tag_end
                continue
            i += 1
            continue
        if ch == "`":
            end = i + 1
            while end < n and text[end] == "`":
                end += 1
            r_len = end - i
            starts = by_len.get(r_len)
            if starts is not None:
                slot = next_idx.get(r_len, 0)
                while slot < len(starts) and starts[slot] < end:
                    slot += 1
                next_idx[r_len] = slot
                if slot < len(starts):
                    stop = starts[slot] + r_len
                    if buf is None:
                        buf = list(text)
                    for k in range(i, stop):
                        if buf[k] not in ("\r", "\n"):
                            buf[k] = " "
                    i = stop
                    continue
            i = end
            continue
        i += 1
    return text if buf is None else "".join(buf)


def _build_paren_match_map(text: str, tw_open_indices: frozenset[int]) -> dict[int, int]:
    """Build an ``open_idx -> close_idx`` map for ``tw(``/``tw_merge(`` calls in O(n).

    Quote skipping activates only inside active ``tw(``/``tw_merge(`` frames so
    English apostrophes (``It's``, ``Don't``) in prose cannot swallow calls.
    """
    matches: dict[int, int] = {}
    stack: list[tuple[int, bool]] = []
    tw_depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if tw_depth > 0 and ch in ("'", '"'):
            q = ch
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "(":
            is_tw = i in tw_open_indices
            stack.append((i, is_tw))
            if is_tw:
                tw_depth += 1
        elif ch == ")" and stack:
            open_i, is_tw = stack.pop()
            if is_tw:
                tw_depth -= 1
                matches[open_i] = i
        i += 1
    return matches


def _strip_yaml_frontmatter(text: str) -> tuple[str, int]:
    """Return ``(body, start_offset)`` skipping closed leading YAML frontmatter."""
    if not text.startswith("---"):
        return text, 0
    lines = _split_lines_keepends(text)
    if not lines or lines[0].strip() != "---":
        return text, 0
    offset = len(lines[0])
    for line in lines[1:]:
        offset += len(line)
        if _FRONTMATTER_END_RE.match(line):
            return text[offset:], offset
    return text, 0


def _scan_standalone_attrs_and_tw(
    text: str,
    collector: _ScanCollector,
    *,
    source_kind: str,
) -> None:
    """Extract only explicit quoted/braced class attrs and ``tw()``/``tw_merge()`` calls."""
    closer_cache = _JinjaCloserCache(text)
    n = len(text)
    attr_matches = list(_STANDALONE_ATTR_RE.finditer(text))
    brace_opens = [m.end() - 1 for m in attr_matches if m.group("lead") == "{"]
    brace_map = (
        _build_jsx_brace_map(text, frozenset(brace_opens), brace_opens[0]) if brace_opens else None
    )
    covered_brace_until = -1
    for match in attr_matches:
        attr = match.group("attr")
        lead = match.group("lead")
        val_start = match.end()
        if lead in ("'", '"'):
            pos = val_start
            while pos < n:
                c = text[pos]
                if c == "\\" and pos + 1 < n:
                    pos += 2
                    continue
                if c == lead:
                    break
                pos += 1
            raw_val = text[val_start:pos]
            if attr.lower() in _BOUND_CLASS_ATTRS:
                _scan_js_class_expr(
                    raw_val, val_start, collector, closer_cache, source_kind="bound-class"
                )
            else:
                _extract_jinja_attr_value(raw_val, val_start, collector, closer_cache, source_kind)
        else:
            if val_start < covered_brace_until or brace_map is None:
                continue
            end_brace = brace_map.get(val_start - 1)
            if end_brace is None:
                continue
            covered_brace_until = end_brace + 1
            _scan_js_class_expr(
                text[val_start:end_brace],
                val_start,
                collector,
                closer_cache,
                source_kind=source_kind,
            )

    tw_matches = list(_STANDALONE_TW_RE.finditer(text))
    if not tw_matches:
        return
    tw_open_indices = frozenset(m.end() - 1 for m in tw_matches)
    paren_map = _build_paren_match_map(text, tw_open_indices)
    covered_until = -1
    for match in tw_matches:
        open_idx = match.end() - 1
        if open_idx < covered_until:
            continue
        close_idx = paren_map.get(open_idx)
        if close_idx is None:
            continue
        covered_until = close_idx + 1
        fn = match.group("fn")
        arg_text = text[open_idx + 1 : close_idx]
        is_merge = fn == "tw_merge"
        _extract_jinja_expr_classes(
            f"{fn}({arg_text})",
            open_idx - len(fn),
            collector,
            mode="standalone",
            source_kind="tw" if not is_merge else "tw_merge",
            emit_element=not is_merge,
        )


def _scan_markdown_prose_chunk(
    chunk: str,
    base_offset: int,
    collector: _ScanCollector,
    *,
    source_kind: str,
    enable_jsx: bool,
) -> None:
    """Scan Markdown prose outside code fences for inline HTML/JSX and explicit attrs."""
    sub = _ScanCollector(
        collector.path,
        chunk,
        line_offset=collector.mapper.line_col(base_offset)[0] - 1 + collector.line_offset,
    )
    # Strip comments first so unmatched backticks inside comments cannot mask live markup,
    # then strip inline backtick code spans while preserving exact char offsets and newlines.
    no_comments = _blank_delimited_spans(chunk, "<!--", "-->")
    if enable_jsx:
        no_comments = _blank_delimited_spans(no_comments, "{/*", "*/}")
    cleaned = _blank_inline_code_spans(no_comments, enable_jsx=enable_jsx)
    cleaned_closer_cache = _JinjaCloserCache(cleaned)
    cleaned_js_memo = _JsScanMemo(cleaned)

    _scan_markup(
        cleaned,
        sub,
        source_kind=source_kind,
        case_sensitive=False,
        extra_plain_attrs=_MD_EXTRA_ATTRS,
        enable_jsx=enable_jsx,
        closer_cache=cleaned_closer_cache,
        js_memo=cleaned_js_memo,
    )
    # Blank out <tag ...> spans (quote-, JSX-brace-, and Jinja-aware) handled by _scan_markup.
    buf = list(cleaned)
    i = 0
    clen = len(cleaned)
    while i < clen:
        if (
            cleaned[i] == "<"
            and i + 1 < clen
            and cleaned[i + 1].isascii()
            and cleaned[i + 1].isalpha()
        ):
            name_start = i + 1
            j = name_start
            while j < clen and (cleaned[j].isalnum() or cleaned[j] in ("-", "_", ":", ".")):
                j += 1
            tag_lower = cleaned[name_start:j].lower()
            self_closing = False
            tag_closed = False
            in_q: str | None = None
            attr_buf_start = -1
            last_attr_lower = ""
            saw_eq = False
            while j < clen:
                cj = cleaned[j]
                if in_q is not None:
                    if cj == in_q:
                        in_q = None
                    j += 1
                    continue
                if cj in ("'", '"'):
                    if saw_eq and last_attr_lower in _BOUND_CLASS_ATTRS:
                        end_q = _find_bound_attr_quote_end(
                            cleaned,
                            j + 1,
                            cj,
                            cleaned_closer_cache,
                            fallback_unclosed=True,
                            js_memo=cleaned_js_memo,
                        )
                        j = clen if end_q == -1 or end_q >= clen else end_q + 1
                        saw_eq = False
                        last_attr_lower = ""
                        continue
                    in_q = cj
                    saw_eq = False
                    last_attr_lower = ""
                    j += 1
                    continue
                if cj == "{" and j + 1 < clen and cleaned[j + 1] in ("#", "{", "%"):
                    closer = (
                        "}}" if cleaned[j + 1] == "{" else ("%}" if cleaned[j + 1] == "%" else "#}")
                    )
                    end = cleaned_closer_cache.find_close(cleaned, j + 2, closer)
                    j = clen if end == -1 else end + 2
                    continue
                if enable_jsx and cj == "{":
                    end_brace = _find_jsx_brace_end(cleaned, j + 1, js_memo=cleaned_js_memo)
                    j = clen if end_brace == -1 else end_brace + 1
                    saw_eq = False
                    last_attr_lower = ""
                    continue
                if cj == "/" and j + 1 < clen and cleaned[j + 1] == ">":
                    j += 2
                    self_closing = True
                    tag_closed = True
                    break
                if cj == ">":
                    j += 1
                    tag_closed = True
                    break
                if cj == "=":
                    if attr_buf_start != -1:
                        last_attr_lower = cleaned[attr_buf_start:j].strip().lower()
                        attr_buf_start = -1
                    saw_eq = True
                elif cj in " \t\n\r\f":
                    if attr_buf_start != -1:
                        last_attr_lower = cleaned[attr_buf_start:j].lower()
                        attr_buf_start = -1
                elif not saw_eq and attr_buf_start == -1:
                    attr_buf_start = j
                elif saw_eq:
                    saw_eq = False
                    last_attr_lower = ""
                j += 1
            blank_end = j
            if tag_closed and not self_closing and tag_lower in _END_RAW_TAG_RE_CACHE:
                raw_match = _END_RAW_TAG_RE_CACHE[tag_lower].search(cleaned, j)
                if raw_match is None:
                    blank_end = clen
                else:
                    end_gt = cleaned.find(">", raw_match.end())
                    blank_end = clen if end_gt == -1 else end_gt + 1
            for k in range(i, blank_end):
                if buf[k] not in ("\r", "\n"):
                    buf[k] = " "
            i = blank_end
            continue
        i += 1
    blanked = "".join(buf)
    _scan_standalone_attrs_and_tw(blanked, sub, source_kind=source_kind)
    collector.candidates.update(sub.candidates)
    collector.elements.extend(sub.elements)
    collector.dynamic_findings.extend(sub.dynamic_findings)


def _scan_markdown(text: str, collector: _ScanCollector, *, is_mdx: bool) -> None:
    body, body_offset = _strip_yaml_frontmatter(text)
    lines = _split_lines_keepends(body)
    pos = body_offset
    prose_buf: list[str] = []
    prose_start = body_offset

    in_fence = False
    fence_char = ""
    fence_len = 0
    fence_lang = ""
    fence_lines: list[str] = []
    fence_start_line = 1

    def _flush_prose() -> None:
        if prose_buf:
            _scan_markdown_prose_chunk(
                "".join(prose_buf),
                prose_start,
                collector,
                source_kind="markdown",
                enable_jsx=is_mdx,
            )
            prose_buf.clear()

    def _flush_fence() -> None:
        if not fence_lines:
            return
        block = "".join(fence_lines)
        lang = fence_lang.strip().split()[0].lower() if fence_lang.strip() else ""
        line_offset = fence_start_line - 1
        if lang in _PY_FENCE_LANGS:
            py_res = _scan_python_text(block, collector.path, line_offset=line_offset)
            if py_res is not None:
                collector.candidates.update(py_res[0])
                collector.elements.extend(py_res[1])
                collector.dynamic_findings.extend(py_res[2])
            else:
                sub = _ScanCollector(collector.path, block, line_offset=line_offset)
                _scan_standalone_attrs_and_tw(block, sub, source_kind="markdown")
                collector.candidates.update(sub.candidates)
                collector.elements.extend(sub.elements)
                collector.dynamic_findings.extend(sub.dynamic_findings)
        elif lang in _MARKUP_FENCE_LANGS:
            sub = _ScanCollector(collector.path, block, line_offset=line_offset)
            _scan_markup(
                block,
                sub,
                source_kind="markdown",
                case_sensitive=(lang in ("svg", "xml")),
                extra_plain_attrs=_MD_EXTRA_ATTRS,
                enable_jsx=(lang in ("jsx", "tsx", "mdx")),
            )
            collector.candidates.update(sub.candidates)
            collector.elements.extend(sub.elements)
            collector.dynamic_findings.extend(sub.dynamic_findings)
        else:
            sub = _ScanCollector(collector.path, block, line_offset=line_offset)
            _scan_standalone_attrs_and_tw(block, sub, source_kind="markdown")
            collector.candidates.update(sub.candidates)
            collector.elements.extend(sub.elements)
            collector.dynamic_findings.extend(sub.dynamic_findings)
        fence_lines.clear()

    for line in lines:
        line_no_eol = line.rstrip("\r\n")
        if not in_fence:
            m = _FENCE_OPEN_RE.match(line_no_eol)
            if m is not None:
                marker = m.group(1)
                info = m.group(2)
                # Backtick fence info strings may not contain backticks per CommonMark.
                if not (marker[0] == "`" and "`" in info):
                    _flush_prose()
                    in_fence = True
                    fence_char = marker[0]
                    fence_len = len(marker)
                    fence_lang = info
                    fence_start_line = collector.mapper.line_col(pos)[0] + 1
                    pos += len(line)
                    continue
            if not prose_buf:
                prose_start = pos
            prose_buf.append(line)
        else:
            stripped_lead = line_no_eol.lstrip(" ")
            lead_spaces = len(line_no_eol) - len(stripped_lead)
            if (
                lead_spaces <= 3
                and stripped_lead.startswith(fence_char * fence_len)
                and stripped_lead.lstrip(fence_char).strip(" \t") == ""
            ):
                _flush_fence()
                in_fence = False
            else:
                fence_lines.append(line)
        pos += len(line)

    if in_fence:
        _flush_fence()
    else:
        _flush_prose()


def _scan_text_strict(text: str, collector: _ScanCollector) -> None:
    _scan_standalone_attrs_and_tw(text, collector, source_kind="text")


# ---------------------------------------------------------------------------
# Python AST extractor, mapping-dict classifier & dynamic gap detector
# ---------------------------------------------------------------------------


class _PlaceholderType:
    """Typed sentinel representing a ``.format()`` or ``%`` substitution slot."""

    __slots__ = ()


_PLACEHOLDER = _PlaceholderType()
_Segment: TypeAlias = str | ast.expr | _PlaceholderType

_CLASS_KWARGS: frozenset[str] = frozenset({"cls", "class_", "className", "_class"})
_CLASS_DICT_KEYS: frozenset[str] = frozenset({"class", "cls", "className", "class_"})
_CLASS_ASSIGN_NAMES: frozenset[str] = frozenset({"cls", "class_", "className", "_class"})
_TW_RECEIVER_ROOTS: frozenset[str] = frozenset({"pywind", "self", "cls", "pw"})

_PRINTF_SPEC_RE = re.compile(
    r"%(?:\([^)]*\))?[#0\- +]*(?:\*|[1-9]\d*)?(?:\.(?:\*|\d+))?[hlL]?[diouxXeEfFgGcrsba%]"
)
_SQL_SELECT_RE = re.compile(r"(?:^|\s)SELECT\s", re.IGNORECASE)
_SQL_FROM_RE = re.compile(r"\sFROM(?:\s|$)", re.IGNORECASE)
_SQL_OTHER_RE = re.compile(
    r"(?:^|\s)(?:INSERT\s+INTO\s+\S+\s+VALUES|"
    r"UPDATE\s+\S+\s+SET|DELETE\s+FROM\s+\S+)(?:\s|$)",
    re.IGNORECASE,
)


def _is_sql_string(text: str) -> bool:
    """Return ``True`` when ``text`` contains a SQL DML pattern in linear time."""
    if not text:
        return False
    upper = text.upper()
    has_from = "FROM" in upper
    if has_from and "SELECT" in upper:
        match = _SQL_SELECT_RE.search(text)
        if match is not None and _SQL_FROM_RE.search(text, match.end() + 1) is not None:
            return True
    if (has_from and "DELETE" in upper) or "VALUES" in upper or "SET" in upper:
        return _SQL_OTHER_RE.search(text) is not None
    return False


_COLOR_FAMILIES: tuple[str, ...] = (
    "amber",
    "blue",
    "cyan",
    "emerald",
    "fuchsia",
    "gray",
    "green",
    "indigo",
    "lime",
    "mauve",
    "mist",
    "neutral",
    "olive",
    "orange",
    "pink",
    "purple",
    "red",
    "rose",
    "sky",
    "slate",
    "stone",
    "taupe",
    "teal",
    "violet",
    "yellow",
    "zinc",
)
_SHADES: frozenset[str] = frozenset(
    {"50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950"}
)
_FILE_EXT_REJECT: tuple[str, ...] = (
    ".csv",
    ".css",
    ".html",
    ".j2",
    ".jinja",
    ".js",
    ".json",
    ".jpg",
    ".log",
    ".md",
    ".png",
    ".py",
    ".sql",
    ".svg",
    ".toml",
    ".ts",
    ".txt",
    ".woff2",
    ".xml",
    ".yaml",
    ".yml",
)

_TIER1_VARIANTS: frozenset[str] = frozenset(
    {
        "active",
        "after",
        "before",
        "contrast-less",
        "contrast-more",
        "dark",
        "focus",
        "focus-visible",
        "focus-within",
        "forced-colors",
        "hover",
        "lg",
        "ltr",
        "marker",
        "md",
        "motion-reduce",
        "motion-safe",
        "placeholder",
        "print",
        "rtl",
        "selection",
        "sm",
        "xl",
        "2xl",
        "@xs",
        "@sm",
        "@md",
        "@lg",
        "@xl",
        "@2xl",
        "@3xl",
        "@4xl",
        "@5xl",
        "@6xl",
        "@7xl",
    }
)
_TIER1_VARIANT_PREFIXES: tuple[str, ...] = (
    "group-",
    "peer-",
    "data-[",
    "aria-[",
    "has-[",
    "max-",
    "min-[",
    "@min-[",
    "@max-",
)
_EXTRA_CLASS_VARIANTS: frozenset[str] = _TIER1_VARIANTS | frozenset(
    {
        "checked",
        "disabled",
        "empty",
        "enabled",
        "even",
        "first",
        "last",
        "odd",
        "only",
        "open",
        "visited",
    }
)

_TIER1_DYNAMIC_ROOTS: tuple[str, ...] = (
    "bg-linear-",
    "bg-radial-",
    "bg-conic-",
    "bg-size-",
    "bg-position-",
    "bg-opacity-",
    "bg-",
    "text-opacity-",
    "text-shadow-",
    "text-",
    "font-",
    "tracking-",
    "decoration-",
    "underline-offset-",
    "accent-",
    "caret-",
    "fill-",
    "stroke-",
    "placeholder-opacity-",
    "placeholder-",
    "line-clamp-",
    "indent-",
    "px-",
    "py-",
    "pt-",
    "pb-",
    "pl-",
    "pr-",
    "ps-",
    "pe-",
    "pbs-",
    "pbe-",
    "mx-",
    "my-",
    "mt-",
    "mb-",
    "ml-",
    "mr-",
    "ms-",
    "me-",
    "mbs-",
    "mbe-",
    "gap-x-",
    "gap-y-",
    "space-x-",
    "space-y-",
    "min-w-",
    "max-w-",
    "min-h-",
    "max-h-",
    "min-inline-",
    "max-inline-",
    "min-block-",
    "max-block-",
    "scroll-mx-",
    "scroll-my-",
    "scroll-mt-",
    "scroll-mb-",
    "scroll-ml-",
    "scroll-mr-",
    "scroll-m-",
    "scroll-px-",
    "scroll-py-",
    "scroll-pt-",
    "scroll-pb-",
    "scroll-pl-",
    "scroll-pr-",
    "scroll-p-",
    "grid-cols-",
    "grid-rows-",
    "auto-cols-",
    "auto-rows-",
    "col-span-",
    "col-start-",
    "col-end-",
    "row-span-",
    "row-start-",
    "row-end-",
    "flex-",
    "shrink-",
    "grow-",
    "basis-",
    "justify-",
    "items-",
    "place-items-",
    "place-content-",
    "place-self-",
    "self-",
    "inset-x-",
    "inset-y-",
    "inset-s-",
    "inset-e-",
    "inset-bs-",
    "inset-be-",
    "rounded-ss-",
    "rounded-se-",
    "rounded-es-",
    "rounded-ee-",
    "rounded-tl-",
    "rounded-tr-",
    "rounded-br-",
    "rounded-bl-",
    "rounded-s-",
    "rounded-e-",
    "rounded-t-",
    "rounded-r-",
    "rounded-b-",
    "rounded-l-",
    "rounded-",
    "border-opacity-",
    "border-spacing-",
    "border-",
    "divide-x-",
    "divide-y-",
    "divide-opacity-",
    "divide-",
    "outline-offset-",
    "outline-",
    "ring-offset-",
    "ring-opacity-",
    "ring-",
    "inset-ring-",
    "inset-shadow-",
    "drop-shadow-",
    "shadow-",
    "opacity-",
    "blur-",
    "backdrop-blur-",
    "backdrop-brightness-",
    "backdrop-contrast-",
    "backdrop-grayscale-",
    "backdrop-hue-rotate-",
    "backdrop-invert-",
    "backdrop-opacity-",
    "backdrop-saturate-",
    "backdrop-sepia-",
    "brightness-",
    "hue-rotate-",
    "saturate-",
    "sepia-",
    "scrollbar-thumb-",
    "scrollbar-track-",
    "translate-x-",
    "translate-y-",
    "translate-z-",
    "translate-",
    "scale-x-",
    "scale-y-",
    "scale-z-",
    "scale-",
    "rotate-x-",
    "rotate-y-",
    "rotate-z-",
    "rotate-",
    "skew-x-",
    "skew-y-",
    "skew-",
    "duration-",
    "delay-",
    "ease-",
    "animate-",
    "transition-",
    "will-change-",
    "perspective-origin-",
    "perspective-",
    "mask-linear-",
    "mask-radial-",
    "mask-conic-",
    "mask-x-from-",
    "mask-x-to-",
    "mask-y-from-",
    "mask-y-to-",
    "mask-t-from-",
    "mask-t-to-",
    "mask-r-from-",
    "mask-r-to-",
    "mask-b-from-",
    "mask-b-to-",
    "mask-l-from-",
    "mask-l-to-",
)
_TIER2_DYNAMIC_ROOTS: tuple[str, ...] = (
    "p-",
    "m-",
    "w-",
    "h-",
    "z-",
    "from-",
    "via-",
    "to-",
    "order-",
    "row-",
    "col-",
    "tab-",
    "top-",
    "left-",
    "right-",
    "bottom-",
    "inset-",
    "start-",
    "end-",
    "block-",
    "inline-",
    "object-",
    "list-",
    "content-",
    "size-",
    "aspect-",
    "align-",
    "origin-",
    "cursor-",
    "filter-",
    "mask-",
    "zoom-",
    "invert-",
    "contrast-",
    "grayscale-",
    "overflow-",
    "leading-",
    "gap-",
)
_COLOR_ROOT_PREFIXES: tuple[str, ...] = (
    "bg-",
    "text-",
    "border-",
    "ring-",
    "outline-",
    "fill-",
    "stroke-",
    "accent-",
    "caret-",
    "decoration-",
    "divide-",
    "from-",
    "via-",
    "to-",
    "shadow-",
    "inset-ring-",
    "inset-shadow-",
    "placeholder-",
)
_SOFT_THEME_ROOT_PREFIXES: tuple[str, ...] = (
    "bg-",
    "border-",
    "ring-",
    "outline-",
    "fill-",
    "stroke-",
    "accent-",
    "caret-",
    "decoration-",
    "divide-",
    "from-",
    "via-",
    "to-",
    "shadow-",
    "rounded-",
    "inset-ring-",
    "inset-shadow-",
    "placeholder-",
)
_TIER_A_STATIC: frozenset[str] = frozenset(
    {
        "inline-flex",
        "inline-grid",
        "inline-block",
        "flex-row",
        "flex-row-reverse",
        "flex-col",
        "flex-col-reverse",
        "flex-wrap",
        "flex-nowrap",
        "flex-1",
        "flex-auto",
        "flex-initial",
        "flex-none",
        "items-start",
        "items-end",
        "items-center",
        "items-baseline",
        "items-stretch",
        "justify-start",
        "justify-end",
        "justify-center",
        "justify-between",
        "justify-around",
        "justify-evenly",
        "self-auto",
        "self-start",
        "self-end",
        "self-center",
        "self-stretch",
        "place-items-center",
        "place-content-center",
        "mx-auto",
        "my-auto",
        "w-full",
        "w-fit",
        "w-auto",
        "w-screen",
        "w-min",
        "w-max",
        "h-full",
        "h-fit",
        "h-auto",
        "h-screen",
        "h-min",
        "h-max",
        "min-h-screen",
        "min-h-0",
        "min-w-0",
        "bg-white",
        "bg-black",
        "bg-transparent",
        "bg-current",
        "text-white",
        "text-black",
        "text-transparent",
        "text-current",
        "text-left",
        "text-center",
        "text-right",
        "text-justify",
        "text-xs",
        "text-sm",
        "text-base",
        "text-lg",
        "text-xl",
        "font-thin",
        "font-extralight",
        "font-light",
        "font-normal",
        "font-medium",
        "font-semibold",
        "font-bold",
        "font-extrabold",
        "font-black",
        "font-sans",
        "font-serif",
        "font-mono",
        "whitespace-nowrap",
        "whitespace-pre",
        "whitespace-normal",
        "break-words",
        "break-all",
        "line-through",
        "no-underline",
        "normal-case",
        "overflow-hidden",
        "overflow-auto",
        "overflow-scroll",
        "overflow-visible",
        "overflow-x-auto",
        "overflow-y-auto",
        "sr-only",
        "not-sr-only",
        "pointer-events-none",
        "pointer-events-auto",
        "select-none",
        "select-text",
        "select-all",
        "cursor-pointer",
        "cursor-default",
        "cursor-not-allowed",
        "transition-none",
        "transition-all",
        "transition-colors",
        "transition-opacity",
        "transition-shadow",
        "transition-transform",
        "ease-linear",
        "ease-in",
        "ease-out",
        "ease-in-out",
        "animate-none",
        "animate-spin",
        "animate-ping",
        "animate-pulse",
        "animate-bounce",
        "object-cover",
        "object-contain",
        "object-center",
        "border-solid",
        "border-dashed",
        "border-dotted",
        "border-none",
        "border-collapse",
        "list-none",
        "list-disc",
        "list-decimal",
        "rounded-none",
        "rounded-full",
        "shadow-none",
        "outline-none",
        "ring-inset",
        "appearance-none",
        "box-border",
        "box-content",
        "col-span-full",
        "row-span-full",
        "grow-0",
        "shrink-0",
        "backdrop-blur",
        "drop-shadow",
    }
)
_TIER_B_STATIC: frozenset[str] = frozenset(
    {
        "flex",
        "grid",
        "block",
        "inline",
        "hidden",
        "table",
        "static",
        "fixed",
        "absolute",
        "relative",
        "sticky",
        "visible",
        "invisible",
        "collapse",
        "container",
        "border",
        "rounded",
        "shadow",
        "outline",
        "ring",
        "truncate",
        "uppercase",
        "lowercase",
        "capitalize",
        "italic",
        "underline",
        "overline",
        "transition",
        "transform",
        "resize",
        "isolate",
        "contents",
        "ordinal",
        "antialiased",
        "grow",
        "shrink",
        "blur",
        "invert",
        "grayscale",
        "sepia",
        "filter",
        "zoom",
    }
)
_SIZE_KEYWORDS: frozenset[str] = frozenset(
    {"xs", "sm", "md", "lg", "xl", "2xl", "3xl", "4xl", "5xl", "6xl", "7xl", "8xl", "9xl"}
)
_VALUE_KEYWORDS: frozenset[str] = frozenset(
    {
        "auto",
        "black",
        "current",
        "fit",
        "full",
        "inherit",
        "initial",
        "max",
        "min",
        "none",
        "prose",
        "px",
        "screen",
        "transparent",
        "white",
        "tight",
        "tighter",
        "snug",
        "normal",
        "relaxed",
        "loose",
        "wide",
        "wider",
        "widest",
        "inner",
    }
)
_FUNCTIONAL_ROOTS_RE = re.compile(
    r"^(?:p|px|py|pt|pb|pl|pr|ps|pe|pbs|pbe|m|mx|my|mt|mb|ml|mr|ms|me|mbs|mbe|"
    r"gap|gap-x|gap-y|space-x|space-y|w|h|size|min-w|max-w|min-h|max-h|"
    r"top|right|bottom|left|inset|inset-x|inset-y|start|end|z|opacity|scale|scale-x|scale-y|"
    r"rotate|skew-x|skew-y|translate-x|translate-y|duration|delay|blur|brightness|contrast|"
    r"saturate|sepia|hue-rotate|invert|grayscale|grid-cols|grid-rows|col-span|col-start|col-end|"
    r"row-span|row-start|row-end|order|basis|aspect|leading|tracking|indent|line-clamp|"
    r"rounded|rounded-[seltbr]|rounded-(?:ss|se|es|ee|tl|tr|br|bl)|"
    r"border|border-[seltbrxy]|border-spacing|outline|outline-offset|ring|ring-offset|"
    r"divide-[xy]|shadow|drop-shadow|inset-shadow|inset-ring|text|bg|from|via|to|"
    r"fill|stroke|accent|caret|decoration|underline-offset|placeholder|font)-(.+)$"
)
_COLOR_SHADE_RE = re.compile(
    r"^(?:bg|text|border|ring|outline|fill|stroke|accent|caret|decoration|divide|"
    r"from|via|to|shadow|inset-ring|inset-shadow|placeholder)-"
    r"[a-z]+(?:-[a-z]+)*-(?:50|100|200|300|400|500|600|700|800|900|950)$"
)
_NUM_OR_FRAC_RE = re.compile(r"^\d+(?:\.\d+)?(?:/\d+)?$")
_ARB_PROP_RE = re.compile(r"^\[(?:--)?[a-z][a-z0-9-]*:[^\s\]]+\]$")
_SHADE_SUFFIX_RE = re.compile(r"^-(?:50|100|200|300|400|500|600|700|800|900|950)(?:\b|/)")
_COLOR_FAMILY_SHADE_RE = re.compile(
    r"^-(?:" + "|".join(_COLOR_FAMILIES) + r")-(?:50|100|200|300|400|500|600|700|800|900|950)\b"
)
_SOFT_THEME_TOKEN_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_PLAIN_WORD_RE = re.compile(r"^[a-z]{2,}$")


def _strip_variant_prefixes(token: str, known_variants: frozenset[str]) -> tuple[list[str], str]:
    """Split bracket-/paren-aware variant prefixes off ``token``."""
    variants: list[str] = []
    pos = 0
    n = len(token)
    while pos < n:
        bd = 0
        pd = 0
        colon = -1
        for i in range(pos, n):
            c = token[i]
            if c == "[":
                bd += 1
            elif c == "]":
                bd = max(0, bd - 1)
            elif c == "(":
                pd += 1
            elif c == ")":
                pd = max(0, pd - 1)
            elif c == ":" and bd == 0 and pd == 0:
                colon = i
                break
        if colon == -1:
            break
        prefix = token[pos:colon]
        base_prefix = prefix.split("/", 1)[0]
        if base_prefix in known_variants or any(
            prefix.startswith(vp) for vp in _TIER1_VARIANT_PREFIXES
        ):
            variants.append(prefix)
            pos = colon + 1
        else:
            break
    return variants, token[pos:]


def _token_outside_brackets(token: str) -> str:
    out: list[str] = []
    bd = 0
    pd = 0
    for ch in token:
        if ch == "[":
            bd += 1
        elif ch == "]":
            bd = max(0, bd - 1)
        elif ch == "(":
            pd += 1
        elif ch == ")":
            pd = max(0, pd - 1)
        elif bd == 0 and pd == 0:
            out.append(ch)
    return "".join(out)


def _passes_dict_token_guard(token: str) -> bool:
    if not _is_valid_candidate_token(token):
        return False
    outside = _token_outside_brackets(token)
    if any(ch.isupper() or ch == "_" for ch in outside):
        return False
    if any(bad in outside for bad in ("://", "\\", ";", ",", '"', "'", "`", "<", ">", "?", "=")):
        return False
    if outside.startswith(("/", "./", "../", "#")):
        return False
    if outside.startswith("@") and not outside.startswith(
        (
            "@container",
            "@sm:",
            "@md:",
            "@lg:",
            "@xl:",
            "@2xl:",
            "@3xl:",
            "@4xl:",
            "@5xl:",
            "@6xl:",
            "@7xl:",
            "@min-",
            "@max-",
        )
    ):
        return False
    lower = outside.lower()
    if lower.endswith(".") or lower.endswith(_FILE_EXT_REJECT):
        return False
    if "/" in outside:
        _, body = _strip_variant_prefixes(token, _EXTRA_CLASS_VARIANTS)
        parts = body.split("/")
        if len(parts) != 2:
            return False
        left, right = parts
        if not (
            right.isdigit()
            or right in ("oklch", "srgb", "hsl", "oklab")
            or right.startswith(("[", "("))
            or right in _VALUE_KEYWORDS
        ) and not _NUM_OR_FRAC_RE.match(left.split("-")[-1] + "/" + right):
            return False
    return True


def _is_tier_a_token(token: str) -> bool:
    if not _passes_dict_token_guard(token):
        return False
    if _ARB_PROP_RE.match(token):
        return True
    cleaned = token.strip("!")
    variants, body = _strip_variant_prefixes(cleaned, _EXTRA_CLASS_VARIANTS)
    if not body:
        return False
    if body.startswith("-"):
        body = body[1:]
    if "/" in body and not body.endswith("]"):
        body_no_mod, _ = body.split("/", 1)
    else:
        body_no_mod = body

    if (variants and body_no_mod.islower()) or (
        variants and all(c.islower() or c.isdigit() or c in "-[]()/_.," for c in body)
    ):
        return True
    if body_no_mod in _TIER_A_STATIC:
        return True
    if _COLOR_SHADE_RE.match(body_no_mod):
        return True
    match = _FUNCTIONAL_ROOTS_RE.match(body_no_mod)
    if match is not None:
        val = match.group(1)
        if (
            _NUM_OR_FRAC_RE.match(val)
            or val in _SIZE_KEYWORDS
            or val in _VALUE_KEYWORDS
            or (val.startswith("[") and val.endswith("]"))
            or (val.startswith("(") and val.endswith(")"))
        ):
            return True
    return False


def _is_soft_theme_token(token: str) -> bool:
    if not _passes_dict_token_guard(token):
        return False
    cleaned = token.strip("!")
    _, body = _strip_variant_prefixes(cleaned, _EXTRA_CLASS_VARIANTS)
    if "/" in body:
        body = body.split("/", 1)[0]
    for prefix in _SOFT_THEME_ROOT_PREFIXES:
        if body.startswith(prefix):
            rest = body[len(prefix) :]
            if _SOFT_THEME_TOKEN_RE.match(rest):
                return True
    return False


def _try_fold_str(node: ast.expr) -> str | None:
    """Iteratively constant-fold pure string literals and ``+`` chains."""
    stack: list[ast.expr] = [node]
    parts: list[str] = []
    steps = 0
    while stack:
        steps += 1
        if steps > 1024:
            return None
        cur = stack.pop()
        if isinstance(cur, ast.Constant) and isinstance(cur.value, str):
            parts.append(cur.value)
        elif isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add):
            stack.append(cur.right)
            stack.append(cur.left)
        elif isinstance(cur, ast.JoinedStr):
            sub: list[str] = []
            for item in cur.values:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    sub.append(item.value)
                elif (
                    isinstance(item, ast.FormattedValue)
                    and item.conversion == -1
                    and item.format_spec is None
                    and isinstance(item.value, ast.Constant)
                    and isinstance(item.value.value, str)
                ):
                    sub.append(item.value.value)
                else:
                    return None
            parts.append("".join(sub))
        else:
            return None
    return "".join(parts)


def _flatten_add_chain(node: ast.BinOp) -> list[ast.expr]:
    """Iteratively flatten a chain of ``ast.Add`` binary operations left-to-right."""
    stack: list[ast.expr] = [node.right, node.left]
    out: list[ast.expr] = []
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add):
            stack.append(cur.right)
            stack.append(cur.left)
        else:
            out.append(cur)
    return out


def _collect_add_ids(node: ast.BinOp, target: set[int]) -> None:
    stack: list[ast.expr] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add):
            target.add(id(cur))
            stack.append(cur.right)
            stack.append(cur.left)


def _coalesce_segments(raw_segs: Sequence[_Segment]) -> list[_Segment]:
    out: list[_Segment] = []
    for seg in raw_segs:
        if isinstance(seg, str):
            if not seg:
                continue
            if out and isinstance(out[-1], str):
                out[-1] += seg
            else:
                out.append(seg)
        else:
            out.append(seg)
    return out


def _parse_format_segments(tmpl: str) -> list[_Segment] | None:
    segs: list[_Segment] = []
    try:
        parsed = list(string.Formatter().parse(tmpl))
    except ValueError:
        return None
    for literal, field_name, _, _ in parsed:
        if literal:
            segs.append(literal)
        if field_name is not None:
            segs.append(_PLACEHOLDER)
    return segs


def _parse_printf_segments(tmpl: str) -> list[_Segment]:
    segs: list[_Segment] = []
    pos = 0
    for match in _PRINTF_SPEC_RE.finditer(tmpl):
        if match.start() > pos:
            segs.append(tmpl[pos : match.start()])
        spec = match.group(0)
        segs.append("%" if spec == "%%" else _PLACEHOLDER)
        pos = match.end()
    if pos < len(tmpl):
        segs.append(tmpl[pos:])
    return segs


def _analyze_segments(
    raw_segs: Sequence[_Segment],
) -> tuple[list[str], bool, list[ast.expr], list[ast.expr], list[tuple[str, str]]]:
    """Partition template segments into intact tokens, split/whole exprs, and glued chunks."""
    segs = _coalesce_segments(raw_segs)
    n = len(segs)
    intact_tokens: list[str] = []
    has_token_split = False
    split_exprs: list[ast.expr] = []
    whole_exprs: list[ast.expr] = []
    glued_chunks: list[tuple[str, str]] = []

    for i, seg in enumerate(segs):
        if isinstance(seg, str):
            touches_left = i > 0 and not isinstance(segs[i - 1], str)
            touches_right = i + 1 < n and not isinstance(segs[i + 1], str)
            start = 0
            end = len(seg)
            if touches_left and not seg[0].isspace():
                has_token_split = True
                while start < end and not seg[start].isspace():
                    start += 1
            if touches_right and end > start and not seg[end - 1].isspace():
                has_token_split = True
                while end > start and not seg[end - 1].isspace():
                    end -= 1
            if end > start:
                intact_tokens.extend(_tokenize_classes(seg[start:end]))
        else:
            prev = segs[i - 1] if i > 0 else None
            nxt = segs[i + 1] if i + 1 < n else None
            left_glued = prev is not None and (not isinstance(prev, str) or not prev[-1].isspace())
            right_glued = nxt is not None and (not isinstance(nxt, str) or not nxt[0].isspace())
            if left_glued or right_glued:
                has_token_split = True
                if isinstance(seg, ast.expr):
                    split_exprs.append(seg)
                left_partial = ""
                if isinstance(prev, str) and left_glued:
                    ws = len(prev) - 1
                    while ws >= 0 and not prev[ws].isspace():
                        ws -= 1
                    left_partial = prev[ws + 1 :]
                right_partial = ""
                if isinstance(nxt, str) and right_glued:
                    sp = 0
                    while sp < len(nxt) and not nxt[sp].isspace():
                        sp += 1
                    right_partial = nxt[:sp]
                glued_chunks.append((left_partial, right_partial))
            elif isinstance(seg, ast.expr):
                whole_exprs.append(seg)

    return intact_tokens, has_token_split, split_exprs, whole_exprs, glued_chunks


def _is_outside_dynamic_utility(
    glued_chunks: Sequence[tuple[str, str]],
    intact_tokens: Sequence[str],
    all_static_text: str,
) -> bool:
    """High-precision filter flagging dynamic utility interpolation outside class contexts."""
    if _is_sql_string(all_static_text):
        return False
    has_tier_a_intact = any(_is_tier_a_token(tok) for tok in intact_tokens)
    for left_raw, right_raw in glued_chunks:
        combined_check = left_raw + right_raw
        if any(
            bad in combined_check
            for bad in ("://", "\\", "..", "?", "&", ";", ",", '"', "'", "`", "<", ">")
        ):
            continue
        if "=" in _token_outside_brackets(combined_check):
            continue
        if left_raw.startswith(("/", "./", "../", "#")):
            continue
        lower_right = right_raw.lower()
        if lower_right.endswith(_FILE_EXT_REJECT):
            continue
        if any(ch.isupper() for ch in _token_outside_brackets(left_raw + right_raw)):
            continue
        if "/" in left_raw and not left_raw.endswith("/"):
            continue
        if (
            "/" in right_raw
            and not _SHADE_SUFFIX_RE.match(right_raw)
            and not right_raw.startswith("/")
        ):
            continue

        # Strip optional leading '-' and Tier-1 variant prefixes from left_raw.
        variants, left_body = _strip_variant_prefixes(left_raw, _TIER1_VARIANTS)
        if left_body == "" and variants:
            return True
        if left_body.startswith("-"):
            left_body = left_body[1:]

        has_strong_signal = (
            bool(variants)
            or bool(_SHADE_SUFFIX_RE.match(right_raw))
            or left_raw.endswith("[")
            or right_raw.endswith("]")
            or left_raw.endswith("/")
        )
        if not has_strong_signal:
            trimmed = all_static_text.strip()
            if trimmed.endswith((".", "!", "?")):
                continue
            plain_words = [
                tok
                for tok in intact_tokens
                if _PLAIN_WORD_RE.match(tok.lower())
                and tok.lower() not in _TIER_B_STATIC
                and not _is_tier_a_token(tok)
            ]
            if len(plain_words) >= 2:
                continue

        # Opacity dynamic suffix: e.g. bg-teal-700/{alpha}
        if left_body.endswith("/") and left_body.startswith(_COLOR_ROOT_PREFIXES):
            return True
        # Right-side dynamic variant prefix: e.g. {bp}:grid-cols-2
        if right_raw.startswith(":") and _is_tier_a_token(right_raw[1:]):
            return True
        # Right-side color family + shade: e.g. {prop}-slate-500
        if _COLOR_FAMILY_SHADE_RE.match(right_raw):
            return True
        # Tier-1 roots match directly.
        if left_body.startswith(_TIER1_DYNAMIC_ROOTS):
            if "/" in left_raw and not left_body.startswith(_COLOR_ROOT_PREFIXES):
                continue
            return True
        # Tier-2 roots require corroboration.
        if left_body.startswith(_TIER2_DYNAMIC_ROOTS) and (
            variants
            or _SHADE_SUFFIX_RE.match(right_raw)
            or left_raw.endswith(("[", "/"))
            or ("[" in left_raw and right_raw.endswith("]"))
            or has_tier_a_intact
        ):
            return True
    return False


class _PythonScanner(ast.NodeVisitor):
    """AST visitor extracting utility classes and dynamic gaps from Python source."""

    def __init__(self, source: str, collector: _ScanCollector) -> None:
        self._source = source
        self._lines = _NEWLINE_RE.split(source)
        self._collector = collector
        self._handled_class_nodes: set[int] = set()
        self._handled_add_nodes: set[int] = set()
        self._handled_stmts: set[int] = set()
        self._suppressed_dynamic_nodes: set[int] = set()

    def _snippet(self, node: ast.AST) -> str:
        lineno = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0)
        end_lineno = getattr(node, "end_lineno", lineno)
        end_col = getattr(node, "end_col_offset", None)
        if not (1 <= lineno <= len(self._lines)):
            return ""
        if end_lineno == lineno:
            line_bytes = self._lines[lineno - 1].encode("utf-8")
            slice_bytes = line_bytes[col:] if end_col is None else line_bytes[col:end_col]
            return slice_bytes.decode("utf-8", errors="replace")
        parts: list[str] = []
        first_bytes = self._lines[lineno - 1].encode("utf-8")
        parts.append(first_bytes[col:].decode("utf-8", errors="replace"))
        parts.extend(self._lines[li] for li in range(lineno, min(end_lineno - 1, len(self._lines))))
        if 1 <= end_lineno <= len(self._lines):
            last_bytes = self._lines[end_lineno - 1].encode("utf-8")
            end_slice = last_bytes if end_col is None else last_bytes[:end_col]
            parts.append(end_slice.decode("utf-8", errors="replace"))
        return " ".join(parts)

    def _emit_node_finding(self, node: ast.expr, reason: str) -> None:
        lineno = getattr(node, "lineno", 1)
        col = getattr(node, "col_offset", 0)
        self._collector.dynamic_findings.append(
            DynamicPatternFinding(
                path=self._collector.path,
                line=lineno + self._collector.line_offset,
                column=col + 1,
                snippet=_collapse_snippet(self._snippet(node)),
                reason=reason,
            )
        )

    def _suppress_subtree(self, node: ast.AST) -> None:
        for sub in ast.walk(node):
            self._suppressed_dynamic_nodes.add(id(sub))

    def _call_tw_kind(self, func: ast.expr) -> bool | None:
        """Return ``True`` for ``tw_merge``, ``False`` for ``tw``, else ``None``."""
        if isinstance(func, ast.Name):
            if func.id == "tw_merge":
                return True
            if func.id == "tw":
                return False
            return None
        if isinstance(func, ast.Attribute):
            if func.attr == "tw_merge":
                return True
            if func.attr == "tw":
                root: ast.expr = func.value
                while isinstance(root, ast.Attribute):
                    root = root.value
                if isinstance(root, ast.Name) and root.id in _TW_RECEIVER_ROOTS:
                    return False
        return None

    def _extract_segments_from_expr(
        self,
        node: ast.expr,
    ) -> tuple[list[_Segment], str] | None:
        """Return ``(segments, dynamic_reason)`` for interpolation expressions, else ``None``."""
        if isinstance(node, ast.JoinedStr):
            segs: list[_Segment] = []
            for item in node.values:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    segs.append(item.value)
                elif isinstance(item, ast.FormattedValue):
                    if (
                        item.conversion == -1
                        and item.format_spec is None
                        and isinstance(item.value, ast.Constant)
                        and isinstance(item.value.value, str)
                    ):
                        segs.append(item.value.value)
                    else:
                        segs.append(item.value)
            return segs, _DYNAMIC_REASON_FSTRING
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = _flatten_add_chain(node)
            segs = []
            for p in parts:
                folded = _try_fold_str(p)
                segs.append(folded if folded is not None else p)
            return segs, _DYNAMIC_REASON_ADD
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("format", "format_map")
        ):
            tmpl = _try_fold_str(node.func.value)
            if tmpl is None:
                return None
            parsed = _parse_format_segments(tmpl)
            if parsed is None:
                return None
            return parsed, _DYNAMIC_REASON_FORMAT
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            tmpl = _try_fold_str(node.left)
            if tmpl is None:
                return None
            return _parse_printf_segments(tmpl), _DYNAMIC_REASON_MOD
        return None

    def _process_tw_call(
        self,
        call: ast.Call,
        *,
        is_merge: bool,
        emit_element: bool = True,
    ) -> None:
        self._handled_class_nodes.add(id(call))
        source_kind = "tw_merge" if is_merge else "tw"
        effective_emit = (not is_merge) and emit_element
        line = getattr(call, "lineno", 1)
        combos: list[list[str]] = [[]]
        overflow = False
        for arg in call.args:
            target = arg.value if isinstance(arg, ast.Starred) else arg
            arg_branches = self._collect_branches(
                target,
                source_kind=source_kind,
                emit_element=effective_emit,
                filter_utility=False,
            )
            if not arg_branches:
                continue
            if overflow or len(combos) * len(arg_branches) > _MAX_BRANCH_COMBOS:
                overflow = True
                combos.extend(arg_branches)
            else:
                combos = [[*prefix, *b] for prefix in combos for b in arg_branches]
        for branch in combos:
            if branch:
                self._emit_element_tokens(branch, line, source_kind, emit_element=effective_emit)

    def _emit_element_tokens(
        self,
        tokens: Sequence[str],
        line: int,
        source_kind: str,
        *,
        emit_element: bool,
        filter_utility: bool = False,
    ) -> None:
        if not tokens:
            return
        if filter_utility:
            if not all(_is_tier_a_token(t) or t in _TIER_B_STATIC for t in tokens):
                return
            if not any(_is_tier_a_token(t) for t in tokens):
                return
        self._collector.candidates.update(tokens)
        if emit_element:
            self._collector.elements.append(
                ElementClasses(
                    path=self._collector.path,
                    line=line + self._collector.line_offset,
                    classes=tuple(tokens),
                    source_kind=source_kind,
                )
            )

    def _collect_branches(
        self,
        node: ast.expr,
        *,
        source_kind: str,
        emit_element: bool,
        filter_utility: bool,
        depth: int = 0,
    ) -> list[list[str]]:
        """Evaluate ``node`` into alternative element token lists while checking dynamic gaps."""
        if depth > _MAX_AST_DEPTH:
            return []

        if isinstance(node, ast.Call):
            tw_kind = self._call_tw_kind(node.func)
            if tw_kind is not None:
                self._process_tw_call(node, is_merge=tw_kind, emit_element=emit_element)
                return []
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in ("strip", "lstrip", "rstrip")
                and not node.args
            ):
                self._handled_class_nodes.add(id(node))
                return self._collect_branches(
                    node.func.value,
                    source_kind=source_kind,
                    emit_element=emit_element,
                    filter_utility=filter_utility,
                    depth=depth + 1,
                )
            if (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "join"
                and len(node.args) == 1
            ):
                sep = _try_fold_str(node.func.value)
                if sep is not None and sep and sep.isspace():
                    self._handled_class_nodes.add(id(node))
                    arg = node.args[0]
                    if isinstance(arg, ast.ListComp | ast.GeneratorExp | ast.SetComp):
                        return self._collect_branches(
                            arg.elt,
                            source_kind=source_kind,
                            emit_element=emit_element,
                            filter_utility=filter_utility,
                            depth=depth + 1,
                        )
                    return self._collect_branches(
                        arg,
                        source_kind=source_kind,
                        emit_element=emit_element,
                        filter_utility=filter_utility,
                        depth=depth + 1,
                    )
                if sep == "":
                    self._handled_class_nodes.add(id(node))
                    arg = node.args[0]
                    if isinstance(arg, ast.List | ast.Tuple):
                        segs: list[_Segment] = []
                        for elt in arg.elts:
                            folded = _try_fold_str(elt)
                            segs.append(folded if folded is not None else elt)
                        intact, split, split_exprs, whole_exprs, _ = _analyze_segments(segs)
                        if split:
                            self._emit_node_finding(node, _DYNAMIC_REASON_ADD)
                            for se in split_exprs:
                                self._suppress_subtree(se)
                        for we in whole_exprs:
                            self._process_class_expr(
                                we,
                                source_kind=source_kind,
                                emit_element=emit_element,
                                filter_utility=filter_utility,
                            )
                        return [intact] if intact else []
                    return []

        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                toks = list(_tokenize_classes(node.value))
                return [toks] if toks else []
            return []

        if isinstance(node, ast.IfExp):
            self._handled_class_nodes.add(id(node))
            left = self._collect_branches(
                node.body,
                source_kind=source_kind,
                emit_element=emit_element,
                filter_utility=filter_utility,
                depth=depth + 1,
            )
            right = self._collect_branches(
                node.orelse,
                source_kind=source_kind,
                emit_element=emit_element,
                filter_utility=filter_utility,
                depth=depth + 1,
            )
            return [*left, *right]

        if isinstance(node, ast.BoolOp):
            self._handled_class_nodes.add(id(node))
            if isinstance(node.op, ast.Or):
                out: list[list[str]] = []
                for val in node.values:
                    out.extend(
                        self._collect_branches(
                            val,
                            source_kind=source_kind,
                            emit_element=emit_element,
                            filter_utility=filter_utility,
                            depth=depth + 1,
                        )
                    )
                return out
            return self._collect_branches(
                node.values[-1],
                source_kind=source_kind,
                emit_element=emit_element,
                filter_utility=filter_utility,
                depth=depth + 1,
            )

        if isinstance(node, ast.List | ast.Tuple | ast.Set):
            self._handled_class_nodes.add(id(node))
            combos: list[list[str]] = [[]]
            overflow = False
            for elt in node.elts:
                target = elt.value if isinstance(elt, ast.Starred) else elt
                elt_branches = self._collect_branches(
                    target,
                    source_kind=source_kind,
                    emit_element=emit_element,
                    filter_utility=filter_utility,
                    depth=depth + 1,
                )
                if not elt_branches:
                    continue
                if overflow or len(combos) * len(elt_branches) > _MAX_BRANCH_COMBOS:
                    overflow = True
                    combos.extend(elt_branches)
                else:
                    combos = [[*prefix, *b] for prefix in combos for b in elt_branches]
            return [c for c in combos if c]

        # Pure constant folding check (e.g. "bg-" + "red" + "-500" or f"{'bg-red-500'}").
        folded = _try_fold_str(node)
        if folded is not None:
            self._handled_class_nodes.add(id(node))
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                _collect_add_ids(node, self._handled_add_nodes)
            toks = list(_tokenize_classes(folded))
            return [toks] if toks else []

        # Dynamic interpolation expressions.
        extracted = self._extract_segments_from_expr(node)
        if extracted is not None:
            raw_segs, reason = extracted
            # If this is an Add chain with nested tw_merge / IfExp / BoolOp, handle them carefully.
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                _collect_add_ids(node, self._handled_add_nodes)
            self._handled_class_nodes.add(id(node))

            # Separate pure static/expr segments from nested control/call nodes in Add chains.
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                special_branches: list[list[str]] = []
                coalesced_raw = _coalesce_segments(raw_segs)
                num_raw = len(coalesced_raw)
                filtered_segs: list[_Segment] = []
                for idx, seg in enumerate(coalesced_raw):
                    prev_s = coalesced_raw[idx - 1] if idx > 0 else None
                    next_s = coalesced_raw[idx + 1] if idx + 1 < num_raw else None
                    left_glued = prev_s is not None and (
                        not isinstance(prev_s, str) or not prev_s[-1].isspace()
                    )
                    right_glued = next_s is not None and (
                        not isinstance(next_s, str) or not next_s[0].isspace()
                    )
                    if isinstance(seg, ast.Call) and self._call_tw_kind(seg.func) is not None:
                        self._process_tw_call(
                            seg,
                            is_merge=bool(self._call_tw_kind(seg.func)),
                            emit_element=emit_element,
                        )
                        filtered_segs.append(" ")
                    elif isinstance(seg, ast.IfExp | ast.BoolOp):
                        if left_glued or right_glued:
                            filtered_segs.append(seg)
                        else:
                            sub_b = self._collect_branches(
                                seg,
                                source_kind=source_kind,
                                emit_element=emit_element,
                                filter_utility=filter_utility,
                                depth=depth + 1,
                            )
                            if sub_b:
                                special_branches.extend(sub_b)
                            filtered_segs.append(" ")
                    else:
                        filtered_segs.append(seg)
                raw_segs = filtered_segs
            else:
                special_branches = []

            intact, split, split_exprs, whole_exprs, glued_chunks = _analyze_segments(raw_segs)
            if split:
                all_static = " ".join(s for s in raw_segs if isinstance(s, str))
                if not filter_utility or _is_outside_dynamic_utility(
                    glued_chunks, intact, all_static
                ):
                    self._emit_node_finding(node, reason)
                    for se in split_exprs:
                        self._suppress_subtree(se)
            for we in whole_exprs:
                if isinstance(we, ast.Call) and self._call_tw_kind(we.func) is not None:
                    self._process_tw_call(
                        we,
                        is_merge=bool(self._call_tw_kind(we.func)),
                        emit_element=emit_element,
                    )
                elif isinstance(we, ast.IfExp | ast.BoolOp | ast.JoinedStr | ast.BinOp | ast.Call):
                    sub_b = self._collect_branches(
                        we,
                        source_kind=source_kind,
                        emit_element=emit_element,
                        filter_utility=filter_utility,
                        depth=depth + 1,
                    )
                    special_branches.extend(sub_b)
            if special_branches:
                if intact and len(special_branches) <= _MAX_BRANCH_COMBOS:
                    return [[*intact, *sb] for sb in special_branches]
                if intact:
                    return [intact, *special_branches]
                return special_branches
            return [intact] if intact else []

        return []

    def _process_class_expr(
        self,
        node: ast.expr,
        *,
        source_kind: str,
        emit_element: bool = True,
        filter_utility: bool = False,
        line_override: int | None = None,
    ) -> None:
        branches = self._collect_branches(
            node,
            source_kind=source_kind,
            emit_element=emit_element,
            filter_utility=filter_utility,
        )
        line = line_override if line_override is not None else getattr(node, "lineno", 1)
        for branch in branches:
            self._emit_element_tokens(
                branch,
                line,
                source_kind,
                emit_element=emit_element,
                filter_utility=filter_utility,
            )

    def _check_outside_dynamic(self, node: ast.expr) -> None:
        if id(node) in self._handled_class_nodes or id(node) in self._suppressed_dynamic_nodes:
            return
        if (
            isinstance(node, ast.BinOp)
            and isinstance(node.op, ast.Add)
            and id(node) in self._handled_add_nodes
        ):
            return
        folded = _try_fold_str(node)
        if folded is not None:
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                _collect_add_ids(node, self._handled_add_nodes)
            return
        extracted = self._extract_segments_from_expr(node)
        if extracted is None:
            return
        raw_segs, reason = extracted
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            _collect_add_ids(node, self._handled_add_nodes)
        intact, split, split_exprs, _, glued_chunks = _analyze_segments(raw_segs)
        if not split:
            return
        all_static_text = " ".join(s for s in raw_segs if isinstance(s, str))
        if _is_outside_dynamic_utility(glued_chunks, intact, all_static_text):
            self._emit_node_finding(node, reason)
            for se in split_exprs:
                self._suppress_subtree(se)

    def _process_mapping_values(self, entries: Sequence[tuple[int, ast.expr]]) -> None:
        """Apply the two-tier class-mapping dict acceptance rule."""
        if not entries:
            return
        # Collect candidate value token lists across entries (expanding IfExp branches).
        value_token_groups: list[tuple[int, list[str]]] = []
        non_empty_count = 0
        strict_tier_a_count = 0
        for line, val in entries:
            branches: list[list[str]] = []
            if isinstance(val, ast.IfExp):
                unfoldable = False
                for sub in (val.body, val.orelse):
                    folded = _try_fold_str(sub)
                    if folded is not None:
                        branches.append(list(folded.split()))
                    else:
                        unfoldable = True
                        break
                if unfoldable:
                    continue
            else:
                folded = _try_fold_str(val)
                if folded is None:
                    continue
                branches.append(list(folded.split()))
            for raw_toks in branches:
                if not raw_toks:
                    continue
                non_empty_count += 1
                if not all(_passes_dict_token_guard(t) for t in raw_toks):
                    return
                strict_tier_a_count += sum(1 for t in raw_toks if _is_tier_a_token(t))
                value_token_groups.append((line, raw_toks))

        if non_empty_count == 0 or strict_tier_a_count == 0:
            return

        for _, raw_toks in value_token_groups:
            tier_a = sum(1 for t in raw_toks if _is_tier_a_token(t))
            all_ab_or_soft = all(
                _is_tier_a_token(t) or t in _TIER_B_STATIC or _is_soft_theme_token(t)
                for t in raw_toks
            )
            majority_custom = len(raw_toks) >= 2 and tier_a * 2 > len(raw_toks)
            if not (all_ab_or_soft or majority_custom):
                return

        for line, raw_toks in value_token_groups:
            self._emit_element_tokens(raw_toks, line, "dict-value", emit_element=True)

    def visit_Call(self, node: ast.Call) -> None:
        tw_kind = self._call_tw_kind(node.func)
        if tw_kind is not None:
            if id(node) not in self._handled_class_nodes:
                self._process_tw_call(node, is_merge=tw_kind)
            self.generic_visit(node)
            return

        # Django attrs.setdefault("class", ...)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "setdefault"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in _CLASS_DICT_KEYS
        ):
            self._process_class_expr(node.args[1], source_kind="dict")

        # dict(ok="bg-emerald-700", warn="bg-amber-600")
        if isinstance(node.func, ast.Name) and node.func.id == "dict" and not node.args:
            mapping_entries: list[tuple[int, ast.expr]] = []
            for kw in node.keywords:
                if kw.arg is None:
                    continue
                if kw.arg in _CLASS_KWARGS:
                    self._process_class_expr(kw.value, source_kind=kw.arg)
                else:
                    mapping_entries.append((kw.value.lineno, kw.value))
            self._process_mapping_values(mapping_entries)
            self.generic_visit(node)
            return

        for kw in node.keywords:
            if kw.arg in _CLASS_KWARGS:
                self._process_class_expr(kw.value, source_kind=kw.arg)
            elif kw.arg == "class_name":
                self._process_class_expr(kw.value, source_kind="class_name", filter_utility=True)

        self._check_outside_dynamic(node)
        self.generic_visit(node)

    def visit_Dict(self, node: ast.Dict) -> None:
        mapping_entries: list[tuple[int, ast.expr]] = []
        for key, val in zip(node.keys, node.values, strict=True):
            if key is None:
                continue
            if (
                isinstance(key, ast.Constant)
                and isinstance(key.value, str)
                and key.value in _CLASS_DICT_KEYS
            ):
                self._process_class_expr(val, source_kind="dict")
            else:
                mapping_entries.append((val.lineno, val))
        self._process_mapping_values(mapping_entries)
        self.generic_visit(node)

    @staticmethod
    def _expr_attr_chain(node: ast.expr) -> tuple[str, ...] | None:
        parts: list[str] = []
        cur: ast.expr = node
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if not isinstance(cur, ast.Name):
            return None
        parts.append(cur.id)
        parts.reverse()
        return tuple(parts)

    def _class_target_key(self, target: ast.expr) -> tuple[str, ...] | None:
        if isinstance(target, ast.Name) and target.id in _CLASS_ASSIGN_NAMES:
            return ("name", target.id)
        if (
            isinstance(target, ast.Subscript)
            and isinstance(target.slice, ast.Constant)
            and isinstance(target.slice.value, str)
            and target.slice.value in _CLASS_DICT_KEYS
        ):
            base = self._expr_attr_chain(target.value)
            if base is not None:
                return ("sub", *base, target.slice.value)
        return None

    def _initial_assign_keys(
        self,
        stmt: ast.stmt,
    ) -> tuple[list[tuple[str, ...]], ast.expr] | None:
        if isinstance(stmt, ast.Assign):
            keys = [
                key
                for target in stmt.targets
                if (key := self._class_target_key(target)) is not None
            ]
            return (keys, stmt.value) if keys else None
        if (
            isinstance(stmt, ast.AnnAssign)
            and stmt.value is not None
            and isinstance(stmt.target, ast.Name)
        ):
            key = self._class_target_key(stmt.target)
            return ([key], stmt.value) if key is not None else None
        if isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add):
            key = self._class_target_key(stmt.target)
            return ([key], stmt.value) if key is not None else None
        return None

    def _scan_glued_assign_pairs(self, stmts: Sequence[ast.stmt]) -> None:
        idx = 0
        n = len(stmts)
        while idx < n - 1:
            first = stmts[idx]
            init = self._initial_assign_keys(first)
            if init is None:
                idx += 1
                continue
            keys, first_val = init
            folded = _try_fold_str(first_val)
            if folded is None or not _is_connector_boundary_end(folded):
                idx += 1
                continue
            second = stmts[idx + 1]
            if not isinstance(second, ast.AugAssign) or not isinstance(second.op, ast.Add):
                idx += 1
                continue
            target_key = self._class_target_key(second.target)
            if target_key is None or target_key not in keys:
                idx += 1
                continue

            consumed: list[ast.stmt] = [first]
            consumed_vals: list[ast.expr] = [first_val]
            acc_parts: list[str] = [folded]
            ends_connector = True
            dynamic_stmt: ast.AugAssign | None = None
            j = idx + 1
            while j < n:
                nxt = stmts[j]
                if not isinstance(nxt, ast.AugAssign) or not isinstance(nxt.op, ast.Add):
                    break
                if self._class_target_key(nxt.target) != target_key:
                    break
                nxt_folded = _try_fold_str(nxt.value)
                consumed.append(nxt)
                consumed_vals.append(nxt.value)
                j += 1
                if nxt_folded is None:
                    dynamic_stmt = nxt
                    break
                if nxt_folded:
                    acc_parts.append(nxt_folded)
                    ends_connector = _is_connector_boundary_end(nxt_folded)
                if not ends_connector:
                    break

            for stmt in consumed:
                self._handled_stmts.add(id(stmt))
            for val in consumed_vals:
                self._handled_class_nodes.add(id(val))

            acc = "".join(acc_parts)
            src_kind = "assign" if target_key[0] == "name" else "dict"
            if dynamic_stmt is not None:
                ws_idx = len(acc) - 1
                while ws_idx >= 0 and not acc[ws_idx].isspace():
                    ws_idx -= 1
                if ws_idx >= 0:
                    intact = _tokenize_classes(acc[: ws_idx + 1])
                    if intact:
                        self._emit_element_tokens(intact, first.lineno, src_kind, emit_element=True)
                self._emit_node_finding(dynamic_stmt.value, _DYNAMIC_REASON_ADD)
            else:
                intact = _tokenize_classes(acc)
                if intact:
                    self._emit_element_tokens(intact, first.lineno, src_kind, emit_element=True)
            idx = j

    def generic_visit(self, node: ast.AST) -> None:
        for _, value in ast.iter_fields(node):
            if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                self._scan_glued_assign_pairs(value)
        super().generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if id(node) in self._handled_stmts:
            return
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in _CLASS_ASSIGN_NAMES:
                self._process_class_expr(node.value, source_kind="assign")
            elif (
                isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
                and target.slice.value in _CLASS_DICT_KEYS
            ):
                self._process_class_expr(node.value, source_kind="dict")
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if id(node) in self._handled_stmts:
            return
        if (
            node.value is not None
            and isinstance(node.target, ast.Name)
            and node.target.id in _CLASS_ASSIGN_NAMES
        ):
            self._process_class_expr(node.value, source_kind="assign")
        self.generic_visit(node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if id(node) in self._handled_stmts:
            return
        if isinstance(node.target, ast.Name) and node.target.id in _CLASS_ASSIGN_NAMES:
            self._process_class_expr(node.value, source_kind="assign")
        elif (
            isinstance(node.target, ast.Subscript)
            and isinstance(node.target.slice, ast.Constant)
            and node.target.slice.value in _CLASS_DICT_KEYS
        ):
            self._process_class_expr(node.value, source_kind="dict")
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:
        self._check_outside_dynamic(node)
        self.generic_visit(node)

    def visit_BinOp(self, node: ast.BinOp) -> None:
        self._check_outside_dynamic(node)
        self.generic_visit(node)


def _scan_python_text(
    text: str,
    path: Path,
    *,
    line_offset: int = 0,
) -> tuple[frozenset[str], tuple[ElementClasses, ...], tuple[DynamicPatternFinding, ...]] | None:
    """Parse and scan Python source; return ``None`` if syntax/recursion prevents AST parsing."""
    source = text.removeprefix("\ufeff")
    try:
        tree = ast.parse(source, filename=str(path))
    except (SyntaxError, ValueError, RecursionError):
        return None
    collector = _ScanCollector(path, source, line_offset=line_offset)
    visitor = _PythonScanner(source, collector)
    try:
        visitor.visit(tree)
    except RecursionError:
        return None
    findings = sorted(
        collector.dynamic_findings,
        key=lambda f: (f.line, f.column, f.snippet, f.reason),
    )
    return frozenset(collector.candidates), tuple(collector.elements), tuple(findings)


# ---------------------------------------------------------------------------
# Public single-text entry point
# ---------------------------------------------------------------------------


def _extract_candidates_from_text(
    text: str,
    *,
    path: Path | None = None,
    kind: str = "html",
    size: int | None = None,
    blake2b: str | None = None,
) -> FileScanResult:
    norm_kind = kind.strip().lower().lstrip(".")
    resolved_path = path if path is not None else Path("<string>")
    if size is None or blake2b is None:
        raw_bytes = text.encode("utf-8", errors="surrogatepass")
        actual_size = len(raw_bytes) if size is None else size
        actual_digest = compute_blake2b(raw_bytes) if blake2b is None else blake2b
    else:
        actual_size = size
        actual_digest = blake2b

    if norm_kind in _PY_KINDS:
        py_res = _scan_python_text(text, resolved_path)
        if py_res is None:
            return FileScanResult(
                path=resolved_path,
                candidates=frozenset(),
                elements=(),
                dynamic_findings=(),
                mtime_ns=0,
                size=actual_size,
                blake2b=actual_digest,
            )
        candidates, elements, findings = py_res
        return FileScanResult(
            path=resolved_path,
            candidates=candidates,
            elements=elements,
            dynamic_findings=findings,
            mtime_ns=0,
            size=actual_size,
            blake2b=actual_digest,
        )

    source = text.removeprefix("\ufeff")
    collector = _ScanCollector(resolved_path, source)
    if norm_kind in _HTML_KINDS or norm_kind in _JINJA_KINDS:
        _scan_markup(source, collector, source_kind="html", case_sensitive=False)
    elif norm_kind in _XML_KINDS:
        _scan_markup(source, collector, source_kind=norm_kind, case_sensitive=True)
    elif norm_kind in _MD_KINDS:
        _scan_markdown(source, collector, is_mdx=(norm_kind == "mdx"))
    elif norm_kind in _TEXT_KINDS:
        _scan_text_strict(source, collector)
    else:
        raise ValueError(f"Unsupported source kind: {kind!r}")

    findings = tuple(
        sorted(
            collector.dynamic_findings,
            key=lambda f: (f.line, f.column, f.snippet, f.reason),
        )
    )
    return FileScanResult(
        path=resolved_path,
        candidates=frozenset(collector.candidates),
        elements=tuple(collector.elements),
        dynamic_findings=findings,
        mtime_ns=0,
        size=actual_size,
        blake2b=actual_digest,
    )


def extract_candidates_from_text(
    text: str,
    *,
    path: Path | None = None,
    kind: str = "html",
) -> FileScanResult:
    """Extract utility candidates, element classes, and dynamic findings from ``text``.

    Respects ``kind`` explicitly even when ``path`` has a different suffix. Supported
    kinds are ``html`` (``htm``, ``xhtml``), ``jinja`` (``jinja2``, ``j2``), ``svg``,
    ``xml``, ``md`` (``markdown``, ``mdx``), ``txt`` (``text``, ``rst``), and ``py``
    (``python``, ``pyi``, ``pyw``).
    """
    return _extract_candidates_from_text(text, path=path, kind=kind)


_DEFAULT_EXTRACT_CANDIDATES = extract_candidates_from_text


__all__ = [
    "extract_candidates_from_text",
    "infer_source_kind",
    "resolve_source_path",
    "scan_sources",
]
