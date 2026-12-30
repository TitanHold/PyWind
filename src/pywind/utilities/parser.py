"""Zero-regex, single-pass Tailwind CSS v4.3.5 candidate token parser."""

from __future__ import annotations

from dataclasses import dataclass

MAX_CANDIDATE_LENGTH: int = 8192
MAX_BRACKET_DEPTH: int = 32
MAX_VARIANTS: int = 32


@dataclass(frozen=True, slots=True)
class ParsedCandidate:
    """Syntax-level parse of a single Tailwind v4 candidate token."""

    raw: str
    variants: tuple[str, ...] = ()
    base: str = ""
    stem: str = ""
    root: str = ""
    value: str | None = None
    arbitrary_value: str | None = None
    arbitrary_type: str | None = None
    css_var: str | None = None
    modifier: str | None = None
    negative: bool = False
    important: bool = False
    is_arbitrary_property: bool = False
    arbitrary_property: tuple[str, str] | None = None


Candidate = ParsedCandidate

_FORBIDDEN_ARBITRARY_CHARS: frozenset[str] = frozenset({";", "{", "}", "<", ">", "\\"})
_FORBIDDEN_SELECTOR_CHARS: frozenset[str] = frozenset({";", "{", "}", "<", "\\"})


def _is_ascii_alpha(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_ascii_lower(ch: str) -> bool:
    return "a" <= ch <= "z"


def _is_ascii_alnum(ch: str) -> bool:
    return _is_ascii_alpha(ch) or ("0" <= ch <= "9")


def _is_ident_char(ch: str) -> bool:
    return _is_ascii_alnum(ch) or ch in ("-", "_")


def _is_valid_type_hint(text: str) -> bool:
    if not text or not _is_ascii_lower(text[0]):
        return False
    return all(_is_ascii_lower(ch) or ch == "-" for ch in text[1:])


def _is_valid_css_var_name(name: str) -> bool:
    if len(name) < 3 or not name.startswith("--"):
        return False
    return all(_is_ident_char(ch) for ch in name[2:])


def _is_valid_property_name(prop: str) -> bool:
    if not prop:
        return False
    if prop.startswith("--"):
        return _is_valid_css_var_name(prop)
    if prop.startswith("-"):
        return (
            len(prop) >= 2
            and _is_ascii_alpha(prop[1])
            and all(_is_ascii_alnum(ch) or ch == "-" for ch in prop[2:])
        )
    return _is_ascii_alpha(prop[0]) and all(_is_ascii_alnum(ch) or ch == "-" for ch in prop[1:])


def _is_fn_prefix_char(ch: str) -> bool:
    return _is_ascii_alnum(ch) or ch == "-"


def _is_disallowed_char(ch: str) -> bool:
    code = ord(ch)
    if code < 0x20 or code == 0x7F:
        return True
    if 0x80 <= code <= 0x9F:
        return True
    if 0xD800 <= code <= 0xDFFF:
        return True
    if code in (0x00AD, 0x061C, 0x180E, 0x200B, 0x200E, 0x200F, 0x2060, 0xFEFF, 0xFFFE, 0xFFFF):
        return True
    if 0x202A <= code <= 0x202E or 0x2066 <= code <= 0x2069:
        return True
    return ch != " " and ch.isspace()


def _has_disallowed_whitespace_or_control(text: str) -> bool:
    return any(ch.isspace() or _is_disallowed_char(ch) for ch in text)


def _match_delimiter(text: str, start: int) -> int | None:
    """Return index of closer matching ``text[start]`` (``[`` or ``(``), or ``None``."""
    opener = text[start]
    if opener == "[":
        expected_first = "]"
    elif opener == "(":
        expected_first = ")"
    else:
        return None
    stack: list[str] = [expected_first]
    in_quote: str | None = None
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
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
            if not stack:
                return i
        i += 1
    return None


def _split_first_top_level_colon(text: str) -> int | None:
    """Return index of the first ``:`` outside quotes, brackets, and parentheses."""
    stack: list[str] = []
    in_quote: str | None = None
    for i, ch in enumerate(text):
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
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
            return i
    return None


def _has_unsafe_css_function(lower: str) -> bool:
    """Reject ``expression(`` and dangerous ``url(javascript:|vbscript:)`` schemes."""
    n = len(lower)
    in_quote: str | None = None
    i = 0
    while i < n:
        ch = lower[i]
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            i += 1
            continue
        if lower.startswith("expression(", i) and (i == 0 or not _is_fn_prefix_char(lower[i - 1])):
            return True
        if lower.startswith("url(", i) and (i == 0 or not _is_fn_prefix_char(lower[i - 1])):
            j = i + 4
            while j < n and lower[j] in (" ", "\t"):
                j += 1
            if j < n and lower[j] in ("'", '"'):
                j += 1
            while j < n and lower[j] in (" ", "\t"):
                j += 1
            if lower.startswith("javascript:", j) or lower.startswith("vbscript:", j):
                return True
        i += 1
    return False


def is_safe_arbitrary_value(decoded: str, *, allow_child_combinator: bool = False) -> bool:
    """Validate that a decoded arbitrary CSS value is free of injection vectors."""
    if len(decoded) > MAX_CANDIDATE_LENGTH:
        return False
    lower = decoded.lower()
    if "</style" in lower:
        return False
    forbidden = _FORBIDDEN_SELECTOR_CHARS if allow_child_combinator else _FORBIDDEN_ARBITRARY_CHARS
    stack: list[str] = []
    in_quote: str | None = None
    n = len(decoded)
    i = 0
    while i < n:
        ch = decoded[i]
        if _is_disallowed_char(ch) or ch in forbidden:
            return False
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch == "/" and i + 1 < n and decoded[i + 1] == "*":
            return False
        if ch == "*" and i + 1 < n and decoded[i + 1] == "/":
            return False
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "[":
            if len(stack) >= MAX_BRACKET_DEPTH:
                return False
            stack.append("]")
        elif ch == "(":
            if len(stack) >= MAX_BRACKET_DEPTH:
                return False
            stack.append(")")
        elif ch in ("]", ")"):
            if not stack or stack[-1] != ch:
                return False
            stack.pop()
        i += 1
    if in_quote is not None or stack:
        return False
    return not _has_unsafe_css_function(lower)


def decode_arbitrary_value(raw: str, *, allow_child_combinator: bool = False) -> str | None:
    """Decode Tailwind arbitrary-value escapes (``_`` -> space, ``\\_`` -> ``_``).

    Preserves underscores inside ``url(...)`` (quoted or unquoted) and ``var(...)``
    custom property names (before any fallback comma), preserves commas verbatim,
    rejects any backslash escape other than ``\\_``, and validates safety.
    """
    if len(raw) > MAX_CANDIDATE_LENGTH:
        return None
    forbidden = _FORBIDDEN_SELECTOR_CHARS if allow_child_combinator else _FORBIDDEN_ARBITRARY_CHARS
    out: list[str] = []
    in_quote: str | None = None
    paren_depth = 0
    url_depths: list[int] = []
    var_head_depths: list[int] = []
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if ch == "\\":
            if i + 1 < n and raw[i + 1] == "_":
                out.append("_")
                i += 2
                continue
            return None
        if _is_disallowed_char(ch) or ch in forbidden:
            return None
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            if ch == "_":
                out.append("_" if url_depths else " ")
            else:
                out.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "(":
            paren_depth += 1
            if paren_depth > MAX_BRACKET_DEPTH:
                return None
            if i >= 3 and (i == 3 or not _is_fn_prefix_char(raw[i - 4])):
                fn3 = raw[i - 3 : i].lower()
                if fn3 == "url":
                    url_depths.append(paren_depth)
                elif fn3 == "var":
                    var_head_depths.append(paren_depth)
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            if var_head_depths and var_head_depths[-1] == paren_depth:
                var_head_depths.pop()
            out.append(ch)
            i += 1
            continue
        if ch == ")":
            if url_depths and url_depths[-1] == paren_depth:
                url_depths.pop()
            if var_head_depths and var_head_depths[-1] == paren_depth:
                var_head_depths.pop()
            paren_depth -= 1
            if paren_depth < 0:
                return None
            out.append(ch)
            i += 1
            continue
        if ch == "_":
            out.append("_" if (url_depths or var_head_depths) else " ")
        else:
            out.append(ch)
        i += 1
    if in_quote is not None or paren_depth != 0:
        return None
    decoded = "".join(out)
    if not is_safe_arbitrary_value(decoded, allow_child_combinator=allow_child_combinator):
        return None
    return decoded


def _split_variants(raw: str) -> tuple[tuple[str, ...], str] | None:
    """Split top-level ``:``-separated variant prefixes from the utility segment."""
    variants: list[str] = []
    stack: list[str] = []
    in_quote: str | None = None
    seg_start = 0
    for i, ch in enumerate(raw):
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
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
            seg = raw[seg_start:i]
            if not seg or seg.startswith("!"):
                return None
            variants.append(seg)
            if len(variants) > MAX_VARIANTS:
                return None
            seg_start = i + 1
    if in_quote is not None or stack:
        return None
    utility_raw = raw[seg_start:]
    if not utility_raw:
        return None
    return (tuple(variants), utility_raw)


def _split_modifier(body: str) -> tuple[str, str | None] | None:
    """Split at most one top-level ``/`` modifier outside quotes/brackets/parens."""
    slash_idx: int | None = None
    stack: list[str] = []
    in_quote: str | None = None
    for i, ch in enumerate(body):
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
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
        elif ch == "/" and not stack:
            if slash_idx is not None:
                return None
            slash_idx = i
    if in_quote is not None or stack:
        return None
    if slash_idx is None:
        return (body, None)
    base = body[:slash_idx]
    modifier = body[slash_idx + 1 :]
    if not base or not modifier:
        return None
    return (base, modifier)


def _parse_arbitrary_property(
    raw: str,
    variants: tuple[str, ...],
    base: str,
    modifier: str | None,
    important: bool,
) -> ParsedCandidate | None:
    if modifier is not None:
        return None
    end_idx = _match_delimiter(base, 0)
    if end_idx != len(base) - 1:
        return None
    inner = base[1:-1]
    if not inner:
        return None
    colon_idx = _split_first_top_level_colon(inner)
    if colon_idx is None:
        return None
    prop = inner[:colon_idx].strip()
    raw_val = inner[colon_idx + 1 :]
    if not _is_valid_property_name(prop) or not raw_val:
        return None
    decoded_val = decode_arbitrary_value(raw_val)
    if decoded_val is None or not decoded_val:
        return None
    return ParsedCandidate(
        raw=raw,
        variants=variants,
        base=base,
        stem=base,
        root=base,
        value=None,
        modifier=None,
        negative=False,
        important=important,
        is_arbitrary_property=True,
        arbitrary_property=(prop, decoded_val),
    )


def _parse_bracket_or_var_suffix(
    stem: str,
) -> tuple[str, str | None, str | None, str | None] | None:
    """Extract ``(root, arbitrary_value, arbitrary_type, css_var)`` for ``-[...]`` / ``-(...)``."""
    bracket_idx = stem.find("-[")
    paren_idx = stem.find("-(")
    if bracket_idx == -1 and paren_idx == -1:
        if "[" in stem or "]" in stem or "(" in stem or ")" in stem:
            return None
        return (stem, None, None, None)

    is_bracket = bracket_idx != -1 and (paren_idx == -1 or bracket_idx < paren_idx)
    dash_idx = bracket_idx if is_bracket else paren_idx
    root = stem[:dash_idx]
    if not root or "[" in root or "]" in root or "(" in root or ")" in root:
        return None
    end_idx = _match_delimiter(stem, dash_idx + 1)
    if end_idx != len(stem) - 1:
        return None
    raw_inner = stem[dash_idx + 2 : -1]
    if not raw_inner:
        return None

    if is_bracket:
        colon_idx = _split_first_top_level_colon(raw_inner)
        arb_type: str | None = None
        raw_val = raw_inner
        if colon_idx is not None:
            prefix = raw_inner[:colon_idx]
            if _is_valid_type_hint(prefix):
                arb_type = prefix
                raw_val = raw_inner[colon_idx + 1 :]
        if not raw_val:
            return None
        decoded = decode_arbitrary_value(raw_val)
        if decoded is None or not decoded:
            return None
        return (root, decoded, arb_type, None)

    colon_idx = _split_first_top_level_colon(raw_inner)
    var_type: str | None = None
    var_name = raw_inner
    if colon_idx is not None:
        prefix = raw_inner[:colon_idx]
        if not _is_valid_type_hint(prefix):
            return None
        var_type = prefix
        var_name = raw_inner[colon_idx + 1 :]
    if not _is_valid_css_var_name(var_name):
        return None
    return (root, None, var_type, var_name)


def parse_candidate(raw: str) -> ParsedCandidate | None:
    """Parse a single Tailwind CSS v4.3.5 candidate token in bounded linear time.

    Returns ``None`` on malformed syntax, unsupported important placement (e.g.
    ``!hover:p-4``), excessive length/nesting, or unsafe injection characters.
    """
    if not raw or len(raw) > MAX_CANDIDATE_LENGTH:
        return None
    if _has_disallowed_whitespace_or_control(raw):
        return None

    split = _split_variants(raw)
    if split is None:
        return None
    variants, utility_raw = split

    has_leading_bang = utility_raw.startswith("!")
    has_trailing_bang = utility_raw.endswith("!")
    if has_leading_bang and has_trailing_bang:
        return None
    if has_leading_bang:
        important = True
        body = utility_raw[1:]
    elif has_trailing_bang:
        important = True
        body = utility_raw[:-1]
    else:
        important = False
        body = utility_raw
    if not body or body.startswith("!") or body.endswith("!"):
        return None

    mod_split = _split_modifier(body)
    if mod_split is None:
        return None
    base, modifier = mod_split

    if base.startswith("["):
        return _parse_arbitrary_property(raw, variants, base, modifier, important)

    if base.startswith("--"):
        return None
    if base.startswith("-"):
        negative = True
        stem = base[1:]
        if not stem or stem.startswith(("!", "[")):
            return None
    else:
        negative = False
        stem = base

    if stem.startswith("("):
        return None

    suffix = _parse_bracket_or_var_suffix(stem)
    if suffix is None:
        return None
    root, arb_val, arb_type, css_var = suffix

    return ParsedCandidate(
        raw=raw,
        variants=variants,
        base=base,
        stem=stem,
        root=root,
        value=stem[len(root) + 1 :] if arb_val is not None or css_var is not None else None,
        arbitrary_value=arb_val,
        arbitrary_type=arb_type,
        css_var=css_var,
        modifier=modifier,
        negative=negative,
        important=important,
        is_arbitrary_property=False,
        arbitrary_property=None,
    )


__all__ = [
    "MAX_BRACKET_DEPTH",
    "MAX_CANDIDATE_LENGTH",
    "MAX_VARIANTS",
    "Candidate",
    "ParsedCandidate",
    "decode_arbitrary_value",
    "is_safe_arbitrary_value",
    "parse_candidate",
]
