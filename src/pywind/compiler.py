"""Public compiler orchestration API: ``compile``, ``compile_file``, and ``compile_project``."""

from __future__ import annotations

import contextlib
import errno
import gzip
import os
import re
import stat
import tempfile
import time
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pywind.cache import CandidateCache, ElementClasses, ScanResult
from pywind.config import (
    PyWindConfig,
    SourceMapMode,
    _build_glob_match_maps,
    _resolve_path_strict_loops,
    _segment_dot_lengths,
    _split_top_level,
    load_config,
    resolve_safe_path,
)
from pywind.css_parser import CSSNode, ImportDirective, Stylesheet, parse_css
from pywind.emitter import emit_css
from pywind.errors import CompileError, ConfigError
from pywind.resolver import resolve_candidates
from pywind.scanner import resolve_source_path, scan_sources
from pywind.theme import Theme

_DEFAULT_STYLESHEET = '@import "pywind";'
_FRAMEWORK_IMPORTS = frozenset(
    {
        "pywind",
        "pywind/index",
        "pywind/theme",
        "pywind/utilities",
        "pywind/preflight",
        "tailwindcss",
        "tailwindcss/index",
        "tailwindcss/theme",
        "tailwindcss/utilities",
        "tailwindcss/preflight",
    }
)
_GLOB_META_CHARS = frozenset("*?[{")
_MAX_PATTERN_LEN = 4096
_MAX_EXPANDED_BYTES = 65_536
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_TOP_UTILITIES_LIMIT = 10
_CLASS_ATTR_NAMES = frozenset({"class", "cls", "classname"})
_HTML_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)
_HTML_RAWTEXT_TAGS = frozenset(
    {"iframe", "noscript", "script", "style", "textarea", "title", "xmp"}
)
_RAWTEXT_CLOSE_RE: dict[str, re.Pattern[str]] = {
    tag: re.compile(rf"</{re.escape(tag)}(?=[ \t\n\r\f>/])", re.IGNORECASE | re.ASCII)
    for tag in _HTML_RAWTEXT_TAGS
}
_COMMENT_END_RE = re.compile(r"--!?>")
_SCRIPT_EVENT_RE = re.compile(
    r"<!-->|<!--->|<!--|-->|</?script(?=[ \t\n\r\f>/])",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True, slots=True)
class CompileStats:
    """Telemetry and size statistics returned by every compile invocation."""

    files_scanned: int
    files_cached: int
    candidates_found: int
    utilities_emitted: int
    raw_bytes: int
    gzip_bytes: int
    elapsed_ms: float
    top_utilities: tuple[tuple[str, int], ...]


@dataclass(frozen=True, slots=True)
class CompileResult:
    """Compiled CSS output, optional Source Map v3, stats, and diagnostics."""

    css: str
    source_map: str | None
    stats: CompileStats
    diagnostics: tuple[str, ...]
    candidates: frozenset[str]
    unknown_candidates: tuple[str, ...]

    def __str__(self) -> str:
        return self.css


def _is_framework_import(target: str) -> bool:
    return target.strip().removesuffix(".css") in _FRAMEWORK_IMPORTS


def _normalize_framework_imports(stylesheet: Stylesheet) -> Stylesheet:
    changed = False
    new_nodes: list[CSSNode] = []
    for node in stylesheet.nodes:
        if isinstance(node, ImportDirective):
            norm = node.target.strip().removesuffix(".css")
            if norm in _FRAMEWORK_IMPORTS and norm != node.target:
                new_nodes.append(
                    ImportDirective(
                        target=norm,
                        options=dict(node.options),
                        line=node.line,
                        column=node.column,
                    )
                )
                changed = True
                continue
        new_nodes.append(node)
    if not changed:
        return stylesheet
    return Stylesheet(nodes=tuple(new_nodes), source=stylesheet.source)


def _coerce_path(raw: str | os.PathLike[str], *, label: str) -> Path:
    try:
        coerced = os.fspath(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{label} must be a path string or str PathLike.") from exc
    if not isinstance(coerced, str):
        raise ConfigError(f"{label} must be a str path, not bytes.")
    if "\x00" in coerced:
        raise ConfigError(f"{label} contains a null byte.")
    if not coerced or not coerced.strip():
        raise ConfigError(f"{label} must not be empty.")
    return Path(coerced)


def _validate_raw_source_target(raw: str) -> None:
    if "\x00" in raw:
        raise ConfigError("Source directive contains a null byte.")
    if not raw or not raw.strip():
        raise ConfigError("Source directive must not be empty.")
    if os.name != "nt":
        if _WINDOWS_DRIVE_RE.match(raw):
            raise ConfigError(f"Source directive must not use a Windows drive prefix: {raw!r}")
        if raw.startswith("\\\\"):
            raise ConfigError(f"Source directive must not use a UNC path: {raw!r}")
    if "\\" in raw:
        portable = raw.replace("\\", "/")
        if ".." in portable.split("/") or portable.startswith("/"):
            raise ConfigError(
                f"Source directive uses backslash traversal or rooted backslash syntax: {raw!r}"
            )


def _split_source_target(raw_target: str) -> tuple[str, str]:
    """Split a source directive target into ``(static_prefix, glob_tail)``."""
    _validate_raw_source_target(raw_target)
    if len(raw_target) > _MAX_PATTERN_LEN:
        raise ConfigError(f"Source directive exceeds maximum pattern length ({_MAX_PATTERN_LEN}).")
    portable = raw_target.replace("\\", "/")
    if not any(ch in _GLOB_META_CHARS for ch in portable):
        return (portable, "")

    is_abs = Path(portable).is_absolute()
    parts = Path(portable).parts if is_abs else portable.split("/")
    prefix_parts: list[str] = []
    tail_parts: list[str] = []
    in_tail = False
    for idx, part in enumerate(parts):
        if is_abs and idx == 0:
            prefix_parts.append(part)
            continue
        if not in_tail and any(ch in _GLOB_META_CHARS for ch in part):
            in_tail = True
        if in_tail:
            tail_parts.append(part)
        elif part:
            prefix_parts.append(part)

    glob_tail = "/".join(tail_parts)
    if glob_tail:
        brace_map, bracket_map = _build_glob_match_maps(glob_tail)
        tail_spans = _split_top_level(glob_tail, 0, len(glob_tail), "/", brace_map, bracket_map)
        for seg_start, seg_end in tail_spans:
            _segment_dot_lengths(glob_tail, seg_start, seg_end, brace_map, bracket_map, raw_target)
    if is_abs:
        static_prefix = str(Path(*prefix_parts))
    else:
        static_prefix = "/".join(prefix_parts) if prefix_parts else "."
    return (static_prefix, glob_tail)


def _last_unescaped_quote(text: str, quote: str) -> int:
    pos = text.rfind(quote)
    while pos != -1:
        backslashes = 0
        k = pos - 1
        while k >= 0 and text[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 0:
            return pos
        pos = text.rfind(quote, 0, pos)
    return -1


def _is_quote_opener(text: str, idx: int) -> bool:
    if idx == 0:
        return True
    return not text[idx - 1].isalnum()


def _match_bare_class_attr(text: str, start: int) -> tuple[str, int] | None:
    """Match ``class=``, ``cls=``, or ``className=`` at ``start``; return ``(value, next_pos)``."""
    n = len(text)
    eq_pos = text.find("=", start, start + 13)
    if eq_pos == -1:
        return None
    name = text[start:eq_pos].lower()
    if name not in _CLASS_ATTR_NAMES:
        return None
    i = eq_pos + 1
    if i >= n:
        return ("", i)
    if text[i] in {"'", '"'}:
        q = text[i]
        val_start = i + 1
        j = val_start
        while j < n and text[j] != q:
            j += 1
        val = text[val_start:j]
        return (val, j + 1 if j < n else j)
    val_start = i
    while i < n and not text[i].isspace():
        i += 1
    return (text[val_start:i], i)


def _extract_tag_class_values(
    tag_body: str, start_idx: int, end_idx: int | None = None
) -> tuple[list[str], bool]:
    """Extract ``class``/``cls``/``className`` values and trailing self-closing ``/`` flag."""
    values: list[str] = []
    n = len(tag_body) if end_idx is None else end_idx
    i = start_idx
    self_closing = False
    while i < n:
        while i < n and tag_body[i].isspace():
            i += 1
        if i >= n or tag_body[i] == ">":
            break
        if tag_body[i] == "/":
            i += 1
            while i < n and tag_body[i].isspace():
                i += 1
            if i >= n or tag_body[i] == ">":
                self_closing = True
                break
            continue
        name_start = i
        while i < n and not tag_body[i].isspace() and tag_body[i] not in {"=", "/", ">"}:
            i += 1
        attr_name = tag_body[name_start:i].lower()
        while i < n and tag_body[i].isspace():
            i += 1
        if i >= n or tag_body[i] != "=":
            continue
        i += 1
        while i < n and tag_body[i].isspace():
            i += 1
        if i >= n:
            break
        if tag_body[i] in {"'", '"'}:
            q = tag_body[i]
            val_start = i + 1
            j = val_start
            while j < n and tag_body[j] != q:
                j += 1
            val = tag_body[val_start:j]
            i = j + 1 if j < n else j
        else:
            val_start = i
            while i < n and not tag_body[i].isspace() and tag_body[i] != ">":
                i += 1
            val = tag_body[val_start:i]
        if attr_name in _CLASS_ATTR_NAMES:
            values.append(val)
    return (values, self_closing)


def _scan_html_tag_end(text: str, start: int) -> int:
    n = len(text)
    i = start + 1
    in_quote: str | None = None
    if i < n and text[i] == "!":
        while i < n:
            ch = text[i]
            if in_quote is not None:
                if ch == in_quote:
                    in_quote = None
            elif ch in {"'", '"'}:
                in_quote = ch
            elif ch == ">":
                return i + 1
            i += 1
        return n
    # Skip tag name up to whitespace, '/', or '>'.
    while i < n and not text[i].isspace() and text[i] not in {"/", ">"}:
        i += 1
    # States: 0=before_name, 1=name, 2=after_name, 3=before_val, 4=unquoted_val.
    state = 0
    while i < n:
        ch = text[i]
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
                state = 0
        elif state == 4:
            if ch == ">":
                return i + 1
            if ch.isspace():
                state = 0
        elif state == 3:
            if ch == ">":
                return i + 1
            if ch in {"'", '"'}:
                in_quote = ch
            elif not ch.isspace():
                state = 4
        elif ch == ">":
            return i + 1
        elif ch.isspace():
            state = 2 if state == 1 else (0 if state == 0 else 2)
        elif ch == "/":
            state = 0
        elif ch == "=":
            state = 3
        else:
            state = 1
        i += 1
    return n


def _skip_script_element(text: str, start: int) -> int:
    # HTML5 script data states: 0=data, 1=escaped (<!--), 2=double-escaped (<script> in <!--).
    state = 0
    for match in _SCRIPT_EVENT_RE.finditer(text, start):
        tok = match.group(0)
        if tok in {"<!-->", "<!--->"} or tok == "-->":
            state = 0
        elif tok == "<!--":
            if state == 0:
                state = 1
        elif tok[1] == "/":
            if state == 2:
                state = 1
            else:
                return _scan_html_tag_end(text, match.start())
        elif state == 1:
            state = 2
    return len(text)


def _skip_rawtext_element(text: str, start: int, tag_name: str) -> int:
    if tag_name == "script":
        return _skip_script_element(text, start)
    pattern = _RAWTEXT_CLOSE_RE.get(tag_name)
    if pattern is None:
        pattern = re.compile(
            rf"</{re.escape(tag_name)}(?=[ \t\n\r\f>/])",
            re.IGNORECASE | re.ASCII,
        )
    match = pattern.search(text, start)
    if match is None:
        return len(text)
    return _scan_html_tag_end(text, match.start())


def _looks_like_html_snippet(text: str) -> bool:
    """Return True when ``text`` looks like HTML markup rather than raw utility tokens."""
    stripped = text.lstrip()
    if (
        stripped.startswith("<")
        and len(stripped) > 1
        and (stripped[1].isalpha() or stripped[1] in {"!", "/", "?"})
    ):
        return True
    bracket_depth = 0
    in_quote: str | None = None
    last_quote_pos: dict[str, int] = {}
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in {"'", '"'} and _is_quote_opener(text, i):
            last_pos = last_quote_pos.get(ch)
            if last_pos is None:
                last_pos = _last_unescaped_quote(text, ch)
                last_quote_pos[ch] = last_pos
            if i < last_pos:
                in_quote = ch
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif bracket_depth == 0:
            if (
                ch == "<"
                and i + 1 < n
                and (text[i + 1].isalpha() or text[i + 1] in {"!", "/", "?"})
            ):
                return True
            if (i == 0 or text[i - 1].isspace()) and _match_bare_class_attr(text, i) is not None:
                return True
        i += 1
    return False


def _extract_classes_from_string(text: str) -> tuple[set[str], Counter[str]]:
    """Extract classes from raw tokens, bare ``class=``/``cls=`` attrs, and HTML snippets."""
    candidates: set[str] = set()
    counts: Counter[str] = Counter()

    def _add_value(raw_val: str) -> None:
        for tok in raw_val.split():
            candidates.add(tok)
            counts[tok] += 1

    n = len(text)
    i = 0
    tag_depth = 0
    last_quote_pos: dict[str, int] = {}
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "<" and i + 1 < n and (text[i + 1].isalpha() or text[i + 1] in {"!", "/", "?"}):
            if text.startswith("<!--", i):
                if text.startswith("<!-->", i):
                    i += 5
                elif text.startswith("<!--->", i):
                    i += 6
                else:
                    match = _COMMENT_END_RE.search(text, i + 4)
                    i = match.end() if match is not None else n
                continue
            if text.startswith("<![CDATA[", i):
                end_cdata = text.find("]]>", i + 9)
                i = end_cdata + 3 if end_cdata != -1 else n
                continue
            if text[i + 1] == "?":
                end_pi = text.find(">", i + 2)
                i = end_pi + 1 if end_pi != -1 else n
                continue
            tag_end = _scan_html_tag_end(text, i)
            if text[i + 1] == "/":
                if tag_depth > 0:
                    tag_depth -= 1
                i = tag_end
                continue
            if text[i + 1] == "!":
                i = tag_end
                continue
            name_start = i + 1
            name_end = name_start
            while name_end < tag_end and (
                text[name_end].isalnum() or text[name_end] in {"-", "_", ":"}
            ):
                name_end += 1
            tag_name = text[name_start:name_end].lower()
            inner_end = tag_end - 1 if (tag_end > 0 and text[tag_end - 1] == ">") else tag_end
            attr_vals, self_closing = _extract_tag_class_values(text, name_end, inner_end)
            for val in attr_vals:
                _add_value(val)
            i = tag_end
            if tag_name in _HTML_RAWTEXT_TAGS:
                i = _skip_rawtext_element(text, i, tag_name)
            elif not self_closing and tag_name not in _HTML_VOID_TAGS:
                tag_depth += 1
            continue

        if tag_depth > 0:
            next_lt = text.find("<", i + 1)
            i = next_lt if next_lt != -1 else n
            continue

        bare_attr = _match_bare_class_attr(text, i)
        if bare_attr is not None:
            attr_val, next_pos = bare_attr
            _add_value(attr_val)
            i = next_pos
            continue

        tok_start = i
        bracket_depth = 0
        in_quote: str | None = None
        while i < n:
            tc = text[i]
            if in_quote is not None:
                if tc == "\\" and i + 1 < n:
                    i += 2
                    continue
                if tc == in_quote:
                    in_quote = None
                i += 1
                continue
            if bracket_depth > 0:
                if tc in {"'", '"'} and _is_quote_opener(text, i):
                    last_pos = last_quote_pos.get(tc)
                    if last_pos is None:
                        last_pos = _last_unescaped_quote(text, tc)
                        last_quote_pos[tc] = last_pos
                    if i < last_pos:
                        in_quote = tc
                elif tc == "[":
                    bracket_depth += 1
                elif tc == "]":
                    bracket_depth -= 1
                i += 1
                continue
            if tc.isspace():
                break
            if tc == "[":
                bracket_depth += 1
            elif (
                tc == "<"
                and i + 1 < n
                and (text[i + 1].isalpha() or text[i + 1] in {"!", "/", "?"})
            ):
                break
            i += 1
        token = text[tok_start:i]
        if token:
            candidates.add(token)
            counts[token] += 1
    return (candidates, counts)


def _parse_classes_arg(classes: str | Iterable[str] | None) -> tuple[set[str], Counter[str]]:
    if classes is None:
        return (set(), Counter())
    if isinstance(classes, (bytes, bytearray)):
        raise TypeError("classes must be a str or iterable of str, not bytes.")
    if isinstance(classes, str):
        return _extract_classes_from_string(classes)
    counts: Counter[str] = Counter()
    candidates: set[str] = set()
    for item in classes:
        if not isinstance(item, str):
            raise TypeError(f"classes entries must be strings, got {type(item).__name__}.")
        for tok in item.split():
            candidates.add(tok)
            counts[tok] += 1
    return (candidates, counts)


def _extract_source_directives(
    stylesheet: Stylesheet,
) -> tuple[bool, list[tuple[str, bool]]]:
    """Return ``(source_none, [(raw_target, negated), ...])`` from parsed stylesheet."""
    source_none = False
    directives: list[tuple[str, bool]] = []
    for imp in stylesheet.imports:
        if not _is_framework_import(imp.target):
            continue
        src_opt = imp.options.get("source")
        if src_opt == "none":
            source_none = True
        elif isinstance(src_opt, str):
            directives.append((src_opt, False))
    directives.extend((src.path, src.negated) for src in stylesheet.sources if src.path is not None)
    return (source_none, directives)


def _to_relative_pattern(resolved_prefix: Path, glob_tail: str, scan_root: Path) -> str:
    rel = resolved_prefix.relative_to(scan_root).as_posix()
    if rel == ".":
        return glob_tail if glob_tail else "."
    return f"{rel}/{glob_tail}" if glob_tail else rel


def _resolve_directives_and_scan_root(
    directives: Sequence[tuple[str, bool]],
    *,
    input_path: Path | None,
    explicit_root: Path | None,
) -> tuple[Path, list[str], list[str]]:
    """Resolve ``@source`` / ``source(...)`` directives into safe root-relative scan patterns."""
    if explicit_root is not None:
        scan_root = resolve_safe_path(explicit_root, ".")
        base_dir = input_path.parent if input_path is not None else scan_root
        include_patterns: list[str] = []
        exclude_patterns: list[str] = []
        for raw_target, negated in directives:
            static_prefix, glob_tail = _split_source_target(raw_target)
            resolved_prefix = resolve_source_path(base_dir, static_prefix, scan_root)
            pattern = _to_relative_pattern(resolved_prefix, glob_tail, scan_root)
            if negated:
                exclude_patterns.append(pattern)
            else:
                include_patterns.append(pattern)
        return (scan_root, include_patterns, exclude_patterns)

    if input_path is None:
        scan_root = resolve_safe_path(Path.cwd(), ".")
        include_patterns = []
        exclude_patterns = []
        for raw_target, negated in directives:
            static_prefix, glob_tail = _split_source_target(raw_target)
            resolved_prefix = resolve_source_path(scan_root, static_prefix, scan_root)
            pattern = _to_relative_pattern(resolved_prefix, glob_tail, scan_root)
            if negated:
                exclude_patterns.append(pattern)
            else:
                include_patterns.append(pattern)
        return (scan_root, include_patterns, exclude_patterns)

    # compile_file / compile(Path) without explicit root: allow relative author directives
    # like `@source "../templates"` by computing the smallest lexical enclosing directory
    # (never widening via symlinks and never widening all the way to filesystem root).
    try:
        base_dir = _resolve_path_strict_loops(input_path).parent
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to resolve path '{input_path}': {exc}") from exc
    parsed_targets: list[tuple[str, str, bool]] = []
    lex_paths: list[str] = [str(base_dir)]
    for raw_target, negated in directives:
        static_prefix, glob_tail = _split_source_target(raw_target)
        parsed_targets.append((static_prefix, glob_tail, negated))
        if not Path(static_prefix).is_absolute():
            lex_target = os.path.normpath(os.path.join(str(base_dir), static_prefix))
            lex_paths.append(lex_target)

    common = Path(os.path.commonpath(lex_paths))
    fs_root = Path(common.anchor) if common.anchor else common
    if common == fs_root and base_dir != fs_root:
        raise ConfigError(
            "Relative @source directives widen beyond project boundary to filesystem root."
        )
    scan_root = resolve_safe_path(common, ".")
    include_patterns = []
    exclude_patterns = []
    for static_prefix, glob_tail, negated in parsed_targets:
        resolved_prefix = resolve_source_path(base_dir, static_prefix, scan_root)
        pattern = _to_relative_pattern(resolved_prefix, glob_tail, scan_root)
        if negated:
            exclude_patterns.append(pattern)
        else:
            include_patterns.append(pattern)
    return (scan_root, include_patterns, exclude_patterns)


def _stage_atomic_text(path: Path, text: str) -> tuple[str, Path]:
    path.parent.mkdir(parents=True, exist_ok=True)
    target_mode = 0o644
    try:
        st = os.lstat(path)
    except OSError:
        st = None
    if st is not None and stat.S_ISREG(st.st_mode):
        target_mode = stat.S_IMODE(st.st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), target_mode)
        if not hasattr(os, "fchmod"):
            os.chmod(tmp_name, target_mode)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return (tmp_name, path)


def _atomic_write_text(path: Path, text: str) -> None:
    tmp_name, dest = _stage_atomic_text(path, text)
    try:
        os.replace(tmp_name, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _validate_sourcemap_mode(sourcemap: object) -> SourceMapMode:
    if sourcemap is False:
        return False
    if sourcemap is True:
        return True
    if sourcemap == "inline":
        return "inline"
    if isinstance(sourcemap, Path):
        return sourcemap
    raise CompileError(f"Invalid sourcemap mode: {sourcemap!r}.")


def _ensure_distinct_output_paths(output_path: Path, target_map: Path | None) -> None:
    if target_map is None:
        return
    try:
        resolved_out = _resolve_path_strict_loops(output_path)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to resolve path '{output_path}': {exc}") from exc
    try:
        resolved_map = _resolve_path_strict_loops(target_map)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to resolve path '{target_map}': {exc}") from exc
    if resolved_out == resolved_map:
        raise ConfigError(
            f"Source map output path {target_map} resolves to the same path as CSS output "
            f"{output_path}."
        )
    if resolved_out in resolved_map.parents or resolved_map in resolved_out.parents:
        raise ConfigError(
            f"Output CSS path {output_path} and source map output path {target_map} "
            "must not overlap as parent/child paths."
        )


def _resolve_map_output_path(
    sourcemap: SourceMapMode,
    output_path: Path | None,
    explicit_root: Path | None,
) -> tuple[SourceMapMode, Path | None]:
    if isinstance(sourcemap, Path):
        resolved_map = (
            resolve_safe_path(explicit_root, sourcemap) if explicit_root is not None else sourcemap
        )
        if output_path is not None:
            _ensure_distinct_output_paths(output_path, resolved_map)
        return (resolved_map, resolved_map)
    if sourcemap is True and output_path is not None:
        default_map = output_path.with_name(f"{output_path.name}.map")
        if explicit_root is not None:
            resolve_safe_path(explicit_root, default_map)
        _ensure_distinct_output_paths(output_path, default_map)
    return (sourcemap, None)


def _target_map_path(
    *,
    output_path: Path,
    sourcemap: SourceMapMode,
    map_output_path: Path | None,
    has_source_map: bool,
) -> Path | None:
    if not has_source_map:
        return None
    if sourcemap is True:
        return output_path.with_name(f"{output_path.name}.map")
    return map_output_path


def _check_ancestors_are_dirs(path: Path, *, label: str, exc_cls: type[Exception]) -> None:
    for parent in path.parents:
        try:
            pst = os.stat(parent)
        except FileNotFoundError:
            continue
        except NotADirectoryError as exc:
            raise exc_cls(f"{label} parent path is not a directory: {parent}") from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ConfigError(f"Failed to resolve path '{path}': {exc}") from exc
            continue
        if not stat.S_ISDIR(pst.st_mode):
            raise exc_cls(f"{label} parent path is not a directory: {parent}")
        break


def _ensure_not_directory(output_path: Path, target_map: Path | None) -> None:
    if output_path.is_dir():
        raise IsADirectoryError(f"Output CSS path is a directory: {output_path}")
    _check_ancestors_are_dirs(output_path, label="Output CSS", exc_cls=NotADirectoryError)
    if target_map is not None:
        if target_map.is_dir():
            raise IsADirectoryError(f"Source map output path is a directory: {target_map}")
        _check_ancestors_are_dirs(target_map, label="Source map output", exc_cls=NotADirectoryError)


def _validate_cache_dir(cache_dir: Path) -> None:
    try:
        st = os.stat(cache_dir)
    except FileNotFoundError:
        _check_ancestors_are_dirs(cache_dir, label="Cache directory", exc_cls=ConfigError)
        return
    except NotADirectoryError as exc:
        raise ConfigError(f"Cache directory path is not a directory: {cache_dir}") from exc
    except OSError as exc:
        raise ConfigError(f"Failed to resolve cache directory '{cache_dir}': {exc}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise ConfigError(f"Cache directory path is not a directory: {cache_dir}")


def _read_css_file_safe(path: Path, *, raw_label: object) -> str:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    fd = -1
    try:
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ConfigError(
                    f"Failed to resolve path '{raw_label}': "
                    f"Symlink is not allowed or forms a symlink loop from '{path}'"
                ) from exc
            raise
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            raise IsADirectoryError(f"Input CSS path is a directory: {raw_label}")
        if not stat.S_ISREG(st.st_mode):
            raise ConfigError(f"Input CSS path is not a regular file: {raw_label}")
        with os.fdopen(fd, "r", encoding="utf-8-sig", newline=None) as handle:
            fd = -1
            return handle.read()
    finally:
        if fd != -1:
            os.close(fd)


def _read_bytes_safe(path: Path, *, label: str) -> bytes:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = -1
    try:
        try:
            fd = os.open(path, flags)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ConfigError(
                    f"Failed to resolve path '{label}': "
                    f"Symlink is not allowed or forms a symlink loop from '{path}'"
                ) from exc
            raise
        st = os.fstat(fd)
        if stat.S_ISDIR(st.st_mode):
            raise IsADirectoryError(f"{label} path is a directory: {path}")
        if not stat.S_ISREG(st.st_mode):
            raise ConfigError(f"{label} path is not a regular file: {path}")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read()
    finally:
        if fd != -1:
            os.close(fd)


def _find_multi_alt_brace_spans(text: str) -> list[tuple[int, int]]:
    """Return non-overlapping outermost closed multi-alt ``{...,...}`` spans.

    Matches ``scanner._expand_braces`` by ignoring ``[``/``]`` and requiring at least
    one top-level comma inside ``{...}``.
    """
    if "{" not in text:
        return []
    stack: list[list[int]] = []
    raw_spans: list[tuple[int, int]] = []
    for idx, ch in enumerate(text):
        if ch == "{":
            stack.append([idx])
        elif ch == "," and stack:
            stack[-1].append(idx)
        elif ch == "}" and stack:
            entry = stack.pop()
            if len(entry) >= 2:
                raw_spans.append((entry[0], idx))
    if not raw_spans:
        return []
    raw_spans.sort()
    merged: list[tuple[int, int]] = [raw_spans[0]]
    for start, end in raw_spans[1:]:
        if start > merged[-1][1]:
            merged.append((start, end))
    return merged


def _split_tail_segments(tail: str) -> tuple[str, ...]:
    portable = tail.replace("\\", "/")
    spans = _find_multi_alt_brace_spans(portable)
    parts: list[str] = []
    span_idx = 0
    span_count = len(spans)
    part_start = 0
    i = 0
    n = len(portable)
    while i < n:
        if span_idx < span_count and i == spans[span_idx][0]:
            i = spans[span_idx][1] + 1
            span_idx += 1
            continue
        if portable[i] == "/":
            part = portable[part_start:i]
            if part not in {"", "."}:
                parts.append(part)
            part_start = i + 1
        i += 1
    part = portable[part_start:n]
    if part not in {"", "."}:
        parts.append(part)
    return tuple(parts)


class _GlobStarAtom:
    __slots__ = ()


class _GlobAnyAtom:
    __slots__ = ()


@dataclass(frozen=True, slots=True)
class _GlobCharClassAtom:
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


_GLOB_STAR = _GlobStarAtom()
_GLOB_ANY = _GlobAnyAtom()
_GlobAtom = _GlobStarAtom | _GlobAnyAtom | _GlobCharClassAtom | str


def _parse_glob_segment(segment: str) -> tuple[_GlobAtom, ...]:
    """Compile a slash-free glob segment into linear-time matcher atoms."""
    atoms: list[_GlobAtom] = []
    i = 0
    n = len(segment)
    last_rbracket = segment.rfind("]")
    while i < n:
        ch = segment[i]
        if ch == "*":
            if not atoms or not isinstance(atoms[-1], _GlobStarAtom):
                atoms.append(_GLOB_STAR)
            i += 1
        elif ch == "?":
            atoms.append(_GLOB_ANY)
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
                atoms.append(_GlobCharClassAtom(negated, frozenset(singles), tuple(ranges)))
                i = j
            else:
                atoms.append("[")
                i += 1
        else:
            atoms.append(ch)
            i += 1
    return tuple(atoms)


def _match_glob_atom(atom: _GlobAtom, ch: str) -> bool:
    if isinstance(atom, _GlobAnyAtom):
        return True
    if isinstance(atom, _GlobCharClassAtom):
        return atom.matches(ch)
    if isinstance(atom, str):
        return atom == ch
    return False


def _match_glob_segment(atoms: tuple[_GlobAtom, ...], text: str) -> bool:
    """Match a single path segment using a non-backtracking two-pointer algorithm."""
    pi = 0
    si = 0
    star_pi = -1
    star_si = -1
    plen = len(atoms)
    slen = len(text)
    while si < slen:
        if pi < plen and isinstance(atoms[pi], _GlobStarAtom):
            star_pi = pi
            star_si = si
            pi += 1
        elif pi < plen and _match_glob_atom(atoms[pi], text[si]):
            pi += 1
            si += 1
        elif star_pi != -1:
            pi = star_pi + 1
            star_si += 1
            si = star_si
        else:
            return False
    while pi < plen and isinstance(atoms[pi], _GlobStarAtom):
        pi += 1
    return pi == plen


def _expand_first_brace_in_segment(
    seg: str,
    *,
    max_alts: int | None = None,
    max_bytes: int | None = None,
    limit_label: str | None = None,
) -> list[str] | None:
    """Expand the leftmost outermost multi-alt ``{a,b}`` group, ignoring ``[`` like scanner."""
    if "{" not in seg:
        return None
    stack: list[list[int]] = []
    best: tuple[int, int, tuple[int, ...]] | None = None
    for idx, ch in enumerate(seg):
        if ch == "{":
            stack.append([idx])
        elif ch == "," and stack:
            stack[-1].append(idx)
        elif ch == "}" and stack:
            entry = stack.pop()
            if len(entry) >= 2:
                open_idx = entry[0]
                if best is None or open_idx < best[0]:
                    best = (open_idx, idx, tuple(entry[1:]))
    if best is None:
        return None
    open_idx, close_idx, commas = best
    alt_count = len(commas) + 1
    if max_alts is not None and alt_count > max_alts:
        raise ConfigError(limit_label or "Glob brace expansion exceeded limit.")
    prefix = seg[:open_idx]
    suffix = seg[close_idx + 1 :]
    if max_bytes is not None:
        total_bytes = (len(prefix) + len(suffix)) * alt_count + (close_idx - open_idx - alt_count)
        if total_bytes > max_bytes:
            raise ConfigError(limit_label or "Glob brace expansion exceeded byte limit.")
    alts: list[str] = []
    part_start = open_idx + 1
    for comma_idx in commas:
        alts.append(f"{prefix}{seg[part_start:comma_idx]}{suffix}")
        part_start = comma_idx + 1
    alts.append(f"{prefix}{seg[part_start:close_idx]}{suffix}")
    return alts


def _project_exclude_pattern(
    exc_pat: str,
    directive_root: Path,
    caller_root: Path,
) -> list[str]:
    """Project a ``directive_root``-relative exclude glob onto ``caller_root``."""
    if len(exc_pat) > _MAX_PATTERN_LEN:
        raise ConfigError(f"Glob pattern exceeds maximum length ({_MAX_PATTERN_LEN}).")
    static_prefix, glob_tail = _split_source_target(exc_pat)
    if len(glob_tail) > _MAX_PATTERN_LEN:
        raise ConfigError(f"Glob pattern exceeds maximum length ({_MAX_PATTERN_LEN}).")
    try:
        resolved_prefix = _resolve_path_strict_loops(directive_root / static_prefix)
    except (OSError, RuntimeError, ValueError) as exc:
        raise ConfigError(f"Failed to resolve exclude path '{exc_pat}': {exc}") from exc
    if resolved_prefix.is_relative_to(caller_root) and (
        "{" not in glob_tail or resolved_prefix != caller_root
    ):
        return [_to_relative_pattern(resolved_prefix, glob_tail, caller_root)]
    if not caller_root.is_relative_to(resolved_prefix):
        return []
    if not glob_tail:
        return ["**"]

    rel_parts = caller_root.relative_to(resolved_prefix).parts
    initial_segs = _split_tail_segments(glob_tail)
    if not initial_segs:
        return ["**"]

    projected: list[str] = []
    projected_seen: set[str] = set()
    dstar_seen: set[tuple[int, tuple[str, ...]]] = set()
    queue: deque[tuple[int, tuple[str, ...]]] = deque([(0, initial_segs)])
    steps = 0
    max_steps = 1024
    expanded_bytes = sum(len(s) for s in initial_segs)
    max_expanded_bytes = _MAX_EXPANDED_BYTES
    limit_msg = f"@source not exclusion pattern expansion exceeded limit ({max_steps}): {exc_pat!r}"

    def _emit(pat: str) -> None:
        cleaned = pat.lstrip("/") or "**"
        if cleaned not in projected_seen:
            projected_seen.add(cleaned)
            projected.append(cleaned)

    def _alt_segments(alt: str) -> tuple[str, ...]:
        if "/" in alt:
            return _split_tail_segments(alt)
        return () if alt in {"", "."} else (alt,)

    while queue:
        steps += 1
        if steps > max_steps:
            raise ConfigError(limit_msg)
        rel_idx, segs = queue.popleft()
        if rel_idx >= len(rel_parts):
            expanded_tail: list[str] | None = None
            expand_idx = -1
            remaining_budget = max_steps - steps - len(queue)
            remaining_bytes = max_expanded_bytes - expanded_bytes
            for idx, tail_seg in enumerate(segs):
                cand = _expand_first_brace_in_segment(
                    tail_seg,
                    max_alts=remaining_budget,
                    max_bytes=remaining_bytes,
                    limit_label=limit_msg,
                )
                if cand is not None:
                    expanded_tail = cand
                    expand_idx = idx
                    break
            if expanded_tail is not None:
                if steps + len(queue) + len(expanded_tail) > max_steps:
                    raise ConfigError(limit_msg)
                before = segs[:expand_idx]
                after = segs[expand_idx + 1 :]
                other_bytes = sum(len(s) for s in before) + sum(len(s) for s in after)
                if expanded_bytes + other_bytes * len(expanded_tail) > max_expanded_bytes:
                    raise ConfigError(limit_msg)
                for alt in expanded_tail:
                    alt_segs = _alt_segments(alt)
                    expanded_bytes += other_bytes + sum(len(s) for s in alt_segs)
                    if expanded_bytes > max_expanded_bytes:
                        raise ConfigError(limit_msg)
                    queue.append((rel_idx, (*before, *alt_segs, *after)))
                continue
            cleaned_segs = tuple(s for s in segs if s not in {"", "."})
            _emit("/".join(cleaned_segs) if cleaned_segs else "**")
            continue
        if not segs:
            _emit("**")
            continue

        seg = segs[0]
        rest = segs[1:]
        if seg == ".":
            queue.append((rel_idx, rest))
            continue
        expanded = _expand_first_brace_in_segment(
            seg,
            max_alts=max_steps - steps - len(queue),
            max_bytes=max_expanded_bytes - expanded_bytes,
            limit_label=limit_msg,
        )
        if expanded is not None:
            if steps + len(queue) + len(expanded) > max_steps:
                raise ConfigError(limit_msg)
            other_bytes = sum(len(s) for s in rest)
            if expanded_bytes + other_bytes * len(expanded) > max_expanded_bytes:
                raise ConfigError(limit_msg)
            for alt in expanded:
                alt_segs = _alt_segments(alt)
                expanded_bytes += other_bytes + sum(len(s) for s in alt_segs)
                if expanded_bytes > max_expanded_bytes:
                    raise ConfigError(limit_msg)
                queue.append((rel_idx, (*alt_segs, *rest)))
            continue
        if seg == "**":
            _emit("/".join(segs))
            next_idx = 1
            while next_idx < len(segs) and segs[next_idx] == "**":
                next_idx += 1
            after_dstar = segs[next_idx:]
            if after_dstar:
                after_bytes = sum(len(s) for s in after_dstar)
                for target_idx in range(rel_idx, len(rel_parts)):
                    state_key = (target_idx, after_dstar)
                    if state_key not in dstar_seen:
                        if steps + len(queue) + 1 > max_steps:
                            raise ConfigError(limit_msg)
                        expanded_bytes += after_bytes
                        if expanded_bytes > max_expanded_bytes:
                            raise ConfigError(limit_msg)
                        dstar_seen.add(state_key)
                        queue.append(state_key)
            continue
        if _match_glob_segment(_parse_glob_segment(seg), rel_parts[rel_idx]):
            queue.append((rel_idx + 1, rest))

    return projected


def _merge_scan_results(
    results: Sequence[tuple[Path, ScanResult]],
    *,
    cached_paths: Sequence[frozenset[Path] | set[Path]] | None = None,
) -> tuple[set[str], list[ElementClasses], int, int]:
    candidates: set[str] = set()
    elements: list[ElementClasses] = []
    files_scanned = 0
    files_cached = 0
    seen_paths: set[Path] = set()
    for idx, (_root, sr) in enumerate(results):
        candidates.update(sr.candidates)
        if not sr.file_results:
            files_scanned += sr.files_scanned
            files_cached += sr.files_cached
            elements.extend(sr.elements)
            continue
        sr_cached_norm: set[Path] | None = None
        if cached_paths is not None and idx < len(cached_paths):
            sr_cached_norm = {p.resolve(strict=False) for p in cached_paths[idx]}
        allowed_paths: set[Path] = set()
        new_cached = 0
        new_scanned = 0
        for fres in sr.file_results.values():
            norm = fres.path.resolve(strict=False)
            if norm not in seen_paths:
                seen_paths.add(norm)
                allowed_paths.add(fres.path)
                if sr_cached_norm is not None:
                    if norm in sr_cached_norm:
                        new_cached += 1
                    else:
                        new_scanned += 1
        if sr_cached_norm is not None:
            files_scanned += new_scanned
            files_cached += new_cached
        else:
            new_count = len(allowed_paths)
            if sr.files_cached == 0:
                files_scanned += new_count
            elif sr.files_scanned == 0:
                files_cached += new_count
            else:
                scanned_add = min(sr.files_scanned, new_count)
                files_scanned += scanned_add
                files_cached += new_count - scanned_add
        elements.extend(elem for elem in sr.elements if elem.path in allowed_paths)
    return (candidates, elements, files_scanned, files_cached)


def _compile_impl(
    css_text: str,
    *,
    parse_source: str,
    logical_source: str,
    input_path: Path | None,
    sources: Sequence[str] | None,
    classes: str | Iterable[str] | None,
    theme: Mapping[str, str] | None,
    explicit_root: Path | None,
    minify: bool,
    sourcemap: SourceMapMode,
    output_path: Path | None,
    preflight: bool,
    cache: CandidateCache | None,
    disable_sources_on_source_none: bool,
) -> CompileResult:
    t0 = time.perf_counter()
    validated_sm, _ = _resolve_map_output_path(sourcemap, output_path, explicit_root)
    stylesheet = _normalize_framework_imports(parse_css(css_text, source=parse_source))

    source_none, dir_entries = _extract_source_directives(stylesheet)
    use_caller_sources = bool(sources) and not (disable_sources_on_source_none and source_none)

    scan_pairs: list[tuple[Path, ScanResult]] = []
    if explicit_root is not None:
        caller_scan_root, directive_includes, directive_excludes = (
            _resolve_directives_and_scan_root(
                dir_entries,
                input_path=input_path,
                explicit_root=explicit_root,
            )
        )
        combined_patterns: list[str] = []
        if use_caller_sources and sources is not None:
            combined_patterns.extend(sources)
        combined_patterns.extend(directive_includes)
        if combined_patterns:
            sr = scan_sources(
                combined_patterns,
                root=caller_scan_root,
                exclude=directive_excludes,
                cache=cache,
            )
            scan_pairs.append((caller_scan_root, sr))
    else:
        caller_scan_root = resolve_safe_path(
            input_path.parent if input_path is not None else Path.cwd(),
            ".",
        )
        directive_scan_root = caller_scan_root
        directive_includes = []
        directive_excludes = []
        if dir_entries:
            directive_scan_root, directive_includes, directive_excludes = (
                _resolve_directives_and_scan_root(
                    dir_entries,
                    input_path=input_path,
                    explicit_root=None,
                )
            )
        if use_caller_sources and sources is not None and directive_scan_root == caller_scan_root:
            combined_patterns = [*sources, *directive_includes]
            merged_sr = scan_sources(
                combined_patterns,
                root=caller_scan_root,
                exclude=directive_excludes,
                cache=cache,
            )
            scan_pairs.append((caller_scan_root, merged_sr))
        else:
            if use_caller_sources and sources is not None:
                caller_excludes: list[str] = []
                for exc_pat in directive_excludes:
                    caller_excludes.extend(
                        _project_exclude_pattern(exc_pat, directive_scan_root, caller_scan_root)
                    )
                caller_sr = scan_sources(
                    sources,
                    root=caller_scan_root,
                    exclude=caller_excludes,
                    cache=cache,
                )
                scan_pairs.append((caller_scan_root, caller_sr))
            if directive_includes:
                dir_cache = cache if directive_scan_root == caller_scan_root else None
                dir_sr = scan_sources(
                    directive_includes,
                    root=directive_scan_root,
                    exclude=directive_excludes,
                    cache=dir_cache,
                )
                scan_pairs.append((directive_scan_root, dir_sr))

    class_candidates, class_counts = _parse_classes_arg(classes)
    combined_candidates: set[str] = set(class_candidates)
    utility_counts: Counter[str] = Counter(class_counts)
    files_scanned = 0
    files_cached = 0
    if scan_pairs:
        scanned_cands, scanned_elems, files_scanned, files_cached = _merge_scan_results(scan_pairs)
        combined_candidates.update(scanned_cands)
        for elem in scanned_elems:
            utility_counts.update(elem.classes)

    has_fw_import = any(_is_framework_import(imp.target) for imp in stylesheet.imports)
    has_reference = bool(stylesheet.references)
    include_defaults: bool | None = True if (not has_fw_import and not has_reference) else None
    built_theme = Theme.from_stylesheet(
        stylesheet,
        overrides=theme,
        include_defaults=include_defaults,
    )
    graph = resolve_candidates(
        combined_candidates,
        stylesheet,
        built_theme,
        include_preflight=preflight,
    )

    if input_path is not None:
        resolved_input = input_path.resolve(strict=False)
        if resolved_input.is_relative_to(caller_scan_root):
            logical_source = resolved_input.relative_to(caller_scan_root).as_posix()
        else:
            logical_source = input_path.name

    css_out, source_map = emit_css(
        graph,
        minify=minify,
        sourcemap=validated_sm,
        output_path=output_path,
        sources_content={logical_source: css_text},
    )

    css_bytes = css_out.encode("utf-8")
    raw_bytes = len(css_bytes)
    gzip_bytes = len(gzip.compress(css_bytes, mtime=0))
    utilities_emitted = len({r.raw_candidate for r in graph.rules if r.raw_candidate})
    top_utilities = tuple(
        sorted(utility_counts.items(), key=lambda item: (-item[1], item[0]))[:_TOP_UTILITIES_LIMIT]
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    stats = CompileStats(
        files_scanned=files_scanned,
        files_cached=files_cached,
        candidates_found=len(combined_candidates),
        utilities_emitted=utilities_emitted,
        raw_bytes=raw_bytes,
        gzip_bytes=gzip_bytes,
        elapsed_ms=elapsed_ms,
        top_utilities=top_utilities,
    )
    return CompileResult(
        css=css_out,
        source_map=source_map,
        stats=stats,
        diagnostics=graph.diagnostics,
        candidates=frozenset(combined_candidates),
        unknown_candidates=graph.unknown_candidates,
    )


def _write_outputs(
    result: CompileResult,
    *,
    output_path: Path,
    sourcemap: SourceMapMode,
    map_output_path: Path | None,
) -> None:
    target_map = _target_map_path(
        output_path=output_path,
        sourcemap=sourcemap,
        map_output_path=map_output_path,
        has_source_map=result.source_map is not None,
    )
    _ensure_distinct_output_paths(output_path, target_map)
    _ensure_not_directory(output_path, target_map)
    staged: list[tuple[str, Path]] = []
    try:
        staged.append(_stage_atomic_text(output_path, result.css))
        if target_map is not None and result.source_map is not None:
            staged.append(_stage_atomic_text(target_map, result.source_map))
        while staged:
            tmp_name, dest = staged[0]
            os.replace(tmp_name, dest)
            staged.pop(0)
    except BaseException:
        for tmp_name, _dest in staged:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        raise


def compile(
    css: str | os.PathLike[str] | None = None,
    *,
    sources: Sequence[str] | None = None,
    classes: str | Iterable[str] | None = None,
    theme: Mapping[str, str] | None = None,
    root: str | os.PathLike[str] | None = None,
    minify: bool = False,
    sourcemap: SourceMapMode = False,
    preflight: bool = True,
    cache: CandidateCache | None = None,
) -> CompileResult:
    """Compile a CSS-first stylesheet string (or file path) and optional classes/sources."""
    explicit_root = (
        resolve_safe_path(_coerce_path(root, label="Project root"), ".")
        if root is not None
        else None
    )
    input_path: Path | None = None
    if css is None:
        css_text = _DEFAULT_STYLESHEET
        parse_source = "<default>"
        logical_source = "<default>"
    elif isinstance(css, os.PathLike):
        raw_path = _coerce_path(css, label="Input CSS path")
        input_path = (
            resolve_safe_path(explicit_root, raw_path) if explicit_root is not None else raw_path
        )
        css_text = _read_css_file_safe(input_path, raw_label=raw_path)
        parse_source = str(input_path)
        logical_source = input_path.name
    elif isinstance(css, str):
        css_text = css
        parse_source = "<string>"
        logical_source = "<string>"
    else:
        raise CompileError(f"Expected CSS string, path, or None, got {type(css).__name__}.")

    return _compile_impl(
        css_text,
        parse_source=parse_source,
        logical_source=logical_source,
        input_path=input_path,
        sources=sources,
        classes=classes,
        theme=theme,
        explicit_root=explicit_root,
        minify=minify,
        sourcemap=sourcemap,
        output_path=None,
        preflight=preflight,
        cache=cache,
        disable_sources_on_source_none=False,
    )


def compile_file(
    input_path: str | os.PathLike[str],
    output_path: str | os.PathLike[str] | None = None,
    *,
    sources: Sequence[str] | None = None,
    classes: str | Iterable[str] | None = None,
    theme: Mapping[str, str] | None = None,
    root: str | os.PathLike[str] | None = None,
    minify: bool = False,
    sourcemap: SourceMapMode = False,
    preflight: bool = True,
    cache: CandidateCache | None = None,
) -> CompileResult:
    """Compile an input CSS file, optionally writing CSS and external Source Map v3 atomically.

    Note: ``@import "pywind" source(none);`` suppresses caller-provided ``sources=``.
    """
    explicit_root = (
        resolve_safe_path(_coerce_path(root, label="Project root"), ".")
        if root is not None
        else None
    )
    raw_in = _coerce_path(input_path, label="Input CSS path")
    resolved_in = resolve_safe_path(explicit_root, raw_in) if explicit_root is not None else raw_in
    css_text = _read_css_file_safe(resolved_in, raw_label=raw_in)

    validated_sm = _validate_sourcemap_mode(sourcemap)
    resolved_out: Path | None = None
    if output_path is not None:
        raw_out = _coerce_path(output_path, label="Output CSS path")
        resolved_out = (
            resolve_safe_path(explicit_root, raw_out) if explicit_root is not None else raw_out
        )

    effective_sm, map_output_path = _resolve_map_output_path(
        validated_sm,
        resolved_out,
        explicit_root,
    )

    result = _compile_impl(
        css_text,
        parse_source=str(resolved_in),
        logical_source=resolved_in.name,
        input_path=resolved_in,
        sources=sources,
        classes=classes,
        theme=theme,
        explicit_root=explicit_root,
        minify=minify,
        sourcemap=effective_sm,
        output_path=resolved_out,
        preflight=preflight,
        cache=cache,
        disable_sources_on_source_none=True,
    )

    if resolved_out is not None:
        _write_outputs(
            result,
            output_path=resolved_out,
            sourcemap=effective_sm,
            map_output_path=map_output_path,
        )
    return result


def compile_project(
    config: PyWindConfig | None = None,
    *,
    root: str | os.PathLike[str] | None = None,
    cache: CandidateCache | None = None,
    write: bool = True,
) -> CompileResult:
    """Compile a PyWind project defined by ``PyWindConfig`` or ``pyproject.toml``."""
    cfg = load_config(root=root) if config is None else config
    base_root = cfg.root if root is None else _coerce_path(root, label="Project root")
    effective_root = resolve_safe_path(base_root, ".")

    resolved_input: Path | None = (
        resolve_safe_path(effective_root, cfg.input) if cfg.input is not None else None
    )
    resolved_output: Path | None = (
        resolve_safe_path(effective_root, cfg.output) if cfg.output is not None else None
    )
    validated_cache_dir: Path | None = (
        resolve_safe_path(effective_root, cfg.cache_dir) if cfg.cache_dir is not None else None
    )
    validated_sm = _validate_sourcemap_mode(cfg.sourcemap)
    effective_sm, map_output_path = _resolve_map_output_path(
        validated_sm,
        resolved_output,
        effective_root,
    )

    if write and resolved_output is not None:
        prelim_map = (
            resolved_output.with_name(f"{resolved_output.name}.map")
            if effective_sm is True
            else map_output_path
        )
        _ensure_distinct_output_paths(resolved_output, prelim_map)
        _ensure_not_directory(resolved_output, prelim_map)
    if cache is None and validated_cache_dir is not None:
        _validate_cache_dir(validated_cache_dir)

    if resolved_input is not None:
        css_text = _read_css_file_safe(resolved_input, raw_label=cfg.input)
        parse_source = str(resolved_input)
        logical_source = resolved_input.relative_to(effective_root).as_posix()
    else:
        css_text = _DEFAULT_STYLESHEET
        parse_source = "<default>"
        logical_source = "<default>"

    owned_cache: CandidateCache | None = None
    active_cache = cache
    if active_cache is None and validated_cache_dir is not None:
        owned_cache = CandidateCache(validated_cache_dir, root=effective_root)
        owned_cache.load()
        active_cache = owned_cache

    result = _compile_impl(
        css_text,
        parse_source=parse_source,
        logical_source=logical_source,
        input_path=resolved_input,
        sources=cfg.sources,
        classes=None,
        theme=None,
        explicit_root=effective_root,
        minify=cfg.minify,
        sourcemap=effective_sm,
        output_path=resolved_output,
        preflight=True,
        cache=active_cache,
        disable_sources_on_source_none=True,
    )

    if write and resolved_output is not None:
        _write_outputs(
            result,
            output_path=resolved_output,
            sourcemap=effective_sm,
            map_output_path=map_output_path,
        )

    if owned_cache is not None and write:
        owned_cache.save()

    return result


__all__ = [
    "CompileResult",
    "CompileStats",
    "compile",
    "compile_file",
    "compile_project",
]
