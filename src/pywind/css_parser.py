"""Zero-regex CSS-first tokenizer, AST parser, and ``@source inline`` expander for PyWind."""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, TypeAlias

from pywind.errors import CSSParseError

_MAX_NESTING_DEPTH = 64
_MAX_GROUP_DEPTH = 64
_MAX_SOURCE_INLINE_DEPTH = 16
_MAX_SOURCE_INLINE_RESULTS = 10_000
_MAX_SOURCE_INLINE_TOKEN_LEN = 512
_MAX_SOURCE_INLINE_TOTAL_CHARS = 512_000

_VALID_THEME_FLAGS: frozenset[str] = frozenset({"default", "inline", "static", "reference"})
_FRAMEWORK_IMPORT_NAMES: frozenset[str] = frozenset({"pywind", "tailwindcss"})
_FRAMEWORK_IMPORT_PREFIXES: tuple[str, ...] = ("pywind/", "tailwindcss/")
_GROUPING_AT_RULES: frozenset[str] = frozenset(
    {"media", "supports", "container", "scope", "starting-style", "document"}
)
_DECLARATION_AT_RULES: frozenset[str] = frozenset(
    {
        "property",
        "font-face",
        "page",
        "counter-style",
        "font-palette-values",
        "position-try",
        "view-transition",
    }
)
_STATEMENT_AT_RULES: frozenset[str] = frozenset({"charset", "namespace"})
_UNSUPPORTED_AT_RULES: frozenset[str] = frozenset({"config", "plugin"})

_ASCII_LOWER_TABLE = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)
_CLOSER_TO_OPENER: dict[str, str] = {"}": "{", ")": "(", "]": "["}


def _ascii_lower(text: str) -> str:
    return text.translate(_ASCII_LOWER_TABLE)


def _preprocess_css(css: str) -> str:
    """Normalize BOM, line endings, and null bytes per CSS Syntax Level 3."""
    if css.startswith("\ufeff"):
        css = css[1:]
    if "\r" in css:
        css = css.replace("\r\n", "\n").replace("\r", "\n")
    if "\f" in css:
        css = css.replace("\f", "\n")
    if "\x00" in css:
        css = css.replace("\x00", "\ufffd")
    return css


def _advance_pos(text: str, start: int, end: int, line: int, column: int) -> tuple[int, int]:
    """Update 1-based ``(line, column)`` over ``text[start:end]`` (post-preprocessing)."""
    nl = text.rfind("\n", start, end)
    if nl == -1:
        return line, column + (end - start)
    return line + text.count("\n", start, end), end - nl


class _TokenKind(StrEnum):
    WHITESPACE = "WHITESPACE"
    COMMENT = "COMMENT"
    AT_KEYWORD = "AT_KEYWORD"
    IDENT = "IDENT"
    FUNCTION = "FUNCTION"
    STRING = "STRING"
    URL = "URL"
    HASH = "HASH"
    NUMBER = "NUMBER"
    COLON = "COLON"
    SEMICOLON = "SEMICOLON"
    COMMA = "COMMA"
    LBRACE = "LBRACE"
    RBRACE = "RBRACE"
    LPAREN = "LPAREN"
    RPAREN = "RPAREN"
    LBRACKET = "LBRACKET"
    RBRACKET = "RBRACKET"
    DELIM = "DELIM"
    EOF = "EOF"


_SEP_PREV_KINDS: frozenset[_TokenKind] = frozenset(
    {
        _TokenKind.AT_KEYWORD,
        _TokenKind.IDENT,
        _TokenKind.NUMBER,
        _TokenKind.HASH,
        _TokenKind.STRING,
        _TokenKind.URL,
        _TokenKind.RPAREN,
        _TokenKind.RBRACKET,
    }
)
_SEP_NEXT_KINDS: frozenset[_TokenKind] = frozenset(
    {
        _TokenKind.IDENT,
        _TokenKind.NUMBER,
        _TokenKind.HASH,
        _TokenKind.STRING,
        _TokenKind.URL,
        _TokenKind.FUNCTION,
        _TokenKind.LPAREN,
        _TokenKind.LBRACKET,
    }
)
_DELIM_PAIRS_NEED_SEP: frozenset[tuple[str, str]] = frozenset(
    {
        ("/", "*"),
        ("~", "="),
        ("|", "="),
        ("^", "="),
        ("$", "="),
        ("*", "="),
        (">", "="),
        ("<", "="),
        ("!", "="),
        ("=", "="),
        ("|", "|"),
        ("-", "-"),
        ("-", ">"),
        ("-", "\\"),
        ("<", "!"),
        ("#", "-"),
        ("#", "\\"),
        ("@", "-"),
        ("@", "\\"),
    }
)


@dataclass(frozen=True, slots=True)
class _Token:
    kind: _TokenKind
    value: str
    start: int
    end: int
    line: int
    column: int


_FORBIDDEN_VALUE_TOKEN_KINDS: frozenset[_TokenKind] = frozenset(
    {_TokenKind.SEMICOLON, _TokenKind.LBRACE, _TokenKind.RBRACE}
)


def _has_trailing_odd_backslash(value: str) -> bool:
    """Return ``True`` if ``value`` ends with an odd number of consecutive backslashes."""
    bs_count = 0
    k = len(value) - 1
    while k >= 0 and value[k] == "\\":
        bs_count += 1
        k -= 1
    return bs_count % 2 == 1


def _validate_value_tokens(
    tokens: Sequence[_Token],
    *,
    label: str,
    allow_ws_newline: bool,
    source: str | None = None,
) -> None:
    """Reject HTML angle brackets, structural delimiters, and disallowed newlines in tokens."""
    for tok in tokens:
        if "<" in tok.value or ">" in tok.value:
            raise CSSParseError(
                f"Forbidden '<' or '>' character in {label}.",
                line=tok.line,
                column=tok.column,
                source=source,
            )
        if tok.kind in _FORBIDDEN_VALUE_TOKEN_KINDS:
            raise CSSParseError(
                f"Forbidden token {tok.value!r} in {label}.",
                line=tok.line,
                column=tok.column,
                source=source,
            )
        if tok.kind == _TokenKind.URL and "\n" in tok.value:
            raise CSSParseError(
                f"Forbidden newline in url() in {label}.",
                line=tok.line,
                column=tok.column,
                source=source,
            )
        if not allow_ws_newline and tok.kind == _TokenKind.WHITESPACE and "\n" in tok.value:
            raise CSSParseError(
                f"Forbidden unquoted newline in {label}.",
                line=tok.line,
                column=tok.column,
                source=source,
            )


_FORBIDDEN_IDENT_CHARS: frozenset[str] = frozenset(
    {
        "\x00",
        "\r",
        "\n",
        "\f",
        "<",
        ">",
        ";",
        "{",
        "}",
        ":",
        '"',
        "'",
        "\\",
        "(",
        ")",
        "/",
        "*",
    }
)


def _find_forbidden_ident_char(value: str) -> str | None:
    """Return the first forbidden char in a decoded CSS identifier, or ``None``."""
    for ch in value:
        if ch in _FORBIDDEN_IDENT_CHARS or ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F:
            return ch
    return None


def _validate_decoded_ident(
    value: str,
    *,
    label: str,
    line: int | None = None,
    column: int | None = None,
    source: str | None = None,
) -> None:
    """Reject empty strings, injection/delimiter chars, whitespace, and control chars."""
    if not value:
        raise CSSParseError(f"Empty {label}.", line=line, column=column, source=source)
    bad = _find_forbidden_ident_char(value)
    if bad is not None:
        raise CSSParseError(
            f"Forbidden character {bad!r} in {label} {value!r}.",
            line=line,
            column=column,
            source=source,
        )


def _is_hex_digit(ch: str) -> bool:
    return ("0" <= ch <= "9") or ("a" <= ch <= "f") or ("A" <= ch <= "F")


def _is_ascii_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _is_ascii_alnum_dash_underscore(text: str) -> bool:
    if not text:
        return False
    for ch in text:
        if not (("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch in {"_", "-"}):
            return False
    return True


def _is_ident_start_char(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ch == "_" or ord(ch) >= 0x80


def _is_ident_char(ch: str) -> bool:
    return _is_ident_start_char(ch) or _is_ascii_digit(ch) or ch == "-"


def _is_valid_escape(text: str, pos: int) -> bool:
    return pos + 1 < len(text) and text[pos] == "\\" and text[pos + 1] != "\n"


def _consume_escape(text: str, pos: int) -> int:
    """Consume a valid CSS escape starting at ``text[pos] == '\\\\'``."""
    n = len(text)
    j = pos + 1
    if j < n and _is_hex_digit(text[j]):
        hex_end = min(j + 6, n)
        while j < hex_end and _is_hex_digit(text[j]):
            j += 1
        if j < n and text[j] in " \t\n":
            j += 1
        return j
    return min(j + 1, n)


def _decode_css_escapes(raw: str, *, in_string: bool = False) -> str:
    """Decode CSS backslash escapes iteratively in O(n) time."""
    if "\\" not in raw:
        return raw
    n = len(raw)
    out: list[str] = []
    i = 0
    while i < n:
        ch = raw[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            out.append("\\")
            break
        nxt = raw[i + 1]
        if in_string and nxt == "\n":
            i += 2
            continue
        if _is_hex_digit(nxt):
            j = i + 1
            hex_end = min(j + 6, n)
            while j < hex_end and _is_hex_digit(raw[j]):
                j += 1
            cp = int(raw[i + 1 : j], 16)
            if j < n and raw[j] in " \t\n":
                j += 1
            if cp == 0 or 0xD800 <= cp <= 0xDFFF or cp > 0x10FFFF:
                out.append("\ufffd")
            else:
                out.append(chr(cp))
            i = j
            continue
        out.append(nxt)
        i += 2
    return "".join(out)


def _starts_ident(text: str, pos: int) -> bool:
    n = len(text)
    if pos >= n:
        return False
    ch = text[pos]
    if ch == "-":
        if pos + 1 >= n:
            return False
        nxt = text[pos + 1]
        return _is_ident_start_char(nxt) or nxt == "-" or _is_valid_escape(text, pos + 1)
    return _is_ident_start_char(ch) or _is_valid_escape(text, pos)


def _consume_ident(text: str, pos: int) -> int:
    n = len(text)
    j = pos
    while j < n:
        ch = text[j]
        if _is_ident_char(ch):
            j += 1
        elif _is_valid_escape(text, j):
            j = _consume_escape(text, j)
        else:
            break
    return j


def _starts_number(text: str, pos: int) -> bool:
    n = len(text)
    if pos >= n:
        return False
    ch = text[pos]
    if ch in {"+", "-"}:
        if pos + 1 >= n:
            return False
        ch = text[pos + 1]
        pos += 1
    if _is_ascii_digit(ch):
        return True
    return ch == "." and pos + 1 < n and _is_ascii_digit(text[pos + 1])


def _consume_number(text: str, pos: int) -> int:
    n = len(text)
    j = pos
    if j < n and text[j] in {"+", "-"}:
        j += 1
    while j < n and _is_ascii_digit(text[j]):
        j += 1
    if j + 1 < n and text[j] == "." and _is_ascii_digit(text[j + 1]):
        j += 2
        while j < n and _is_ascii_digit(text[j]):
            j += 1
    if j < n and text[j] in {"e", "E"}:
        if j + 1 < n and _is_ascii_digit(text[j + 1]):
            j += 2
            while j < n and _is_ascii_digit(text[j]):
                j += 1
        elif j + 2 < n and text[j + 1] in {"+", "-"} and _is_ascii_digit(text[j + 2]):
            j += 3
            while j < n and _is_ascii_digit(text[j]):
                j += 1
    if _starts_ident(text, j):
        j = _consume_ident(text, j)
    elif j < n and text[j] == "%":
        j += 1
    return j


def _is_non_printable_url_char(ch: str) -> bool:
    code = ord(ch)
    return code <= 0x08 or code == 0x0B or 0x0E <= code <= 0x1F or code == 0x7F


def _scan_unquoted_url(
    text: str,
    start: int,
    line: int,
    column: int,
    source: str | None,
) -> int:
    """Scan an unquoted ``url(...)`` from first non-ws char after ``(`` through ``)``."""
    n = len(text)
    j = start
    in_trailing_ws = False
    while j < n:
        ch = text[j]
        if ch == ")":
            return j + 1
        if ch in " \t\n":
            in_trailing_ws = True
            j += 1
            continue
        if in_trailing_ws:
            ul, uc = _advance_pos(text, start, j, line, column)
            raise CSSParseError(
                "Invalid whitespace in unquoted url().", line=ul, column=uc, source=source
            )
        if ch in {'"', "'", "("} or _is_non_printable_url_char(ch):
            ul, uc = _advance_pos(text, start, j, line, column)
            raise CSSParseError(
                "Invalid character in unquoted url().", line=ul, column=uc, source=source
            )
        if ch == "\\":
            if not _is_valid_escape(text, j):
                ul, uc = _advance_pos(text, start, j, line, column)
                raise CSSParseError("Invalid escape in url().", line=ul, column=uc, source=source)
            j = _consume_escape(text, j)
            continue
        j += 1
    raise CSSParseError("Unclosed url() token.", line=line, column=column, source=source)


def _tokenize(text: str, *, source: str | None) -> list[_Token]:
    """Tokenize preprocessed CSS into balanced tokens in single-pass O(n) time."""
    tokens: list[_Token] = []
    stack: list[tuple[str, int, int]] = []
    brace_depth = 0
    group_depth = 0
    n = len(text)
    i = 0
    line = 1
    col = 1

    while i < n:
        ch = text[i]

        if ch in " \t\n":
            j = i + 1
            while j < n and text[j] in " \t\n":
                j += 1
            tokens.append(_Token(_TokenKind.WHITESPACE, text[i:j], i, j, line, col))
            line, col = _advance_pos(text, i, j, line, col)
            i = j
            continue

        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            close = text.find("*/", i + 2)
            if close == -1:
                raise CSSParseError("Unclosed comment.", line=line, column=col, source=source)
            end = close + 2
            tokens.append(_Token(_TokenKind.COMMENT, text[i:end], i, end, line, col))
            line, col = _advance_pos(text, i, end, line, col)
            i = end
            continue

        if ch in {'"', "'"}:
            quote = ch
            j = i + 1
            closed = False
            while j < n:
                sc = text[j]
                if sc == "\\":
                    if j + 1 >= n:
                        raise CSSParseError(
                            "Unclosed string literal.", line=line, column=col, source=source
                        )
                    j += 2
                    continue
                if sc == "\n":
                    el, ec = _advance_pos(text, i, j, line, col)
                    raise CSSParseError(
                        "Unescaped newline in string literal.", line=el, column=ec, source=source
                    )
                if sc == quote:
                    j += 1
                    closed = True
                    break
                j += 1
            if not closed:
                raise CSSParseError(
                    "Unclosed string literal.", line=line, column=col, source=source
                )
            tokens.append(_Token(_TokenKind.STRING, text[i:j], i, j, line, col))
            line, col = _advance_pos(text, i, j, line, col)
            i = j
            continue

        if (
            ch == "#"
            and i + 1 < n
            and (_is_ident_char(text[i + 1]) or _is_valid_escape(text, i + 1))
        ):
            end = _consume_ident(text, i + 1)
            tokens.append(_Token(_TokenKind.HASH, text[i:end], i, end, line, col))
            line, col = _advance_pos(text, i, end, line, col)
            i = end
            continue

        if ch == "@" and i + 1 < n and _starts_ident(text, i + 1):
            end = _consume_ident(text, i + 1)
            tokens.append(_Token(_TokenKind.AT_KEYWORD, text[i:end], i, end, line, col))
            line, col = _advance_pos(text, i, end, line, col)
            i = end
            continue

        if _starts_number(text, i):
            end = _consume_number(text, i)
            tokens.append(_Token(_TokenKind.NUMBER, text[i:end], i, end, line, col))
            line, col = _advance_pos(text, i, end, line, col)
            i = end
            continue

        if _starts_ident(text, i):
            ident_end = _consume_ident(text, i)
            if ident_end < n and text[ident_end] == "(":
                fn_name = _ascii_lower(_decode_css_escapes(text[i:ident_end]))
                if fn_name == "url":
                    k = ident_end + 1
                    while k < n and text[k] in " \t\n":
                        k += 1
                    if k < n and text[k] in {'"', "'"}:
                        end = ident_end + 1
                        group_depth += 1
                        if group_depth > _MAX_GROUP_DEPTH:
                            raise CSSParseError(
                                f"Maximum parenthesis/bracket nesting depth "
                                f"({_MAX_GROUP_DEPTH}) exceeded.",
                                line=line,
                                column=col,
                                source=source,
                            )
                        stack.append((")", line, col))
                        tokens.append(_Token(_TokenKind.FUNCTION, text[i:end], i, end, line, col))
                        line, col = _advance_pos(text, i, end, line, col)
                        i = end
                        continue
                    url_line, url_col = _advance_pos(text, i, k, line, col)
                    url_end = _scan_unquoted_url(text, k, url_line, url_col, source)
                    tokens.append(_Token(_TokenKind.URL, text[i:url_end], i, url_end, line, col))
                    line, col = _advance_pos(text, i, url_end, line, col)
                    i = url_end
                    continue
                end = ident_end + 1
                group_depth += 1
                if group_depth > _MAX_GROUP_DEPTH:
                    raise CSSParseError(
                        f"Maximum parenthesis/bracket nesting depth ({_MAX_GROUP_DEPTH}) exceeded.",
                        line=line,
                        column=col,
                        source=source,
                    )
                stack.append((")", line, col))
                tokens.append(_Token(_TokenKind.FUNCTION, text[i:end], i, end, line, col))
                line, col = _advance_pos(text, i, end, line, col)
                i = end
                continue
            tokens.append(_Token(_TokenKind.IDENT, text[i:ident_end], i, ident_end, line, col))
            line, col = _advance_pos(text, i, ident_end, line, col)
            i = ident_end
            continue

        end = i + 1
        if ch == "{":
            brace_depth += 1
            if brace_depth > _MAX_NESTING_DEPTH:
                raise CSSParseError(
                    f"Maximum block nesting depth ({_MAX_NESTING_DEPTH}) exceeded.",
                    line=line,
                    column=col,
                    source=source,
                )
            stack.append(("}", line, col))
            kind = _TokenKind.LBRACE
        elif ch == "(":
            group_depth += 1
            if group_depth > _MAX_GROUP_DEPTH:
                raise CSSParseError(
                    f"Maximum parenthesis/bracket nesting depth ({_MAX_GROUP_DEPTH}) exceeded.",
                    line=line,
                    column=col,
                    source=source,
                )
            stack.append((")", line, col))
            kind = _TokenKind.LPAREN
        elif ch == "[":
            group_depth += 1
            if group_depth > _MAX_GROUP_DEPTH:
                raise CSSParseError(
                    f"Maximum parenthesis/bracket nesting depth ({_MAX_GROUP_DEPTH}) exceeded.",
                    line=line,
                    column=col,
                    source=source,
                )
            stack.append(("]", line, col))
            kind = _TokenKind.LBRACKET
        elif ch in {"}", ")", "]"}:
            if not stack:
                raise CSSParseError(
                    f"Unexpected closing '{ch}'.", line=line, column=col, source=source
                )
            expected, open_line, open_col = stack.pop()
            if ch != expected:
                raise CSSParseError(
                    f"Mismatched closing '{ch}'; expected '{expected}' "
                    f"(opened at line {open_line}:{open_col}).",
                    line=line,
                    column=col,
                    source=source,
                )
            if ch == "}":
                brace_depth -= 1
                kind = _TokenKind.RBRACE
            else:
                group_depth -= 1
                kind = _TokenKind.RPAREN if ch == ")" else _TokenKind.RBRACKET
        elif ch == ":":
            kind = _TokenKind.COLON
        elif ch == ";":
            kind = _TokenKind.SEMICOLON
        elif ch == ",":
            kind = _TokenKind.COMMA
        else:
            kind = _TokenKind.DELIM

        tokens.append(_Token(kind, ch, i, end, line, col))
        line, col = _advance_pos(text, i, end, line, col)
        i = end

    if stack:
        expected, open_line, open_col = stack.pop()
        opener = _CLOSER_TO_OPENER[expected]
        raise CSSParseError(
            f"Unclosed '{opener}' (expected '{expected}').",
            line=open_line,
            column=open_col,
            source=source,
        )

    tokens.append(_Token(_TokenKind.EOF, "", n, n, line, col))
    return tokens


# ---------------------------------------------------------------------------
# AST Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RawComment:
    """CSS comment token preserving raw ``/* ... */`` delimiters."""

    text: str
    important: bool = False
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class ImportDirective:
    """``@import`` directive with parsed Tailwind/PyWind or CSS options."""

    target: str
    options: dict[str, str | bool] = field(default_factory=dict)
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class LayerOrderDirective:
    """Statement-form ``@layer a, b, c;`` cascade ordering declaration."""

    layers: tuple[str, ...]
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class ApplyDirective:
    """``@apply`` directive listing utility class candidates."""

    utilities: tuple[str, ...]
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class ReferenceDirective:
    """``@reference "<target>";`` directive."""

    target: str
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class SourceDirective:
    """``@source`` path, negated path, or ``inline(...)`` directive."""

    path: str | None = None
    negated: bool = False
    inline: str | None = None
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class UnsupportedDirective:
    """Legacy JS-only directive (``@config`` or ``@plugin``) kept for diagnostics."""

    name: str
    raw: str
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class CSSRule:
    """CSS style rule with declarations, nested child nodes, and ``@apply`` directives."""

    selector: str
    declarations: tuple[tuple[str, str], ...] = ()
    children: tuple[CSSNode, ...] = ()
    applies: tuple[ApplyDirective, ...] = ()
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class KeyframesBlock:
    """``@keyframes`` rule block with parsed frame rules and raw body text."""

    name: str
    rules: tuple[CSSRule, ...]
    raw_body: str = ""
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class ThemeBlock:
    """``@theme [flags] { ... }`` block containing tokens and ``@keyframes``."""

    flags: frozenset[str] = field(default_factory=frozenset)
    variables: tuple[tuple[str, str], ...] = ()
    keyframes: tuple[KeyframesBlock, ...] = ()
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class UtilityBlock:
    """Static or functional ``@utility`` block."""

    name: str
    functional: bool
    body: str
    nodes: tuple[CSSNode, ...] = ()
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class CustomVariantDirective:
    """``@custom-variant`` shorthand selector or ``@slot`` block definition."""

    name: str
    selector: str | None = None
    body: str | None = None
    nodes: tuple[CSSNode, ...] = field(default=(), kw_only=True, compare=False)
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class VariantDirective:
    """``@variant <name> { ... }`` block nested inside rules or custom variants."""

    name: str
    body: tuple[CSSNode, ...] = ()
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class LayerBlock:
    """Block-form ``@layer [name] { ... }`` node."""

    name: str
    body: tuple[CSSNode, ...]
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


@dataclass(frozen=True, slots=True)
class AtRule:
    """Generic CSS at-rule (``@media``, ``@supports``, ``@property``, ``@slot``, etc.)."""

    name: str
    params: str = ""
    body: str = ""
    children: tuple[CSSNode, ...] = ()
    line: int = field(default=1, kw_only=True, compare=False)
    column: int = field(default=1, kw_only=True, compare=False)


CSSNode: TypeAlias = (
    ImportDirective
    | LayerOrderDirective
    | LayerBlock
    | ThemeBlock
    | UtilityBlock
    | CustomVariantDirective
    | VariantDirective
    | SourceDirective
    | ApplyDirective
    | ReferenceDirective
    | UnsupportedDirective
    | KeyframesBlock
    | CSSRule
    | AtRule
    | RawComment
)


@dataclass(frozen=True, slots=True)
class Stylesheet:
    """Parsed CSS-first stylesheet AST."""

    nodes: tuple[CSSNode, ...] = ()
    source: str | None = None

    @property
    def imports(self) -> tuple[ImportDirective, ...]:
        return tuple(n for n in self.nodes if isinstance(n, ImportDirective))

    @property
    def layer_orders(self) -> tuple[LayerOrderDirective, ...]:
        return tuple(n for n in self.nodes if isinstance(n, LayerOrderDirective))

    @property
    def themes(self) -> tuple[ThemeBlock, ...]:
        return tuple(n for n in self.nodes if isinstance(n, ThemeBlock))

    @property
    def utilities(self) -> tuple[UtilityBlock, ...]:
        return tuple(n for n in self.nodes if isinstance(n, UtilityBlock))

    @property
    def custom_variants(self) -> tuple[CustomVariantDirective, ...]:
        return tuple(n for n in self.nodes if isinstance(n, CustomVariantDirective))

    @property
    def sources(self) -> tuple[SourceDirective, ...]:
        return tuple(n for n in self.nodes if isinstance(n, SourceDirective))

    @property
    def references(self) -> tuple[ReferenceDirective, ...]:
        return tuple(n for n in self.nodes if isinstance(n, ReferenceDirective))

    @property
    def unsupported(self) -> tuple[UnsupportedDirective, ...]:
        return tuple(n for n in self.nodes if isinstance(n, UnsupportedDirective))

    @property
    def keyframes(self) -> tuple[KeyframesBlock, ...]:
        return tuple(n for n in self.nodes if isinstance(n, KeyframesBlock))


# ---------------------------------------------------------------------------
# Token Normalization & Context Helpers
# ---------------------------------------------------------------------------


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _ends_with_unterminated_hex_escape(raw: str) -> bool:
    """Return True if ``raw`` ends with a 1-6 digit unterminated CSS hex escape."""
    end = len(raw)
    i = end
    while i > 0 and end - i < 7 and raw[i - 1] in _HEX_DIGITS:
        i -= 1
    hex_len = end - i
    if not (1 <= hex_len <= 6):
        return False
    bs = 0
    while i > 0 and raw[i - 1] == "\\":
        bs += 1
        i -= 1
    return bs % 2 == 1


def _classify_number_token(raw: str) -> tuple[str, bool]:
    """Return ``(kind, ends_with_exp)`` where ``kind`` is percentage/number/dimension."""
    if raw.endswith("%"):
        return "percentage", False
    n = len(raw)
    j = 1 if raw and raw[0] in {"+", "-"} else 0
    while j < n and _is_ascii_digit(raw[j]):
        j += 1
    if j + 1 < n and raw[j] == "." and _is_ascii_digit(raw[j + 1]):
        j += 2
        while j < n and _is_ascii_digit(raw[j]):
            j += 1
    if j < n and raw[j] in {"e", "E"}:
        if j + 1 < n and _is_ascii_digit(raw[j + 1]):
            j += 2
            while j < n and _is_ascii_digit(raw[j]):
                j += 1
        elif j + 2 < n and raw[j + 1] in {"+", "-"} and _is_ascii_digit(raw[j + 2]):
            j += 3
            while j < n and _is_ascii_digit(raw[j]):
                j += 1
        else:
            return "dimension", j == n - 1
    return ("number" if j == n else "dimension"), False


def _starts_ident_continuation(tok_kind: _TokenKind, tok_val: str) -> bool:
    return tok_kind in {_TokenKind.IDENT, _TokenKind.FUNCTION, _TokenKind.URL} or (
        tok_kind == _TokenKind.NUMBER
        and bool(tok_val and (tok_val[0] == "-" or _is_ascii_digit(tok_val[0])))
    )


def _needs_comment_delim_sep(
    last_kind: _TokenKind,
    last_val: str,
    tok_kind: _TokenKind,
    tok_val: str,
) -> bool:
    """Return True if dropping a comment would merge or re-tokenize adjacent tokens."""
    if last_kind == _TokenKind.COLON:
        return tok_kind == _TokenKind.COLON
    if last_kind == _TokenKind.IDENT:
        if tok_kind == _TokenKind.LPAREN:
            return True
        if tok_kind == _TokenKind.DELIM:
            return tok_val in {"-", "\\"} or (tok_val == ">" and last_val.endswith("--"))
        return _starts_ident_continuation(tok_kind, tok_val)
    if last_kind in {_TokenKind.AT_KEYWORD, _TokenKind.HASH}:
        if tok_kind == _TokenKind.DELIM:
            return tok_val in {"-", "\\"} or (tok_val == ">" and last_val.endswith("--"))
        return _starts_ident_continuation(tok_kind, tok_val)
    if last_kind == _TokenKind.NUMBER:
        num_kind, ends_with_exp = _classify_number_token(last_val)
        if num_kind == "percentage":
            return False
        if num_kind == "number":
            if tok_kind == _TokenKind.DELIM:
                return tok_val == "%"
            if tok_kind in {_TokenKind.IDENT, _TokenKind.FUNCTION, _TokenKind.URL}:
                return True
            if tok_kind == _TokenKind.NUMBER and tok_val:
                first = tok_val[0]
                return _is_ascii_digit(first) or (
                    first == "."
                    and "." not in last_val
                    and "e" not in last_val
                    and "E" not in last_val
                )
            return False
        if tok_kind == _TokenKind.DELIM:
            return tok_val in {"-", "\\"} or (tok_val == ">" and last_val.endswith("--"))
        if ends_with_exp and tok_kind == _TokenKind.NUMBER and tok_val.startswith("+"):
            return True
        return _starts_ident_continuation(tok_kind, tok_val)
    if last_kind != _TokenKind.DELIM:
        return False
    if tok_kind == _TokenKind.DELIM:
        return (last_val, tok_val) in _DELIM_PAIRS_NEED_SEP
    if last_val == "-":
        return tok_kind in {
            _TokenKind.IDENT,
            _TokenKind.FUNCTION,
            _TokenKind.URL,
            _TokenKind.NUMBER,
        }
    if last_val == "+":
        return tok_kind == _TokenKind.NUMBER and bool(
            tok_val and (tok_val[0] == "." or _is_ascii_digit(tok_val[0]))
        )
    if last_val == ".":
        return tok_kind == _TokenKind.NUMBER and bool(tok_val and _is_ascii_digit(tok_val[0]))
    if last_val == "#":
        return tok_kind in {_TokenKind.IDENT, _TokenKind.FUNCTION, _TokenKind.URL} or (
            tok_kind == _TokenKind.NUMBER
            and bool(tok_val and (tok_val[0] == "-" or _is_ascii_digit(tok_val[0])))
        )
    if last_val == "@":
        return tok_kind in {_TokenKind.IDENT, _TokenKind.FUNCTION, _TokenKind.URL}
    return False


def _normalize_tokens_text(
    tokens: Sequence[_Token],
    *,
    sep_comments: bool = False,
    sep_ident_comments: bool = False,
) -> str:
    """Normalize whitespace across a token slice while preserving strings and URLs."""
    parts: list[str] = []
    pending_ws = False
    pending_comment = False
    last_kind: _TokenKind | None = None
    last_val = ""
    for tok in tokens:
        if tok.kind == _TokenKind.WHITESPACE:
            if last_kind is not None:
                pending_ws = True
            continue
        if tok.kind == _TokenKind.COMMENT:
            if (sep_comments or sep_ident_comments) and last_kind is not None:
                pending_comment = True
            continue
        need_comment_sep = (
            pending_comment
            and last_kind is not None
            and (
                (sep_comments and last_kind in _SEP_PREV_KINDS and tok.kind in _SEP_NEXT_KINDS)
                or _needs_comment_delim_sep(last_kind, last_val, tok.kind, tok.value)
            )
        )
        if last_kind is not None and (pending_ws or need_comment_sep):
            if _ends_with_unterminated_hex_escape(last_val):
                parts.append("  ")
            elif last_kind == _TokenKind.DELIM and last_val == "\\":
                parts.append("\n")
            else:
                parts.append(" ")
        parts.append(tok.value)
        last_kind = tok.kind
        last_val = tok.value
        pending_ws = False
        pending_comment = False
    return "".join(parts)


def _validate_keyframes_tokens(
    tokens: Sequence[_Token],
    *,
    label: str,
    source: str | None = None,
) -> None:
    """Reject <, >, null, url() newlines, and invalid/trailing-backslash decl values."""
    brace_depth = 0
    group_depth = 0
    in_decl_value = False
    val_tokens: list[_Token] = []
    decl_tok: _Token | None = None

    def _flush_decl() -> None:
        nonlocal in_decl_value, decl_tok
        _validate_value_tokens(
            val_tokens,
            label=label,
            allow_ws_newline=True,
            source=source,
        )
        val_text = _normalize_tokens_text(val_tokens, sep_comments=True)
        if _has_trailing_odd_backslash(val_text):
            err_tok = decl_tok if decl_tok is not None else val_tokens[0]
            raise CSSParseError(
                f"Trailing unescaped backslash in {label}.",
                line=err_tok.line,
                column=err_tok.column,
                source=source,
            )
        val_tokens.clear()
        in_decl_value = False
        decl_tok = None

    for tok in tokens:
        if "\x00" in tok.value:
            raise CSSParseError(
                f"{label} contains a null byte.",
                line=tok.line,
                column=tok.column,
                source=source,
            )
        if "<" in tok.value or ">" in tok.value:
            raise CSSParseError(
                f"Forbidden '<' or '>' character in {label}.",
                line=tok.line,
                column=tok.column,
                source=source,
            )
        if tok.kind == _TokenKind.URL and "\n" in tok.value:
            raise CSSParseError(
                f"Forbidden newline in url() in {label}.",
                line=tok.line,
                column=tok.column,
                source=source,
            )
        if tok.kind == _TokenKind.LBRACE:
            brace_depth += 1
            if in_decl_value:
                val_tokens.append(tok)
            continue
        if tok.kind == _TokenKind.RBRACE:
            if in_decl_value and brace_depth == 1 and group_depth == 0:
                _flush_decl()
            elif in_decl_value:
                val_tokens.append(tok)
            brace_depth -= 1
            continue
        if tok.kind in {_TokenKind.LPAREN, _TokenKind.LBRACKET, _TokenKind.FUNCTION}:
            group_depth += 1
        elif tok.kind in {_TokenKind.RPAREN, _TokenKind.RBRACKET}:
            group_depth -= 1
        if in_decl_value:
            if brace_depth == 1 and group_depth == 0 and tok.kind == _TokenKind.SEMICOLON:
                _flush_decl()
            else:
                val_tokens.append(tok)
        elif brace_depth == 1 and group_depth == 0 and tok.kind == _TokenKind.COLON:
            in_decl_value = True
            decl_tok = tok
    if in_decl_value:
        _flush_decl()


def _decode_string_token(tok: _Token) -> str:
    return _decode_css_escapes(tok.value[1:-1], in_string=True)


def _decode_url_token(tok: _Token) -> str:
    open_idx = tok.value.index("(")
    inner = tok.value[open_idx + 1 : -1].strip()
    return _decode_css_escapes(inner, in_string=False)


def _format_raw_keyframes_body(raw_slice: str) -> str:
    if not raw_slice.strip():
        return ""
    if "\n" not in raw_slice:
        return raw_slice.strip()
    return textwrap.dedent(raw_slice.strip("\n")).strip("\n").rstrip()


def _contains_slot(nodes: Sequence[CSSNode]) -> bool:
    """Return ``True`` if any descendant node is ``@slot;`` (iterative stack)."""
    stack: list[CSSNode] = list(nodes)
    while stack:
        node = stack.pop()
        if isinstance(node, AtRule):
            if node.name == "slot":
                return True
            stack.extend(node.children)
        elif isinstance(node, CSSRule):
            stack.extend(node.children)
        elif isinstance(node, VariantDirective | LayerBlock):
            stack.extend(node.body)
    return False


def _split_apply_utilities(raw_text: str) -> list[str]:
    """Split ``@apply`` utility list on bracket-, paren-, and quote-aware whitespace."""
    out: list[str] = []
    start: int | None = None
    bracket_depth = 0
    paren_depth = 0
    quote: str | None = None
    n = len(raw_text)
    i = 0
    while i < n:
        ch = raw_text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in {'"', "'"}:
            if start is None:
                start = i
            quote = ch
            i += 1
            continue
        if ch == "[":
            if start is None:
                start = i
            bracket_depth += 1
            i += 1
            continue
        if ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            i += 1
            continue
        if ch == "(":
            if start is None:
                start = i
            paren_depth += 1
            i += 1
            continue
        if ch == ")" and paren_depth > 0:
            paren_depth -= 1
            i += 1
            continue
        if bracket_depth == 0 and paren_depth == 0 and ch in " \t\n":
            if start is not None:
                out.append(raw_text[start:i])
                start = None
            i += 1
            continue
        if start is None:
            start = i
        i += 1
    if start is not None:
        out.append(raw_text[start:n])
    return out


@dataclass(frozen=True, slots=True)
class _ParseContext:
    top_level: bool = False
    in_rule: bool = False
    in_utility: bool = False
    in_variant: bool = False
    in_custom_variant: bool = False
    in_keyframes: bool = False
    in_nested_at_rule: bool = False
    in_grouping: bool = False


_TOP_LEVEL_CTX = _ParseContext(top_level=True)


def _build_closer_map(tokens: list[_Token]) -> dict[int, int]:
    """Map every opener token index to its matching closer index in one O(n) pass."""
    closers: dict[int, int] = {}
    stack: list[int] = []
    for idx, tok in enumerate(tokens):
        if tok.kind in {
            _TokenKind.LBRACE,
            _TokenKind.LPAREN,
            _TokenKind.LBRACKET,
            _TokenKind.FUNCTION,
        }:
            stack.append(idx)
        elif tok.kind in {_TokenKind.RBRACE, _TokenKind.RPAREN, _TokenKind.RBRACKET}:
            closers[stack.pop()] = idx
    return closers


# ---------------------------------------------------------------------------
# Recursive-Descent Parser (Depth-Bounded by Tokenizer)
# ---------------------------------------------------------------------------


class _Parser:
    def __init__(self, text: str, tokens: list[_Token], *, source: str | None) -> None:
        self._text = text
        self._tokens = tokens
        self._closers = _build_closer_map(tokens)
        self._pos = 0
        self._source = source

    def _cur(self) -> _Token:
        return self._tokens[self._pos]

    def _error(self, message: str, tok: _Token | None = None) -> CSSParseError:
        t = self._cur() if tok is None else tok
        return CSSParseError(message, line=t.line, column=t.column, source=self._source)

    def _skip_trivia(self) -> None:
        while self._tokens[self._pos].kind in {_TokenKind.WHITESPACE, _TokenKind.COMMENT}:
            self._pos += 1

    def _find_matching_closer(self, open_idx: int) -> int:
        return self._closers[open_idx]

    def _collect_until_delimiter(self, stop_kinds: frozenset[_TokenKind]) -> list[_Token]:
        """Collect tokens until a depth-0 token in ``stop_kinds`` (or ``EOF``)."""
        collected: list[_Token] = []
        depth = 0
        while self._pos < len(self._tokens):
            tok = self._tokens[self._pos]
            if depth == 0 and tok.kind in stop_kinds:
                return collected
            if tok.kind == _TokenKind.EOF:
                return collected
            if tok.kind in {
                _TokenKind.LBRACE,
                _TokenKind.LPAREN,
                _TokenKind.LBRACKET,
                _TokenKind.FUNCTION,
            }:
                depth += 1
            elif tok.kind in {_TokenKind.RBRACE, _TokenKind.RPAREN, _TokenKind.RBRACKET}:
                depth -= 1
            collected.append(tok)
            self._pos += 1
        return collected

    def _peek_rule_or_decl(self) -> _TokenKind:
        """Scan ahead at depth 0 to first ``{``, ``;``, ``}``, or ``EOF``."""
        idx = self._pos
        first = self._tokens[idx]
        # CSS Custom Properties L1 allows balanced `{}` blocks inside `--*: ...;`.
        if first.kind == _TokenKind.IDENT and _decode_css_escapes(first.value).startswith("--"):
            j = idx + 1
            while self._tokens[j].kind in {_TokenKind.WHITESPACE, _TokenKind.COMMENT}:
                j += 1
            if self._tokens[j].kind == _TokenKind.COLON:
                return _TokenKind.SEMICOLON
        depth = 0
        while idx < len(self._tokens):
            kind = self._tokens[idx].kind
            if depth == 0 and kind in {
                _TokenKind.LBRACE,
                _TokenKind.SEMICOLON,
                _TokenKind.RBRACE,
                _TokenKind.EOF,
            }:
                return kind
            if kind in {
                _TokenKind.LBRACE,
                _TokenKind.LPAREN,
                _TokenKind.LBRACKET,
                _TokenKind.FUNCTION,
            }:
                depth += 1
            elif kind in {_TokenKind.RBRACE, _TokenKind.RPAREN, _TokenKind.RBRACKET}:
                depth -= 1
            idx += 1
        return _TokenKind.EOF

    def parse_stylesheet(self) -> Stylesheet:
        nodes: list[CSSNode] = []
        while self._cur().kind != _TokenKind.EOF:
            tok = self._cur()
            if tok.kind == _TokenKind.WHITESPACE:
                self._pos += 1
                continue
            if tok.kind == _TokenKind.COMMENT:
                nodes.append(
                    RawComment(
                        tok.value,
                        important=tok.value.startswith("/*!"),
                        line=tok.line,
                        column=tok.column,
                    )
                )
                self._pos += 1
                continue
            if tok.kind == _TokenKind.SEMICOLON:
                self._pos += 1
                continue
            if tok.kind == _TokenKind.AT_KEYWORD:
                nodes.append(self._parse_at_rule(_TOP_LEVEL_CTX))
                continue
            nodes.append(self._parse_style_rule(_TOP_LEVEL_CTX))
        return Stylesheet(nodes=tuple(nodes), source=self._source)

    def _parse_block_items(
        self,
        ctx: _ParseContext,
        *,
        keep_all_comments: bool,
        keep_important_comments: bool,
    ) -> tuple[list[CSSNode], list[tuple[str, str]], list[ApplyDirective]]:
        """Parse body of an open ``{`` through its matching ``}``."""
        nodes: list[CSSNode] = []
        direct_decls: list[tuple[str, str]] = []
        applies: list[ApplyDirective] = []
        pending_decls: list[tuple[str, str]] = []
        pending_decl_pos: tuple[int, int] | None = None
        wrap_decls = ctx.in_utility or ctx.in_variant or ctx.in_nested_at_rule

        def _flush_pending() -> None:
            nonlocal pending_decl_pos
            if pending_decls and pending_decl_pos is not None:
                nodes.append(
                    CSSRule(
                        selector="&",
                        declarations=tuple(pending_decls),
                        line=pending_decl_pos[0],
                        column=pending_decl_pos[1],
                    )
                )
                pending_decls.clear()
                pending_decl_pos = None

        while self._cur().kind != _TokenKind.RBRACE:
            tok = self._cur()
            if tok.kind == _TokenKind.WHITESPACE:
                self._pos += 1
                continue
            if tok.kind == _TokenKind.COMMENT:
                is_important = tok.value.startswith("/*!")
                if keep_all_comments or (keep_important_comments and is_important):
                    if wrap_decls:
                        _flush_pending()
                    nodes.append(
                        RawComment(
                            tok.value,
                            important=is_important,
                            line=tok.line,
                            column=tok.column,
                        )
                    )
                self._pos += 1
                continue
            if tok.kind == _TokenKind.SEMICOLON:
                self._pos += 1
                continue
            if tok.kind == _TokenKind.AT_KEYWORD:
                parsed = self._parse_at_rule(ctx)
                if isinstance(parsed, ApplyDirective) and ctx.in_rule and not wrap_decls:
                    applies.append(parsed)
                else:
                    if wrap_decls:
                        _flush_pending()
                    nodes.append(parsed)
                continue

            if ctx.in_keyframes:
                nodes.append(self._parse_style_rule(ctx))
                continue

            next_delim = self._peek_rule_or_decl()
            if next_delim == _TokenKind.LBRACE:
                if wrap_decls:
                    _flush_pending()
                nodes.append(self._parse_style_rule(ctx))
                continue
            if not (ctx.in_rule or wrap_decls):
                raise self._error(
                    "Unexpected declaration outside a style rule.",
                    tok,
                )
            decl = self._parse_declaration(allow_empty_custom=True)
            if wrap_decls:
                if pending_decl_pos is None:
                    pending_decl_pos = (tok.line, tok.column)
                pending_decls.append(decl)
            else:
                direct_decls.append(decl)

        if wrap_decls:
            _flush_pending()
        self._pos += 1  # consume '}'
        return nodes, direct_decls, applies

    def _parse_declaration(self, *, allow_empty_custom: bool) -> tuple[str, str]:
        start_tok = self._cur()
        raw_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.SEMICOLON, _TokenKind.RBRACE})
        )
        if self._cur().kind == _TokenKind.SEMICOLON:
            self._pos += 1

        colon_idx = -1
        depth = 0
        for idx, tok in enumerate(raw_tokens):
            if tok.kind in {
                _TokenKind.LPAREN,
                _TokenKind.LBRACKET,
                _TokenKind.LBRACE,
                _TokenKind.FUNCTION,
            }:
                depth += 1
            elif tok.kind in {_TokenKind.RPAREN, _TokenKind.RBRACKET, _TokenKind.RBRACE}:
                depth -= 1
            elif depth == 0 and tok.kind == _TokenKind.COLON:
                colon_idx = idx
                break
        if colon_idx == -1:
            raise self._error("Expected ':' in declaration.", start_tok)

        prop_tokens = raw_tokens[:colon_idx]
        val_tokens = raw_tokens[colon_idx + 1 :]
        core_prop_tokens = [
            t for t in prop_tokens if t.kind not in {_TokenKind.WHITESPACE, _TokenKind.COMMENT}
        ]
        if not core_prop_tokens:
            raise self._error("Empty property name in declaration.", start_tok)
        if len(core_prop_tokens) != 1 or core_prop_tokens[0].kind != _TokenKind.IDENT:
            prop = _normalize_tokens_text(prop_tokens, sep_ident_comments=True)
            raise self._error(f"Invalid property name {prop!r}.", start_tok)
        prop = core_prop_tokens[0].value
        val = _normalize_tokens_text(val_tokens, sep_comments=True)
        if not val and not (allow_empty_custom and _decode_css_escapes(prop).startswith("--")):
            raise self._error(f"Empty value for property {prop!r}.", start_tok)
        return (prop, val)

    def _parse_style_rule(self, ctx: _ParseContext) -> CSSRule:
        start_tok = self._cur()
        selector_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.LBRACE, _TokenKind.SEMICOLON})
        )
        if self._cur().kind != _TokenKind.LBRACE:
            raise self._error("Expected '{' to open style rule.", start_tok)
        selector = _normalize_tokens_text(selector_tokens, sep_ident_comments=True)
        if not selector:
            raise self._error("Empty selector in style rule.", start_tok)
        if all(ch == "\ufffd" for ch in selector):
            raise self._error("Invalid stray null/replacement character.", start_tok)
        self._pos += 1  # consume '{'

        if ctx.in_keyframes:
            child_ctx = _ParseContext(in_rule=True, in_keyframes=False)
            children, decls, applies = self._parse_block_items(
                child_ctx,
                keep_all_comments=False,
                keep_important_comments=False,
            )
            if children or applies:
                raise self._error(
                    "Nested rules and at-rules are not allowed inside @keyframes frames.",
                    start_tok,
                )
            return CSSRule(
                selector=selector,
                declarations=tuple(decls),
                line=start_tok.line,
                column=start_tok.column,
            )

        child_ctx = _ParseContext(
            in_rule=True,
            in_custom_variant=ctx.in_custom_variant,
            in_grouping=ctx.in_grouping,
        )
        children, decls, applies = self._parse_block_items(
            child_ctx,
            keep_all_comments=False,
            keep_important_comments=True,
        )
        return CSSRule(
            selector=selector,
            declarations=tuple(decls),
            children=tuple(children),
            applies=tuple(applies),
            line=start_tok.line,
            column=start_tok.column,
        )

    def _parse_at_rule(self, ctx: _ParseContext) -> CSSNode:
        at_tok = self._cur()
        name = _ascii_lower(_decode_css_escapes(at_tok.value[1:]))
        self._pos += 1

        if name == "import":
            if not ctx.top_level:
                raise self._error("@import is only allowed at top level.", at_tok)
            return self._parse_import(at_tok)

        if name == "reference":
            if not ctx.top_level:
                raise self._error("@reference is only allowed at top level.", at_tok)
            return self._parse_reference(at_tok)

        if name == "source":
            if not ctx.top_level:
                raise self._error("@source is only allowed at top level.", at_tok)
            return self._parse_source(at_tok)

        if name == "theme":
            if not ctx.top_level:
                raise self._error("@theme is only allowed at top level.", at_tok)
            return self._parse_theme(at_tok)

        if name == "utility":
            if not ctx.top_level:
                raise self._error("@utility is only allowed at top level.", at_tok)
            return self._parse_utility(at_tok)

        if name == "custom-variant":
            if not ctx.top_level:
                raise self._error("@custom-variant is only allowed at top level.", at_tok)
            return self._parse_custom_variant(at_tok)

        if name in _UNSUPPORTED_AT_RULES:
            if not ctx.top_level:
                raise self._error(f"@{name} is only allowed at top level.", at_tok)
            return self._parse_unsupported(at_tok, name)

        if name == "layer":
            if ctx.in_keyframes:
                raise self._error("@layer is not allowed inside @keyframes.", at_tok)
            return self._parse_layer(at_tok, ctx)

        if name == "keyframes":
            if ctx.in_rule or ctx.in_utility or ctx.in_variant or ctx.in_custom_variant:
                raise self._error("@keyframes is not allowed inside style rules.", at_tok)
            if ctx.in_keyframes:
                raise self._error("Nested @keyframes is not allowed.", at_tok)
            return self._parse_keyframes(at_tok)

        if name == "variant":
            if ctx.in_keyframes or (
                not ctx.in_rule
                and not ctx.in_utility
                and not ctx.in_variant
                and not ctx.in_custom_variant
            ):
                raise self._error(
                    "@variant is only allowed inside rules, @utility, @variant, "
                    "or @custom-variant.",
                    at_tok,
                )
            return self._parse_variant(at_tok, ctx)

        if name == "apply":
            if ctx.in_keyframes or not (ctx.in_rule or ctx.in_utility or ctx.in_variant):
                raise self._error(
                    "@apply is only allowed inside style rules, @utility, or @variant.",
                    at_tok,
                )
            return self._parse_apply(at_tok)

        if name == "slot":
            if not ctx.in_custom_variant:
                raise self._error("@slot is only allowed inside @custom-variant blocks.", at_tok)
            return self._parse_slot(at_tok)

        if name in _GROUPING_AT_RULES:
            if ctx.in_keyframes:
                raise self._error(f"@{name} is not allowed inside @keyframes.", at_tok)
            return self._parse_grouping_at_rule(at_tok, name, ctx)

        if name in _DECLARATION_AT_RULES:
            if ctx.in_rule or ctx.in_utility or ctx.in_variant or ctx.in_custom_variant:
                raise self._error(f"@{name} is not allowed inside style rules.", at_tok)
            if ctx.in_keyframes:
                raise self._error(f"@{name} is not allowed inside @keyframes.", at_tok)
            return self._parse_declaration_at_rule(at_tok, name)

        if name in _STATEMENT_AT_RULES:
            if not ctx.top_level:
                raise self._error(f"@{name} is only allowed at top level.", at_tok)
            params = self._collect_until_delimiter(
                frozenset({_TokenKind.SEMICOLON, _TokenKind.LBRACE})
            )
            if self._cur().kind != _TokenKind.SEMICOLON:
                raise self._error(f"Expected ';' to terminate @{name}.", at_tok)
            self._pos += 1
            return AtRule(
                name=name,
                params=_normalize_tokens_text(params, sep_comments=True),
                line=at_tok.line,
                column=at_tok.column,
            )

        if ctx.in_keyframes:
            raise self._error(f"Unexpected @{name} inside @keyframes.", at_tok)
        return self._parse_generic_at_rule(at_tok, name)

    def _parse_target_string(self, directive_name: str, at_tok: _Token) -> str:
        self._skip_trivia()
        tok = self._cur()
        if tok.kind == _TokenKind.STRING:
            target = _decode_string_token(tok)
            self._pos += 1
        elif tok.kind == _TokenKind.URL:
            target = _decode_url_token(tok)
            self._pos += 1
        elif (
            tok.kind == _TokenKind.FUNCTION
            and _ascii_lower(_decode_css_escapes(tok.value[:-1])) == "url"
        ):
            self._pos += 1
            self._skip_trivia()
            str_tok = self._cur()
            if str_tok.kind != _TokenKind.STRING:
                raise self._error(
                    f"Expected quoted string inside url() in @{directive_name}.", str_tok
                )
            target = _decode_string_token(str_tok)
            self._pos += 1
            self._skip_trivia()
            if self._cur().kind != _TokenKind.RPAREN:
                raise self._error(f"Expected ')' after url() target in @{directive_name}.", at_tok)
            self._pos += 1
        else:
            raise self._error(f"Expected string or url() target in @{directive_name}.", tok)
        if not target:
            raise self._error(f"Empty target in @{directive_name}.", tok)
        return target

    def _parse_import_option_paren(
        self,
        opt_name: str,
        fn_tok: _Token,
        *,
        allow_quoted: bool,
        allow_dotted: bool,
    ) -> str:
        close_idx = self._find_matching_closer(self._pos)
        inner = [
            t
            for t in self._tokens[self._pos + 1 : close_idx]
            if t.kind not in {_TokenKind.WHITESPACE, _TokenKind.COMMENT}
        ]
        raw_inner = self._tokens[self._pos + 1 : close_idx]
        self._pos = close_idx + 1
        if not inner:
            raise self._error(f"Empty {opt_name}() option in @import.", fn_tok)
        if opt_name == "supports":
            return _normalize_tokens_text(raw_inner, sep_comments=True)
        if allow_quoted and len(inner) == 1 and inner[0].kind == _TokenKind.STRING:
            val = _decode_string_token(inner[0])
            if not val:
                raise self._error(f"Empty {opt_name}() string in @import.", fn_tok)
            if opt_name == "source":
                for ch in val:
                    if ch in {"\x00", "<", ">"} or ord(ch) < 0x20 or ord(ch) == 0x7F:
                        raise self._error(
                            f"Forbidden character {ch!r} in {opt_name}() path in @import.",
                            inner[0],
                        )
            return val
        if opt_name == "source":
            if len(inner) != 1 or inner[0].kind != _TokenKind.IDENT:
                raise self._error("Invalid source() argument in @import.", fn_tok)
            val = _ascii_lower(_decode_css_escapes(inner[0].value))
            if val != "none":
                raise self._error(
                    f"Expected source(none) or quoted path in @import, got {inner[0].value!r}.",
                    fn_tok,
                )
            return "none"
        if allow_dotted:
            parts: list[str] = []
            for idx, tok in enumerate(inner):
                if idx > 0 and tok.start != inner[idx - 1].end:
                    gap = self._text[inner[idx - 1].end : tok.start]
                    kind_msg = "Comments are" if "/*" in gap else "Whitespace is"
                    raise self._error(f"{kind_msg} not allowed inside {opt_name}().", fn_tok)
                if idx % 2 == 0:
                    if tok.kind != _TokenKind.IDENT:
                        raise self._error(f"Invalid {opt_name}() name in @import.", fn_tok)
                    seg = _decode_css_escapes(tok.value)
                    _validate_decoded_ident(
                        seg,
                        label=f"{opt_name}() name in @import",
                        line=tok.line,
                        column=tok.column,
                        source=self._source,
                    )
                    parts.append(seg)
                else:
                    if tok.kind != _TokenKind.DELIM or tok.value != ".":
                        raise self._error(f"Invalid {opt_name}() name in @import.", fn_tok)
                    parts.append(tok.value)
            if len(inner) % 2 == 0:
                raise self._error(f"Trailing '.' in {opt_name}() option.", fn_tok)
            return "".join(parts)
        if len(inner) != 1 or inner[0].kind != _TokenKind.IDENT:
            raise self._error(f"Invalid {opt_name}() value in @import.", fn_tok)
        val = _decode_css_escapes(inner[0].value)
        _validate_decoded_ident(
            val,
            label=f"{opt_name}() value in @import",
            line=inner[0].line,
            column=inner[0].column,
            source=self._source,
        )
        return val

    def _parse_import(self, at_tok: _Token) -> ImportDirective:
        target = self._parse_target_string("import", at_tok)
        norm = target.removesuffix(".css")
        is_framework = norm in _FRAMEWORK_IMPORT_NAMES or norm.startswith(
            _FRAMEWORK_IMPORT_PREFIXES
        )
        options: dict[str, str | bool] = {}
        media_tokens: list[_Token] = []

        while True:
            trivia_start = self._pos
            self._skip_trivia()
            tok = self._cur()
            if tok.kind == _TokenKind.SEMICOLON:
                self._pos += 1
                break
            if tok.kind == _TokenKind.LBRACE:
                raise self._error("@import cannot have a block body.", tok)
            if tok.kind == _TokenKind.EOF:
                raise self._error("Expected ';' to terminate @import.", at_tok)

            if tok.kind == _TokenKind.FUNCTION:
                fn_name = _ascii_lower(_decode_css_escapes(tok.value[:-1]))
                if fn_name in {"source", "prefix", "layer", "supports"}:
                    if not is_framework and fn_name in {"source", "prefix"}:
                        raise self._error(
                            f"Framework-only @import option '{fn_name}()' is only allowed on "
                            "pywind/tailwindcss imports.",
                            tok,
                        )
                    if fn_name in options:
                        raise self._error(f"Duplicate {fn_name}() option in @import.", tok)
                    if is_framework and fn_name == "supports":
                        raise self._error("Unknown framework @import option 'supports()'.", tok)
                    if not is_framework:
                        if fn_name == "layer" and ("supports" in options or media_tokens):
                            raise self._error(
                                "Invalid @import option order: layer() must appear before "
                                "supports() and media query.",
                                tok,
                            )
                        if fn_name == "supports" and media_tokens:
                            raise self._error(
                                "Invalid @import option order: supports() must appear before "
                                "media query.",
                                tok,
                            )
                    opt_val = self._parse_import_option_paren(
                        fn_name,
                        tok,
                        allow_quoted=(fn_name == "source"),
                        allow_dotted=(fn_name == "layer"),
                    )
                    options[fn_name] = opt_val
                    continue
                if is_framework:
                    raise self._error(f"Unknown framework @import option '{tok.value})'.", tok)

            if tok.kind == _TokenKind.IDENT:
                kw = _ascii_lower(_decode_css_escapes(tok.value))
                if kw == "layer":
                    if "layer" in options:
                        raise self._error("Duplicate layer option in @import.", tok)
                    if not is_framework and ("supports" in options or media_tokens):
                        raise self._error(
                            "Invalid @import option order: layer must appear before "
                            "supports() and media query.",
                            tok,
                        )
                    options["layer"] = True
                    self._pos += 1
                    continue
                if kw == "important":
                    if not is_framework:
                        raise self._error(
                            "Framework-only @import option 'important' is only allowed on "
                            "pywind/tailwindcss imports.",
                            tok,
                        )
                    if "important" in options:
                        raise self._error("Duplicate important option in @import.", tok)
                    options["important"] = True
                    self._pos += 1
                    continue
                if is_framework and kw in {"source", "prefix"}:
                    raise self._error(f"@import option '{kw}' requires parentheses.", tok)
                if is_framework:
                    raise self._error(f"Unknown framework @import option {tok.value!r}.", tok)

            if is_framework:
                raise self._error(f"Unexpected token {tok.value!r} in @import.", tok)
            if media_tokens:
                media_tokens.extend(self._tokens[trivia_start : self._pos])
            if tok.kind in {_TokenKind.LPAREN, _TokenKind.LBRACKET, _TokenKind.FUNCTION}:
                close_idx = self._find_matching_closer(self._pos)
                media_tokens.extend(self._tokens[self._pos : close_idx + 1])
                self._pos = close_idx + 1
            else:
                media_tokens.append(tok)
                self._pos += 1

        if media_tokens:
            media = _normalize_tokens_text(media_tokens, sep_comments=True)
            if media:
                options["media"] = media
        return ImportDirective(
            target=target, options=options, line=at_tok.line, column=at_tok.column
        )

    def _parse_reference(self, at_tok: _Token) -> ReferenceDirective:
        target = self._parse_target_string("reference", at_tok)
        self._skip_trivia()
        if self._cur().kind != _TokenKind.SEMICOLON:
            raise self._error("Expected ';' after @reference target.", self._cur())
        self._pos += 1
        return ReferenceDirective(target=target, line=at_tok.line, column=at_tok.column)

    def _parse_source(self, at_tok: _Token) -> SourceDirective:
        self._skip_trivia()
        negated = False
        tok = self._cur()
        if tok.kind == _TokenKind.IDENT and _ascii_lower(_decode_css_escapes(tok.value)) == "not":
            negated = True
            self._pos += 1
            self._skip_trivia()
            tok = self._cur()

        if tok.kind == _TokenKind.STRING:
            path = _decode_string_token(tok)
            if not path:
                raise self._error("@source path must not be empty.", tok)
            self._pos += 1
            self._skip_trivia()
            if self._cur().kind != _TokenKind.SEMICOLON:
                raise self._error("Expected ';' after @source path.", self._cur())
            self._pos += 1
            return SourceDirective(
                path=path, negated=negated, inline=None, line=at_tok.line, column=at_tok.column
            )

        if (
            tok.kind == _TokenKind.FUNCTION
            and _ascii_lower(_decode_css_escapes(tok.value[:-1])) == "inline"
        ):
            close_idx = self._find_matching_closer(self._pos)
            inner = [
                t
                for t in self._tokens[self._pos + 1 : close_idx]
                if t.kind not in {_TokenKind.WHITESPACE, _TokenKind.COMMENT}
            ]
            self._pos = close_idx + 1
            if len(inner) != 1 or inner[0].kind != _TokenKind.STRING:
                raise self._error("@source inline(...) requires a single quoted string.", tok)
            expr = _decode_string_token(inner[0])
            self._skip_trivia()
            if self._cur().kind != _TokenKind.SEMICOLON:
                raise self._error("Expected ';' after @source inline(...).", self._cur())
            self._pos += 1
            expand_source_inline(
                expr, line=inner[0].line, column=inner[0].column, source=self._source
            )
            return SourceDirective(
                path=None, negated=negated, inline=expr, line=at_tok.line, column=at_tok.column
            )

        raise self._error(
            'Expected quoted path or inline("...") in @source directive.',
            tok,
        )

    def _parse_layer_name(self, first_tok: _Token) -> str:
        if first_tok.kind != _TokenKind.IDENT:
            raise self._error(f"Invalid layer name {first_tok.value!r}.", first_tok)
        first_part = _decode_css_escapes(first_tok.value)
        _validate_decoded_ident(
            first_part,
            label="layer name",
            line=first_tok.line,
            column=first_tok.column,
            source=self._source,
        )
        parts = [first_part]
        last_end = first_tok.end
        self._pos += 1
        while self._pos < len(self._tokens):
            tok = self._cur()
            if tok.kind == _TokenKind.DELIM and tok.value == ".":
                if tok.start != last_end:
                    gap = self._text[last_end : tok.start]
                    kind_msg = "Comments are" if "/*" in gap else "Whitespace is"
                    raise self._error(f"{kind_msg} not allowed around '.' in layer name.", tok)
                self._pos += 1
                nxt = self._cur()
                if nxt.kind != _TokenKind.IDENT or nxt.start != tok.end:
                    raise self._error("Expected identifier after '.' in layer name.", nxt)
                seg = _decode_css_escapes(nxt.value)
                _validate_decoded_ident(
                    seg,
                    label="layer name",
                    line=nxt.line,
                    column=nxt.column,
                    source=self._source,
                )
                parts.append(seg)
                last_end = nxt.end
                self._pos += 1
                continue
            break
        return ".".join(parts)

    def _parse_layer(self, at_tok: _Token, ctx: _ParseContext) -> LayerOrderDirective | LayerBlock:
        self._skip_trivia()
        if self._cur().kind == _TokenKind.LBRACE:
            self._pos += 1
            body, _, _ = self._parse_block_items(
                _ParseContext(
                    top_level=False,
                    in_rule=ctx.in_rule,
                    in_utility=ctx.in_utility,
                    in_variant=ctx.in_variant,
                    in_custom_variant=ctx.in_custom_variant,
                    in_nested_at_rule=ctx.in_nested_at_rule or ctx.in_rule,
                    in_grouping=ctx.in_grouping,
                ),
                keep_all_comments=not ctx.in_rule,
                keep_important_comments=True,
            )
            return LayerBlock(name="", body=tuple(body), line=at_tok.line, column=at_tok.column)

        if self._cur().kind == _TokenKind.SEMICOLON:
            raise self._error("Empty @layer statement.", at_tok)
        if self._cur().kind == _TokenKind.EOF:
            raise self._error("Expected layer name, '{', or ';' after @layer.", at_tok)

        layers: list[str] = [self._parse_layer_name(self._cur())]
        while True:
            self._skip_trivia()
            tok = self._cur()
            if tok.kind == _TokenKind.COMMA:
                self._pos += 1
                self._skip_trivia()
                layers.append(self._parse_layer_name(self._cur()))
                continue
            if tok.kind == _TokenKind.SEMICOLON:
                if (
                    ctx.in_rule
                    or ctx.in_utility
                    or ctx.in_variant
                    or ctx.in_custom_variant
                    or ctx.in_grouping
                ):
                    raise self._error(
                        "@layer order statement is not allowed inside a rule, "
                        "@utility, @variant, @custom-variant, or grouping at-rule.",
                        at_tok,
                    )
                self._pos += 1
                return LayerOrderDirective(
                    layers=tuple(layers), line=at_tok.line, column=at_tok.column
                )
            if tok.kind == _TokenKind.LBRACE:
                if len(layers) != 1:
                    raise self._error(
                        "Named @layer block accepts only a single layer name.", at_tok
                    )
                self._pos += 1
                body, _, _ = self._parse_block_items(
                    _ParseContext(
                        top_level=False,
                        in_rule=ctx.in_rule,
                        in_utility=ctx.in_utility,
                        in_variant=ctx.in_variant,
                        in_custom_variant=ctx.in_custom_variant,
                        in_nested_at_rule=ctx.in_nested_at_rule or ctx.in_rule,
                        in_grouping=ctx.in_grouping,
                    ),
                    keep_all_comments=not ctx.in_rule,
                    keep_important_comments=True,
                )
                return LayerBlock(
                    name=layers[0], body=tuple(body), line=at_tok.line, column=at_tok.column
                )
            raise self._error(f"Unexpected token {tok.value!r} in @layer.", tok)

    def _parse_theme(self, at_tok: _Token) -> ThemeBlock:
        flags: set[str] = set()
        while True:
            self._skip_trivia()
            tok = self._cur()
            if tok.kind == _TokenKind.LBRACE:
                break
            if tok.kind == _TokenKind.IDENT:
                flag = _ascii_lower(_decode_css_escapes(tok.value))
                if flag not in _VALID_THEME_FLAGS:
                    raise self._error(f"Unknown @theme flag {tok.value!r}.", tok)
                flags.add(flag)
                self._pos += 1
                continue
            raise self._error("Expected '{' or valid flag in @theme directive.", tok)

        self._pos += 1  # consume '{'
        variables: list[tuple[str, str]] = []
        keyframes: list[KeyframesBlock] = []

        while self._cur().kind != _TokenKind.RBRACE:
            tok = self._cur()
            if tok.kind in {_TokenKind.WHITESPACE, _TokenKind.COMMENT, _TokenKind.SEMICOLON}:
                self._pos += 1
                continue
            if tok.kind == _TokenKind.AT_KEYWORD:
                sub_name = _ascii_lower(_decode_css_escapes(tok.value[1:]))
                if sub_name == "keyframes":
                    self._pos += 1
                    keyframes.append(self._parse_keyframes(tok))
                    continue
                raise self._error(
                    f"@{sub_name} is not allowed inside @theme "
                    "(only custom properties and @keyframes).",
                    tok,
                )
            if tok.kind == _TokenKind.IDENT:
                decoded_name = _decode_css_escapes(tok.value)
                if decoded_name.startswith("--"):
                    if self._peek_rule_or_decl() == _TokenKind.LBRACE:
                        raise self._error("Style rules are not allowed inside @theme.", tok)
                    bad_ch = _find_forbidden_ident_char(decoded_name)
                    if bad_ch is not None:
                        if bad_ch == "*" and "/*" not in decoded_name and "*/" not in decoded_name:
                            raise self._error(
                                f"Invalid @theme wildcard token {decoded_name!r} "
                                "(escaped '*' is not a wildcard).",
                                tok,
                            )
                        raise self._error(
                            f"Forbidden character {bad_ch!r} in @theme variable name "
                            f"{decoded_name!r}.",
                            tok,
                        )
                    raw_name = decoded_name
                    self._pos += 1
                    nxt = self._cur()
                    if nxt.kind == _TokenKind.DELIM and nxt.value == "*":
                        if nxt.start != tok.end or not raw_name.endswith("-"):
                            raise self._error(
                                f"Invalid @theme wildcard token {raw_name + nxt.value!r}.", tok
                            )
                        raw_name = f"{raw_name}*"
                        self._pos += 1
                    self._skip_trivia()
                    if self._cur().kind != _TokenKind.COLON:
                        raise self._error(
                            f"Expected ':' after theme variable {raw_name!r}.", self._cur()
                        )
                    self._pos += 1
                    val_tokens = self._collect_until_delimiter(
                        frozenset({_TokenKind.SEMICOLON, _TokenKind.RBRACE})
                    )
                    if self._cur().kind == _TokenKind.SEMICOLON:
                        self._pos += 1
                    _validate_value_tokens(
                        val_tokens,
                        label=f"@theme variable {raw_name!r}",
                        allow_ws_newline=True,
                        source=self._source,
                    )
                    val = _normalize_tokens_text(val_tokens, sep_comments=True)
                    if _has_trailing_odd_backslash(val):
                        raise self._error(
                            f"Trailing unescaped backslash in @theme variable {raw_name!r}.",
                            tok,
                        )
                    if raw_name.endswith("*"):
                        if raw_name != "--*" and not raw_name.endswith("-*"):
                            raise self._error(f"Invalid @theme wildcard token {raw_name!r}.", tok)
                        core_val_tokens = [
                            t
                            for t in val_tokens
                            if t.kind not in {_TokenKind.WHITESPACE, _TokenKind.COMMENT}
                        ]
                        if (
                            len(core_val_tokens) != 1
                            or core_val_tokens[0].kind != _TokenKind.IDENT
                            or _ascii_lower(_decode_css_escapes(core_val_tokens[0].value))
                            != "initial"
                        ):
                            raise self._error(
                                f"Wildcard @theme token {raw_name!r} can only be set to 'initial', "
                                f"got {val!r}.",
                                tok,
                            )
                        val = "initial"
                    variables.append((raw_name, val))
                    continue
            if self._peek_rule_or_decl() == _TokenKind.LBRACE:
                raise self._error("Style rules are not allowed inside @theme.", tok)
            raise self._error(
                f"Only custom properties (--*) and @keyframes are allowed inside @theme, "
                f"got {tok.value!r}.",
                tok,
            )

        self._pos += 1  # consume '}'
        return ThemeBlock(
            flags=frozenset(flags),
            variables=tuple(variables),
            keyframes=tuple(keyframes),
            line=at_tok.line,
            column=at_tok.column,
        )

    def _parse_keyframes(self, at_tok: _Token) -> KeyframesBlock:
        self._skip_trivia()
        name_tok = self._cur()
        if name_tok.kind == _TokenKind.IDENT:
            kf_name = _decode_css_escapes(name_tok.value)
        elif name_tok.kind == _TokenKind.STRING:
            kf_name = _decode_string_token(name_tok)
            if not kf_name:
                raise self._error("Empty @keyframes name.", name_tok)
        else:
            raise self._error("Expected identifier or string name for @keyframes.", name_tok)
        _validate_decoded_ident(
            kf_name,
            label="@keyframes name",
            line=name_tok.line,
            column=name_tok.column,
            source=self._source,
        )
        self._pos += 1
        self._skip_trivia()
        lbrace = self._cur()
        if lbrace.kind != _TokenKind.LBRACE:
            raise self._error("Expected '{' to open @keyframes block.", lbrace)
        close_idx = self._find_matching_closer(self._pos)
        raw_slice = self._text[lbrace.end : self._tokens[close_idx].start]
        body_start = self._pos + 1
        self._pos += 1
        nodes, _, _ = self._parse_block_items(
            _ParseContext(in_keyframes=True),
            keep_all_comments=False,
            keep_important_comments=False,
        )
        _validate_keyframes_tokens(
            self._tokens[body_start:close_idx],
            label=f"@keyframes {kf_name!r}",
            source=self._source,
        )
        rules = tuple(n for n in nodes if isinstance(n, CSSRule))
        return KeyframesBlock(
            name=kf_name,
            rules=rules,
            raw_body=_format_raw_keyframes_body(raw_slice),
            line=at_tok.line,
            column=at_tok.column,
        )

    def _parse_utility(self, at_tok: _Token) -> UtilityBlock:
        self._skip_trivia()
        name_tok = self._cur()
        if name_tok.kind != _TokenKind.IDENT or not _is_ascii_alnum_dash_underscore(name_tok.value):
            raise self._error(f"Invalid @utility name {name_tok.value!r}.", name_tok)
        util_name = name_tok.value
        functional = False
        self._pos += 1
        nxt = self._cur()
        if nxt.kind == _TokenKind.DELIM and nxt.value == "*":
            if nxt.start != name_tok.end or not util_name.endswith("-") or len(util_name) < 2:
                raise self._error(
                    f"Invalid functional @utility wildcard {util_name + nxt.value!r}.", name_tok
                )
            util_name = util_name[:-1]
            functional = True
            self._pos += 1

        self._skip_trivia()
        lbrace = self._cur()
        if lbrace.kind != _TokenKind.LBRACE:
            raise self._error("Expected '{' to open @utility block.", lbrace)
        close_idx = self._find_matching_closer(self._pos)
        raw_body = self._text[lbrace.end : self._tokens[close_idx].start].strip()
        self._pos += 1
        nodes, _, _ = self._parse_block_items(
            _ParseContext(in_utility=True),
            keep_all_comments=True,
            keep_important_comments=True,
        )
        return UtilityBlock(
            name=util_name,
            functional=functional,
            body=raw_body,
            nodes=tuple(nodes),
            line=at_tok.line,
            column=at_tok.column,
        )

    def _parse_custom_variant(self, at_tok: _Token) -> CustomVariantDirective:
        self._skip_trivia()
        name_tok = self._cur()
        if name_tok.kind != _TokenKind.IDENT or not _is_ascii_alnum_dash_underscore(name_tok.value):
            raise self._error(f"Invalid @custom-variant name {name_tok.value!r}.", name_tok)
        var_name = name_tok.value
        self._pos += 1
        self._skip_trivia()
        tok = self._cur()

        if tok.kind == _TokenKind.LPAREN:
            close_idx = self._find_matching_closer(self._pos)
            inner_tokens = self._tokens[self._pos + 1 : close_idx]
            selector = _normalize_tokens_text(inner_tokens, sep_ident_comments=True)
            if not selector:
                raise self._error("Empty selector in @custom-variant.", tok)
            self._pos = close_idx + 1
            self._skip_trivia()
            if self._cur().kind != _TokenKind.SEMICOLON:
                raise self._error("Expected ';' after @custom-variant selector.", self._cur())
            self._pos += 1
            return CustomVariantDirective(
                name=var_name,
                selector=selector,
                body=None,
                line=at_tok.line,
                column=at_tok.column,
            )

        if tok.kind == _TokenKind.LBRACE:
            close_idx = self._find_matching_closer(self._pos)
            raw_body = self._text[tok.end : self._tokens[close_idx].start].strip()
            self._pos += 1
            nodes, _, _ = self._parse_block_items(
                _ParseContext(in_custom_variant=True),
                keep_all_comments=True,
                keep_important_comments=True,
            )
            if not _contains_slot(nodes):
                raise self._error(
                    "@custom-variant block must contain at least one @slot; directive.",
                    at_tok,
                )
            return CustomVariantDirective(
                name=var_name,
                selector=None,
                body=raw_body,
                nodes=tuple(nodes),
                line=at_tok.line,
                column=at_tok.column,
            )

        raise self._error("Expected '(' or '{' in @custom-variant directive.", tok)

    def _parse_variant(self, at_tok: _Token, ctx: _ParseContext) -> VariantDirective:
        name_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.LBRACE, _TokenKind.SEMICOLON})
        )
        if self._cur().kind != _TokenKind.LBRACE:
            raise self._error(
                "@variant requires a '{ ... }' block (use @custom-variant to define variants).",
                at_tok,
            )
        trimmed_start = 0
        trimmed_end = len(name_tokens)
        while trimmed_start < trimmed_end and name_tokens[trimmed_start].kind in {
            _TokenKind.WHITESPACE,
            _TokenKind.COMMENT,
        }:
            trimmed_start += 1
        while trimmed_end > trimmed_start and name_tokens[trimmed_end - 1].kind in {
            _TokenKind.WHITESPACE,
            _TokenKind.COMMENT,
        }:
            trimmed_end -= 1
        core = name_tokens[trimmed_start:trimmed_end]
        if not core:
            raise self._error("Missing variant name in @variant.", at_tok)
        depth = 0
        for t in core:
            if t.kind in {_TokenKind.LBRACKET, _TokenKind.LPAREN, _TokenKind.FUNCTION}:
                depth += 1
            elif t.kind in {_TokenKind.RBRACKET, _TokenKind.RPAREN}:
                depth -= 1
            elif t.kind == _TokenKind.WHITESPACE and depth == 0:
                raise self._error("Variant name in @variant cannot contain whitespace.", t)
            elif t.kind == _TokenKind.COMMENT and depth == 0:
                raise self._error(
                    "Variant name in @variant cannot contain whitespace or comments.", t
                )
        variant_name = _normalize_tokens_text(core, sep_ident_comments=True)
        self._pos += 1  # consume '{'
        nodes, _, _ = self._parse_block_items(
            _ParseContext(
                in_variant=True,
                in_custom_variant=ctx.in_custom_variant,
                in_grouping=ctx.in_grouping,
            ),
            keep_all_comments=True,
            keep_important_comments=True,
        )
        return VariantDirective(
            name=variant_name, body=tuple(nodes), line=at_tok.line, column=at_tok.column
        )

    def _parse_apply(self, at_tok: _Token) -> ApplyDirective:
        raw_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.SEMICOLON, _TokenKind.LBRACE, _TokenKind.RBRACE})
        )
        if self._cur().kind != _TokenKind.SEMICOLON:
            raise self._error("Expected ';' to terminate @apply.", at_tok)
        self._pos += 1
        raw_text = "".join(" " if t.kind == _TokenKind.COMMENT else t.value for t in raw_tokens)
        utilities = tuple(_split_apply_utilities(raw_text))
        if not utilities:
            raise self._error("@apply requires at least one utility class.", at_tok)
        return ApplyDirective(utilities=utilities, line=at_tok.line, column=at_tok.column)

    def _parse_slot(self, at_tok: _Token) -> AtRule:
        self._skip_trivia()
        if self._cur().kind != _TokenKind.SEMICOLON:
            raise self._error("@slot must be immediately terminated with ';'.", self._cur())
        self._pos += 1
        return AtRule(name="slot", line=at_tok.line, column=at_tok.column)

    def _parse_unsupported(self, at_tok: _Token, name: str) -> UnsupportedDirective:
        self._collect_until_delimiter(frozenset({_TokenKind.SEMICOLON, _TokenKind.LBRACE}))
        delim = self._cur()
        if delim.kind == _TokenKind.SEMICOLON:
            end_pos = delim.end
            self._pos += 1
        elif delim.kind == _TokenKind.LBRACE:
            close_idx = self._find_matching_closer(self._pos)
            end_pos = self._tokens[close_idx].end
            self._pos = close_idx + 1
        else:
            raise self._error(f"Expected ';' or '{{' to terminate @{name}.", at_tok)
        raw = self._text[at_tok.start : end_pos]
        return UnsupportedDirective(name=name, raw=raw, line=at_tok.line, column=at_tok.column)

    def _parse_grouping_at_rule(self, at_tok: _Token, name: str, ctx: _ParseContext) -> AtRule:
        param_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.LBRACE, _TokenKind.SEMICOLON})
        )
        lbrace = self._cur()
        if lbrace.kind != _TokenKind.LBRACE:
            raise self._error(f"Expected '{{' to open @{name} block.", at_tok)
        if ctx.in_grouping:
            raw_body = ""
        else:
            close_idx = self._find_matching_closer(self._pos)
            raw_body = self._text[lbrace.end : self._tokens[close_idx].start].strip()
        self._pos += 1
        child_ctx = _ParseContext(
            in_rule=ctx.in_rule,
            in_utility=ctx.in_utility,
            in_variant=ctx.in_variant,
            in_custom_variant=ctx.in_custom_variant,
            in_nested_at_rule=ctx.in_nested_at_rule or ctx.in_rule,
            in_grouping=True,
        )
        children, _, _ = self._parse_block_items(
            child_ctx,
            keep_all_comments=not ctx.in_rule,
            keep_important_comments=True,
        )
        return AtRule(
            name=name,
            params=_normalize_tokens_text(param_tokens, sep_comments=True),
            body=raw_body,
            children=tuple(children),
            line=at_tok.line,
            column=at_tok.column,
        )

    def _parse_declaration_at_rule(self, at_tok: _Token, name: str) -> AtRule:
        param_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.LBRACE, _TokenKind.SEMICOLON})
        )
        params = _normalize_tokens_text(param_tokens, sep_comments=True)
        if name == "property" and not params:
            raise self._error("@property requires a custom property name.", at_tok)
        lbrace = self._cur()
        if lbrace.kind != _TokenKind.LBRACE:
            raise self._error(f"Expected '{{' to open @{name} block.", at_tok)
        close_idx = self._find_matching_closer(self._pos)
        raw_body = self._text[lbrace.end : self._tokens[close_idx].start].strip()
        self._pos += 1

        children: list[CSSNode] = []
        decls: list[tuple[str, str]] = []
        decl_pos: tuple[int, int] = (at_tok.line, at_tok.column)
        while self._cur().kind != _TokenKind.RBRACE:
            tok = self._cur()
            if tok.kind in {_TokenKind.WHITESPACE, _TokenKind.COMMENT, _TokenKind.SEMICOLON}:
                self._pos += 1
                continue
            if tok.kind == _TokenKind.AT_KEYWORD:
                sub_name = _ascii_lower(_decode_css_escapes(tok.value[1:]))
                self._pos += 1
                children.append(self._parse_generic_at_rule(tok, sub_name))
                continue
            if not decls:
                decl_pos = (tok.line, tok.column)
            decls.append(self._parse_declaration(allow_empty_custom=True))
        self._pos += 1  # consume '}'
        if decls:
            children.insert(
                0,
                CSSRule(
                    selector="",
                    declarations=tuple(decls),
                    line=decl_pos[0],
                    column=decl_pos[1],
                ),
            )
        return AtRule(
            name=name,
            params=params,
            body=raw_body,
            children=tuple(children),
            line=at_tok.line,
            column=at_tok.column,
        )

    def _parse_generic_at_rule(self, at_tok: _Token, name: str) -> AtRule:
        param_tokens = self._collect_until_delimiter(
            frozenset({_TokenKind.LBRACE, _TokenKind.SEMICOLON})
        )
        params = _normalize_tokens_text(param_tokens, sep_comments=True)
        tok = self._cur()
        if tok.kind == _TokenKind.SEMICOLON:
            self._pos += 1
            return AtRule(name=name, params=params, line=at_tok.line, column=at_tok.column)
        if tok.kind == _TokenKind.LBRACE:
            close_idx = self._find_matching_closer(self._pos)
            raw_body = self._text[tok.end : self._tokens[close_idx].start].strip()
            self._pos = close_idx + 1
            return AtRule(
                name=name, params=params, body=raw_body, line=at_tok.line, column=at_tok.column
            )
        raise self._error(f"Expected ';' or '{{' to terminate @{name}.", at_tok)


def parse_css(css: str, *, source: str | None = None) -> Stylesheet:
    """Parse Tailwind v4 / PyWind CSS-first syntax into a typed :class:`Stylesheet` AST."""
    normalized = _preprocess_css(css)
    tokens = _tokenize(normalized, source=source)
    return _Parser(normalized, tokens, source=source).parse_stylesheet()


# ---------------------------------------------------------------------------
# Bounded @source inline(...) Brace Expansion
# ---------------------------------------------------------------------------


_INT_RANGE_CHARS: Final[frozenset[str]] = frozenset("0123456789+-.")


@dataclass(slots=True)
class _Budget:
    max_results: int
    max_depth: int
    max_token_len: int
    max_total_chars: int
    line: int | None
    column: int | None
    source: str | None
    raw_emitted: int = 0
    total_chars: int = 0
    nodes_visited: int = 0

    def fail(self, message: str) -> CSSParseError:
        return CSSParseError(message, line=self.line, column=self.column, source=self.source)

    def tick(self) -> None:
        self.nodes_visited += 1
        if self.nodes_visited > self.max_results * 4:
            raise self.fail("@source inline(...) expansion exceeded complexity budget.")


def _is_strict_int_literal(text: str) -> bool:
    if not text:
        return False
    start = 1 if text[0] in {"+", "-"} else 0
    if start >= len(text):
        return False
    return all(_is_ascii_digit(ch) for ch in text[start:])


def _parse_bounded_int(raw: str, budget: _Budget) -> int:
    # Reject oversized literals before calling int() to avoid Python's 4300-digit ValueError.
    if len(raw.lstrip("+-")) > budget.max_token_len:
        raise budget.fail(
            f"@source inline(...) numeric range literal exceeds max length "
            f"({budget.max_token_len})."
        )
    try:
        return int(raw)
    except ValueError as exc:
        raise budget.fail(
            "@source inline(...) numeric range literal exceeds integer conversion limit."
        ) from exc


def _parse_int_range(alt: str, budget: _Budget) -> list[str] | None:
    if ".." not in alt:
        return None
    parts = alt.split("..")
    if len(parts) not in {2, 3}:
        return None
    if not all(_is_strict_int_literal(p) for p in parts):
        return None
    start = _parse_bounded_int(parts[0], budget)
    end = _parse_bounded_int(parts[1], budget)
    step = _parse_bounded_int(parts[2], budget) if len(parts) == 3 else (1 if end >= start else -1)
    if step == 0:
        raise budget.fail("Step in @source inline(...) numeric range cannot be 0.")
    if start != end and ((end > start and step < 0) or (end < start and step > 0)):
        raise budget.fail(
            "Step direction in @source inline(...) numeric range moves away from end."
        )
    count = (abs(end - start) // abs(step)) + 1
    if count > budget.max_results:
        raise budget.fail(
            f"@source inline(...) numeric range expands to {count} items "
            f"(limit {budget.max_results})."
        )
    result: list[str] = []
    running_chars = 0
    cur = start
    for _ in range(count):
        s = str(cur)
        if len(s) > budget.max_token_len:
            raise budget.fail(
                f"@source inline(...) expanded token exceeds max length ({budget.max_token_len})."
            )
        running_chars += len(s)
        if running_chars > budget.max_total_chars:
            raise budget.fail(
                f"@source inline(...) exceeds total character budget ({budget.max_total_chars})."
            )
        result.append(s)
        cur += step
    return result


@dataclass(slots=True)
class _BraceFrame:
    alt_start: int
    alt_limit: int
    alt_min_chars: int = 0
    total_min_chars: int = 0
    min_alt_chars: int = 0
    alt_count: int = 1
    saw_comma: bool = False


def _split_inline_words(expr: str, budget: _Budget) -> list[str]:
    words: list[str] = []
    start: int | None = None
    stack: list[_BraceFrame] = []
    bracket_depth = 0
    quote: str | None = None
    max_token_len = budget.max_token_len
    max_total_chars = budget.max_total_chars
    max_range_len = 3 * max_token_len + 7
    seg_min_chars = 0
    n = len(expr)
    i = 0
    while i < n:
        if stack:
            frame = stack[-1]
            if frame.alt_min_chars > frame.alt_limit:
                if (
                    not frame.saw_comma
                    and frame.alt_limit > max_token_len
                    and ".." in expr[frame.alt_start : i]
                ):
                    raise budget.fail(
                        f"@source inline(...) numeric range literal exceeds max length "
                        f"({max_token_len})."
                    )
                raise budget.fail(
                    f"@source inline(...) expanded token exceeds max length ({max_token_len})."
                )
            if frame.saw_comma and frame.total_min_chars + frame.alt_min_chars > max_total_chars:
                raise budget.fail(
                    f"@source inline(...) exceeds total character budget ({max_total_chars})."
                )
        elif seg_min_chars > max_token_len:
            raise budget.fail(
                f"@source inline(...) expanded token exceeds max length ({max_token_len})."
            )
        ch = expr[i]
        if quote is not None:
            if ch == "\\":
                if i + 1 >= n:
                    raise budget.fail("Dangling backslash in @source inline(...).")
                if stack:
                    stack[-1].alt_min_chars += 1
                else:
                    seg_min_chars += 1
                i += 2
                continue
            if ch == quote:
                quote = None
            if stack:
                stack[-1].alt_min_chars += 1
            else:
                seg_min_chars += 1
            i += 1
            continue
        if ch == "\\":
            if i + 1 >= n:
                raise budget.fail("Dangling backslash in @source inline(...).")
            if start is None:
                start = i
            if stack:
                frame = stack[-1]
                frame.alt_limit = max_token_len
                frame.alt_min_chars += 1
            else:
                seg_min_chars += 1
            i += 2
            continue
        if ch in {'"', "'"} and bracket_depth > 0:
            quote = ch
            if stack:
                stack[-1].alt_min_chars += 1
            else:
                seg_min_chars += 1
            i += 1
            continue
        if ch == "[":
            if start is None:
                start = i
            bracket_depth += 1
            if stack:
                frame = stack[-1]
                frame.alt_limit = max_token_len
                frame.alt_min_chars += 1
            else:
                seg_min_chars += 1
            i += 1
            continue
        if ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            if stack:
                stack[-1].alt_min_chars += 1
            else:
                seg_min_chars += 1
            i += 1
            continue
        if bracket_depth == 0:
            if ch == "{":
                if start is None:
                    start = i
                if len(stack) + 1 > budget.max_depth:
                    raise budget.fail(
                        f"@source inline(...) brace nesting exceeds max depth ({budget.max_depth})."
                    )
                if stack:
                    stack[-1].alt_limit = max_token_len
                stack.append(_BraceFrame(alt_start=i + 1, alt_limit=max_range_len))
                i += 1
                continue
            if ch == "}":
                if not stack:
                    raise budget.fail("Unmatched '}' in @source inline(...).")
                frame = stack.pop()
                if frame.saw_comma:
                    closed_min_len = min(frame.min_alt_chars, frame.alt_min_chars)
                elif frame.alt_limit > max_token_len:
                    has_range = ".." in expr[frame.alt_start : i]
                    if not has_range and frame.alt_min_chars > max_token_len:
                        raise budget.fail(
                            f"@source inline(...) expanded token exceeds max length "
                            f"({max_token_len})."
                        )
                    closed_min_len = 1 if has_range else frame.alt_min_chars
                else:
                    closed_min_len = frame.alt_min_chars
                if stack:
                    parent = stack[-1]
                    parent.alt_min_chars += closed_min_len
                    if parent.alt_min_chars > max_token_len:
                        raise budget.fail(
                            f"@source inline(...) expanded token exceeds max length "
                            f"({max_token_len})."
                        )
                else:
                    seg_min_chars += closed_min_len
                    if seg_min_chars > max_token_len:
                        raise budget.fail(
                            f"@source inline(...) expanded token exceeds max length "
                            f"({max_token_len})."
                        )
                i += 1
                continue
            if ch == "," and stack:
                frame = stack[-1]
                frame.alt_count += 1
                if frame.alt_count > budget.max_results:
                    raise budget.fail(
                        f"@source inline(...) expansion exceeds max results ({budget.max_results})."
                    )
                if frame.alt_min_chars > max_token_len:
                    raise budget.fail(
                        f"@source inline(...) expanded token exceeds max length ({max_token_len})."
                    )
                frame.total_min_chars += frame.alt_min_chars
                if frame.total_min_chars > max_total_chars:
                    raise budget.fail(
                        f"@source inline(...) exceeds total character budget ({max_total_chars})."
                    )
                if frame.saw_comma:
                    if frame.alt_min_chars < frame.min_alt_chars:
                        frame.min_alt_chars = frame.alt_min_chars
                else:
                    frame.min_alt_chars = frame.alt_min_chars
                    frame.saw_comma = True
                frame.alt_limit = max_token_len
                frame.alt_min_chars = 0
                frame.alt_start = i + 1
                i += 1
                continue
            if ch.isspace() and not stack:
                if start is not None:
                    words.append(expr[start:i])
                    if len(words) > budget.max_results:
                        raise budget.fail(
                            f"@source inline(...) expansion exceeds max results "
                            f"({budget.max_results})."
                        )
                    start = None
                seg_min_chars = 0
                i += 1
                continue
        if start is None:
            start = i
        if stack:
            frame = stack[-1]
            if ch not in _INT_RANGE_CHARS:
                frame.alt_limit = max_token_len
            frame.alt_min_chars += 1
        else:
            seg_min_chars += 1
        i += 1
    if quote is not None:
        raise budget.fail("Unclosed quote in @source inline(...).")
    if stack:
        raise budget.fail("Unclosed '{' in @source inline(...).")
    if start is not None:
        words.append(expr[start:n])
        if len(words) > budget.max_results:
            raise budget.fail(
                f"@source inline(...) expansion exceeds max results ({budget.max_results})."
            )
    return words


def _combine_product(acc: list[str], part: list[str], budget: _Budget) -> list[str]:
    if len(acc) * len(part) > budget.max_results:
        raise budget.fail(
            f"@source inline(...) expansion exceeds max results ({budget.max_results})."
        )
    out: list[str] = []
    running_chars = 0
    for prefix in acc:
        plen = len(prefix)
        for suffix in part:
            combined_len = plen + len(suffix)
            if combined_len > budget.max_token_len:
                raise budget.fail(
                    f"@source inline(...) expanded token exceeds max length "
                    f"({budget.max_token_len})."
                )
            running_chars += combined_len
            if running_chars > budget.max_total_chars:
                raise budget.fail(
                    f"@source inline(...) exceeds total character budget "
                    f"({budget.max_total_chars})."
                )
            out.append(prefix + suffix)
    return out


def _expand_segment(text: str, depth: int, budget: _Budget) -> list[str]:
    budget.tick()
    acc: list[str] = [""]
    lit: list[str] = []
    lit_len = 0
    bracket_depth = 0
    quote: str | None = None
    n = len(text)
    i = 0

    def _flush_lit() -> None:
        nonlocal acc, lit_len
        if lit:
            chunk = "".join(lit)
            lit.clear()
            lit_len = 0
            acc = _combine_product(acc, [chunk], budget)

    def _push_lit(s: str) -> None:
        nonlocal lit_len
        lit_len += len(s)
        if lit_len > budget.max_token_len:
            raise budget.fail(
                f"@source inline(...) expanded token exceeds max length ({budget.max_token_len})."
            )
        if lit_len > budget.max_total_chars:
            raise budget.fail(
                f"@source inline(...) exceeds total character budget ({budget.max_total_chars})."
            )
        lit.append(s)

    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\":
                nxt = text[i + 1]
                # Preserve `\\` inside quoted strings so escaping a closing quote never unbalances.
                _push_lit(nxt if nxt in {"{", "}", ","} else "\\" + nxt)
                i += 2
                continue
            if ch == quote:
                quote = None
            _push_lit(ch)
            i += 1
            continue
        if ch == "\\":
            nxt = text[i + 1]
            _push_lit(nxt if nxt in {"{", "}", ",", "\\"} else "\\" + nxt)
            i += 2
            continue
        if ch in {'"', "'"} and bracket_depth > 0:
            quote = ch
            _push_lit(ch)
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
            _push_lit(ch)
            i += 1
            continue
        if ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            _push_lit(ch)
            i += 1
            continue
        if ch == "{" and bracket_depth == 0:
            _flush_lit()
            next_depth = depth + 1
            if next_depth > budget.max_depth:
                raise budget.fail(
                    f"@source inline(...) brace nesting exceeds max depth ({budget.max_depth})."
                )
            alts: list[str] = []
            alt_start = i + 1
            alt_min_chars = 0
            alt_limit = 3 * budget.max_token_len + 7
            min_total_chars = 0
            saw_comma = False
            rel_brace = 0
            rel_bracket = 0
            rel_quote: str | None = None
            j = i + 1
            while j < n:
                if alt_min_chars > alt_limit:
                    if (
                        not saw_comma
                        and alt_limit > budget.max_token_len
                        and ".." in text[alt_start:j]
                    ):
                        raise budget.fail(
                            f"@source inline(...) numeric range literal exceeds max length "
                            f"({budget.max_token_len})."
                        )
                    raise budget.fail(
                        f"@source inline(...) expanded token exceeds max length "
                        f"({budget.max_token_len})."
                    )
                if saw_comma and min_total_chars + alt_min_chars > budget.max_total_chars:
                    raise budget.fail(
                        f"@source inline(...) exceeds total character budget "
                        f"({budget.max_total_chars})."
                    )
                bc = text[j]
                if rel_quote is not None:
                    if bc == "\\":
                        if rel_brace == 0:
                            alt_min_chars += 1
                        j += 2
                        continue
                    if bc == rel_quote:
                        rel_quote = None
                    if rel_brace == 0:
                        alt_min_chars += 1
                    j += 1
                    continue
                if bc == "\\":
                    if rel_brace == 0:
                        alt_limit = budget.max_token_len
                        alt_min_chars += 1
                    j += 2
                    continue
                if bc in {'"', "'"} and rel_bracket > 0:
                    rel_quote = bc
                    if rel_brace == 0:
                        alt_min_chars += 1
                    j += 1
                    continue
                if bc == "[":
                    rel_bracket += 1
                    if rel_brace == 0:
                        alt_limit = budget.max_token_len
                        alt_min_chars += 1
                    j += 1
                    continue
                if bc == "]" and rel_bracket > 0:
                    rel_bracket -= 1
                    if rel_brace == 0:
                        alt_min_chars += 1
                    j += 1
                    continue
                if rel_bracket == 0:
                    if bc == "{":
                        if rel_brace == 0:
                            alt_limit = budget.max_token_len
                        rel_brace += 1
                    elif bc == "}":
                        if rel_brace == 0:
                            alts.append(text[alt_start:j])
                            if len(alts) > budget.max_results:
                                raise budget.fail(
                                    f"@source inline(...) expansion exceeds max results "
                                    f"({budget.max_results})."
                                )
                            min_total_chars += alt_min_chars
                            if saw_comma and min_total_chars > budget.max_total_chars:
                                raise budget.fail(
                                    f"@source inline(...) exceeds total character budget "
                                    f"({budget.max_total_chars})."
                                )
                            break
                        rel_brace -= 1
                    elif bc == "," and rel_brace == 0:
                        saw_comma = True
                        if alt_min_chars > budget.max_token_len:
                            raise budget.fail(
                                f"@source inline(...) expanded token exceeds max length "
                                f"({budget.max_token_len})."
                            )
                        alts.append(text[alt_start:j])
                        if len(alts) > budget.max_results:
                            raise budget.fail(
                                f"@source inline(...) expansion exceeds max results "
                                f"({budget.max_results})."
                            )
                        min_total_chars += alt_min_chars
                        if min_total_chars > budget.max_total_chars:
                            raise budget.fail(
                                f"@source inline(...) exceeds total character budget "
                                f"({budget.max_total_chars})."
                            )
                        alt_limit = budget.max_token_len
                        alt_min_chars = 0
                        alt_start = j + 1
                        j += 1
                        continue
                    elif rel_brace == 0:
                        if bc not in _INT_RANGE_CHARS:
                            alt_limit = budget.max_token_len
                        alt_min_chars += 1
                elif rel_brace == 0:
                    alt_min_chars += 1
                j += 1
            if len(alts) == 1 and alts[0] == "":
                raise budget.fail("Empty brace group '{}' in @source inline(...).")
            if len(alts) == 1:
                int_range = _parse_int_range(alts[0], budget)
                group_items = (
                    int_range
                    if int_range is not None
                    else _expand_segment(alts[0], next_depth, budget)
                )
            else:
                group_items = []
                group_chars = 0
                for alt in alts:
                    expanded_alt = _expand_segment(alt, next_depth, budget)
                    if len(group_items) + len(expanded_alt) > budget.max_results:
                        raise budget.fail(
                            f"@source inline(...) expansion exceeds max results "
                            f"({budget.max_results})."
                        )
                    for item in expanded_alt:
                        group_chars += len(item)
                        if group_chars > budget.max_total_chars:
                            raise budget.fail(
                                f"@source inline(...) exceeds total character budget "
                                f"({budget.max_total_chars})."
                            )
                    group_items.extend(expanded_alt)
            acc = _combine_product(acc, group_items, budget)
            i = j + 1
            continue
        run_start = i
        max_run = budget.max_token_len - lit_len
        while i < n:
            rc = text[i]
            if (
                rc in {"\\", "["}
                or (rc == "{" and bracket_depth == 0)
                or (bracket_depth > 0 and rc in {"]", '"', "'"})
            ):
                break
            i += 1
            if i - run_start > max_run:
                raise budget.fail(
                    f"@source inline(...) expanded token exceeds max length "
                    f"({budget.max_token_len})."
                )
        lit.append(text[run_start:i])
        lit_len += i - run_start
        if lit_len > budget.max_total_chars:
            raise budget.fail(
                f"@source inline(...) exceeds total character budget ({budget.max_total_chars})."
            )

    _flush_lit()
    return acc


def expand_source_inline(
    expr: str,
    *,
    max_results: int = _MAX_SOURCE_INLINE_RESULTS,
    max_depth: int = _MAX_SOURCE_INLINE_DEPTH,
    max_token_len: int = _MAX_SOURCE_INLINE_TOKEN_LEN,
    max_total_chars: int = _MAX_SOURCE_INLINE_TOTAL_CHARS,
    line: int | None = None,
    column: int | None = None,
    source: str | None = None,
) -> tuple[str, ...]:
    """Expand a Tailwind v4 ``@source inline(...)`` brace expression with strict DoS bounds."""
    if max_results < 1:
        raise ValueError("max_results must be >= 1.")
    if max_depth < 0:
        raise ValueError("max_depth must be >= 0.")
    if max_token_len < 1:
        raise ValueError("max_token_len must be >= 1.")
    if max_total_chars < 1:
        raise ValueError("max_total_chars must be >= 1.")

    budget = _Budget(
        max_results=max_results,
        max_depth=max_depth,
        max_token_len=max_token_len,
        max_total_chars=max_total_chars,
        line=line,
        column=column,
        source=source,
    )
    words = _split_inline_words(expr, budget)
    if not words:
        return ()

    seen: set[str] = set()
    result: list[str] = []
    for word in words:
        expanded = _expand_segment(word, 0, budget)
        if budget.raw_emitted + len(expanded) > budget.max_results:
            raise budget.fail(
                f"@source inline(...) expansion exceeds max results ({budget.max_results})."
            )
        budget.raw_emitted += len(expanded)
        for token in expanded:
            if not token or token in seen:
                continue
            budget.total_chars += len(token)
            if budget.total_chars > budget.max_total_chars:
                raise budget.fail(
                    f"@source inline(...) exceeds total character budget "
                    f"({budget.max_total_chars})."
                )
            seen.add(token)
            result.append(token)
    return tuple(result)


__all__ = [
    "ApplyDirective",
    "AtRule",
    "CSSNode",
    "CSSRule",
    "CustomVariantDirective",
    "ImportDirective",
    "KeyframesBlock",
    "LayerBlock",
    "LayerOrderDirective",
    "RawComment",
    "ReferenceDirective",
    "SourceDirective",
    "Stylesheet",
    "ThemeBlock",
    "UnsupportedDirective",
    "UtilityBlock",
    "VariantDirective",
    "expand_source_inline",
    "parse_css",
]
