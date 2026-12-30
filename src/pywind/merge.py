"""Modifier-aware Tailwind CSS class conflict merging (tailwind-merge@3.7.3 parity)."""

from __future__ import annotations

import functools
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypeAlias

_ValidatorFn: TypeAlias = Callable[[str], bool]
_ConflictKey: TypeAlias = tuple[tuple[str, ...], bool, str]
_CacheInfoTuple: TypeAlias = tuple[int, int, int | None, int]


@dataclass(frozen=True, slots=True)
class _ThemeRef:
    """Reference to a named scale in the default tailwind-merge theme."""

    key: str


_ClassGroupItem: TypeAlias = (
    str | _ValidatorFn | _ThemeRef | Mapping[str, Sequence["_ClassGroupItem"]]
)


@dataclass(slots=True)
class _ClassPart:
    """Node in the hyphen-segmented utility classification trie."""

    next_part: dict[str, _ClassPart] = field(default_factory=dict)
    validators: list[tuple[_ValidatorFn, str]] = field(default_factory=list)
    class_group_id: str | None = None


@dataclass(frozen=True, slots=True)
class _ParsedClassName:
    """Intermediate result of parsing a single class token."""

    modifiers: tuple[str, ...]
    has_important_modifier: bool
    base_class_name: str
    postfix_modifier_position: int | None
    is_external: bool = False


@dataclass(frozen=True, slots=True)
class ClassInfo:
    """Parsed tailwind-merge classification for a single class token."""

    raw: str
    base: str
    modifiers: tuple[str, ...]
    modifier_id: str
    important: bool
    class_group_id: str | None
    has_postfix_modifier: bool


@dataclass(frozen=True, slots=True)
class ClassConflict:
    """A same-element conflict where a later class overrides an earlier class."""

    overridden: str
    overriding: str
    modifier_id: str
    overridden_group: str
    overriding_group: str


# ---------------------------------------------------------------------------
# Constants & precompiled O(n) ASCII regexes
# ---------------------------------------------------------------------------

_DEFAULT_CACHE_SIZE = 500
_MAX_CACHE_ENTRY_LEN = 4096

_ORDER_SENSITIVE_MODIFIERS: frozenset[str] = frozenset(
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

_DEFAULT_POSTFIX_LOOKUP_CLASS_GROUPS: frozenset[str] = frozenset({"container-type"})

_DEFAULT_CONFLICTING_CLASS_GROUP_MODIFIERS: dict[str, tuple[str, ...]] = {
    "font-size": ("leading",),
}

_JS_WS_RE = re.compile(
    r"[\t\n\v\f\r \u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+"
)
_JS_LINE_TERM_RE = re.compile(r"[\n\r\u2028\u2029]")
_LABEL_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9_-]*\Z")
_FRACTION_RE = re.compile(r"\A[0-9]+(?:\.[0-9]+)?/[0-9]+(?:\.[0-9]+)?\Z")
_TSHIRT_UNIT_RE = re.compile(r"\A(?:[0-9]+(?:\.[0-9]+)?)?(?:xs|sm|md|lg|xl)\Z")
_LENGTH_UNIT_RE = re.compile(
    r"[0-9](?:%|px|r?em|[sdl]?v(?:[hwib]|min|max)|pt|pc|in|cm|mm|Q|cap|ch|ex|r?lh"
    r"|cq(?:w|h|i|b|min|max))"
)
_FONT_RELATIVE_LENGTH_RE = re.compile(
    r"\A[+-]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]+)?)(?:[eE][+-]?[0-9]+)?(?:r?ic|r(?:cap|ch|ex))\Z"
)
_LENGTH_FN_RE = re.compile(r"\b(?:calc|min|max|clamp)\(", re.ASCII)
_COLOR_FUNCTION_RE = re.compile(
    r"\A(?:rgba?|hsla?|hwb|(?:ok)?(?:lab|lch)|color-mix|color|light-dark"
    r"|contrast-color|device-cmyk|--alpha)\(.+\)\Z",
    re.IGNORECASE | re.ASCII,
)
_MASK_POSITION_RE = re.compile(
    r"\A(?:_*[+-]?(?:[0-9]|\.[0-9])|[A-Za-z0-9_-]+\(|_*(?:inherit|initial|revert(?:-layer)?|unset)_*\Z)",
    re.IGNORECASE | re.ASCII,
)
_SHADOW_RE = re.compile(
    r"\A(?:inset_)?-?(?:(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)[a-z]+|0)"
    r"_-?(?:(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)[a-z]+|0)"
)
_IMAGE_RE = re.compile(
    r"\A(?:url|image|image-set|cross-fade|element"
    r"|(?:repeating-)?(?:linear|radial|conic)-gradient)\(.+\)\Z"
)
_NUMBER_RE = re.compile(r"\A(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)\Z")
_INTEGER_RE = re.compile(r"\A[0-9]+\Z")

_TSHIRT_SUFFIXES: tuple[str, ...] = ("xs", "sm", "md", "lg", "xl")
_NAMED_CONTAINER_QUERY_RE = re.compile(r"\A@container(?:-(?:size|normal))?/.+\Z", re.DOTALL)
_SPACING_FN_PREFIX = "--spacing("
_ARBITRARY_PROPERTY_PREFIX = "arbitrary.."

# ---------------------------------------------------------------------------
# Validators & label matchers
# ---------------------------------------------------------------------------


def _parse_bracketed(value: str, opener: str, closer: str) -> tuple[str | None, str] | None:
    if len(value) < 3 or not value.startswith(opener) or not value.endswith(closer):
        return None
    inner = value[1:-1]
    if _JS_LINE_TERM_RE.search(inner) is not None:
        return None
    colon = inner.find(":")
    if 0 < colon < len(inner) - 1:
        label = inner[:colon]
        if _LABEL_RE.match(label) is not None:
            return label, inner[colon + 1 :]
    return None, inner


def _is_any(value: str) -> bool:
    return bool(value)


def _is_never(_value: str) -> bool:
    return False


def _is_arbitrary_value(value: str) -> bool:
    return _parse_bracketed(value, "[", "]") is not None


def _is_arbitrary_variable(value: str) -> bool:
    return _parse_bracketed(value, "(", ")") is not None


def _is_any_non_arbitrary(value: str) -> bool:
    return bool(value) and not _is_arbitrary_value(value) and not _is_arbitrary_variable(value)


def _is_number(value: str) -> bool:
    return bool(value) and _NUMBER_RE.match(value) is not None


def _is_integer(value: str) -> bool:
    return bool(value) and _INTEGER_RE.match(value) is not None


def _is_percent(value: str) -> bool:
    return len(value) > 1 and value.endswith("%") and _is_number(value[:-1])


def _is_fraction(value: str) -> bool:
    return "/" in value and _FRACTION_RE.match(value) is not None


def _is_tshirt_size(value: str) -> bool:
    return value.endswith(_TSHIRT_SUFFIXES) and _TSHIRT_UNIT_RE.match(value) is not None


def _is_color_function(value: str) -> bool:
    return value.endswith(")") and "(" in value and _COLOR_FUNCTION_RE.match(value) is not None


def _matches_length(value: str) -> bool:
    if value == "0":
        return True
    if value.startswith(_SPACING_FN_PREFIX):
        term = _JS_LINE_TERM_RE.search(value)
        limit = len(value) if term is None else term.start()
        if value.find(")", len(_SPACING_FN_PREFIX) + 1, limit) != -1:
            return True
    if _LENGTH_UNIT_RE.search(value) is not None:
        return True
    if _FONT_RELATIVE_LENGTH_RE.match(value) is not None:
        return True
    lines = (
        _JS_LINE_TERM_RE.split(value) if _JS_LINE_TERM_RE.search(value) is not None else (value,)
    )
    for line in lines:
        match = _LENGTH_FN_RE.search(line)
        if match is not None and line.rfind(")") > match.end():
            return True
    return False


def _is_length_only(value: str) -> bool:
    return _matches_length(value) and not _is_color_function(value)


def _is_shadow(value: str) -> bool:
    return _SHADOW_RE.match(value) is not None


def _is_image(value: str) -> bool:
    return value.endswith(")") and "(" in value and _IMAGE_RE.match(value) is not None


def _is_named_container_query(value: str) -> bool:
    return _NAMED_CONTAINER_QUERY_RE.match(value) is not None


def _is_label_mask_position(label: str) -> bool:
    return label != "color"


def _is_mask_position(value: str) -> bool:
    return _MASK_POSITION_RE.match(value) is not None and not _is_color_function(value)


def _make_arbitrary_value_validator(
    labels: frozenset[str] | Callable[[str], bool],
    value_validator: _ValidatorFn,
) -> _ValidatorFn:
    if callable(labels):
        label_check: Callable[[str], bool] = labels
    else:
        allowed = labels

        def label_check(label: str) -> bool:
            return label in allowed

    def _validate(value: str) -> bool:
        parsed = _parse_bracketed(value, "[", "]")
        if parsed is None:
            return False
        label, inner = parsed
        if label is not None:
            return label_check(label)
        return value_validator(inner)

    return _validate


def _make_arbitrary_variable_validator(
    labels: frozenset[str] | Callable[[str], bool],
    *,
    match_no_label: bool = False,
) -> _ValidatorFn:
    if callable(labels):
        label_check: Callable[[str], bool] = labels
    else:
        allowed = labels

        def label_check(label: str) -> bool:
            return label in allowed

    def _validate(value: str) -> bool:
        parsed = _parse_bracketed(value, "(", ")")
        if parsed is None:
            return False
        label, _inner = parsed
        if label is not None:
            return label_check(label)
        return match_no_label

    return _validate


_is_arbitrary_length = _make_arbitrary_value_validator(frozenset({"length"}), _is_length_only)
_is_arbitrary_variable_length = _make_arbitrary_variable_validator(frozenset({"length"}))

_is_arbitrary_position = _make_arbitrary_value_validator(
    frozenset({"position", "percentage"}), _is_never
)
_is_arbitrary_variable_position = _make_arbitrary_variable_validator(
    frozenset({"position", "percentage"})
)

_is_arbitrary_mask_position = _make_arbitrary_value_validator(
    _is_label_mask_position, _is_mask_position
)
_is_arbitrary_variable_mask_position = _make_arbitrary_variable_validator(
    _is_label_mask_position, match_no_label=True
)

_is_arbitrary_size = _make_arbitrary_value_validator(
    frozenset({"length", "size", "bg-size"}), _is_never
)
_is_arbitrary_variable_size = _make_arbitrary_variable_validator(
    frozenset({"length", "size", "bg-size"})
)

_is_arbitrary_image = _make_arbitrary_value_validator(frozenset({"image", "url"}), _is_image)
_is_arbitrary_variable_image = _make_arbitrary_variable_validator(frozenset({"image", "url"}))

_is_arbitrary_shadow = _make_arbitrary_value_validator(frozenset({"shadow"}), _is_shadow)
_is_arbitrary_variable_shadow = _make_arbitrary_variable_validator(
    frozenset({"shadow"}), match_no_label=True
)

_is_arbitrary_weight = _make_arbitrary_value_validator(frozenset({"number", "weight"}), _is_any)
_is_arbitrary_variable_weight = _make_arbitrary_variable_validator(
    frozenset({"number", "weight"}), match_no_label=True
)

_is_arbitrary_family_name = _make_arbitrary_value_validator(frozenset({"family-name"}), _is_never)
_is_arbitrary_variable_family_name = _make_arbitrary_variable_validator(frozenset({"family-name"}))

_is_arbitrary_number = _make_arbitrary_value_validator(frozenset({"number"}), _is_number)


def _t(key: str) -> _ThemeRef:
    return _ThemeRef(key)


# ---------------------------------------------------------------------------
# Authoritative tailwind-merge@3.7.3 theme (19 keys)
# ---------------------------------------------------------------------------

_DEFAULT_THEME: dict[str, tuple[_ClassGroupItem, ...]] = {
    "animate": ("spin", "ping", "pulse", "bounce"),
    "aspect": ("video",),
    "blur": (_is_tshirt_size,),
    "breakpoint": (_is_tshirt_size,),
    "color": (_is_any,),
    "container": (_is_tshirt_size,),
    "drop-shadow": (_is_tshirt_size,),
    "ease": ("in", "out", "in-out"),
    "font": (_is_any_non_arbitrary,),
    "font-weight": (
        "thin",
        "extralight",
        "light",
        "normal",
        "medium",
        "semibold",
        "bold",
        "extrabold",
        "black",
    ),
    "inset-shadow": (_is_tshirt_size,),
    "leading": ("none", "tight", "snug", "normal", "relaxed", "loose"),
    "perspective": ("dramatic", "near", "normal", "midrange", "distant", "none"),
    "radius": (_is_tshirt_size,),
    "shadow": (_is_tshirt_size,),
    "spacing": ("px", _is_number),
    "text": (_is_tshirt_size,),
    "text-shadow": (_is_tshirt_size,),
    "tracking": ("tighter", "tight", "normal", "wide", "wider", "widest"),
}

# ---------------------------------------------------------------------------
# Reusable pattern tuples for the 388 classGroups
# ---------------------------------------------------------------------------

_OVERFLOW: tuple[_ClassGroupItem, ...] = ("auto", "hidden", "clip", "visible", "scroll")
_OVERSCROLL: tuple[_ClassGroupItem, ...] = ("auto", "contain", "none")
_POSITIONS: tuple[_ClassGroupItem, ...] = (
    "center",
    "top",
    "bottom",
    "left",
    "right",
    "top-left",
    "left-top",
    "top-right",
    "right-top",
    "bottom-right",
    "right-bottom",
    "bottom-left",
    "left-bottom",
)
_POS_ARB: tuple[_ClassGroupItem, ...] = (*_POSITIONS, _is_arbitrary_variable, _is_arbitrary_value)
_INSET_SCALE: tuple[_ClassGroupItem, ...] = (
    _is_fraction,
    "full",
    "auto",
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_GRID_POS: tuple[_ClassGroupItem, ...] = (
    _is_integer,
    "auto",
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_GRID_LINE: tuple[_ClassGroupItem, ...] = (
    "auto",
    {"span": ("full", _is_integer, _is_arbitrary_variable, _is_arbitrary_value)},
    _is_integer,
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_AUTO_TRACK: tuple[_ClassGroupItem, ...] = (
    "auto",
    "min",
    "max",
    "fr",
    _is_number,
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_SPACING_ARB: tuple[_ClassGroupItem, ...] = (
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_MARGIN_ARB: tuple[_ClassGroupItem, ...] = (
    "auto",
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_COLOR_ARB: tuple[_ClassGroupItem, ...] = (
    _t("color"),
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_RADIUS_ARB: tuple[_ClassGroupItem, ...] = (
    "",
    "none",
    "full",
    _t("radius"),
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_BORDER_W_ARB: tuple[_ClassGroupItem, ...] = (
    "",
    _is_number,
    _is_arbitrary_variable_length,
    _is_arbitrary_length,
)
_MASK_POS_ARB: tuple[_ClassGroupItem, ...] = (
    _is_number,
    _is_percent,
    _is_arbitrary_variable_mask_position,
    _is_arbitrary_mask_position,
)
_TRANSLATE_ARB: tuple[_ClassGroupItem, ...] = (
    _is_fraction,
    "full",
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_NUM_ARB: tuple[_ClassGroupItem, ...] = (_is_number, _is_arbitrary_variable, _is_arbitrary_value)
_OPT_NUM_ARB: tuple[_ClassGroupItem, ...] = (
    "",
    _is_number,
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_ROTATE_SCALE_ARB: tuple[_ClassGroupItem, ...] = (
    "none",
    _is_number,
    _is_arbitrary_variable,
    _is_arbitrary_value,
)
_GRAD_POS_ARB: tuple[_ClassGroupItem, ...] = (
    _is_percent,
    _is_arbitrary_variable_length,
    _is_arbitrary_length,
)
_BOX_SIZING_ITEMS: tuple[_ClassGroupItem, ...] = (
    "border",
    "padding",
    "content",
    "fill",
    "stroke",
    "view",
)
_ALIGN_COMMON: tuple[_ClassGroupItem, ...] = (
    "start",
    "end",
    "center",
    "between",
    "around",
    "evenly",
    "stretch",
    "baseline",
    "center-safe",
    "end-safe",
)
_ITEMS_COMMON: tuple[_ClassGroupItem, ...] = (
    "start",
    "end",
    "center",
    "stretch",
    "center-safe",
    "end-safe",
)
_SELF_COMMON: tuple[_ClassGroupItem, ...] = (
    "auto",
    "start",
    "end",
    "center",
    "stretch",
    "center-safe",
    "end-safe",
)
_ARB_PAIR: tuple[_ClassGroupItem, ...] = (_is_arbitrary_variable, _is_arbitrary_value)
_SIZE_TAIL: tuple[_ClassGroupItem, ...] = (
    "full",
    "dvw",
    "dvh",
    "lvw",
    "lvh",
    "svw",
    "svh",
    "min",
    "max",
    "fit",
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_INLINE_SIZE_TAIL: tuple[_ClassGroupItem, ...] = (
    _t("container"),
    _is_fraction,
    "screen",
    "full",
    "dvw",
    "lvw",
    "svw",
    "min",
    "max",
    "fit",
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_BLOCK_SIZE_TAIL: tuple[_ClassGroupItem, ...] = (
    _is_fraction,
    "screen",
    "full",
    "lh",
    "dvh",
    "lvh",
    "svh",
    "min",
    "max",
    "fit",
    _is_arbitrary_variable,
    _is_arbitrary_value,
    _t("spacing"),
)
_BLEND_MODES: tuple[_ClassGroupItem, ...] = (
    "normal",
    "multiply",
    "screen",
    "overlay",
    "darken",
    "lighten",
    "color-dodge",
    "color-burn",
    "hard-light",
    "soft-light",
    "difference",
    "exclusion",
    "hue",
    "saturation",
    "color",
    "luminosity",
)

# ---------------------------------------------------------------------------
# All 388 classGroups in exact tailwind-merge@3.7.3 insertion order
# ---------------------------------------------------------------------------

_DEFAULT_CLASS_GROUPS: dict[str, tuple[_ClassGroupItem, ...]] = {
    "aspect": (
        {
            "aspect": (
                "auto",
                "square",
                _is_fraction,
                _is_arbitrary_value,
                _is_arbitrary_variable,
                _t("aspect"),
            )
        },
    ),
    "container": ("container",),
    "container-type": ({"@container": ("", "normal", "size", *_ARB_PAIR)},),
    "container-named": (_is_named_container_query,),
    "columns": (
        {
            "columns": (
                _is_number,
                "auto",
                _is_arbitrary_value,
                _is_arbitrary_variable,
                _t("container"),
            )
        },
    ),
    "break-after": (
        {"break-after": ("auto", "avoid", "all", "avoid-page", "page", "left", "right", "column")},
    ),
    "break-before": (
        {"break-before": ("auto", "avoid", "all", "avoid-page", "page", "left", "right", "column")},
    ),
    "break-inside": ({"break-inside": ("auto", "avoid", "avoid-page", "avoid-column")},),
    "box-decoration": ({"box-decoration": ("slice", "clone")},),
    "box": ({"box": ("border", "content")},),
    "display": (
        "block",
        "inline-block",
        "inline",
        "flex",
        "inline-flex",
        "table",
        "inline-table",
        "table-caption",
        "table-cell",
        "table-column",
        "table-column-group",
        "table-footer-group",
        "table-header-group",
        "table-row-group",
        "table-row",
        "flow-root",
        "grid",
        "inline-grid",
        "contents",
        "list-item",
        "hidden",
    ),
    "sr": ("sr-only",),
    "not-sr": ("not-sr-only",),
    "float": ({"float": ("right", "left", "none", "start", "end")},),
    "clear": ({"clear": ("left", "right", "both", "none", "start", "end")},),
    "isolation": ("isolate", "isolation-auto"),
    "contain": ({"contain": ("none", "content", "strict", *_ARB_PAIR)},),
    "contain-size": ({"contain": ("size", "inline-size")},),
    "contain-layout": ("contain-layout",),
    "contain-paint": ("contain-paint",),
    "contain-style": ("contain-style",),
    "object-fit": ({"object": ("contain", "cover", "fill", "none", "scale-down")},),
    "object-position": ({"object": _POS_ARB},),
    "overflow": ({"overflow": _OVERFLOW},),
    "overflow-x": ({"overflow-x": _OVERFLOW},),
    "overflow-y": ({"overflow-y": _OVERFLOW},),
    "overscroll": ({"overscroll": _OVERSCROLL},),
    "overscroll-x": ({"overscroll-x": _OVERSCROLL},),
    "overscroll-y": ({"overscroll-y": _OVERSCROLL},),
    "position": ("static", "fixed", "absolute", "relative", "sticky"),
    "inset": ({"inset": _INSET_SCALE},),
    "inset-x": ({"inset-x": _INSET_SCALE},),
    "inset-y": ({"inset-y": _INSET_SCALE},),
    "start": ({"inset-s": _INSET_SCALE, "start": _INSET_SCALE},),
    "end": ({"inset-e": _INSET_SCALE, "end": _INSET_SCALE},),
    "inset-bs": ({"inset-bs": _INSET_SCALE},),
    "inset-be": ({"inset-be": _INSET_SCALE},),
    "top": ({"top": _INSET_SCALE},),
    "right": ({"right": _INSET_SCALE},),
    "bottom": ({"bottom": _INSET_SCALE},),
    "left": ({"left": _INSET_SCALE},),
    "visibility": ("visible", "invisible", "collapse"),
    "z": ({"z": (_is_integer, "auto", *_ARB_PAIR)},),
    "basis": ({"basis": (_is_fraction, "full", "auto", _t("container"), *_SPACING_ARB)},),
    "flex-direction": ({"flex": ("row", "row-reverse", "col", "col-reverse")},),
    "flex-wrap": ({"flex": ("nowrap", "wrap", "wrap-reverse")},),
    "flex": ({"flex": (_is_number, _is_fraction, "auto", "initial", "none", *_ARB_PAIR)},),
    "grow": ({"grow": _OPT_NUM_ARB},),
    "shrink": ({"shrink": _OPT_NUM_ARB},),
    "order": ({"order": (_is_integer, "first", "last", "none", *_ARB_PAIR)},),
    "grid-cols": ({"grid-cols": (_is_integer, "none", "subgrid", *_ARB_PAIR)},),
    "col-start-end": ({"col": _GRID_LINE},),
    "col-start": ({"col-start": _GRID_POS},),
    "col-end": ({"col-end": _GRID_POS},),
    "grid-rows": ({"grid-rows": (_is_integer, "none", "subgrid", *_ARB_PAIR)},),
    "row-start-end": ({"row": _GRID_LINE},),
    "row-start": ({"row-start": _GRID_POS},),
    "row-end": ({"row-end": _GRID_POS},),
    "grid-flow": ({"grid-flow": ("row", "col", "dense", "row-dense", "col-dense")},),
    "auto-cols": ({"auto-cols": _AUTO_TRACK},),
    "auto-rows": ({"auto-rows": _AUTO_TRACK},),
    "gap": ({"gap": _SPACING_ARB},),
    "gap-x": ({"gap-x": _SPACING_ARB},),
    "gap-y": ({"gap-y": _SPACING_ARB},),
    "justify-content": ({"justify": (*_ALIGN_COMMON, "normal")},),
    "justify-items": ({"justify-items": (*_ITEMS_COMMON, "normal")},),
    "justify-self": ({"justify-self": _SELF_COMMON},),
    "align-content": ({"content": ("normal", *_ALIGN_COMMON)},),
    "align-items": ({"items": (*_ITEMS_COMMON, {"baseline": ("", "last")})},),
    "align-self": ({"self": (*_SELF_COMMON, {"baseline": ("", "last")})},),
    "place-content": ({"place-content": _ALIGN_COMMON},),
    "place-items": ({"place-items": (*_ITEMS_COMMON, "baseline")},),
    "place-self": ({"place-self": _SELF_COMMON},),
    "p": ({"p": _SPACING_ARB},),
    "px": ({"px": _SPACING_ARB},),
    "py": ({"py": _SPACING_ARB},),
    "ps": ({"ps": _SPACING_ARB},),
    "pe": ({"pe": _SPACING_ARB},),
    "pbs": ({"pbs": _SPACING_ARB},),
    "pbe": ({"pbe": _SPACING_ARB},),
    "pt": ({"pt": _SPACING_ARB},),
    "pr": ({"pr": _SPACING_ARB},),
    "pb": ({"pb": _SPACING_ARB},),
    "pl": ({"pl": _SPACING_ARB},),
    "m": ({"m": _MARGIN_ARB},),
    "mx": ({"mx": _MARGIN_ARB},),
    "my": ({"my": _MARGIN_ARB},),
    "ms": ({"ms": _MARGIN_ARB},),
    "me": ({"me": _MARGIN_ARB},),
    "mbs": ({"mbs": _MARGIN_ARB},),
    "mbe": ({"mbe": _MARGIN_ARB},),
    "mt": ({"mt": _MARGIN_ARB},),
    "mr": ({"mr": _MARGIN_ARB},),
    "mb": ({"mb": _MARGIN_ARB},),
    "ml": ({"ml": _MARGIN_ARB},),
    "space-x": ({"space-x": _SPACING_ARB},),
    "space-x-reverse": ("space-x-reverse",),
    "space-y": ({"space-y": _SPACING_ARB},),
    "space-y-reverse": ("space-y-reverse",),
    "size": ({"size": (_is_fraction, "auto", *_SIZE_TAIL)},),
    "inline-size": ({"inline": ("auto", *_INLINE_SIZE_TAIL)},),
    "min-inline-size": ({"min-inline": ("auto", *_INLINE_SIZE_TAIL)},),
    "max-inline-size": ({"max-inline": ("none", *_INLINE_SIZE_TAIL)},),
    "block-size": ({"block": ("auto", *_BLOCK_SIZE_TAIL)},),
    "min-block-size": ({"min-block": ("auto", *_BLOCK_SIZE_TAIL)},),
    "max-block-size": ({"max-block": ("none", *_BLOCK_SIZE_TAIL)},),
    "w": ({"w": (_t("container"), "screen", _is_fraction, "auto", *_SIZE_TAIL)},),
    "min-w": ({"min-w": (_t("container"), "screen", "none", _is_fraction, "auto", *_SIZE_TAIL)},),
    "max-w": (
        {
            "max-w": (
                _t("container"),
                "screen",
                "none",
                "prose",
                {"screen": (_t("breakpoint"),)},
                _is_fraction,
                "auto",
                *_SIZE_TAIL,
            )
        },
    ),
    "h": ({"h": ("screen", "lh", _is_fraction, "auto", *_SIZE_TAIL)},),
    "min-h": ({"min-h": ("screen", "lh", "none", _is_fraction, "auto", *_SIZE_TAIL)},),
    "max-h": ({"max-h": ("screen", "lh", "none", _is_fraction, "auto", *_SIZE_TAIL)},),
    "font-size": (
        {"text": ("base", _t("text"), _is_arbitrary_variable_length, _is_arbitrary_length)},
    ),
    "font-smoothing": ("antialiased", "subpixel-antialiased"),
    "font-style": ("italic", "not-italic"),
    "font-weight": (
        {"font": (_t("font-weight"), _is_arbitrary_variable_weight, _is_arbitrary_weight)},
    ),
    "font-stretch": (
        {
            "font-stretch": (
                "ultra-condensed",
                "extra-condensed",
                "condensed",
                "semi-condensed",
                "normal",
                "semi-expanded",
                "expanded",
                "extra-expanded",
                "ultra-expanded",
                _is_percent,
                *_ARB_PAIR,
            )
        },
    ),
    "font-family": (
        {"font": (_is_arbitrary_variable_family_name, _is_arbitrary_family_name, _t("font"))},
    ),
    "font-features": ({"font-features": _ARB_PAIR},),
    "fvn-normal": ("normal-nums",),
    "fvn-ordinal": ("ordinal",),
    "fvn-slashed-zero": ("slashed-zero",),
    "fvn-figure": ("lining-nums", "oldstyle-nums"),
    "fvn-spacing": ("proportional-nums", "tabular-nums"),
    "fvn-fraction": ("diagonal-fractions", "stacked-fractions"),
    "tracking": ({"tracking": (_t("tracking"), *_ARB_PAIR)},),
    "line-clamp": ({"line-clamp": (_is_number, "none", *_ARB_PAIR)},),
    "leading": ({"leading": ("none", _t("leading"), *_SPACING_ARB)},),
    "list-image": ({"list-image": ("none", *_ARB_PAIR)},),
    "list-style-position": ({"list": ("inside", "outside")},),
    "list-style-type": ({"list": ("disc", "decimal", "none", *_ARB_PAIR)},),
    "text-alignment": ({"text": ("left", "center", "right", "justify", "start", "end")},),
    "placeholder-color": ({"placeholder": _COLOR_ARB},),
    "text-color": ({"text": _COLOR_ARB},),
    "text-decoration": ("underline", "overline", "line-through", "no-underline"),
    "text-decoration-style": ({"decoration": ("solid", "dashed", "dotted", "double", "wavy")},),
    "text-decoration-thickness": (
        {
            "decoration": (
                _is_number,
                "from-font",
                "auto",
                _is_arbitrary_variable_length,
                _is_arbitrary_variable_position,
                _is_arbitrary_length,
            )
        },
    ),
    "text-decoration-color": ({"decoration": _COLOR_ARB},),
    "underline-offset": ({"underline-offset": (_is_number, "auto", *_ARB_PAIR)},),
    "text-transform": ("uppercase", "lowercase", "capitalize", "normal-case"),
    "text-overflow": ("text-ellipsis", "text-clip"),
    "truncate": ("truncate",),
    "text-wrap": ({"text": ("wrap", "nowrap", "balance", "pretty")},),
    "indent": ({"indent": _SPACING_ARB},),
    "tab-size": ({"tab": (_is_integer, *_ARB_PAIR)},),
    "vertical-align": (
        {
            "align": (
                "baseline",
                "top",
                "middle",
                "bottom",
                "text-top",
                "text-bottom",
                "sub",
                "super",
                *_ARB_PAIR,
            )
        },
    ),
    "whitespace": (
        {"whitespace": ("normal", "nowrap", "pre", "pre-line", "pre-wrap", "break-spaces")},
    ),
    "break": ({"break": ("normal", "words", "all", "keep")},),
    "wrap": ({"wrap": ("break-word", "anywhere", "normal")},),
    "hyphens": ({"hyphens": ("none", "manual", "auto")},),
    "content": ({"content": ("none", *_ARB_PAIR)},),
    "bg-attachment": ({"bg": ("fixed", "local", "scroll")},),
    "bg-clip": ({"bg-clip": ("border", "padding", "content", "text")},),
    "bg-origin": ({"bg-origin": ("border", "padding", "content")},),
    "bg-position": (
        {
            "bg": (
                *_POSITIONS,
                _is_arbitrary_variable_position,
                _is_arbitrary_position,
                {"position": _ARB_PAIR},
            )
        },
    ),
    "bg-repeat": ({"bg": ("no-repeat", {"repeat": ("", "x", "y", "space", "round")})},),
    "bg-size": (
        {
            "bg": (
                "auto",
                "cover",
                "contain",
                _is_arbitrary_variable_size,
                _is_arbitrary_size,
                {"size": _ARB_PAIR},
            )
        },
    ),
    "bg-image": (
        {
            "bg": (
                "none",
                {
                    "linear": (
                        {"to": ("t", "tr", "r", "br", "b", "bl", "l", "tl")},
                        _is_integer,
                        *_ARB_PAIR,
                    ),
                    "radial": ("", *_ARB_PAIR),
                    "conic": ("", _is_integer, *_ARB_PAIR),
                },
                _is_arbitrary_variable_image,
                _is_arbitrary_image,
            )
        },
    ),
    "bg-color": ({"bg": _COLOR_ARB},),
    "gradient-from-pos": ({"from": _GRAD_POS_ARB},),
    "gradient-via-pos": ({"via": _GRAD_POS_ARB},),
    "gradient-to-pos": ({"to": _GRAD_POS_ARB},),
    "gradient-from": ({"from": _COLOR_ARB},),
    "gradient-via": ({"via": _COLOR_ARB},),
    "gradient-to": ({"to": _COLOR_ARB},),
    "rounded": ({"rounded": _RADIUS_ARB},),
    "rounded-s": ({"rounded-s": _RADIUS_ARB},),
    "rounded-e": ({"rounded-e": _RADIUS_ARB},),
    "rounded-t": ({"rounded-t": _RADIUS_ARB},),
    "rounded-r": ({"rounded-r": _RADIUS_ARB},),
    "rounded-b": ({"rounded-b": _RADIUS_ARB},),
    "rounded-l": ({"rounded-l": _RADIUS_ARB},),
    "rounded-ss": ({"rounded-ss": _RADIUS_ARB},),
    "rounded-se": ({"rounded-se": _RADIUS_ARB},),
    "rounded-ee": ({"rounded-ee": _RADIUS_ARB},),
    "rounded-es": ({"rounded-es": _RADIUS_ARB},),
    "rounded-tl": ({"rounded-tl": _RADIUS_ARB},),
    "rounded-tr": ({"rounded-tr": _RADIUS_ARB},),
    "rounded-br": ({"rounded-br": _RADIUS_ARB},),
    "rounded-bl": ({"rounded-bl": _RADIUS_ARB},),
    "border-w": ({"border": _BORDER_W_ARB},),
    "border-w-x": ({"border-x": _BORDER_W_ARB},),
    "border-w-y": ({"border-y": _BORDER_W_ARB},),
    "border-w-s": ({"border-s": _BORDER_W_ARB},),
    "border-w-e": ({"border-e": _BORDER_W_ARB},),
    "border-w-bs": ({"border-bs": _BORDER_W_ARB},),
    "border-w-be": ({"border-be": _BORDER_W_ARB},),
    "border-w-t": ({"border-t": _BORDER_W_ARB},),
    "border-w-r": ({"border-r": _BORDER_W_ARB},),
    "border-w-b": ({"border-b": _BORDER_W_ARB},),
    "border-w-l": ({"border-l": _BORDER_W_ARB},),
    "divide-x": ({"divide-x": _BORDER_W_ARB},),
    "divide-x-reverse": ("divide-x-reverse",),
    "divide-y": ({"divide-y": _BORDER_W_ARB},),
    "divide-y-reverse": ("divide-y-reverse",),
    "border-style": ({"border": ("solid", "dashed", "dotted", "double", "hidden", "none")},),
    "divide-style": ({"divide": ("solid", "dashed", "dotted", "double", "hidden", "none")},),
    "border-color": ({"border": _COLOR_ARB},),
    "border-color-x": ({"border-x": _COLOR_ARB},),
    "border-color-y": ({"border-y": _COLOR_ARB},),
    "border-color-s": ({"border-s": _COLOR_ARB},),
    "border-color-e": ({"border-e": _COLOR_ARB},),
    "border-color-bs": ({"border-bs": _COLOR_ARB},),
    "border-color-be": ({"border-be": _COLOR_ARB},),
    "border-color-t": ({"border-t": _COLOR_ARB},),
    "border-color-r": ({"border-r": _COLOR_ARB},),
    "border-color-b": ({"border-b": _COLOR_ARB},),
    "border-color-l": ({"border-l": _COLOR_ARB},),
    "divide-color": ({"divide": _COLOR_ARB},),
    "outline-style": ({"outline": ("solid", "dashed", "dotted", "double", "none", "hidden")},),
    "outline-offset": ({"outline-offset": _NUM_ARB},),
    "outline-w": ({"outline": _BORDER_W_ARB},),
    "outline-color": ({"outline": _COLOR_ARB},),
    "shadow": (
        {
            "shadow": (
                "",
                "inner",
                "none",
                _t("shadow"),
                _is_arbitrary_variable_shadow,
                _is_arbitrary_shadow,
            )
        },
    ),
    "shadow-color": ({"shadow": _COLOR_ARB},),
    "inset-shadow": (
        {
            "inset-shadow": (
                "none",
                _t("inset-shadow"),
                _is_arbitrary_variable_shadow,
                _is_arbitrary_shadow,
            )
        },
    ),
    "inset-shadow-color": ({"inset-shadow": _COLOR_ARB},),
    "ring-w": ({"ring": _BORDER_W_ARB},),
    "ring-w-inset": ("ring-inset",),
    "ring-color": ({"ring": _COLOR_ARB},),
    "ring-offset-w": ({"ring-offset": (_is_number, _is_arbitrary_length)},),
    "ring-offset-color": ({"ring-offset": _COLOR_ARB},),
    "inset-ring-w": ({"inset-ring": _BORDER_W_ARB},),
    "inset-ring-color": ({"inset-ring": _COLOR_ARB},),
    "text-shadow": (
        {
            "text-shadow": (
                "none",
                _t("text-shadow"),
                _is_arbitrary_variable_shadow,
                _is_arbitrary_shadow,
            )
        },
    ),
    "text-shadow-color": ({"text-shadow": _COLOR_ARB},),
    "opacity": ({"opacity": _NUM_ARB},),
    "mix-blend": ({"mix-blend": (*_BLEND_MODES, "plus-darker", "plus-lighter")},),
    "bg-blend": ({"bg-blend": _BLEND_MODES},),
    "mask-clip": ({"mask-clip": _BOX_SIZING_ITEMS}, "mask-no-clip"),
    "mask-composite": ({"mask": ("add", "subtract", "intersect", "exclude")},),
    "mask-image-linear-pos": ({"mask-linear": _NUM_ARB},),
    "mask-image-linear-from-pos": ({"mask-linear-from": _MASK_POS_ARB},),
    "mask-image-linear-to-pos": ({"mask-linear-to": _MASK_POS_ARB},),
    "mask-image-linear-from-color": ({"mask-linear-from": _COLOR_ARB},),
    "mask-image-linear-to-color": ({"mask-linear-to": _COLOR_ARB},),
    "mask-image-t-from-pos": ({"mask-t-from": _MASK_POS_ARB},),
    "mask-image-t-to-pos": ({"mask-t-to": _MASK_POS_ARB},),
    "mask-image-t-from-color": ({"mask-t-from": _COLOR_ARB},),
    "mask-image-t-to-color": ({"mask-t-to": _COLOR_ARB},),
    "mask-image-r-from-pos": ({"mask-r-from": _MASK_POS_ARB},),
    "mask-image-r-to-pos": ({"mask-r-to": _MASK_POS_ARB},),
    "mask-image-r-from-color": ({"mask-r-from": _COLOR_ARB},),
    "mask-image-r-to-color": ({"mask-r-to": _COLOR_ARB},),
    "mask-image-b-from-pos": ({"mask-b-from": _MASK_POS_ARB},),
    "mask-image-b-to-pos": ({"mask-b-to": _MASK_POS_ARB},),
    "mask-image-b-from-color": ({"mask-b-from": _COLOR_ARB},),
    "mask-image-b-to-color": ({"mask-b-to": _COLOR_ARB},),
    "mask-image-l-from-pos": ({"mask-l-from": _MASK_POS_ARB},),
    "mask-image-l-to-pos": ({"mask-l-to": _MASK_POS_ARB},),
    "mask-image-l-from-color": ({"mask-l-from": _COLOR_ARB},),
    "mask-image-l-to-color": ({"mask-l-to": _COLOR_ARB},),
    "mask-image-x-from-pos": ({"mask-x-from": _MASK_POS_ARB},),
    "mask-image-x-to-pos": ({"mask-x-to": _MASK_POS_ARB},),
    "mask-image-x-from-color": ({"mask-x-from": _COLOR_ARB},),
    "mask-image-x-to-color": ({"mask-x-to": _COLOR_ARB},),
    "mask-image-y-from-pos": ({"mask-y-from": _MASK_POS_ARB},),
    "mask-image-y-to-pos": ({"mask-y-to": _MASK_POS_ARB},),
    "mask-image-y-from-color": ({"mask-y-from": _COLOR_ARB},),
    "mask-image-y-to-color": ({"mask-y-to": _COLOR_ARB},),
    "mask-image-radial": ({"mask-radial": _ARB_PAIR},),
    "mask-image-radial-from-pos": ({"mask-radial-from": _MASK_POS_ARB},),
    "mask-image-radial-to-pos": ({"mask-radial-to": _MASK_POS_ARB},),
    "mask-image-radial-from-color": ({"mask-radial-from": _COLOR_ARB},),
    "mask-image-radial-to-color": ({"mask-radial-to": _COLOR_ARB},),
    "mask-image-radial-shape": ({"mask": ("circle", "ellipse")},),
    "mask-image-radial-size": (
        {"mask-radial": ({"closest": ("side", "corner"), "farthest": ("side", "corner")},)},
    ),
    "mask-image-radial-pos": ({"mask-radial-at": _POS_ARB},),
    "mask-image-conic-pos": ({"mask-conic": _NUM_ARB},),
    "mask-image-conic-from-pos": ({"mask-conic-from": _MASK_POS_ARB},),
    "mask-image-conic-to-pos": ({"mask-conic-to": _MASK_POS_ARB},),
    "mask-image-conic-from-color": ({"mask-conic-from": _COLOR_ARB},),
    "mask-image-conic-to-color": ({"mask-conic-to": _COLOR_ARB},),
    "mask-mode": ({"mask": ("alpha", "luminance", "match")},),
    "mask-origin": ({"mask-origin": _BOX_SIZING_ITEMS},),
    "mask-position": (
        {
            "mask": (
                *_POSITIONS,
                _is_arbitrary_variable_position,
                _is_arbitrary_position,
                {"position": _ARB_PAIR},
            )
        },
    ),
    "mask-repeat": ({"mask": ("no-repeat", {"repeat": ("", "x", "y", "space", "round")})},),
    "mask-size": (
        {
            "mask": (
                "auto",
                "cover",
                "contain",
                _is_arbitrary_variable_size,
                _is_arbitrary_size,
                {"size": _ARB_PAIR},
            )
        },
    ),
    "mask-type": ({"mask-type": ("alpha", "luminance")},),
    "mask-image": ({"mask": ("none", *_ARB_PAIR)},),
    "filter": ({"filter": ("", "none", *_ARB_PAIR)},),
    "blur": ({"blur": ("", "none", _t("blur"), *_ARB_PAIR)},),
    "brightness": ({"brightness": _NUM_ARB},),
    "contrast": ({"contrast": _NUM_ARB},),
    "drop-shadow": (
        {
            "drop-shadow": (
                "",
                "none",
                _t("drop-shadow"),
                _is_arbitrary_variable_shadow,
                _is_arbitrary_shadow,
            )
        },
    ),
    "drop-shadow-color": ({"drop-shadow": _COLOR_ARB},),
    "grayscale": ({"grayscale": _OPT_NUM_ARB},),
    "hue-rotate": ({"hue-rotate": _NUM_ARB},),
    "invert": ({"invert": _OPT_NUM_ARB},),
    "saturate": ({"saturate": _NUM_ARB},),
    "sepia": ({"sepia": _OPT_NUM_ARB},),
    "backdrop-filter": ({"backdrop-filter": ("", "none", *_ARB_PAIR)},),
    "backdrop-blur": ({"backdrop-blur": ("", "none", _t("blur"), *_ARB_PAIR)},),
    "backdrop-brightness": ({"backdrop-brightness": _NUM_ARB},),
    "backdrop-contrast": ({"backdrop-contrast": _NUM_ARB},),
    "backdrop-grayscale": ({"backdrop-grayscale": _OPT_NUM_ARB},),
    "backdrop-hue-rotate": ({"backdrop-hue-rotate": _NUM_ARB},),
    "backdrop-invert": ({"backdrop-invert": _OPT_NUM_ARB},),
    "backdrop-opacity": ({"backdrop-opacity": _NUM_ARB},),
    "backdrop-saturate": ({"backdrop-saturate": _NUM_ARB},),
    "backdrop-sepia": ({"backdrop-sepia": _OPT_NUM_ARB},),
    "border-collapse": ({"border": ("collapse", "separate")},),
    "border-spacing": ({"border-spacing": _SPACING_ARB},),
    "border-spacing-x": ({"border-spacing-x": _SPACING_ARB},),
    "border-spacing-y": ({"border-spacing-y": _SPACING_ARB},),
    "table-layout": ({"table": ("auto", "fixed")},),
    "caption": ({"caption": ("top", "bottom")},),
    "transition": (
        {
            "transition": (
                "",
                "all",
                "colors",
                "opacity",
                "shadow",
                "transform",
                "none",
                *_ARB_PAIR,
            )
        },
    ),
    "transition-behavior": ({"transition": ("normal", "discrete")},),
    "duration": ({"duration": (_is_number, "initial", *_ARB_PAIR)},),
    "ease": ({"ease": ("linear", "initial", _t("ease"), *_ARB_PAIR)},),
    "delay": ({"delay": _NUM_ARB},),
    "animate": ({"animate": ("none", _t("animate"), *_ARB_PAIR)},),
    "backface": ({"backface": ("hidden", "visible")},),
    "perspective": ({"perspective": (_t("perspective"), *_ARB_PAIR)},),
    "perspective-origin": ({"perspective-origin": _POS_ARB},),
    "rotate": ({"rotate": _ROTATE_SCALE_ARB},),
    "rotate-x": ({"rotate-x": _ROTATE_SCALE_ARB},),
    "rotate-y": ({"rotate-y": _ROTATE_SCALE_ARB},),
    "rotate-z": ({"rotate-z": _ROTATE_SCALE_ARB},),
    "scale": ({"scale": _ROTATE_SCALE_ARB},),
    "scale-x": ({"scale-x": _ROTATE_SCALE_ARB},),
    "scale-y": ({"scale-y": _ROTATE_SCALE_ARB},),
    "scale-z": ({"scale-z": _ROTATE_SCALE_ARB},),
    "scale-3d": ("scale-3d",),
    "skew": ({"skew": _NUM_ARB},),
    "skew-x": ({"skew-x": _NUM_ARB},),
    "skew-y": ({"skew-y": _NUM_ARB},),
    "transform": ({"transform": (*_ARB_PAIR, "", "none", "gpu", "cpu")},),
    "transform-origin": ({"origin": _POS_ARB},),
    "transform-style": ({"transform": ("3d", "flat")},),
    "transform-box": ({"transform": ("content", "border", "fill", "stroke", "view")},),
    "translate": ({"translate": _TRANSLATE_ARB},),
    "translate-x": ({"translate-x": _TRANSLATE_ARB},),
    "translate-y": ({"translate-y": _TRANSLATE_ARB},),
    "translate-z": ({"translate-z": _TRANSLATE_ARB},),
    "translate-none": ("translate-none",),
    "translate-3d": ("translate-3d",),
    "zoom": ({"zoom": (_is_integer, *_ARB_PAIR)},),
    "accent": ({"accent": _COLOR_ARB},),
    "appearance": ({"appearance": ("none", "auto")},),
    "caret-color": ({"caret": _COLOR_ARB},),
    "color-scheme": (
        {"scheme": ("normal", "dark", "light", "light-dark", "only-dark", "only-light")},
    ),
    "cursor": (
        {
            "cursor": (
                "auto",
                "default",
                "pointer",
                "wait",
                "text",
                "move",
                "help",
                "not-allowed",
                "none",
                "context-menu",
                "progress",
                "cell",
                "crosshair",
                "vertical-text",
                "alias",
                "copy",
                "no-drop",
                "grab",
                "grabbing",
                "all-scroll",
                "col-resize",
                "row-resize",
                "n-resize",
                "e-resize",
                "s-resize",
                "w-resize",
                "ne-resize",
                "nw-resize",
                "se-resize",
                "sw-resize",
                "ew-resize",
                "ns-resize",
                "nesw-resize",
                "nwse-resize",
                "zoom-in",
                "zoom-out",
                *_ARB_PAIR,
            )
        },
    ),
    "field-sizing": ({"field-sizing": ("fixed", "content")},),
    "pointer-events": ({"pointer-events": ("auto", "none")},),
    "resize": ({"resize": ("none", "", "y", "x")},),
    "scroll-behavior": ({"scroll": ("auto", "smooth")},),
    "scrollbar-thumb-color": ({"scrollbar-thumb": _COLOR_ARB},),
    "scrollbar-track-color": ({"scrollbar-track": _COLOR_ARB},),
    "scrollbar-gutter": ({"scrollbar-gutter": ("auto", "stable", "both")},),
    "scrollbar-w": ({"scrollbar": ("auto", "thin", "none")},),
    "scroll-m": ({"scroll-m": _SPACING_ARB},),
    "scroll-mx": ({"scroll-mx": _SPACING_ARB},),
    "scroll-my": ({"scroll-my": _SPACING_ARB},),
    "scroll-ms": ({"scroll-ms": _SPACING_ARB},),
    "scroll-me": ({"scroll-me": _SPACING_ARB},),
    "scroll-mbs": ({"scroll-mbs": _SPACING_ARB},),
    "scroll-mbe": ({"scroll-mbe": _SPACING_ARB},),
    "scroll-mt": ({"scroll-mt": _SPACING_ARB},),
    "scroll-mr": ({"scroll-mr": _SPACING_ARB},),
    "scroll-mb": ({"scroll-mb": _SPACING_ARB},),
    "scroll-ml": ({"scroll-ml": _SPACING_ARB},),
    "scroll-p": ({"scroll-p": _SPACING_ARB},),
    "scroll-px": ({"scroll-px": _SPACING_ARB},),
    "scroll-py": ({"scroll-py": _SPACING_ARB},),
    "scroll-ps": ({"scroll-ps": _SPACING_ARB},),
    "scroll-pe": ({"scroll-pe": _SPACING_ARB},),
    "scroll-pbs": ({"scroll-pbs": _SPACING_ARB},),
    "scroll-pbe": ({"scroll-pbe": _SPACING_ARB},),
    "scroll-pt": ({"scroll-pt": _SPACING_ARB},),
    "scroll-pr": ({"scroll-pr": _SPACING_ARB},),
    "scroll-pb": ({"scroll-pb": _SPACING_ARB},),
    "scroll-pl": ({"scroll-pl": _SPACING_ARB},),
    "snap-align": ({"snap": ("start", "end", "center", "align-none")},),
    "snap-stop": ({"snap": ("normal", "always")},),
    "snap-type": ({"snap": ("none", "x", "y", "both")},),
    "snap-strictness": ({"snap": ("mandatory", "proximity")},),
    "touch": ({"touch": ("auto", "none", "manipulation")},),
    "touch-x": ({"touch-pan": ("x", "left", "right")},),
    "touch-y": ({"touch-pan": ("y", "up", "down")},),
    "touch-pz": ("touch-pinch-zoom",),
    "select": ({"select": ("none", "text", "all", "auto")},),
    "will-change": ({"will-change": ("auto", "scroll", "contents", "transform", *_ARB_PAIR)},),
    "fill": ({"fill": ("none", *_COLOR_ARB)},),
    "stroke-w": (
        {
            "stroke": (
                _is_number,
                _is_arbitrary_variable_length,
                _is_arbitrary_length,
                _is_arbitrary_number,
            )
        },
    ),
    "stroke": ({"stroke": ("none", *_COLOR_ARB)},),
    "forced-color-adjust": ({"forced-color-adjust": ("auto", "none")},),
}

# ---------------------------------------------------------------------------
# All 72 conflictingClassGroups (verbatim)
# ---------------------------------------------------------------------------

_DEFAULT_CONFLICTING_CLASS_GROUPS: dict[str, tuple[str, ...]] = {
    "container-named": ("container-type",),
    "overflow": ("overflow-x", "overflow-y"),
    "overscroll": ("overscroll-x", "overscroll-y"),
    "inset": (
        "inset-x",
        "inset-y",
        "inset-bs",
        "inset-be",
        "start",
        "end",
        "top",
        "right",
        "bottom",
        "left",
    ),
    "inset-x": ("start", "end", "right", "left"),
    "inset-y": ("inset-bs", "inset-be", "top", "bottom"),
    "flex": ("basis", "grow", "shrink"),
    "gap": ("gap-x", "gap-y"),
    "place-content": ("align-content", "justify-content"),
    "place-items": ("align-items", "justify-items"),
    "place-self": ("align-self", "justify-self"),
    "p": ("px", "py", "ps", "pe", "pbs", "pbe", "pt", "pr", "pb", "pl"),
    "px": ("ps", "pe", "pr", "pl"),
    "py": ("pbs", "pbe", "pt", "pb"),
    "m": ("mx", "my", "ms", "me", "mbs", "mbe", "mt", "mr", "mb", "ml"),
    "mx": ("ms", "me", "mr", "ml"),
    "my": ("mbs", "mbe", "mt", "mb"),
    "size": ("w", "h"),
    "font-size": ("leading",),
    "fvn-normal": (
        "fvn-ordinal",
        "fvn-slashed-zero",
        "fvn-figure",
        "fvn-spacing",
        "fvn-fraction",
    ),
    "fvn-ordinal": ("fvn-normal",),
    "fvn-slashed-zero": ("fvn-normal",),
    "fvn-figure": ("fvn-normal",),
    "fvn-spacing": ("fvn-normal",),
    "fvn-fraction": ("fvn-normal",),
    "line-clamp": ("display", "overflow"),
    "truncate": ("text-overflow", "overflow", "overflow-x", "overflow-y", "whitespace"),
    "sr": (
        "not-sr",
        "position",
        "size",
        "w",
        "h",
        "p",
        "px",
        "py",
        "ps",
        "pe",
        "pbs",
        "pbe",
        "pt",
        "pr",
        "pb",
        "pl",
        "m",
        "mx",
        "my",
        "ms",
        "me",
        "mbs",
        "mbe",
        "mt",
        "mr",
        "mb",
        "ml",
        "overflow",
        "overflow-x",
        "overflow-y",
        "whitespace",
    ),
    "not-sr": ("sr",),
    "rounded": (
        "rounded-s",
        "rounded-e",
        "rounded-t",
        "rounded-r",
        "rounded-b",
        "rounded-l",
        "rounded-ss",
        "rounded-se",
        "rounded-ee",
        "rounded-es",
        "rounded-tl",
        "rounded-tr",
        "rounded-br",
        "rounded-bl",
    ),
    "rounded-s": ("rounded-ss", "rounded-es"),
    "rounded-e": ("rounded-se", "rounded-ee"),
    "rounded-t": ("rounded-tl", "rounded-tr"),
    "rounded-r": ("rounded-tr", "rounded-br"),
    "rounded-b": ("rounded-br", "rounded-bl"),
    "rounded-l": ("rounded-tl", "rounded-bl"),
    "border-spacing": ("border-spacing-x", "border-spacing-y"),
    "border-w": (
        "border-w-x",
        "border-w-y",
        "border-w-s",
        "border-w-e",
        "border-w-bs",
        "border-w-be",
        "border-w-t",
        "border-w-r",
        "border-w-b",
        "border-w-l",
    ),
    "border-w-x": ("border-w-s", "border-w-e", "border-w-r", "border-w-l"),
    "border-w-y": ("border-w-bs", "border-w-be", "border-w-t", "border-w-b"),
    "border-color": (
        "border-color-x",
        "border-color-y",
        "border-color-s",
        "border-color-e",
        "border-color-bs",
        "border-color-be",
        "border-color-t",
        "border-color-r",
        "border-color-b",
        "border-color-l",
    ),
    "border-color-x": ("border-color-s", "border-color-e", "border-color-r", "border-color-l"),
    "border-color-y": ("border-color-bs", "border-color-be", "border-color-t", "border-color-b"),
    "mask-image-x-from-pos": ("mask-image-r-from-pos", "mask-image-l-from-pos"),
    "mask-image-x-to-pos": ("mask-image-r-to-pos", "mask-image-l-to-pos"),
    "mask-image-x-from-color": ("mask-image-r-from-color", "mask-image-l-from-color"),
    "mask-image-x-to-color": ("mask-image-r-to-color", "mask-image-l-to-color"),
    "mask-image-y-from-pos": ("mask-image-t-from-pos", "mask-image-b-from-pos"),
    "mask-image-y-to-pos": ("mask-image-t-to-pos", "mask-image-b-to-pos"),
    "mask-image-y-from-color": ("mask-image-t-from-color", "mask-image-b-from-color"),
    "mask-image-y-to-color": ("mask-image-t-to-color", "mask-image-b-to-color"),
    "translate": ("translate-x", "translate-y", "translate-none"),
    "translate-none": ("translate", "translate-x", "translate-y", "translate-z", "translate-3d"),
    "translate-x": ("translate-none",),
    "translate-y": ("translate-none",),
    "translate-z": ("translate-none",),
    "translate-3d": ("translate-none",),
    "scroll-m": (
        "scroll-mx",
        "scroll-my",
        "scroll-ms",
        "scroll-me",
        "scroll-mbs",
        "scroll-mbe",
        "scroll-mt",
        "scroll-mr",
        "scroll-mb",
        "scroll-ml",
    ),
    "scroll-mx": ("scroll-ms", "scroll-me", "scroll-mr", "scroll-ml"),
    "scroll-my": ("scroll-mbs", "scroll-mbe", "scroll-mt", "scroll-mb"),
    "scroll-p": (
        "scroll-px",
        "scroll-py",
        "scroll-ps",
        "scroll-pe",
        "scroll-pbs",
        "scroll-pbe",
        "scroll-pt",
        "scroll-pr",
        "scroll-pb",
        "scroll-pl",
    ),
    "scroll-px": ("scroll-ps", "scroll-pe", "scroll-pr", "scroll-pl"),
    "scroll-py": ("scroll-pbs", "scroll-pbe", "scroll-pt", "scroll-pb"),
    "contain": ("contain-size", "contain-layout", "contain-paint", "contain-style"),
    "contain-size": ("contain",),
    "contain-layout": ("contain",),
    "contain-paint": ("contain",),
    "contain-style": ("contain",),
    "touch": ("touch-x", "touch-y", "touch-pz"),
    "touch-x": ("touch",),
    "touch-y": ("touch",),
    "touch-pz": ("touch",),
}

# ---------------------------------------------------------------------------
# Trie builder & iterative lookup
# ---------------------------------------------------------------------------


def _get_part(node: _ClassPart, path: str) -> _ClassPart:
    current = node
    for segment in path.split("-"):
        child = current.next_part.get(segment)
        if child is None:
            child = _ClassPart()
            current.next_part[segment] = child
        current = child
    return current


def _populate_class_map(
    items: Sequence[_ClassGroupItem],
    node: _ClassPart,
    group_id: str,
    theme: Mapping[str, Sequence[_ClassGroupItem]],
) -> None:
    for item in items:
        if isinstance(item, str):
            target = node if item == "" else _get_part(node, item)
            target.class_group_id = group_id
        elif isinstance(item, _ThemeRef):
            _populate_class_map(theme[item.key], node, group_id, theme)
        elif callable(item):
            node.validators.append((item, group_id))
        else:
            for key, nested_items in item.items():
                _populate_class_map(nested_items, _get_part(node, key), group_id, theme)


def _build_class_map(
    class_groups: Mapping[str, Sequence[_ClassGroupItem]],
    theme: Mapping[str, Sequence[_ClassGroupItem]],
) -> _ClassPart:
    root = _ClassPart()
    for group_id, items in class_groups.items():
        _populate_class_map(items, root, group_id, theme)
    return root


_CLASS_MAP: _ClassPart = _build_class_map(_DEFAULT_CLASS_GROUPS, _DEFAULT_THEME)


def _get_group_id_for_arbitrary_property(class_name: str) -> str | None:
    if len(class_name) < 4 or not class_name.startswith("[") or not class_name.endswith("]"):
        return None
    inner = class_name[1:-1]
    if _JS_LINE_TERM_RE.search(inner) is not None:
        return None
    colon = inner.find(":")
    if colon > 0:
        return f"{_ARBITRARY_PROPERTY_PREFIX}{inner[:colon]}"
    return None


def _get_class_group_id(class_name: str) -> str | None:
    if not class_name:
        return None
    if class_name.startswith("[") and class_name.endswith("]"):
        return _get_group_id_for_arbitrary_property(class_name)

    search_name = class_name
    if class_name.startswith("-"):
        if class_name == "-":
            return None
        search_name = class_name[1:]

    parts = search_name.split("-")
    node = _CLASS_MAP
    frames: list[tuple[_ClassPart, int]] = []
    offset = 0
    matched_group: str | None = None

    for idx, part in enumerate(parts):
        frames.append((node, offset))
        next_node = node.next_part.get(part)
        if next_node is None:
            break
        node = next_node
        offset += len(part) + 1
        if idx == len(parts) - 1:
            matched_group = node.class_group_id

    if matched_group is not None:
        return matched_group

    for frame_node, frame_offset in reversed(frames):
        if frame_node.validators:
            rest = search_name[frame_offset:]
            for validator, group_id in frame_node.validators:
                if validator(rest):
                    return group_id
    return None


# ---------------------------------------------------------------------------
# Class parser, modifier sorter & conflict resolution
# ---------------------------------------------------------------------------


def _split_js_whitespace(value: str) -> list[str]:
    if not value:
        return []
    return [part for part in _JS_WS_RE.split(value) if part]


def _normalize_class_lists(class_lists: tuple[str | None, ...]) -> str:
    if not class_lists:
        return ""
    if len(class_lists) == 1:
        item = class_lists[0]
        if not item or _JS_WS_RE.fullmatch(item) is not None:
            return ""
        return item
    parts = [item for item in class_lists if item]
    if not parts:
        return ""
    normalized = parts[0] if len(parts) == 1 else " ".join(parts)
    if _JS_WS_RE.fullmatch(normalized) is not None:
        return ""
    return normalized


def _parse_class_name(class_name: str, prefix_full: str | None = None) -> _ParsedClassName:
    if prefix_full is not None:
        if not class_name.startswith(prefix_full):
            return _ParsedClassName((), False, class_name, None, is_external=True)
        class_name = class_name[len(prefix_full) :]

    modifiers: list[str] = []
    bracket_depth = 0
    paren_depth = 0
    modifier_start = 0
    postfix_pos: int | None = None

    for index, char in enumerate(class_name):
        if bracket_depth == 0 and paren_depth == 0:
            if char == ":":
                modifiers.append(class_name[modifier_start:index])
                modifier_start = index + 1
                continue
            if char == "/":
                postfix_pos = index
                continue
        if char == "[":
            if paren_depth == 0:
                bracket_depth += 1
        elif char == "]":
            if paren_depth == 0 and bracket_depth > 0:
                bracket_depth -= 1
        elif char == "(":
            if bracket_depth == 0:
                paren_depth += 1
        elif char == ")" and bracket_depth == 0 and paren_depth > 0:
            paren_depth -= 1

    base_class_name = class_name[modifier_start:] if modifiers else class_name
    maybe_postfix: int | None = None
    if postfix_pos is not None and postfix_pos > modifier_start:
        maybe_postfix = postfix_pos - modifier_start

    has_important = False
    if base_class_name.endswith("!"):
        has_important = True
        base_class_name = base_class_name[:-1]
    elif base_class_name.startswith("!"):
        has_important = True
        base_class_name = base_class_name[1:]
        if maybe_postfix is not None:
            maybe_postfix -= 1

    return _ParsedClassName(
        modifiers=tuple(modifiers),
        has_important_modifier=has_important,
        base_class_name=base_class_name,
        postfix_modifier_position=maybe_postfix,
    )


def _sort_modifiers(modifiers: tuple[str, ...]) -> tuple[str, ...]:
    if len(modifiers) <= 1:
        return modifiers
    result: list[str] = []
    unsorted: list[str] = []
    for modifier in modifiers:
        if modifier.startswith("[") or modifier in _ORDER_SENSITIVE_MODIFIERS:
            if unsorted:
                result.extend(sorted(unsorted))
                unsorted.clear()
            result.append(modifier)
        else:
            unsorted.append(modifier)
    if unsorted:
        result.extend(sorted(unsorted))
    return tuple(result)


def _classify_with_prefix(
    token: str,
    prefix_full: str | None = None,
) -> tuple[ClassInfo, tuple[str, ...], bool]:
    parsed = _parse_class_name(token, prefix_full)
    sorted_mods = _sort_modifiers(parsed.modifiers)
    modifier_id = ":".join(sorted_mods) + ("!" if parsed.has_important_modifier else "")

    if parsed.is_external:
        info = ClassInfo(
            raw=token,
            base=parsed.base_class_name,
            modifiers=parsed.modifiers,
            modifier_id=modifier_id,
            important=parsed.has_important_modifier,
            class_group_id=None,
            has_postfix_modifier=False,
        )
        return info, sorted_mods, True

    group_id: str | None = None
    has_postfix = False
    if parsed.postfix_modifier_position is not None:
        stripped = parsed.base_class_name[: parsed.postfix_modifier_position]
        group_id = _get_class_group_id(stripped)
        if group_id is not None:
            if group_id in _DEFAULT_POSTFIX_LOOKUP_CLASS_GROUPS:
                full_group_id = _get_class_group_id(parsed.base_class_name)
                if full_group_id is not None:
                    group_id = full_group_id
                else:
                    has_postfix = True
            else:
                has_postfix = True
        else:
            group_id = _get_class_group_id(parsed.base_class_name)
    else:
        group_id = _get_class_group_id(parsed.base_class_name)

    info = ClassInfo(
        raw=token,
        base=parsed.base_class_name,
        modifiers=parsed.modifiers,
        modifier_id=modifier_id,
        important=parsed.has_important_modifier,
        class_group_id=group_id,
        has_postfix_modifier=has_postfix,
    )
    return info, sorted_mods, False


def _resolve_tokens(
    tokens: Sequence[str],
    *,
    prefix_full: str | None = None,
    collect_conflicts: bool = False,
) -> tuple[list[str], list[ClassConflict]]:
    winners: dict[_ConflictKey, tuple[str, str]] = {}
    kept: list[str] = []
    conflicts: list[ClassConflict] = []

    for token in reversed(tokens):
        info, sorted_mods, is_external = _classify_with_prefix(token, prefix_full)
        group_id = info.class_group_id
        if is_external or group_id is None:
            kept.append(token)
            continue

        scope_key: _ConflictKey = (sorted_mods, info.important, group_id)
        existing = winners.get(scope_key)
        if existing is not None:
            if collect_conflicts:
                winner_token, winner_group = existing
                if token != winner_token:
                    conflicts.append(
                        ClassConflict(
                            overridden=token,
                            overriding=winner_token,
                            modifier_id=info.modifier_id,
                            overridden_group=group_id,
                            overriding_group=winner_group,
                        )
                    )
            continue

        kept.append(token)
        winners[scope_key] = (token, group_id)

        conflicting = _DEFAULT_CONFLICTING_CLASS_GROUPS.get(group_id)
        if conflicting is not None:
            for other_group in conflicting:
                winners.setdefault((sorted_mods, info.important, other_group), (token, group_id))

        if info.has_postfix_modifier:
            mod_conflicting = _DEFAULT_CONFLICTING_CLASS_GROUP_MODIFIERS.get(group_id)
            if mod_conflicting is not None:
                for other_group in mod_conflicting:
                    winners.setdefault(
                        (sorted_mods, info.important, other_group), (token, group_id)
                    )

    kept.reverse()
    if collect_conflicts:
        conflicts.reverse()
    return kept, conflicts


# ---------------------------------------------------------------------------
# Merger factory & public API
# ---------------------------------------------------------------------------


class _TwMerger:
    """Callable wrapper around a configured merger with bounded LRU cache stats."""

    __slots__ = ("_cache_info_fn", "_merge_fn")

    def __init__(
        self,
        merge_fn: Callable[..., str],
        cache_info_fn: Callable[[], _CacheInfoTuple] | None,
    ) -> None:
        self._merge_fn = merge_fn
        self._cache_info_fn = cache_info_fn

    def __call__(self, *class_lists: str | None) -> str:
        return self._merge_fn(*class_lists)

    def _cache_info(self) -> _CacheInfoTuple | None:
        if self._cache_info_fn is None:
            return None
        return self._cache_info_fn()


def _normalize_prefix(prefix: str | None) -> str | None:
    return f"{prefix}:" if prefix else None


def create_tw_merge(
    *,
    prefix: str | None = None,
    cache_size: int = _DEFAULT_CACHE_SIZE,
) -> Callable[..., str]:
    """Create a Tailwind class merger with an isolated bounded LRU cache.

    Args:
        prefix: Optional Tailwind v4 prefix (without trailing colon). Tokens without
            this prefix pass through verbatim as external classes.
        cache_size: Maximum cached entries per instance; ``<= 0`` disables caching.
    """
    if isinstance(cache_size, bool):
        raise TypeError("cache_size must be an int, not bool")
    prefix_full = _normalize_prefix(prefix)

    def _merge_uncached(class_list: str) -> str:
        tokens = _split_js_whitespace(class_list)
        if len(tokens) == 1:
            return tokens[0]
        kept, _ = _resolve_tokens(tokens, prefix_full=prefix_full, collect_conflicts=False)
        return " ".join(kept)

    if cache_size > 0:
        cached_merge = functools.lru_cache(maxsize=cache_size)(_merge_uncached)

        def _merge(*class_lists: str | None) -> str:
            normalized = _normalize_class_lists(class_lists)
            if not normalized:
                return ""
            if len(normalized) > _MAX_CACHE_ENTRY_LEN:
                return _merge_uncached(normalized)
            return cached_merge(normalized)

        def _cache_info() -> _CacheInfoTuple:
            info = cached_merge.cache_info()
            return (info.hits, info.misses, info.maxsize, info.currsize)

        return _TwMerger(_merge, _cache_info)

    def _merge_no_cache(*class_lists: str | None) -> str:
        normalized = _normalize_class_lists(class_lists)
        if not normalized:
            return ""
        return _merge_uncached(normalized)

    return _TwMerger(_merge_no_cache, None)


_default_tw_merge: Callable[..., str] = create_tw_merge()


def classify_class(token: str, *, prefix: str | None = None) -> ClassInfo:
    """Classify a single Tailwind class token using tailwind-merge@3.7.3 semantics.

    Pass ``prefix`` (without trailing colon) to match prefixed Tailwind v4 classes.
    """
    info, _, _ = _classify_with_prefix(token, prefix_full=_normalize_prefix(prefix))
    return info


def find_conflicts(
    classes: Iterable[str] | str,
    *,
    prefix: str | None = None,
) -> tuple[ClassConflict, ...]:
    """Return same-element override conflicts in left-to-right order of overridden token.

    Exact duplicate tokens (for example ``"p-4 p-4"``) are omitted because they do not
    conflict with a different utility value. Unknown/external tokens are ignored.
    Pass ``prefix`` (without trailing colon) to match prefixed Tailwind v4 classes.
    """
    tokens = (
        _split_js_whitespace(classes)
        if isinstance(classes, str)
        else [tok for item in classes for tok in _split_js_whitespace(item)]
    )
    if len(tokens) < 2:
        return ()
    _, conflicts = _resolve_tokens(
        tokens,
        prefix_full=_normalize_prefix(prefix),
        collect_conflicts=True,
    )
    return tuple(conflicts)


def tw(*class_lists: str | None) -> str:
    """Join non-empty class tokens with single spaces without resolving conflicts."""
    return " ".join(token for item in class_lists if item for token in _split_js_whitespace(item))


def tw_merge(*class_lists: str | None) -> str:
    """Merge Tailwind CSS class strings with modifier-aware conflict resolution."""
    return _default_tw_merge(*class_lists)


__all__ = [
    "ClassConflict",
    "ClassInfo",
    "classify_class",
    "create_tw_merge",
    "find_conflicts",
    "tw",
    "tw_merge",
]
