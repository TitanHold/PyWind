"""Tailwind CSS v4.3.5 variant engine: 88 built-in variants (orders 1-82) and custom variants."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

from pywind.css_parser import (
    AtRule,
    CSSNode,
    CSSRule,
    CustomVariantDirective,
    LayerBlock,
    Stylesheet,
    VariantDirective,
    parse_css,
)
from pywind.errors import CompileError, CSSParseError
from pywind.theme import Theme
from pywind.utilities.helpers import is_valid_css_ident, parse_length_px
from pywind.utilities.parser import (
    MAX_BRACKET_DEPTH,
    decode_arbitrary_value,
    is_safe_arbitrary_value,
)

VariantKind = Literal["static", "functional", "compound"]
VariantSortKey = tuple[int, float, int, str]

_MAX_COMPOUND_DEPTH = 16
_MAX_CUSTOM_EXPANSION_DEPTH = 16
_MAX_CUSTOM_EXPANSION_STEPS = 4_096
_MAX_TRANSFORMS_PER_VARIANT = 64
_ALLOWED_ARBITRARY_AT_RULES: frozenset[str] = frozenset(
    {"media", "supports", "container", "starting-style", "scope"}
)
_RANGE_AT_RULES: frozenset[str] = frozenset({"media", "container"})
_RANGE_VALUE_START_RE = re.compile(
    r"^(?:[0-9.]|[+-]?[0-9]|calc\(|min\(|max\(|clamp\(|env\(|var\(|(?:min-|max-)?(?:"
    r"width|height|inline-size|block-size|aspect-ratio|color|color-index|"
    r"monochrome|resolution)\b)",
    re.ASCII | re.IGNORECASE,
)
_CUSTOM_VARIANT_NAME_RE = re.compile(r"^[A-Za-z0-9@_-]+\Z", re.ASCII)
_RANGE_LHS_END_RE = re.compile(
    r"(?:[A-Za-z0-9)%\]_])\Z",
    re.ASCII,
)
_NTH_VALUE_RE = re.compile(
    r"^(?:odd|even|\d+|[+-]?\d*n(?:[+-]\d+)?)\Z",
    re.ASCII | re.IGNORECASE,
)
_ATTR_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.:-]*\Z", re.ASCII)
_ATTR_OP_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.:-]*)([~|^$*]?=)(.+)\Z", re.ASCII)
_ARIA_BOOL_ATTRS: frozenset[str] = frozenset(
    {
        "busy",
        "checked",
        "current",
        "disabled",
        "expanded",
        "hidden",
        "invalid",
        "pressed",
        "readonly",
        "required",
        "selected",
    }
)
_COMPOUND_PREFIXES: tuple[str, ...] = ("group", "peer", "not", "in", "has")
_STATIC_BREAKPOINTS: frozenset[str] = frozenset({"sm", "md", "lg", "xl", "2xl"})

ORDER_SENSITIVE_MODIFIERS: frozenset[str] = frozenset(
    {
        "*",
        "**",
        "after",
        "backdrop",
        "before",
        "details-content",
        "file",
        "first-letter",
        "first-line",
        "marker",
        "placeholder",
        "selection",
    }
)


@dataclass(frozen=True, slots=True)
class VariantDef:
    """Metadata for a built-in Tailwind CSS v4.3.5 variant."""

    name: str
    order: int
    kind: VariantKind


@dataclass(frozen=True, slots=True)
class ParsedVariant:
    """Parsed representation of a single variant prefix token."""

    raw: str
    name: str
    value: str | None = None
    modifier: str | None = None
    arbitrary: bool = False


@dataclass(frozen=True, slots=True)
class VariantTransform:
    """Single rule transformation produced by resolving a variant."""

    selector_template: str = "&"
    wrappers: tuple[str, ...] = ()
    prepend_declarations: tuple[tuple[str, str], ...] = ()
    sort_key: VariantSortKey = (0, 0.0, 0, "")
    nest_inner: bool = False


@dataclass(slots=True)
class _CustomEvalState:
    steps: int = 0
    max_steps: int = _MAX_CUSTOM_EXPANSION_STEPS
    memo: dict[tuple[str, int, int], list[VariantTransform]] = field(default_factory=dict)

    def step(self, raw: str) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise CompileError(
                f"@custom-variant '{raw}' exceeded expansion step budget ({self.max_steps})."
            )


BUILTIN_VARIANTS: tuple[VariantDef, ...] = (
    VariantDef("*", 1, "static"),
    VariantDef("**", 2, "static"),
    VariantDef("not", 3, "compound"),
    VariantDef("group", 4, "compound"),
    VariantDef("peer", 5, "compound"),
    VariantDef("first-letter", 6, "static"),
    VariantDef("first-line", 7, "static"),
    VariantDef("marker", 8, "static"),
    VariantDef("selection", 9, "static"),
    VariantDef("file", 10, "static"),
    VariantDef("placeholder", 11, "static"),
    VariantDef("backdrop", 12, "static"),
    VariantDef("details-content", 13, "static"),
    VariantDef("before", 14, "static"),
    VariantDef("after", 15, "static"),
    VariantDef("first", 16, "static"),
    VariantDef("last", 17, "static"),
    VariantDef("only", 18, "static"),
    VariantDef("odd", 19, "static"),
    VariantDef("even", 20, "static"),
    VariantDef("first-of-type", 21, "static"),
    VariantDef("last-of-type", 22, "static"),
    VariantDef("only-of-type", 23, "static"),
    VariantDef("visited", 24, "static"),
    VariantDef("target", 25, "static"),
    VariantDef("open", 26, "static"),
    VariantDef("default", 27, "static"),
    VariantDef("checked", 28, "static"),
    VariantDef("indeterminate", 29, "static"),
    VariantDef("placeholder-shown", 30, "static"),
    VariantDef("autofill", 31, "static"),
    VariantDef("optional", 32, "static"),
    VariantDef("required", 33, "static"),
    VariantDef("valid", 34, "static"),
    VariantDef("invalid", 35, "static"),
    VariantDef("user-valid", 36, "static"),
    VariantDef("user-invalid", 37, "static"),
    VariantDef("in-range", 38, "static"),
    VariantDef("out-of-range", 39, "static"),
    VariantDef("read-only", 40, "static"),
    VariantDef("empty", 41, "static"),
    VariantDef("focus-within", 42, "static"),
    VariantDef("hover", 43, "static"),
    VariantDef("focus", 44, "static"),
    VariantDef("focus-visible", 45, "static"),
    VariantDef("active", 46, "static"),
    VariantDef("enabled", 47, "static"),
    VariantDef("disabled", 48, "static"),
    VariantDef("inert", 49, "static"),
    VariantDef("in", 50, "compound"),
    VariantDef("has", 51, "compound"),
    VariantDef("aria", 52, "functional"),
    VariantDef("data", 53, "functional"),
    VariantDef("nth", 54, "functional"),
    VariantDef("nth-last", 55, "functional"),
    VariantDef("nth-of-type", 56, "functional"),
    VariantDef("nth-last-of-type", 57, "functional"),
    VariantDef("supports", 58, "functional"),
    VariantDef("motion-safe", 59, "static"),
    VariantDef("motion-reduce", 60, "static"),
    VariantDef("contrast-more", 61, "static"),
    VariantDef("contrast-less", 62, "static"),
    VariantDef("max", 63, "functional"),
    VariantDef("sm", 64, "static"),
    VariantDef("md", 64, "static"),
    VariantDef("lg", 64, "static"),
    VariantDef("xl", 64, "static"),
    VariantDef("2xl", 64, "static"),
    VariantDef("min", 64, "functional"),
    VariantDef("@max", 65, "functional"),
    VariantDef("@", 66, "functional"),
    VariantDef("@min", 66, "functional"),
    VariantDef("portrait", 67, "static"),
    VariantDef("landscape", 68, "static"),
    VariantDef("ltr", 69, "static"),
    VariantDef("rtl", 70, "static"),
    VariantDef("dark", 71, "static"),
    VariantDef("starting", 72, "static"),
    VariantDef("print", 73, "static"),
    VariantDef("forced-colors", 74, "static"),
    VariantDef("inverted-colors", 75, "static"),
    VariantDef("pointer-none", 76, "static"),
    VariantDef("pointer-coarse", 77, "static"),
    VariantDef("pointer-fine", 78, "static"),
    VariantDef("any-pointer-none", 79, "static"),
    VariantDef("any-pointer-coarse", 80, "static"),
    VariantDef("any-pointer-fine", 81, "static"),
    VariantDef("noscript", 82, "static"),
)

BUILTIN_VARIANT_MAP: Mapping[str, VariantDef] = MappingProxyType(
    {v.name: v for v in BUILTIN_VARIANTS}
)

_STATIC_TEMPLATES: Mapping[str, tuple[VariantTransform, ...]] = MappingProxyType(
    {
        "*": (VariantTransform(selector_template=":is(& > *)", sort_key=(1, 0.0, 0, "*")),),
        "**": (VariantTransform(selector_template=":is(& *)", sort_key=(2, 0.0, 0, "**")),),
        "first-letter": (
            VariantTransform(
                selector_template="&::first-letter", sort_key=(6, 0.0, 0, "first-letter")
            ),
        ),
        "first-line": (
            VariantTransform(selector_template="&::first-line", sort_key=(7, 0.0, 0, "first-line")),
        ),
        "marker": (
            VariantTransform(selector_template="& ::marker", sort_key=(8, 0.0, 0, "marker")),
            VariantTransform(selector_template="&::marker", sort_key=(8, 0.0, 1, "marker")),
            VariantTransform(
                selector_template="& ::-webkit-details-marker", sort_key=(8, 0.0, 2, "marker")
            ),
            VariantTransform(
                selector_template="&::-webkit-details-marker", sort_key=(8, 0.0, 3, "marker")
            ),
        ),
        "selection": (
            VariantTransform(selector_template="& ::selection", sort_key=(9, 0.0, 0, "selection")),
            VariantTransform(selector_template="&::selection", sort_key=(9, 0.0, 1, "selection")),
        ),
        "file": (
            VariantTransform(
                selector_template="&::file-selector-button", sort_key=(10, 0.0, 0, "file")
            ),
        ),
        "placeholder": (
            VariantTransform(
                selector_template="&::placeholder", sort_key=(11, 0.0, 0, "placeholder")
            ),
        ),
        "backdrop": (
            VariantTransform(selector_template="&::backdrop", sort_key=(12, 0.0, 0, "backdrop")),
        ),
        "details-content": (
            VariantTransform(
                selector_template="&::details-content", sort_key=(13, 0.0, 0, "details-content")
            ),
        ),
        "before": (
            VariantTransform(
                selector_template="&::before",
                prepend_declarations=(("content", "var(--tw-content)"),),
                sort_key=(14, 0.0, 0, "before"),
                nest_inner=True,
            ),
        ),
        "after": (
            VariantTransform(
                selector_template="&::after",
                prepend_declarations=(("content", "var(--tw-content)"),),
                sort_key=(15, 0.0, 0, "after"),
                nest_inner=True,
            ),
        ),
        "first": (
            VariantTransform(selector_template="&:first-child", sort_key=(16, 0.0, 0, "first")),
        ),
        "last": (
            VariantTransform(selector_template="&:last-child", sort_key=(17, 0.0, 0, "last")),
        ),
        "only": (
            VariantTransform(selector_template="&:only-child", sort_key=(18, 0.0, 0, "only")),
        ),
        "odd": (
            VariantTransform(selector_template="&:nth-child(odd)", sort_key=(19, 0.0, 0, "odd")),
        ),
        "even": (
            VariantTransform(selector_template="&:nth-child(even)", sort_key=(20, 0.0, 0, "even")),
        ),
        "first-of-type": (
            VariantTransform(
                selector_template="&:first-of-type", sort_key=(21, 0.0, 0, "first-of-type")
            ),
        ),
        "last-of-type": (
            VariantTransform(
                selector_template="&:last-of-type", sort_key=(22, 0.0, 0, "last-of-type")
            ),
        ),
        "only-of-type": (
            VariantTransform(
                selector_template="&:only-of-type", sort_key=(23, 0.0, 0, "only-of-type")
            ),
        ),
        "visited": (
            VariantTransform(selector_template="&:visited", sort_key=(24, 0.0, 0, "visited")),
        ),
        "target": (
            VariantTransform(selector_template="&:target", sort_key=(25, 0.0, 0, "target")),
        ),
        "open": (
            VariantTransform(
                selector_template="&:is([open], :popover-open, :open)",
                sort_key=(26, 0.0, 0, "open"),
            ),
        ),
        "default": (
            VariantTransform(selector_template="&:default", sort_key=(27, 0.0, 0, "default")),
        ),
        "checked": (
            VariantTransform(selector_template="&:checked", sort_key=(28, 0.0, 0, "checked")),
        ),
        "indeterminate": (
            VariantTransform(
                selector_template="&:indeterminate", sort_key=(29, 0.0, 0, "indeterminate")
            ),
        ),
        "placeholder-shown": (
            VariantTransform(
                selector_template="&:placeholder-shown", sort_key=(30, 0.0, 0, "placeholder-shown")
            ),
        ),
        "autofill": (
            VariantTransform(selector_template="&:autofill", sort_key=(31, 0.0, 0, "autofill")),
        ),
        "optional": (
            VariantTransform(selector_template="&:optional", sort_key=(32, 0.0, 0, "optional")),
        ),
        "required": (
            VariantTransform(selector_template="&:required", sort_key=(33, 0.0, 0, "required")),
        ),
        "valid": (VariantTransform(selector_template="&:valid", sort_key=(34, 0.0, 0, "valid")),),
        "invalid": (
            VariantTransform(selector_template="&:invalid", sort_key=(35, 0.0, 0, "invalid")),
        ),
        "user-valid": (
            VariantTransform(selector_template="&:user-valid", sort_key=(36, 0.0, 0, "user-valid")),
        ),
        "user-invalid": (
            VariantTransform(
                selector_template="&:user-invalid", sort_key=(37, 0.0, 0, "user-invalid")
            ),
        ),
        "in-range": (
            VariantTransform(selector_template="&:in-range", sort_key=(38, 0.0, 0, "in-range")),
        ),
        "out-of-range": (
            VariantTransform(
                selector_template="&:out-of-range", sort_key=(39, 0.0, 0, "out-of-range")
            ),
        ),
        "read-only": (
            VariantTransform(selector_template="&:read-only", sort_key=(40, 0.0, 0, "read-only")),
        ),
        "empty": (VariantTransform(selector_template="&:empty", sort_key=(41, 0.0, 0, "empty")),),
        "focus-within": (
            VariantTransform(
                selector_template="&:focus-within", sort_key=(42, 0.0, 0, "focus-within")
            ),
        ),
        "hover": (
            VariantTransform(
                selector_template="&:hover",
                wrappers=("@media (hover: hover)",),
                sort_key=(43, 0.0, 0, "hover"),
            ),
        ),
        "focus": (VariantTransform(selector_template="&:focus", sort_key=(44, 0.0, 0, "focus")),),
        "focus-visible": (
            VariantTransform(
                selector_template="&:focus-visible", sort_key=(45, 0.0, 0, "focus-visible")
            ),
        ),
        "active": (
            VariantTransform(selector_template="&:active", sort_key=(46, 0.0, 0, "active")),
        ),
        "enabled": (
            VariantTransform(selector_template="&:enabled", sort_key=(47, 0.0, 0, "enabled")),
        ),
        "disabled": (
            VariantTransform(selector_template="&:disabled", sort_key=(48, 0.0, 0, "disabled")),
        ),
        "inert": (
            VariantTransform(
                selector_template="&:is([inert], [inert] *)", sort_key=(49, 0.0, 0, "inert")
            ),
        ),
        "motion-safe": (
            VariantTransform(
                wrappers=("@media (prefers-reduced-motion: no-preference)",),
                sort_key=(59, 0.0, 0, "motion-safe"),
            ),
        ),
        "motion-reduce": (
            VariantTransform(
                wrappers=("@media (prefers-reduced-motion: reduce)",),
                sort_key=(60, 0.0, 0, "motion-reduce"),
            ),
        ),
        "contrast-more": (
            VariantTransform(
                wrappers=("@media (prefers-contrast: more)",),
                sort_key=(61, 0.0, 0, "contrast-more"),
            ),
        ),
        "contrast-less": (
            VariantTransform(
                wrappers=("@media (prefers-contrast: less)",),
                sort_key=(62, 0.0, 0, "contrast-less"),
            ),
        ),
        "portrait": (
            VariantTransform(
                wrappers=("@media (orientation: portrait)",), sort_key=(67, 0.0, 0, "portrait")
            ),
        ),
        "landscape": (
            VariantTransform(
                wrappers=("@media (orientation: landscape)",), sort_key=(68, 0.0, 0, "landscape")
            ),
        ),
        "ltr": (
            VariantTransform(
                selector_template='&:where(:dir(ltr), [dir="ltr"], [dir="ltr"] *)',
                sort_key=(69, 0.0, 0, "ltr"),
            ),
        ),
        "rtl": (
            VariantTransform(
                selector_template='&:where(:dir(rtl), [dir="rtl"], [dir="rtl"] *)',
                sort_key=(70, 0.0, 0, "rtl"),
            ),
        ),
        "dark": (
            VariantTransform(
                wrappers=("@media (prefers-color-scheme: dark)",), sort_key=(71, 0.0, 0, "dark")
            ),
        ),
        "starting": (
            VariantTransform(wrappers=("@starting-style",), sort_key=(72, 0.0, 0, "starting")),
        ),
        "print": (VariantTransform(wrappers=("@media print",), sort_key=(73, 0.0, 0, "print")),),
        "forced-colors": (
            VariantTransform(
                wrappers=("@media (forced-colors: active)",), sort_key=(74, 0.0, 0, "forced-colors")
            ),
        ),
        "inverted-colors": (
            VariantTransform(
                wrappers=("@media (inverted-colors: inverted)",),
                sort_key=(75, 0.0, 0, "inverted-colors"),
            ),
        ),
        "pointer-none": (
            VariantTransform(
                wrappers=("@media (pointer: none)",), sort_key=(76, 0.0, 0, "pointer-none")
            ),
        ),
        "pointer-coarse": (
            VariantTransform(
                wrappers=("@media (pointer: coarse)",), sort_key=(77, 0.0, 0, "pointer-coarse")
            ),
        ),
        "pointer-fine": (
            VariantTransform(
                wrappers=("@media (pointer: fine)",), sort_key=(78, 0.0, 0, "pointer-fine")
            ),
        ),
        "any-pointer-none": (
            VariantTransform(
                wrappers=("@media (any-pointer: none)",), sort_key=(79, 0.0, 0, "any-pointer-none")
            ),
        ),
        "any-pointer-coarse": (
            VariantTransform(
                wrappers=("@media (any-pointer: coarse)",),
                sort_key=(80, 0.0, 0, "any-pointer-coarse"),
            ),
        ),
        "any-pointer-fine": (
            VariantTransform(
                wrappers=("@media (any-pointer: fine)",), sort_key=(81, 0.0, 0, "any-pointer-fine")
            ),
        ),
        "noscript": (
            VariantTransform(
                wrappers=("@media (scripting: none)",), sort_key=(82, 0.0, 0, "noscript")
            ),
        ),
    }
)


def _split_top_level_slash(raw: str) -> tuple[str, str | None] | None:
    slash_idx: int | None = None
    stack: list[str] = []
    in_quote: str | None = None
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
        elif ch == "/" and not stack:
            if slash_idx is not None:
                return None
            slash_idx = i
    if in_quote is not None or stack:
        return None
    if slash_idx is None:
        return (raw, None)
    left = raw[:slash_idx]
    right = raw[slash_idx + 1 :]
    if not left or not right:
        return None
    return (left, right)


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    stack: list[str] = []
    in_quote: str | None = None
    start = 0
    n = len(text)
    i = 0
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
        if ch == "\\":
            j = i
            while j < n and text[j] == "\\":
                j += 1
            i = j + 1 if (j - i) % 2 == 1 and j < n else j
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch in ("[", "("):
            if len(stack) >= MAX_BRACKET_DEPTH:
                return []
            stack.append("]" if ch == "[" else ")")
        elif ch in ("]", ")") and stack and stack[-1] == ch:
            stack.pop()
        elif ch == "," and not stack:
            part = text[start:i].strip()
            if part:
                parts.append(part)
            start = i + 1
        i += 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _split_top_level_commas_strict(text: str) -> list[str] | None:
    """Split on top-level commas while skipping escaped chars and rejecting empty branches."""
    parts: list[str] = []
    stack: list[str] = []
    in_quote: str | None = None
    start = 0
    n = len(text)
    i = 0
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
        if ch == "\\":
            j = i
            while j < n and text[j] == "\\":
                j += 1
            i = j + 1 if (j - i) % 2 == 1 and j < n else j
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch in ("[", "("):
            if len(stack) >= MAX_BRACKET_DEPTH:
                return None
            stack.append("]" if ch == "[" else ")")
        elif ch in ("]", ")"):
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
        elif ch == "," and not stack:
            part = text[start:i].strip()
            if not part:
                return None
            parts.append(part)
            start = i + 1
        i += 1
    if in_quote is not None or stack:
        return None
    tail = text[start:].strip()
    if not tail:
        return None
    parts.append(tail)
    return parts


def _escape_marker_name(name: str) -> str:
    out: list[str] = []
    for i, ch in enumerate(name):
        if i == 0 and "0" <= ch <= "9":
            out.append(f"\\{ord(ch):x} ")
        elif ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch in ("-", "_"):
            out.append(ch)
        else:
            out.append(f"\\{ch}")
    return "".join(out)


def _is_matching_brackets(raw: str) -> bool:
    if len(raw) < 2 or not raw.startswith("[") or not raw.endswith("]"):
        return False
    stack: list[str] = []
    in_quote: str | None = None
    for i, ch in enumerate(raw):
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            continue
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
            if not stack and i != len(raw) - 1:
                return False
    return in_quote is None and not stack


def _mask_media_range_ops(
    at_name: str,
    raw_rest: str,
) -> tuple[str, list[tuple[int, str]]] | None:
    """Validate and mask CSS Level 4 range ops inside ``@media`` / ``@container`` parens.

    Returns ``(masked_text, [(decoded_index, original_op_char), ...])`` or ``None``
    if any ``<`` or ``>`` is unsafe or outside valid parenthesized range syntax.
    """
    if at_name not in _RANGE_AT_RULES:
        return (raw_rest, [])
    chars = list(raw_rest)
    ops: list[tuple[int, str]] = []
    in_quote: str | None = None
    paren_depth = 0
    decoded_idx = 0
    n = len(raw_rest)
    i = 0
    while i < n:
        ch = raw_rest[i]
        if ch == "\\" and i + 1 < n and raw_rest[i + 1] == "_":
            decoded_idx += 1
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            decoded_idx += 1
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            if paren_depth == 0:
                return None
            paren_depth -= 1
        elif ch in ("<", ">"):
            if paren_depth < 1:
                return None
            if i + 1 < n and raw_rest[i + 1] in ("<", ">", "/", "!", "?"):
                return None
            lhs_end = i - 1
            while lhs_end >= 0 and raw_rest[lhs_end] in (" ", "_"):
                lhs_end -= 1
            if lhs_end < 0 or _RANGE_LHS_END_RE.match(raw_rest[lhs_end]) is None:
                return None
            rhs_start = i + 2 if (i + 1 < n and raw_rest[i + 1] == "=") else i + 1
            while rhs_start < n and raw_rest[rhs_start] in (" ", "_"):
                rhs_start += 1
            if _RANGE_VALUE_START_RE.match(raw_rest[rhs_start:]) is None:
                return None
            ops.append((decoded_idx, ch))
            chars[i] = "="
        decoded_idx += 1
        i += 1
    if in_quote is not None or paren_depth != 0:
        return None
    return ("".join(chars), ops)


def _mask_supports_selector_ops(
    raw_expr: str,
    *,
    underscores_as_spaces: bool = False,
) -> tuple[str, list[tuple[int, str]]] | None:
    """Allow CSS child combinator ``>`` strictly inside ``selector(...)`` in ``@supports``."""
    chars = list(raw_expr)
    ops: list[tuple[int, str]] = []
    in_quote: str | None = None
    paren_depth = 0
    selector_depths: list[int] = []
    decoded_idx = 0
    n = len(raw_expr)
    i = 0
    while i < n:
        ch = raw_expr[i]
        if ch == "\\" and i + 1 < n and raw_expr[i + 1] == "_":
            decoded_idx += 1
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            decoded_idx += 1
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            paren_depth += 1
            if i >= 8 and raw_expr[i - 8 : i].lower() == "selector":
                is_boundary = i == 8
                if not is_boundary:
                    prev = raw_expr[i - 9]
                    if prev == "_":
                        if underscores_as_spaces:
                            bs = 0
                            j = i - 10
                            while j >= 0 and raw_expr[j] == "\\":
                                bs += 1
                                j -= 1
                            is_boundary = bs % 2 == 0
                        else:
                            is_boundary = False
                    else:
                        is_boundary = not (prev.isalnum() or prev == "-")
                if is_boundary:
                    selector_depths.append(paren_depth)
        elif ch == ")":
            if paren_depth == 0:
                return None
            if selector_depths and selector_depths[-1] == paren_depth:
                selector_depths.pop()
            paren_depth -= 1
        elif ch == "<":
            return None
        elif ch == ">":
            if not selector_depths:
                return None
            if i + 1 < n and raw_expr[i + 1] in ("<", ">", "=", "/", "!", "?"):
                return None
            ops.append((decoded_idx, ">"))
            chars[i] = "+"
        decoded_idx += 1
        i += 1
    if in_quote is not None or paren_depth != 0:
        return None
    return ("".join(chars), ops)


def _is_safe_at_rule_params(at_name: str, params: str) -> bool:
    low_name = at_name.lower()
    if low_name not in _ALLOWED_ARBITRARY_AT_RULES:
        return False
    if low_name == "starting-style":
        return not params.strip()
    if not params.strip():
        return False
    if low_name in _RANGE_AT_RULES and ("<" in params or ">" in params):
        masked_pair = _mask_media_range_ops(low_name, params)
        if masked_pair is None:
            return False
        return is_safe_arbitrary_value(masked_pair[0])
    if low_name == "supports" and ("<" in params or ">" in params):
        masked_pair = _mask_supports_selector_ops(params)
        if masked_pair is None:
            return False
        return is_safe_arbitrary_value(masked_pair[0])
    return is_safe_arbitrary_value(params)


def validate_arbitrary_variant(raw: str) -> str | None:
    """Decode and validate an arbitrary variant token ``[...]``.

    Returns the decoded inner selector/at-rule string or ``None`` if invalid/unsafe.
    """
    if not _is_matching_brackets(raw):
        return None
    inner_raw = raw[1:-1]
    if not inner_raw:
        return None
    stripped_raw = inner_raw.lstrip()
    if stripped_raw.startswith("@"):
        return _validate_arbitrary_at_rule_raw(stripped_raw)
    decoded = decode_arbitrary_value(inner_raw, allow_child_combinator=True)
    if decoded is None:
        return None
    stripped = decoded.strip()
    if not stripped or not _has_unquoted_amp(stripped):
        return None
    return stripped


def _validate_arbitrary_at_rule_raw(raw_rule: str) -> str | None:
    idx = 1
    n = len(raw_rule)
    while idx < n and (
        ("a" <= raw_rule[idx] <= "z") or ("A" <= raw_rule[idx] <= "Z") or raw_rule[idx] == "-"
    ):
        idx += 1
    at_name = raw_rule[1:idx].lower()
    if at_name not in _ALLOWED_ARBITRARY_AT_RULES:
        return None
    raw_rest = raw_rule[idx:]
    if at_name == "starting-style":
        decoded_rest = decode_arbitrary_value(raw_rest, allow_child_combinator=False)
        if decoded_rest is not None and not decoded_rest.strip():
            return "@starting-style"
        return None
    masked_ops: list[tuple[int, str]] = []
    scan_rest = raw_rest
    if at_name in _RANGE_AT_RULES and ("<" in raw_rest or ">" in raw_rest):
        masked_pair = _mask_media_range_ops(at_name, raw_rest)
        if masked_pair is None:
            return None
        scan_rest, masked_ops = masked_pair
    elif at_name == "supports" and ("<" in raw_rest or ">" in raw_rest):
        masked_pair = _mask_supports_selector_ops(raw_rest, underscores_as_spaces=True)
        if masked_pair is None:
            return None
        scan_rest, masked_ops = masked_pair
    decoded_rest = decode_arbitrary_value(scan_rest, allow_child_combinator=False)
    if decoded_rest is None:
        return None
    if masked_ops:
        rest_chars = list(decoded_rest)
        for pos, op_ch in masked_ops:
            if 0 <= pos < len(rest_chars):
                rest_chars[pos] = op_ch
        decoded_rest = "".join(rest_chars)
    rest = decoded_rest.strip()
    if not rest:
        return None
    return f"@{at_name} {rest}"


def _width_sort_key(order: int, length_val: str, raw: str, *, descending: bool) -> VariantSortKey:
    px = parse_length_px(length_val)
    if px is not None:
        return (order, -px if descending else px, 0, raw)
    return (order, -1e18 if descending else 1e18, 1, length_val)


def _strip_self_amp(template: str) -> str:
    if template.startswith("&"):
        return template[1:]
    return template


def _replace_amp_counted(template: str, replacement: str) -> tuple[str, int]:
    """Replace unquoted, unescaped ``&`` tokens and return ``(result, count)``."""
    if "&" not in template:
        return (template, 0)
    out: list[str] = []
    in_quote: str | None = None
    replaced = 0
    n = len(template)
    i = 0
    while i < n:
        ch = template[i]
        if ch == "\\":
            j = i
            while j < n and template[j] == "\\":
                j += 1
            bs_count = j - i
            if in_quote is not None:
                out.append(template[i:j])
                if j < n and template[j] == in_quote and bs_count % 2 == 1:
                    out.append(template[j])
                    i = j + 1
                else:
                    i = j
                continue
            if j < n and template[j] == "&":
                if bs_count % 2 == 1:
                    out.append(template[i : j + 1])
                else:
                    out.append(template[i:j])
                    out.append(replacement)
                    replaced += 1
                i = j + 1
                continue
            if j < n and template[j] in ("'", '"') and bs_count % 2 == 1:
                out.append(template[i : j + 1])
                i = j + 1
                continue
            out.append(template[i:j])
            i = j
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            out.append(ch)
        elif ch in ("'", '"'):
            in_quote = ch
            out.append(ch)
        elif ch == "&":
            out.append(replacement)
            replaced += 1
        else:
            out.append(ch)
        i += 1
    return ("".join(out), replaced)


def _safe_replace_amp(template: str, replacement: str) -> str:
    return _replace_amp_counted(template, replacement)[0]


def _has_unquoted_amp(template: str) -> bool:
    return _replace_amp_counted(template, "")[1] > 0


def _decode_attr_arbitrary(raw: str) -> str | None:
    """Decode ``data-[...]`` / ``aria-[...]``, allowing ``>`` only inside quoted values."""
    if ">" not in raw:
        return decode_arbitrary_value(raw)
    in_quote: str | None = None
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n and raw[i + 1] == "_":
            i += 2
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == ">":
            return None
        i += 1
    if in_quote is not None:
        return None
    return decode_arbitrary_value(raw, allow_child_combinator=True)


def _quote_attr_value(val: str) -> str | None:
    if len(val) >= 2 and val[0] in ('"', "'") and val[-1] == val[0]:
        quote = val[0]
        inner = val[1:-1]
        i = 0
        while i < len(inner):
            ch = inner[i]
            if ch == "\\" and i + 1 < len(inner):
                i += 2
                continue
            if ch == quote:
                return None
            i += 1
        return val
    if '"' in val:
        escaped = val.replace("'", "\\'")
        return f"'{escaped}'"
    return f'"{val}"'


def parse_variant_token(raw: str) -> ParsedVariant | None:
    """Parse a single variant token into ``(name, value, modifier, arbitrary)``."""
    if not raw or raw.startswith("!"):
        return None
    if raw.startswith("["):
        if not _is_matching_brackets(raw):
            return None
        return ParsedVariant(raw=raw, name=raw, value=raw, modifier=None, arbitrary=True)
    # Reject Tailwind v4 invalid `supports-(...)` parenthesis form (Edge Case #12).
    if raw.startswith("supports-("):
        return None
    split = _split_top_level_slash(raw)
    if split is None:
        return None
    head, modifier = split
    if modifier is not None and not is_valid_css_ident(modifier):
        return None
    if head in _STATIC_TEMPLATES and modifier is None:
        return ParsedVariant(raw=raw, name=head, value=None, modifier=None)
    if head.startswith("@"):
        if head.startswith("@max-"):
            return ParsedVariant(raw=raw, name="@max", value=head[5:], modifier=modifier)
        if head.startswith("@min-"):
            return ParsedVariant(raw=raw, name="@min", value=head[5:], modifier=modifier)
        return ParsedVariant(raw=raw, name="@", value=head[1:], modifier=modifier)
    for prefix in ("nth-last-of-type-", "nth-of-type-", "nth-last-", "nth-"):
        if head.startswith(prefix):
            return ParsedVariant(
                raw=raw, name=prefix[:-1], value=head[len(prefix) :], modifier=modifier
            )
    for prefix in _COMPOUND_PREFIXES:
        marker = f"{prefix}-"
        if head.startswith(marker):
            val = head[len(marker) :]
            if not val:
                return None
            if prefix == "not" and modifier is not None and val.startswith(("group-", "peer-")):
                return ParsedVariant(raw=raw, name=prefix, value=f"{val}/{modifier}", modifier=None)
            return ParsedVariant(raw=raw, name=prefix, value=val, modifier=modifier)
    for prefix in ("aria-", "data-", "supports-", "max-", "min-"):
        if head.startswith(prefix):
            val = head[len(prefix) :]
            if not val:
                return None
            return ParsedVariant(raw=raw, name=prefix[:-1], value=val, modifier=modifier)
    return ParsedVariant(raw=raw, name=head, value=None, modifier=modifier)


def _iter_custom_variants(nodes: Sequence[CSSNode]) -> list[CustomVariantDirective]:
    found: list[CustomVariantDirective] = []
    for node in nodes:
        if isinstance(node, CustomVariantDirective):
            found.append(node)
        elif isinstance(node, LayerBlock):
            found.extend(_iter_custom_variants(node.body))
    return found


def _collect_variant_refs(nodes: Sequence[CSSNode]) -> list[str]:
    refs: list[str] = []
    for node in nodes:
        if isinstance(node, VariantDirective):
            refs.append(node.name)
            refs.extend(_collect_variant_refs(node.body))
        elif isinstance(node, CSSRule):
            refs.extend(_collect_variant_refs(node.children))
        elif isinstance(node, AtRule):
            # Always traverse AtRule.children (nested grouping rules leave AtRule.body == "").
            refs.extend(_collect_variant_refs(node.children))
        elif isinstance(node, LayerBlock):
            refs.extend(_collect_variant_refs(node.body))
    return refs


def _extract_custom_dep_names(raw_ref: str, custom_names: Mapping[str, object]) -> list[str]:
    deps: list[str] = []
    parsed = parse_variant_token(raw_ref)
    if parsed is None:
        return deps
    if parsed.name in custom_names:
        deps.append(parsed.name)
    if parsed.name in _COMPOUND_PREFIXES and parsed.value is not None:
        deps.extend(_extract_custom_dep_names(parsed.value, custom_names))
    return deps


def _negate_wrapper(wrapper: str) -> str | None:
    if wrapper == "@starting-style":
        return None
    if wrapper.startswith("@media "):
        cond = wrapper[len("@media ") :].strip()
        if cond.startswith("not "):
            return f"@media {cond[4:].strip()}"
        return f"@media not {cond}"
    if wrapper.startswith("@supports "):
        cond = wrapper[len("@supports ") :].strip()
        if cond.startswith("not "):
            return f"@supports {cond[4:].strip()}"
        return f"@supports not {cond}"
    if wrapper.startswith("@container "):
        cond = wrapper[len("@container ") :].strip()
        paren = cond.find("(")
        if paren == -1:
            return None
        prefix = cond[:paren].strip()
        query = cond[paren:].strip()
        if prefix == "not":
            return f"@container {query}"
        if prefix.endswith(" not"):
            return f"@container {prefix[:-4].strip()} {query}"
        prefix_part = f"{prefix} " if prefix else ""
        return f"@container {prefix_part}not {query}"
    return None


def _is_negatable_selector(sel: str) -> bool:
    return "::" not in sel


def _has_leading_combinator(sel: str) -> bool:
    parts = _split_top_level_commas(sel)
    if not parts:
        return sel.lstrip().startswith((">", "+", "~"))
    return any(part.lstrip().startswith((">", "+", "~")) for part in parts)


def _has_trailing_combinator(sel: str) -> bool:
    """Return ``True`` if ``sel`` ends with an unescaped combinator (``>``, ``+``, ``~``)."""
    stripped = sel.rstrip()
    if not stripped or stripped[-1] not in (">", "+", "~"):
        return False
    bs = 0
    j = len(stripped) - 2
    while j >= 0 and stripped[j] == "\\":
        bs += 1
        j -= 1
    return bs % 2 == 0


def _has_invalid_star_amp(template: str) -> bool:
    """Return ``True`` if unquoted ``&`` would become invalid compound ``*`` (e.g. ``div&``)."""
    if "&" not in template:
        return False
    in_quote: str | None = None
    n = len(template)
    i = 0
    while i < n:
        ch = template[i]
        if ch == "\\":
            j = i
            while j < n and template[j] == "\\":
                j += 1
            bs_count = j - i
            if in_quote is not None:
                i = j + 1 if (j < n and template[j] == in_quote and bs_count % 2 == 1) else j
                continue
            if j < n and template[j] in ("&", "'", '"') and bs_count % 2 == 1:
                i = j + 1
                continue
            i = j
            continue
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == "&":
            prev_ch = template[i - 1] if i > 0 else None
            next_ch = template[i + 1] if i + 1 < n else None
            if prev_ch is not None and not (prev_ch.isspace() or prev_ch in "(,>+~"):
                return True
            if next_ch is not None and (next_ch.isalnum() or next_ch in "-_*\\"):
                return True
        i += 1
    return False


def _rewrite_has_in_branch(branch: str, amp_replacement: str = "*") -> str | None:
    """Rewrite one ``has-*`` / ``in-*`` branch using uniform Tailwind v4 ``*`` parity."""
    b = branch.strip()
    if not b or b == "&" or _has_trailing_combinator(b):
        return None
    target = b
    if b.startswith("&"):
        rest = b[1:]
        if not rest.strip() or rest.strip() == "&":
            return None
        # Strip leading & only for compound attachment (&.a, &:focus, &[attr], &p).
        # Keep & -> * for descendant/combinator forms (& p, & > p, &>p, &+p, &~p).
        if not rest[0].isspace() and rest[0] not in (">", "+", "~"):
            target = rest
    if _has_invalid_star_amp(target):
        return None
    return _safe_replace_amp(target, amp_replacement)


class VariantRegistry:
    """Registry holding the 88 built-in Tailwind v4.3.5 variants plus ``@custom-variant`` rules."""

    def __init__(self, theme: Theme | None = None) -> None:
        self._theme: Theme = theme if theme is not None else Theme.defaults()
        self._custom: dict[str, tuple[int, CustomVariantDirective, tuple[CSSNode, ...]]] = {}
        self._custom_counter = 0

    @property
    def theme(self) -> Theme:
        return self._theme

    @classmethod
    def from_stylesheet(cls, stylesheet: Stylesheet, theme: Theme) -> VariantRegistry:
        """Build a ``VariantRegistry`` from ``stylesheet`` and run eager cycle detection."""
        registry = cls(theme=theme)
        for directive in _iter_custom_variants(stylesheet.nodes):
            registry._register_unchecked(directive)
        registry.validate_cycles()
        return registry

    def _register_unchecked(self, directive: CustomVariantDirective) -> None:
        builtin = BUILTIN_VARIANT_MAP.get(directive.name)
        if builtin is None and not _CUSTOM_VARIANT_NAME_RE.match(directive.name):
            raise CompileError(f"Invalid @custom-variant name: {directive.name!r}.")
        if builtin is not None:
            order = builtin.order
        elif directive.name in self._custom:
            order = self._custom[directive.name][0]
        else:
            order = 83 + self._custom_counter
            self._custom_counter += 1
        nodes: tuple[CSSNode, ...] = directive.nodes
        if directive.selector is None and not nodes and directive.body is not None:
            wrapped = f"@custom-variant {directive.name} {{ {directive.body} }}"
            try:
                parsed_sheet = parse_css(wrapped)
            except CSSParseError as exc:
                raise CompileError(f"Invalid @custom-variant '{directive.name}': {exc}") from exc
            parsed_cv = parsed_sheet.custom_variants
            if not parsed_cv:
                raise CompileError(f"Invalid @custom-variant '{directive.name}': missing @slot.")
            nodes = parsed_cv[0].nodes
        if directive.selector is not None and not is_safe_arbitrary_value(
            directive.selector, allow_child_combinator=True
        ):
            raise CompileError(f"Unsafe selector in @custom-variant '{directive.name}'.")
        self._validate_custom_nodes_safety(directive.name, nodes)
        self._custom[directive.name] = (order, directive, nodes)

    def _validate_custom_nodes_safety(self, name: str, nodes: Sequence[CSSNode]) -> None:
        for node in nodes:
            if isinstance(node, AtRule):
                if node.name != "slot":
                    if not _is_safe_at_rule_params(node.name, node.params):
                        raise CompileError(
                            f"Unsafe @{node.name} directive in @custom-variant '{name}'."
                        )
                    self._validate_custom_nodes_safety(name, node.children)
            elif isinstance(node, CSSRule):
                parts = _split_top_level_commas_strict(node.selector)
                if not parts:
                    raise CompileError(f"Unsafe selector in @custom-variant '{name}'.")
                for part in parts:
                    if not is_safe_arbitrary_value(part, allow_child_combinator=True):
                        raise CompileError(f"Unsafe selector in @custom-variant '{name}'.")
                self._validate_custom_nodes_safety(name, node.children)
            elif isinstance(node, (VariantDirective, LayerBlock)):
                self._validate_custom_nodes_safety(name, node.body)

    def register_custom_variant(self, directive: CustomVariantDirective) -> None:
        """Register a ``@custom-variant`` directive and validate for dependency cycles."""
        self._register_unchecked(directive)
        self.validate_cycles()

    def validate_cycles(self) -> None:
        """Run eager 3-color DFS cycle detection across all registered custom variants."""
        # 0 = unvisited, 1 = visiting (GRAY), 2 = done (BLACK)
        state: dict[str, int] = dict.fromkeys(self._custom, 0)
        stack: list[str] = []

        def _visit(name: str) -> None:
            state[name] = 1
            stack.append(name)
            _, directive, nodes = self._custom[name]
            if directive.selector is None and nodes:
                for raw_ref in _collect_variant_refs(nodes):
                    for dep in _extract_custom_dep_names(raw_ref, self._custom):
                        dep_state = state.get(dep, 0)
                        if dep_state == 1:
                            cycle_start = stack.index(dep)
                            chain = " -> ".join([*stack[cycle_start:], dep])
                            raise CompileError(f"Circular @custom-variant dependency: {chain}")
                        if dep_state == 0:
                            _visit(dep)
            stack.pop()
            state[name] = 2

        for name in sorted(self._custom):
            if state[name] == 0:
                _visit(name)

    def has_variant(self, name: str) -> bool:
        """Return ``True`` if ``name`` is a registered custom or built-in variant."""
        if name in self._custom or name in BUILTIN_VARIANT_MAP:
            return True
        return self._theme.lookup("breakpoint", name) is not None

    def resolve(
        self,
        variant: str | ParsedVariant,
        *,
        _depth: int = 0,
        _custom_stack: tuple[str, ...] = (),
        _allow_custom: bool = True,
        _eval_state: _CustomEvalState | None = None,
    ) -> list[VariantTransform] | None:
        """Resolve a variant token to one or more ``VariantTransform`` entries."""
        if _depth > _MAX_COMPOUND_DEPTH:
            return None
        parsed = parse_variant_token(variant) if isinstance(variant, str) else variant
        if parsed is None:
            return None

        if parsed.arbitrary:
            inner = validate_arbitrary_variant(parsed.raw)
            if inner is None:
                return None
            if inner.startswith("@"):
                return [VariantTransform(wrappers=(inner,), sort_key=(101, 0.0, 0, parsed.raw))]
            return [VariantTransform(selector_template=inner, sort_key=(100, 0.0, 0, parsed.raw))]

        if _allow_custom and parsed.value is None and parsed.modifier is None:
            custom_entry = self._custom.get(parsed.name)
            if custom_entry is not None:
                eval_state = _eval_state if _eval_state is not None else _CustomEvalState()
                return self._resolve_custom(
                    parsed.name, custom_entry, _depth, _custom_stack, eval_state
                )

        if parsed.name in _STATIC_TEMPLATES and parsed.value is None and parsed.modifier is None:
            return list(_STATIC_TEMPLATES[parsed.name])

        if parsed.name in _STATIC_BREAKPOINTS and parsed.value is None and parsed.modifier is None:
            bp = self._theme.lookup("breakpoint", parsed.name)
            if bp is None:
                return None
            return [
                VariantTransform(
                    wrappers=(f"@media (width >= {bp})",),
                    sort_key=_width_sort_key(64, bp, parsed.raw, descending=False),
                )
            ]

        if parsed.name == "min" and parsed.modifier is None and parsed.value is not None:
            return self._resolve_breakpoint(parsed.value, parsed.raw, order=64, max_mode=False)
        if parsed.name == "max" and parsed.modifier is None and parsed.value is not None:
            return self._resolve_breakpoint(parsed.value, parsed.raw, order=63, max_mode=True)
        if parsed.name == "@":
            if parsed.value is None:
                return None
            return self._resolve_container(
                parsed.value, parsed.modifier, parsed.raw, order=66, max_mode=False
            )
        if parsed.name == "@min":
            if parsed.value is None:
                return None
            return self._resolve_container(
                parsed.value, parsed.modifier, parsed.raw, order=66, max_mode=False
            )
        if parsed.name == "@max":
            if parsed.value is None:
                return None
            return self._resolve_container(
                parsed.value, parsed.modifier, parsed.raw, order=65, max_mode=True
            )
        if parsed.name == "aria" and parsed.modifier is None and parsed.value is not None:
            return self._resolve_aria(parsed.value, parsed.raw)
        if parsed.name == "data" and parsed.modifier is None and parsed.value is not None:
            return self._resolve_data(parsed.value, parsed.raw)
        if parsed.name in ("nth", "nth-last", "nth-of-type", "nth-last-of-type"):
            if parsed.modifier is not None or parsed.value is None:
                return None
            return self._resolve_nth(parsed.name, parsed.value, parsed.raw)
        if parsed.name == "supports" and parsed.modifier is None and parsed.value is not None:
            return self._resolve_supports(parsed.value, parsed.raw)
        if parsed.name in _COMPOUND_PREFIXES and parsed.value is not None:
            return self._resolve_compound(
                parsed.name,
                parsed.value,
                parsed.modifier,
                parsed.raw,
                _depth=_depth,
                _custom_stack=_custom_stack,
                _eval_state=_eval_state,
            )

        # Custom breakpoint tokens defined via `@theme { --breakpoint-tablet: 50rem; }`.
        if parsed.value is None and parsed.modifier is None:
            custom_bp = self._theme.lookup("breakpoint", parsed.name)
            if custom_bp is not None:
                return [
                    VariantTransform(
                        wrappers=(f"@media (width >= {custom_bp})",),
                        sort_key=_width_sort_key(64, custom_bp, parsed.raw, descending=False),
                    )
                ]
        return None

    def _resolve_custom(
        self,
        name: str,
        entry: tuple[int, CustomVariantDirective, tuple[CSSNode, ...]],
        depth: int,
        custom_stack: tuple[str, ...],
        eval_state: _CustomEvalState,
    ) -> list[VariantTransform]:
        if name in custom_stack:
            cycle_start = custom_stack.index(name)
            chain = " -> ".join([*custom_stack[cycle_start:], name])
            raise CompileError(f"Circular @custom-variant dependency: {chain}")
        if len(custom_stack) >= _MAX_CUSTOM_EXPANSION_DEPTH:
            raise CompileError(
                f"@custom-variant '{name}' exceeded nesting depth ({_MAX_CUSTOM_EXPANSION_DEPTH})."
            )
        eval_state.step(name)
        cache_key = (name, depth, len(custom_stack))
        cached = eval_state.memo.get(cache_key)
        if cached is not None:
            return list(cached)
        order, directive, nodes = entry
        if directive.selector is not None:
            parts = _split_top_level_commas_strict(directive.selector)
            if not parts:
                raise CompileError(f"@custom-variant '{name}' has empty selector.")
            if len(parts) > _MAX_TRANSFORMS_PER_VARIANT:
                raise CompileError(
                    f"@custom-variant '{name}' exceeded expansion limit "
                    f"({_MAX_TRANSFORMS_PER_VARIANT})."
                )
            out = [
                VariantTransform(selector_template=part, sort_key=(order, 0.0, idx, name))
                for idx, part in enumerate(parts)
            ]
            eval_state.memo[cache_key] = out
            return list(out)
        next_stack = (*custom_stack, name)
        expanded = self._expand_custom_nodes(
            nodes,
            current=[
                VariantTransform(selector_template="&", wrappers=(), sort_key=(order, 0.0, 0, name))
            ],
            depth=depth,
            custom_stack=next_stack,
            order=order,
            raw=name,
            eval_state=eval_state,
        )
        if not expanded:
            raise CompileError(f"@custom-variant '{name}' did not produce any @slot branch.")
        out = [
            VariantTransform(
                selector_template=t.selector_template,
                wrappers=t.wrappers,
                prepend_declarations=t.prepend_declarations,
                sort_key=(order, 0.0, idx, name),
                nest_inner=t.nest_inner,
            )
            for idx, t in enumerate(expanded)
        ]
        eval_state.memo[cache_key] = out
        return list(out)

    def _expand_custom_nodes(
        self,
        nodes: Sequence[CSSNode],
        current: list[VariantTransform],
        *,
        depth: int,
        custom_stack: tuple[str, ...],
        order: int,
        raw: str,
        eval_state: _CustomEvalState,
    ) -> list[VariantTransform]:
        results: list[VariantTransform] = []
        for node in nodes:
            eval_state.step(raw)
            if isinstance(node, AtRule):
                if node.name == "slot":
                    results.extend(current)
                else:
                    if not _is_safe_at_rule_params(node.name, node.params):
                        raise CompileError(
                            f"Unsafe @{node.name} directive in @custom-variant '{raw}'."
                        )
                    header = (
                        f"@{node.name} {node.params}".strip() if node.params else f"@{node.name}"
                    )
                    wrapped = [
                        VariantTransform(
                            selector_template=t.selector_template,
                            wrappers=(*t.wrappers, header),
                            prepend_declarations=t.prepend_declarations,
                            sort_key=t.sort_key,
                            nest_inner=t.nest_inner,
                        )
                        for t in current
                    ]
                    results.extend(
                        self._expand_custom_nodes(
                            node.children,
                            wrapped,
                            depth=depth,
                            custom_stack=custom_stack,
                            order=order,
                            raw=raw,
                            eval_state=eval_state,
                        )
                    )
            elif isinstance(node, CSSRule):
                parts = _split_top_level_commas_strict(node.selector)
                if not parts:
                    raise CompileError(f"Unsafe selector in @custom-variant '{raw}'.")
                if len(parts) > _MAX_TRANSFORMS_PER_VARIANT:
                    raise CompileError(
                        f"@custom-variant '{raw}' exceeded expansion limit "
                        f"({_MAX_TRANSFORMS_PER_VARIANT})."
                    )
                for part in parts:
                    if not is_safe_arbitrary_value(part, allow_child_combinator=True):
                        raise CompileError(f"Unsafe selector in @custom-variant '{raw}'.")
                    next_cur = [
                        VariantTransform(
                            selector_template=_safe_replace_amp(part, t.selector_template),
                            wrappers=t.wrappers,
                            prepend_declarations=t.prepend_declarations,
                            sort_key=t.sort_key,
                            nest_inner=t.nest_inner,
                        )
                        for t in current
                    ]
                    results.extend(
                        self._expand_custom_nodes(
                            node.children,
                            next_cur,
                            depth=depth,
                            custom_stack=custom_stack,
                            order=order,
                            raw=raw,
                            eval_state=eval_state,
                        )
                    )
                    if len(results) > _MAX_TRANSFORMS_PER_VARIANT:
                        raise CompileError(
                            f"@custom-variant '{raw}' exceeded expansion limit "
                            f"({_MAX_TRANSFORMS_PER_VARIANT})."
                        )
            elif isinstance(node, VariantDirective):
                v_transforms = self.resolve(
                    node.name,
                    _depth=depth,
                    _custom_stack=custom_stack,
                    _eval_state=eval_state,
                )
                if v_transforms is None:
                    raise CompileError(
                        f"Unknown @variant '{node.name}' inside @custom-variant '{raw}'."
                    )
                combined = _compose_transforms(current, v_transforms)
                results.extend(
                    self._expand_custom_nodes(
                        node.body,
                        combined,
                        depth=depth,
                        custom_stack=custom_stack,
                        order=order,
                        raw=raw,
                        eval_state=eval_state,
                    )
                )
            elif isinstance(node, LayerBlock):
                results.extend(
                    self._expand_custom_nodes(
                        node.body,
                        current,
                        depth=depth,
                        custom_stack=custom_stack,
                        order=order,
                        raw=raw,
                        eval_state=eval_state,
                    )
                )
            if len(results) > _MAX_TRANSFORMS_PER_VARIANT:
                raise CompileError(
                    f"@custom-variant '{raw}' exceeded expansion limit "
                    f"({_MAX_TRANSFORMS_PER_VARIANT})."
                )
        return results

    def _resolve_breakpoint(
        self, value: str, raw: str, *, order: int, max_mode: bool
    ) -> list[VariantTransform] | None:
        if value.startswith("(") and value.endswith(")"):
            return None
        if value.startswith("["):
            if not _is_matching_brackets(value):
                return None
            decoded = decode_arbitrary_value(value[1:-1])
            if decoded is None or not decoded.strip() or decoded.strip().startswith("--"):
                return None
            bp_val = decoded.strip()
        else:
            found = self._theme.lookup("breakpoint", value)
            if found is None:
                return None
            bp_val = found
        op = "<" if max_mode else ">="
        return [
            VariantTransform(
                wrappers=(f"@media (width {op} {bp_val})",),
                sort_key=_width_sort_key(order, bp_val, raw, descending=max_mode),
            )
        ]

    def _resolve_container(
        self,
        value: str,
        modifier: str | None,
        raw: str,
        *,
        order: int,
        max_mode: bool,
    ) -> list[VariantTransform] | None:
        if not value or (value.startswith("(") and value.endswith(")")):
            return None
        if value.startswith("["):
            if not _is_matching_brackets(value):
                return None
            decoded = decode_arbitrary_value(value[1:-1])
            if decoded is None or not decoded.strip() or decoded.strip().startswith("--"):
                return None
            size_val = decoded.strip()
        else:
            found = self._theme.lookup("container", value)
            if found is None:
                return None
            size_val = found
        op = "<" if max_mode else ">="
        name_part = f"{modifier} " if modifier is not None else ""
        return [
            VariantTransform(
                wrappers=(f"@container {name_part}(width {op} {size_val})",),
                sort_key=_width_sort_key(order, size_val, raw, descending=max_mode),
            )
        ]

    def _resolve_aria(self, value: str, raw: str) -> list[VariantTransform] | None:
        if value.startswith("["):
            if not _is_matching_brackets(value):
                return None
            decoded = _decode_attr_arbitrary(value[1:-1])
            if decoded is None or not decoded.strip():
                return None
            expr = decoded.strip()
            match = _ATTR_OP_RE.match(expr)
            if match is not None:
                attr, op, rhs = match.group(1), match.group(2), match.group(3).strip()
                if not rhs:
                    return None
                quoted = _quote_attr_value(rhs)
                if quoted is None:
                    return None
                return [
                    VariantTransform(
                        selector_template=f"&[aria-{attr}{op}{quoted}]",
                        sort_key=(52, 0.0, 0, raw),
                    )
                ]
            if not _ATTR_NAME_RE.match(expr):
                return None
            return [
                VariantTransform(
                    selector_template=f"&[aria-{expr}]",
                    sort_key=(52, 0.0, 0, raw),
                )
            ]
        if value in _ARIA_BOOL_ATTRS or is_valid_css_ident(value):
            return [
                VariantTransform(
                    selector_template=f'&[aria-{value}="true"]',
                    sort_key=(52, 0.0, 0, raw),
                )
            ]
        return None

    def _resolve_data(self, value: str, raw: str) -> list[VariantTransform] | None:
        if value.startswith("["):
            if not _is_matching_brackets(value):
                return None
            decoded = _decode_attr_arbitrary(value[1:-1])
            if decoded is None or not decoded.strip():
                return None
            expr = decoded.strip()
            match = _ATTR_OP_RE.match(expr)
            if match is not None:
                attr, op, rhs = match.group(1), match.group(2), match.group(3).strip()
                if not rhs:
                    return None
                quoted = _quote_attr_value(rhs)
                if quoted is None:
                    return None
                return [
                    VariantTransform(
                        selector_template=f"&[data-{attr}{op}{quoted}]",
                        sort_key=(53, 0.0, 0, raw),
                    )
                ]
            if not _ATTR_NAME_RE.match(expr):
                return None
            return [
                VariantTransform(
                    selector_template=f"&[data-{expr}]",
                    sort_key=(53, 0.0, 0, raw),
                )
            ]
        if is_valid_css_ident(value):
            return [
                VariantTransform(
                    selector_template=f"&[data-{value}]",
                    sort_key=(53, 0.0, 0, raw),
                )
            ]
        return None

    def _resolve_nth(self, name: str, value: str, raw: str) -> list[VariantTransform] | None:
        pseudo_map = {
            "nth": ("nth-child", 54),
            "nth-last": ("nth-last-child", 55),
            "nth-of-type": ("nth-of-type", 56),
            "nth-last-of-type": ("nth-last-of-type", 57),
        }
        pseudo, order = pseudo_map[name]
        if value.startswith("["):
            if not _is_matching_brackets(value):
                return None
            decoded = decode_arbitrary_value(value[1:-1])
            if decoded is None or not decoded.strip():
                return None
            expr = decoded.strip()
        else:
            if not _NTH_VALUE_RE.match(value):
                return None
            expr = value
        return [
            VariantTransform(
                selector_template=f"&:{pseudo}({expr})",
                sort_key=(order, 0.0, 0, raw),
            )
        ]

    def _resolve_supports(self, value: str, raw: str) -> list[VariantTransform] | None:
        if value.startswith("("):
            return None
        if value.startswith("["):
            if not _is_matching_brackets(value):
                return None
            raw_expr = value[1:-1]
            masked_ops: list[tuple[int, str]] = []
            scan_expr = raw_expr
            if "<" in raw_expr or ">" in raw_expr:
                masked_pair = _mask_supports_selector_ops(raw_expr, underscores_as_spaces=True)
                if masked_pair is None:
                    return None
                scan_expr, masked_ops = masked_pair
            decoded = decode_arbitrary_value(scan_expr)
            if decoded is None or not decoded.strip():
                return None
            if masked_ops:
                decoded_chars = list(decoded)
                for pos, op_ch in masked_ops:
                    if 0 <= pos < len(decoded_chars):
                        decoded_chars[pos] = op_ch
                decoded = "".join(decoded_chars)
            expr = decoded.strip()
            low_expr = expr.lower()
            if expr.startswith(("(", "not ")) or low_expr.startswith(
                ("selector(", "font-tech(", "font-format(")
            ):
                query = f"@supports {expr}"
            elif ":" in expr:
                query = f"@supports ({expr})"
            elif is_valid_css_ident(expr):
                query = f"@supports ({expr}: var(--tw))"
            else:
                return None
            return [VariantTransform(wrappers=(query,), sort_key=(58, 0.0, 0, raw))]
        if is_valid_css_ident(value):
            return [
                VariantTransform(
                    wrappers=(f"@supports ({value}: var(--tw))",),
                    sort_key=(58, 0.0, 0, raw),
                )
            ]
        return None

    def _resolve_inner_for_compound(
        self,
        inner_raw: str,
        *,
        depth: int,
        custom_stack: tuple[str, ...],
        eval_state: _CustomEvalState | None,
    ) -> tuple[list[VariantTransform], bool] | None:
        if inner_raw.startswith("["):
            if not _is_matching_brackets(inner_raw):
                return None
            decoded = decode_arbitrary_value(inner_raw[1:-1], allow_child_combinator=True)
            if decoded is None or not decoded.strip():
                return None
            sel = decoded.strip()
            if sel.startswith("@"):
                return None
            return ([VariantTransform(selector_template=sel)], True)
        resolved = self.resolve(
            inner_raw,
            _depth=depth + 1,
            _custom_stack=custom_stack,
            _eval_state=eval_state,
        )
        if resolved is None:
            return None
        return (resolved, False)

    def _resolve_compound(
        self,
        kind: str,
        value: str,
        modifier: str | None,
        raw: str,
        *,
        _depth: int,
        _custom_stack: tuple[str, ...],
        _eval_state: _CustomEvalState | None = None,
    ) -> list[VariantTransform] | None:
        if kind in ("has", "not", "in") and modifier is not None:
            return None
        if kind == "not" and (value.startswith("not-") or value in ("*", "**")):
            return None
        if (
            kind in ("group", "peer")
            and value.startswith("not-")
            and value[4:].startswith(("group-", "peer-", "in-", "supports-"))
        ):
            return None
        resolved_pair = self._resolve_inner_for_compound(
            value, depth=_depth, custom_stack=_custom_stack, eval_state=_eval_state
        )
        if resolved_pair is None:
            return None
        inner_list, is_arbitrary = resolved_pair
        out: list[VariantTransform] = []

        if kind in ("group", "peer"):
            order = 4 if kind == "group" else 5
            marker = f".{kind}\\/{_escape_marker_name(modifier)}" if modifier else f".{kind}"
            combinator = " " if kind == "group" else " ~ "
            for idx, inner in enumerate(inner_list):
                if not is_arbitrary and value.startswith("not-") and inner.wrappers:
                    return None
                if not _is_negatable_selector(inner.selector_template):
                    return None
                if is_arbitrary:
                    raw_sel = inner.selector_template
                    if _has_leading_combinator(raw_sel):
                        return None
                    raw_parts = _split_top_level_commas_strict(raw_sel)
                    if not raw_parts or any(_has_trailing_combinator(p) for p in raw_parts):
                        return None
                    cond, replaced = _replace_amp_counted(raw_sel, f":where({marker})")
                    if replaced > 0:
                        if len(raw_parts) > 1:
                            cond = f":is({cond})"
                        sel_tmpl = f":is({cond}{combinator}&)"
                    else:
                        sel_tmpl = f":is(:where({marker}):is({raw_sel}){combinator}&)"
                else:
                    cond_parts = _split_top_level_commas_strict(inner.selector_template)
                    if not cond_parts or any(_has_trailing_combinator(p) for p in cond_parts):
                        return None
                    cond, replaced = _replace_amp_counted(
                        inner.selector_template, f":where({marker})"
                    )
                    if replaced == 0:
                        cond = f":where({marker}):is({inner.selector_template})"
                    elif len(cond_parts) > 1:
                        cond = f":is({cond})"
                    sel_tmpl = f":is({cond}{combinator}&)"
                out.append(
                    VariantTransform(
                        selector_template=sel_tmpl,
                        wrappers=inner.wrappers,
                        sort_key=(order, 0.0, idx, raw),
                    )
                )
            return out

        if kind == "in":
            for idx, inner in enumerate(inner_list):
                if not _is_negatable_selector(inner.selector_template):
                    return None
                if is_arbitrary:
                    raw_sel = inner.selector_template
                    in_parts = _split_top_level_commas_strict(raw_sel)
                    if not in_parts or any(_has_trailing_combinator(p) for p in in_parts):
                        return None
                    if raw_sel.startswith((">", "+", "~")):
                        if len(in_parts) > 1:
                            return None
                        tail = raw_sel[1:].strip()
                        if not tail or tail == "&":
                            return None
                        arg = f" {raw_sel[0]} {raw_sel[1:].lstrip()}"
                        if _has_invalid_star_amp(arg):
                            return None
                        cond = _safe_replace_amp(arg, ":where(*)")
                    elif _has_leading_combinator(raw_sel):
                        return None
                    elif _has_unquoted_amp(raw_sel):
                        in_branch_args: list[str] = []
                        for part in in_parts:
                            rewritten = _rewrite_has_in_branch(part, ":where(*)")
                            if not rewritten:
                                return None
                            in_branch_args.append(rewritten)
                        cond = ",".join(in_branch_args)
                    else:
                        cond = f":is({raw_sel})"
                    sel_tmpl = f":where({cond}) &"
                else:
                    suffix = _rewrite_has_in_branch(inner.selector_template, "*")
                    if not suffix:
                        return None
                    sel_tmpl = f":where({suffix}) &"
                out.append(
                    VariantTransform(
                        selector_template=sel_tmpl,
                        wrappers=inner.wrappers,
                        sort_key=(50, 0.0, idx, raw),
                    )
                )
            return out

        if kind == "has":
            for idx, inner in enumerate(inner_list):
                if not _is_negatable_selector(inner.selector_template):
                    return None
                if is_arbitrary:
                    raw_sel = inner.selector_template
                    has_parts = _split_top_level_commas_strict(raw_sel)
                    if not has_parts or any(_has_trailing_combinator(p) for p in has_parts):
                        return None
                    if raw_sel.startswith((">", "+", "~")):
                        if len(has_parts) > 1:
                            return None
                        arg = f" {raw_sel[0]} {raw_sel[1:].lstrip()}"
                        if _has_invalid_star_amp(arg):
                            return None
                        arg = _safe_replace_amp(arg, "*")
                    elif _has_leading_combinator(raw_sel):
                        return None
                    elif _has_unquoted_amp(raw_sel):
                        branch_args: list[str] = []
                        for part in has_parts:
                            rewritten = _rewrite_has_in_branch(part, "*")
                            if not rewritten:
                                return None
                            branch_args.append(rewritten)
                        arg = ",".join(branch_args)
                    else:
                        arg = f":is({raw_sel})"
                else:
                    has_arg = _rewrite_has_in_branch(inner.selector_template, "*")
                    if not has_arg:
                        return None
                    arg = has_arg
                out.append(
                    VariantTransform(
                        selector_template=f"&:has({arg})",
                        wrappers=inner.wrappers,
                        sort_key=(51, 0.0, idx, raw),
                    )
                )
            return out

        # kind == "not"
        for idx, inner in enumerate(inner_list):
            if is_arbitrary:
                raw_sel = inner.selector_template
                if not _is_negatable_selector(raw_sel):
                    return None
                not_parts = _split_top_level_commas_strict(raw_sel)
                if not not_parts or any(_has_trailing_combinator(p) for p in not_parts):
                    return None
                if any(part.lstrip().startswith((">", "+", "~")) for part in not_parts):
                    return None
                if _has_unquoted_amp(raw_sel):
                    branch_args = []
                    for part in not_parts:
                        branch = part.strip()
                        if not branch or branch == "&":
                            return None
                        if branch.startswith("&"):
                            branch_arg = _strip_self_amp(branch)
                            if (
                                not branch_arg
                                or branch_arg[0].isspace()
                                or branch_arg[0] in (">", "+", "~")
                                or _has_unquoted_amp(branch_arg)
                            ):
                                return None
                            branch_args.append(branch_arg)
                        elif _has_unquoted_amp(branch):
                            return None
                        else:
                            branch_args.append(branch)
                    arg = ",".join(branch_args)
                else:
                    arg = f":is({raw_sel})"
                out.append(
                    VariantTransform(
                        selector_template=f"&:not({arg})",
                        sort_key=(3, 0.0, idx, raw),
                    )
                )
                continue
            if inner.selector_template != "&":
                if not _is_negatable_selector(inner.selector_template) or _has_trailing_combinator(
                    inner.selector_template
                ):
                    return None
                if inner.selector_template.startswith("&"):
                    arg = _safe_replace_amp(inner.selector_template[1:], "*")
                else:
                    arg = _safe_replace_amp(inner.selector_template, "*")
                out.append(
                    VariantTransform(
                        selector_template=f"&:not({arg})",
                        sort_key=(3, 0.0, idx * 2, raw),
                    )
                )
            if inner.wrappers:
                if len(inner.wrappers) != 1:
                    return None
                neg = _negate_wrapper(inner.wrappers[0])
                if neg is None:
                    return None
                out.append(
                    VariantTransform(
                        selector_template="&",
                        wrappers=(neg,),
                        sort_key=(3, 0.0, idx * 2 + 1, raw),
                    )
                )
        return out if out else None


def _compose_transforms(
    outer_list: list[VariantTransform],
    inner_list: list[VariantTransform],
) -> list[VariantTransform]:
    out: list[VariantTransform] = []
    for outer in outer_list:
        for inner in inner_list:
            out.append(
                VariantTransform(
                    selector_template=_safe_replace_amp(
                        inner.selector_template, outer.selector_template
                    ),
                    wrappers=(*outer.wrappers, *inner.wrappers),
                    prepend_declarations=(*outer.prepend_declarations, *inner.prepend_declarations),
                    sort_key=outer.sort_key,
                    nest_inner=outer.nest_inner or inner.nest_inner,
                )
            )
            if len(out) > _MAX_TRANSFORMS_PER_VARIANT:
                raise CompileError(
                    f"Variant composition exceeded limit ({_MAX_TRANSFORMS_PER_VARIANT})."
                )
    return out


__all__ = [
    "BUILTIN_VARIANTS",
    "BUILTIN_VARIANT_MAP",
    "ORDER_SENSITIVE_MODIFIERS",
    "ParsedVariant",
    "VariantDef",
    "VariantKind",
    "VariantRegistry",
    "VariantSortKey",
    "VariantTransform",
    "parse_variant_token",
    "validate_arbitrary_variant",
]
