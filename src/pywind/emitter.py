"""Pass 03: Deterministic layered CSS emitter, token-aware minifier, and Source Map v3."""

from __future__ import annotations

import base64
import bisect
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from pywind.css_parser import ImportDirective, KeyframesBlock, parse_css
from pywind.errors import CompileError
from pywind.preflight import render_preflight
from pywind.properties import render_properties_layer, render_property_rules
from pywind.resolver import ResolvedGraph, ResolvedRule
from pywind.theme import Theme

_VLQ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_MAX_EMITTED_BYTES = 32 * 1024 * 1024
_MAX_MEMO_ENTRY_BYTES = 256 * 1024
_COMMENT_BREAKOUT_RE = re.compile(r"</(?=style|script)|<(?=script)", re.IGNORECASE)
_LEADING_ZERO_DECIMAL_RE = re.compile(r"^(-?)0\.(\d+)([A-Za-z%]*)$")
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")
_WS_CHARS = frozenset(" \t\n\r\f")
_DELIM_CHARS = frozenset("{};:,()")
_IDENT_CONT_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
_LAYER_NAME_RE = re.compile(
    r"^(?:[A-Za-z_-]|[^\x00-\x9f])(?:[A-Za-z0-9_-]|[^\x00-\x9f])*"
    r"(?:\.(?:[A-Za-z_-]|[^\x00-\x9f])(?:[A-Za-z0-9_-]|[^\x00-\x9f])*)*$"
)
_KEYFRAMES_NAME_RE = re.compile(r"^(?:[A-Za-z_-]|[^\x00-\x9f])(?:[A-Za-z0-9_-]|[^\x00-\x9f])*$")
_PROPERTY_FORBIDDEN_CHARS = frozenset("<>{};:()[]\",/'!*")
_INDEX_TOKEN_RE = re.compile(
    r"(?:@[A-Za-z0-9_-]+|[.#][A-Za-z0-9_\\-]+|--[A-Za-z0-9_-]+|[A-Za-z0-9_-]+)"
)
_MATCH_CLOSE_DELIM = {"{": "}", "(": ")", "[": "]"}
_CLOSE_DELIMS = frozenset("})]")
_PLACEHOLDER_COLOR_MIX = "    color: color-mix(in oklab, currentcolor 50%, transparent);"
_PLACEHOLDER_COLOR_MIX_WITH_FALLBACK = (
    "    color: currentcolor;\n    color: color-mix(in oklab, currentcolor 50%, transparent);"
)


class _PreflightVarCapture:
    """Adapter recording CSS custom properties read while rendering Preflight."""

    __slots__ = ("_theme", "used_vars")

    def __init__(self, theme: Theme) -> None:
        self._theme = theme
        self.used_vars: set[str] = set()

    def evaluate_css_functions(self, value: str) -> str:
        return self._theme.evaluate_css_functions(value, used_vars=self.used_vars)


@dataclass(frozen=True, slots=True)
class _WrapperGroup:
    header: str
    items: tuple[_GroupedItem, ...]


_GroupedItem = ResolvedRule | _WrapperGroup


@dataclass(frozen=True, slots=True)
class _CssToken:
    kind: str
    text: str


@dataclass(slots=True)
class _Budget:
    emitted_bytes: int = 0
    limit: int = _MAX_EMITTED_BYTES

    def charge(self, size: int) -> None:
        self.emitted_bytes += size
        if self.emitted_bytes > self.limit:
            raise CompileError(f"Emitted CSS exceeded maximum size budget of {self.limit} bytes.")


def _find_quoted_end(text: str, start: int) -> tuple[int, bool]:
    quote_ch = text[start]
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            if text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n":
                i += 3
            else:
                i += 2
            continue
        if ch == quote_ch:
            return (i + 1, True)
        i += 1
    return (n, False)


def _decode_css_url_prefix(payload: str, *, strip_comments: bool) -> str:
    """Decode leading CSS escapes/continuations in a ``url(...)`` payload for scheme checks."""
    out: list[str] = []
    n = len(payload)
    i = 0
    while i < n and len(out) < 12:
        ch = payload[i]
        if ch in _WS_CHARS or (not out and ord(ch) <= 0x20):
            i += 1
            continue
        if strip_comments and ch == "/" and i + 1 < n and payload[i + 1] == "*":
            end = payload.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            continue
        if ch == "\\" and i + 1 < n:
            nxt = payload[i + 1]
            if nxt in {"\n", "\r", "\f"}:
                i += 3 if (nxt == "\r" and i + 2 < n and payload[i + 2] == "\n") else 2
                continue
            if nxt in _HEX_CHARS:
                j = i + 1
                count = 0
                while j < n and count < 6 and payload[j] in _HEX_CHARS:
                    j += 1
                    count += 1
                code = int(payload[i + 1 : j], 16)
                if j < n and payload[j] in _WS_CHARS:
                    j += 2 if (payload[j] == "\r" and j + 1 < n and payload[j + 1] == "\n") else 1
                if code == 0 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                    out.append("\ufffd")
                else:
                    decoded_ch = chr(code)
                    if (out or ord(decoded_ch) > 0x20) and decoded_ch not in {"\t", "\n", "\r"}:
                        out.append(decoded_ch)
                i = j
                continue
            if (out or ord(nxt) > 0x20) and nxt not in {"\t", "\n", "\r"}:
                out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out).lower()


def _scan_url_for_validation(text: str, start: int, *, label: str) -> int:
    n = len(text)
    k = start + 4
    while k < n and text[k] in _WS_CHARS:
        k += 1
    if k < n and text[k] in {'"', "'"}:
        q_end, closed = _find_quoted_end(text, k)
        if not closed:
            raise CompileError(f"Unclosed CSS string in url() in {label}.")
        payload = text[k + 1 : q_end - 1]
        if _decode_css_url_prefix(payload, strip_comments=False).startswith("javascript:"):
            raise CompileError(f"Unsafe javascript: URL in {label}.")
        j = q_end
        while j < n and text[j] in _WS_CHARS:
            j += 1
        if j >= n or text[j] != ")":
            raise CompileError(f"Unclosed or malformed url() token in {label}.")
        return j + 1
    j = k
    while j < n:
        ch = text[j]
        if ch == "\\" and j + 1 < n:
            j += 3 if (text[j + 1] == "\r" and j + 2 < n and text[j + 2] == "\n") else 2
            continue
        if ch == "/" and j + 1 < n and text[j + 1] == "*":
            end = text.find("*/", j + 2)
            if end == -1:
                raise CompileError(f"Unclosed CSS comment in url() in {label}.")
            j = end + 2
            continue
        if ch in {'"', "'", "("}:
            raise CompileError(f"Invalid character {ch!r} in unquoted url() in {label}.")
        if ch == ")":
            payload = text[k:j]
            if _decode_css_url_prefix(payload, strip_comments=True).startswith("javascript:"):
                raise CompileError(f"Unsafe javascript: URL in {label}.")
            return j + 1
        j += 1
    raise CompileError(f"Unclosed url() token in {label}.")


def _validate_css_structure(text: str, *, label: str) -> None:
    """Verify balanced ``{}``/``()``/``[]``, closed strings/comments/urls, no ``javascript:``."""
    lower = text.lower()
    if (
        "{" not in text
        and "}" not in text
        and "(" not in text
        and ")" not in text
        and "[" not in text
        and "]" not in text
        and '"' not in text
        and "'" not in text
        and "/*" not in text
        and "javascript:" not in lower
        and "url(" not in lower
    ):
        return
    stack: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in {'"', "'"}:
            stop, closed = _find_quoted_end(text, i)
            if not closed:
                raise CompileError(f"Unclosed CSS string in {label}.")
            i = stop
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                raise CompileError(f"Unclosed CSS comment in {label}.")
            i = end + 2
            continue
        if ch == "\\" and i + 1 < n:
            if text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n":
                i += 3
            else:
                i += 2
            continue
        if ch in {"u", "U"} and _is_url_start(text, i):
            i = _scan_url_for_validation(text, i, label=label)
            continue
        if (
            ch in {"j", "J"}
            and text[i : i + 11].lower() == "javascript:"
            and (i == 0 or text[i - 1] not in _IDENT_CONT_CHARS)
        ):
            raise CompileError(f"Unsafe javascript: sequence in {label}.")
        expected_close = _MATCH_CLOSE_DELIM.get(ch)
        if expected_close is not None:
            stack.append(expected_close)
        elif ch in _CLOSE_DELIMS:
            if not stack or stack[-1] != ch:
                raise CompileError(f"Unbalanced CSS delimiter {ch!r} in {label}.")
            stack.pop()
        i += 1
    if stack:
        raise CompileError(f"Unbalanced CSS delimiter {stack[-1]!r} in {label}.")


def _has_trailing_unescaped_backslash(text: str) -> bool:
    count = 0
    i = len(text) - 1
    while i >= 0 and text[i] == "\\":
        count += 1
        i -= 1
    return count % 2 == 1


def _validate_no_block_delims(text: str, *, label: str, allow_url: bool = False) -> None:
    """Reject ``{``, ``}``, ``;``, and trailing ``\\`` outside strings, comments, and escapes."""
    if _has_trailing_unescaped_backslash(text):
        raise CompileError(f"Trailing unescaped backslash in {label}.")
    if "{" not in text and "}" not in text and ";" not in text:
        return
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in {'"', "'"}:
            i, _closed = _find_quoted_end(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "\\" and i + 1 < n:
            i += 3 if (text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n") else 2
            continue
        if allow_url and ch in {"u", "U"} and _is_url_start(text, i):
            i = _skip_url_token(text, i)
            continue
        if ch in {"{", "}", ";"}:
            raise CompileError(f"Forbidden CSS delimiter {ch!r} in {label}.")
        i += 1


def _has_unpaired_surrogate(text: str) -> bool:
    if text.isascii():
        return False
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _validate_safe_css_fragment(
    text: str,
    *,
    label: str,
    check_structure: bool = False,
) -> None:
    if "\x00" in text:
        raise CompileError(f"Unsafe null byte in {label}.")
    if _has_unpaired_surrogate(text):
        raise CompileError(f"Unsafe unpaired UTF-16 surrogate in {label}.")
    lower = text.lower()
    if "</style" in lower or "<script" in lower or "</script" in lower:
        raise CompileError(f"Unsafe HTML breakout sequence in {label}.")
    if check_structure:
        _validate_css_structure(text, label=label)


def _has_non_comment_content(text: str) -> bool:
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch in _WS_CHARS:
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                return False
            i = end + 2
            continue
        return True
    return False


def _validate_no_top_level_semi(text: str, *, label: str) -> None:
    """Reject top-level ``;`` and trailing ``\\`` outside strings, comments, url(), and blocks."""
    if _has_trailing_unescaped_backslash(text):
        raise CompileError(f"Trailing unescaped backslash in {label}.")
    if ";" not in text:
        return
    n = len(text)
    i = 0
    depth = 0
    while i < n:
        ch = text[i]
        if ch in {'"', "'"}:
            i, _closed = _find_quoted_end(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == "\\" and i + 1 < n:
            i += 3 if (text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n") else 2
            continue
        if ch in {"u", "U"} and _is_url_start(text, i):
            i = _skip_url_token(text, i)
            continue
        if ch in {"(", "[", "{"}:
            depth += 1
        elif ch in {")", "]", "}"}:
            if depth > 0:
                depth -= 1
        elif ch == ";" and depth == 0:
            raise CompileError(f"Forbidden CSS delimiter ';' in {label}.")
        i += 1


def _is_unsafe_ident_char(ch: str) -> bool:
    code = ord(ch)
    return (
        ch.isspace()
        or code < 0x20
        or 0x7F <= code <= 0x9F
        or 0xD800 <= code <= 0xDFFF
        or 0x202A <= code <= 0x202E
        or 0x2066 <= code <= 0x2069
        or code == 0xFEFF
    )


def _is_dash_digit_ident(name: str) -> bool:
    return len(name) >= 2 and name[0] == "-" and name[1].isascii() and name[1].isdigit()


def _validate_wrapper_header(header: str) -> None:
    _validate_safe_css_fragment(header, label="at-rule wrapper", check_structure=True)
    _validate_no_block_delims(header, label="at-rule wrapper", allow_url=True)
    if not _has_non_comment_content(header):
        raise CompileError(f"Empty or comment-only at-rule wrapper: {header!r}.")


def _validate_layer_name(name: str) -> None:
    _validate_safe_css_fragment(name, label="layer name")
    if not name or not name.strip():
        raise CompileError("Layer name must not be empty.")
    if any(_is_unsafe_ident_char(ch) for ch in name):
        raise CompileError(f"Unsafe character in layer name: {name!r}.")
    if _LAYER_NAME_RE.fullmatch(name) is None or any(
        seg == "-" or _is_dash_digit_ident(seg) for seg in name.split(".")
    ):
        raise CompileError(f"Invalid CSS layer name: {name!r}.")


def _validate_keyframes_name(name: str) -> None:
    _validate_safe_css_fragment(name, label="@keyframes name")
    if not name or not name.strip():
        raise CompileError("@keyframes name must not be empty.")
    if any(_is_unsafe_ident_char(ch) for ch in name):
        raise CompileError(f"Unsafe character in @keyframes name: {name!r}.")
    if name == "-" or _is_dash_digit_ident(name) or _KEYFRAMES_NAME_RE.fullmatch(name) is None:
        raise CompileError(f"Invalid @keyframes name: {name!r}.")


def _validate_property_name(prop: str) -> None:
    _validate_safe_css_fragment(prop, label="CSS property", check_structure=True)
    if not prop:
        raise CompileError("CSS property name must not be empty.")
    if prop[0].isdigit() or _is_dash_digit_ident(prop) or prop.endswith("\\"):
        raise CompileError(f"Invalid CSS property name: {prop!r}.")
    if any(_is_unsafe_ident_char(ch) or ch in _PROPERTY_FORBIDDEN_CHARS for ch in prop):
        raise CompileError(f"Invalid CSS property name: {prop!r}.")


def _scan_output_for_html_breakout(css_text: str) -> None:
    if "\x00" in css_text:
        raise CompileError("Unsafe null byte in emitted CSS.")
    lower = css_text.lower()
    if "</style" in lower or "<script" in lower or "</script" in lower:
        raise CompileError("Unsafe HTML breakout sequence in emitted CSS.")


def _neutralize_comment_text(text: str) -> str:
    if "\x00" in text:
        raise CompileError("Unsafe null byte in CSS comment.")
    if _has_unpaired_surrogate(text):
        raise CompileError("Unsafe unpaired UTF-16 surrogate in CSS comment.")
    return _COMMENT_BREAKOUT_RE.sub(r"<\\/", text)


def _is_raw_comment(rule: ResolvedRule) -> bool:
    if rule.raw_css is None or rule.selector:
        return False
    stripped = rule.raw_css.strip()
    if len(stripped) < 4 or not stripped.startswith("/*") or not stripped.endswith("*/"):
        return False
    return stripped.find("*/", 2) == len(stripped) - 2


def _is_empty_important_banner(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 5 or not stripped.startswith("/*!") or not stripped.endswith("*/"):
        return False
    return stripped.find("*/", 3) == len(stripped) - 2 and not stripped[3:-2].strip()


def _escape_import_target(target: str) -> str:
    out: list[str] = []
    for ch in target:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\a ")
        elif ch == "\r":
            out.append("\\d ")
        elif ch == "\f":
            out.append("\\c ")
        elif ch == "\x00" or 0xD800 <= ord(ch) <= 0xDFFF:
            out.append("\ufffd")
        elif ch == "<":
            out.append("\\3c ")
        else:
            out.append(ch)
    return "".join(out)


def _format_import_directive(imp: ImportDirective, *, minify: bool) -> str:
    parts = [f'@import "{_escape_import_target(imp.target)}"']
    layer_opt = imp.options.get("layer")
    if layer_opt is True:
        parts.append("layer")
    elif isinstance(layer_opt, str):
        _validate_layer_name(layer_opt)
        parts.append(f"layer({layer_opt})")
    supports_opt = imp.options.get("supports")
    if isinstance(supports_opt, str):
        _validate_safe_css_fragment(
            supports_opt, label="@import supports option", check_structure=True
        )
        _validate_no_block_delims(supports_opt, label="@import supports option", allow_url=True)
        parts.append(f"supports({supports_opt})")
    media_opt = imp.options.get("media")
    if isinstance(media_opt, str):
        _validate_safe_css_fragment(media_opt, label="@import media option", check_structure=True)
        _validate_no_block_delims(media_opt, label="@import media option", allow_url=True)
        parts.append(media_opt)
    rendered = " ".join(parts) + ";"
    return _minify_css(rendered) if minify else rendered


def _skip_quoted(text: str, start: int) -> int:
    stop, _closed = _find_quoted_end(text, start)
    return stop


def _skip_url_token(text: str, start: int) -> int:
    n = len(text)
    i = start + 4
    while i < n and text[i] in _WS_CHARS:
        i += 1
    if i < n and text[i] in {'"', "'"}:
        i = _skip_quoted(text, i)
        while i < n and text[i] in _WS_CHARS:
            i += 1
        if i < n and text[i] == ")":
            return i + 1
        return i
    depth = 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 3 if (text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n") else 2
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end == -1:
                return n
            i = end + 2
            continue
        if ch in {'"', "'"}:
            i = _skip_quoted(text, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _is_url_start(text: str, idx: int) -> bool:
    if idx + 4 > len(text):
        return False
    if text[idx : idx + 4].lower() != "url(":
        return False
    return idx == 0 or text[idx - 1] not in _IDENT_CONT_CHARS


def _tokenize_css(css: str) -> list[_CssToken]:
    tokens: list[_CssToken] = []
    n = len(css)
    i = 0
    while i < n:
        ch = css[i]
        if ch in _WS_CHARS:
            j = i + 1
            while j < n and css[j] in _WS_CHARS:
                j += 1
            tokens.append(_CssToken("ws", css[i:j]))
            i = j
            continue
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            stop = n if end == -1 else end + 2
            tokens.append(_CssToken("comment", css[i:stop]))
            i = stop
            continue
        if ch in {'"', "'"}:
            stop = _skip_quoted(css, i)
            tokens.append(_CssToken("string", css[i:stop]))
            i = stop
            continue
        if ch in {"u", "U"} and _is_url_start(css, i):
            stop = _skip_url_token(css, i)
            tokens.append(_CssToken("url", css[i:stop]))
            i = stop
            continue
        if ch == "\\" and i + 1 < n:
            if css[i + 1] in _HEX_CHARS:
                j = i + 1
                count = 0
                while j < n and count < 6 and css[j] in _HEX_CHARS:
                    j += 1
                    count += 1
                if j < n and css[j] in _WS_CHARS:
                    hex_part = css[i:j]
                    j += 2 if (css[j] == "\r" and j + 1 < n and css[j + 1] == "\n") else 1
                    tokens.append(_CssToken("escape", f"{hex_part} "))
                else:
                    tokens.append(_CssToken("escape", css[i:j]))
                i = j
            else:
                tokens.append(_CssToken("escape", css[i : i + 2]))
                i += 2
            continue
        if ch in _DELIM_CHARS:
            tokens.append(_CssToken("delim", ch))
            i += 1
            continue
        j = i + 1
        while j < n:
            cj = css[j]
            if cj in _WS_CHARS or cj in _DELIM_CHARS or cj in {'"', "'", "\\"}:
                break
            if cj == "/" and j + 1 < n and css[j + 1] == "*":
                break
            if cj in {"u", "U"} and _is_url_start(css, j):
                break
            j += 1
        tokens.append(_CssToken("word", css[i:j]))
        i = j
    return tokens


def _shorten_leading_zero(word: str) -> str:
    match = _LEADING_ZERO_DECIMAL_RE.fullmatch(word)
    if match is None:
        return word
    sign, frac, unit = match.groups()
    return f"{sign}.{frac}{unit}"


def _compute_segment_modes(tokens: list[_CssToken]) -> list[bool]:
    """Return per-token boolean: True when segment is a declaration (ends at ';' or '}')."""
    count = len(tokens)
    modes = [False] * count
    next_struct = ""
    for i in range(count - 1, -1, -1):
        tok = tokens[i]
        if tok.kind == "delim" and tok.text in {"{", ";", "}"}:
            next_struct = tok.text
        modes[i] = next_struct in {";", "}"}
    return modes


def _is_custom_prop_empty_after_colon(
    tokens: list[_CssToken],
    colon_idx: int,
) -> bool:
    """Return True if ``colon_idx`` follows a custom property name with an empty value."""
    # Find non-ws/non-comment token immediately before colon.
    j = colon_idx - 1
    while j >= 0 and tokens[j].kind in {"ws", "comment"}:
        j -= 1
    if j < 0 or tokens[j].kind != "word" or not tokens[j].text.startswith("--"):
        return False
    # Must be at declaration start (beginning, '{', ';', or '}' after nested block).
    k = j - 1
    while k >= 0 and tokens[k].kind in {"ws", "comment"}:
        k -= 1
    if k >= 0 and not (tokens[k].kind == "delim" and tokens[k].text in {"{", ";", "}"}):
        return False
    # Check that nothing non-ws/non-comment follows before ';' or '}'.
    m = colon_idx + 1
    while m < len(tokens) and tokens[m].kind in {"ws", "comment"}:
        m += 1
    return m < len(tokens) and tokens[m].kind == "delim" and tokens[m].text in {";", "}"}


def _needs_comment_separator(
    prev_tok: _CssToken | None,
    next_tok: _CssToken | None,
    *,
    in_decl: bool,
) -> bool:
    if prev_tok is None or next_tok is None:
        return False
    if prev_tok.kind == "comment":
        return False
    if next_tok.kind == "comment":
        return _is_unterminated_hex_escape(prev_tok)
    if prev_tok.kind == "delim":
        if prev_tok.text == ":" and next_tok.kind == "delim" and next_tok.text == ":":
            return True
        if prev_tok.text == ")":
            if next_tok.kind == "delim":
                return next_tok.text == "("
            if in_decl:
                return True
            return next_tok.kind != "word" or next_tok.text[0] not in {".", "#", "[", "]"}
        return False
    if next_tok.kind == "delim":
        return next_tok.text == "("
    if (
        prev_tok.kind == "escape"
        and not in_decl
        and next_tok.kind == "word"
        and next_tok.text[0] in {".", "#", "["}
    ):
        return False
    if not in_decl and prev_tok.kind == "word" and next_tok.kind == "word":
        nxt_ch = next_tok.text[0]
        prev_ch = prev_tok.text[-1]
        if prev_ch in {"+", "-"} and (
            (nxt_ch.isascii() and nxt_ch.isdigit())
            or (
                nxt_ch == "."
                and len(next_tok.text) > 1
                and next_tok.text[1].isascii()
                and next_tok.text[1].isdigit()
            )
        ):
            return True
        if nxt_ch in {".", "#", "[", "]", ">", "+", "~", "=", ":"}:
            return False
        if prev_ch in {">", "+", "~", "="}:
            return False
    return True


def _can_emit_ws_before(
    prev_tok: _CssToken | None,
    prev_non_cmt: _CssToken | None,
    cmt_has_leading_ws: bool,
    excluded_delims: frozenset[str],
) -> bool:
    if prev_tok is None:
        return False
    if prev_tok.kind == "comment":
        return (
            not cmt_has_leading_ws
            and prev_non_cmt is not None
            and not (prev_non_cmt.kind == "delim" and prev_non_cmt.text in excluded_delims)
        )
    return not (prev_tok.kind == "delim" and prev_tok.text in excluded_delims)


def _is_hex_escape(tok: _CssToken | None) -> bool:
    return (
        tok is not None
        and tok.kind == "escape"
        and len(tok.text) >= 2
        and tok.text[1] in _HEX_CHARS
    )


def _is_unterminated_hex_escape(tok: _CssToken | None) -> bool:
    return _is_hex_escape(tok) and tok is not None and not tok.text.endswith(" ")


_WS_EXCLUDE_STD = frozenset("{};:,")
_WS_EXCLUDE_WITH_OPEN = frozenset("{};:,(")
_WS_EXCLUDE_WITH_CLOSE = frozenset("{};:,)")
_WS_EXCLUDE_WITH_CLOSE_SEL = frozenset("{};,)")
_WS_EXCLUDE_COLON = frozenset("{};,:")
_ESCAPE_TRIM_DELIMS = frozenset("{};,)")


def _minify_css(css: str) -> str:
    """Minify CSS in O(n) while preserving strings, URLs, escapes, calc(), and /*! banners."""
    tokens = _tokenize_css(css)
    if not tokens:
        return ""
    is_decl = _compute_segment_modes(tokens)

    # Precompute next significant (non-ws, non-stripped-comment) token index.
    n = len(tokens)
    kept_flags = [False] * n
    for i, tok in enumerate(tokens):
        if tok.kind == "ws":
            continue
        if tok.kind == "comment":
            if tok.text.startswith("/*!") and not _is_empty_important_banner(tok.text):
                kept_flags[i] = True
            continue
        kept_flags[i] = True

    next_sig = [-1] * n
    next_non_cmt = [-1] * n
    chain_has_trailing_ws = [False] * n
    last_sig = -1
    last_non_cmt = -1
    saw_ws_since_non_cmt = False
    trailing_ws_after_chain = False
    for i in range(n - 1, -1, -1):
        next_sig[i] = last_sig
        next_non_cmt[i] = last_non_cmt
        chain_has_trailing_ws[i] = trailing_ws_after_chain
        tok = tokens[i]
        if tok.kind == "ws":
            saw_ws_since_non_cmt = True
        elif kept_flags[i]:
            if tok.kind == "comment":
                if last_sig == last_non_cmt:
                    trailing_ws_after_chain = saw_ws_since_non_cmt
                chain_has_trailing_ws[i] = trailing_ws_after_chain
            else:
                last_non_cmt = i
                saw_ws_since_non_cmt = False
                trailing_ws_after_chain = False
            last_sig = i

    out: list[str] = []
    pending_ws = False
    prev_tok: _CssToken | None = None
    prev_non_cmt: _CssToken | None = None
    cmt_has_leading_ws = False

    for i, tok in enumerate(tokens):
        if tok.kind == "ws":
            if prev_tok is not None:
                pending_ws = True
            continue
        if tok.kind == "comment":
            nxt_idx = next_sig[i]
            nxt_tok = tokens[nxt_idx] if nxt_idx != -1 else None
            nxt_nc_idx = next_non_cmt[i]
            nxt_nc_tok = tokens[nxt_nc_idx] if nxt_nc_idx != -1 else None
            if tok.text.startswith("/*!") and not _is_empty_important_banner(tok.text):
                emitted_ws = False
                exclude_close = _WS_EXCLUDE_WITH_CLOSE if is_decl[i] else _WS_EXCLUDE_WITH_CLOSE_SEL
                if (
                    pending_ws
                    and prev_tok is not None
                    and prev_non_cmt is not None
                    and not (
                        prev_non_cmt.kind == "delim" and prev_non_cmt.text in _WS_EXCLUDE_WITH_OPEN
                    )
                    and nxt_nc_tok is not None
                    and not (nxt_nc_tok.kind == "delim" and nxt_nc_tok.text in exclude_close)
                    and (
                        prev_tok.kind != "comment"
                        or (not cmt_has_leading_ws and not chain_has_trailing_ws[i])
                    )
                ):
                    out.append("  " if _is_unterminated_hex_escape(prev_tok) else " ")
                    emitted_ws = True
                out.append(_neutralize_comment_text(tok.text))
                pending_ws = False
                if prev_tok is None or prev_tok.kind != "comment":
                    cmt_has_leading_ws = emitted_ws
                else:
                    cmt_has_leading_ws = cmt_has_leading_ws or emitted_ws
                prev_tok = tok
            elif _needs_comment_separator(prev_tok, nxt_tok, in_decl=is_decl[i]):
                pending_ws = True
            continue

        nxt_idx = next_sig[i]
        nxt_tok = tokens[nxt_idx] if nxt_idx != -1 else None

        if tok.kind == "delim":
            ch = tok.text
            if ch in {"{", "}", ";", ","}:
                if ch == "}":
                    while out and out[-1] == ";":
                        out.pop()
                pending_ws = False
                out.append(ch)
                prev_tok = tok
                prev_non_cmt = tok
                cmt_has_leading_ws = False
                continue
            if ch == ":":
                if (
                    prev_non_cmt is not None
                    and prev_non_cmt.kind == "delim"
                    and prev_non_cmt.text == ":"
                ):
                    if pending_ws:
                        out.append(" ")
                elif is_decl[i]:
                    pending_ws = False
                elif pending_ws and _can_emit_ws_before(
                    prev_tok, prev_non_cmt, cmt_has_leading_ws, _WS_EXCLUDE_COLON
                ):
                    out.append("  " if _is_unterminated_hex_escape(prev_tok) else " ")
                pending_ws = False
                out.append(":")
                if is_decl[i] and _is_custom_prop_empty_after_colon(tokens, i):
                    out.append(" ")
                prev_tok = tok
                prev_non_cmt = tok
                cmt_has_leading_ws = False
                continue
            # '(' or ')': keep pending_ws except after hex escape before ')' for idempotence.
            if ch == ")" and _is_hex_escape(prev_tok):
                pending_ws = False
            elif pending_ws and _can_emit_ws_before(
                prev_tok, prev_non_cmt, cmt_has_leading_ws, _WS_EXCLUDE_STD
            ):
                out.append("  " if _is_unterminated_hex_escape(prev_tok) else " ")
            pending_ws = False
            out.append(ch)
            prev_tok = tok
            prev_non_cmt = tok
            cmt_has_leading_ws = False
            continue

        emitted_ws = False
        if pending_ws and _can_emit_ws_before(
            prev_tok, prev_non_cmt, cmt_has_leading_ws, _WS_EXCLUDE_STD
        ):
            out.append("  " if _is_unterminated_hex_escape(prev_tok) else " ")
            emitted_ws = True
        pending_ws = False

        if tok.kind == "word":
            if prev_tok is not None and prev_tok.kind == "escape" and not emitted_ws:
                out.append(tok.text)
            else:
                out.append(_shorten_leading_zero(tok.text))
        elif (
            tok.kind == "escape"
            and len(tok.text) > 2
            and tok.text[1] in _HEX_CHARS
            and tok.text.endswith(" ")
            and nxt_tok is not None
            and nxt_tok.kind == "delim"
            and nxt_tok.text in _ESCAPE_TRIM_DELIMS
        ):
            out.append(tok.text[:-1])
        else:
            out.append(tok.text)
        prev_tok = tok
        prev_non_cmt = tok
        cmt_has_leading_ws = False

    return "".join(out)


def _normalize_wrapper_key(header: str) -> str:
    minified = _minify_css(header.strip())
    tokens = _tokenize_css(minified)
    if not tokens:
        return ""
    out: list[str] = []
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if tok.kind == "ws":
            prev_tok = tokens[i - 1] if i > 0 else None
            next_tok = tokens[i + 1] if i + 1 < n else None
            if prev_tok is not None and prev_tok.kind == "delim" and prev_tok.text == "(":
                continue
            if next_tok is not None and next_tok.kind == "delim" and next_tok.text == ")":
                continue
            out.append(" ")
        else:
            out.append(tok.text)
    return "".join(out).strip()


def _group_contiguous_iterative(
    root_items: list[ResolvedRule],
) -> list[_GroupedItem]:
    """Iteratively build nested ``_WrapperGroup`` trees without recursion or slice copies."""

    class _Frame:
        __slots__ = ("depth", "header", "items", "out", "pos")

        def __init__(
            self,
            header: str | None,
            items: list[ResolvedRule],
            depth: int,
        ) -> None:
            self.header = header
            self.items = items
            self.depth = depth
            self.out: list[_GroupedItem] = []
            self.pos = 0

    root_frame = _Frame(None, root_items, 0)
    stack: list[_Frame] = [root_frame]
    while stack:
        frame = stack[-1]
        if frame.pos >= len(frame.items):
            stack.pop()
            if stack and frame.header is not None:
                stack[-1].out.append(_WrapperGroup(header=frame.header, items=tuple(frame.out)))
            continue
        rule = frame.items[frame.pos]
        depth = frame.depth
        if depth >= len(rule.wrappers):
            frame.out.append(rule)
            frame.pos += 1
            continue
        header = rule.wrappers[depth].strip()
        _validate_wrapper_header(header)
        key = _normalize_wrapper_key(header)
        inner: list[ResolvedRule] = [rule]
        j = frame.pos + 1
        while j < len(frame.items):
            next_rule = frame.items[j]
            if depth >= len(next_rule.wrappers):
                break
            next_header = next_rule.wrappers[depth].strip()
            _validate_wrapper_header(next_header)
            if _normalize_wrapper_key(next_header) != key:
                break
            inner.append(next_rule)
            j += 1
        frame.pos = j
        stack.append(_Frame(header, inner, depth + 1))
    return root_frame.out


_MATH_FN_NAMES = frozenset(
    {
        "calc",
        "min",
        "max",
        "clamp",
        "round",
        "mod",
        "rem",
        "abs",
        "sign",
        "pow",
        "sqrt",
        "hypot",
        "log",
        "exp",
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "atan2",
    }
)
_MATH_FN_PREFIXES = tuple(f"{name}(" for name in _MATH_FN_NAMES)
_MATH_CONSTANTS = frozenset({"e", "pi", "infinity", "nan"})
_MATH_OP_STOP_PREV = frozenset({"", "(", ",", "+", "-", "*", "/"})


def _is_math_ident_letter(ch: str) -> bool:
    return "A" <= ch <= "Z" or "a" <= ch <= "z" or ord(ch) >= 0x80


def _is_math_ident_char(ch: str) -> bool:
    return _is_math_ident_letter(ch) or "0" <= ch <= "9" or ch in {"-", "_"}


def _is_hyphenated_non_math_fn_at(value: str, idx: int) -> int:
    """Return index of ``(`` if ``value[idx:]`` starts a dashed or vendor-prefixed function."""
    n = len(value)
    if idx + 1 >= n or value[idx] != "-":
        return -1
    nxt = value[idx + 1]
    if not (_is_math_ident_letter(nxt) or nxt in {"-", "_"}):
        return -1
    end = idx + 2
    has_inner_dash = nxt == "-"
    has_non_dash = nxt != "-"
    while end < n:
        c = value[end]
        if _is_math_ident_letter(c) or "0" <= c <= "9" or c == "_":
            has_non_dash = True
            end += 1
        elif c == "-":
            has_inner_dash = True
            end += 1
        else:
            break
    if has_inner_dash and has_non_dash and end < n and value[end] == "(":
        return end
    return -1


def _is_math_binary_lhs(
    value: str,
    prev_idx: int,
    op_idx: int,
    *,
    ident_start: int = 0,
) -> bool:
    if prev_idx < 0:
        return False
    ch = value[prev_idx]
    if ch in _MATH_OP_STOP_PREV:
        return False
    if ch in {")", "%"} or ("0" <= ch <= "9"):
        return True
    if not _is_math_ident_letter(ch):
        return False
    # Scan back over trailing ident letters (ASCII + non-ASCII) to distinguish
    # dimensions (1px), CSS Values 4 math constants (e, pi, infinity, NaN),
    # idents (foo-bar, é-e, foo-e), and scientific notation exponents (1e-2).
    start = prev_idx
    while start > 0 and _is_math_ident_letter(value[start - 1]):
        start -= 1
    letters = value[start : prev_idx + 1]
    if start == 0 or not ("0" <= value[start - 1] <= "9"):
        if letters.lower() not in _MATH_CONSTANTS:
            return False
        # Accept constants only when they stand alone at the start of their ident
        # token or follow a single unary "-" at token start (rejecting foo-e,
        # --e, é-e, my_pi, and foo\ e even across whitespace or comments).
        return start == ident_start or (start == ident_start + 1 and value[start - 1] == "-")
    return not (
        letters in {"e", "E"}
        and prev_idx + 1 == op_idx
        and op_idx + 1 < len(value)
        and "0" <= value[op_idx + 1] <= "9"
    )


def _normalize_math_fn_spacing(value: str) -> str:
    """Insert required spaces around binary ``+``/``-`` inside CSS math functions."""
    if "(" not in value or ("+" not in value and "-" not in value):
        return value
    lower = value.lower()
    if not any(prefix in lower for prefix in _MATH_FN_PREFIXES):
        return value

    out: list[str] = []
    math_stack: list[bool] = []
    n = len(value)
    i = 0
    in_quote: str | None = None
    prev_sig_idx = -1
    prev_sig_ident_start = 0
    ident_start = 0
    after_comment = False
    changed = False

    while i < n:
        ch = value[i]
        if in_quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(value[i + 1])
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
                ident_start = i + 1
            i += 1
            continue
        if ch in {'"', "'"}:
            in_quote = ch
            out.append(ch)
            prev_sig_idx = -1
            after_comment = False
            i += 1
            continue
        if ch == "/" and i + 1 < n and value[i + 1] == "*":
            end = value.find("*/", i + 2)
            if end == -1:
                out.append(value[i:])
                break
            out.append(value[i : end + 2])
            i = end + 2
            ident_start = i
            after_comment = True
            continue
        if ch == "\\" and i + 1 < n:
            after_comment = False
            prev_sig_idx = i
            prev_sig_ident_start = ident_start
            if value[i + 1] == "\r" and i + 2 < n and value[i + 2] == "\n":
                out.append(value[i : i + 3])
                i += 3
                ident_start = i
            elif value[i + 1] in {"\r", "\n", "\f"}:
                out.append(value[i : i + 2])
                i += 2
                ident_start = i
            else:
                out.append(value[i : i + 2])
                i += 2
            continue
        was_after_comment = after_comment
        after_comment = False
        if ch == "(":
            ident = value[ident_start:i].lower()
            tail = ident.lstrip("-")
            if not tail or (len(tail) % 2 == 0 and not tail.strip("\\")):
                math_stack.append(math_stack[-1] if math_stack else False)
            elif ident in _MATH_FN_NAMES or (
                len(ident) > 1 and ident[0] == "-" and ident[1:] in _MATH_FN_NAMES
            ):
                math_stack.append(True)
            else:
                math_stack.append(False)
            out.append(ch)
            prev_sig_idx = i
            ident_start = i + 1
            prev_sig_ident_start = ident_start
            i += 1
            continue
        if ch == ")":
            if math_stack:
                math_stack.pop()
            out.append(ch)
            prev_sig_idx = i
            ident_start = i + 1
            prev_sig_ident_start = ident_start
            i += 1
            continue
        if (
            ch == "-"
            and ident_start == i
            and (
                i == 0
                or value[i - 1] in _WS_CHARS
                or value[i - 1] in _MATH_OP_STOP_PREV
                or was_after_comment
            )
        ):
            fn_end = _is_hyphenated_non_math_fn_at(value, i)
            if fn_end != -1:
                out.append(value[i:fn_end])
                prev_sig_idx = fn_end - 1
                prev_sig_ident_start = i
                i = fn_end
                continue
        if (
            ch in {"+", "-"}
            and math_stack
            and math_stack[-1]
            and _is_math_binary_lhs(
                value,
                prev_sig_idx,
                i,
                ident_start=prev_sig_ident_start,
            )
        ):
            if out and out[-1][-1] not in _WS_CHARS:
                out.append(" ")
                changed = True
            out.append(ch)
            if i + 1 < n and value[i + 1] not in _WS_CHARS and value[i + 1] not in {")", ","}:
                out.append(" ")
                changed = True
            prev_sig_idx = i
            prev_sig_ident_start = ident_start
            ident_start = i + 1
            i += 1
            continue
        out.append(ch)
        if ch not in _WS_CHARS:
            prev_sig_idx = i
            prev_sig_ident_start = ident_start
        if not _is_math_ident_char(ch):
            ident_start = i + 1
        i += 1

    return "".join(out) if changed else value


def _render_declaration(prop: str, value: str, *, indent: str, minify: bool) -> str:
    _validate_property_name(prop)
    _validate_safe_css_fragment(value, label="CSS declaration value", check_structure=True)
    _validate_no_top_level_semi(value, label="CSS declaration value")
    normalized = _normalize_math_fn_spacing(value)
    if minify:
        minified = _minify_css(f"{prop}: {normalized};")
        return minified[:-1] if minified.endswith(";") else minified
    return f"{indent}{prop}: {normalized};"


def _analyze_raw_css_fragment(raw_text: str) -> tuple[bool, bool, bool]:
    """Return ``(is_decl_fragment, needs_leading_semi, ends_open_decl)`` for ``raw_css``."""
    tokens = _tokenize_css(raw_text)
    brace_depth = 0
    saw_top_brace = False
    saw_top_colon = False
    last_sig: _CssToken | None = None
    for tok in tokens:
        if tok.kind in {"ws", "comment"}:
            continue
        if tok.kind == "delim":
            if tok.text == "{":
                if brace_depth == 0:
                    saw_top_brace = True
                brace_depth += 1
            elif tok.text == "}" and brace_depth > 0:
                brace_depth -= 1
            elif tok.text == ":" and brace_depth == 0:
                saw_top_colon = True
        last_sig = tok
    if last_sig is None:
        return (False, False, False)
    terminated = last_sig.kind == "delim" and last_sig.text in {"}", ";"}
    if terminated:
        return (False, True, False)
    is_decl_fragment = not saw_top_brace and saw_top_colon
    return (is_decl_fragment, True, True)


def _render_child_rule_iterative(
    root_rule: ResolvedRule,
    *,
    root_indent: int,
    minify: bool,
    budget: _Budget,
    root_already_unwrapped: bool = False,
) -> str:
    """Render a ``ResolvedRule`` tree iteratively by streaming into a flat output buffer."""
    out: list[str] = []
    # Memo stores (start_idx, end_idx, byte_size, needs_leading_semi, ends_open_decl).
    # Transparent nodes entered under minify+pending_semi render into a fresh child state
    # with a reserved ``sep_slot`` before ``out_start`` so memos never bake caller ';'.
    local_memo: dict[tuple[int, int, bool, bool], tuple[int, int, int, bool, bool]] = {}
    on_stack: set[int] = set()

    def _emit_raw(chunk: str) -> None:
        if chunk:
            budget.charge(len(chunk))
            out.append(chunk)

    class _BlockState:
        __slots__ = ("has_content", "pending_semi")

        def __init__(self) -> None:
            self.has_content = False
            self.pending_semi = False

    class _NodeFrame:
        __slots__ = (
            "block_state",
            "bytes_start",
            "close_chunks",
            "ends_open",
            "indent",
            "inner_indent",
            "is_root",
            "item_idx",
            "memo_key",
            "needs_semi",
            "node",
            "open_emitted",
            "out_start",
            "outer_block_state",
            "parent_frame",
            "pending_items",
            "phase",
            "sep_slot",
            "wrappers",
        )

        def __init__(
            self,
            node: ResolvedRule,
            indent: int,
            *,
            is_root: bool,
            wrappers: tuple[str, ...],
            block_state: _BlockState,
            parent_frame: _NodeFrame | _WrapperFrame | None,
        ) -> None:
            self.node = node
            self.indent = indent
            self.inner_indent = indent
            self.is_root = is_root
            self.wrappers = wrappers
            self.block_state = block_state
            self.outer_block_state = block_state
            self.parent_frame = parent_frame
            self.pending_items: list[_GroupedItem] = []
            self.item_idx = 0
            self.phase = 0
            self.open_emitted = False
            self.close_chunks: list[str] = []
            self.memo_key = (id(node), indent, minify, bool(wrappers))
            self.out_start = -1
            self.bytes_start = 0
            self.needs_semi = False
            self.ends_open = False
            self.sep_slot = -1

    class _WrapperFrame:
        __slots__ = (
            "block_state",
            "close_chunk",
            "group",
            "indent",
            "item_idx",
            "open_emitted",
            "parent_block",
            "parent_frame",
        )

        def __init__(
            self,
            group: _WrapperGroup,
            indent: int,
            *,
            parent_block: _BlockState,
            parent_frame: _NodeFrame | _WrapperFrame | None,
        ) -> None:
            self.group = group
            self.indent = indent
            self.item_idx = 0
            self.block_state = _BlockState()
            self.parent_block = parent_block
            self.parent_frame = parent_frame
            self.open_emitted = False
            self.close_chunk = ""

    def _propagate_start(
        frame: _NodeFrame | _WrapperFrame | None,
        out_start: int,
        bytes_start: int,
    ) -> None:
        cur = frame
        while cur is not None:
            if cur.open_emitted:
                break
            if isinstance(cur, _NodeFrame):
                if cur.out_start != -1:
                    break
                cur.out_start = out_start
                cur.bytes_start = bytes_start
            cur = cur.parent_frame

    def _note_parent_state(
        frame: _NodeFrame | _WrapperFrame | None,
        needs_semi: bool,
        ends_open: bool,
    ) -> None:
        if not needs_semi:
            return
        cur = frame
        while cur is not None:
            if cur.open_emitted:
                break
            if isinstance(cur, _NodeFrame):
                cur.needs_semi = True
                cur.ends_open = ends_open
            cur = cur.parent_frame

    def _open_wrapper_frame(wf: _WrapperFrame) -> None:
        if wf.open_emitted:
            return
        _ensure_wrappers_open(wf.parent_frame)
        if minify:
            if wf.parent_block.pending_semi:
                _emit_raw(";")
                wf.parent_block.pending_semi = False
        elif wf.parent_block.has_content:
            _emit_raw("\n")
        _propagate_start(wf.parent_frame, len(out), budget.emitted_bytes)
        wf.parent_block.has_content = True
        _note_parent_state(wf.parent_frame, True, False)
        if minify:
            hdr = _minify_css(wf.group.header)
            _emit_raw(f"{hdr}{{")
            wf.close_chunk = "}"
        else:
            pad = "  " * wf.indent
            _emit_raw(f"{pad}{wf.group.header} {{")
            wf.block_state.has_content = True
            wf.close_chunk = f"\n{pad}}}"
        wf.open_emitted = True

    def _ensure_wrappers_open(frame: _NodeFrame | _WrapperFrame | None) -> None:
        pending: list[_WrapperFrame] = []
        cur = frame
        while cur is not None:
            if isinstance(cur, _WrapperFrame):
                if cur.open_emitted:
                    break
                pending.append(cur)
            elif cur.open_emitted:
                break
            cur = cur.parent_frame
        for wf in reversed(pending):
            _open_wrapper_frame(wf)

    def _prepare_emit(
        target_block: _BlockState,
        owner: _NodeFrame | _WrapperFrame | None,
        needs_semi: bool,
    ) -> None:
        _ensure_wrappers_open(owner)
        if minify:
            if needs_semi and target_block.pending_semi:
                _emit_raw(";")
                target_block.pending_semi = False
        elif target_block.has_content:
            _emit_raw("\n")
        _propagate_start(owner, len(out), budget.emitted_bytes)
        target_block.has_content = True

    def _update_after_emit(
        target_block: _BlockState,
        needs_semi: bool,
        ends_open: bool,
    ) -> None:
        if minify and needs_semi:
            target_block.pending_semi = ends_open

    root_block = _BlockState()
    root_wrappers = () if root_already_unwrapped else root_rule.wrappers
    stack: list[_NodeFrame | _WrapperFrame] = [
        _NodeFrame(
            root_rule,
            root_indent,
            is_root=True,
            wrappers=root_wrappers,
            block_state=root_block,
            parent_frame=None,
        )
    ]

    while stack:
        top = stack[-1]
        if isinstance(top, _WrapperFrame):
            if top.item_idx == 0 and not minify and not top.open_emitted:
                _open_wrapper_frame(top)
            if top.item_idx >= len(top.group.items):
                stack.pop()
                if top.open_emitted:
                    _emit_raw(top.close_chunk)
                    _update_after_emit(top.parent_block, True, False)
                continue
            item = top.group.items[top.item_idx]
            top.item_idx += 1
            if isinstance(item, _WrapperGroup):
                stack.append(
                    _WrapperFrame(
                        item,
                        top.indent + 1,
                        parent_block=top.block_state,
                        parent_frame=top,
                    )
                )
            else:
                stack.append(
                    _NodeFrame(
                        item,
                        top.indent + 1,
                        is_root=False,
                        wrappers=(),
                        block_state=top.block_state,
                        parent_frame=top,
                    )
                )
            continue

        # _NodeFrame
        node = top.node
        node_id = id(node)
        if top.phase == 0:
            if not top.is_root and top.memo_key in local_memo:
                s_idx, e_idx, byte_size, c_needs_semi, c_ends_open = local_memo[top.memo_key]
                stack.pop()
                if byte_size > 0:
                    _ensure_wrappers_open(top.parent_frame)
                    budget.charge(byte_size)
                    if minify:
                        if top.block_state.pending_semi and c_needs_semi:
                            _emit_raw(";")
                            top.block_state.pending_semi = False
                    elif top.block_state.has_content:
                        _emit_raw("\n")
                    _propagate_start(top.parent_frame, len(out), budget.emitted_bytes - byte_size)
                    top.block_state.has_content = True
                    out.extend(out[s_idx:e_idx])
                    _update_after_emit(top.block_state, c_needs_semi, c_ends_open)
                    _note_parent_state(top.parent_frame, c_needs_semi, c_ends_open)
                continue
            if node_id in on_stack:
                raise CompileError("Cyclic rule reference detected in ResolvedRule.children.")
            on_stack.add(node_id)
            top.phase = 1

            if node.raw_css is not None:
                for w in top.wrappers:
                    _validate_wrapper_header(w)
                inner_level = top.indent + len(top.wrappers)
                if _is_raw_comment(node):
                    if "\x00" in node.raw_css:
                        raise CompileError("Unsafe null byte in CSS comment.")
                    if _has_unpaired_surrogate(node.raw_css):
                        raise CompileError("Unsafe unpaired UTF-16 surrogate in CSS comment.")
                    if minify and (not node.important or _is_empty_important_banner(node.raw_css)):
                        rendered_raw = ""
                    else:
                        rendered_raw = _neutralize_comment_text(node.raw_css.strip())
                        if not minify and inner_level > 0:
                            pad = "  " * inner_level
                            rendered_raw = "\n".join(
                                f"{pad}{line}" if line else "" for line in rendered_raw.splitlines()
                            )
                    raw_needs_semi = False
                    raw_ends_open = False
                else:
                    _validate_safe_css_fragment(
                        node.raw_css, label="raw CSS rule", check_structure=True
                    )
                    raw_text = node.raw_css.strip()
                    if _has_trailing_unescaped_backslash(raw_text):
                        raise CompileError("Trailing unescaped backslash in raw CSS rule.")
                    is_decl_frag, raw_needs_semi, raw_ends_open = _analyze_raw_css_fragment(
                        raw_text
                    )
                    if minify:
                        if is_decl_frag:
                            minified_raw = _minify_css(f"{raw_text};")
                            rendered_raw = (
                                minified_raw[:-1] if minified_raw.endswith(";") else minified_raw
                            )
                        else:
                            rendered_raw = _minify_css(raw_text)
                    elif inner_level > 0:
                        pad = "  " * inner_level
                        rendered_raw = "\n".join(
                            f"{pad}{line}" if line else "" for line in raw_text.splitlines()
                        )
                    else:
                        rendered_raw = raw_text

                on_stack.remove(node_id)
                stack.pop()
                if rendered_raw:
                    if top.wrappers:
                        _prepare_emit(top.block_state, top, True)
                        close_list: list[str] = []
                        for offset, w in enumerate(top.wrappers):
                            w_hdr = w.strip()
                            if minify:
                                _emit_raw(f"{_minify_css(w_hdr)}{{")
                                close_list.append("}")
                            else:
                                w_pad = "  " * (top.indent + offset)
                                _emit_raw(f"{w_pad}{w_hdr} {{\n")
                                close_list.append(f"\n{w_pad}}}")
                        _emit_raw(rendered_raw)
                        for cl in reversed(close_list):
                            _emit_raw(cl)
                        _update_after_emit(top.block_state, True, False)
                        _note_parent_state(top.parent_frame, True, False)
                        if not top.is_root:
                            p_bytes = budget.emitted_bytes - top.bytes_start
                            if p_bytes <= _MAX_MEMO_ENTRY_BYTES:
                                local_memo[top.memo_key] = (
                                    top.out_start,
                                    len(out),
                                    p_bytes,
                                    True,
                                    False,
                                )
                    else:
                        _prepare_emit(top.block_state, top, raw_needs_semi)
                        _emit_raw(rendered_raw)
                        _update_after_emit(top.block_state, raw_needs_semi, raw_ends_open)
                        _note_parent_state(top.parent_frame, raw_needs_semi, raw_ends_open)
                        if not top.is_root:
                            p_bytes = budget.emitted_bytes - top.bytes_start
                            if p_bytes <= _MAX_MEMO_ENTRY_BYTES:
                                local_memo[top.memo_key] = (
                                    top.out_start,
                                    len(out),
                                    p_bytes,
                                    raw_needs_semi,
                                    raw_ends_open,
                                )
                elif not top.is_root:
                    local_memo[top.memo_key] = (0, 0, 0, False, False)
                continue

            if node.selector:
                _validate_safe_css_fragment(
                    node.selector, label="CSS selector", check_structure=True
                )
                _validate_no_block_delims(node.selector, label="CSS selector")
            for w in top.wrappers:
                _validate_wrapper_header(w)

            inner_indent = top.indent
            if node.selector or top.wrappers:
                inner_indent += 1 if node.selector else 0
                inner_indent += len(top.wrappers)
                parent_block = top.block_state
                _prepare_emit(parent_block, top, True)
                top.open_emitted = True
                close_chunks: list[str] = []
                if node.selector:
                    sel = _minify_selector(node.selector) if minify else node.selector
                    if minify:
                        _emit_raw(f"{sel}{{")
                        close_chunks.append("}")
                    else:
                        pad = "  " * top.indent
                        _emit_raw(f"{pad}{sel} {{")
                        close_chunks.append(f"\n{pad}}}")
                cur_indent = top.indent + (1 if node.selector else 0)
                if top.wrappers:
                    for offset, w in enumerate(top.wrappers):
                        w_hdr = w.strip()
                        if minify:
                            _emit_raw(f"{_minify_css(w_hdr)}{{")
                            close_chunks.append("}")
                        else:
                            w_pad = "  " * (cur_indent + offset)
                            prefix = "\n" if (node.selector or offset > 0) else ""
                            _emit_raw(f"{prefix}{w_pad}{w_hdr} {{")
                            close_chunks.append(f"\n{w_pad}}}")
                top.close_chunks = close_chunks
                child_block = _BlockState()
                if not minify:
                    child_block.has_content = True
            elif minify and not top.is_root and top.block_state.pending_semi:
                # Isolate transparent child so memoized slices never contain caller ';'.
                top.sep_slot = len(out)
                out.append("")
                child_block = _BlockState()
            else:
                child_block = top.block_state

            decl_pad = "" if minify else "  " * inner_indent
            for prop, value in node.declarations:
                rendered_decl = _render_declaration(prop, value, indent=decl_pad, minify=minify)
                if top.open_emitted:
                    _prepare_emit(child_block, None, True)
                else:
                    _prepare_emit(child_block, top, True)
                    top.needs_semi = True
                    top.ends_open = True
                    if top.sep_slot == -1:
                        _note_parent_state(top.parent_frame, True, True)
                _emit_raw(rendered_decl)
                _update_after_emit(child_block, True, True)

            if node.children:
                grouped_children: list[_GroupedItem] = []
                idx = 0
                children = node.children
                while idx < len(children):
                    child = children[idx]
                    if not child.selector and child.raw_css is None and child.wrappers:
                        run: list[ResolvedRule] = [child]
                        j = idx + 1
                        while j < len(children):
                            nxt = children[j]
                            if not nxt.selector and nxt.raw_css is None and nxt.wrappers:
                                run.append(nxt)
                                j += 1
                            else:
                                break
                        grouped_children.extend(_group_contiguous_iterative(run))
                        idx = j
                    else:
                        grouped_children.append(child)
                        idx += 1
                top.pending_items = grouped_children
                top.item_idx = 0
                top.inner_indent = inner_indent
                top.block_state = (
                    child_block if (top.open_emitted or top.sep_slot != -1) else top.block_state
                )
                top.phase = 2
            else:
                top.block_state = (
                    child_block if (top.open_emitted or top.sep_slot != -1) else top.block_state
                )
                top.phase = 3

        if top.phase == 2 and top.item_idx < len(top.pending_items):
            item = top.pending_items[top.item_idx]
            top.item_idx += 1
            if isinstance(item, _WrapperGroup):
                stack.append(
                    _WrapperFrame(
                        item,
                        top.inner_indent,
                        parent_block=top.block_state,
                        parent_frame=top,
                    )
                )
            else:
                stack.append(
                    _NodeFrame(
                        item,
                        top.inner_indent,
                        is_root=False,
                        wrappers=item.wrappers,
                        block_state=top.block_state,
                        parent_frame=top,
                    )
                )
            continue

        # Finalize _NodeFrame
        on_stack.remove(node_id)
        stack.pop()
        if top.open_emitted:
            for cl in reversed(top.close_chunks):
                _emit_raw(cl)
            _update_after_emit(top.outer_block_state, True, False)
            _note_parent_state(top.parent_frame, True, False)
            if not top.is_root:
                p_bytes = budget.emitted_bytes - top.bytes_start
                if p_bytes <= _MAX_MEMO_ENTRY_BYTES:
                    local_memo[top.memo_key] = (top.out_start, len(out), p_bytes, True, False)
        elif not top.is_root:
            if top.out_start == -1:
                local_memo[top.memo_key] = (0, 0, 0, False, False)
            else:
                p_bytes = budget.emitted_bytes - top.bytes_start
                if p_bytes <= _MAX_MEMO_ENTRY_BYTES:
                    local_memo[top.memo_key] = (
                        top.out_start,
                        len(out),
                        p_bytes,
                        top.needs_semi,
                        top.ends_open,
                    )
                if top.sep_slot != -1:
                    top.outer_block_state.has_content = True
                    if top.needs_semi:
                        budget.charge(1)
                        out[top.sep_slot] = ";"
                        top.outer_block_state.pending_semi = top.block_state.pending_semi
                    _note_parent_state(top.parent_frame, top.needs_semi, top.ends_open)

    return "".join(out)


def _minify_selector(selector: str) -> str:
    """Minify a selector while preserving descendant spaces (e.g. `` ::marker``) and escapes."""
    if (
        " " not in selector
        and "\t" not in selector
        and "\n" not in selector
        and "\r" not in selector
        and "\f" not in selector
        and "/*" not in selector
        and "\\" not in selector
        and "0." not in selector
        and "(" not in selector
        and ")" not in selector
        and "'" not in selector
        and '"' not in selector
        and ";" not in selector
        and "{" not in selector
        and "}" not in selector
    ):
        return selector
    return _minify_css(f"{selector}{{}}")[:-2]


def _render_grouped_items(
    items: Sequence[_GroupedItem],
    *,
    indent_level: int,
    minify: bool,
    budget: _Budget,
) -> list[str]:
    """Render top-level grouped items iteratively with exact incremental budget accounting."""
    out_blocks: list[str] = []

    class _GrpFrame:
        __slots__ = ("header", "indent", "items", "parts", "pos")

        def __init__(self, header: str | None, items: Sequence[_GroupedItem], indent: int) -> None:
            self.header = header
            self.items = items
            self.indent = indent
            self.parts: list[str] = []
            self.pos = 0

    root_frame = _GrpFrame(None, items, indent_level)
    stack: list[_GrpFrame] = [root_frame]
    while stack:
        frame = stack[-1]
        if frame.pos >= len(frame.items):
            stack.pop()
            if not stack or frame.header is None:
                out_blocks = frame.parts
            else:
                if minify:
                    if frame.parts:
                        hdr = _minify_css(frame.header)
                        rendered = f"{hdr}{{{''.join(frame.parts)}}}"
                        overhead = len(hdr) + 2
                    else:
                        rendered = ""
                        overhead = 0
                else:
                    pad = "  " * frame.indent
                    body = "\n".join(frame.parts)
                    if body:
                        rendered = f"{pad}{frame.header} {{\n{body}\n{pad}}}"
                        overhead = (
                            len(pad) * 2 + len(frame.header) + 5 + max(len(frame.parts) - 1, 0)
                        )
                    else:
                        rendered = f"{pad}{frame.header} {{\n{pad}}}"
                        overhead = len(rendered)
                if rendered:
                    budget.charge(overhead)
                    stack[-1].parts.append(rendered)
            continue
        item = frame.items[frame.pos]
        frame.pos += 1
        if isinstance(item, _WrapperGroup):
            child_indent = frame.indent if frame.header is None else frame.indent + 1
            stack.append(_GrpFrame(item.header, item.items, child_indent))
        else:
            rule_indent = frame.indent if frame.header is None else frame.indent + 1
            rendered_rule = _render_child_rule_iterative(
                item,
                root_indent=rule_indent,
                minify=minify,
                budget=budget,
                root_already_unwrapped=True,
            )
            if rendered_rule:
                frame.parts.append(rendered_rule)
    return out_blocks


def _render_custom_keyframes(kf: KeyframesBlock, *, minify: bool) -> str:
    _validate_keyframes_name(kf.name)
    if kf.raw_body:
        _validate_safe_css_fragment(kf.raw_body, label="@keyframes body", check_structure=True)
        _validate_no_top_level_semi(kf.raw_body, label="@keyframes body")
    if kf.rules:
        frame_texts: list[str] = []
        for frame in kf.rules:
            _validate_safe_css_fragment(
                frame.selector, label="@keyframes selector", check_structure=True
            )
            _validate_no_block_delims(frame.selector, label="@keyframes selector")
            decls: list[str] = []
            for prop, val in frame.declarations:
                decls.append(
                    _render_declaration(prop, val, indent="" if minify else "    ", minify=minify)
                )
            if minify:
                sel = _minify_selector(frame.selector)
                frame_texts.append(f"{sel}{{{';'.join(decls)}}}")
            elif decls:
                joined = "\n".join(decls)
                frame_texts.append(f"  {frame.selector} {{\n{joined}\n  }}")
            else:
                frame_texts.append(f"  {frame.selector} {{\n  }}")
        if minify:
            return f"@keyframes {kf.name}{{{''.join(frame_texts)}}}"
        return f"@keyframes {kf.name} {{\n" + "\n".join(frame_texts) + "\n}"
    if kf.raw_body.strip():
        normalized_body = _normalize_math_fn_spacing(kf.raw_body)
        if minify:
            return _minify_css(f"@keyframes {kf.name}{{{normalized_body}}}")
        return f"@keyframes {kf.name} {{\n  {normalized_body.strip()}\n}}"
    return f"@keyframes {kf.name}{{}}" if minify else f"@keyframes {kf.name} {{\n}}"


def _render_layer_block(
    layer_name: str,
    inner_blocks: Sequence[str],
    *,
    minify: bool,
) -> str:
    if not inner_blocks:
        return ""
    if minify:
        return f"@layer {layer_name}{{{''.join(inner_blocks)}}}"
    return f"@layer {layer_name} {{\n" + "\n".join(inner_blocks) + "\n}"


def _indent_block(block: str, indent: str) -> str:
    return "\n".join(f"{indent}{line}" if line else "" for line in block.splitlines())


def _encode_vlq(value: int) -> str:
    vlq = ((-value) << 1) + 1 if value < 0 else (value << 1)
    out: list[str] = []
    while True:
        digit = vlq & 0x1F
        vlq >>= 5
        if vlq > 0:
            digit |= 0x20
        out.append(_VLQ_CHARS[digit])
        if vlq == 0:
            break
    return "".join(out)


def _utf16_len(text: str) -> int:
    if text.isascii():
        return len(text)
    return len(text.encode("utf-16-le")) // 2


class _SourceIndex:
    """One-time O(S) lookup index mapping headers, properties, and tokens to UTF-16 positions."""

    __slots__ = (
        "_line_astral_cache",
        "header_pos",
        "line_starts",
        "prop_pos",
        "source_text",
        "token_pos",
    )

    def __init__(self, source_text: str | None) -> None:
        self.source_text = source_text
        self.line_starts = _build_line_starts(source_text)
        self._line_astral_cache: dict[int, list[int]] = {}
        self.header_pos: dict[str, int] = {}
        self.prop_pos: dict[str, int] = {}
        self.token_pos: dict[str, int] = {}
        if source_text:
            self._index_source(source_text)

    def _record_header(self, text: str, start: int, end: int) -> None:
        # Trim leading/trailing whitespace while preserving exact start offset.
        while start < end and text[start] in _WS_CHARS:
            start += 1
        while end > start and text[end - 1] in _WS_CHARS:
            end -= 1
        if start >= end:
            return
        header = text[start:end]
        self.header_pos.setdefault(header, start)
        if "," in header:
            seg_start = start
            in_q: str | None = None
            idx = start
            while idx < end:
                ch = text[idx]
                if in_q is not None:
                    if ch == "\\" and idx + 1 < end:
                        idx += 2
                        continue
                    if ch == in_q:
                        in_q = None
                elif ch in {'"', "'"}:
                    in_q = ch
                elif ch == "\\":
                    idx += 2
                    continue
                elif ch == ",":
                    self._record_trimmed_header_item(text, seg_start, idx)
                    seg_start = idx + 1
                idx += 1
            self._record_trimmed_header_item(text, seg_start, end)

    def _record_trimmed_header_item(self, text: str, start: int, end: int) -> None:
        while start < end and text[start] in _WS_CHARS:
            start += 1
        while end > start and text[end - 1] in _WS_CHARS:
            end -= 1
        if start < end:
            self.header_pos.setdefault(text[start:end], start)

    def _index_source(self, text: str) -> None:
        n = len(text)
        i = 0
        seg_start = 0
        prop_start = -1
        prop_end = -1
        seg_valid_prop = True
        in_quote: str | None = None
        while i < n:
            ch = text[i]
            if in_quote is not None:
                if ch == "\\" and i + 1 < n:
                    i += 3 if (text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n") else 2
                    continue
                if ch == in_quote:
                    in_quote = None
                i += 1
                continue
            if ch in {'"', "'"}:
                in_quote = ch
                seg_valid_prop = False
                i += 1
                continue
            if ch == "/" and i + 1 < n and text[i + 1] == "*":
                close = text.find("*/", i + 2)
                i = n if close == -1 else close + 2
                seg_start = i
                prop_start = -1
                prop_end = -1
                seg_valid_prop = True
                continue
            if ch == "\\" and i + 1 < n:
                if prop_start == -1:
                    prop_start = i
                elif prop_end != -1:
                    seg_valid_prop = False
                i += 3 if (text[i + 1] == "\r" and i + 2 < n and text[i + 2] == "\n") else 2
                continue
            if ch in {"u", "U"} and _is_url_start(text, i):
                seg_valid_prop = False
                i = _skip_url_token(text, i)
                continue
            if ch == "{":
                self._record_header(text, seg_start, i)
                seg_start = i + 1
                prop_start = -1
                prop_end = -1
                seg_valid_prop = True
            elif ch == ":":
                if seg_valid_prop and prop_start != -1:
                    pe = i if prop_end == -1 else prop_end
                    self.prop_pos.setdefault(text[prop_start:pe], prop_start)
                seg_valid_prop = False
            elif ch in {";", "}"}:
                seg_start = i + 1
                prop_start = -1
                prop_end = -1
                seg_valid_prop = True
            elif ch in _WS_CHARS:
                if prop_start != -1 and prop_end == -1:
                    prop_end = i
            else:
                if prop_start == -1:
                    prop_start = i
                elif prop_end != -1:
                    seg_valid_prop = False
            i += 1
        for match in _INDEX_TOKEN_RE.finditer(text):
            self.token_pos.setdefault(match.group(0), match.start())

    def locate(self, needle: str) -> tuple[int, int]:
        if not self.source_text or not needle:
            return (0, 0)
        pos = self.header_pos.get(needle)
        if pos is None:
            pos = self.prop_pos.get(needle)
        if pos is None:
            pos = self.token_pos.get(needle)
        if pos is None:
            return (0, 0)
        line_idx = bisect.bisect_right(self.line_starts, pos) - 1
        line_start = self.line_starts[line_idx]
        col = pos - line_start
        astral = self._line_astral_cache.get(line_idx)
        if astral is None:
            line_end = (
                self.line_starts[line_idx + 1] - 1
                if line_idx + 1 < len(self.line_starts)
                else len(self.source_text)
            )
            line_slice = self.source_text[line_start:line_end]
            if line_slice.isascii():
                astral = []
            else:
                astral = [idx for idx, ch in enumerate(line_slice) if ord(ch) > 0xFFFF]
            self._line_astral_cache[line_idx] = astral
        if not astral:
            return (line_idx, col)
        return (line_idx, col + bisect.bisect_left(astral, col))


def _build_line_starts(text: str | None) -> list[int]:
    if not text:
        return [0]
    starts = [0]
    idx = text.find("\n")
    while idx != -1:
        starts.append(idx + 1)
        idx = text.find("\n", idx + 1)
    return starts


def _extract_mapping_name(trimmed_line: str) -> str | None:
    if trimmed_line.startswith((".", "#", "@", ":")):
        brace = trimmed_line.find("{")
        name = trimmed_line[:brace].strip() if brace != -1 else trimmed_line.rstrip(";").strip()
        return name if name else None
    colon = trimmed_line.find(":")
    if colon > 0:
        prop = trimmed_line[:colon].strip()
        if prop and "{" not in prop:
            return prop
    return None


def _build_sourcemap_v3(
    css_body: str,
    *,
    output_path: Path | None,
    sources_content: Mapping[str, str] | None,
    minify: bool,
) -> str:
    if sources_content:
        sorted_keys = sorted(sources_content.keys())
        sources = [k.replace("\\", "/") for k in sorted_keys]
        src_contents: list[str | None] = [sources_content[k] for k in sorted_keys]
    else:
        sources = ["<input>"]
        src_contents = [None]

    src_index = _SourceIndex(src_contents[0])
    locate_cache: dict[str, tuple[int, int]] = {}

    def _locate(needle: str) -> tuple[int, int]:
        cached = locate_cache.get(needle)
        if cached is not None:
            return cached
        res = src_index.locate(needle)
        locate_cache[needle] = res
        return res

    names: list[str] = []
    name_to_idx: dict[str, int] = {}

    def _intern_name(name: str) -> int:
        existing = name_to_idx.get(name)
        if existing is not None:
            return existing
        idx = len(names)
        names.append(name)
        name_to_idx[name] = idx
        return idx

    # Per generated line: (gen_col_utf16, src_idx, orig_line, orig_col_utf16, name_idx | None).
    line_segments: list[list[tuple[int, int, int, int, int | None]]] = []
    gen_line_starts: list[int] = [0]
    line_nonempty: list[bool] = []
    if css_body:
        # Unified continuous cross-line CSS lexer for both minified and expanded modes.
        n = len(css_body)
        i = 0
        line_start = 0
        seg_start = 0
        cmt_start = -1
        col_cursor_pos = 0
        col_cursor_utf16 = 0
        in_quote: str | None = None
        in_comment = False
        line_code_start = -1
        line_started_in_state = False
        segs: list[tuple[int, int, int, int, int | None]] = []

        def _utf16_col(pos: int) -> int:
            nonlocal col_cursor_pos, col_cursor_utf16
            if pos < line_start:
                return 0
            if pos > col_cursor_pos:
                col_cursor_utf16 += _utf16_len(css_body[col_cursor_pos:pos])
                col_cursor_pos = pos
            elif pos < col_cursor_pos:
                col_cursor_utf16 = _utf16_len(css_body[line_start:pos])
                col_cursor_pos = pos
            return col_cursor_utf16

        def _flush_line(end_pos: int) -> None:
            nonlocal segs, line_start, col_cursor_pos, col_cursor_utf16
            nonlocal line_code_start, line_started_in_state
            if minify:
                line_nonempty.append(bool(css_body[line_start:end_pos].strip()))
            elif line_code_start != -1 and not line_started_in_state:
                snippet = css_body[line_code_start:end_pos].strip()
                if snippet and not snippet.startswith(("}", "*/")):
                    gen_col = _utf16_col(line_code_start)
                    name = _extract_mapping_name(snippet)
                    if name is not None:
                        orig_line, orig_col = _locate(name)
                        name_idx = _intern_name(name)
                        segs.append((gen_col, 0, orig_line, orig_col, name_idx))
                    else:
                        segs.append((gen_col, 0, 0, 0, None))
            line_segments.append(segs)
            segs = []
            line_start = end_pos + 1
            gen_line_starts.append(line_start)
            col_cursor_pos = line_start
            col_cursor_utf16 = 0
            line_code_start = -1
            line_started_in_state = in_comment or (in_quote is not None)

        while i < n:
            ch = css_body[i]
            if in_comment:
                if ch == "*" and i + 1 < n and css_body[i + 1] == "/":
                    in_comment = False
                    i += 2
                    if cmt_start != -1 and not css_body[seg_start:cmt_start].strip():
                        seg_start = i
                    cmt_start = -1
                    if not minify and line_started_in_state:
                        line_started_in_state = False
                        line_code_start = -1
                    continue
                if ch == "\n":
                    _flush_line(i)
                i += 1
                continue
            if in_quote is not None:
                if ch == "\\" and i + 1 < n:
                    if css_body[i + 1] == "\r" and i + 2 < n and css_body[i + 2] == "\n":
                        _flush_line(i + 2)
                        i += 3
                    elif css_body[i + 1] == "\n":
                        _flush_line(i + 1)
                        i += 2
                    else:
                        i += 2
                    continue
                if ch == "\n":
                    _flush_line(i)
                    i += 1
                    continue
                if ch == in_quote:
                    in_quote = None
                    if not minify and line_started_in_state:
                        line_started_in_state = False
                        line_code_start = -1
                i += 1
                continue
            if ch == "\n":
                _flush_line(i)
                seg_start = i + 1
                i += 1
                continue
            if (
                line_code_start == -1
                and ch not in _WS_CHARS
                and ch not in {";", "}"}
                and not (ch == "/" and i + 1 < n and css_body[i + 1] == "*")
            ):
                line_code_start = i
            if ch in {'"', "'"}:
                in_quote = ch
                i += 1
                continue
            if ch == "/" and i + 1 < n and css_body[i + 1] == "*":
                in_comment = True
                cmt_start = i
                i += 2
                continue
            if ch in {"u", "U"} and _is_url_start(css_body, i):
                stop = _skip_url_token(css_body, i)
                nl = css_body.find("\n", i, stop)
                while nl != -1:
                    _flush_line(nl)
                    nl = css_body.find("\n", nl + 1, stop)
                i = stop
                continue
            if ch == "\\" and i + 1 < n:
                if css_body[i + 1] == "\n":
                    _flush_line(i + 1)
                i += 2
                continue
            if minify:
                if ch == "{":
                    token = css_body[seg_start:i].strip()
                    if token:
                        pos = css_body.find(token, seg_start, i)
                        token_pos = pos if pos != -1 else seg_start
                        orig_line, orig_col = _locate(token)
                        name_idx = _intern_name(token)
                        if token_pos >= line_start:
                            gen_col = _utf16_col(token_pos)
                            segs.append((gen_col, 0, orig_line, orig_col, name_idx))
                        else:
                            target_line = bisect.bisect_right(gen_line_starts, token_pos) - 1
                            gen_col = _utf16_len(css_body[gen_line_starts[target_line] : token_pos])
                            line_segments[target_line].append(
                                (gen_col, 0, orig_line, orig_col, name_idx)
                            )
                    seg_start = i + 1
                elif ch in {";", "}"}:
                    seg_start = i + 1
            i += 1
        _flush_line(n)
        if minify:
            for line_idx, seg_list in enumerate(line_segments):
                if not seg_list and line_nonempty[line_idx]:
                    seg_list.append((0, 0, 0, 0, None))
                elif len(seg_list) > 1:
                    seg_list.sort(key=lambda item: item[0])

    # Encode VLQ mappings (prev_gen_col resets per line; src/orig/name persist).
    prev_src_idx = 0
    prev_orig_line = 0
    prev_orig_col = 0
    prev_name_idx = 0
    encoded_lines: list[str] = []
    for segs in line_segments:
        prev_gen_col = 0
        encoded_segs: list[str] = []
        for gen_col, src_idx, orig_line, orig_col, seg_name_idx in segs:
            parts = [
                _encode_vlq(gen_col - prev_gen_col),
                _encode_vlq(src_idx - prev_src_idx),
                _encode_vlq(orig_line - prev_orig_line),
                _encode_vlq(orig_col - prev_orig_col),
            ]
            prev_gen_col = gen_col
            prev_src_idx = src_idx
            prev_orig_line = orig_line
            prev_orig_col = orig_col
            if seg_name_idx is not None:
                parts.append(_encode_vlq(seg_name_idx - prev_name_idx))
                prev_name_idx = seg_name_idx
            encoded_segs.append("".join(parts))
        encoded_lines.append(",".join(encoded_segs))

    if css_body and encoded_lines and not any(encoded_lines):
        encoded_lines[0] = "AAAA"
    mappings = ";".join(encoded_lines)

    payload: dict[str, Any] = {"version": 3}
    if output_path is not None:
        payload["file"] = output_path.name
    payload["sourceRoot"] = ""
    payload["sources"] = sources
    payload["sourcesContent"] = src_contents
    payload["names"] = names
    payload["mappings"] = mappings
    raw_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    return raw_json.replace("<", "\\u003c").replace(">", "\\u003e")


def _compute_external_map_url(sourcemap: Literal[True] | Path, output_path: Path | None) -> str:
    if sourcemap is True:
        raw_url = f"{output_path.name}.map" if output_path is not None else "pywind.css.map"
    elif output_path is not None:
        try:
            rel = os.path.relpath(
                os.path.abspath(sourcemap),
                start=os.path.abspath(output_path.parent),
            )
            raw_url = Path(rel).as_posix()
        except ValueError:
            raw_url = sourcemap.name
    else:
        raw_url = sourcemap.name

    if "\x00" in raw_url or "\r" in raw_url or "\n" in raw_url:
        raise CompileError("Unsafe control character in sourceMappingURL.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_url):
        raise CompileError("Unsafe control character in sourceMappingURL.")
    lower = raw_url.lower()
    if "*/" in raw_url or "</style" in lower or "<script" in lower or "</script" in lower:
        raise CompileError("Unsafe sequence in sourceMappingURL.")
    return quote(raw_url, safe="/:@!$&'()+,;=-._~")


def emit_css(
    graph: ResolvedGraph,
    *,
    minify: bool = False,
    sourcemap: Literal[False, True, "inline"] | Path = False,
    output_path: Path | None = None,
    sources_content: Mapping[str, str] | None = None,
) -> tuple[str, str | None]:
    """Emit deterministic layered CSS and optional Source Map v3 from a ``ResolvedGraph``."""
    if not (
        sourcemap is False
        or sourcemap is True
        or sourcemap == "inline"
        or isinstance(sourcemap, Path)
    ):
        raise CompileError(f"Invalid sourcemap mode: {sourcemap!r}.")

    budget = _Budget()
    top_chunks: list[str] = []

    # 1. Preserved non-framework @import directives.
    for imp in graph.css_imports:
        rendered_imp = _format_import_directive(imp, minify=minify)
        budget.charge(len(rendered_imp))
        top_chunks.append(rendered_imp)

    # 2. Partition utility/resolved rules and raw_rules by layer (validating layer names in O(1)).
    rules_by_layer: dict[str | None, list[ResolvedRule]] = {}
    validated_layers: set[str] = set()
    for rule in graph.rules:
        if rule.layer is not None and rule.layer not in validated_layers:
            _validate_layer_name(rule.layer)
            validated_layers.add(rule.layer)
        rules_by_layer.setdefault(rule.layer, []).append(rule)

    raw_by_layer: dict[str | None, list[tuple[int, int, ResolvedRule]]] = {}
    first_non_comment_raw_order: int | None = None
    for idx, raw_rule in enumerate(graph.raw_rules):
        if raw_rule.layer is not None and raw_rule.layer not in validated_layers:
            _validate_layer_name(raw_rule.layer)
            validated_layers.add(raw_rule.layer)
        is_cmt = _is_raw_comment(raw_rule)
        if not is_cmt and (
            first_non_comment_raw_order is None
            or raw_rule.source_order < first_non_comment_raw_order
        ):
            first_non_comment_raw_order = raw_rule.source_order
        if is_cmt and "\x00" in (raw_rule.raw_css or ""):
            raise CompileError("Unsafe null byte in CSS comment.")
        if is_cmt and _has_unpaired_surrogate(raw_rule.raw_css or ""):
            raise CompileError("Unsafe unpaired UTF-16 surrogate in CSS comment.")
        if (
            minify
            and is_cmt
            and (not raw_rule.important or _is_empty_important_banner(raw_rule.raw_css or ""))
        ):
            continue
        raw_by_layer.setdefault(raw_rule.layer, []).append((raw_rule.source_order, idx, raw_rule))

    sorted_raw_by_layer: dict[str | None, list[ResolvedRule]] = {
        layer: [entry[2] for entry in sorted(entries, key=lambda e: (e[0], e[1]))]
        for layer, entries in raw_by_layer.items()
    }

    # Hoist leading important=True license banners before @layer consistently in both modes.
    leading_banners: list[ResolvedRule] = []
    if None in sorted_raw_by_layer:
        unlayered_raw = sorted_raw_by_layer[None]
        remaining_raw: list[ResolvedRule] = []
        hoisting = True
        for r in unlayered_raw:
            is_r_cmt = _is_raw_comment(r)
            if (
                hoisting
                and is_r_cmt
                and r.important
                and not r.wrappers
                and not _is_empty_important_banner(r.raw_css or "")
                and (
                    first_non_comment_raw_order is None
                    or r.source_order < first_non_comment_raw_order
                )
            ):
                leading_banners.append(r)
            elif (
                hoisting
                and is_r_cmt
                and not r.wrappers
                and (
                    first_non_comment_raw_order is None
                    or r.source_order < first_non_comment_raw_order
                )
            ):
                remaining_raw.append(r)
            else:
                hoisting = False
                remaining_raw.append(r)
        if leading_banners:
            if remaining_raw:
                sorted_raw_by_layer[None] = remaining_raw
            else:
                del sorted_raw_by_layer[None]

    for banner_rule in leading_banners:
        rendered_banner = _neutralize_comment_text((banner_rule.raw_css or "").strip())
        budget.charge(len(rendered_banner))
        top_chunks.append(rendered_banner)

    # 3. Render Preflight first so any --default-* theme vars read by Preflight enter used_vars.
    preflight_css = ""
    effective_used_vars: set[str] = set(graph.used_vars)
    if graph.preflight_enabled:
        capture = _PreflightVarCapture(graph.theme)
        raw_preflight = render_preflight(capture)
        effective_used_vars.update(capture.used_vars)
        if _PLACEHOLDER_COLOR_MIX in raw_preflight:
            raw_preflight = raw_preflight.replace(
                _PLACEHOLDER_COLOR_MIX,
                _PLACEHOLDER_COLOR_MIX_WITH_FALLBACK,
                1,
            )
        preflight_css = _minify_css(raw_preflight) if minify else raw_preflight.strip()

    # 4. Build effective layer order in O(L) (omit "properties" when no property_refs exist).
    declared_order: list[str] = []
    seen_declared: set[str] = set()
    for lname in graph.layer_order:
        if lname not in validated_layers:
            _validate_layer_name(lname)
            validated_layers.add(lname)
        if lname == "properties" and not graph.property_refs:
            continue
        if lname not in seen_declared:
            seen_declared.add(lname)
            declared_order.append(lname)
    if graph.property_refs and "properties" not in seen_declared:
        seen_declared.add("properties")
        declared_order.insert(0, "properties")

    if declared_order:
        order_stmt = (
            f"@layer {','.join(declared_order)};"
            if minify
            else f"@layer {', '.join(declared_order)};"
        )
        budget.charge(len(order_stmt))
        top_chunks.append(order_stmt)

    # Extra undeclared layers appear deterministically after declared layers in O(L).
    emit_order: list[str] = list(declared_order)
    seen_emit: set[str] = set(declared_order)
    for extra_layer in rules_by_layer:
        if extra_layer is not None and extra_layer not in seen_emit:
            seen_emit.add(extra_layer)
            emit_order.append(extra_layer)
    for extra_layer in sorted_raw_by_layer:
        if extra_layer is not None and extra_layer not in seen_emit:
            seen_emit.add(extra_layer)
            emit_order.append(extra_layer)
    if graph.preflight_enabled and "base" not in seen_emit:
        seen_emit.add("base")
        emit_order.append("base")

    # 5. Emit layers in canonical order.
    theme_kf_blocks: list[str] = []
    for lname in emit_order:
        if lname == "properties":
            if graph.property_refs:
                prop_layer = render_properties_layer(graph.property_refs, minify=minify)
                if prop_layer:
                    budget.charge(len(prop_layer))
                    top_chunks.append(prop_layer)
            continue

        inner_blocks: list[str] = []
        charged_inner = 0
        if lname == "theme":
            emitted_vars = graph.theme.get_emitted_vars(effective_used_vars)
            if emitted_vars:
                normalized_vars: list[tuple[str, str]] = []
                for var_name, var_val in emitted_vars.items():
                    _validate_property_name(var_name)
                    _validate_safe_css_fragment(
                        var_val, label="theme variable value", check_structure=True
                    )
                    _validate_no_top_level_semi(var_val, label="theme variable value")
                    normalized_vars.append((var_name, _normalize_math_fn_spacing(var_val)))
                if minify:
                    rendered_decls: list[str] = []
                    for k, v in normalized_vars:
                        d = _minify_css(f"{k}: {v};")
                        rendered_decls.append(d[:-1] if d.endswith(";") else d)
                    block = f":root,:host{{{';'.join(rendered_decls)}}}"
                else:
                    decl_lines = "\n".join(f"    {k}: {v};" for k, v in normalized_vars)
                    block = f"  :root, :host {{\n{decl_lines}\n  }}"
                budget.charge(len(block))
                charged_inner += len(block)
                inner_blocks.append(block)
            emitted_kfs = graph.theme.get_emitted_keyframes(graph.used_keyframes)
            for kf_block in emitted_kfs.values():
                _validate_safe_css_fragment(
                    kf_block, label="theme @keyframes block", check_structure=True
                )
                _validate_no_top_level_semi(kf_block, label="theme @keyframes block")
                if len(kf_block) > budget.limit - budget.emitted_bytes:
                    raise CompileError(
                        f"Emitted CSS exceeded maximum size budget of {budget.limit} bytes."
                    )
                parsed_kf = parse_css(kf_block)
                if len(parsed_kf.nodes) == 1 and isinstance(parsed_kf.nodes[0], KeyframesBlock):
                    block = _render_custom_keyframes(parsed_kf.nodes[0], minify=minify)
                else:
                    normalized_kf = _normalize_math_fn_spacing(kf_block)
                    block = _minify_css(normalized_kf) if minify else normalized_kf.strip()
                budget.charge(len(block))
                theme_kf_blocks.append(block)
        elif lname == "base" and preflight_css:
            block = preflight_css if minify else _indent_block(preflight_css, "  ")
            budget.charge(len(block))
            charged_inner += len(block)
            inner_blocks.append(block)

        layer_rules = rules_by_layer.get(lname)
        if layer_rules:
            grouped_rules = _group_contiguous_iterative(layer_rules)
            rendered_rules = _render_grouped_items(
                grouped_rules,
                indent_level=0 if minify else 1,
                minify=minify,
                budget=budget,
            )
            for blk in rendered_rules:
                charged_inner += len(blk)
            inner_blocks.extend(rendered_rules)

        layer_raw = sorted_raw_by_layer.get(lname)
        if layer_raw:
            grouped_raw = _group_contiguous_iterative(layer_raw)
            rendered_raw_blocks = _render_grouped_items(
                grouped_raw,
                indent_level=0 if minify else 1,
                minify=minify,
                budget=budget,
            )
            for blk in rendered_raw_blocks:
                charged_inner += len(blk)
            inner_blocks.extend(rendered_raw_blocks)

        rendered_layer = _render_layer_block(lname, inner_blocks, minify=minify)
        if rendered_layer:
            overhead = len(rendered_layer) - charged_inner
            if overhead > 0:
                budget.charge(overhead)
            top_chunks.append(rendered_layer)

    # 6. Unlayered rules (layer is None) remain outside @layer so cascade beats layered rules.
    unlayered: list[ResolvedRule] = []
    if None in rules_by_layer:
        unlayered.extend(rules_by_layer[None])
    if None in sorted_raw_by_layer:
        unlayered.extend(sorted_raw_by_layer[None])
    if unlayered:
        grouped_unlayered = _group_contiguous_iterative(unlayered)
        unlayered_blocks = _render_grouped_items(
            grouped_unlayered,
            indent_level=0,
            minify=minify,
            budget=budget,
        )
        top_chunks.extend(unlayered_blocks)

    # 7. Theme and custom top-level @keyframes blocks.
    top_chunks.extend(theme_kf_blocks)
    for kf in graph.custom_keyframes:
        if len(kf.raw_body) > budget.limit - budget.emitted_bytes:
            raise CompileError(f"Emitted CSS exceeded maximum size budget of {budget.limit} bytes.")
        rendered_kf = _render_custom_keyframes(kf, minify=minify)
        budget.charge(len(rendered_kf))
        top_chunks.append(rendered_kf)

    # 8. Registered @property rules (outside @layer).
    if graph.property_refs:
        prop_rules = render_property_rules(graph.property_refs, minify=minify)
        if prop_rules:
            budget.charge(len(prop_rules))
            top_chunks.append(prop_rules)

    css_body = "".join(top_chunks) if minify else "\n".join(top_chunks)
    if not minify and css_body:
        css_body = css_body.rstrip("\n")

    # 9. Whole-output defense-in-depth scan catching split-tag concatenation across raw rules.
    _scan_output_for_html_breakout(css_body)

    if sourcemap is False:
        return (css_body + "\n" if (not minify and css_body) else css_body, None)

    smap_json = _build_sourcemap_v3(
        css_body,
        output_path=output_path,
        sources_content=sources_content,
        minify=minify,
    )
    if sourcemap == "inline":
        b64 = base64.b64encode(smap_json.encode("utf-8")).decode("ascii")
        url = f"data:application/json;charset=utf-8;base64,{b64}"
    else:
        url = _compute_external_map_url(sourcemap, output_path)

    comment = f"/*# sourceMappingURL={url} */"
    final_css = f"{css_body}\n{comment}" if css_body else comment
    return (final_css, smap_json)


__all__ = [
    "emit_css",
]
