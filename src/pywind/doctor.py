"""Read-only project diagnostics for ``pywind doctor``."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeAlias

from pywind.cache import CandidateCache, ElementClasses
from pywind.compiler import (
    _DEFAULT_STYLESHEET,
    _extract_source_directives,
    _is_framework_import,
    _merge_scan_results,
    _normalize_framework_imports,
    _read_bytes_safe,
    _read_css_file_safe,
    _resolve_directives_and_scan_root,
    _resolve_map_output_path,
    _validate_cache_dir,
    _validate_sourcemap_mode,
)
from pywind.config import PyWindConfig, resolve_safe_path
from pywind.css_parser import (
    AtRule,
    CSSNode,
    CSSRule,
    CustomVariantDirective,
    LayerBlock,
    Stylesheet,
    UnsupportedDirective,
    UtilityBlock,
    VariantDirective,
    expand_source_inline,
    parse_css,
)
from pywind.emitter import emit_css
from pywind.errors import CompileError, ConfigError, CSSParseError
from pywind.merge import find_conflicts
from pywind.resolver import resolve_candidates, validate_candidate
from pywind.scanner import scan_sources
from pywind.theme import Theme
from pywind.utilities.functional import FUNCTIONAL_ROOTS
from pywind.utilities.parser import (
    MAX_BRACKET_DEPTH,
    ParsedCandidate,
    _is_valid_css_var_name,
    _split_variants,
    parse_candidate,
)
from pywind.utilities.static import STATIC_UTILITIES
from pywind.variants import BUILTIN_VARIANT_MAP, VariantRegistry, _iter_custom_variants

Severity: TypeAlias = Literal["error", "warning", "info"]

_SEVERITY_RANK: dict[Severity, int] = {"error": 0, "warning": 1, "info": 2}
_COLOR_KEYWORDS: tuple[str, ...] = ("transparent", "current", "inherit")
_MAX_FUZZY_LEN = 80
_MAX_FUZZY_HYPHENS = 8
_MAX_FUZZY_UNKNOWN_TOKENS = 250

_LEGACY_JS_CONFIGS: tuple[str, ...] = (
    "tailwind.config.js",
    "tailwind.config.cjs",
    "tailwind.config.mjs",
    "tailwind.config.ts",
)

_REMOVED_OPACITY_ROOTS: tuple[tuple[str, str], ...] = (
    ("bg-opacity-", "bg-<color>/<alpha> (e.g. bg-black/50)"),
    ("text-opacity-", "text-<color>/<alpha>"),
    ("border-opacity-", "border-<color>/<alpha>"),
    ("divide-opacity-", "divide-<color>/<alpha>"),
    ("ring-opacity-", "ring-<color>/<alpha>"),
    ("placeholder-opacity-", "placeholder:text-<color>/<alpha>"),
)

_REMOVED_BARE_UTILITIES: dict[str, str] = {
    "transform": (
        "Remove 'transform' (transform utilities work standalone in v4; "
        "use 'transform-none' to reset or 'transform-gpu'/'transform-cpu' if needed)."
    ),
    "filter": (
        "Remove 'filter' (filter utilities work standalone in v4; use 'filter-none' to reset)."
    ),
    "backdrop-filter": (
        "Remove 'backdrop-filter' (backdrop-filter utilities work standalone in v4; "
        "use 'backdrop-filter-none' to reset)."
    ),
}

_SCALE_SHIFTED_UTILITIES: dict[str, tuple[str, str]] = {
    "shadow-sm": ("shadow-xs", "'shadow-sm' is larger in v4 (old 'shadow')."),
    "shadow": ("shadow-sm", "Bare 'shadow' is a deprecated alias in v4."),
    "shadow-inner": ("inset-shadow-sm", "'shadow-inner' is a deprecated alias in v4."),
    "drop-shadow-sm": ("drop-shadow-xs", "'drop-shadow-sm' scale shifted in v4."),
    "drop-shadow": ("drop-shadow-sm", "Bare 'drop-shadow' is a deprecated alias in v4."),
    "blur-sm": ("blur-xs", "'blur-sm' is now 8px (was 4px) in v4."),
    "blur": ("blur-sm", "Bare 'blur' is a deprecated alias in v4."),
    "backdrop-blur-sm": ("backdrop-blur-xs", "'backdrop-blur-sm' is now 8px (was 4px) in v4."),
    "backdrop-blur": ("backdrop-blur-sm", "Bare 'backdrop-blur' is a deprecated alias in v4."),
    "rounded-sm": ("rounded-xs", "'rounded-sm' is now 0.25rem (was 0.125rem) in v4."),
    "rounded": ("rounded-sm", "Bare 'rounded' is a deprecated alias in v4."),
    "outline-none": (
        "outline-hidden",
        "'outline-none' drops the forced-colors fallback in v4.",
    ),
    "ring": ("ring-3", "Bare 'ring' is now 1px currentcolor (was 3px blue-500) in v4."),
}

_DEPRECATED_STATIC_ALIASES: dict[str, str] = {
    "overflow-ellipsis": "text-ellipsis",
    "decoration-slice": "box-decoration-slice",
    "decoration-clone": "box-decoration-clone",
    "max-w-prose": "max-w-[65ch]",
    "break-words": "wrap-break-word",
    "bg-left-top": "bg-top-left",
    "bg-right-top": "bg-top-right",
    "bg-left-bottom": "bg-bottom-left",
    "bg-right-bottom": "bg-bottom-right",
    "object-left-top": "object-top-left",
    "object-right-top": "object-top-right",
    "object-left-bottom": "object-bottom-left",
    "object-right-bottom": "object-bottom-right",
}

_DEPRECATED_STATIC_VOCAB_EXCLUDE: frozenset[str] = frozenset(_DEPRECATED_STATIC_ALIASES)

_DEPRECATED_FUNCTIONAL_VOCAB_EXCLUDE: frozenset[str] = frozenset(
    {"flex-shrink", "flex-grow", "start", "end", "max-w-screen"}
)

_ARBITRARY_COMMA_ROOTS: frozenset[str] = frozenset(
    {
        "grid-cols",
        "grid-rows",
        "auto-cols",
        "auto-rows",
        "object",
        "origin",
        "perspective-origin",
    }
)

_COLOR_ONLY_ROOTS: tuple[str, ...] = (
    "bg",
    "divide",
    "placeholder",
    "from",
    "via",
    "to",
    "mask-b-from",
    "mask-b-to",
    "mask-l-from",
    "mask-l-to",
    "mask-r-from",
    "mask-r-to",
    "mask-t-from",
    "mask-t-to",
    "mask-x-from",
    "mask-x-to",
    "mask-y-from",
    "mask-y-to",
    "mask-linear-from",
    "mask-linear-to",
    "mask-radial-from",
    "mask-radial-to",
    "mask-conic-from",
    "mask-conic-to",
    "border",
    "border-x",
    "border-y",
    "border-s",
    "border-e",
    "border-bs",
    "border-be",
    "border-t",
    "border-r",
    "border-b",
    "border-l",
    "outline",
    "ring",
    "inset-ring",
    "ring-offset",
    "accent",
    "caret",
    "fill",
    "stroke",
    "decoration",
    "scrollbar-thumb",
    "scrollbar-track",
)

_ROOT_NAMESPACES: dict[str, tuple[str, ...]] = {
    **{root: ("color",) for root in _COLOR_ONLY_ROOTS},
    "text": ("text", "color"),
    "shadow": ("shadow", "color"),
    "inset-shadow": ("inset-shadow", "color"),
    "text-shadow": ("text-shadow", "color"),
    "drop-shadow": ("drop-shadow", "color"),
    "rounded": ("radius",),
    "rounded-s": ("radius",),
    "rounded-e": ("radius",),
    "rounded-t": ("radius",),
    "rounded-r": ("radius",),
    "rounded-b": ("radius",),
    "rounded-l": ("radius",),
    "rounded-ss": ("radius",),
    "rounded-se": ("radius",),
    "rounded-ee": ("radius",),
    "rounded-es": ("radius",),
    "rounded-tl": ("radius",),
    "rounded-tr": ("radius",),
    "rounded-br": ("radius",),
    "rounded-bl": ("radius",),
    "font": ("font", "font-weight"),
    "leading": ("leading",),
    "tracking": ("tracking",),
    "blur": ("blur",),
    "backdrop-blur": ("blur",),
    "ease": ("ease",),
    "animate": ("animate",),
    "aspect": ("aspect",),
    "perspective": ("perspective",),
    "columns": ("container",),
    "max-w": ("container",),
    "max-inline": ("container",),
    "w": ("container",),
    "min-w": ("container",),
    "min-inline": ("container",),
    "basis": ("container",),
}

_DEPRECATED_STATIC_PREFIX_EXCLUDE: tuple[str, ...] = (
    "bg-gradient-to-",
    "flex-shrink",
    "flex-grow",
    "start-",
    "end-",
    "max-w-screen",
)

_BASE_STATIC_VOCAB: tuple[str, ...] = tuple(
    sorted(
        name
        for name in STATIC_UTILITIES
        if name not in _DEPRECATED_STATIC_VOCAB_EXCLUDE
        and not name.startswith(_DEPRECATED_STATIC_PREFIX_EXCLUDE)
    )
)
_BASE_FUNCTIONAL_VOCAB: tuple[str, ...] = tuple(
    sorted(name for name in FUNCTIONAL_ROOTS if name not in _DEPRECATED_FUNCTIONAL_VOCAB_EXCLUDE)
)
_FUNCTIONAL_ROOTS_BY_LEN: tuple[str, ...] = tuple(
    sorted(
        (name for name in FUNCTIONAL_ROOTS if name not in _DEPRECATED_FUNCTIONAL_VOCAB_EXCLUDE),
        key=lambda name: (-len(name), name),
    )
)
_BASE_VARIANT_VOCAB: frozenset[str] = frozenset(BUILTIN_VARIANT_MAP)


@dataclass(frozen=True, slots=True)
class DoctorIssue:
    """Single diagnostic finding emitted by :func:`diagnose_project`."""

    severity: Severity
    code: str
    message: str
    path: Path | None = None
    line: int | None = None
    column: int | None = None
    token: str | None = None
    suggestion: str | None = None


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Aggregated read-only audit report returned by :func:`diagnose_project`."""

    issues: tuple[DoctorIssue, ...]
    classes_checked: int
    stale_css: bool
    exit_code: int
    missing_css: bool = False
    files_checked: int = 0

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "error")

    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "warning")

    @property
    def info_count(self) -> int:
        return sum(1 for issue in self.issues if issue.severity == "info")


def _issue_sort_key(
    issue: DoctorIssue,
) -> tuple[int, str, int, int, str, str, str]:
    return (
        _SEVERITY_RANK[issue.severity],
        issue.path.as_posix() if issue.path is not None else "",
        issue.line or 0,
        issue.column or 0,
        issue.code,
        issue.token or "",
        issue.message,
    )


def _compute_exit_code(issues: Sequence[DoctorIssue], *, strict: bool) -> int:
    if strict:
        return 1 if any(issue.severity in ("error", "warning") for issue in issues) else 0
    return 1 if any(issue.severity == "error" for issue in issues) else 0


def _finalize_report(
    issues: list[DoctorIssue],
    *,
    classes_checked: int,
    stale_css: bool,
    missing_css: bool,
    files_checked: int,
    strict: bool,
) -> DoctorReport:
    ordered = tuple(sorted(issues, key=_issue_sort_key))
    return DoctorReport(
        issues=ordered,
        classes_checked=classes_checked,
        stale_css=stale_css,
        exit_code=_compute_exit_code(ordered, strict=strict),
        missing_css=missing_css,
        files_checked=files_checked,
    )


def _max_edit_distance(query: str) -> int:
    return 1 if len(query) <= 4 else 2


def _osa_distance(a: str, b: str, max_dist: int) -> int | None:
    """Compute banded Optimal String Alignment distance bounded by ``max_dist``."""
    la = len(a)
    lb = len(b)
    diff = la - lb
    if diff > max_dist or diff < -max_dist:
        return None
    if a == b:
        return 0
    inf = max_dist + 1
    prev_prev: list[int] | None = None
    prev = [inf] * (lb + 1)
    init_end = lb if lb < max_dist else max_dist
    for j in range(init_end + 1):
        prev[j] = j
    for i in range(1, la + 1):
        ch_a = a[i - 1]
        a_prev = a[i - 2] if i > 1 else ""
        curr = [inf] * (lb + 1)
        if i <= max_dist:
            curr[0] = i
        j_start = i - max_dist
        if j_start < 1:
            j_start = 1
        j_end = i + max_dist
        if j_end > lb:
            j_end = lb
        row_min = curr[0]
        for j in range(j_start, j_end + 1):
            ch_b = b[j - 1]
            best = prev[j] + 1
            left = curr[j - 1] + 1
            if left < best:
                best = left
            diag = prev[j - 1] if ch_a == ch_b else prev[j - 1] + 1
            if diag < best:
                best = diag
            if prev_prev is not None and j > 1 and ch_a == b[j - 2] and a_prev == ch_b:
                trans = prev_prev[j - 2] + 1
                if trans < best:
                    best = trans
            curr[j] = best
            if best < row_min:
                row_min = best
        if row_min > max_dist:
            return None
        prev_prev = prev
        prev = curr
    dist = prev[lb]
    return dist if dist <= max_dist else None


def _bucket_by_len(vocab: Sequence[str]) -> dict[int, tuple[str, ...]]:
    buckets: dict[int, list[str]] = defaultdict(list)
    for item in vocab:
        buckets[len(item)].append(item)
    return {length: tuple(items) for length, items in buckets.items()}


def _rank_fuzzy_matches(
    query: str,
    vocab: Sequence[str],
    *,
    limit: int = 5,
    buckets: dict[int, tuple[str, ...]] | None = None,
) -> list[str]:
    if not query or len(query) > _MAX_FUZZY_LEN:
        return []
    max_dist = _max_edit_distance(query)
    qlen = len(query)
    if buckets is None:
        buckets = _bucket_by_len(vocab)
    scored: list[tuple[int, int, str]] = []
    min_len = max(1, qlen - max_dist)
    for cand_len in range(min_len, qlen + max_dist + 1):
        cands = buckets.get(cand_len)
        if not cands:
            continue
        len_diff = abs(cand_len - qlen)
        for cand in cands:
            if cand == query:
                continue
            dist = _osa_distance(query, cand, max_dist)
            if dist is not None:
                scored.append((dist, len_diff, cand))
    scored.sort()
    return [cand for _, _, cand in scored[:limit]]


def _walk_directive_issues(
    nodes: Sequence[CSSNode],
    *,
    input_path: Path | None,
    issues: list[DoctorIssue],
    reported_unsupported: set[str],
    visited_util_ids: set[int] | None = None,
) -> None:
    if visited_util_ids is None:
        visited_util_ids = set()
    for node in nodes:
        if isinstance(node, AtRule):
            if node.name.lower() == "tailwind":
                params = f" {node.params}" if node.params else ""
                issues.append(
                    DoctorIssue(
                        severity="error",
                        code="removed-v3-directive",
                        message=(
                            f"Removed v3 directive '@tailwind{params};' is not supported in v4. "
                            "Replace it with '@import \"pywind\";'."
                        ),
                        path=input_path,
                        line=node.line,
                        column=node.column,
                        token=f"@tailwind{params}",
                        suggestion='@import "pywind";',
                    )
                )
            if node.children:
                _walk_directive_issues(
                    node.children,
                    input_path=input_path,
                    issues=issues,
                    reported_unsupported=reported_unsupported,
                    visited_util_ids=visited_util_ids,
                )
        elif isinstance(node, (LayerBlock, VariantDirective)):
            if node.body:
                _walk_directive_issues(
                    node.body,
                    input_path=input_path,
                    issues=issues,
                    reported_unsupported=reported_unsupported,
                    visited_util_ids=visited_util_ids,
                )
        elif isinstance(node, CSSRule):
            if node.children:
                _walk_directive_issues(
                    node.children,
                    input_path=input_path,
                    issues=issues,
                    reported_unsupported=reported_unsupported,
                    visited_util_ids=visited_util_ids,
                )
        elif isinstance(node, UtilityBlock):
            nid = id(node)
            if nid not in visited_util_ids:
                visited_util_ids.add(nid)
                if node.nodes:
                    _walk_directive_issues(
                        node.nodes,
                        input_path=input_path,
                        issues=issues,
                        reported_unsupported=reported_unsupported,
                        visited_util_ids=visited_util_ids,
                    )
        elif isinstance(node, UnsupportedDirective):
            if node.name == "config":
                msg = (
                    "Unsupported directive '@config': PyWind runs pure Python without Node.js; "
                    "use '@theme' in CSS or '[tool.pywind]' in pyproject.toml."
                )
                suggestion: str | None = "@theme"
            elif node.name == "plugin":
                msg = (
                    "Unsupported directive '@plugin': PyWind runs pure Python without Node.js; "
                    "use '@utility' or '@custom-variant' instead."
                )
                suggestion = "@utility"
            else:
                msg = f"Unsupported directive '@{node.name}'."
                suggestion = None
            reported_unsupported.add(node.name)
            issues.append(
                DoctorIssue(
                    severity="error",
                    code="unsupported-directive",
                    message=msg,
                    path=input_path,
                    line=node.line,
                    column=node.column,
                    token=f"@{node.name}",
                    suggestion=suggestion,
                )
            )


def _split_prefix(raw: str, prefix: str | None) -> tuple[str, str]:
    if prefix is None:
        return ("", raw)
    marker = f"{prefix}:"
    if raw.startswith(marker):
        return (marker, raw[len(marker) :])
    return ("", raw)


def _display_rel(path: Path, root: Path) -> str:
    if path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    return path.as_posix()


def _split_top_level_segments(text: str) -> list[str] | None:
    """Split ``text`` on top-level ``:`` outside quotes, brackets, and parentheses."""
    parts: list[str] = []
    stack: list[str] = []
    in_quote: str | None = None
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and in_quote is not None:
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "[":
            if len(stack) >= MAX_BRACKET_DEPTH:
                return None
            stack.append("]")
        elif ch == "(":
            if len(stack) >= MAX_BRACKET_DEPTH:
                return None
            stack.append(")")
        elif ch in ("]", ")"):
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
        elif ch == ":" and not stack:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    if in_quote is not None or stack:
        return None
    parts.append(text[start:])
    return parts


def _format_parts(
    prefix_str: str,
    variants: tuple[str, ...],
    *,
    negative: bool,
    body: str,
    modifier: str | None,
    important: bool,
) -> str:
    var_str = f"{':'.join(variants)}:" if variants else ""
    neg_str = "-" if negative else ""
    mod_str = f"/{modifier}" if modifier is not None else ""
    imp_str = "!" if important else ""
    return f"{prefix_str}{var_str}{neg_str}{body}{mod_str}{imp_str}"


def _rewrite_deprecated_alias_body(parsed: ParsedCandidate) -> tuple[str, str | None] | None:
    """Return ``(modern_body_with_sign, extra_note)`` for a deprecated v3 alias, or ``None``."""
    neg_str = "-" if parsed.negative else ""
    stem = parsed.stem
    static_alias = _DEPRECATED_STATIC_ALIASES.get(parsed.base)
    if static_alias is not None and parsed.modifier is None:
        return (static_alias, None)
    if not parsed.negative and stem == "flex-shrink":
        return ("shrink", None)
    if not parsed.negative and stem.startswith("flex-shrink-"):
        return (f"shrink-{stem[12:]}", None)
    if not parsed.negative and stem == "flex-grow":
        return ("grow", None)
    if not parsed.negative and stem.startswith("flex-grow-"):
        return (f"grow-{stem[10:]}", None)
    if not parsed.negative and stem.startswith("bg-gradient-to-"):
        return (f"bg-linear-to-{stem[15:]}", None)
    if not parsed.negative and stem.startswith("max-w-screen-"):
        bp = stem[13:]
        return (f"max-w-{bp}", f" (or 'max-w-(--breakpoint-{bp})')")
    if stem.startswith("start-"):
        return (f"{neg_str}inset-s-{stem[6:]}", None)
    if stem.startswith("end-"):
        return (f"{neg_str}inset-e-{stem[4:]}", None)
    return None


def _find_removed_opacity_replacement(stem: str) -> str | None:
    for op_prefix, replacement in _REMOVED_OPACITY_ROOTS:
        if stem.startswith(op_prefix) and len(stem) > len(op_prefix):
            return replacement
    return None


def _rewrite_css_var_brackets(parsed: ParsedCandidate) -> str | None:
    if (
        parsed.arbitrary_value is not None
        and parsed.arbitrary_value.startswith("--")
        and _is_valid_css_var_name(parsed.arbitrary_value)
    ):
        type_part = f"{parsed.arbitrary_type}:" if parsed.arbitrary_type is not None else ""
        return f"{parsed.root}-({type_part}{parsed.arbitrary_value})"
    return None


def _validate_optional_suggestion(
    suggestion: str | None,
    original: str,
    theme: Theme | None,
    custom_utilities: dict[str, list[UtilityBlock]] | None,
    custom_variants: dict[str, CustomVariantDirective] | None,
) -> str | None:
    if suggestion is None:
        return None
    if theme is None:
        return suggestion if suggestion != original else None
    if _is_valid_suggestion(
        suggestion,
        original,
        theme,
        custom_utilities or {},
        custom_variants or {},
    ):
        return suggestion
    return None


def _check_removed_v3(
    raw: str,
    *,
    prefix: str | None,
    loc_path: Path | None,
    loc_line: int | None,
    theme: Theme | None = None,
    custom_utilities: dict[str, list[UtilityBlock]] | None = None,
    custom_variants: dict[str, CustomVariantDirective] | None = None,
    parsed_cache: dict[str, ParsedCandidate | None] | None = None,
) -> DoctorIssue | None:
    segments = _split_top_level_segments(raw) if ":" in raw and "!" in raw else None
    if segments is not None and len(segments) > 1:
        var_segs = segments[:-1]
        util_seg = segments[-1]
        if any(seg.startswith("!") for seg in var_segs):
            clean_vars: list[str] = []
            for seg in var_segs:
                stripped = seg[1:] if seg.startswith("!") else seg
                if not stripped:
                    return DoctorIssue(
                        severity="error",
                        code="removed-v3-utility",
                        message=(
                            f"Invalid v3 important syntax '{raw}': place '!' at the end of the "
                            "utility instead of before a variant."
                        ),
                        path=loc_path,
                        line=loc_line,
                        token=raw,
                        suggestion=None,
                    )
                clean_vars.append(stripped)

            rebuilt_prefix = ""
            if prefix is not None:
                if prefix in clean_vars:
                    p_idx = clean_vars.index(prefix)
                    if p_idx == 0 or any(seg.startswith("!") for seg in var_segs[: p_idx + 1]):
                        rebuilt_prefix = f"{prefix}:"
                        clean_vars.pop(p_idx)
                    else:
                        return None
                else:
                    return None

            clean_util = util_seg.strip("!")
            if not clean_util:
                return DoctorIssue(
                    severity="error",
                    code="removed-v3-utility",
                    message=(
                        f"Invalid v3 important syntax '{raw}': place '!' at the end of the "
                        "utility instead of before a variant."
                    ),
                    path=loc_path,
                    line=loc_line,
                    token=raw,
                    suggestion=None,
                )

            rebuilt_var_str = f"{':'.join(clean_vars)}:" if clean_vars else ""
            effective_util = clean_util
            if rebuilt_prefix and prefix is not None:
                dash_prefix = f"{prefix}-"
                if effective_util.startswith(dash_prefix) and len(effective_util) > len(
                    dash_prefix
                ):
                    raw_cand = f"{rebuilt_prefix}{rebuilt_var_str}{effective_util}!"
                    raw_valid = theme is not None and validate_candidate(
                        raw_cand, theme, custom_utilities or {}, custom_variants or {}
                    )
                    if not raw_valid:
                        effective_util = effective_util[len(dash_prefix) :]

            parsed_util = parse_candidate(effective_util)
            if parsed_util is not None and not parsed_util.negative:
                op_repl = _find_removed_opacity_replacement(parsed_util.stem)
                if op_repl is not None:
                    return DoctorIssue(
                        severity="error",
                        code="removed-v3-utility",
                        message=(
                            f"Removed v3 utility '{raw}': opacity utilities were removed in v4 "
                            f"and '!' belongs at the end. Use {op_repl}."
                        ),
                        path=loc_path,
                        line=loc_line,
                        token=raw,
                        suggestion=None,
                    )
            if parsed_util is not None:
                bare_msg = _REMOVED_BARE_UTILITIES.get(parsed_util.base)
                if bare_msg is not None:
                    return DoctorIssue(
                        severity="error",
                        code="removed-v3-utility",
                        message=f"Removed v3 utility '{raw}': {bare_msg}",
                        path=loc_path,
                        line=loc_line,
                        token=raw,
                        suggestion=None,
                    )

            candidate: str | None = f"{rebuilt_prefix}{rebuilt_var_str}{effective_util}!"
            if parsed_util is not None:
                var_body = _rewrite_css_var_brackets(parsed_util)
                if var_body is not None:
                    candidate = _format_parts(
                        rebuilt_prefix,
                        tuple(clean_vars),
                        negative=parsed_util.negative,
                        body=var_body,
                        modifier=parsed_util.modifier,
                        important=True,
                    )
                else:
                    alias_info = _rewrite_deprecated_alias_body(parsed_util)
                    if alias_info is not None:
                        candidate = _format_parts(
                            rebuilt_prefix,
                            tuple(clean_vars),
                            negative=False,
                            body=alias_info[0],
                            modifier=parsed_util.modifier,
                            important=True,
                        )
                    elif not parsed_util.negative:
                        shifted = _SCALE_SHIFTED_UTILITIES.get(parsed_util.base)
                        if shifted is not None:
                            candidate = _format_parts(
                                rebuilt_prefix,
                                tuple(clean_vars),
                                negative=False,
                                body=shifted[0],
                                modifier=parsed_util.modifier,
                                important=True,
                            )

            suggestion = _validate_optional_suggestion(
                candidate,
                raw,
                theme,
                custom_utilities,
                custom_variants,
            )
            return DoctorIssue(
                severity="error",
                code="removed-v3-utility",
                message=(
                    f"Invalid v3 important syntax '{raw}': place '!' at the end of the utility "
                    "instead of before a variant."
                ),
                path=loc_path,
                line=loc_line,
                token=raw,
                suggestion=suggestion,
            )

    prefix_str, rest = _split_prefix(raw, prefix)
    if prefix is not None and not prefix_str:
        return None

    if parsed_cache is not None and rest in parsed_cache:
        parsed = parsed_cache[rest]
    else:
        parsed = parse_candidate(rest)
        if parsed_cache is not None:
            parsed_cache[rest] = parsed
    if parsed is None:
        return None

    if not parsed.negative:
        op_repl = _find_removed_opacity_replacement(parsed.stem)
        if op_repl is not None:
            return DoctorIssue(
                severity="error",
                code="removed-v3-utility",
                message=(
                    f"Removed v3 utility '{raw}': opacity utilities were removed in v4. "
                    f"Use {op_repl}."
                ),
                path=loc_path,
                line=loc_line,
                token=raw,
                suggestion=op_repl,
            )

    bare_msg = _REMOVED_BARE_UTILITIES.get(parsed.base)
    if bare_msg is not None:
        return DoctorIssue(
            severity="error",
            code="removed-v3-utility",
            message=f"Removed v3 utility '{raw}': {bare_msg}",
            path=loc_path,
            line=loc_line,
            token=raw,
        )
    return None


def _extract_raw_arbitrary_slice(parsed: ParsedCandidate) -> tuple[str, str] | None:
    """Return ``(type_prefix, raw_undecoded_value)`` from ``parsed.stem``, or ``None``."""
    marker = f"{parsed.root}-["
    if not parsed.stem.startswith(marker) or not parsed.stem.endswith("]"):
        return None
    raw_inner = parsed.stem[len(marker) : -1]
    if parsed.arbitrary_type is not None:
        type_prefix = f"{parsed.arbitrary_type}:"
        if raw_inner.startswith(type_prefix):
            return (type_prefix, raw_inner[len(type_prefix) :])
    return ("", raw_inner)


def _check_valid_v3_and_notes(
    raw: str,
    *,
    prefix: str | None,
    loc_path: Path | None,
    loc_line: int | None,
    theme: Theme | None = None,
    custom_utilities: dict[str, list[UtilityBlock]] | None = None,
    custom_variants: dict[str, CustomVariantDirective] | None = None,
) -> list[DoctorIssue]:
    prefix_str, rest = _split_prefix(raw, prefix)
    if prefix is not None and not prefix_str:
        return []

    parsed = parse_candidate(rest)
    if parsed is None:
        return []

    found: list[DoctorIssue] = []
    variants = parsed.variants
    var_str = f"{':'.join(variants)}:" if variants else ""
    mod_str = f"/{parsed.modifier}" if parsed.modifier is not None else ""
    imp_str = "!" if parsed.important else ""

    split_vars = _split_variants(rest)
    utility_raw = split_vars[1] if split_vars is not None else rest
    has_leading_bang = utility_raw.startswith("!")

    # §2 Scale-shifted / semantic-change utilities (including valid opacity modifiers).
    emitted_shift = False
    if not parsed.negative:
        shifted = _SCALE_SHIFTED_UTILITIES.get(parsed.base)
        if shifted is not None:
            repl, reason = shifted
            candidate_shift = f"{prefix_str}{var_str}{repl}{mod_str}{imp_str}"
            suggestion_shift = _validate_optional_suggestion(
                candidate_shift,
                raw,
                theme,
                custom_utilities,
                custom_variants,
            )
            if suggestion_shift is not None:
                emitted_shift = True
                shift_msg = (
                    f"Scale-shifted v3 utility and leading important modifier '{raw}': {reason} "
                    f"Use '{suggestion_shift}' for the v3 equivalent."
                    if has_leading_bang
                    else (
                        f"Scale-shifted v3 utility '{raw}': {reason} "
                        f"Use '{suggestion_shift}' for the v3 equivalent."
                    )
                )
                found.append(
                    DoctorIssue(
                        severity="warning",
                        code="scale-shifted-v3-utility",
                        message=shift_msg,
                        path=loc_path,
                        line=loc_line,
                        token=raw,
                        suggestion=suggestion_shift,
                    )
                )

    # §3 Deprecated aliases still emitted in v4 (merged with leading '!' when both apply).
    alias_info = _rewrite_deprecated_alias_body(parsed)
    if alias_info is not None:
        modern_body, extra_note = alias_info
        candidate_alias = f"{prefix_str}{var_str}{modern_body}{mod_str}{imp_str}"
        suggestion_alias = _validate_optional_suggestion(
            candidate_alias,
            raw,
            theme,
            custom_utilities,
            custom_variants,
        )
        note_str = extra_note or ""
        if has_leading_bang:
            msg = (
                f"Deprecated v3 alias and leading important modifier '{raw}': "
                f"use '{suggestion_alias}'{note_str} in v4."
                if suggestion_alias is not None
                else (
                    f"Deprecated v3 alias and leading important modifier '{raw}': "
                    f"move '!' to the end and migrate to the v4 name."
                )
            )
        else:
            msg = (
                f"Deprecated v3 alias '{raw}': use '{suggestion_alias}'{note_str} in v4."
                if suggestion_alias is not None
                else f"Deprecated v3 alias '{raw}'."
            )
        found.append(
            DoctorIssue(
                severity="warning",
                code="deprecated-v3-alias",
                message=msg,
                path=loc_path,
                line=loc_line,
                token=raw,
                suggestion=suggestion_alias,
            )
        )
    elif has_leading_bang and not emitted_shift:
        candidate_bang = f"{prefix_str}{var_str}{utility_raw[1:]}!"
        suggestion_bang = _validate_optional_suggestion(
            candidate_bang,
            raw,
            theme,
            custom_utilities,
            custom_variants,
        )
        msg = (
            f"Deprecated v3 important modifier syntax '{raw}': "
            f"use trailing '!' ('{suggestion_bang}') in v4."
            if suggestion_bang is not None
            else f"Deprecated v3 important modifier syntax '{raw}': use trailing '!' in v4."
        )
        found.append(
            DoctorIssue(
                severity="warning",
                code="deprecated-v3-alias",
                message=msg,
                path=loc_path,
                line=loc_line,
                token=raw,
                suggestion=suggestion_bang,
            )
        )

    # §4 #11 Arbitrary commas in space-separated layout roots (inspect raw undecoded slice).
    if parsed.root in _ARBITRARY_COMMA_ROOTS and parsed.arbitrary_value is not None:
        raw_slice = _extract_raw_arbitrary_slice(parsed)
        if raw_slice is not None:
            type_part, raw_val = raw_slice
            has_comma, fixed_arb = _replace_top_level_commas(raw_val)
            if has_comma:
                candidate_comma = _format_parts(
                    prefix_str,
                    variants,
                    negative=parsed.negative,
                    body=f"{parsed.root}-[{type_part}{fixed_arb}]",
                    modifier=parsed.modifier,
                    important=parsed.important,
                )
                suggestion_comma = _validate_optional_suggestion(
                    candidate_comma,
                    raw,
                    theme,
                    custom_utilities,
                    custom_variants,
                )
                if suggestion_comma is not None:
                    found.append(
                        DoctorIssue(
                            severity="warning",
                            code="arbitrary-comma-v3",
                            message=(
                                f"Arbitrary value in '{raw}' contains a top-level comma; "
                                "v4 no longer converts commas to spaces. "
                                f"Use '_' ('{suggestion_comma}')."
                            ),
                            path=loc_path,
                            line=loc_line,
                            token=raw,
                            suggestion=suggestion_comma,
                        )
                    )

    # §4 #10 transition-[...,transform] informational note.
    if _is_transition_transform(parsed):
        found.append(
            DoctorIssue(
                severity="info",
                code="transition-transform-note",
                message=(
                    f"Note for '{raw}': in v4, scale/rotate/translate emit individual CSS "
                    "properties, so 'transform' no longer transitions them "
                    "(consider 'scale', 'rotate', or 'translate')."
                ),
                path=loc_path,
                line=loc_line,
                token=raw,
            )
        )

    return found


def _replace_top_level_commas(raw_val: str) -> tuple[bool, str]:
    out: list[str] = []
    has_comma = False
    in_quote: str | None = None
    paren_depth = 0
    bracket_depth = 0
    i = 0
    n = len(raw_val)
    while i < n:
        ch = raw_val[i]
        if ch == "\\" and i + 1 < n:
            out.append(ch)
            out.append(raw_val[i + 1])
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            out.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            out.append(ch)
        elif ch == "(":
            paren_depth += 1
            out.append(ch)
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
            out.append(ch)
        elif ch == "[":
            bracket_depth += 1
            out.append(ch)
        elif ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            out.append(ch)
        elif ch == "," and paren_depth == 0 and bracket_depth == 0:
            has_comma = True
            out.append("_")
        else:
            out.append(ch)
        i += 1
    return (has_comma, "".join(out))


def _is_transition_transform(parsed: ParsedCandidate) -> bool:
    if parsed.root != "transition" or parsed.arbitrary_value is None:
        return False
    raw_val = parsed.arbitrary_value
    items: list[str] = []
    start = 0
    in_quote: str | None = None
    paren_depth = 0
    i = 0
    n = len(raw_val)
    while i < n:
        ch = raw_val[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        elif ch == "," and paren_depth == 0:
            items.append(raw_val[start:i].strip().lower())
            start = i + 1
        i += 1
    items.append(raw_val[start:].strip().lower())
    return "transform" in items


def _collect_namespace_tokens(theme: Theme, root: str) -> tuple[str, ...]:
    namespaces = _ROOT_NAMESPACES.get(root)
    if not namespaces:
        return ()
    tokens: set[str] = set()
    for ns in namespaces:
        for key in theme.namespace_vars(ns):
            if key and "--" not in key:
                tokens.add(key)
        if ns == "color":
            tokens.update(_COLOR_KEYWORDS)
    return tuple(sorted(tokens))


def _is_valid_suggestion(
    candidate: str,
    original: str,
    theme: Theme,
    custom_utilities: dict[str, list[UtilityBlock]],
    custom_variants: dict[str, CustomVariantDirective],
) -> bool:
    return candidate != original and validate_candidate(
        candidate, theme, custom_utilities, custom_variants
    )


def _get_namespace_entry(
    theme: Theme,
    root: str,
    ns_cache: dict[tuple[str, ...], tuple[tuple[str, ...], dict[int, tuple[str, ...]]]] | None,
) -> tuple[tuple[str, ...], dict[int, tuple[str, ...]]]:
    namespaces = _ROOT_NAMESPACES.get(root)
    if not namespaces:
        return ((), {})
    if ns_cache is not None and namespaces in ns_cache:
        return ns_cache[namespaces]
    tokens = _collect_namespace_tokens(theme, root)
    entry = (tokens, _bucket_by_len(tokens))
    if ns_cache is not None:
        ns_cache[namespaces] = entry
    return entry


def _modernize_prefixed_body(
    prefix_str: str,
    v_segs: tuple[str, ...],
    body_raw: str,
    *,
    force_imp: bool,
    original: str,
    theme: Theme,
    custom_utilities: dict[str, list[UtilityBlock]],
    custom_variants: dict[str, CustomVariantDirective],
) -> str | None:
    parsed_body = parse_candidate(body_raw)
    if parsed_body is not None:
        var_body = _rewrite_css_var_brackets(parsed_body)
        if var_body is not None:
            rebuilt = _format_parts(
                prefix_str,
                v_segs,
                negative=parsed_body.negative,
                body=var_body,
                modifier=parsed_body.modifier,
                important=parsed_body.important or force_imp,
            )
            if _is_valid_suggestion(rebuilt, original, theme, custom_utilities, custom_variants):
                return rebuilt
        alias_info = _rewrite_deprecated_alias_body(parsed_body)
        if alias_info is not None:
            rebuilt = _format_parts(
                prefix_str,
                v_segs,
                negative=False,
                body=alias_info[0],
                modifier=parsed_body.modifier,
                important=parsed_body.important or force_imp,
            )
            if _is_valid_suggestion(rebuilt, original, theme, custom_utilities, custom_variants):
                return rebuilt
        if not parsed_body.negative:
            shifted = _SCALE_SHIFTED_UTILITIES.get(parsed_body.base)
            if shifted is not None:
                rebuilt = _format_parts(
                    prefix_str,
                    v_segs,
                    negative=False,
                    body=shifted[0],
                    modifier=parsed_body.modifier,
                    important=parsed_body.important or force_imp,
                )
                if _is_valid_suggestion(
                    rebuilt, original, theme, custom_utilities, custom_variants
                ):
                    return rebuilt
    if (
        not force_imp
        and body_raw.startswith("!")
        and len(body_raw) > 1
        and not body_raw.endswith("!")
        and not body_raw.startswith("!!")
    ):
        relocated = _format_parts(
            prefix_str,
            v_segs,
            negative=False,
            body=body_raw[1:],
            modifier=None,
            important=True,
        )
        if _is_valid_suggestion(relocated, original, theme, custom_utilities, custom_variants):
            return relocated
    direct = _format_parts(
        prefix_str,
        v_segs,
        negative=False,
        body=body_raw,
        modifier=None,
        important=force_imp and not body_raw.endswith("!"),
    )
    if _is_valid_suggestion(direct, original, theme, custom_utilities, custom_variants):
        return direct
    return None


def _is_resolvable_complex_variant(
    v_tok: str,
    registry: VariantRegistry,
    variant_valid_memo: dict[str, bool] | None,
) -> bool:
    if variant_valid_memo is not None and v_tok in variant_valid_memo:
        return variant_valid_memo[v_tok]
    try:
        resolved = bool(registry.resolve(v_tok))
    except CompileError:
        resolved = False
    if variant_valid_memo is not None:
        variant_valid_memo[v_tok] = resolved
    return resolved


def _has_prefixed_custom_utility(
    util_body: str,
    custom_utilities: dict[str, list[UtilityBlock]],
) -> bool:
    if not custom_utilities:
        return False
    parsed = parse_candidate(util_body)
    if parsed is None or parsed.negative or parsed.is_arbitrary_property:
        return False
    if parsed.arbitrary_value is None and parsed.css_var is None:
        blocks = custom_utilities.get(parsed.stem)
        if blocks and any(b.functional or parsed.modifier is None for b in blocks):
            return True
    else:
        blocks = custom_utilities.get(parsed.root)
        return bool(blocks and any(b.functional for b in blocks))
    stem = parsed.stem
    idx = stem.rfind("-")
    while idx > 0:
        blocks = custom_utilities.get(stem[:idx])
        if blocks and any(b.functional for b in blocks):
            return True
        idx = stem.rfind("-", 0, idx)
    return False


def _try_legacy_prefix_rewrite(
    prefix_str: str,
    v_segs: tuple[str, ...],
    util_raw: str,
    dash_prefix: str,
    original: str,
    theme: Theme,
    custom_utilities: dict[str, list[UtilityBlock]],
    custom_variants: dict[str, CustomVariantDirective],
) -> str | None:
    if util_raw.startswith(f"!{dash_prefix}"):
        stripped_body = util_raw[1 + len(dash_prefix) :]
        force_imp = True
    elif util_raw.startswith(dash_prefix):
        stripped_body = util_raw[len(dash_prefix) :]
        force_imp = False
    else:
        return None
    if not stripped_body:
        return None
    return _modernize_prefixed_body(
        prefix_str,
        v_segs,
        stripped_body,
        force_imp=force_imp,
        original=original,
        theme=theme,
        custom_utilities=custom_utilities,
        custom_variants=custom_variants,
    )


def _suggest_candidate(
    raw: str,
    *,
    theme: Theme,
    registry: VariantRegistry,
    custom_utilities: dict[str, list[UtilityBlock]],
    custom_variants: dict[str, CustomVariantDirective],
    static_vocab: Sequence[str],
    functional_vocab: Sequence[str],
    variant_vocab: Sequence[str],
    static_buckets: dict[int, tuple[str, ...]] | None = None,
    functional_buckets: dict[int, tuple[str, ...]] | None = None,
    variant_buckets: dict[int, tuple[str, ...]] | None = None,
    ns_cache: dict[tuple[str, ...], tuple[tuple[str, ...], dict[int, tuple[str, ...]]]]
    | None = None,
    memo: dict[str, str | None] | None = None,
    variant_memo: dict[str, str | None] | None = None,
    variant_valid_memo: dict[str, bool] | None = None,
    fuzzy_budget: list[int] | None = None,
    parsed_cache: dict[str, ParsedCandidate | None] | None = None,
) -> str | None:
    if memo is not None and raw in memo:
        return memo[raw]

    def _finish(result: str | None) -> str | None:
        if memo is not None:
            memo[raw] = result
        return result

    prefix = theme.prefix

    # 1. Deterministic prefix fixes when @import ... prefix(...) is active.
    if prefix is not None and not raw.startswith(f"{prefix}:"):
        dash_prefix = f"{prefix}-"
        split_v = _split_variants(raw)
        if split_v is not None:
            v_segs, util_raw = split_v
            if util_raw.startswith(f"!{dash_prefix}") and len(util_raw) > 1 + len(dash_prefix):
                is_bang = True
                custom_body = util_raw[1:]
            elif util_raw.startswith(dash_prefix) and len(util_raw) > len(dash_prefix):
                is_bang = False
                custom_body = util_raw
            else:
                is_bang = False
                custom_body = ""
            if (
                custom_body
                and not custom_body.endswith("!")
                and _has_prefixed_custom_utility(custom_body, custom_utilities)
            ):
                custom_fix = _modernize_prefixed_body(
                    f"{prefix}:",
                    v_segs,
                    custom_body,
                    force_imp=is_bang,
                    original=raw,
                    theme=theme,
                    custom_utilities=custom_utilities,
                    custom_variants=custom_variants,
                )
                if custom_fix is not None:
                    return _finish(custom_fix)
            legacy_fix = _try_legacy_prefix_rewrite(
                f"{prefix}:",
                v_segs,
                util_raw,
                dash_prefix,
                raw,
                theme,
                custom_utilities,
                custom_variants,
            )
            if legacy_fix is not None:
                return _finish(legacy_fix)
        if raw.startswith(dash_prefix):
            rebuilt = f"{prefix}:{raw[len(dash_prefix) :]}"
            if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
                return _finish(rebuilt)
        if split_v is not None:
            v_segs, util_raw = split_v
            if util_raw.startswith("!") and len(util_raw) > 1:
                modern_bang = _modernize_prefixed_body(
                    f"{prefix}:",
                    v_segs,
                    util_raw[1:],
                    force_imp=True,
                    original=raw,
                    theme=theme,
                    custom_utilities=custom_utilities,
                    custom_variants=custom_variants,
                )
                if modern_bang is not None:
                    return _finish(modern_bang)
            modern_plain = _modernize_prefixed_body(
                f"{prefix}:",
                v_segs,
                util_raw,
                force_imp=False,
                original=raw,
                theme=theme,
                custom_utilities=custom_utilities,
                custom_variants=custom_variants,
            )
            if modern_plain is not None:
                return _finish(modern_plain)
        rebuilt = f"{prefix}:{raw}"
        if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
            return _finish(rebuilt)

    prefix_str, rest = _split_prefix(raw, prefix)
    if prefix is not None and prefix_str:
        dash_prefix = f"{prefix}-"
        split_v = _split_variants(rest)
        if split_v is not None:
            v_segs, util_raw = split_v
            legacy_fix = _try_legacy_prefix_rewrite(
                prefix_str,
                v_segs,
                util_raw,
                dash_prefix,
                raw,
                theme,
                custom_utilities,
                custom_variants,
            )
            if legacy_fix is not None:
                return _finish(legacy_fix)

    if parsed_cache is not None and rest in parsed_cache:
        parsed = parsed_cache[rest]
    else:
        parsed = parse_candidate(rest)
        if parsed_cache is not None:
            parsed_cache[rest] = parsed
    if parsed is None:
        return _finish(None)

    # 2. Deterministic v3 CSS variable bracket shorthand: bg-[--brand] -> bg-(--brand).
    var_body = _rewrite_css_var_brackets(parsed)
    if var_body is not None:
        rebuilt = _format_parts(
            prefix_str,
            parsed.variants,
            negative=parsed.negative,
            body=var_body,
            modifier=parsed.modifier,
            important=parsed.important,
        )
        if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
            return _finish(rebuilt)

    stem = parsed.stem
    has_fuzzy_variant = False
    has_cached_variant_fix = False
    has_unfixable_variant = False
    for v_tok in parsed.variants:
        if registry.has_variant(v_tok):
            continue
        if any(ch in v_tok for ch in ("[", "(", "/")):
            if _is_resolvable_complex_variant(v_tok, registry, variant_valid_memo):
                continue
            has_unfixable_variant = True
            break
        if variant_memo is not None and v_tok in variant_memo:
            if variant_memo[v_tok] is not None:
                has_cached_variant_fix = True
            else:
                has_unfixable_variant = True
        elif len(v_tok) <= _MAX_FUZZY_LEN and v_tok.count("-") <= _MAX_FUZZY_HYPHENS:
            has_fuzzy_variant = True
        else:
            has_unfixable_variant = True
    if has_unfixable_variant:
        return _finish(None)

    if has_cached_variant_fix and not has_fuzzy_variant and variant_memo is not None:
        cached_vars: list[str] = []
        for v_tok in parsed.variants:
            cached_v = (
                variant_memo.get(v_tok)
                if not any(ch in v_tok for ch in ("[", "(", "/"))
                and not registry.has_variant(v_tok)
                else None
            )
            cached_vars.append(cached_v if cached_v is not None else v_tok)
        cached_rebuilt = _format_parts(
            prefix_str,
            tuple(cached_vars),
            negative=parsed.negative,
            body=stem,
            modifier=parsed.modifier,
            important=parsed.important,
        )
        if _is_valid_suggestion(cached_rebuilt, raw, theme, custom_utilities, custom_variants):
            return _finish(cached_rebuilt)

    can_fuzzy_stem = (
        bool(stem) and len(stem) <= _MAX_FUZZY_LEN and stem.count("-") <= _MAX_FUZZY_HYPHENS
    )
    if not has_fuzzy_variant and not can_fuzzy_stem:
        return _finish(None)

    # Apply per-run fuzzy-match budget only for OSA-eligible tokens (exact fixes always run).
    if fuzzy_budget is not None:
        if fuzzy_budget[0] <= 0:
            return _finish(None)
        fuzzy_budget[0] -= 1

    if static_buckets is None:
        static_buckets = _bucket_by_len(static_vocab)
    if functional_buckets is None:
        functional_buckets = _bucket_by_len(functional_vocab)
    if variant_buckets is None:
        variant_buckets = _bucket_by_len(variant_vocab)

    # 3. Variant typo repair (supports combining with utility typo repair).
    fixed_variants = list(parsed.variants)
    variant_changed = False
    for idx, v_tok in enumerate(parsed.variants):
        if any(ch in v_tok for ch in ("[", "(", "/")):
            continue
        if registry.has_variant(v_tok):
            continue
        if variant_memo is not None and v_tok in variant_memo:
            best_var = variant_memo[v_tok]
        else:
            matches = _rank_fuzzy_matches(v_tok, variant_vocab, limit=1, buckets=variant_buckets)
            best_var = matches[0] if matches else None
            if variant_memo is not None:
                variant_memo[v_tok] = best_var
        if best_var is not None:
            fixed_variants[idx] = best_var
            variant_changed = True
    variants_tuple = tuple(fixed_variants)
    if variant_changed:
        rebuilt = _format_parts(
            prefix_str,
            variants_tuple,
            negative=parsed.negative,
            body=stem,
            modifier=parsed.modifier,
            important=parsed.important,
        )
        if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
            return _finish(rebuilt)

    if not can_fuzzy_stem:
        return _finish(None)

    # 4. Static / custom utility typo match.
    for cand in _rank_fuzzy_matches(stem, static_vocab, buckets=static_buckets):
        rebuilt = _format_parts(
            prefix_str,
            variants_tuple,
            negative=parsed.negative,
            body=cand,
            modifier=parsed.modifier,
            important=parsed.important,
        )
        if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
            return _finish(rebuilt)

    # 5. Functional root + cached theme namespace value typo match.
    for root in _FUNCTIONAL_ROOTS_BY_LEN:
        marker = f"{root}-"
        if stem.startswith(marker) and len(stem) > len(marker):
            val = stem[len(marker) :]
            ns_tokens, ns_buckets = _get_namespace_entry(theme, root, ns_cache)
            if ns_tokens:
                for cand_val in _rank_fuzzy_matches(val, ns_tokens, buckets=ns_buckets):
                    rebuilt = _format_parts(
                        prefix_str,
                        variants_tuple,
                        negative=parsed.negative,
                        body=f"{root}-{cand_val}",
                        modifier=parsed.modifier,
                        important=parsed.important,
                    )
                    if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
                        return _finish(rebuilt)
            break

    # 6. Functional root typo + intact value match.
    pos = stem.find("-")
    while pos != -1:
        cand_root = stem[:pos]
        cand_val = stem[pos + 1 :]
        if cand_root and cand_val:
            for matched_root in _rank_fuzzy_matches(
                cand_root, functional_vocab, buckets=functional_buckets
            ):
                rebuilt = _format_parts(
                    prefix_str,
                    variants_tuple,
                    negative=parsed.negative,
                    body=f"{matched_root}-{cand_val}",
                    modifier=parsed.modifier,
                    important=parsed.important,
                )
                if _is_valid_suggestion(rebuilt, raw, theme, custom_utilities, custom_variants):
                    return _finish(rebuilt)
        pos = stem.find("-", pos + 1)

    return _finish(None)


def _build_first_locations(
    scanned_elems: Sequence[ElementClasses],
    file_results: Sequence[tuple[Path, frozenset[str]]],
    inline_tokens: Sequence[tuple[Path | None, int | None, str]],
) -> dict[str, tuple[Path | None, int | None]]:
    first_loc: dict[str, tuple[Path | None, int | None]] = {}
    for elem in sorted(scanned_elems, key=lambda e: (e.path.as_posix(), e.line, e.source_kind)):
        for tok in elem.classes:
            if tok not in first_loc:
                first_loc[tok] = (elem.path, elem.line)
    for fpath, cands in file_results:
        for tok in sorted(cands):
            if tok not in first_loc:
                first_loc[tok] = (fpath, None)
    for src_path, src_line, tok in inline_tokens:
        if tok not in first_loc:
            first_loc[tok] = (src_path, src_line)
    return first_loc


def _build_suggestion_vocabs(
    custom_utilities: dict[str, list[UtilityBlock]],
    custom_variants: dict[str, CustomVariantDirective],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    static_set = set(_BASE_STATIC_VOCAB)
    functional_set = set(_BASE_FUNCTIONAL_VOCAB)
    for name, blocks in custom_utilities.items():
        if any(block.functional for block in blocks):
            functional_set.add(name.removesuffix("-*"))
        else:
            static_set.add(name)
    variant_set = set(_BASE_VARIANT_VOCAB) | set(custom_variants)
    return (tuple(sorted(static_set)), tuple(sorted(functional_set)), tuple(sorted(variant_set)))


def _is_already_reported_diagnostic(diag: str, reported_unsupported: set[str]) -> bool:
    return any(diag.startswith(f"Unsupported directive '@{name}'") for name in reported_unsupported)


def diagnose_project(
    config: PyWindConfig,
    *,
    cache: CandidateCache | None = None,
    strict: bool = False,
) -> DoctorReport:
    """Audit a PyWind project read-only for typos, v3 deprecations, conflicts, and drift."""
    effective_root = resolve_safe_path(config.root, ".")
    resolved_input: Path | None = (
        resolve_safe_path(effective_root, config.input) if config.input is not None else None
    )
    resolved_output: Path | None = (
        resolve_safe_path(effective_root, config.output) if config.output is not None else None
    )
    validated_cache_dir: Path | None = (
        resolve_safe_path(effective_root, config.cache_dir)
        if config.cache_dir is not None
        else None
    )
    if validated_cache_dir is not None:
        _validate_cache_dir(validated_cache_dir)
    validated_sm = _validate_sourcemap_mode(config.sourcemap)
    effective_sm, map_output_path = _resolve_map_output_path(
        validated_sm,
        resolved_output,
        effective_root,
    )
    if map_output_path is not None:
        target_map: Path | None = map_output_path
    elif validated_sm is True and resolved_output is not None:
        target_map = resolve_safe_path(
            effective_root,
            resolved_output.with_name(f"{resolved_output.name}.map"),
        )
    else:
        target_map = None

    issues: list[DoctorIssue] = []

    # Check for legacy JS configuration files at project root.
    for js_cfg in _LEGACY_JS_CONFIGS:
        js_path = effective_root / js_cfg
        if js_path.is_file() or js_path.is_symlink():
            issues.append(
                DoctorIssue(
                    severity="warning",
                    code="legacy-js-config",
                    message=(
                        f"Legacy Tailwind v3 config '{js_cfg}' is not auto-loaded in v4. "
                        "Migrate theme tokens to '@theme' in CSS or '[tool.pywind]'."
                    ),
                    path=js_path,
                    token=js_cfg,
                    suggestion="@theme",
                )
            )

    # Read input CSS.
    if resolved_input is None:
        css_text = _DEFAULT_STYLESHEET
        parse_source = "<default>"
        logical_source = "<default>"
    else:
        input_display = _display_rel(resolved_input, effective_root)
        try:
            css_text = _read_css_file_safe(resolved_input, raw_label=input_display)
        except FileNotFoundError:
            issues.append(
                DoctorIssue(
                    severity="error",
                    code="missing-input",
                    message=f"Input CSS file not found: {input_display}",
                    path=resolved_input,
                )
            )
            return _finalize_report(
                issues,
                classes_checked=0,
                stale_css=False,
                missing_css=False,
                files_checked=0,
                strict=strict,
            )
        except IsADirectoryError:
            issues.append(
                DoctorIssue(
                    severity="error",
                    code="input-error",
                    message=f"Input CSS path is a directory: {input_display}",
                    path=resolved_input,
                )
            )
            return _finalize_report(
                issues,
                classes_checked=0,
                stale_css=False,
                missing_css=False,
                files_checked=0,
                strict=strict,
            )
        except (ConfigError, OSError, UnicodeDecodeError) as exc:
            safe_msg = str(exc).replace(str(resolved_input), input_display)
            message = (
                safe_msg
                if isinstance(exc, ConfigError)
                else f"Unable to read input CSS '{input_display}': {safe_msg}"
            )
            issues.append(
                DoctorIssue(
                    severity="error",
                    code="input-error",
                    message=message,
                    path=resolved_input,
                )
            )
            return _finalize_report(
                issues,
                classes_checked=0,
                stale_css=False,
                missing_css=False,
                files_checked=0,
                strict=strict,
            )
        parse_source = str(resolved_input)
        logical_source = input_display

    # Parse CSS and inspect directives recursively.
    try:
        stylesheet: Stylesheet = _normalize_framework_imports(
            parse_css(css_text, source=parse_source)
        )
    except CSSParseError as exc:
        issues.append(
            DoctorIssue(
                severity="error",
                code="css-parse-error",
                message=str(exc),
                path=resolved_input,
                line=exc.line,
                column=exc.column,
            )
        )
        return _finalize_report(
            issues,
            classes_checked=0,
            stale_css=False,
            missing_css=False,
            files_checked=0,
            strict=strict,
        )

    reported_unsupported: set[str] = set()
    visited_util_ids: set[int] = set()
    _walk_directive_issues(
        stylesheet.nodes,
        input_path=resolved_input,
        issues=issues,
        reported_unsupported=reported_unsupported,
        visited_util_ids=visited_util_ids,
    )
    if stylesheet.utilities:
        _walk_directive_issues(
            stylesheet.utilities,
            input_path=resolved_input,
            issues=issues,
            reported_unsupported=reported_unsupported,
            visited_util_ids=visited_util_ids,
        )

    # Discover and scan template sources identically to compile_project (read-only cache).
    source_none, dir_entries = _extract_source_directives(stylesheet)
    caller_scan_root, directive_includes, directive_excludes = _resolve_directives_and_scan_root(
        dir_entries,
        input_path=resolved_input,
        explicit_root=effective_root,
    )
    use_caller_sources = bool(config.sources) and not source_none
    combined_patterns: list[str] = []
    if use_caller_sources:
        combined_patterns.extend(config.sources)
    combined_patterns.extend(directive_includes)

    active_cache = cache
    if active_cache is None and validated_cache_dir is not None:
        owned_cache = CandidateCache(validated_cache_dir, root=effective_root)
        owned_cache.load()
        active_cache = owned_cache

    scanned_cands: set[str] = set()
    scanned_elems: list[ElementClasses] = []
    file_results_list: list[tuple[Path, frozenset[str]]] = []
    files_checked = 0
    if combined_patterns:
        sr = scan_sources(
            combined_patterns,
            root=caller_scan_root,
            exclude=directive_excludes,
            cache=active_cache,
        )
        scanned_cands, scanned_elems, _f_scanned, _f_cached = _merge_scan_results(
            [(caller_scan_root, sr)]
        )
        files_checked = len(sr.file_results)
        for rel_key in sorted(sr.file_results):
            fres = sr.file_results[rel_key]
            file_results_list.append((fres.path, fres.candidates))
        issues.extend(
            DoctorIssue(
                severity="warning",
                code="dynamic-pattern",
                message=finding.reason,
                path=finding.path,
                line=finding.line,
                column=finding.column,
                token=finding.snippet,
            )
            for finding in sr.dynamic_findings
        )

    # Expand @source inline(...) / @source not inline(...) directives.
    inline_included: set[str] = set()
    inline_blocked: set[str] = set()
    inline_locs: list[tuple[Path | None, int | None, str]] = []
    for src in stylesheet.sources:
        if src.inline is None:
            continue
        try:
            expanded = expand_source_inline(
                src.inline,
                line=src.line,
                column=src.column,
                source=parse_source,
            )
        except CSSParseError as exc:
            issues.append(
                DoctorIssue(
                    severity="error",
                    code="compile-error",
                    message=str(exc),
                    path=resolved_input,
                    line=exc.line,
                    column=exc.column,
                )
            )
            return _finalize_report(
                issues,
                classes_checked=len(scanned_cands | inline_included),
                stale_css=False,
                missing_css=False,
                files_checked=files_checked,
                strict=strict,
            )
        if src.negated:
            inline_blocked.update(expanded)
        else:
            inline_included.update(expanded)
            inline_locs.extend((resolved_input, src.line, tok) for tok in expanded)

    active_candidates = (scanned_cands | inline_included) - inline_blocked
    first_loc = _build_first_locations(scanned_elems, file_results_list, inline_locs)

    # Build theme, custom utilities/variants, and resolve candidates once.
    has_fw_import = any(_is_framework_import(imp.target) for imp in stylesheet.imports)
    has_reference = bool(stylesheet.references)
    include_defaults: bool | None = True if (not has_fw_import and not has_reference) else None
    try:
        built_theme = Theme.from_stylesheet(stylesheet, include_defaults=include_defaults)
        custom_utilities: dict[str, list[UtilityBlock]] = {}
        for util_block in stylesheet.utilities:
            custom_utilities.setdefault(util_block.name, []).append(util_block)
        custom_variants: dict[str, CustomVariantDirective] = {
            directive.name: directive for directive in _iter_custom_variants(stylesheet.nodes)
        }
        variant_registry = VariantRegistry.from_stylesheet(stylesheet, built_theme)
        graph = resolve_candidates(
            active_candidates,
            stylesheet,
            built_theme,
            include_preflight=True,
        )
    except (CompileError, CSSParseError) as exc:
        issues.append(
            DoctorIssue(
                severity="error",
                code="compile-error",
                message=str(exc),
                path=resolved_input,
                line=exc.line if isinstance(exc, CSSParseError) else None,
                column=exc.column if isinstance(exc, CSSParseError) else None,
            )
        )
        return _finalize_report(
            issues,
            classes_checked=len(active_candidates),
            stale_css=False,
            missing_css=False,
            files_checked=files_checked,
            strict=strict,
        )

    issues.extend(
        DoctorIssue(
            severity="error",
            code="compile-diagnostic",
            message=diag,
            path=resolved_input,
        )
        for diag in graph.diagnostics
        if not _is_already_reported_diagnostic(diag, reported_unsupported)
    )

    if graph.emit_utilities:
        unknown_set = set(graph.unknown_candidates)
        valid_set = active_candidates - unknown_set
    else:
        unknown_set = set()
        valid_set = set()

    static_vocab, functional_vocab, variant_vocab = _build_suggestion_vocabs(
        custom_utilities, custom_variants
    )
    static_buckets = _bucket_by_len(static_vocab)
    functional_buckets = _bucket_by_len(functional_vocab)
    variant_buckets = _bucket_by_len(variant_vocab)
    ns_cache: dict[tuple[str, ...], tuple[tuple[str, ...], dict[int, tuple[str, ...]]]] = {}
    suggestion_memo: dict[str, str | None] = {}
    variant_memo: dict[str, str | None] = {}
    variant_valid_memo: dict[str, bool] = {}
    parsed_cache: dict[str, ParsedCandidate | None] = {}
    fuzzy_budget = [_MAX_FUZZY_UNKNOWN_TOKENS]

    # Classify unknown tokens (removed v3 utilities first, then typos/fixes).
    for tok in sorted(unknown_set):
        loc_path, loc_line = first_loc.get(tok, (None, None))
        removed_issue = _check_removed_v3(
            tok,
            prefix=built_theme.prefix,
            loc_path=loc_path,
            loc_line=loc_line,
            theme=built_theme,
            custom_utilities=custom_utilities,
            custom_variants=custom_variants,
            parsed_cache=parsed_cache,
        )
        if removed_issue is not None:
            issues.append(removed_issue)
            continue
        suggestion = _suggest_candidate(
            tok,
            theme=built_theme,
            registry=variant_registry,
            custom_utilities=custom_utilities,
            custom_variants=custom_variants,
            static_vocab=static_vocab,
            functional_vocab=functional_vocab,
            variant_vocab=variant_vocab,
            static_buckets=static_buckets,
            functional_buckets=functional_buckets,
            variant_buckets=variant_buckets,
            ns_cache=ns_cache,
            memo=suggestion_memo,
            variant_memo=variant_memo,
            variant_valid_memo=variant_valid_memo,
            fuzzy_budget=fuzzy_budget,
            parsed_cache=parsed_cache,
        )
        msg = f"Unknown class '{tok}'"
        msg = f"{msg} — did you mean '{suggestion}'?" if suggestion is not None else f"{msg}."
        issues.append(
            DoctorIssue(
                severity="error",
                code="unknown-class",
                message=msg,
                path=loc_path,
                line=loc_line,
                token=tok,
                suggestion=suggestion,
            )
        )

    # Classify valid tokens (scale shifts, deprecated aliases, comma syntax, transform notes).
    seen_valid_keys: set[tuple[str, str | None, str | None]] = set()
    for tok in sorted(valid_set):
        loc_path, loc_line = first_loc.get(tok, (None, None))
        for issue in _check_valid_v3_and_notes(
            tok,
            prefix=built_theme.prefix,
            loc_path=loc_path,
            loc_line=loc_line,
            theme=built_theme,
            custom_utilities=custom_utilities,
            custom_variants=custom_variants,
        ):
            dedup_key = (issue.code, issue.token, issue.suggestion)
            if dedup_key not in seen_valid_keys:
                seen_valid_keys.add(dedup_key)
                issues.append(issue)

    # Same-element conflict detection strictly over valid tokens.
    seen_conflicts: set[tuple[Path, int, str, str, str]] = set()
    for elem in sorted(scanned_elems, key=lambda e: (e.path.as_posix(), e.line, e.source_kind)):
        valid_tokens = [tok for tok in elem.classes if tok in valid_set]
        if len(valid_tokens) < 2:
            continue
        for conflict in find_conflicts(valid_tokens, prefix=built_theme.prefix):
            ckey = (
                elem.path,
                elem.line,
                conflict.overridden,
                conflict.overriding,
                conflict.modifier_id,
            )
            if ckey in seen_conflicts:
                continue
            seen_conflicts.add(ckey)
            issues.append(
                DoctorIssue(
                    severity="warning",
                    code="class-conflict",
                    message=(
                        f"Conflicting classes on the same element: '{conflict.overridden}' "
                        f"is overridden by '{conflict.overriding}' "
                        f"(group '{conflict.overridden_group}')."
                    ),
                    path=elem.path,
                    line=elem.line,
                    token=conflict.overridden,
                    suggestion=conflict.overriding,
                )
            )

    # Stale / missing CSS output check (read-only).
    stale_css = False
    missing_css = False
    if resolved_output is not None:
        try:
            css_out, smap = emit_css(
                graph,
                minify=config.minify,
                sourcemap=effective_sm,
                output_path=resolved_output,
                sources_content={logical_source: css_text},
            )
        except CompileError as exc:
            issues.append(
                DoctorIssue(
                    severity="error",
                    code="compile-error",
                    message=str(exc),
                    path=resolved_input,
                )
            )
        else:
            out_display = _display_rel(resolved_output, effective_root)
            try:
                existing_bytes = _read_bytes_safe(resolved_output, label="Output CSS")
            except FileNotFoundError:
                missing_css = True
                issues.append(
                    DoctorIssue(
                        severity="warning",
                        code="missing-css",
                        message=(
                            f"Output CSS is missing: {out_display}. "
                            "Run 'pywind build' to generate it."
                        ),
                        path=resolved_output,
                    )
                )
            except IsADirectoryError:
                issues.append(
                    DoctorIssue(
                        severity="error",
                        code="output-error",
                        message=f"Output CSS path is a directory: {out_display}",
                        path=resolved_output,
                    )
                )
            except ConfigError as exc:
                issues.append(
                    DoctorIssue(
                        severity="error",
                        code="output-error",
                        message=str(exc).replace(str(resolved_output), out_display),
                        path=resolved_output,
                    )
                )
            except OSError as exc:
                safe_msg = str(exc).replace(str(resolved_output), out_display)
                issues.append(
                    DoctorIssue(
                        severity="error",
                        code="output-error",
                        message=f"Unable to read output CSS '{out_display}': {safe_msg}",
                        path=resolved_output,
                    )
                )
            else:
                if css_out.encode("utf-8") != existing_bytes:
                    stale_css = True
                    issues.append(
                        DoctorIssue(
                            severity="warning",
                            code="stale-css",
                            message=(
                                f"Output CSS is stale: {out_display}. "
                                "Run 'pywind build' to regenerate it."
                            ),
                            path=resolved_output,
                        )
                    )

            if (
                smap is not None
                and target_map is not None
                and (effective_sm is True or isinstance(effective_sm, Path))
            ):
                map_display = _display_rel(target_map, effective_root)
                try:
                    existing_map_bytes = _read_bytes_safe(target_map, label="Source map output")
                except FileNotFoundError:
                    missing_css = True
                    issues.append(
                        DoctorIssue(
                            severity="warning",
                            code="missing-sourcemap",
                            message=(
                                f"Source map is missing: {map_display}. "
                                "Run 'pywind build' to generate it."
                            ),
                            path=target_map,
                        )
                    )
                except IsADirectoryError:
                    issues.append(
                        DoctorIssue(
                            severity="error",
                            code="output-error",
                            message=f"Source map output path is a directory: {map_display}",
                            path=target_map,
                        )
                    )
                except ConfigError as exc:
                    issues.append(
                        DoctorIssue(
                            severity="error",
                            code="output-error",
                            message=str(exc).replace(str(target_map), map_display),
                            path=target_map,
                        )
                    )
                except OSError as exc:
                    safe_msg = str(exc).replace(str(target_map), map_display)
                    issues.append(
                        DoctorIssue(
                            severity="error",
                            code="output-error",
                            message=f"Unable to read source map '{map_display}': {safe_msg}",
                            path=target_map,
                        )
                    )
                else:
                    if smap.encode("utf-8") != existing_map_bytes:
                        stale_css = True
                        issues.append(
                            DoctorIssue(
                                severity="warning",
                                code="stale-sourcemap",
                                message=(
                                    f"Source map is stale: {map_display}. "
                                    "Run 'pywind build' to regenerate it."
                                ),
                                path=target_map,
                            )
                        )

    return _finalize_report(
        issues,
        classes_checked=len(active_candidates),
        stale_css=stale_css,
        missing_css=missing_css,
        files_checked=files_checked,
        strict=strict,
    )


def _format_location(issue: DoctorIssue, *, root: Path | None) -> str:
    if issue.path is None:
        return "<project>"
    if root is not None and issue.path.is_relative_to(root):
        base = issue.path.relative_to(root).as_posix()
    else:
        base = issue.path.as_posix()
    if issue.line is not None and issue.column is not None:
        return f"{base}:{issue.line}:{issue.column}"
    if issue.line is not None:
        return f"{base}:{issue.line}"
    return base


def format_report(
    report: DoctorReport,
    *,
    root: Path | None = None,
) -> str:
    """Format a :class:`DoctorReport` as deterministic human-readable text."""
    if not report.issues:
        headline = (
            f"All {report.classes_checked} template classes valid."
            if report.classes_checked > 0
            else "0 template classes found (clean)."
        )
        return f"{headline}\nZero dynamic f-string gaps or stale CSS output detected."

    lines: list[str] = []
    for issue in report.issues:
        loc = _format_location(issue, root=root)
        line = f"{issue.severity.upper()} [{issue.code}] {loc}: {issue.message}"
        if issue.suggestion and issue.suggestion not in issue.message:
            line = f"{line} (try: {issue.suggestion})"
        lines.append(line)
    lines.append(
        f"Found {report.error_count} error(s), {report.warning_count} warning(s), "
        f"{report.info_count} info(s) across {report.classes_checked} class(es)."
    )
    return "\n".join(lines)


__all__ = [
    "DoctorIssue",
    "DoctorReport",
    "Severity",
    "diagnose_project",
    "format_report",
]
