"""Shared helpers, result dataclasses, and value validators for utility handlers."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final

from pywind.errors import CompileError
from pywind.properties import extract_property_refs
from pywind.theme import Theme, extract_css_var_refs, format_opacity
from pywind.tokens import COLOR_KEYWORDS
from pywind.utilities.parser import (
    ParsedCandidate,
    _is_valid_type_hint,
    _split_first_top_level_colon,
    decode_arbitrary_value,
)

COLOR_MIX_SUPPORTS: Final[str] = "@supports (color: color-mix(in lab, red, red))"
LINEAR_GRADIENT_SUPPORTS: Final[str] = (
    "@supports (background-image: linear-gradient(in lab, red, red))"
)
FILTER_CHAIN: Final[str] = (
    "var(--tw-blur, ) var(--tw-brightness, ) var(--tw-contrast, ) "
    "var(--tw-grayscale, ) var(--tw-hue-rotate, ) var(--tw-invert, ) "
    "var(--tw-saturate, ) var(--tw-sepia, ) var(--tw-drop-shadow, )"
)
BACKDROP_FILTER_CHAIN: Final[str] = (
    "var(--tw-backdrop-blur, ) var(--tw-backdrop-brightness, ) var(--tw-backdrop-contrast, ) "
    "var(--tw-backdrop-grayscale, ) var(--tw-backdrop-hue-rotate, ) var(--tw-backdrop-invert, ) "
    "var(--tw-backdrop-opacity, ) var(--tw-backdrop-saturate, ) var(--tw-backdrop-sepia, )"
)
TRANSFORM_CHAIN: Final[str] = (
    "var(--tw-rotate-x, ) var(--tw-rotate-y, ) var(--tw-rotate-z, ) "
    "var(--tw-skew-x, ) var(--tw-skew-y, )"
)
BOX_SHADOW_STACK: Final[str] = (
    "var(--tw-inset-shadow), var(--tw-inset-ring-shadow), "
    "var(--tw-ring-offset-shadow), var(--tw-ring-shadow), var(--tw-shadow)"
)

GRADIENT_DIR_MAP: dict[str, str] = {
    "to-t": "to top",
    "to-tr": "to top right",
    "to-r": "to right",
    "to-br": "to bottom right",
    "to-b": "to bottom",
    "to-bl": "to bottom left",
    "to-l": "to left",
    "to-tl": "to top left",
}

GRADIENT_SPACES: frozenset[str] = frozenset(
    {
        "srgb",
        "srgb-linear",
        "display-p3",
        "a98-rgb",
        "prophoto-rgb",
        "rec2020",
        "lab",
        "oklab",
        "xyz",
        "xyz-d50",
        "xyz-d65",
        "hsl",
        "hwb",
        "lch",
        "oklch",
        "shorter",
        "longer",
        "increasing",
        "decreasing",
    }
)

GRADIENT_HUE_MODES: frozenset[str] = frozenset({"shorter", "longer", "increasing", "decreasing"})

_ASCII_LOWER_TABLE: Final[dict[int, int]] = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)


def _ascii_lower(text: str) -> str:
    """Lowercase ASCII letters only, guaranteeing identical character indices."""
    return text.translate(_ASCII_LOWER_TABLE)


_NONNEG_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"^(?:\d+(?:\.\d+)?|\.\d+)\Z", re.ASCII)
_SIGNED_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)\Z", re.ASCII)
_NONNEG_INT_RE: Final[re.Pattern[str]] = re.compile(r"^\d+\Z", re.ASCII)
_CANONICAL_NONNEG_INT_RE: Final[re.Pattern[str]] = re.compile(r"^(?:0|[1-9]\d*)\Z", re.ASCII)
_PERCENT_RE: Final[re.Pattern[str]] = re.compile(r"^(?:\d+(?:\.\d+)?|\.\d+)%\Z", re.ASCII)
_CSS_VAR_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^--[A-Za-z0-9_-]+\Z", re.ASCII)
_CSS_IDENT_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\Z", re.ASCII)
_LENGTH_DIM_RE: Final[re.Pattern[str]] = re.compile(
    r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
    r"(?:px|rem|em|ex|ch|cap|ic|rcap|rch|rex|ric|lh|rlh|vw|vh|vmin|vmax|vi|vb|"
    r"svw|svh|svi|svb|svmin|svmax|lvw|lvh|lvi|lvb|lvmin|lvmax|"
    r"dvw|dvh|dvi|dvb|dvmin|dvmax|cqw|cqh|cqi|cqb|cqmin|cqmax|"
    r"cm|mm|in|pt|pc|Q|%)\Z",
    re.ASCII,
)
_LENGTH_PX_RE: Final[re.Pattern[str]] = re.compile(
    r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+))(px|rem|em|ch|ex|pt|pc|cm|mm|in|Q)?\Z",
    re.ASCII | re.IGNORECASE,
)
_UNIT_TO_PX: dict[str, float] = {
    "px": 1.0,
    "rem": 16.0,
    "em": 16.0,
    "ch": 8.0,
    "ex": 8.0,
    "pt": 96.0 / 72.0,
    "pc": 16.0,
    "in": 96.0,
    "cm": 96.0 / 2.54,
    "mm": 96.0 / 25.4,
    "q": 96.0 / 101.6,
}
_SPACING_REJECTED_HINTS: frozenset[str] = frozenset(
    {
        "color",
        "family-name",
        "generic-name",
        "image",
        "url",
        "shadow",
        "weight",
        "position",
        "size",
        "bg-size",
        "bg-position",
    }
)
_IMAGE_PREFIXES: tuple[str, ...] = (
    "url(",
    "linear-gradient(",
    "radial-gradient(",
    "conic-gradient(",
    "repeating-linear-gradient(",
    "repeating-radial-gradient(",
    "repeating-conic-gradient(",
    "image-set(",
    "cross-fade(",
)
_POSITION_KEYWORDS: frozenset[str] = frozenset({"top", "bottom", "left", "right", "center"})
_SIZE_KEYWORDS: frozenset[str] = frozenset({"auto", "cover", "contain"})
_LENGTH_FN_PREFIXES: tuple[str, ...] = (
    "calc(",
    "min(",
    "max(",
    "clamp(",
    "env(",
)
_ANGLE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:deg|grad|rad|turn)\Z",
    re.ASCII | re.IGNORECASE,
)
_TIME_RE: Final[re.Pattern[str]] = re.compile(
    r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:ms|s)\Z",
    re.ASCII | re.IGNORECASE,
)
_COLOR_FN_PREFIXES: tuple[str, ...] = (
    "rgb(",
    "rgba(",
    "hsl(",
    "hsla(",
    "hwb(",
    "lab(",
    "lch(",
    "oklab(",
    "oklch(",
    "color(",
    "color-mix(",
    "light-dark(",
    "var(",
)
_SHADOW_COLOR_FN_PREFIXES: tuple[str, ...] = tuple(p for p in _COLOR_FN_PREFIXES if p != "var(")
_SHADOW_COLOR_FN_BY_FIRST: dict[str, tuple[str, ...]] = {
    "r": ("rgba(", "rgb("),
    "h": ("hsla(", "hsl(", "hwb("),
    "l": ("light-dark(", "lab(", "lch("),
    "o": ("oklab(", "oklch("),
    "c": ("color-mix(", "color("),
}
_BARE_OPACITY_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:0|[1-9]\d*)(?:\.(?:25|5|75))?\Z", re.ASCII
)
_SHADOW_SKIP_KEYWORDS: frozenset[str] = frozenset(
    {"inset", "none", "inherit", "initial", "unset", "revert", "revert-layer"}
)
_CSS_NAMED_COLOR_HINTS: frozenset[str] = frozenset(
    {
        # CSS keywords
        "currentcolor",
        "transparent",
        "inherit",
        "initial",
        "unset",
        # CSS Color Level 4 system colors
        "accentcolor",
        "accentcolortext",
        "activetext",
        "buttonborder",
        "buttonface",
        "buttontext",
        "canvas",
        "canvastext",
        "field",
        "fieldtext",
        "graytext",
        "highlight",
        "highlighttext",
        "linktext",
        "mark",
        "marktext",
        "selecteditem",
        "selecteditemtext",
        "visitedtext",
        # All 148 standard CSS Color Level 4 named colors
        "aliceblue",
        "antiquewhite",
        "aqua",
        "aquamarine",
        "azure",
        "beige",
        "bisque",
        "black",
        "blanchedalmond",
        "blue",
        "blueviolet",
        "brown",
        "burlywood",
        "cadetblue",
        "chartreuse",
        "chocolate",
        "coral",
        "cornflowerblue",
        "cornsilk",
        "crimson",
        "cyan",
        "darkblue",
        "darkcyan",
        "darkgoldenrod",
        "darkgray",
        "darkgreen",
        "darkgrey",
        "darkkhaki",
        "darkmagenta",
        "darkolivegreen",
        "darkorange",
        "darkorchid",
        "darkred",
        "darksalmon",
        "darkseagreen",
        "darkslateblue",
        "darkslategray",
        "darkslategrey",
        "darkturquoise",
        "darkviolet",
        "deeppink",
        "deepskyblue",
        "dimgray",
        "dimgrey",
        "dodgerblue",
        "firebrick",
        "floralwhite",
        "forestgreen",
        "fuchsia",
        "gainsboro",
        "ghostwhite",
        "gold",
        "goldenrod",
        "gray",
        "green",
        "greenyellow",
        "grey",
        "honeydew",
        "hotpink",
        "indianred",
        "indigo",
        "ivory",
        "khaki",
        "lavender",
        "lavenderblush",
        "lawngreen",
        "lemonchiffon",
        "lightblue",
        "lightcoral",
        "lightcyan",
        "lightgoldenrodyellow",
        "lightgray",
        "lightgreen",
        "lightgrey",
        "lightpink",
        "lightsalmon",
        "lightseagreen",
        "lightskyblue",
        "lightslategray",
        "lightslategrey",
        "lightsteelblue",
        "lightyellow",
        "lime",
        "limegreen",
        "linen",
        "magenta",
        "maroon",
        "mediumaquamarine",
        "mediumblue",
        "mediumorchid",
        "mediumpurple",
        "mediumseagreen",
        "mediumslateblue",
        "mediumspringgreen",
        "mediumturquoise",
        "mediumvioletred",
        "midnightblue",
        "mintcream",
        "mistyrose",
        "moccasin",
        "navajowhite",
        "navy",
        "oldlace",
        "olive",
        "olivedrab",
        "orange",
        "orangered",
        "orchid",
        "palegoldenrod",
        "palegreen",
        "paleturquoise",
        "palevioletred",
        "papayawhip",
        "peachpuff",
        "peru",
        "pink",
        "plum",
        "powderblue",
        "purple",
        "rebeccapurple",
        "red",
        "rosybrown",
        "royalblue",
        "saddlebrown",
        "salmon",
        "sandybrown",
        "seagreen",
        "seashell",
        "sienna",
        "silver",
        "skyblue",
        "slateblue",
        "slategray",
        "slategrey",
        "snow",
        "springgreen",
        "steelblue",
        "tan",
        "teal",
        "thistle",
        "tomato",
        "turquoise",
        "violet",
        "wheat",
        "white",
        "whitesmoke",
        "yellow",
        "yellowgreen",
    }
)


@dataclass(frozen=True, slots=True)
class SubRule:
    """Nested at-rule or child declaration block produced by a utility."""

    declarations: tuple[tuple[str, str], ...]
    wrappers: tuple[str, ...] = ()
    selector_template: str | None = None


@dataclass(frozen=True, slots=True)
class UtilityResult:
    """Unvarianted CSS resolution result returned by static and functional handlers."""

    declarations: tuple[tuple[str, str], ...]
    selector_template: str = "&"
    sub_rules: tuple[SubRule, ...] = ()
    used_vars: frozenset[str] = frozenset()
    used_keyframes: frozenset[str] = frozenset()
    property_refs: frozenset[str] = frozenset()
    order_group: str = ""


def extract_utility_property_refs(
    declarations: Iterable[tuple[str, str]],
    sub_rules: Iterable[SubRule] = (),
) -> frozenset[str]:
    """Collect registered ``--tw-*`` ``@property`` names from declarations and sub-rules."""
    refs = set(extract_property_refs(declarations))
    for sub in sub_rules:
        refs.update(extract_property_refs(sub.declarations))
    return frozenset(refs)


def make_result(
    declarations: tuple[tuple[str, str], ...],
    *,
    selector_template: str = "&",
    sub_rules: tuple[SubRule, ...] = (),
    used_vars: frozenset[str] | set[str] = frozenset(),
    used_keyframes: frozenset[str] | set[str] = frozenset(),
    order_group: str = "",
) -> UtilityResult:
    """Construct a ``UtilityResult`` with ``property_refs`` populated automatically."""
    return UtilityResult(
        declarations=declarations,
        selector_template=selector_template,
        sub_rules=sub_rules,
        used_vars=frozenset(used_vars),
        used_keyframes=frozenset(used_keyframes),
        property_refs=extract_utility_property_refs(declarations, sub_rules),
        order_group=order_group,
    )


def record_emittable_var_refs(expr: str, theme: Theme, used_vars: set[str]) -> None:
    """Record emittable theme custom properties referenced inside ``expr``."""
    if "var(" not in expr.lower():
        return
    try:
        refs = extract_css_var_refs(expr)
    except CompileError:
        return
    for ref in refs:
        flags = theme.source_flags.get(ref)
        if flags is None:
            continue
        if "reference" in flags:
            continue
        if "static" in flags or "inline" not in flags:
            used_vars.add(ref)


def is_nonneg_number(text: str) -> bool:
    """Return ``True`` if ``text`` is a finite ASCII non-negative decimal number."""
    return bool(_NONNEG_NUMBER_RE.match(text))


def is_signed_number(text: str) -> bool:
    """Return ``True`` if ``text`` is a finite ASCII signed decimal number."""
    return bool(_SIGNED_NUMBER_RE.match(text))


def is_nonneg_int(text: str) -> bool:
    """Return ``True`` if ``text`` consists solely of ASCII digits."""
    return bool(_NONNEG_INT_RE.match(text))


def is_canonical_nonneg_int(text: str) -> bool:
    """Return ``True`` if ``text`` is a canonical non-negative integer without leading zeros."""
    return bool(_CANONICAL_NONNEG_INT_RE.match(text))


def is_pos_int(text: str) -> bool:
    """Return ``True`` if ``text`` is a strictly positive ASCII integer."""
    return bool(_NONNEG_INT_RE.match(text)) and any(ch != "0" for ch in text)


def is_percentage(text: str) -> bool:
    """Return ``True`` if ``text`` is a non-negative ASCII percentage literal."""
    return bool(_PERCENT_RE.match(text))


def is_valid_css_var_name(text: str) -> bool:
    """Return ``True`` if ``text`` is a safe ``--custom-property`` identifier."""
    return bool(_CSS_VAR_NAME_RE.match(text))


def is_valid_css_ident(text: str) -> bool:
    """Return ``True`` if ``text`` is a safe ASCII CSS identifier."""
    return bool(_CSS_IDENT_RE.match(text))


def is_length_like(text: str) -> bool:
    """Return ``True`` if ``text`` resembles a CSS length, percentage, or math function."""
    stripped = text.strip()
    if not stripped or stripped.startswith("--"):
        return False
    if stripped == "0":
        return True
    if _LENGTH_DIM_RE.match(stripped):
        return True
    lower = stripped.lower()
    return lower.startswith(_LENGTH_FN_PREFIXES)


def is_literal_angle(text: str) -> bool:
    """Return ``True`` if ``text`` is a literal CSS ``<angle>`` dimension token."""
    return bool(_ANGLE_RE.match(text.strip()))


def is_angle_like(text: str) -> bool:
    """Return ``True`` if ``text`` resembles a CSS angle literal or math/var expression."""
    stripped = text.strip()
    if not stripped or stripped.startswith("--"):
        return False
    if stripped == "0" or _ANGLE_RE.match(stripped):
        return True
    return stripped.lower().startswith(_LENGTH_FN_PREFIXES)


def is_time_like(text: str) -> bool:
    """Return ``True`` if ``text`` resembles a CSS time literal or math/var expression."""
    stripped = text.strip()
    if not stripped or stripped.startswith("--"):
        return False
    return bool(_TIME_RE.match(stripped)) or stripped.lower().startswith(_LENGTH_FN_PREFIXES)


def is_image_like(text: str) -> bool:
    """Return ``True`` if ``text`` resembles a CSS image or gradient function."""
    lower = text.strip().lower()
    return lower.startswith(_IMAGE_PREFIXES)


def _split_top_level_whitespace(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    in_quote: str | None = None
    start: int | None = None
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
        if ch in ("'", '"'):
            if start is None:
                start = i
            in_quote = ch
        elif ch == "(":
            if start is None:
                start = i
            depth += 1
        elif ch == ")":
            if depth == 0:
                return []
            depth -= 1
        elif ch.isspace() and depth == 0:
            if start is not None:
                parts.append(text[start:i])
                start = None
        elif start is None:
            start = i
        i += 1
    if in_quote is not None or depth != 0:
        return []
    if start is not None:
        parts.append(text[start:])
    return parts


def _split_top_level_commas_strict(text: str) -> list[str] | None:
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
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            stack.append(")")
        elif ch == "[":
            stack.append("]")
        elif ch in (")", "]"):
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


def _is_single_position_like(layer: str) -> bool:
    parts = _split_top_level_whitespace(layer)
    if not parts or len(parts) > 4:
        return False
    return all(part in _POSITION_KEYWORDS or is_length_like(part) for part in parts)


def is_position_like(text: str) -> bool:
    """Return ``True`` if ``text`` resembles a CSS background/object position."""
    lower = text.strip().lower()
    if not lower:
        return False
    if "," in lower:
        segments = _split_top_level_commas_strict(lower)
        if segments is None:
            return False
        if len(segments) > 1:
            return all(_is_single_position_like(seg) for seg in segments)
    return _is_single_position_like(lower)


def is_plain_multi_layer_size(text: str) -> bool:
    """Return ``True`` when every comma-separated layer is 1-2 plain length/percentage tokens."""
    lower = text.strip().lower()
    if "," not in lower:
        return False
    segments = _split_top_level_commas_strict(lower)
    if segments is None or len(segments) < 2:
        return False
    for seg in segments:
        parts = _split_top_level_whitespace(seg)
        if not parts or len(parts) > 2:
            return False
        if not all(part == "0" or _LENGTH_DIM_RE.match(part) is not None for part in parts):
            return False
    return True


def is_size_like(text: str) -> bool:
    """Return ``True`` if ``text`` resembles a CSS ``background-size`` / ``mask-size``."""
    lower = text.strip().lower()
    if not lower:
        return False
    if "," in lower:
        segments = _split_top_level_commas_strict(lower)
        if segments is None:
            return False
        if len(segments) > 1:
            return all(is_size_like(seg) for seg in segments)
    parts = _split_top_level_whitespace(lower)
    if not parts or len(parts) > 2:
        return False
    return all(part in _SIZE_KEYWORDS or is_length_like(part) for part in parts)


def is_shadow_like(text: str) -> bool:
    """Return ``True`` if ``text`` looks like a CSS box-shadow / drop-shadow value."""
    stripped = text.strip()
    if not stripped or stripped.startswith("--"):
        return False
    if stripped.lower() == "none":
        return True
    parts = stripped.split()
    return len(parts) >= 2 and any(is_length_like(p) for p in parts)


def is_color_like(text: str) -> bool:
    """Return ``True`` if ``text`` looks like a CSS color literal or color function."""
    stripped = text.strip()
    if not stripped or stripped.startswith("--"):
        return False
    if stripped.startswith("#"):
        hex_part = stripped[1:]
        return len(hex_part) in (3, 4, 6, 8) and all(
            ch in "0123456789abcdefABCDEF" for ch in hex_part
        )
    lower = stripped.lower()
    if lower in _CSS_NAMED_COLOR_HINTS:
        return True
    return lower.startswith(_COLOR_FN_PREFIXES)


def is_weight_number(text: str) -> bool:
    """Return ``True`` if ``text`` is a valid CSS font-weight numeric value."""
    return is_nonneg_number(text) and 1 <= float(text) <= 1000


def parse_length_px(value: str) -> float | None:
    """Convert a CSS length token into approximate px for deterministic sort ordering."""
    stripped = value.strip()
    match = _LENGTH_PX_RE.match(stripped)
    if match is None:
        return None
    num = float(match.group(1))
    unit = (match.group(2) or "px").lower()
    factor = _UNIT_TO_PX.get(unit)
    if factor is None:
        return None
    return num * factor


def negate_expr(expr: str) -> str:
    """Return the negated CSS expression matching Tailwind v4 conventions."""
    if expr == "0px":
        return "0px"
    if expr == "1px":
        return "-1px"
    if expr == "100%":
        return "-100%"
    return f"calc({expr} * -1)"


def parse_fraction_expr(
    value: str | None,
    modifier: str | None,
    *,
    negative: bool = False,
) -> str | None:
    """Recombine ``value/modifier`` integer fractions into ``calc(N / D * 100%)``."""
    if value is None or modifier is None:
        return None
    if not (is_nonneg_int(value) and is_nonneg_int(modifier)):
        return None
    if all(ch == "0" for ch in modifier):
        return None
    expr = f"calc({value} / {modifier} * 100%)"
    return f"calc({expr} * -1)" if negative else expr


def parse_raw_ratio(value: str | None, modifier: str | None) -> str | None:
    """Recombine ``value/modifier`` integer ratios into ``N/D`` (for ``aspect-*``)."""
    if value is None or modifier is None:
        return None
    if not (is_nonneg_int(value) and is_nonneg_int(modifier)):
        return None
    if all(ch == "0" for ch in modifier):
        return None
    return f"{value}/{modifier}"


def format_gradient_space(modifier: str) -> str:
    """Format a gradient color-space or hue interpolation modifier for CSS."""
    if modifier in GRADIENT_HUE_MODES:
        return f"in oklch {modifier} hue"
    return f"in {modifier}"


def normalize_opacity_modifier(modifier: str) -> str | None:
    """Normalize a candidate slash modifier into an opacity input for ``format_opacity()``."""
    if _BARE_OPACITY_RE.match(modifier):
        return f"{modifier}%"
    if modifier.startswith("[") and modifier.endswith("]"):
        decoded = decode_arbitrary_value(modifier[1:-1])
        if decoded is None or not decoded:
            return None
        return decoded
    if modifier.startswith("(") and modifier.endswith(")"):
        var_name = modifier[1:-1]
        if not is_valid_css_var_name(var_name):
            return None
        return f"var({var_name})"
    return None


def resolve_spacing(
    value: str | None,
    candidate: ParsedCandidate,
    theme: Theme,
    used_vars: set[str],
    *,
    negative: bool = False,
    allow_fraction: bool = False,
    allow_auto: bool = False,
    allow_full: bool = False,
    allow_screen: str | None = None,
    allow_container: bool = False,
    allow_px: bool = True,
) -> tuple[str, bool] | None:
    """Resolve a spacing/sizing value against the live theme.

    Returns ``(css_expr, consumed_modifier)`` or ``None``.
    """
    if candidate.css_var is not None:
        if candidate.arbitrary_type in _SPACING_REJECTED_HINTS:
            return None
        if candidate.arbitrary_type not in (None, "length", "percentage", "number"):
            return None
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        return (negate_expr(expr) if negative else expr, False)

    if candidate.arbitrary_value is not None:
        if candidate.arbitrary_type in _SPACING_REJECTED_HINTS:
            return None
        if candidate.arbitrary_type not in (None, "length", "percentage"):
            return None
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        record_emittable_var_refs(arb, theme, used_vars)
        return (negate_expr(arb) if negative else arb, False)

    if value is None:
        return None

    if allow_fraction and candidate.modifier is not None:
        frac = parse_fraction_expr(value, candidate.modifier, negative=negative)
        if frac is not None:
            return (frac, True)
        return None

    named = theme.get_value_expr(f"--spacing-{value}", used_vars=used_vars)
    if named is not None:
        return (negate_expr(named) if negative else named, False)

    if value == "0":
        if theme.get_value_expr("--spacing") is None:
            return None
        return ("0px", False)
    if allow_px and value == "px":
        return ("-1px" if negative else "1px", False)
    if allow_auto and not negative and value == "auto":
        return ("auto", False)
    if allow_full and value == "full":
        return ("-100%" if negative else "100%", False)
    if allow_screen is not None and not negative and value == "screen":
        return (allow_screen, False)
    if allow_container and not negative:
        container_expr = theme.get_value_expr(f"--container-{value}", used_vars=used_vars)
        if container_expr is not None:
            return (container_expr, False)
    if is_nonneg_number(value):
        spacing_var = theme.get_value_expr("--spacing", used_vars=used_vars)
        if spacing_var is None:
            return None
        if negative:
            return (f"calc({spacing_var} * -{value})", False)
        return (f"calc({spacing_var} * {value})", False)
    return None


def resolve_color(
    value: str | None,
    candidate: ParsedCandidate,
    theme: Theme,
    used_vars: set[str],
    *,
    allow_unknown_hint: bool = False,
) -> str | None:
    """Resolve a color value from CSS var shorthand, arbitrary value, keyword, or live theme."""
    if candidate.css_var is not None:
        if not allow_unknown_hint and candidate.arbitrary_type not in (None, "color"):
            return None
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        return expr

    if candidate.arbitrary_value is not None:
        if not allow_unknown_hint and candidate.arbitrary_type not in (None, "color"):
            return None
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if not allow_unknown_hint and candidate.arbitrary_type is None and not is_color_like(arb):
            return None
        record_emittable_var_refs(arb, theme, used_vars)
        return arb

    if value is None:
        return None
    keyword = COLOR_KEYWORDS.get(value)
    if keyword is not None:
        return keyword
    return theme.get_value_expr(f"--color-{value}", used_vars=used_vars)


def apply_opacity(
    prop: str,
    color_expr: str,
    modifier: str | None,
    theme: Theme,
    used_vars: set[str],
    *,
    selector_template: str = "&",
    extra_decls: tuple[tuple[str, str], ...] = (),
    extra_sub_rules: tuple[SubRule, ...] = (),
    order_group: str = "",
) -> UtilityResult | None:
    """Emit ``prop: color_expr`` with optional ``color-mix()`` opacity progressive enhancement."""
    if modifier is None:
        return make_result(
            ((prop, color_expr), *extra_decls),
            selector_template=selector_template,
            sub_rules=extra_sub_rules,
            used_vars=used_vars,
            order_group=order_group,
        )
    opacity_raw = normalize_opacity_modifier(modifier)
    if opacity_raw is None:
        return None
    try:
        pct = format_opacity(opacity_raw)
    except CompileError:
        return None
    if pct == "100%":
        return make_result(
            ((prop, color_expr), *extra_decls),
            selector_template=selector_template,
            sub_rules=extra_sub_rules,
            used_vars=used_vars,
            order_group=order_group,
        )
    try:
        alpha = theme.alpha_color(color_expr, opacity_raw)
    except CompileError:
        return None
    record_emittable_var_refs(alpha.modern, theme, used_vars)
    sub_rules = (
        SubRule(declarations=((prop, alpha.modern),), wrappers=(COLOR_MIX_SUPPORTS,)),
        *extra_sub_rules,
    )
    return make_result(
        ((prop, alpha.fallback), *extra_decls),
        selector_template=selector_template,
        sub_rules=sub_rules,
        used_vars=used_vars,
        order_group=order_group,
    )


def resolve_line_height_modifier(
    modifier: str,
    theme: Theme,
    used_vars: set[str],
) -> str | None:
    """Resolve a ``text-<size>/<lh>`` line-height modifier."""
    if modifier.startswith("(") and modifier.endswith(")"):
        var_name = modifier[1:-1]
        if not is_valid_css_var_name(var_name):
            return None
        expr = f"var({var_name})"
        record_emittable_var_refs(expr, theme, used_vars)
        return expr
    if modifier.startswith("[") and modifier.endswith("]"):
        raw_inner = modifier[1:-1]
        colon = _split_first_top_level_colon(raw_inner)
        if colon is not None:
            hint = raw_inner[:colon]
            if _is_valid_type_hint(hint):
                if hint not in ("length", "number", "percentage"):
                    return None
                raw_inner = raw_inner[colon + 1 :]
        decoded = decode_arbitrary_value(raw_inner)
        if decoded is None or not decoded or decoded.startswith("--"):
            return None
        record_emittable_var_refs(decoded, theme, used_vars)
        return decoded
    if modifier == "none":
        return "1"
    leading = theme.get_value_expr(f"--leading-{modifier}", used_vars=used_vars)
    if leading is not None:
        return leading
    if modifier == "0":
        if theme.get_value_expr("--spacing") is None:
            return None
        return "0px"
    if is_nonneg_number(modifier):
        spacing_var = theme.get_value_expr("--spacing", used_vars=used_vars)
        if spacing_var is None:
            return None
        return f"calc({spacing_var} * {modifier})"
    return None


def _build_paren_close_map(text: str) -> dict[int, int]:
    close_map: dict[int, int] = {}
    stack: list[int] = []
    if "(" not in text:
        return close_map
    if "'" not in text and '"' not in text:
        for i, ch in enumerate(text):
            if ch == "(":
                stack.append(i)
            elif ch == ")" and stack:
                close_map[stack.pop()] = i
        return close_map
    in_quote: str | None = None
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
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            close_map[stack.pop()] = i
        i += 1
    return close_map


def split_top_level_commas(text: str) -> list[str]:
    """Split ``text`` on commas outside quotes, brackets, and parentheses."""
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
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            stack.append(")")
        elif ch == "[":
            stack.append("]")
        elif ch in (")", "]") and stack and stack[-1] == ch:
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


def _split_top_level_commas_with_seps(text: str) -> list[tuple[str, str]]:
    """Split ``text`` preserving each trailing delimiter (`,` + following whitespace)."""
    items: list[tuple[str, str]] = []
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
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            stack.append(")")
        elif ch == "[":
            stack.append("]")
        elif ch in (")", "]") and stack and stack[-1] == ch:
            stack.pop()
        elif ch == "," and not stack:
            j = i + 1
            while j < n and text[j] == " ":
                j += 1
            items.append((text[start:i], text[i:j]))
            start = j
            i = j
            continue
        i += 1
    items.append((text[start:], ""))
    return items


def wrap_drop_shadow_layers(shadow_value: str) -> str:
    """Wrap comma-separated drop-shadow layers in ``drop-shadow(...)`` joined by spaces."""
    parts = _split_top_level_commas_strict(shadow_value)
    if parts is None:
        return ""
    wrapped: list[str] = []
    for part in parts:
        if part.lower().startswith("drop-shadow("):
            wrapped.append(part)
        else:
            wrapped.append(f"drop-shadow({part})")
    return " ".join(wrapped)


def _is_shadow_token_boundary(ch: str) -> bool:
    return not (ch.isalnum() or ch in ("-", "_"))


def _is_hex_color_token(tok: str) -> bool:
    if not tok.startswith("#"):
        return False
    hex_part = tok[1:]
    return len(hex_part) in (3, 4, 6, 8) and all(ch in "0123456789abcdefABCDEF" for ch in hex_part)


def _is_shadow_named_color(tok: str) -> bool:
    low = _ascii_lower(tok)
    return low in _CSS_NAMED_COLOR_HINTS and low not in _SHADOW_SKIP_KEYWORDS


def _layer_has_explicit_color(low_layer: str, close_map: dict[int, int]) -> bool:
    n = len(low_layer)
    i = 0
    while i < n:
        ch = low_layer[i]
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n and low_layer[i] != quote:
                if low_layer[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                i += 1
            i += 1
            continue
        if i == 0 or _is_shadow_token_boundary(low_layer[i - 1]):
            prefixes = _SHADOW_COLOR_FN_BY_FIRST.get(ch)
            if prefixes is not None:
                matched_fn = False
                for prefix in prefixes:
                    if low_layer.startswith(prefix, i):
                        open_idx = i + len(prefix) - 1
                        if open_idx in close_map:
                            return True
                        matched_fn = True
                        break
                if matched_fn:
                    return False
            if ch == "#":
                j = i + 1
                while j < n and low_layer[j].isalnum():
                    j += 1
                if _is_hex_color_token(low_layer[i:j]):
                    return True
                i = j
                continue
            if ch.isalpha():
                j = i + 1
                while j < n and (low_layer[j].isalnum() or low_layer[j] in ("-", "_")):
                    j += 1
                if j < n and low_layer[j] == "(":
                    if j in close_map:
                        i = close_map[j] + 1
                        continue
                elif _is_shadow_named_color(low_layer[i:j]):
                    return True
                i = j
                continue
        if ch == "(" and i in close_map:
            i = close_map[i] + 1
            continue
        i += 1
    return False


def _transform_shadow_layer(
    layer: str,
    transform_fn: Callable[[str], str],
    *,
    skip_tw_color_var: bool,
    wrap_var_color: bool,
    in_color_var_fallback: bool = False,
) -> str:
    if not layer:
        return layer
    low_layer = _ascii_lower(layer)
    has_paren = "(" in layer
    has_var = has_paren and "var(" in low_layer
    close_map = _build_paren_close_map(layer) if has_paren else {}
    allow_var_wrap = (
        wrap_var_color
        and has_var
        and (in_color_var_fallback or not _layer_has_explicit_color(low_layer, close_map))
    )
    non_var_tokens = 2 if in_color_var_fallback else 0
    out: list[str] = []
    plain_start = 0
    n = len(layer)
    i = 0
    while i < n:
        ch = low_layer[i]
        if ch == " " or ch == "\t" or ch == "\n" or ch == "/":
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            j = i + 1
            while j < n and layer[j] != quote:
                if layer[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                j += 1
            if j < n:
                j += 1
            i = j
            continue
        if i == 0 or _is_shadow_token_boundary(low_layer[i - 1]):
            if ch == "v" and has_var and low_layer.startswith("var(", i):
                open_idx = i + 3
                close_idx = close_map.get(open_idx)
                if close_idx is None:
                    break
                if skip_tw_color_var:
                    inner = layer[open_idx + 1 : close_idx]
                    comma = inner.find(",")
                    if comma != -1:
                        var_name = _ascii_lower(inner[:comma].strip())
                        if var_name.startswith("--tw-") and var_name.endswith("-color"):
                            if plain_start < i:
                                out.append(layer[plain_start:i])
                            head = layer[i : open_idx + 1 + comma + 1]
                            fallback = inner[comma + 1 :]
                            transformed_fb = _transform_shadow_layer(
                                fallback,
                                transform_fn,
                                skip_tw_color_var=False,
                                wrap_var_color=wrap_var_color,
                                in_color_var_fallback=True,
                            )
                            out.append(f"{head}{transformed_fb})")
                            i = close_idx + 1
                            plain_start = i
                            continue
                if allow_var_wrap and non_var_tokens >= 2:
                    if plain_start < i:
                        out.append(layer[plain_start:i])
                    out.append(transform_fn(layer[i : close_idx + 1]))
                    i = close_idx + 1
                    plain_start = i
                    continue
            prefixes = _SHADOW_COLOR_FN_BY_FIRST.get(ch) if has_paren else None
            if prefixes is not None:
                matched_fn = False
                for prefix in prefixes:
                    if low_layer.startswith(prefix, i):
                        open_idx = i + len(prefix) - 1
                        close_idx = close_map.get(open_idx)
                        if close_idx is None:
                            if plain_start == 0:
                                return layer
                            out.append(layer[plain_start:])
                            return "".join(out)
                        if plain_start < i:
                            out.append(layer[plain_start:i])
                        out.append(transform_fn(layer[i : close_idx + 1]))
                        i = close_idx + 1
                        plain_start = i
                        matched_fn = True
                        break
                if matched_fn:
                    continue
            if ch == "#":
                j = i + 1
                while j < n and low_layer[j].isalnum():
                    j += 1
                tok = layer[i:j]
                if _is_hex_color_token(tok):
                    if plain_start < i:
                        out.append(layer[plain_start:i])
                    out.append(transform_fn(tok))
                    plain_start = j
                else:
                    non_var_tokens += 1
                i = j
                continue
            if ch.isalpha():
                j = i + 1
                while j < n and (low_layer[j].isalnum() or low_layer[j] in ("-", "_")):
                    j += 1
                if j < n and low_layer[j] == "(":
                    close_idx = close_map.get(j)
                    if close_idx is not None:
                        i = close_idx + 1
                        non_var_tokens += 1
                        continue
                elif _is_shadow_named_color(low_layer[i:j]):
                    if plain_start < i:
                        out.append(layer[plain_start:i])
                    out.append(transform_fn(layer[i:j]))
                    plain_start = j
                    i = j
                    continue
                non_var_tokens += 1
                i = j
                continue
            if ch.isdigit() or ch in ("+", "-", "."):
                j = i + 1
                while j < n and (low_layer[j].isalnum() or low_layer[j] in (".", "%", "-")):
                    j += 1
                non_var_tokens += 1
                i = j
                continue
        i += 1
    if plain_start == 0:
        return layer
    if plain_start < n:
        out.append(layer[plain_start:])
    return "".join(out)


def _transform_shadow_colors(
    shadow_value: str,
    transform_fn: Callable[[str], str],
    *,
    skip_tw_color_var: bool,
    wrap_var_color: bool,
) -> str:
    if "," not in shadow_value:
        return _transform_shadow_layer(
            shadow_value,
            transform_fn,
            skip_tw_color_var=skip_tw_color_var,
            wrap_var_color=wrap_var_color,
        )
    layers = _split_top_level_commas_with_seps(shadow_value)
    return "".join(
        _transform_shadow_layer(
            layer,
            transform_fn,
            skip_tw_color_var=skip_tw_color_var,
            wrap_var_color=wrap_var_color,
        )
        + sep
        for layer, sep in layers
    )


def has_oklab_from_var(expr: str) -> bool:
    """Return ``True`` if ``expr`` contains ``var(...)`` anywhere inside ``oklab(from ...)``."""
    low = _ascii_lower(expr)
    needle = "oklab(from "
    pos = low.find(needle)
    if pos == -1:
        return False
    var_pos = low.find("var(", pos + 5)
    if var_pos == -1:
        return False
    close_map = _build_paren_close_map(low)
    while pos != -1:
        open_idx = pos + 5
        close_idx = close_map.get(open_idx)
        if var_pos <= open_idx:
            var_pos = low.find("var(", open_idx + 1)
            if var_pos == -1:
                return False
        if close_idx is not None and var_pos < close_idx:
            return True
        pos = low.find(needle, pos + len(needle))
    return False


def apply_shadow_opacity(shadow_value: str, pct: str) -> str:
    """Rewrite color stops in a shadow definition with ``oklab(from <color> l a b / <pct>)``."""
    return _transform_shadow_colors(
        shadow_value,
        lambda color: f"oklab(from {color} l a b / {pct})",
        skip_tw_color_var=True,
        wrap_var_color=True,
    )


def normalize_shadow_var_refs(shadow_value: str, color_var: str) -> str:
    """Wrap literal shadow colors in ``var(<color_var>, <color>)`` using balanced parens."""
    return _transform_shadow_colors(
        shadow_value,
        lambda color: f"var({color_var}, {color})",
        skip_tw_color_var=True,
        wrap_var_color=True,
    )


def parse_modifier_opacity_pct(modifier: str) -> tuple[str, str] | None:
    """Return ``(opacity_raw, normalized_pct)`` for a shadow alpha modifier, or ``None``."""
    opacity_raw = normalize_opacity_modifier(modifier)
    if opacity_raw is None:
        return None
    try:
        pct = format_opacity(opacity_raw)
    except CompileError:
        return None
    return (opacity_raw, pct)


__all__ = [
    "BACKDROP_FILTER_CHAIN",
    "BOX_SHADOW_STACK",
    "COLOR_MIX_SUPPORTS",
    "FILTER_CHAIN",
    "GRADIENT_DIR_MAP",
    "GRADIENT_HUE_MODES",
    "GRADIENT_SPACES",
    "LINEAR_GRADIENT_SUPPORTS",
    "TRANSFORM_CHAIN",
    "SubRule",
    "UtilityResult",
    "apply_opacity",
    "apply_shadow_opacity",
    "extract_utility_property_refs",
    "format_gradient_space",
    "has_oklab_from_var",
    "is_angle_like",
    "is_canonical_nonneg_int",
    "is_color_like",
    "is_image_like",
    "is_length_like",
    "is_literal_angle",
    "is_nonneg_int",
    "is_nonneg_number",
    "is_percentage",
    "is_plain_multi_layer_size",
    "is_pos_int",
    "is_position_like",
    "is_shadow_like",
    "is_signed_number",
    "is_size_like",
    "is_time_like",
    "is_valid_css_ident",
    "is_valid_css_var_name",
    "is_weight_number",
    "make_result",
    "negate_expr",
    "normalize_opacity_modifier",
    "normalize_shadow_var_refs",
    "parse_fraction_expr",
    "parse_length_px",
    "parse_modifier_opacity_pct",
    "parse_raw_ratio",
    "record_emittable_var_refs",
    "resolve_color",
    "resolve_line_height_modifier",
    "resolve_spacing",
    "split_top_level_commas",
    "wrap_drop_shadow_layers",
]
