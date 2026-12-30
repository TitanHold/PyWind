"""Pure-stdlib escape-aware CSS inspection helpers for opaque-box E2E tests.

This module intentionally imports ONLY Python standard library modules so that
CSS verification never depends on ``pywind.*`` internals.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

_VLQ_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_VLQ_MAP = {ch: idx for idx, ch in enumerate(_VLQ_CHARS)}
_VLQ_CHAR_RE = re.compile(r"^[A-Za-z0-9+/=,;]*\Z")
_ESCAPED_PUNCT_SET = frozenset("/:.[]()!#%,\\'\"*&>+=@")
_AT_NAME_RE = re.compile(r"^@([a-zA-Z0-9-]+)")
_SOURCEMAP_URL_RE = re.compile(r"/\*#\s*sourceMappingURL=([^\s*]+)\s*\*/")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class CSSStatement:
    """A top-level semicolon-terminated CSS statement (e.g. ``@import``, ``@layer ...;``)."""

    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class CSSBlock:
    """A parsed CSS rule or at-rule block with recursive child blocks."""

    header: str
    body: str
    start: int
    end: int
    is_at_rule: bool
    at_name: str | None
    declarations: tuple[tuple[str, str], ...]
    children: tuple[CSSBlock, ...]


def normalize_ws(text: str) -> str:
    """Collapse runs of whitespace to single spaces and strip leading/trailing space."""
    return _WS_RE.sub(" ", text).strip()


def _apply_outside_quotes(text: str, transform: Any) -> str:
    """Apply ``transform`` only to segments outside single- or double-quoted CSS strings."""
    parts: list[str] = []
    start = 0
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
                parts.append(text[start : i + 1])
                start = i + 1
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            parts.append(str(transform(text[start:i])))
            quote = ch
            start = i
            i += 1
            continue
        i += 1
    if start < n:
        tail = text[start:]
        parts.append(tail if quote is not None else str(transform(tail)))
    return "".join(parts)


def _normalize_at_segment(seg: str) -> str:
    seg = re.sub(r"(@[a-zA-Z0-9-]+)\(", r"\1 (", seg)
    seg = re.sub(r"(@container\s+[a-zA-Z0-9_-]+)\(", r"\1 (", seg, flags=re.IGNORECASE)
    seg = re.sub(r"\)(and|or)\(", r") \1 (", seg, flags=re.IGNORECASE)
    seg = re.sub(r"\b(and|or|not)\(", r"\1 (", seg, flags=re.IGNORECASE)
    seg = re.sub(r"\)(and|or)\b", r") \1", seg, flags=re.IGNORECASE)
    seg = re.sub(r"\s*(>=|<=|>|<)\s*", r" \1 ", seg)
    seg = re.sub(r"\(\s+", "(", seg)
    seg = re.sub(r"\s+\)", ")", seg)
    seg = re.sub(r"\s*:\s*", ":", seg)
    seg = re.sub(r"\s*,\s*", ", ", seg)
    return seg


def normalize_at_header(header: str) -> str:
    """Normalize whitespace in an at-rule header so expanded and minified forms compare equal."""
    text = normalize_ws(header)
    return normalize_ws(_apply_outside_quotes(text, _normalize_at_segment))


def strip_comments(css: str, *, keep_important: bool = False) -> str:
    """Remove ``/* ... */`` comments outside strings while respecting CSS backslash escapes."""
    out: list[str] = []
    i = 0
    n = len(css)
    quote: str | None = None
    while i < n:
        ch = css[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                out.append(css[i : i + 2])
                i += 2
                continue
            out.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(css[i : i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            if end == -1:
                if keep_important and css[i : i + 3] == "/*!":
                    out.append(css[i:])
                break
            comment = css[i : end + 2]
            if keep_important and comment.startswith("/*!"):
                out.append(comment)
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def extract_comments(css: str) -> list[str]:
    """Return all raw ``/* ... */`` comments appearing outside quoted strings."""
    comments: list[str] = []
    i = 0
    n = len(css)
    quote: str | None = None
    while i < n:
        ch = css[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            if end == -1:
                comments.append(css[i:])
                break
            comments.append(css[i : end + 2])
            i = end + 2
            continue
        i += 1
    return comments


def mask_comments_and_strings(css: str, *, consume_comment_newline: bool = False) -> str:
    """Strip comments and mask quoted strings and ``url(...)`` payloads.

    Respects CSS backslash escapes (including ``\\r\\n`` line continuations inside strings).
    Unquoted ``url(...)`` tokens are masked to ``url()`` so Lightning CSS unquoted SVG data
    URIs do not trigger false whitespace/semicolon hits, while unquoted newlines inside
    ``url(...)`` remain visible. When ``consume_comment_newline`` is True, a single ``\\r\\n``
    or ``\\n`` immediately following each removed comment is also consumed so license banners
    keep minified output single-line.
    """
    out: list[str] = []
    i = 0
    n = len(css)
    quote: str | None = None
    while i < n:
        ch = css[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 3 if css[i + 1 : i + 3] == "\r\n" else 2
                continue
            if ch == quote:
                out.append(f"{quote}{quote}")
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(css[i : i + 2])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            if consume_comment_newline:
                if css[i : i + 2] == "\r\n":
                    i += 2
                elif i < n and css[i] == "\n":
                    i += 1
            continue
        if css[i : i + 4].lower() == "url(" and (
            i == 0 or not (css[i - 1].isalnum() or css[i - 1] in "-_")
        ):
            depth = 1
            i += 4
            url_quote: str | None = None
            saw_unquoted_newline = False
            while i < n and depth > 0:
                uch = css[i]
                if url_quote is not None:
                    if uch == "\\" and i + 1 < n:
                        i += 3 if css[i + 1 : i + 3] == "\r\n" else 2
                        continue
                    if uch == url_quote:
                        url_quote = None
                    i += 1
                    continue
                if uch == "\\" and i + 1 < n:
                    i += 3 if css[i + 1 : i + 3] == "\r\n" else 2
                    continue
                if uch in ("\r", "\n"):
                    saw_unquoted_newline = True
                elif uch in ("'", '"'):
                    url_quote = uch
                elif uch == "(":
                    depth += 1
                elif uch == ")":
                    depth -= 1
                i += 1
            out.append("url(\n)" if saw_unquoted_newline else "url()")
            continue
        out.append(ch)
        i += 1
    if quote is not None:
        out.append(f"{quote}{quote}")
    return "".join(out)


def _line_col(text: str, pos: int) -> tuple[int, int]:
    line = text.count("\n", 0, pos) + 1
    last_nl = text.rfind("\n", 0, pos)
    col = pos - last_nl
    return line, col


def _has_unquoted_char(text: str, target: str) -> bool:
    """Return True if ``target`` appears outside quoted strings and backslash escapes."""
    i = 0
    n = len(text)
    quote: str | None = None
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == target:
            return True
        i += 1
    return False


def check_brace_balance(css: str) -> tuple[bool, str | None]:
    """Check balanced ``{}``, ``()``, ``[]``, closed strings, and closed comments."""
    pairs = {"{": "}", "(": ")", "[": "]"}
    closers = {"}": "{", ")": "(", "]": "["}
    names = {"{": "brace", "(": "paren", "[": "bracket"}
    stack: list[str] = []
    i = 0
    n = len(css)
    quote: str | None = None
    quote_pos = 0
    while i < n:
        ch = css[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            if end == -1:
                line, col = _line_col(css, i)
                return False, f"line {line} col {col}: unclosed comment"
            i = end + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            quote_pos = i
            i += 1
            continue
        if ch in pairs:
            stack.append(ch)
        elif ch in closers:
            line, col = _line_col(css, i)
            if not stack:
                return False, f"line {line} col {col}: unexpected closing {names[closers[ch]]}"
            opener = stack[-1]
            if opener != closers[ch]:
                return (
                    False,
                    f"line {line} col {col}: mismatched closing {names[closers[ch]]} "
                    f"(expected {pairs[opener]!r} for unclosed {names[opener]} {opener!r})",
                )
            stack.pop()
        i += 1
    if quote is not None:
        line, col = _line_col(css, quote_pos)
        return False, f"line {line} col {col}: unclosed string"
    if stack:
        opener = stack[-1]
        depth = sum(1 for item in stack if item == opener)
        return False, f"unclosed {names[opener]}(s): depth={depth}"
    return True, None


def _parse_sequence(css: str, start: int, end: int) -> tuple[list[CSSStatement], list[CSSBlock]]:
    statements: list[CSSStatement] = []
    blocks: list[CSSBlock] = []
    i = start
    buf_start = start
    paren_depth = 0
    bracket_depth = 0
    quote: str | None = None

    while i < end:
        ch = css[i]
        if quote is not None:
            if ch == "\\" and i + 1 < end:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < end:
            i += 2
            continue
        if ch == "/" and i + 1 < end and css[i + 1] == "*":
            c_end = css.find("*/", i + 2, end)
            if c_end == -1:
                line, col = _line_col(css, i)
                raise ValueError(f"line {line} col {col}: unclosed comment")
            i = c_end + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue
        if ch == "[":
            bracket_depth += 1
            i += 1
            continue
        if ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
            i += 1
            continue
        if paren_depth == 0 and bracket_depth == 0 and ch == ";":
            stmt_text = normalize_ws(strip_comments(css[buf_start:i]))
            if stmt_text:
                statements.append(CSSStatement(text=stmt_text, start=buf_start, end=i + 1))
            i += 1
            buf_start = i
            continue
        if paren_depth == 0 and bracket_depth == 0 and ch == "{":
            header_raw = strip_comments(css[buf_start:i])
            header = normalize_ws(header_raw)
            body_start = i + 1
            body_end = _find_matching_brace(css, i, end)
            body = css[body_start:body_end]
            match = _AT_NAME_RE.match(header)
            is_at = match is not None
            at_name = match.group(1).lower() if match is not None else None
            child_stmts, child_blocks = _parse_sequence(css, body_start, body_end)
            decl_pairs = tuple(
                pair for stmt in child_stmts for pair in _split_declaration(stmt.text)
            )
            # Capture a final declaration without a trailing semicolon (common in minified CSS).
            tail_start = child_blocks[-1].end if child_blocks else body_start
            if child_stmts and child_stmts[-1].end > tail_start:
                tail_start = child_stmts[-1].end
            tail_raw = normalize_ws(strip_comments(css[tail_start:body_end]))
            if tail_raw and not _has_unquoted_char(tail_raw, "{"):
                decl_pairs = (*decl_pairs, *_split_declaration(tail_raw))
            blocks.append(
                CSSBlock(
                    header=header,
                    body=body,
                    start=buf_start,
                    end=body_end + 1,
                    is_at_rule=is_at,
                    at_name=at_name,
                    declarations=decl_pairs,
                    children=tuple(child_blocks),
                )
            )
            i = body_end + 1
            buf_start = i
            continue
        if paren_depth == 0 and bracket_depth == 0 and ch == "}":
            line, col = _line_col(css, i)
            raise ValueError(f"line {line} col {col}: unexpected closing brace")
        i += 1

    if quote is not None:
        line, col = _line_col(css, i)
        raise ValueError(f"line {line} col {col}: unclosed string")
    return statements, blocks


def _find_matching_brace(css: str, open_pos: int, limit: int) -> int:
    depth = 1
    i = open_pos + 1
    quote: str | None = None
    while i < limit:
        ch = css[i]
        if quote is not None:
            if ch == "\\" and i + 1 < limit:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < limit:
            i += 2
            continue
        if ch == "/" and i + 1 < limit and css[i + 1] == "*":
            c_end = css.find("*/", i + 2, limit)
            if c_end == -1:
                line, col = _line_col(css, i)
                raise ValueError(f"line {line} col {col}: unclosed comment")
            i = c_end + 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    line, col = _line_col(css, open_pos)
    raise ValueError(f"line {line} col {col}: unclosed brace")


def _split_declaration(text: str) -> list[tuple[str, str]]:
    i = 0
    n = len(text)
    quote: str | None = None
    paren_depth = 0
    bracket_depth = 0
    colon_idx = -1
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth = max(0, paren_depth - 1)
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]":
            bracket_depth = max(0, bracket_depth - 1)
        elif ch == ":" and paren_depth == 0 and bracket_depth == 0:
            colon_idx = i
            break
        i += 1
    if colon_idx <= 0:
        return []
    prop = text[:colon_idx].strip().lower()
    value = text[colon_idx + 1 :].strip()
    if not prop or prop.startswith("@"):
        return []
    return [(prop, value)]


def parse_blocks(css: str) -> tuple[list[CSSStatement], list[CSSBlock]]:
    """Parse CSS into top-level statements and recursive block nodes."""
    ok, err = check_brace_balance(css)
    if not ok:
        raise ValueError(err or "invalid CSS")
    return _parse_sequence(css, 0, len(css))


def parse_layer_order(css: str) -> list[str]:
    """Return ordered layer names from the comma-separated ``@layer ...;`` order statement."""
    stmts, _ = parse_blocks(css)
    first_single: list[str] = []
    for stmt in stmts:
        match = re.match(r"^@layer\s+(.+)$", stmt.text)
        if match:
            names = [part.strip() for part in match.group(1).split(",") if part.strip()]
            if len(names) > 1:
                return names
            if names and not first_single:
                first_single = names
    return first_single


def get_layer_blocks(css: str, layer_name: str) -> list[CSSBlock]:
    """Return all top-level ``@layer <layer_name> { ... }`` blocks."""
    _, blocks = parse_blocks(css)
    target = f"@layer {layer_name}"
    return [b for b in blocks if b.is_at_rule and normalize_ws(b.header) == target]


def _layer_matches(block: CSSBlock, layer: str | None) -> bool:
    if layer is None:
        return True
    return block.is_at_rule and normalize_ws(block.header) == f"@layer {layer}"


def _selector_matches(
    header: str,
    *,
    selector_contains: str | None,
    selector_exact: str | None,
) -> bool:
    norm_header = normalize_ws(header)
    if selector_exact is not None:
        parts = [normalize_ws(p) for p in _split_top_level(norm_header, ",")]
        target = normalize_ws(selector_exact)
        if norm_header != target and target not in parts:
            return False
    return not (selector_contains is not None and selector_contains not in norm_header)


def _split_top_level(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    start = 0
    i = 0
    n = len(text)
    quote: str | None = None
    paren = 0
    bracket = 0
    while i < n:
        ch = text[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == sep and paren == 0 and bracket == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def find_rules(
    css: str,
    *,
    selector_contains: str | None = None,
    selector_exact: str | None = None,
    layer: str | None = None,
    wrapper_contains: str | None = None,
    include_nested: bool = True,
) -> list[tuple[tuple[str, ...], CSSBlock]]:
    """Find style rule blocks matching selector, layer, and ancestor wrapper filters."""
    _, top_blocks = parse_blocks(css)
    matches: list[tuple[tuple[str, ...], CSSBlock]] = []

    def _walk(
        blocks: Sequence[CSSBlock],
        wrappers: tuple[str, ...],
        in_target_layer: bool,
    ) -> None:
        for block in blocks:
            if block.is_at_rule:
                next_layer = in_target_layer
                if block.at_name == "layer":
                    next_layer = _layer_matches(block, layer)
                if next_layer or layer is None or block.at_name != "layer":
                    _walk(
                        block.children, (*wrappers, normalize_at_header(block.header)), next_layer
                    )
                continue
            if (
                in_target_layer
                and _selector_matches(
                    block.header,
                    selector_contains=selector_contains,
                    selector_exact=selector_exact,
                )
                and (
                    wrapper_contains is None
                    or any(
                        normalize_at_header(wrapper_contains) in w or wrapper_contains in w
                        for w in wrappers
                    )
                )
            ):
                matches.append((wrappers, block))
            if include_nested and block.children:
                _walk(block.children, (*wrappers, normalize_ws(block.header)), in_target_layer)

    _walk(top_blocks, (), layer is None)
    return matches


def find_all_blocks_matching(
    css: str,
    header_contains: str,
    *,
    layer: str | None = None,
) -> list[tuple[tuple[str, ...], CSSBlock]]:
    """Find at-rule blocks whose normalized header contains ``header_contains``."""
    _, top_blocks = parse_blocks(css)
    needle = normalize_at_header(header_contains)
    results: list[tuple[tuple[str, ...], CSSBlock]] = []

    def _walk(
        blocks: Sequence[CSSBlock],
        wrappers: tuple[str, ...],
        in_target_layer: bool,
    ) -> None:
        for block in blocks:
            next_layer = in_target_layer
            if block.is_at_rule and block.at_name == "layer":
                next_layer = _layer_matches(block, layer)
            norm_header = normalize_at_header(block.header) if block.is_at_rule else block.header
            if (
                block.is_at_rule
                and next_layer
                and (needle in norm_header or header_contains in norm_header)
            ):
                results.append((wrappers, block))
            if block.children:
                _walk(block.children, (*wrappers, norm_header), next_layer)

    _walk(top_blocks, (), layer is None)
    return results


def extract_declaration_pairs(body: str) -> list[tuple[str, str]]:
    """Extract direct ``(property, value)`` pairs from a CSS block body."""
    stmts, blocks = _parse_sequence(body, 0, len(body))
    pairs = [pair for stmt in stmts for pair in _split_declaration(stmt.text)]
    tail_start = 0
    if blocks:
        tail_start = max(tail_start, blocks[-1].end)
    if stmts:
        tail_start = max(tail_start, stmts[-1].end)
    tail_raw = normalize_ws(strip_comments(body[tail_start:]))
    if tail_raw and not _has_unquoted_char(tail_raw, "{"):
        pairs.extend(_split_declaration(tail_raw))
    return pairs


def extract_declarations(block_or_css: CSSBlock | str) -> dict[str, list[str]]:
    """Group declaration values by lowercased property name, preserving duplicate properties."""
    pairs = (
        list(block_or_css.declarations)
        if isinstance(block_or_css, CSSBlock)
        else extract_declaration_pairs(block_or_css)
    )
    grouped: dict[str, list[str]] = {}
    for prop, value in pairs:
        grouped.setdefault(prop, []).append(value)
    return grouped


def _strip_important(value: str) -> tuple[str, bool]:
    stripped = value.strip()
    match = re.search(r"\s*!important$", stripped, flags=re.IGNORECASE)
    if match:
        return stripped[: match.start()].strip(), True
    return stripped, False


def rule_has_decl(
    rule: CSSBlock,
    prop: str,
    *,
    value_contains: str | None = None,
    value_exact: str | None = None,
    important: bool | None = None,
    include_nested_supports: bool = False,
) -> bool:
    """Return True if ``rule`` declares ``prop`` matching optional value and ``!important``."""
    target_prop = prop.strip().lower()
    candidates: list[tuple[str, str]] = list(rule.declarations)
    if include_nested_supports:

        def _collect_nested(children: Sequence[CSSBlock]) -> None:
            for child in children:
                if child.is_at_rule and child.at_name in (
                    "supports",
                    "media",
                    "container",
                    "starting-style",
                ):
                    candidates.extend(child.declarations)
                    _collect_nested(child.children)

        _collect_nested(rule.children)
    for decl_prop, raw_value in candidates:
        if decl_prop != target_prop:
            continue
        clean_value, is_important = _strip_important(raw_value)
        if important is not None and is_important != important:
            continue
        if value_exact is not None and normalize_ws(clean_value) != normalize_ws(value_exact):
            continue
        if value_contains is not None and value_contains not in clean_value:
            continue
        return True
    return False


def find_duplicate_at_blocks(
    css: str,
    *,
    at_names: tuple[str, ...] = ("media", "supports", "container"),
    ignore_inside_rules: bool = True,
) -> list[tuple[tuple[str, ...], str, int]]:
    """Detect duplicate sibling at-rule blocks within the same scope path."""
    _, top_blocks = parse_blocks(css)
    duplicates: list[tuple[tuple[str, ...], str, int]] = []

    def _walk(blocks: Sequence[CSSBlock], scope: tuple[str, ...]) -> None:
        counts: dict[str, int] = {}
        for block in blocks:
            if block.is_at_rule:
                norm = normalize_at_header(block.header)
                if block.at_name in at_names:
                    counts[norm] = counts.get(norm, 0) + 1
                _walk(block.children, (*scope, norm))
            elif not ignore_inside_rules and block.children:
                _walk(block.children, (*scope, normalize_ws(block.header)))
        for header, count in counts.items():
            if count > 1:
                duplicates.append((scope, header, count))

    _walk(top_blocks, ())
    return duplicates


def get_at_property_blocks(css: str) -> dict[str, dict[str, str]]:
    """Extract all ``@property --name { ... }`` blocks into ``{name: {descriptor: value}}``."""
    _, top_blocks = parse_blocks(css)
    props: dict[str, dict[str, str]] = {}

    def _walk(blocks: Sequence[CSSBlock]) -> None:
        for block in blocks:
            if block.is_at_rule and block.at_name == "property":
                name = block.header[len("@property") :].strip()
                props[name] = {k: v for k, v in block.declarations}
            if block.children:
                _walk(block.children)

    _walk(top_blocks)
    return props


def get_keyframes(css: str, *, layer: str | None = None) -> dict[str, str]:
    """Extract ``@keyframes <name>`` block bodies, optionally filtered by layer."""
    found = find_all_blocks_matching(css, "@keyframes", layer=layer)
    result: dict[str, str] = {}
    for _, block in found:
        if block.at_name == "keyframes":
            name = block.header[len("@keyframes") :].strip()
            result[name] = block.body
    return result


def get_theme_vars(css: str) -> dict[str, str]:
    """Extract ``--*`` custom properties from ``:root`` / ``:host`` rules (theme layer first)."""
    vars_map: dict[str, str] = {}

    def _collect(rules: Sequence[tuple[tuple[str, ...], CSSBlock]]) -> dict[str, str]:
        found: dict[str, str] = {}
        for _, rule in rules:
            selectors = [normalize_ws(s) for s in _split_top_level(rule.header, ",")]
            if ":root" in selectors or ":host" in selectors:
                found.update(
                    {prop: val for prop, val in rule.declarations if prop.startswith("--")}
                )
        return found

    vars_map.update(_collect(find_rules(css, layer="theme")))
    if not vars_map:
        vars_map.update(_collect(find_rules(css)))
    return vars_map


def resolve_var_value(css: str, value: str) -> str:
    """Resolve a bare ``var(--token)`` reference against ``get_theme_vars(css)`` if present."""
    match = re.fullmatch(r"var\(\s*(--[a-zA-Z0-9_-]+)\s*\)", value.strip())
    if not match:
        return value
    theme_vars = get_theme_vars(css)
    return theme_vars.get(match.group(1), value)


def escape_class_selector(candidate: str) -> str:
    """Escape a Tailwind candidate name into its CSS class selector (including leading digit)."""
    if not candidate:
        return "."
    out: list[str] = ["."]
    start = 0
    if candidate[0].isdigit():
        out.append(f"\\3{candidate[0]} ")
        start = 1
    elif len(candidate) >= 2 and candidate[0] == "-" and candidate[1].isdigit():
        out.append(f"-\\3{candidate[1]} ")
        start = 2
    for ch in candidate[start:]:
        if ch in _ESCAPED_PUNCT_SET:
            out.append(f"\\{ch}")
        else:
            out.append(ch)
    return "".join(out)


def assert_rule_order(
    css: str,
    selector_substrings: Sequence[str],
    *,
    layer: str | None = "utilities",
) -> None:
    """Assert each selector substring exists in ``layer`` in strictly ascending source order."""
    offsets: list[tuple[str, int]] = []
    for needle in selector_substrings:
        matches = find_rules(css, selector_contains=needle, layer=layer)
        if not matches:
            raise AssertionError(f"Selector substring {needle!r} not found in layer {layer!r}")
        offsets.append((needle, min(block.start for _, block in matches)))
    for idx in range(len(offsets) - 1):
        left_name, left_pos = offsets[idx]
        right_name, right_pos = offsets[idx + 1]
        if left_pos >= right_pos:
            raise AssertionError(
                f"Expected {left_name!r} (offset {left_pos}) before "
                f"{right_name!r} (offset {right_pos})"
            )


def extract_sourcemap_url(css: str) -> str | None:
    """Return the URL from the last ``/*# sourceMappingURL=... */`` comment outside strings."""
    last_url: str | None = None
    for comment in extract_comments(css):
        match = _SOURCEMAP_URL_RE.fullmatch(comment.strip())
        if match is not None:
            last_url = match.group(1).strip()
    return last_url


def decode_inline_sourcemap(css: str) -> dict[str, Any]:
    """Decode an inline base64 ``data:application/json;...`` source map from CSS."""
    url = extract_sourcemap_url(css)
    if url is None:
        raise ValueError("No sourceMappingURL comment found in CSS")
    prefix = "data:application/json;"
    marker = ";base64,"
    if not url.startswith(prefix) or marker not in url:
        raise ValueError(f"Source map URL is not an inline base64 JSON data URI: {url[:60]!r}")
    payload = url.split(marker, 1)[1]
    raw = base64.b64decode(payload, validate=True).decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Decoded inline source map must be a JSON object")
    return data


def decode_vlq_segment(segment: str) -> list[int]:
    """Decode a single Source Map v3 Base64 VLQ segment into signed integer deltas."""
    if not segment:
        return []
    values: list[int] = []
    i = 0
    n = len(segment)
    while i < n:
        result = 0
        shift = 0
        while True:
            if i >= n:
                raise ValueError(f"Truncated VLQ continuation in segment {segment!r}")
            ch = segment[i]
            i += 1
            if ch not in _VLQ_MAP:
                raise ValueError(f"Invalid VLQ character {ch!r} in segment {segment!r}")
            digit = _VLQ_MAP[ch]
            continuation = (digit & 0x20) != 0
            result += (digit & 0x1F) << shift
            shift += 5
            if not continuation:
                break
        is_negative = (result & 1) == 1
        magnitude = result >> 1
        values.append(-magnitude if is_negative else magnitude)
    return values


def validate_sourcemap_v3(
    source_map: str | dict[str, Any],
    *,
    require_nonempty_mappings: bool = False,
) -> tuple[bool, list[str]]:
    """Validate Source Map v3 structure, field types, and VLQ ``mappings`` bounds."""
    errors: list[str] = []
    if isinstance(source_map, str):
        try:
            data = json.loads(source_map)
        except json.JSONDecodeError as exc:
            return False, [f"Invalid JSON: {exc}"]
    else:
        data = source_map
    if not isinstance(data, dict):
        return False, ["Source map must be a JSON object"]
    version = data.get("version")
    if type(version) is not int or version != 3:
        errors.append(f"Expected integer version 3, got {version!r}")
    sources = data.get("sources")
    names = data.get("names")
    mappings = data.get("mappings")
    if not isinstance(sources, list) or not all(isinstance(s, str) for s in sources):
        errors.append("sources must be a list of strings")
        sources = []
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        errors.append("names must be a list of strings")
        names = []
    if not isinstance(mappings, str):
        errors.append("mappings must be a string")
        return False, errors
    if require_nonempty_mappings and not any(line for line in mappings.split(";")):
        errors.append("mappings must contain at least one VLQ segment")
    if "sourcesContent" in data:
        sc = data["sourcesContent"]
        if (
            not isinstance(sc, list)
            or len(sc) != len(sources)
            or not all(item is None or isinstance(item, str) for item in sc)
        ):
            errors.append("sourcesContent must be a list of str | None matching len(sources)")
    errors.extend(
        f"{opt_key} must be a string"
        for opt_key in ("file", "sourceRoot")
        if opt_key in data and data[opt_key] is not None and not isinstance(data[opt_key], str)
    )
    if not _VLQ_CHAR_RE.match(mappings):
        errors.append("mappings contains characters outside Base64 VLQ charset")
        return False, errors

    src_idx = 0
    orig_line = 0
    orig_col = 0
    name_idx = 0
    for line_no, line in enumerate(mappings.split(";")):
        if not line:
            continue
        gen_col = 0
        for seg in line.split(","):
            if not seg:
                errors.append(f"Empty VLQ segment at line {line_no}")
                continue
            try:
                fields = decode_vlq_segment(seg)
            except ValueError as exc:
                errors.append(f"Line {line_no}: {exc}")
                continue
            if len(fields) not in (1, 4, 5):
                errors.append(f"Line {line_no}: invalid segment arity {len(fields)}")
                continue
            gen_col += fields[0]
            if gen_col < 0:
                errors.append(f"Line {line_no}: negative generated column {gen_col}")
            if len(fields) >= 4:
                src_idx += fields[1]
                orig_line += fields[2]
                orig_col += fields[3]
                if not (0 <= src_idx < len(sources)):
                    errors.append(f"Line {line_no}: source index {src_idx} out of range")
                if orig_line < 0 or orig_col < 0:
                    errors.append(
                        f"Line {line_no}: negative original position ({orig_line}, {orig_col})"
                    )
            if len(fields) == 5:
                name_idx += fields[4]
                if not (0 <= name_idx < len(names)):
                    errors.append(f"Line {line_no}: name index {name_idx} out of range")
    return len(errors) == 0, errors


def detect_css_injection(
    css: str,
    *,
    forbidden_substrings: tuple[str, ...] = ("<script", "</style", "javascript:", "expression("),
) -> list[str]:
    """Detect brace breakouts, dangerous HTML/JS substrings, and unescaped ``<``/``>`` values."""
    issues: list[str] = []
    ok, err = check_brace_balance(css)
    if not ok:
        issues.append(f"Unbalanced CSS: {err}")
    lower_raw = css.lower()
    lower_code = strip_comments(css).lower()
    for token in forbidden_substrings:
        if token in ("<script", "</style"):
            if token in lower_raw:
                issues.append(f"Forbidden HTML breakout token found: {token!r}")
        elif token in lower_code:
            issues.append(f"Forbidden CSS token found: {token!r}")
    if ok:
        _, blocks = parse_blocks(css)

        def _check_block(block: CSSBlock) -> None:
            for prop, value in block.declarations:
                unquoted = _strip_quoted_and_url(value)
                if "<" in unquoted or ">" in unquoted:
                    issues.append(f"Unescaped angle bracket in {prop}: {value!r}")
            for child in block.children:
                _check_block(child)

        for top_block in blocks:
            _check_block(top_block)
    return issues


def _strip_quoted_and_url(value: str) -> str:
    """Strip quoted string literals and balanced ``url(...)`` calls (quote- and escape-aware)."""
    out: list[str] = []
    i = 0
    n = len(value)
    quote: str | None = None
    while i < n:
        ch = value[i]
        if quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if value[i : i + 4].lower() == "url(" and (
            i == 0 or not (value[i - 1].isalnum() or value[i - 1] in "-_")
        ):
            depth = 1
            i += 4
            url_quote: str | None = None
            while i < n and depth > 0:
                uch = value[i]
                if url_quote is not None:
                    if uch == "\\" and i + 1 < n:
                        i += 2
                        continue
                    if uch == url_quote:
                        url_quote = None
                    i += 1
                    continue
                if uch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if uch in ("'", '"'):
                    url_quote = uch
                elif uch == "(":
                    depth += 1
                elif uch == ")":
                    depth -= 1
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)
