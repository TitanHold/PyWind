"""Theme token store, `@theme` semantics, and build-time CSS function evaluator."""

from __future__ import annotations

import re
import textwrap
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import Literal

from pywind.css_parser import (
    ImportDirective,
    KeyframesBlock,
    ReferenceDirective,
    Stylesheet,
    ThemeBlock,
    _ascii_lower,
    _decode_css_escapes,
    _find_forbidden_ident_char,
    _has_trailing_odd_backslash,
    _is_hex_digit,
    _is_ident_char,
    _is_ident_start_char,
    _is_non_printable_url_char,
    _preprocess_css,
    _tokenize,
    _validate_keyframes_tokens,
    _validate_value_tokens,
)
from pywind.errors import CompileError, ConfigError, CSSParseError
from pywind.tokens import DEFAULT_KEYFRAMES, DEFAULT_THEME_VARS, DEPRECATED_THEME_VARS

_VALID_THEME_FLAGS: frozenset[str] = frozenset({"default", "inline", "static", "reference"})
_MAX_RESOLUTION_DEPTH = 32
_MAX_EXPANDED_CHARS = 65_536
_MAX_EXPANSION_STEPS = 4_096

_OVERRIDE_KEY_RE = re.compile(r"^--(?:\*|[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?(?:-\*)?)$")
_PREFIX_RE = re.compile(r"^[A-Za-z](?:[A-Za-z0-9_-]*[A-Za-z0-9])?$")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$", re.ASCII)
_SPACING_NUMBER_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d{1,3})?$", re.ASCII)
_PERCENT_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)%$", re.ASCII)
_DIMENSION_RE = re.compile(r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+))([A-Za-z%]*)$", re.ASCII)
_BARE_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_THEME_REF_ARG_RE = re.compile(
    r"^--([A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?)"
    r"(?:-\*(?:-[A-Za-z0-9](?:[A-Za-z0-9_-]*[A-Za-z0-9])?)?)?$"
)
_IDENT_CHAR_RE = re.compile(r"[A-Za-z0-9_-]")
_VAR_NAME_RE = re.compile(r"^--[A-Za-z0-9_-]+$")
_BUILD_TIME_FN_MARKERS: tuple[str, ...] = ("--spacing(", "--alpha(", "--theme(", "theme(")
_NEEDS_CSS_TOKENIZE_RE = re.compile(r'[\\/"\';{}()\[\]\r\n\f\x00<>]')
_MAX_OPACITY_LITERAL_LEN = 64

# Sub-namespace collision guards so prefix resets do not wipe sibling namespaces.
_NAMESPACE_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "font": ("font-weight",),
    "text": ("text-shadow",),
    "inset": ("inset-shadow", "inset-ring"),
}

_FULL_IMPORTS: frozenset[str] = frozenset(
    {"pywind", "pywind/index", "tailwindcss", "tailwindcss/index"}
)
_THEME_IMPORTS: frozenset[str] = frozenset({"pywind/theme", "tailwindcss/theme"})
_UTILITIES_IMPORTS: frozenset[str] = frozenset({"pywind/utilities", "tailwindcss/utilities"})
_PREFLIGHT_IMPORTS: frozenset[str] = frozenset({"pywind/preflight", "tailwindcss/preflight"})
_ALL_KNOWN_IMPORTS: frozenset[str] = (
    _FULL_IMPORTS | _THEME_IMPORTS | _UTILITIES_IMPORTS | _PREFLIGHT_IMPORTS
)
_DEFAULT_PROVIDING_IMPORTS: frozenset[str] = _FULL_IMPORTS | _THEME_IMPORTS

_LEGACY_V3_NAMESPACE_MAP: dict[str, str] = {
    "colors": "color",
    "fontFamily": "font",
    "fontSize": "text",
    "fontWeight": "font-weight",
    "letterSpacing": "tracking",
    "lineHeight": "leading",
    "screens": "breakpoint",
    "maxWidth": "container",
    "borderRadius": "radius",
    "boxShadow": "shadow",
    "insetShadow": "inset-shadow",
    "dropShadow": "drop-shadow",
    "textShadow": "text-shadow",
    "blur": "blur",
    "backdropBlur": "blur",
    "perspective": "perspective",
    "transitionTimingFunction": "ease",
    "animation": "animate",
    "aspectRatio": "aspect",
    "container": "container",
}

_LEGACY_COLOR_KEYWORDS: dict[str, str] = {
    "transparent": "transparent",
    "current": "currentcolor",
    "currentColor": "currentcolor",
    "currentcolor": "currentcolor",
    "inherit": "inherit",
}

_LEGACY_SPECIAL_VALUES: dict[tuple[str, str], str] = {
    ("lineHeight", "none"): "1",
    ("borderRadius", "none"): "0px",
    ("borderRadius", "full"): "calc(infinity * 1px)",
    ("spacing", "px"): "1px",
    ("spacing", "0"): "0px",
    ("boxShadow", "none"): "0 0 #0000",
    ("transitionDuration", "DEFAULT"): "150ms",
    ("transitionTimingFunction", "DEFAULT"): "cubic-bezier(0.4, 0, 0.2, 1)",
}


@dataclass(frozen=True, slots=True)
class AlphaColor:
    """Progressive-enhancement ``color-mix()`` output for opacity modifiers."""

    fallback: str
    modern: str
    supports_query: str = "(color: color-mix(in lab, red, red))"


@dataclass(frozen=True, slots=True)
class ValueArg:
    """Single parsed argument inside ``--value(...)`` or ``--modifier(...)``."""

    kind: Literal["theme", "arbitrary", "bare", "literal", "default"]
    value: str
    namespace: str | None = None


@dataclass(frozen=True, slots=True)
class FunctionalCall:
    """Structured ``--value(...)``, ``--modifier(...)``, or ``--default(...)`` call."""

    name: Literal["--value", "--modifier", "--default"]
    args: tuple[ValueArg, ...]


@dataclass(slots=True)
class _EvalBudget:
    steps: int = 0
    max_steps: int = _MAX_EXPANSION_STEPS
    max_chars: int = _MAX_EXPANDED_CHARS
    memo: dict[str, str] | None = None

    def step(self) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise CompileError(f"Theme expansion exceeded maximum step budget ({self.max_steps}).")

    def check_size(self, length: int) -> None:
        if length > self.max_chars:
            raise CompileError(
                f"Theme expansion exceeded maximum output length ({self.max_chars} chars)."
            )


def _is_emittable_flags(flags: frozenset[str]) -> bool:
    return "reference" not in flags and ("static" in flags or "inline" not in flags)


# ---------------------------------------------------------------------------
# Balanced CSS Scanner & Formatting Helpers
# ---------------------------------------------------------------------------


def _skip_escape(text: str, start: int) -> int:
    """Advance past an unquoted CSS backslash escape (outside strings)."""
    n = len(text)
    if start + 1 >= n:
        return n
    if text[start + 1] in {"\r", "\n", "\f"}:
        # Per CSS Syntax L3 §4.3.8, backslash + newline is not a valid escape outside strings.
        return start + 1
    return start + 2


def _skip_string(text: str, start: int) -> int:
    quote = text[start]
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            if i + 1 >= n:
                raise CompileError(f"Unterminated string literal in CSS expression: {text!r}")
            # Handle CRLF line continuation as a single unit (3 chars).
            if text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n":
                i += 3
            else:
                i += 2
            continue
        if ch in {"\r", "\n", "\f"}:
            raise CompileError(f"Unescaped newline in string literal in CSS expression: {text!r}")
        if ch == quote:
            return i + 1
        i += 1
    raise CompileError(f"Unterminated string literal in CSS expression: {text!r}")


def _skip_comment(text: str, start: int) -> int:
    close = text.find("*/", start + 2)
    if close == -1:
        raise CompileError(f"Unterminated CSS comment in expression: {text!r}")
    return close + 2


def _is_valid_raw_escape(text: str, pos: int) -> bool:
    return pos + 1 < len(text) and text[pos] == "\\" and text[pos + 1] not in {"\r", "\n", "\f"}


def _consume_raw_escape(text: str, pos: int) -> int:
    """Consume a valid CSS escape in raw (possibly unpreprocessed) text."""
    n = len(text)
    j = pos + 1
    if j < n and _is_hex_digit(text[j]):
        hex_end = min(j + 6, n)
        while j < hex_end and _is_hex_digit(text[j]):
            j += 1
        if j < n:
            if text[j] == "\r" and j + 1 < n and text[j + 1] == "\n":
                j += 2
            elif text[j] in " \t\r\n\f":
                j += 1
        return j
    return min(j + 1, n)


def _starts_ident_raw(text: str, pos: int) -> bool:
    n = len(text)
    if pos >= n:
        return False
    ch = text[pos]
    if ch == "-":
        if pos + 1 >= n:
            return False
        nxt = text[pos + 1]
        return _is_ident_start_char(nxt) or nxt == "-" or _is_valid_raw_escape(text, pos + 1)
    return _is_ident_start_char(ch) or _is_valid_raw_escape(text, pos)


def _consume_ident_raw(text: str, pos: int) -> int:
    n = len(text)
    j = pos
    while j < n:
        ch = text[j]
        if _is_ident_char(ch):
            j += 1
        elif _is_valid_raw_escape(text, j):
            j = _consume_raw_escape(text, j)
        else:
            break
    return j


def _try_skip_unquoted_url(text: str, ident_start: int, ident_end: int) -> int | None:
    """If ``text[ident_start:ident_end]`` + ``(`` starts an unquoted ``<url-token>``, return end."""
    n = len(text)
    if ident_end >= n or text[ident_end] != "(":
        return None
    raw_name = text[ident_start:ident_end]
    if "\\" not in raw_name:
        if len(raw_name) != 3 or not raw_name.isascii() or _ascii_lower(raw_name) != "url":
            return None
    else:
        if "\r" in raw_name or "\f" in raw_name:
            raw_name = raw_name.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
        decoded = _decode_css_escapes(raw_name)
        if len(decoded) != 3 or _ascii_lower(decoded) != "url":
            return None
    k = ident_end + 1
    while k < n and text[k] in " \t\r\n\f":
        k += 1
    if k < n and text[k] in {'"', "'"}:
        return None  # Quoted url("...") is a <function-token>; scan normally.
    j = k
    in_trailing_ws = False
    while j < n:
        ch = text[j]
        if ch == ")":
            return j + 1
        if ch in " \t\r\n\f":
            in_trailing_ws = True
            j += 1
            continue
        if in_trailing_ws:
            raise CompileError(f"Invalid whitespace in unquoted url(): {text!r}")
        if ch in {'"', "'", "("} or _is_non_printable_url_char(ch):
            raise CompileError(f"Invalid character in unquoted url(): {text!r}")
        if ch == "\\":
            if not _is_valid_raw_escape(text, j):
                raise CompileError(f"Invalid escape in url(): {text!r}")
            j = _consume_raw_escape(text, j)
            continue
        j += 1
    raise CompileError(f"Unclosed url() token in CSS expression: {text!r}")


def _skip_ident_or_url(text: str, start: int) -> int:
    ident_end = _consume_ident_raw(text, start)
    url_end = _try_skip_unquoted_url(text, start, ident_end)
    return url_end if url_end is not None else ident_end


def _find_matching_paren(text: str, open_idx: int) -> int:
    n = len(text)
    depth = 1
    i = open_idx + 1
    while i < n:
        ch = text[i]
        if _is_ident_boundary(text, i) and _starts_ident_raw(text, i):
            i = _skip_ident_or_url(text, i)
            continue
        if ch == "\\":
            i = _skip_escape(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i = _skip_comment(text, i)
            continue
        if ch in {'"', "'"}:
            i = _skip_string(text, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise CompileError(f"Unbalanced parentheses in CSS expression: {text!r}")


def _split_first_top_level(text: str, sep: str) -> tuple[str, str | None]:
    n = len(text)
    depth = 0
    i = 0
    while i < n:
        ch = text[i]
        if _is_ident_boundary(text, i) and _starts_ident_raw(text, i):
            i = _skip_ident_or_url(text, i)
            continue
        if ch == "\\":
            i = _skip_escape(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i = _skip_comment(text, i)
            continue
        if ch in {'"', "'"}:
            i = _skip_string(text, i)
            continue
        if ch in {"(", "[", "{"}:
            depth += 1
        elif ch in {")", "]", "}"} and depth > 0:
            depth -= 1
        elif ch == sep and depth == 0:
            return text[:i], text[i + 1 :]
        i += 1
    return text, None


def _split_top_level(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    start = 0
    n = len(text)
    depth = 0
    i = 0
    while i < n:
        ch = text[i]
        if _is_ident_boundary(text, i) and _starts_ident_raw(text, i):
            i = _skip_ident_or_url(text, i)
            continue
        if ch == "\\":
            i = _skip_escape(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i = _skip_comment(text, i)
            continue
        if ch in {'"', "'"}:
            i = _skip_string(text, i)
            continue
        if ch in {"(", "[", "{"}:
            depth += 1
        elif ch in {")", "]", "}"} and depth > 0:
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _is_ident_boundary(text: str, start: int) -> bool:
    return start == 0 or _IDENT_CHAR_RE.match(text[start - 1]) is None


def _unquote_css_string(raw: str) -> str:
    if len(raw) < 2 or raw[0] not in {'"', "'"} or raw[-1] != raw[0]:
        raise CompileError(f"Expected quoted CSS string, got {raw!r}.")
    inner = raw[1:-1]
    if "\\" not in inner:
        return inner
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            out.append(inner[i + 1])
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _format_decimal(value: Decimal) -> str:
    normalized = format(value.normalize(), "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return "0" if normalized in {"", "-0"} else normalized


def _validate_css_value_safety(
    value: str,
    *,
    label: str,
    exc_cls: type[ConfigError | CompileError],
    forbid_backslash: bool = False,
    allow_ws_newline: bool = False,
) -> None:
    """Reject CSS/HTML injection payloads using CSS Syntax Level 3 tokenization."""
    if "\x00" in value:
        raise exc_cls(f"{label} contains a null byte.")
    # Reject `<` and `>` everywhere because HTML `<style>` tokenizers ignore CSS quotes/comments.
    if "<" in value or ">" in value:
        raise exc_cls(f"Forbidden '<' or '>' character in {label}.")
    if forbid_backslash and "\\" in value:
        raise exc_cls(f"Forbidden backslash in {label}.")
    if _has_trailing_odd_backslash(value):
        raise exc_cls(f"Trailing unescaped backslash in {label}.")
    if _NEEDS_CSS_TOKENIZE_RE.search(value) is None:
        return
    preprocessed = _preprocess_css(value)
    try:
        tokens = _tokenize(preprocessed, source=None)
        _validate_value_tokens(tokens, label=label, allow_ws_newline=allow_ws_newline, source=None)
    except CSSParseError as exc:
        raise exc_cls(str(exc)) from exc


def _strip_css_comments(text: str) -> str:
    """Replace CSS comments outside strings with a single space."""
    if "/*" not in text:
        return text
    out: list[str] = []
    n = len(text)
    i = 0
    chunk_start = 0
    while i < n:
        ch = text[i]
        if _is_ident_boundary(text, i) and _starts_ident_raw(text, i):
            i = _skip_ident_or_url(text, i)
            continue
        if ch == "\\":
            i = _skip_escape(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            out.append(text[chunk_start:i])
            out.append(" ")
            i = _skip_comment(text, i)
            chunk_start = i
            continue
        if ch in {'"', "'"}:
            i = _skip_string(text, i)
            continue
        i += 1
    out.append(text[chunk_start:])
    return "".join(out)


def format_opacity(raw: str) -> str:
    """Normalize a Tailwind opacity modifier or ``--alpha()`` value to CSS."""
    s = raw.strip(" \t")
    if not s:
        raise CompileError("Opacity value must not be empty.")
    _validate_css_value_safety(s, label="opacity value", exc_cls=CompileError)
    if _PERCENT_RE.fullmatch(s):
        if len(s) > _MAX_OPACITY_LITERAL_LEN:
            raise CompileError(
                f"Opacity value exceeds maximum length ({_MAX_OPACITY_LITERAL_LEN} chars)."
            )
        dec = Decimal(s[:-1])
        if Decimal(0) <= dec <= Decimal(100):
            return f"{_format_decimal(dec)}%"
        raise CompileError(f"Opacity percentage must be between 0% and 100%, got {raw!r}.")
    if _NUMBER_RE.fullmatch(s):
        if len(s) > _MAX_OPACITY_LITERAL_LEN:
            raise CompileError(
                f"Opacity value exceeds maximum length ({_MAX_OPACITY_LITERAL_LEN} chars)."
            )
        dec = Decimal(s)
        if Decimal(0) <= dec <= Decimal(1):
            return f"{_format_decimal(dec * Decimal(100))}%"
        raise CompileError(f"Opacity decimal must be between 0 and 1, got {raw!r}.")
    if len(s) >= 4 and _ascii_lower(s[:4]) == "var(" and _find_matching_paren(s, 3) == len(s) - 1:
        inner = s[4:-1]
        head, fallback = _split_first_top_level(inner, ",")
        var_name = _strip_css_comments(head).strip() if "/*" in head else head.strip()
        if not _VAR_NAME_RE.fullmatch(var_name):
            raise CompileError(f"Invalid var() opacity value: {raw!r}.")
        if fallback is not None:
            fb = _strip_css_comments(fallback).strip() if "/*" in fallback else fallback.strip()
            if not fb:
                raise CompileError(f"Empty fallback in var() opacity value: {raw!r}.")
            _validate_css_value_safety(
                fallback.strip(), label="opacity fallback", exc_cls=CompileError
            )
        return s
    if len(s) >= 5 and _ascii_lower(s[:5]) == "calc(":
        _validate_css_value_safety(
            s, label="calc() opacity", exc_cls=CompileError, forbid_backslash=True
        )
        if _find_matching_paren(s, 4) == len(s) - 1:
            inner = s[5:-1].strip()
            inner_no_comments = _strip_css_comments(inner).strip() if "/*" in inner else inner
            if not inner_no_comments:
                raise CompileError(f"Empty calc() opacity value: {raw!r}.")
            return s
    raise CompileError(f"Invalid opacity value: {raw!r}.")


def extract_css_var_refs(value: str) -> tuple[str, ...]:
    """Return deduplicated ``--*`` variable names referenced via ``var(...)`` in order."""
    if "var(" not in _ascii_lower(value):
        return ()
    refs: list[str] = []
    seen: set[str] = set()
    # Single-pass iterative paren stack: O(n) with zero recursion on deeply nested var().
    # States: "var_head" (before first ',' or ')'), "var_invalid" (saw '(' in head),
    #         "var_body" (after first ','), "other" (non-var parens).
    paren_stack: list[tuple[str, int]] = []
    n = len(value)
    i = 0
    while i < n:
        ch = value[i]
        if _is_ident_boundary(value, i) and _starts_ident_raw(value, i):
            ident_end = _consume_ident_raw(value, i)
            if (
                ch in {"v", "V"}
                and ident_end - i == 3
                and ident_end < n
                and value[ident_end] == "("
                and _ascii_lower(value[i:ident_end]) == "var"
            ):
                if paren_stack and paren_stack[-1][0] == "var_head":
                    paren_stack[-1] = ("var_invalid", -1)
                paren_stack.append(("var_head", ident_end + 1))
                i = ident_end + 1
                continue
            url_end = _try_skip_unquoted_url(value, i, ident_end)
            if url_end is not None:
                if paren_stack and paren_stack[-1][0] == "var_head":
                    paren_stack[-1] = ("var_invalid", -1)
                i = url_end
                continue
            i = ident_end
            continue
        if ch == "\\":
            i = _skip_escape(value, i)
            continue
        if ch == "/" and i + 1 < n and value[i + 1] == "*":
            i = _skip_comment(value, i)
            continue
        if ch in {'"', "'"}:
            i = _skip_string(value, i)
            continue
        if ch == "(":
            if paren_stack and paren_stack[-1][0] == "var_head":
                paren_stack[-1] = ("var_invalid", -1)
            paren_stack.append(("other", -1))
            i += 1
            continue
        if ch == "," and paren_stack and paren_stack[-1][0] in {"var_head", "var_invalid"}:
            state, head_start = paren_stack.pop()
            if state == "var_head":
                raw_head = value[head_start:i]
                var_name = (
                    _strip_css_comments(raw_head).strip() if "/*" in raw_head else raw_head.strip()
                )
                if _VAR_NAME_RE.fullmatch(var_name) and var_name not in seen:
                    seen.add(var_name)
                    refs.append(var_name)
            paren_stack.append(("var_body", -1))
            i += 1
            continue
        if ch == ")" and paren_stack:
            state, head_start = paren_stack.pop()
            if state == "var_head":
                raw_head = value[head_start:i]
                var_name = (
                    _strip_css_comments(raw_head).strip() if "/*" in raw_head else raw_head.strip()
                )
                if _VAR_NAME_RE.fullmatch(var_name) and var_name not in seen:
                    seen.add(var_name)
                    refs.append(var_name)
            i += 1
            continue
        i += 1
    if paren_stack:
        raise CompileError(f"Unbalanced parentheses in CSS expression: {value!r}")
    return tuple(refs)


def _validate_override_entry(key: object, value: object) -> tuple[str, str]:
    if not isinstance(key, str):
        raise ConfigError("Theme override keys must be strings.")
    if not isinstance(value, str):
        raise ConfigError(f"Theme override value for {key!r} must be a string.")
    if "\x00" in key:
        raise ConfigError(f"Theme override entry {key!r} contains a null byte.")
    norm_key = key.strip()
    if not _OVERRIDE_KEY_RE.fullmatch(norm_key):
        raise ConfigError(f"Invalid theme override key: {key!r}.")
    norm_val = value.strip()
    if not norm_val:
        raise ConfigError(f"Theme override value for {norm_key!r} must not be empty.")
    if norm_key.endswith("*") and norm_val.lower() != "initial":
        raise ConfigError(
            f"Wildcard theme override key {norm_key!r} can only be set to 'initial', "
            f"got {norm_val!r}."
        )
    _validate_css_value_safety(
        norm_val,
        label=f"theme override value for {norm_key!r}",
        exc_cls=ConfigError,
    )
    return norm_key, norm_val


def _normalize_namespace(namespace: str) -> str:
    ns = namespace.strip().removeprefix("--")
    if ns == "*":
        return "*"
    return ns.removesuffix("-*").removesuffix("*").removesuffix("-")


def _matches_namespace_reset(var_name: str, ns: str) -> bool:
    if var_name == f"--{ns}":
        return True
    prefix = f"--{ns}-"
    if not var_name.startswith(prefix):
        return False
    for excluded in _NAMESPACE_EXCLUSIONS.get(ns, ()):
        if var_name == f"--{excluded}" or var_name.startswith(f"--{excluded}-"):
            return False
    return True


def _validate_keyframes_block(kf: KeyframesBlock) -> None:
    if not kf.name:
        raise CompileError("Empty @keyframes name.")
    bad_name = _find_forbidden_ident_char(kf.name)
    if bad_name is not None:
        raise CompileError(f"Forbidden character {bad_name!r} in @keyframes name {kf.name!r}.")
    raw = kf.raw_body
    if raw:
        if "\x00" in raw:
            raise CompileError(f"@keyframes {kf.name!r} body contains a null byte.")
        if "<" in raw or ">" in raw:
            raise CompileError(f"Forbidden '<' or '>' character in @keyframes {kf.name!r}.")
        try:
            body_tokens = _tokenize(_preprocess_css(raw), source=None)
            _validate_keyframes_tokens(body_tokens, label=f"@keyframes {kf.name!r}", source=None)
        except CSSParseError as exc:
            raise CompileError(str(exc)) from exc
    for rule in kf.rules:
        if "\x00" in rule.selector or "<" in rule.selector or ">" in rule.selector:
            raise CompileError(f"Invalid selector {rule.selector!r} in @keyframes {kf.name!r}.")
        for prop, val in rule.declarations:
            if "\x00" in prop or "<" in prop or ">" in prop:
                raise CompileError(f"Invalid property {prop!r} in @keyframes {kf.name!r}.")
            _validate_css_value_safety(
                val,
                label=f"@keyframes {kf.name!r} property {prop!r}",
                exc_cls=CompileError,
                allow_ws_newline=True,
            )


def _format_keyframes_block(kf: KeyframesBlock, *, _validated: bool = False) -> str:
    if not _validated:
        _validate_keyframes_block(kf)
    raw = kf.raw_body.strip("\n")
    if not raw.strip():
        return f"@keyframes {kf.name} {{}}"
    dedented = textwrap.dedent(raw).rstrip()
    indented = "\n".join(f"  {line}" if line else "" for line in dedented.splitlines())
    return f"@keyframes {kf.name} {{\n{indented}\n}}"


def _split_legacy_path(path: str) -> tuple[str, ...]:
    """Split a legacy ``theme()`` dot/bracket path into segments."""
    segments: list[str] = []
    buf: list[str] = []
    n = len(path)
    i = 0
    while i < n:
        ch = path[i]
        if ch == ".":
            if buf:
                segments.append("".join(buf))
                buf.clear()
            i += 1
            continue
        if ch == "[":
            if buf:
                segments.append("".join(buf))
                buf.clear()
            j = i + 1
            close = -1
            while j < n:
                bc = path[j]
                if bc in {'"', "'"}:
                    j = _skip_string(path, j)
                    continue
                if bc == "]":
                    close = j
                    break
                j += 1
            if close == -1:
                raise CompileError(f"Unclosed bracket in legacy theme() path: {path!r}.")
            inner = path[i + 1 : close].strip()
            if not inner:
                raise CompileError(f"Empty bracket segment in legacy theme() path: {path!r}.")
            if inner[0] in {'"', "'"}:
                if _skip_string(inner, 0) != len(inner):
                    raise CompileError(f"Invalid bracket segment in legacy theme() path: {path!r}.")
                inner = _unquote_css_string(inner).strip()
                if not inner:
                    raise CompileError(f"Empty bracket segment in legacy theme() path: {path!r}.")
            segments.append(inner)
            i = close + 1
            if i < n and path[i] not in {".", "["}:
                raise CompileError(
                    f"Expected '.' or '[' after ']' in legacy theme() path: {path!r}."
                )
            continue
        buf.append(ch)
        i += 1
    if buf:
        segments.append("".join(buf))
    return tuple(segments)


# ---------------------------------------------------------------------------
# Functional @utility Helpers
# ---------------------------------------------------------------------------


def parse_value_args(raw_args: str) -> tuple[ValueArg, ...]:
    """Parse the comma-separated argument list inside ``--value(...)`` or ``--modifier(...)``."""
    stripped = raw_args.strip()
    if not stripped:
        raise CompileError("Empty argument list in functional utility call.")
    items = _split_top_level(stripped, ",")
    args: list[ValueArg] = []
    for raw_item in items:
        item = raw_item.strip()
        if not item:
            raise CompileError(f"Empty argument in functional utility call: {raw_args!r}.")
        if item.startswith("--default("):
            end = _find_matching_paren(item, len("--default"))
            if end != len(item) - 1:
                raise CompileError(f"Malformed --default(...) argument: {item!r}.")
            inner = item[len("--default(") : end].strip()
            if not inner:
                raise CompileError("Empty --default(...) argument.")
            args.append(ValueArg(kind="default", value=inner))
            continue
        if item[0] in {'"', "'"}:
            end_q = _skip_string(item, 0)
            if end_q != len(item):
                raise CompileError(f"Trailing characters after quoted literal: {item!r}.")
            args.append(ValueArg(kind="literal", value=_unquote_css_string(item)))
            continue
        if item.startswith("["):
            if not item.endswith("]"):
                raise CompileError(f"Unclosed arbitrary type hint: {item!r}.")
            inner = item[1:-1].strip()
            if not inner:
                raise CompileError("Empty arbitrary type hint '[]'.")
            if "[" in inner or "]" in inner:
                raise CompileError(f"Malformed arbitrary type hint: {item!r}.")
            args.append(ValueArg(kind="arbitrary", value=inner))
            continue
        if item.startswith("--"):
            match = _THEME_REF_ARG_RE.fullmatch(item)
            if match is None:
                raise CompileError(f"Invalid theme reference argument: {item!r}.")
            args.append(ValueArg(kind="theme", value=item, namespace=match.group(1)))
            continue
        if _BARE_IDENT_RE.fullmatch(item):
            args.append(ValueArg(kind="bare", value=item))
            continue
        raise CompileError(f"Invalid argument in functional utility call: {item!r}.")
    return tuple(args)


def parse_default_call(expr: str) -> str | None:
    """Return stripped inner expression if ``expr`` is a standalone ``--default(...)`` call."""
    s = expr.strip()
    if not s.startswith("--default("):
        return None
    end = _find_matching_paren(s, len("--default"))
    if end != len(s) - 1:
        return None
    inner = s[len("--default(") : end].strip()
    if not inner:
        raise CompileError("Empty --default(...) call.")
    return inner


def _parse_named_functional_call(
    expr: str,
    name: Literal["--value", "--modifier"],
) -> FunctionalCall | None:
    s = expr.strip()
    prefix = f"{name}("
    if not s.startswith(prefix):
        return None
    end = _find_matching_paren(s, len(name))
    if end != len(s) - 1:
        return None
    inner = s[len(prefix) : end]
    return FunctionalCall(name=name, args=parse_value_args(inner))


def parse_value_call(expr: str) -> FunctionalCall | None:
    """Parse a standalone ``--value(...)`` call, or return ``None``."""
    return _parse_named_functional_call(expr, "--value")


def parse_modifier_call(expr: str) -> FunctionalCall | None:
    """Parse a standalone ``--modifier(...)`` call, or return ``None``."""
    return _parse_named_functional_call(expr, "--modifier")


def find_functional_calls(expr: str) -> tuple[FunctionalCall, ...]:
    """Find ``--value(...)``, ``--modifier(...)``, and ``--default(...)`` calls in ``expr``."""
    if "--value(" not in expr and "--modifier(" not in expr and "--default(" not in expr:
        return ()
    found: list[FunctionalCall] = []

    def _scan(text: str) -> None:
        n = len(text)
        i = 0
        while i < n:
            ch = text[i]
            if _is_ident_boundary(text, i) and _starts_ident_raw(text, i):
                ident_end = _consume_ident_raw(text, i)
                if ch == "-" and ident_end < n and text[ident_end] == "(":
                    ident = text[i:ident_end]
                    if ident == "--value":
                        end = _find_matching_paren(text, ident_end)
                        inner = text[ident_end + 1 : end]
                        found.append(FunctionalCall(name="--value", args=parse_value_args(inner)))
                        i = end + 1
                        continue
                    if ident == "--modifier":
                        end = _find_matching_paren(text, ident_end)
                        inner = text[ident_end + 1 : end]
                        found.append(
                            FunctionalCall(name="--modifier", args=parse_value_args(inner))
                        )
                        i = end + 1
                        continue
                    if ident == "--default":
                        end = _find_matching_paren(text, ident_end)
                        inner = text[ident_end + 1 : end].strip()
                        if not inner:
                            raise CompileError("Empty --default(...) call.")
                        found.append(
                            FunctionalCall(
                                name="--default",
                                args=(ValueArg(kind="default", value=inner),),
                            )
                        )
                        i = end + 1
                        continue
                url_end = _try_skip_unquoted_url(text, i, ident_end)
                i = url_end if url_end is not None else ident_end
                continue
            if ch == "\\":
                i = _skip_escape(text, i)
                continue
            if ch == "/" and i + 1 < n and text[i + 1] == "*":
                i = _skip_comment(text, i)
                continue
            if ch in {'"', "'"}:
                i = _skip_string(text, i)
                continue
            i += 1

    _scan(expr)
    return tuple(found)


# ---------------------------------------------------------------------------
# Theme Engine
# ---------------------------------------------------------------------------


class Theme:
    """Layered Tailwind v4.3.5 theme token store and build-time CSS evaluator."""

    __slots__ = (
        "_important_mode",
        "_inline_mode",
        "_keyframe_flags",
        "_keyframes",
        "_prefix",
        "_reference_mode",
        "_removed_non_default",
        "_resets",
        "_source_flags",
        "_static_mode",
        "_tokens",
    )

    def __init__(
        self,
        *,
        include_defaults: bool = True,
        prefix: str | None = None,
        important_mode: bool = False,
        inline_mode: bool = False,
        static_mode: bool = False,
        reference_mode: bool = False,
        overrides: Mapping[str, str] | None = None,
    ) -> None:
        self._tokens: dict[str, str] = {}
        self._source_flags: dict[str, frozenset[str]] = {}
        self._removed_non_default: set[str] = set()
        self._keyframes: dict[str, str] = {}
        self._keyframe_flags: dict[str, frozenset[str]] = {}
        self._resets: set[str] = set()
        self._prefix = prefix
        self._important_mode = important_mode
        self._inline_mode = inline_mode
        self._static_mode = static_mode
        self._reference_mode = reference_mode

        if include_defaults:
            self._load_defaults(as_reference=False)
        if overrides is not None:
            for key, value in overrides.items():
                norm_key, norm_val = _validate_override_entry(key, value)
                self._apply_entry(norm_key, norm_val, frozenset())

    def __repr__(self) -> str:
        return (
            f"Theme(tokens={len(self._tokens)}, keyframes={len(self._keyframes)}, "
            f"prefix={self._prefix!r}, important_mode={self._important_mode!r}, "
            f"inline_mode={self._inline_mode!r}, static_mode={self._static_mode!r}, "
            f"reference_mode={self._reference_mode!r})"
        )

    @property
    def prefix(self) -> str | None:
        return self._prefix

    @property
    def important_mode(self) -> bool:
        return self._important_mode

    @property
    def inline_mode(self) -> bool:
        return self._inline_mode

    @property
    def static_mode(self) -> bool:
        return self._static_mode

    @property
    def reference_mode(self) -> bool:
        return self._reference_mode

    @property
    def source_flags(self) -> Mapping[str, frozenset[str]]:
        return MappingProxyType(self._source_flags)

    @property
    def keyframes(self) -> Mapping[str, str]:
        return MappingProxyType(self._keyframes)

    @property
    def resets(self) -> frozenset[str]:
        return frozenset(self._resets)

    @classmethod
    def defaults(
        cls,
        *,
        prefix: str | None = None,
        important_mode: bool = False,
    ) -> Theme:
        """Return a fresh ``Theme`` populated with Tailwind v4.3.5 default tokens."""
        return cls(include_defaults=True, prefix=prefix, important_mode=important_mode)

    @classmethod
    def from_stylesheet(
        cls,
        stylesheet: Stylesheet,
        *,
        overrides: Mapping[str, str] | None = None,
        include_defaults: bool | None = None,
    ) -> Theme:
        """Build a ``Theme`` from a parsed :class:`Stylesheet` and optional Python overrides."""
        saw_default_import = False
        saw_default_reference = False
        prefix: str | None = None
        important_mode = False

        for node in stylesheet.nodes:
            if isinstance(node, ImportDirective):
                norm = node.target.strip().removesuffix(".css")
                if norm not in _ALL_KNOWN_IMPORTS:
                    continue
                if norm in _DEFAULT_PROVIDING_IMPORTS:
                    saw_default_import = True
                if "prefix" in node.options:
                    opt_prefix = node.options["prefix"]
                    if not isinstance(opt_prefix, str) or not _PREFIX_RE.fullmatch(opt_prefix):
                        raise CSSParseError(
                            f"Invalid @import prefix() value: {opt_prefix!r}.",
                            line=node.line,
                            column=node.column,
                            source=stylesheet.source,
                        )
                    prefix = opt_prefix
                if node.options.get("important") is True:
                    important_mode = True
            elif isinstance(node, ReferenceDirective):
                norm = node.target.strip().removesuffix(".css")
                if norm in _DEFAULT_PROVIDING_IMPORTS:
                    saw_default_reference = True

        if include_defaults is not None:
            load_defaults = include_defaults
            defaults_as_reference = False
        elif saw_default_import:
            load_defaults = True
            defaults_as_reference = False
        elif saw_default_reference:
            load_defaults = True
            defaults_as_reference = True
        else:
            load_defaults = False
            defaults_as_reference = False

        theme = cls(
            include_defaults=False,
            prefix=prefix,
            important_mode=important_mode,
        )
        if load_defaults:
            theme._load_defaults(as_reference=defaults_as_reference)

        for node in stylesheet.nodes:
            if isinstance(node, ThemeBlock):
                invalid_flags = node.flags - _VALID_THEME_FLAGS
                if invalid_flags:
                    bad = ", ".join(sorted(invalid_flags))
                    raise CSSParseError(
                        f"Unknown @theme flag(s): {bad}.",
                        line=node.line,
                        column=node.column,
                        source=stylesheet.source,
                    )
                theme._apply_theme_block(node)

        if overrides is not None:
            for key, value in overrides.items():
                norm_key, norm_val = _validate_override_entry(key, value)
                theme._apply_entry(norm_key, norm_val, frozenset())

        return theme

    def with_overrides(self, overrides: Mapping[str, str]) -> Theme:
        """Return a new ``Theme`` copy with validated Python overrides applied."""
        copy = Theme(
            include_defaults=False,
            prefix=self._prefix,
            important_mode=self._important_mode,
            inline_mode=self._inline_mode,
            static_mode=self._static_mode,
            reference_mode=self._reference_mode,
        )
        copy._tokens = dict(self._tokens)
        copy._source_flags = dict(self._source_flags)
        copy._removed_non_default = set(self._removed_non_default)
        copy._keyframes = dict(self._keyframes)
        copy._keyframe_flags = dict(self._keyframe_flags)
        copy._resets = set(self._resets)
        for key, value in overrides.items():
            norm_key, norm_val = _validate_override_entry(key, value)
            copy._apply_entry(norm_key, norm_val, frozenset())
        return copy

    def _load_defaults(self, *, as_reference: bool) -> None:
        base_flags = frozenset({"default", "reference"}) if as_reference else frozenset({"default"})
        deprecated_flags = frozenset({"default", "inline", "reference"})
        for name, value in DEFAULT_THEME_VARS.items():
            self._tokens[name] = value
            self._source_flags[name] = base_flags
        for name, value in DEPRECATED_THEME_VARS.items():
            self._tokens[name] = value
            self._source_flags[name] = deprecated_flags
        for kf_name, kf_body in DEFAULT_KEYFRAMES.items():
            self._keyframes[kf_name] = kf_body
            self._keyframe_flags[kf_name] = base_flags

    def _apply_theme_block(self, block: ThemeBlock) -> None:
        flags = block.flags
        if "inline" in flags:
            self._inline_mode = True
        if "static" in flags:
            self._static_mode = True
        if "reference" in flags:
            self._reference_mode = True
        for name, value in block.variables:
            if not name.startswith("--"):
                raise CompileError(f"Invalid @theme variable name {name!r}: must start with '--'.")
            check_name = name[:-1] if (name == "--*" or name.endswith("-*")) else name
            bad_ch = _find_forbidden_ident_char(check_name)
            if bad_ch is not None:
                raise CompileError(
                    f"Forbidden character {bad_ch!r} in @theme variable name {name!r}."
                )
            _validate_css_value_safety(
                value,
                label=f"@theme variable {name!r}",
                exc_cls=CompileError,
                allow_ws_newline=True,
            )
            self._apply_entry(name, value, flags)
        is_default = "default" in flags
        for kf in block.keyframes:
            _validate_keyframes_block(kf)
            if is_default and "*" in self._resets:
                continue
            existing_flags = self._keyframe_flags.get(kf.name)
            if is_default and existing_flags is not None and "default" not in existing_flags:
                continue
            self._keyframes[kf.name] = _format_keyframes_block(kf, _validated=True)
            self._keyframe_flags[kf.name] = flags

    def _apply_entry(self, name: str, raw_value: str, flags: frozenset[str]) -> None:
        is_default = "default" in flags
        is_initial = raw_value.strip().lower() == "initial"

        if name == "--*" and is_initial:
            if not is_default:
                self._tokens.clear()
                self._source_flags.clear()
                self._keyframes.clear()
                self._keyframe_flags.clear()
                self._removed_non_default.clear()
                self._resets.add("*")
            else:
                for k in [k for k, f in self._source_flags.items() if "default" in f]:
                    del self._tokens[k]
                    del self._source_flags[k]
                for kf in [k for k, f in self._keyframe_flags.items() if "default" in f]:
                    del self._keyframes[kf]
                    del self._keyframe_flags[kf]
            return

        if name.endswith("-*") and is_initial:
            ns = _normalize_namespace(name)
            if not is_default:
                to_del = [k for k in self._tokens if _matches_namespace_reset(k, ns)]
                for k in to_del:
                    del self._tokens[k]
                    del self._source_flags[k]
                self._removed_non_default = {
                    k for k in self._removed_non_default if not _matches_namespace_reset(k, ns)
                }
                self._resets.add(ns)
            else:
                to_del = [
                    k
                    for k, f in self._source_flags.items()
                    if "default" in f and _matches_namespace_reset(k, ns)
                ]
                for k in to_del:
                    del self._tokens[k]
                    del self._source_flags[k]
            return

        existing_flags = self._source_flags.get(name)
        if is_initial:
            if is_default:
                if existing_flags is not None and "default" in existing_flags:
                    del self._tokens[name]
                    del self._source_flags[name]
            else:
                self._tokens.pop(name, None)
                self._source_flags.pop(name, None)
                self._removed_non_default.add(name)
            return

        if is_default:
            if name in self._removed_non_default:
                return
            if any(ns == "*" or _matches_namespace_reset(name, ns) for ns in self._resets):
                return
            if existing_flags is not None and "default" not in existing_flags:
                return
            self._tokens[name] = raw_value
            self._source_flags[name] = flags
            return

        self._tokens[name] = raw_value
        self._source_flags[name] = flags
        self._removed_non_default.discard(name)

    def has_namespace_reset(self, namespace: str) -> bool:
        """Return ``True`` if ``namespace`` (or ``*``) was reset via ``--<ns>-*: initial``."""
        norm = _normalize_namespace(namespace)
        if not norm:
            return False
        return "*" in self._resets or norm in self._resets

    def lookup(self, namespace: str, key: str) -> str | None:
        """Look up a raw theme variable by ``(namespace, key)``."""
        ns = _normalize_namespace(namespace)
        if not ns or ns == "*":
            return None
        k = key.strip().lstrip("-")
        var_name = f"--{ns}" if not k else f"--{ns}-{k}"
        return self._tokens.get(var_name)

    def iter_css_vars(self) -> Iterator[tuple[str, str]]:
        """Yield all active ``(name, raw_value)`` pairs in deterministic sorted order."""
        for name in sorted(self._tokens):
            yield (name, self._tokens[name])

    def namespace_vars(self, namespace: str) -> dict[str, str]:
        """Return sorted ``{suffix: raw_value}`` mapping for tokens matching ``namespace``."""
        ns = _normalize_namespace(namespace)
        if not ns or ns == "*":
            return {}
        prefix = f"--{ns}-"
        exact = f"--{ns}"
        matched: dict[str, str] = {}
        for name in sorted(self._tokens):
            if _matches_namespace_reset(name, ns):
                suffix = "" if name == exact else name.removeprefix(prefix)
                matched[suffix] = self._tokens[name]
        return matched

    def resolve_var(self, name: str, *, follow_refs: bool = False) -> str | None:
        """Resolve a CSS custom property value by name, optionally following references."""
        if not name.startswith("--") or name not in self._tokens:
            return None
        if not follow_refs:
            return self._tokens[name]
        return self._resolve_var_internal(name, stack=(), depth=0, budget=_EvalBudget(memo={}))

    def get_value_expr(self, name: str, *, used_vars: set[str] | None = None) -> str | None:
        """Return CSS expression to emit inside a utility rule (inlined or ``var(--...)``)."""
        if name not in self._tokens:
            return None
        if "inline" in self._source_flags.get(name, frozenset()):
            expr = self._resolve_var_internal(name, stack=(), depth=0, budget=_EvalBudget(memo={}))
        else:
            expr = f"var({name})"
        self._record_emitted_var_refs(expr, used_vars)
        return expr

    def _record_emitted_var_refs(self, expr: str, used_vars: set[str] | None) -> None:
        if used_vars is None or "var(" not in _ascii_lower(expr):
            return
        for ref in extract_css_var_refs(expr):
            if ref in self._tokens and _is_emittable_flags(
                self._source_flags.get(ref, frozenset())
            ):
                used_vars.add(ref)

    def _is_non_emittable_token(self, name: str) -> bool:
        if name not in self._tokens:
            return False
        return not _is_emittable_flags(self._source_flags.get(name, frozenset()))

    def get_emitted_vars(self, used_vars: Collection[str] | None = None) -> dict[str, str]:
        """Return deterministic sorted CSS variables to emit on ``:root, :host``."""
        candidates: list[str] = []
        used_set = set(used_vars) if used_vars is not None else None
        for name in sorted(self._tokens):
            flags = self._source_flags.get(name, frozenset())
            if "reference" in flags:
                continue
            if "static" in flags:
                candidates.append(name)
            elif "inline" in flags:
                continue
            elif used_set is None or name in used_set:
                candidates.append(name)

        emitted: dict[str, str] = {}
        queue: deque[str] = deque(candidates)
        seen: set[str] = set(candidates)

        while queue:
            var_name = queue.popleft()
            raw = self._tokens[var_name]
            budget = _EvalBudget(memo={})
            evaluated = self._evaluate(
                raw,
                stack=(var_name,),
                depth=1,
                used_vars=None,
                inline_theme_fn=False,
                follow_theme_vars=False,
                budget=budget,
                safe_vars=set(),
            )
            if evaluated.strip().lower() == "initial":
                continue
            # Inline any referenced inline-only / reference-only tokens so output never dangles.
            evaluated = self._substitute_vars(
                evaluated,
                stack=(var_name,),
                depth=1,
                budget=budget,
                should_inline=self._is_non_emittable_token,
            )
            emitted[var_name] = evaluated
            for dep in extract_css_var_refs(evaluated):
                if dep in seen or dep not in self._tokens:
                    continue
                dep_flags = self._source_flags.get(dep, frozenset())
                if not _is_emittable_flags(dep_flags):
                    continue
                seen.add(dep)
                queue.append(dep)

        return {k: emitted[k] for k in sorted(emitted)}

    def get_emitted_keyframes(
        self,
        used_keyframes: Collection[str] | None = None,
    ) -> dict[str, str]:
        """Return deterministic sorted ``@keyframes`` blocks to emit."""
        used_set = set(used_keyframes) if used_keyframes is not None else None
        out: dict[str, str] = {}
        for name in sorted(self._keyframes):
            flags = self._keyframe_flags.get(name, frozenset())
            if "reference" in flags:
                continue
            if used_set is not None and "static" not in flags and name not in used_set:
                continue
            out[name] = self._keyframes[name]
        return out

    def alpha_color(self, color: str, opacity: str) -> AlphaColor:
        """Build progressive-enhancement ``srgb`` fallback and ``oklab`` ``color-mix()``."""
        color_stripped = color.strip(" \t")
        _validate_css_value_safety(color_stripped, label="color", exc_cls=CompileError)
        color_stripped = color_stripped.strip()
        color_no_comments = (
            _strip_css_comments(color_stripped).strip()
            if "/*" in color_stripped
            else color_stripped
        )
        if not color_no_comments:
            raise CompileError("Color value must not be empty.")
        budget = _EvalBudget(memo={})
        color_expr = self._evaluate(
            color_stripped,
            stack=(),
            depth=0,
            used_vars=None,
            inline_theme_fn=False,
            follow_theme_vars=False,
            budget=budget,
            safe_vars=set(),
        )
        _validate_css_value_safety(color_expr, label="color", exc_cls=CompileError)
        pct = format_opacity(opacity)
        modern = f"color-mix(in oklab, {color_expr} {pct}, transparent)"
        fallback_color = self._substitute_vars(
            color_expr,
            stack=(),
            depth=0,
            budget=budget,
            should_inline=lambda name: name in self._tokens,
        )
        _validate_css_value_safety(fallback_color, label="resolved color", exc_cls=CompileError)
        fallback = f"color-mix(in srgb, {fallback_color} {pct}, transparent)"
        return AlphaColor(fallback=fallback, modern=modern)

    def evaluate_css_functions(
        self,
        value: str,
        *,
        used_vars: set[str] | None = None,
        inline_theme_fn: bool = False,
    ) -> str:
        """Evaluate ``--spacing()``, ``--alpha()``, ``--theme()``, and legacy ``theme()``."""
        if "(" not in value:
            return value
        return self._evaluate(
            value,
            stack=(),
            depth=0,
            used_vars=used_vars,
            inline_theme_fn=inline_theme_fn,
            follow_theme_vars=False,
            budget=_EvalBudget(memo={}),
            safe_vars=set(),
        )

    def _resolve_var_internal(
        self,
        name: str,
        stack: tuple[str, ...],
        depth: int,
        budget: _EvalBudget,
    ) -> str:
        if name in stack:
            chain = " -> ".join((*stack, name))
            raise CompileError(f"Circular theme variable reference: {chain}")
        if budget.memo is not None and name in budget.memo:
            budget.step()
            return budget.memo[name]
        if depth > _MAX_RESOLUTION_DEPTH:
            raise CompileError(
                f"Maximum theme resolution depth ({_MAX_RESOLUTION_DEPTH}) exceeded at {name}."
            )
        budget.step()
        raw = self._tokens[name]
        result = self._evaluate(
            raw,
            stack=(*stack, name),
            depth=depth + 1,
            used_vars=None,
            inline_theme_fn=True,
            follow_theme_vars=True,
            budget=budget,
            safe_vars=set(),
        )
        budget.check_size(len(result))
        if budget.memo is not None:
            budget.memo[name] = result
        return result

    def _check_var_cycle(
        self,
        name: str,
        stack: tuple[str, ...],
        depth: int,
        safe: set[str],
        budget: _EvalBudget,
    ) -> None:
        if name in stack:
            chain = " -> ".join((*stack, name))
            raise CompileError(f"Circular theme variable reference: {chain}")
        if name in safe:
            return
        if depth > _MAX_RESOLUTION_DEPTH:
            raise CompileError(
                f"Maximum theme resolution depth ({_MAX_RESOLUTION_DEPTH}) exceeded at {name}."
            )
        budget.step()
        raw = self._tokens[name]
        lower_raw = _ascii_lower(raw)
        if "var(" not in lower_raw and not any(m in lower_raw for m in _BUILD_TIME_FN_MARKERS):
            safe.add(name)
            return
        next_stack = (*stack, name)
        # Validate build-time references (including nested --theme / theme calls).
        self._evaluate(
            raw,
            stack=next_stack,
            depth=depth + 1,
            used_vars=None,
            inline_theme_fn=False,
            follow_theme_vars=False,
            budget=budget,
            safe_vars=safe,
        )
        for dep in extract_css_var_refs(raw):
            if dep in self._tokens:
                self._check_var_cycle(dep, next_stack, depth + 1, safe, budget)
        safe.add(name)

    def _substitute_vars(
        self,
        value: str,
        stack: tuple[str, ...],
        depth: int,
        budget: _EvalBudget,
        should_inline: Callable[[str], bool],
    ) -> str:
        if "var(" not in _ascii_lower(value):
            return value
        if depth > _MAX_RESOLUTION_DEPTH:
            raise CompileError(
                f"Maximum theme resolution depth ({_MAX_RESOLUTION_DEPTH}) exceeded."
            )
        budget.step()
        out: list[str] = []
        running_len = 0

        def _append(chunk: str) -> None:
            nonlocal running_len
            running_len += len(chunk)
            budget.check_size(running_len)
            out.append(chunk)

        n = len(value)
        i = 0
        chunk_start = 0
        while i < n:
            ch = value[i]
            if _is_ident_boundary(value, i) and _starts_ident_raw(value, i):
                ident_end = _consume_ident_raw(value, i)
                if (
                    ch in {"v", "V"}
                    and ident_end - i == 3
                    and ident_end < n
                    and value[ident_end] == "("
                    and _ascii_lower(value[i:ident_end]) == "var"
                ):
                    end = _find_matching_paren(value, ident_end)
                    inner = value[ident_end + 1 : end]
                    head, fallback = _split_first_top_level(inner, ",")
                    var_name = _strip_css_comments(head).strip() if "/*" in head else head.strip()
                    if should_inline(var_name):
                        _append(value[chunk_start:i])
                        _append(self._resolve_var_internal(var_name, stack, depth + 1, budget))
                        i = end + 1
                        chunk_start = i
                        continue
                    if fallback is not None:
                        _append(value[chunk_start:i])
                        fb_sub = self._substitute_vars(
                            fallback.strip(), stack, depth + 1, budget, should_inline
                        )
                        _append(f"var({var_name}, {fb_sub})")
                        i = end + 1
                        chunk_start = i
                        continue
                    i = end + 1
                    continue
                url_end = _try_skip_unquoted_url(value, i, ident_end)
                i = url_end if url_end is not None else ident_end
                continue
            if ch == "\\":
                i = _skip_escape(value, i)
                continue
            if ch == "/" and i + 1 < n and value[i + 1] == "*":
                i = _skip_comment(value, i)
                continue
            if ch in {'"', "'"}:
                i = _skip_string(value, i)
                continue
            i += 1
        _append(value[chunk_start:])
        return "".join(out)

    def _resolve_legacy_path(
        self,
        path_raw: str,
        stack: tuple[str, ...],
        depth: int,
        budget: _EvalBudget,
    ) -> str | None:
        cleaned = path_raw.strip()
        if cleaned and cleaned[0] in {'"', "'"}:
            cleaned = _unquote_css_string(cleaned).strip()
        if not cleaned:
            return None

        # Handle spacing.* first so decimals like spacing.0.5 keep their dot.
        if cleaned.startswith("spacing."):
            rest = cleaned.removeprefix("spacing.")
            return self._resolve_legacy_spacing(rest, stack, depth, budget)
        if cleaned.startswith("spacing["):
            segs = _split_legacy_path(cleaned)
            if len(segs) == 2:
                return self._resolve_legacy_spacing(segs[1], stack, depth, budget)
            return None

        segments = _split_legacy_path(cleaned)
        if len(segments) < 2:
            return None
        root = segments[0]
        rest_segs = segments[1:]

        if root == "colors":
            if len(rest_segs) == 1 and rest_segs[0] in _LEGACY_COLOR_KEYWORDS:
                return _LEGACY_COLOR_KEYWORDS[rest_segs[0]]
            var_name = f"--color-{'-'.join(rest_segs)}"
            if var_name in self._tokens:
                return self._resolve_var_internal(var_name, stack, depth, budget)
            return None

        if len(rest_segs) == 1 and (root, rest_segs[0]) in _LEGACY_SPECIAL_VALUES:
            return _LEGACY_SPECIAL_VALUES[(root, rest_segs[0])]

        ns = _LEGACY_V3_NAMESPACE_MAP.get(root)
        if ns is None:
            return None
        var_name = f"--{ns}" if rest_segs == ("DEFAULT",) else f"--{ns}-{'-'.join(rest_segs)}"
        if var_name in self._tokens:
            return self._resolve_var_internal(var_name, stack, depth, budget)
        if root == "maxWidth":
            fallback_name = f"--max-width-{'-'.join(rest_segs)}"
            if fallback_name in self._tokens:
                return self._resolve_var_internal(fallback_name, stack, depth, budget)
        return None

    def _resolve_legacy_spacing(
        self,
        rest: str,
        stack: tuple[str, ...],
        depth: int,
        budget: _EvalBudget,
    ) -> str | None:
        named = f"--spacing-{rest}"
        if named in self._tokens:
            return self._resolve_var_internal(named, stack, depth, budget)
        if ("spacing", rest) in _LEGACY_SPECIAL_VALUES:
            return _LEGACY_SPECIAL_VALUES[("spacing", rest)]
        if _NUMBER_RE.fullmatch(rest) and "--spacing" in self._tokens:
            base = self._resolve_var_internal("--spacing", stack, depth, budget)
            match = _DIMENSION_RE.fullmatch(base.strip())
            if match is not None:
                unit = match.group(2)
                product = Decimal(match.group(1)) * Decimal(rest)
                return f"{_format_decimal(product)}{unit}"
            return f"calc({base} * {rest})"
        return None

    def _evaluate(
        self,
        value: str,
        *,
        stack: tuple[str, ...],
        depth: int,
        used_vars: set[str] | None,
        inline_theme_fn: bool,
        follow_theme_vars: bool,
        budget: _EvalBudget,
        safe_vars: set[str],
    ) -> str:
        if "(" not in value:
            return value
        if depth > _MAX_RESOLUTION_DEPTH:
            raise CompileError(
                f"Maximum theme resolution depth ({_MAX_RESOLUTION_DEPTH}) exceeded."
            )
        budget.step()

        out: list[str] = []
        running_len = 0

        def _append(chunk: str) -> None:
            nonlocal running_len
            running_len += len(chunk)
            budget.check_size(running_len)
            out.append(chunk)

        n = len(value)
        i = 0
        chunk_start = 0

        while i < n:
            ch = value[i]
            if ch == "/" and i + 1 < n and value[i + 1] == "*":
                i = _skip_comment(value, i)
                continue
            if ch in {'"', "'"}:
                i = _skip_string(value, i)
                continue

            if _is_ident_boundary(value, i) and _starts_ident_raw(value, i):
                ident_end = _consume_ident_raw(value, i)
                if ident_end < n and value[ident_end] == "(":
                    ident_len = ident_end - i
                    if ch == "-":
                        ident = value[i:ident_end]
                        # Preserve functional @utility placeholders verbatim for M4.
                        if ident in {"--value", "--modifier", "--default"}:
                            i = _find_matching_paren(value, ident_end) + 1
                            continue

                        if ident == "--spacing":
                            end = _find_matching_paren(value, ident_end)
                            inner = value[ident_end + 1 : end].strip()
                            if not _SPACING_NUMBER_RE.fullmatch(inner):
                                raise CompileError(f"Invalid --spacing() argument: {inner!r}.")
                            if "--spacing" not in self._tokens:
                                raise CompileError(
                                    "Cannot evaluate --spacing(...): "
                                    "--spacing token is not defined."
                                )
                            num = inner.removeprefix("+")
                            if "inline" in self._source_flags.get("--spacing", frozenset()):
                                base = self._resolve_var_internal(
                                    "--spacing", stack, depth + 1, budget
                                )
                                self._record_emitted_var_refs(base, used_vars)
                                replacement = f"calc({base} * {num})"
                            else:
                                if used_vars is not None:
                                    used_vars.add("--spacing")
                                replacement = f"calc(var(--spacing) * {num})"
                            _append(value[chunk_start:i])
                            _append(replacement)
                            i = end + 1
                            chunk_start = i
                            continue

                        if ident == "--alpha":
                            end = _find_matching_paren(value, ident_end)
                            inner = value[ident_end + 1 : end]
                            color_raw, opacity_raw = _split_first_top_level(inner, "/")
                            color_stripped = color_raw.strip(" \t")
                            if (
                                opacity_raw is None
                                or not color_raw.strip()
                                or not opacity_raw.strip()
                            ):
                                raise CompileError(f"Invalid --alpha() syntax: --alpha({inner}).")
                            _validate_css_value_safety(
                                color_stripped, label="--alpha() color", exc_cls=CompileError
                            )
                            color_stripped = color_stripped.strip()
                            color_no_comments = (
                                _strip_css_comments(color_stripped).strip()
                                if "/*" in color_stripped
                                else color_stripped
                            )
                            if not color_no_comments:
                                raise CompileError(f"Invalid --alpha() syntax: --alpha({inner}).")
                            color_expr = self._evaluate(
                                color_stripped,
                                stack=stack,
                                depth=depth + 1,
                                used_vars=used_vars,
                                inline_theme_fn=inline_theme_fn,
                                follow_theme_vars=follow_theme_vars,
                                budget=budget,
                                safe_vars=safe_vars,
                            )
                            _validate_css_value_safety(
                                color_expr, label="--alpha() color", exc_cls=CompileError
                            )
                            pct = format_opacity(opacity_raw)
                            replacement = (
                                color_expr
                                if pct == "100%"
                                else f"color-mix(in oklab, {color_expr} {pct}, transparent)"
                            )
                            self._record_emitted_var_refs(replacement, used_vars)
                            _append(value[chunk_start:i])
                            _append(replacement)
                            i = end + 1
                            chunk_start = i
                            continue

                        if ident == "--theme":
                            end = _find_matching_paren(value, ident_end)
                            inner = value[ident_end + 1 : end]
                            var_spec, fallback = _split_first_top_level(inner, ",")
                            parts = _strip_css_comments(var_spec).strip().split()
                            if len(parts) == 1 and _VAR_NAME_RE.fullmatch(parts[0]):
                                var_name = parts[0]
                                inline_req = False
                            elif (
                                len(parts) == 2
                                and _VAR_NAME_RE.fullmatch(parts[0])
                                and parts[1] == "inline"
                            ):
                                var_name = parts[0]
                                inline_req = True
                            else:
                                raise CompileError(f"Invalid --theme() syntax: --theme({inner}).")

                            if fallback is not None and not fallback.strip():
                                raise CompileError(
                                    f"Empty fallback in --theme() syntax: --theme({inner})."
                                )
                            if var_name in stack:
                                chain = " -> ".join((*stack, var_name))
                                raise CompileError(f"Circular theme variable reference: {chain}")
                            if var_name not in self._tokens:
                                if fallback is None:
                                    raise CompileError(f"Unknown theme variable: {var_name}")
                                replacement = self._evaluate(
                                    fallback.strip(),
                                    stack=stack,
                                    depth=depth + 1,
                                    used_vars=used_vars,
                                    inline_theme_fn=inline_theme_fn,
                                    follow_theme_vars=follow_theme_vars,
                                    budget=budget,
                                    safe_vars=safe_vars,
                                )
                            elif (
                                inline_req
                                or inline_theme_fn
                                or "inline" in self._source_flags.get(var_name, frozenset())
                            ):
                                replacement = self._resolve_var_internal(
                                    var_name, stack, depth + 1, budget
                                )
                                self._record_emitted_var_refs(replacement, used_vars)
                            else:
                                self._check_var_cycle(var_name, stack, depth + 1, safe_vars, budget)
                                if used_vars is not None:
                                    used_vars.add(var_name)
                                if fallback is not None and fallback.strip().lower() != "initial":
                                    fb = self._evaluate(
                                        fallback.strip(),
                                        stack=stack,
                                        depth=depth + 1,
                                        used_vars=used_vars,
                                        inline_theme_fn=inline_theme_fn,
                                        follow_theme_vars=follow_theme_vars,
                                        budget=budget,
                                        safe_vars=safe_vars,
                                    )
                                    replacement = f"var({var_name}, {fb})"
                                else:
                                    replacement = f"var({var_name})"
                            _append(value[chunk_start:i])
                            _append(replacement)
                            i = end + 1
                            chunk_start = i
                            continue

                    elif (
                        ch in {"t", "T"}
                        and ident_len == 5
                        and _ascii_lower(value[i:ident_end]) == "theme"
                    ):
                        end = _find_matching_paren(value, ident_end)
                        inner = value[ident_end + 1 : end]
                        path_spec, fallback = _split_first_top_level(inner, ",")
                        if fallback is not None and not fallback.strip():
                            raise CompileError(
                                f"Empty fallback in legacy theme() syntax: theme({inner})."
                            )
                        spec_stripped = path_spec.strip()
                        if (
                            spec_stripped
                            and spec_stripped[0] in {'"', "'"}
                            and _skip_string(spec_stripped, 0) == len(spec_stripped)
                        ):
                            path_raw, opacity_raw = _split_first_top_level(
                                _unquote_css_string(spec_stripped), "/"
                            )
                        else:
                            path_raw, opacity_raw = _split_first_top_level(path_spec, "/")
                        resolved = self._resolve_legacy_path(path_raw, stack, depth + 1, budget)
                        if resolved is None:
                            if fallback is None:
                                raise CompileError(
                                    f"Unknown legacy theme() path: {path_raw.strip()!r}."
                                )
                            replacement = self._evaluate(
                                fallback.strip(),
                                stack=stack,
                                depth=depth + 1,
                                used_vars=used_vars,
                                inline_theme_fn=inline_theme_fn,
                                follow_theme_vars=follow_theme_vars,
                                budget=budget,
                                safe_vars=safe_vars,
                            )
                        else:
                            if opacity_raw is not None:
                                _validate_css_value_safety(
                                    resolved, label="theme() color", exc_cls=CompileError
                                )
                                pct = format_opacity(opacity_raw)
                                replacement = f"color-mix(in oklab, {resolved} {pct}, transparent)"
                            else:
                                replacement = resolved
                            self._record_emitted_var_refs(replacement, used_vars)
                        _append(value[chunk_start:i])
                        _append(replacement)
                        i = end + 1
                        chunk_start = i
                        continue

                    elif (
                        follow_theme_vars
                        and ch in {"v", "V"}
                        and ident_len == 3
                        and _ascii_lower(value[i:ident_end]) == "var"
                    ):
                        end = _find_matching_paren(value, ident_end)
                        inner = value[ident_end + 1 : end]
                        head, fallback = _split_first_top_level(inner, ",")
                        var_name = (
                            _strip_css_comments(head).strip() if "/*" in head else head.strip()
                        )
                        if var_name in self._tokens:
                            _append(value[chunk_start:i])
                            _append(self._resolve_var_internal(var_name, stack, depth + 1, budget))
                            i = end + 1
                            chunk_start = i
                            continue
                        if fallback is not None:
                            fb_eval = self._evaluate(
                                fallback.strip(),
                                stack=stack,
                                depth=depth + 1,
                                used_vars=used_vars,
                                inline_theme_fn=inline_theme_fn,
                                follow_theme_vars=follow_theme_vars,
                                budget=budget,
                                safe_vars=safe_vars,
                            )
                            _append(value[chunk_start:i])
                            _append(f"var({var_name}, {fb_eval})")
                            i = end + 1
                            chunk_start = i
                            continue
                        i = end + 1
                        continue

                url_end = _try_skip_unquoted_url(value, i, ident_end)
                i = url_end if url_end is not None else ident_end
                continue

            if ch == "\\":
                i = _skip_escape(value, i)
                continue

            i += 1

        _append(value[chunk_start:])
        return "".join(out)


__all__ = [
    "AlphaColor",
    "FunctionalCall",
    "Theme",
    "ValueArg",
    "extract_css_var_refs",
    "find_functional_calls",
    "format_opacity",
    "parse_default_call",
    "parse_modifier_call",
    "parse_value_args",
    "parse_value_call",
]
