"""All 315 Tailwind CSS v4.3.5 functional utility roots (245 positive + 70 negative)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import TypeAlias

from pywind.theme import Theme
from pywind.utilities.helpers import (
    BACKDROP_FILTER_CHAIN,
    BOX_SHADOW_STACK,
    FILTER_CHAIN,
    GRADIENT_DIR_MAP,
    GRADIENT_SPACES,
    LINEAR_GRADIENT_SUPPORTS,
    TRANSFORM_CHAIN,
    SubRule,
    UtilityResult,
    _split_top_level_commas_strict,
    apply_opacity,
    apply_shadow_opacity,
    format_gradient_space,
    has_oklab_from_var,
    is_canonical_nonneg_int,
    is_color_like,
    is_image_like,
    is_length_like,
    is_literal_angle,
    is_nonneg_int,
    is_nonneg_number,
    is_percentage,
    is_plain_multi_layer_size,
    is_pos_int,
    is_position_like,
    is_shadow_like,
    is_size_like,
    is_valid_css_ident,
    is_weight_number,
    make_result,
    normalize_shadow_var_refs,
    parse_fraction_expr,
    parse_modifier_opacity_pct,
    parse_raw_ratio,
    record_emittable_var_refs,
    resolve_color,
    resolve_line_height_modifier,
    resolve_spacing,
    split_top_level_commas,
    wrap_drop_shadow_layers,
)
from pywind.utilities.parser import ParsedCandidate

_ANIMATION_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*", re.ASCII)
_LAB_FROM_SUPPORTS = "@supports (color: lab(from red l a b))"

FunctionalHandler: TypeAlias = Callable[
    [ParsedCandidate, str, str | None, Theme],
    UtilityResult | None,
]

NEGATABLE_ROOTS: frozenset[str] = frozenset(
    {
        "backdrop-hue-rotate",
        "bg-conic",
        "bg-linear",
        "bottom",
        "col",
        "col-end",
        "col-start",
        "end",
        "hue-rotate",
        "indent",
        "inset",
        "inset-be",
        "inset-bs",
        "inset-e",
        "inset-s",
        "inset-x",
        "inset-y",
        "left",
        "m",
        "mask-conic",
        "mask-linear",
        "mb",
        "mbe",
        "mbs",
        "me",
        "ml",
        "mr",
        "ms",
        "mt",
        "mx",
        "my",
        "order",
        "outline-offset",
        "right",
        "rotate",
        "rotate-x",
        "rotate-y",
        "rotate-z",
        "row",
        "row-end",
        "row-start",
        "scale",
        "scale-x",
        "scale-y",
        "scale-z",
        "scroll-m",
        "scroll-mb",
        "scroll-mbe",
        "scroll-mbs",
        "scroll-me",
        "scroll-ml",
        "scroll-mr",
        "scroll-ms",
        "scroll-mt",
        "scroll-mx",
        "scroll-my",
        "skew",
        "skew-x",
        "skew-y",
        "space-x",
        "space-y",
        "start",
        "top",
        "tracking",
        "translate",
        "translate-x",
        "translate-y",
        "translate-z",
        "underline-offset",
        "z",
    }
)

_CHILD_SEL = ":where(& > :not(:last-child))"
_ORIGIN_MAP: dict[str, str] = {
    "center": "center",
    "top": "top",
    "top-right": "top right",
    "right": "right",
    "bottom-right": "bottom right",
    "bottom": "bottom",
    "bottom-left": "bottom left",
    "left": "left",
    "top-left": "top left",
}
_POSITION_AT_MAP: dict[str, str] = {
    "center": "center",
    "top": "top",
    "bottom": "bottom",
    "left": "left",
    "right": "right",
    "top-left": "top left",
    "top-right": "top right",
    "bottom-left": "bottom left",
    "bottom-right": "bottom right",
    "left-top": "left top",
    "right-top": "right top",
    "left-bottom": "left bottom",
    "right-bottom": "right bottom",
}
_RADIUS_KEYWORDS: dict[str, str] = {
    "none": "0px",
    "full": "calc(infinity * 1px)",
}
_MASK_LINEAR_BASE = (
    ("mask-image", "var(--tw-mask-linear), var(--tw-mask-radial), var(--tw-mask-conic)"),
    ("mask-composite", "intersect"),
    (
        "--tw-mask-linear",
        "var(--tw-mask-left), var(--tw-mask-right), var(--tw-mask-bottom), var(--tw-mask-top)",
    ),
)
_GRADIENT_FROM_TO_STOPS = (
    "var(--tw-gradient-via-stops, var(--tw-gradient-position), "
    "var(--tw-gradient-from) var(--tw-gradient-from-position), "
    "var(--tw-gradient-to) var(--tw-gradient-to-position))"
)
_GRADIENT_VIA_STOPS = (
    "var(--tw-gradient-position), "
    "var(--tw-gradient-from) var(--tw-gradient-from-position), "
    "var(--tw-gradient-via) var(--tw-gradient-via-position), "
    "var(--tw-gradient-to) var(--tw-gradient-to-position)"
)
_MASK_LINEAR_STOPS = (
    "var(--tw-mask-linear-position), "
    "var(--tw-mask-linear-from-color) var(--tw-mask-linear-from-position), "
    "var(--tw-mask-linear-to-color) var(--tw-mask-linear-to-position)"
)
_MASK_RADIAL_STOPS = (
    "var(--tw-mask-radial-shape) var(--tw-mask-radial-size) at var(--tw-mask-radial-position), "
    "var(--tw-mask-radial-from-color) var(--tw-mask-radial-from-position), "
    "var(--tw-mask-radial-to-color) var(--tw-mask-radial-to-position)"
)
_MASK_CONIC_STOPS = (
    "from var(--tw-mask-conic-position), "
    "var(--tw-mask-conic-from-color) var(--tw-mask-conic-from-position), "
    "var(--tw-mask-conic-to-color) var(--tw-mask-conic-to-position)"
)
_TRANSITION_ALL = "all"
_TRANSITION_DEFAULT = (
    "color, background-color, border-color, outline-color, text-decoration-color, fill, stroke, "
    "--tw-gradient-from, --tw-gradient-via, --tw-gradient-to, opacity, box-shadow, transform, "
    "translate, scale, rotate, filter, -webkit-backdrop-filter, backdrop-filter, display, "
    "content-visibility, overlay, pointer-events"
)
_TRANSITION_MAP: dict[str, str] = {
    "all": _TRANSITION_ALL,
    "colors": (
        "color, background-color, border-color, outline-color, text-decoration-color, "
        "fill, stroke, --tw-gradient-from, --tw-gradient-via, --tw-gradient-to"
    ),
    "opacity": "opacity",
    "shadow": "box-shadow",
    "transform": "transform, translate, scale, rotate",
}


def _resolve_arb_or_var(
    candidate: ParsedCandidate,
    theme: Theme,
    used_vars: set[str],
    *,
    allowed_types: tuple[str | None, ...] | None = None,
) -> str | None:
    if candidate.css_var is not None:
        if allowed_types is not None and candidate.arbitrary_type not in allowed_types:
            return None
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        return expr
    if candidate.arbitrary_value is not None:
        if allowed_types is not None and candidate.arbitrary_type not in allowed_types:
            return None
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        record_emittable_var_refs(arb, theme, used_vars)
        return arb
    return None


def _make_spacing_handler(
    props: tuple[str, ...],
    *,
    allow_fraction: bool = False,
    allow_auto: bool = False,
    allow_full: bool = False,
    allow_screen: str | None = None,
    allow_container: bool = False,
    allow_px: bool = True,
) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        used_vars: set[str] = set()
        resolved = resolve_spacing(
            value,
            candidate,
            theme,
            used_vars,
            negative=candidate.negative,
            allow_fraction=allow_fraction,
            allow_auto=allow_auto,
            allow_full=allow_full,
            allow_screen=allow_screen,
            allow_container=allow_container,
            allow_px=allow_px,
        )
        if resolved is None:
            return None
        expr, consumed_mod = resolved
        if candidate.modifier is not None and not consumed_mod:
            return None
        return make_result(tuple((prop, expr) for prop in props), used_vars=used_vars)

    return handler


def _make_space_handler(axis: str) -> FunctionalHandler:
    rev_var = f"--tw-space-{axis}-reverse"
    start_prop = "margin-inline-start" if axis == "x" else "margin-block-start"
    end_prop = "margin-inline-end" if axis == "x" else "margin-block-end"

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None:
            return None
        used_vars: set[str] = set()
        resolved = resolve_spacing(
            value,
            candidate,
            theme,
            used_vars,
            negative=candidate.negative,
            allow_fraction=False,
        )
        if resolved is None:
            return None
        expr, _ = resolved
        return make_result(
            (
                (rev_var, "0"),
                (start_prop, f"calc({expr} * var({rev_var}))"),
                (end_prop, f"calc({expr} * calc(1 - var({rev_var})))"),
            ),
            selector_template=_CHILD_SEL,
            used_vars=used_vars,
        )

    return handler


def _make_color_handler(
    prop: str,
    *,
    selector_template: str = "&",
    extra_decls: tuple[tuple[str, str], ...] = (),
) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        return apply_opacity(
            prop,
            color_expr,
            candidate.modifier,
            theme,
            used_vars,
            selector_template=selector_template,
            extra_decls=extra_decls,
        )

    return handler


def _make_rounded_handler(props: tuple[str, ...]) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            expr = theme.get_value_expr("--radius", used_vars=used_vars)
            if expr is None:
                return None
        elif candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr_opt = _resolve_arb_or_var(
                candidate, theme, used_vars, allowed_types=(None, "length", "percentage")
            )
            if expr_opt is None:
                return None
            expr = expr_opt
        elif value in _RADIUS_KEYWORDS:
            expr = _RADIUS_KEYWORDS[value]
        elif value is not None:
            tok = theme.get_value_expr(f"--radius-{value}", used_vars=used_vars)
            if tok is None:
                return None
            expr = tok
        else:
            return None
        return make_result(tuple((p, expr) for p in props), used_vars=used_vars)

    return handler


def _make_border_handler(
    width_props: tuple[str, ...],
    style_props: tuple[str, ...],
    color_props: tuple[str, ...],
) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            if candidate.modifier is not None:
                return None
            decls = tuple((sp, "var(--tw-border-style)") for sp in style_props) + tuple(
                (wp, "1px") for wp in width_props
            )
            return make_result(decls)
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            arb = candidate.arbitrary_value
            if arb.startswith("--"):
                return None
            if hint == "length" or (hint is None and is_length_like(arb)):
                if candidate.modifier is not None:
                    return None
                record_emittable_var_refs(arb, theme, used_vars)
                decls = tuple((sp, "var(--tw-border-style)") for sp in style_props) + tuple(
                    (wp, arb) for wp in width_props
                )
                return make_result(decls, used_vars=used_vars)
            if hint in (None, "color"):
                color_expr = resolve_color(None, candidate, theme, used_vars)
                if color_expr is None:
                    return None
                return _apply_multi_prop_opacity(
                    color_props, color_expr, candidate.modifier, theme, used_vars
                )
            return None
        if candidate.css_var is not None:
            hint = candidate.arbitrary_type
            if hint == "length":
                if candidate.modifier is not None:
                    return None
                expr = f"var({candidate.css_var})"
                record_emittable_var_refs(expr, theme, used_vars)
                decls = tuple((sp, "var(--tw-border-style)") for sp in style_props) + tuple(
                    (wp, expr) for wp in width_props
                )
                return make_result(decls, used_vars=used_vars)
            if hint in (None, "color"):
                color_expr = resolve_color(None, candidate, theme, used_vars)
                if color_expr is None:
                    return None
                return _apply_multi_prop_opacity(
                    color_props, color_expr, candidate.modifier, theme, used_vars
                )
            return None
        if value is not None and is_nonneg_number(value):
            if candidate.modifier is not None:
                return None
            decls = tuple((sp, "var(--tw-border-style)") for sp in style_props) + tuple(
                (wp, f"{value}px") for wp in width_props
            )
            return make_result(decls)
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        return _apply_multi_prop_opacity(
            color_props, color_expr, candidate.modifier, theme, used_vars
        )

    return handler


def _apply_multi_prop_opacity(
    props: tuple[str, ...],
    color_expr: str,
    modifier: str | None,
    theme: Theme,
    used_vars: set[str],
    *,
    selector_template: str = "&",
) -> UtilityResult | None:
    if len(props) == 1:
        return apply_opacity(
            props[0],
            color_expr,
            modifier,
            theme,
            used_vars,
            selector_template=selector_template,
        )
    first = apply_opacity(props[0], color_expr, modifier, theme, used_vars)
    if first is None:
        return None
    primary_val = first.declarations[0][1]
    decls = tuple((p, primary_val) for p in props)
    sub_rules: tuple[SubRule, ...] = ()
    if first.sub_rules:
        modern_val = first.sub_rules[0].declarations[0][1]
        sub_rules = (
            SubRule(
                declarations=tuple((p, modern_val) for p in props),
                wrappers=first.sub_rules[0].wrappers,
            ),
        )
    return make_result(
        decls,
        selector_template=selector_template,
        sub_rules=sub_rules,
        used_vars=first.used_vars,
    )


def _make_divide_axis_handler(axis: str) -> FunctionalHandler:
    rev_var = f"--tw-divide-{axis}-reverse"

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            width = "1px"
        elif candidate.arbitrary_value is not None or candidate.css_var is not None:
            w = _resolve_arb_or_var(candidate, theme, used_vars, allowed_types=(None, "length"))
            if w is None or (
                candidate.css_var is None
                and candidate.arbitrary_type is None
                and not is_length_like(w)
                and not w.lower().startswith("var(")
            ):
                return None
            width = w
        elif value is not None and is_nonneg_number(value):
            width = f"{value}px"
        else:
            return None
        decls: tuple[tuple[str, str], ...]
        if axis == "x":
            decls = (
                (rev_var, "0"),
                ("border-inline-style", "var(--tw-border-style)"),
                ("border-inline-start-width", f"calc({width} * var({rev_var}))"),
                ("border-inline-end-width", f"calc({width} * calc(1 - var({rev_var})))"),
            )
        else:
            decls = (
                (rev_var, "0"),
                ("border-bottom-style", "var(--tw-border-style)"),
                ("border-top-style", "var(--tw-border-style)"),
                ("border-top-width", f"calc({width} * var({rev_var}))"),
                ("border-bottom-width", f"calc({width} * calc(1 - var({rev_var})))"),
            )
        return make_result(decls, selector_template=_CHILD_SEL, used_vars=used_vars)

    return handler


def _handle_z(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "integer", "number")
        )
        if expr is None:
            return None
        return make_result(
            (("z-index", f"calc({expr} * -1)" if candidate.negative else expr),),
            used_vars=used_vars,
        )
    if value == "auto" and not candidate.negative:
        return make_result((("z-index", "auto"),))
    if value is not None and is_nonneg_int(value):
        val = f"calc({value} * -1)" if candidate.negative else value
        return make_result((("z-index", val),))
    return None


def _handle_order(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "integer", "number")
        )
        if expr is None:
            return None
        return make_result(
            (("order", f"calc({expr} * -1)" if candidate.negative else expr),),
            used_vars=used_vars,
        )
    if not candidate.negative:
        if value == "first":
            return make_result((("order", "-9999"),))
        if value == "last":
            return make_result((("order", "9999"),))
        if value == "none":
            return make_result((("order", "0"),))
    if value is not None and is_nonneg_int(value):
        val = f"calc({value} * -1)" if candidate.negative else value
        return make_result((("order", val),))
    return None


def _handle_columns(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        return make_result((("columns", expr),), used_vars=used_vars) if expr else None
    if value == "auto":
        return make_result((("columns", "auto"),))
    if value is not None and is_nonneg_int(value):
        return make_result((("columns", value),))
    if value is not None:
        tok = theme.get_value_expr(f"--container-{value}", used_vars=used_vars)
        if tok is not None:
            return make_result((("columns", tok),), used_vars=used_vars)
    return None


def _handle_aspect(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        if candidate.modifier is not None:
            return None
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        return make_result((("aspect-ratio", expr),), used_vars=used_vars) if expr else None
    if candidate.modifier is not None:
        ratio = parse_raw_ratio(value, candidate.modifier)
        if ratio is None:
            return None
        return make_result((("aspect-ratio", ratio),))
    if value == "auto":
        return make_result((("aspect-ratio", "auto"),))
    if value == "square":
        return make_result((("aspect-ratio", "1 / 1"),))
    if value is not None:
        tok = theme.get_value_expr(f"--aspect-{value}", used_vars=used_vars)
        if tok is not None:
            return make_result((("aspect-ratio", tok),), used_vars=used_vars)
    return None


def _handle_max_w_screen(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative or value is None:
        return None
    used_vars: set[str] = set()
    bp = theme.get_value_expr(f"--breakpoint-{value}", used_vars=used_vars)
    if bp is None:
        return None
    return make_result((("max-width", bp),), used_vars=used_vars)


def _handle_max_w(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if value == "prose" and candidate.modifier is None:
        prose = theme.get_value_expr("--max-width-prose", used_vars=used_vars)
        if prose is not None:
            return make_result((("max-width", prose),), used_vars=used_vars)
    if value == "screen" and candidate.modifier is None:
        return make_result((("max-width", "100vw"),))
    resolved = resolve_spacing(
        value,
        candidate,
        theme,
        used_vars,
        negative=False,
        allow_fraction=True,
        allow_container=True,
        allow_full=True,
    )
    if resolved is None:
        return None
    expr, consumed_mod = resolved
    if candidate.modifier is not None and not consumed_mod:
        return None
    return make_result((("max-width", expr),), used_vars=used_vars)


def _handle_flex(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        if candidate.modifier is not None:
            return None
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        return make_result((("flex", expr),), used_vars=used_vars) if expr else None
    if candidate.modifier is not None:
        frac = parse_fraction_expr(value, candidate.modifier)
        if frac is None:
            return None
        return make_result((("flex", frac),))
    if value is not None and is_nonneg_number(value):
        return make_result((("flex", value),))
    return None


def _make_grow_shrink_handler(prop: str) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            return make_result(((prop, "1"),))
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(
                candidate, theme, used_vars, allowed_types=(None, "number", "integer")
            )
            return make_result(((prop, expr),), used_vars=used_vars) if expr else None
        if value is not None and is_nonneg_number(value):
            return make_result(((prop, value),))
        return None

    return handler


def _make_grid_template_handler(prop: str) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(candidate, theme, used_vars)
            return make_result(((prop, expr),), used_vars=used_vars) if expr else None
        if value == "none":
            return make_result(((prop, "none"),))
        if value == "subgrid":
            return make_result(((prop, "subgrid"),))
        if value is not None and is_pos_int(value):
            return make_result(((prop, f"repeat({value}, minmax(0, 1fr))"),))
        return None

    return handler


def _make_grid_line_handler(prop: str) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(candidate, theme, used_vars)
            if expr is None:
                return None
            val = f"calc({expr} * -1)" if candidate.negative else expr
            return make_result(((prop, val),), used_vars=used_vars)
        if value == "auto" and not candidate.negative:
            return make_result(((prop, "auto"),))
        if value is not None and is_nonneg_int(value):
            val = f"calc({value} * -1)" if candidate.negative else value
            return make_result(((prop, val),))
        return None

    return handler


def _make_grid_span_handler(prop: str) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(candidate, theme, used_vars)
            if expr is None:
                return None
            return make_result(((prop, f"span {expr} / span {expr}"),), used_vars=used_vars)
        if value == "full":
            return make_result(((prop, "1 / -1"),))
        if value is not None and is_pos_int(value):
            return make_result(((prop, f"span {value} / span {value}"),))
        return None

    return handler


def _make_auto_grid_handler(prop: str) -> FunctionalHandler:
    keywords = {"auto": "auto", "min": "min-content", "max": "max-content", "fr": "minmax(0, 1fr)"}

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        if value in keywords:
            return make_result(((prop, keywords[value]),))
        used_vars: set[str] = set()
        resolved = resolve_spacing(value, candidate, theme, used_vars, allow_fraction=False)
        if resolved is None:
            return None
        return make_result(((prop, resolved[0]),), used_vars=used_vars)

    return handler


def _handle_content(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative or value is not None:
        return None
    used_vars: set[str] = set()
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result(
        (("--tw-content", expr), ("content", "var(--tw-content)")), used_vars=used_vars
    )


def _handle_text(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if hint in ("length", "percentage", "absolute-size", "relative-size") or (
            hint is None and is_length_like(arb)
        ):
            record_emittable_var_refs(arb, theme, used_vars)
            decls: list[tuple[str, str]] = [("font-size", arb)]
            if candidate.modifier is not None:
                lh = resolve_line_height_modifier(candidate.modifier, theme, used_vars)
                if lh is None:
                    return None
                decls.append(("line-height", lh))
            return make_result(tuple(decls), used_vars=used_vars)
        # Edge Case #7: unknown type hint (e.g. text-[shadow:...]) falls through to color.
        record_emittable_var_refs(arb, theme, used_vars)
        return apply_opacity("color", arb, candidate.modifier, theme, used_vars)

    if candidate.css_var is not None:
        hint = candidate.arbitrary_type
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if hint in ("length", "percentage", "absolute-size", "relative-size"):
            decls = [("font-size", expr)]
            if candidate.modifier is not None:
                lh = resolve_line_height_modifier(candidate.modifier, theme, used_vars)
                if lh is None:
                    return None
                decls.append(("line-height", lh))
            return make_result(tuple(decls), used_vars=used_vars)
        return apply_opacity("color", expr, candidate.modifier, theme, used_vars)

    if value is None:
        return None
    text_expr = theme.get_value_expr(f"--text-{value}", used_vars=used_vars)
    if text_expr is not None:
        decls = [("font-size", text_expr)]
        if candidate.modifier is not None:
            lh = resolve_line_height_modifier(candidate.modifier, theme, used_vars)
            if lh is None:
                return None
            decls.append(("line-height", lh))
        else:
            lh_tok = theme.get_value_expr(f"--text-{value}--line-height", used_vars=used_vars)
            if lh_tok is not None:
                decls.append(("line-height", f"var(--tw-leading, {lh_tok})"))
        ls_tok = theme.get_value_expr(f"--text-{value}--letter-spacing", used_vars=used_vars)
        if ls_tok is not None:
            decls.append(("letter-spacing", f"var(--tw-tracking, {ls_tok})"))
        fw_tok = theme.get_value_expr(f"--text-{value}--font-weight", used_vars=used_vars)
        if fw_tok is not None:
            decls.append(("font-weight", f"var(--tw-font-weight, {fw_tok})"))
        return make_result(tuple(decls), used_vars=used_vars)

    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("color", color_expr, candidate.modifier, theme, used_vars)


def _handle_leading(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "length", "number", "percentage")
        )
        if expr is None:
            return None
        return make_result((("--tw-leading", expr), ("line-height", expr)), used_vars=used_vars)
    if value == "none":
        return make_result((("--tw-leading", "1"), ("line-height", "1")))
    if value is not None:
        tok = theme.get_value_expr(f"--leading-{value}", used_vars=used_vars)
        if tok is not None:
            return make_result((("--tw-leading", tok), ("line-height", tok)), used_vars=used_vars)
    resolved = resolve_spacing(value, candidate, theme, used_vars, allow_fraction=False)
    if resolved is None:
        return None
    expr = resolved[0]
    return make_result((("--tw-leading", expr), ("line-height", expr)), used_vars=used_vars)


def _handle_tracking(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars, allowed_types=(None, "length"))
        if expr is None:
            return None
        val = f"calc({expr} * -1)" if candidate.negative else expr
        return make_result((("--tw-tracking", val), ("letter-spacing", val)), used_vars=used_vars)
    if value is None:
        return None
    tok = theme.get_value_expr(f"--tracking-{value}", used_vars=used_vars)
    if tok is None:
        return None
    val = f"calc({tok} * -1)" if candidate.negative else tok
    return make_result((("--tw-tracking", val), ("letter-spacing", val)), used_vars=used_vars)


def _handle_line_clamp(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if value == "none":
        return make_result(
            (
                ("overflow", "visible"),
                ("display", "block"),
                ("-webkit-box-orient", "horizontal"),
                ("-webkit-line-clamp", "none"),
            )
        )
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "integer", "number")
        )
        if expr is None:
            return None
    elif value is not None and is_nonneg_int(value):
        expr = value
    else:
        return None
    return make_result(
        (
            ("overflow", "hidden"),
            ("display", "-webkit-box"),
            ("-webkit-box-orient", "vertical"),
            ("-webkit-line-clamp", expr),
        ),
        used_vars=used_vars,
    )


def _handle_font(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        record_emittable_var_refs(arb, theme, used_vars)
        if hint in ("weight", "number") or (hint is None and is_weight_number(arb)):
            return make_result(
                (("--tw-font-weight", arb), ("font-weight", arb)), used_vars=used_vars
            )
        if hint in (None, "family-name", "generic-name"):
            return make_result((("font-family", arb),), used_vars=used_vars)
        return None
    if candidate.css_var is not None:
        hint = candidate.arbitrary_type
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if hint in ("weight", "number"):
            return make_result(
                (("--tw-font-weight", expr), ("font-weight", expr)), used_vars=used_vars
            )
        if hint in (None, "family-name", "generic-name"):
            return make_result((("font-family", expr),), used_vars=used_vars)
        return None
    if value is None:
        return None
    ff = theme.get_value_expr(f"--font-{value}", used_vars=used_vars)
    if ff is not None:
        decls: list[tuple[str, str]] = [("font-family", ff)]
        feat = theme.get_value_expr(f"--font-{value}--font-feature-settings", used_vars=used_vars)
        if feat is not None:
            decls.append(("font-feature-settings", feat))
        var_s = theme.get_value_expr(
            f"--font-{value}--font-variation-settings", used_vars=used_vars
        )
        if var_s is not None:
            decls.append(("font-variation-settings", var_s))
        return make_result(tuple(decls), used_vars=used_vars)
    fw = theme.get_value_expr(f"--font-weight-{value}", used_vars=used_vars)
    if fw is not None:
        return make_result((("--tw-font-weight", fw), ("font-weight", fw)), used_vars=used_vars)
    return None


def _handle_font_stretch(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        return make_result((("font-stretch", expr),), used_vars=used_vars) if expr else None
    if value is not None and is_percentage(value):
        return make_result((("font-stretch", value),))
    return None


def _handle_decoration(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if hint == "length" or (hint is None and is_length_like(arb)):
            if candidate.modifier is not None:
                return None
            record_emittable_var_refs(arb, theme, used_vars)
            return make_result((("text-decoration-thickness", arb),), used_vars=used_vars)
        if hint in (None, "color"):
            color_expr = resolve_color(None, candidate, theme, used_vars)
            if color_expr is None:
                return None
            return apply_opacity(
                "text-decoration-color", color_expr, candidate.modifier, theme, used_vars
            )
        return None
    if candidate.css_var is not None:
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if candidate.arbitrary_type == "length":
            if candidate.modifier is not None:
                return None
            return make_result((("text-decoration-thickness", expr),), used_vars=used_vars)
        if candidate.arbitrary_type in (None, "color"):
            return apply_opacity(
                "text-decoration-color",
                expr,
                candidate.modifier,
                theme,
                used_vars,
            )
        return None
    if value is not None and is_nonneg_number(value):
        if candidate.modifier is not None:
            return None
        return make_result((("text-decoration-thickness", f"{value}px"),))
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("text-decoration-color", color_expr, candidate.modifier, theme, used_vars)


def _handle_underline_offset(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "length", "percentage")
        )
        if expr is None:
            return None
        val = f"calc({expr} * -1)" if candidate.negative else expr
        return make_result((("text-underline-offset", val),), used_vars=used_vars)
    if value == "auto" and not candidate.negative:
        return make_result((("text-underline-offset", "auto"),))
    if value is not None and is_nonneg_number(value):
        val = f"calc({value}px * -1)" if candidate.negative else f"{value}px"
        return make_result((("text-underline-offset", val),))
    return None


def _handle_list(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if value in ("none", "disc", "decimal"):
        return make_result((("list-style-type", value),))
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    return make_result((("list-style-type", expr),), used_vars=used_vars) if expr else None


def _handle_list_image(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    if value == "none":
        return make_result((("list-style-image", "none"),))
    used_vars: set[str] = set()
    expr = _resolve_arb_or_var(candidate, theme, used_vars, allowed_types=(None, "image", "url"))
    return make_result((("list-style-image", expr),), used_vars=used_vars) if expr else None


def _handle_tab(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "integer", "number", "length")
        )
        return make_result((("tab-size", expr),), used_vars=used_vars) if expr else None
    if value is not None and is_nonneg_int(value):
        return make_result((("tab-size", value),))
    return None


def _make_simple_arb_handler(
    prop: str,
    *,
    keywords: Mapping[str, str] | None = None,
    allowed_types: tuple[str | None, ...] | None = None,
) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        if keywords is not None and value is not None and value in keywords:
            return make_result(((prop, keywords[value]),))
        used_vars: set[str] = set()
        expr = _resolve_arb_or_var(candidate, theme, used_vars, allowed_types=allowed_types)
        return make_result(((prop, expr),), used_vars=used_vars) if expr else None

    return handler


def _handle_bg(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        record_emittable_var_refs(arb, theme, used_vars)
        if hint in ("image", "url") or (hint is None and is_image_like(arb)):
            if candidate.modifier is not None:
                return None
            return make_result((("background-image", arb),), used_vars=used_vars)
        if hint in ("size", "bg-size", "length", "percentage") or (
            hint is None and is_plain_multi_layer_size(arb)
        ):
            if candidate.modifier is not None:
                return None
            return make_result((("background-size", arb),), used_vars=used_vars)
        if hint in ("position", "bg-position") or (
            hint is None and is_position_like(arb) and not is_color_like(arb)
        ):
            if candidate.modifier is not None:
                return None
            return make_result((("background-position", arb),), used_vars=used_vars)
        if hint is None and is_size_like(arb) and not is_color_like(arb):
            if candidate.modifier is not None:
                return None
            return make_result((("background-size", arb),), used_vars=used_vars)
        if hint in (None, "color"):
            color_expr = resolve_color(None, candidate, theme, used_vars)
            if color_expr is None:
                return None
            return apply_opacity(
                "background-color", color_expr, candidate.modifier, theme, used_vars
            )
        return None
    if candidate.css_var is not None:
        hint = candidate.arbitrary_type
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if hint in ("image", "url"):
            if candidate.modifier is not None:
                return None
            return make_result((("background-image", expr),), used_vars=used_vars)
        if hint in ("size", "bg-size", "length", "percentage"):
            if candidate.modifier is not None:
                return None
            return make_result((("background-size", expr),), used_vars=used_vars)
        if hint in ("position", "bg-position"):
            if candidate.modifier is not None:
                return None
            return make_result((("background-position", expr),), used_vars=used_vars)
        if hint in (None, "color"):
            return apply_opacity("background-color", expr, candidate.modifier, theme, used_vars)
        return None
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("background-color", color_expr, candidate.modifier, theme, used_vars)


def _handle_bg_linear(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    used_vars: set[str] = set()
    mod = candidate.modifier
    if mod is not None and mod not in GRADIENT_SPACES:
        return None
    if value in GRADIENT_DIR_MAP and not candidate.negative:
        base_pos = GRADIENT_DIR_MAP[value]
    elif value is not None and is_canonical_nonneg_int(value):
        base_pos = f"calc({value}deg * -1)" if candidate.negative else f"{value}deg"
    elif candidate.arbitrary_value is not None or candidate.css_var is not None:
        if mod is not None:
            return None
        if candidate.negative and not (
            candidate.css_var is None
            and candidate.arbitrary_type in (None, "angle")
            and candidate.arbitrary_value is not None
            and is_literal_angle(candidate.arbitrary_value)
        ):
            return None
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        base_pos = f"calc({expr} * -1)" if candidate.negative else expr
        return make_result(
            (
                ("--tw-gradient-position", base_pos),
                ("background-image", f"linear-gradient(var(--tw-gradient-stops, {base_pos}))"),
            ),
            used_vars=used_vars,
        )
    else:
        return None

    if mod is not None:
        formatted_space = format_gradient_space(mod)
        return make_result(
            (
                ("--tw-gradient-position", base_pos),
                ("background-image", "linear-gradient(var(--tw-gradient-stops))"),
            ),
            sub_rules=(
                SubRule(
                    declarations=(("--tw-gradient-position", f"{base_pos} {formatted_space}"),),
                    wrappers=(LINEAR_GRADIENT_SUPPORTS,),
                ),
            ),
            used_vars=used_vars,
        )
    return make_result(
        (
            ("--tw-gradient-position", base_pos),
            ("background-image", "linear-gradient(var(--tw-gradient-stops))"),
        ),
        sub_rules=(
            SubRule(
                declarations=(("--tw-gradient-position", f"{base_pos} in oklab"),),
                wrappers=(LINEAR_GRADIENT_SUPPORTS,),
            ),
        ),
        used_vars=used_vars,
    )


def _handle_bg_radial(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    mod = candidate.modifier
    if mod is not None and mod not in GRADIENT_SPACES:
        return None
    if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
        pos = format_gradient_space(mod) if mod is not None else "in oklab"
        return make_result(
            (
                ("--tw-gradient-position", pos),
                ("background-image", "radial-gradient(var(--tw-gradient-stops))"),
            )
        )
    if mod is not None:
        return None
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result(
        (
            ("--tw-gradient-position", expr),
            ("background-image", f"radial-gradient(var(--tw-gradient-stops, {expr}))"),
        ),
        used_vars=used_vars,
    )


def _handle_bg_conic(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    used_vars: set[str] = set()
    mod = candidate.modifier
    if mod is not None and mod not in GRADIENT_SPACES:
        return None
    space = format_gradient_space(mod) if mod is not None else "in oklab"
    if (
        value is None
        and not candidate.negative
        and candidate.arbitrary_value is None
        and candidate.css_var is None
    ):
        return make_result(
            (
                ("--tw-gradient-position", space),
                ("background-image", "conic-gradient(var(--tw-gradient-stops))"),
            )
        )
    if value is not None and is_canonical_nonneg_int(value):
        angle = f"calc({value}deg * -1)" if candidate.negative else f"{value}deg"
        return make_result(
            (
                ("--tw-gradient-position", f"from {angle} {space}"),
                ("background-image", "conic-gradient(var(--tw-gradient-stops))"),
            )
        )
    if mod is not None:
        return None
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result(
        (
            ("--tw-gradient-position", expr),
            ("background-image", f"conic-gradient(var(--tw-gradient-stops, {expr}))"),
        ),
        used_vars=used_vars,
    )


def _make_gradient_stop_handler(stop: str) -> FunctionalHandler:
    color_var = f"--tw-gradient-{stop}"
    pos_var = f"--tw-gradient-{stop}-position"

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            arb = candidate.arbitrary_value
            if arb.startswith("--"):
                return None
            if hint in ("length", "percentage") or (hint is None and is_length_like(arb)):
                if candidate.modifier is not None:
                    return None
                record_emittable_var_refs(arb, theme, used_vars)
                return make_result(((pos_var, arb),), used_vars=used_vars)
        if value is not None and is_percentage(value):
            if candidate.modifier is not None:
                return None
            return make_result(((pos_var, value),))
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        if stop == "via":
            extra: tuple[tuple[str, str], ...] = (
                ("--tw-gradient-via-stops", _GRADIENT_VIA_STOPS),
                ("--tw-gradient-stops", "var(--tw-gradient-via-stops)"),
            )
        else:
            extra = (("--tw-gradient-stops", _GRADIENT_FROM_TO_STOPS),)
        return apply_opacity(
            color_var, color_expr, candidate.modifier, theme, used_vars, extra_decls=extra
        )

    return handler


def _make_mask_edge_handler(edges: tuple[str, ...], end: str) -> FunctionalHandler:
    edge_decls = tuple(
        (
            f"--tw-mask-{edge}",
            f"linear-gradient(to {edge}, var(--tw-mask-{edge}-from-color) "
            f"var(--tw-mask-{edge}-from-position), var(--tw-mask-{edge}-to-color) "
            f"var(--tw-mask-{edge}-to-position))",
        )
        for edge in edges
    )

    def _interleave(prop_decls: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
        pairs: list[tuple[str, str]] = []
        for edge_decl, val_decl in zip(edge_decls, prop_decls, strict=True):
            pairs.append(edge_decl)
            pairs.append(val_decl)
        return tuple(pairs)

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            arb = candidate.arbitrary_value
            if arb.startswith("--"):
                return None
            if hint in ("length", "percentage") or (
                hint is None and (is_length_like(arb) or arb.lower().startswith("var("))
            ):
                if candidate.modifier is not None:
                    return None
                record_emittable_var_refs(arb, theme, used_vars)
                pos_decls = tuple((f"--tw-mask-{e}-{end}-position", arb) for e in edges)
                return make_result(
                    (*_MASK_LINEAR_BASE, *_interleave(pos_decls)), used_vars=used_vars
                )
        if value is not None and is_percentage(value):
            if candidate.modifier is not None:
                return None
            pos_decls = tuple((f"--tw-mask-{e}-{end}-position", value) for e in edges)
            return make_result((*_MASK_LINEAR_BASE, *_interleave(pos_decls)))
        if value is not None and is_nonneg_number(value):
            if candidate.modifier is not None:
                return None
            sp = theme.get_value_expr("--spacing", used_vars=used_vars)
            if sp is None:
                return None
            pos_decls = tuple(
                (f"--tw-mask-{e}-{end}-position", f"calc({sp} * {value})") for e in edges
            )
            return make_result((*_MASK_LINEAR_BASE, *_interleave(pos_decls)), used_vars=used_vars)
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        first_prop = f"--tw-mask-{edges[0]}-{end}-color"
        res = apply_opacity(first_prop, color_expr, candidate.modifier, theme, used_vars)
        if res is None:
            return None
        primary_col = res.declarations[0][1]
        col_decls = tuple((f"--tw-mask-{e}-{end}-color", primary_col) for e in edges)
        sub_rules: tuple[SubRule, ...] = ()
        if res.sub_rules:
            modern_col = res.sub_rules[0].declarations[0][1]
            sub_rules = (
                SubRule(
                    declarations=tuple((f"--tw-mask-{e}-{end}-color", modern_col) for e in edges),
                    wrappers=res.sub_rules[0].wrappers,
                ),
            )
        return make_result(
            (*_MASK_LINEAR_BASE, *_interleave(col_decls)),
            sub_rules=sub_rules,
            used_vars=res.used_vars,
        )

    return handler


def _make_mask_gradient_stop_handler(kind: str, end: str) -> FunctionalHandler:
    stops_var = f"--tw-mask-{kind}-stops"
    if kind == "linear":
        stops_val = _MASK_LINEAR_STOPS
        grad_fn = "linear-gradient(var(--tw-mask-linear-stops))"
    elif kind == "radial":
        stops_val = _MASK_RADIAL_STOPS
        grad_fn = "radial-gradient(var(--tw-mask-radial-stops))"
    else:
        stops_val = _MASK_CONIC_STOPS
        grad_fn = "conic-gradient(var(--tw-mask-conic-stops))"
    header = (
        ("mask-image", "var(--tw-mask-linear), var(--tw-mask-radial), var(--tw-mask-conic)"),
        ("mask-composite", "intersect"),
        (stops_var, stops_val),
        (f"--tw-mask-{kind}", grad_fn),
    )
    pos_var = f"--tw-mask-{kind}-{end}-position"
    col_var = f"--tw-mask-{kind}-{end}-color"

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            arb = candidate.arbitrary_value
            if arb.startswith("--"):
                return None
            if hint in ("length", "percentage") or (
                hint is None and (is_length_like(arb) or arb.lower().startswith("var("))
            ):
                if candidate.modifier is not None:
                    return None
                record_emittable_var_refs(arb, theme, used_vars)
                return make_result((*header, (pos_var, arb)), used_vars=used_vars)
        if value is not None and is_percentage(value):
            if candidate.modifier is not None:
                return None
            return make_result((*header, (pos_var, value)))
        if value is not None and is_nonneg_number(value):
            if candidate.modifier is not None:
                return None
            sp = theme.get_value_expr("--spacing", used_vars=used_vars)
            if sp is None:
                return None
            return make_result((*header, (pos_var, f"calc({sp} * {value})")), used_vars=used_vars)
        # Edge Case #11: mask-linear-to-r rejects "r" because resolve_color returns None.
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        return apply_opacity(
            col_var, color_expr, candidate.modifier, theme, used_vars, extra_decls=header
        )

    return handler


def _make_mask_angle_handler(kind: str) -> FunctionalHandler:
    grad_fn = (
        "linear-gradient(var(--tw-mask-linear-stops, var(--tw-mask-linear-position)))"
        if kind == "linear"
        else "conic-gradient(var(--tw-mask-conic-stops, var(--tw-mask-conic-position)))"
    )

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None:
            return None
        used_vars: set[str] = set()
        if value is not None and is_nonneg_number(value):
            pos = f"calc(1deg * -{value})" if candidate.negative else f"calc(1deg * {value})"
        elif candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(candidate, theme, used_vars)
            if expr is None:
                return None
            pos = f"calc({expr} * -1)" if candidate.negative else expr
        else:
            return None
        return make_result(
            (
                (
                    "mask-image",
                    "var(--tw-mask-linear), var(--tw-mask-radial), var(--tw-mask-conic)",
                ),
                ("mask-composite", "intersect"),
                (f"--tw-mask-{kind}", grad_fn),
                (f"--tw-mask-{kind}-position", pos),
            ),
            used_vars=used_vars,
        )

    return handler


def _handle_mask_radial(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative or value is not None:
        return None
    used_vars: set[str] = set()
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result(
        (
            ("mask-image", "var(--tw-mask-linear), var(--tw-mask-radial), var(--tw-mask-conic)"),
            ("mask-composite", "intersect"),
            (
                "--tw-mask-radial",
                "radial-gradient(var(--tw-mask-radial-stops, var(--tw-mask-radial-size)))",
            ),
            ("--tw-mask-radial-size", expr),
        ),
        used_vars=used_vars,
    )


def _handle_mask_radial_at(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    if value in _POSITION_AT_MAP:
        return make_result((("--tw-mask-radial-position", _POSITION_AT_MAP[value]),))
    used_vars: set[str] = set()
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result((("--tw-mask-radial-position", expr),), used_vars=used_vars)


def _handle_outline(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
        if candidate.modifier is not None:
            return None
        return make_result((("outline-style", "var(--tw-outline-style)"), ("outline-width", "1px")))
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if hint == "length" or (hint is None and is_length_like(arb)):
            if candidate.modifier is not None:
                return None
            record_emittable_var_refs(arb, theme, used_vars)
            return make_result(
                (("outline-style", "var(--tw-outline-style)"), ("outline-width", arb)),
                used_vars=used_vars,
            )
        if hint in (None, "color"):
            color_expr = resolve_color(None, candidate, theme, used_vars)
            if color_expr is None:
                return None
            return apply_opacity("outline-color", color_expr, candidate.modifier, theme, used_vars)
        return None
    if candidate.css_var is not None:
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if candidate.arbitrary_type == "length":
            if candidate.modifier is not None:
                return None
            return make_result(
                (
                    ("outline-style", "var(--tw-outline-style)"),
                    ("outline-width", expr),
                ),
                used_vars=used_vars,
            )
        if candidate.arbitrary_type in (None, "color"):
            return apply_opacity("outline-color", expr, candidate.modifier, theme, used_vars)
        return None
    if value is not None and is_nonneg_number(value):
        if candidate.modifier is not None:
            return None
        return make_result(
            (("outline-style", "var(--tw-outline-style)"), ("outline-width", f"{value}px"))
        )
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("outline-color", color_expr, candidate.modifier, theme, used_vars)


def _handle_outline_offset(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "length", "percentage")
        )
        if expr is None:
            return None
        val = f"calc({expr} * -1)" if candidate.negative else expr
        return make_result((("outline-offset", val),), used_vars=used_vars)
    if value is not None and is_nonneg_number(value):
        val = f"calc({value}px * -1)" if candidate.negative else f"{value}px"
        return make_result((("outline-offset", val),))
    return None


def _make_ring_handler(inset: bool) -> FunctionalHandler:
    shadow_var = "--tw-inset-ring-shadow" if inset else "--tw-ring-shadow"
    color_var = "--tw-inset-ring-color" if inset else "--tw-ring-color"

    def _ring_decls(width: str) -> tuple[tuple[str, str], ...]:
        if inset:
            val = f"inset 0 0 0 {width} var({color_var}, currentcolor)"
        else:
            val = (
                f"var(--tw-ring-inset, ) 0 0 0 "
                f"calc({width} + var(--tw-ring-offset-width)) var({color_var}, currentcolor)"
            )
        return ((shadow_var, val), ("box-shadow", BOX_SHADOW_STACK))

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        # Edge Case #19: bare `ring` defaults to 1px currentcolor.
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            if candidate.modifier is not None:
                return None
            return make_result(_ring_decls("1px"))
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            arb = candidate.arbitrary_value
            if arb.startswith("--"):
                return None
            if hint == "length" or (hint is None and is_length_like(arb)):
                if candidate.modifier is not None:
                    return None
                record_emittable_var_refs(arb, theme, used_vars)
                return make_result(_ring_decls(arb), used_vars=used_vars)
            if hint in (None, "color"):
                color_expr = resolve_color(None, candidate, theme, used_vars)
                if color_expr is None:
                    return None
                return apply_opacity(color_var, color_expr, candidate.modifier, theme, used_vars)
            return None
        if candidate.css_var is not None:
            expr = f"var({candidate.css_var})"
            record_emittable_var_refs(expr, theme, used_vars)
            if candidate.arbitrary_type == "length":
                if candidate.modifier is not None:
                    return None
                return make_result(_ring_decls(expr), used_vars=used_vars)
            if candidate.arbitrary_type in (None, "color"):
                return apply_opacity(color_var, expr, candidate.modifier, theme, used_vars)
            return None
        if value is not None and is_nonneg_number(value):
            if candidate.modifier is not None:
                return None
            return make_result(_ring_decls(f"{value}px"))
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        return apply_opacity(color_var, color_expr, candidate.modifier, theme, used_vars)

    return handler


def _handle_ring_offset(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    offset_shadow = (
        "--tw-ring-offset-shadow",
        "var(--tw-ring-inset, ) 0 0 0 var(--tw-ring-offset-width) var(--tw-ring-offset-color)",
    )
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if hint == "length" or (hint is None and is_length_like(arb)):
            if candidate.modifier is not None:
                return None
            record_emittable_var_refs(arb, theme, used_vars)
            return make_result(
                (("--tw-ring-offset-width", arb), offset_shadow), used_vars=used_vars
            )
        if hint in (None, "color"):
            color_expr = resolve_color(None, candidate, theme, used_vars)
            if color_expr is None:
                return None
            return apply_opacity(
                "--tw-ring-offset-color", color_expr, candidate.modifier, theme, used_vars
            )
        return None
    if candidate.css_var is not None:
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if candidate.arbitrary_type == "length":
            if candidate.modifier is not None:
                return None
            return make_result(
                (("--tw-ring-offset-width", expr), offset_shadow),
                used_vars=used_vars,
            )
        if candidate.arbitrary_type in (None, "color"):
            return apply_opacity(
                "--tw-ring-offset-color",
                expr,
                candidate.modifier,
                theme,
                used_vars,
            )
        return None
    if value is not None and is_nonneg_number(value):
        if candidate.modifier is not None:
            return None
        return make_result((("--tw-ring-offset-width", f"{value}px"), offset_shadow))
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("--tw-ring-offset-color", color_expr, candidate.modifier, theme, used_vars)


def _handle_opacity(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "number", "percentage")
        )
        return make_result((("opacity", expr),), used_vars=used_vars) if expr else None
    if value is not None and is_nonneg_number(value):
        return make_result((("opacity", f"{value}%"),))
    return None


def _make_shadow_handler(
    kind: str,
    *,
    bare_var: str | None,
    allow_inner: bool = False,
) -> FunctionalHandler:
    prefix = "" if kind == "shadow" else f"{kind}-"
    val_var = f"--tw-{prefix}shadow"
    color_var = f"--tw-{prefix}shadow-color"
    alpha_var = f"--tw-{prefix}shadow-alpha"
    ns = f"{prefix}shadow"

    def _emit_size(
        raw_expr: str,
        modifier: str | None,
        theme: Theme,
        used_vars: set[str],
        *,
        raw_for_alpha: str | None = None,
        is_arbitrary_or_var: bool = False,
    ) -> UtilityResult | None:
        if kind == "inset" and is_arbitrary_or_var and not raw_expr.lower().startswith("inset "):
            raw_expr = f"inset {raw_expr}"
            if raw_for_alpha is not None and not raw_for_alpha.lower().startswith("inset "):
                raw_for_alpha = f"inset {raw_for_alpha}"
        if modifier is not None:
            parsed = parse_modifier_opacity_pct(modifier)
            if parsed is None:
                return None
            _op_raw, pct = parsed
            source = raw_for_alpha if raw_for_alpha is not None else raw_expr
            if raw_for_alpha is not None:
                record_emittable_var_refs(source, theme, used_vars)
            normalized = normalize_shadow_var_refs(source, color_var)
            modified = apply_shadow_opacity(normalized, pct)
            sub_rules: tuple[SubRule, ...] = ()
            emitted = modified
            if has_oklab_from_var(modified):
                emitted = normalized
                sub_var = "text-shadow" if kind == "text" else val_var
                sub_rules = (
                    SubRule(declarations=((sub_var, modified),), wrappers=(_LAB_FROM_SUPPORTS,)),
                )
            if kind == "text":
                decls: tuple[tuple[str, str], ...] = (
                    (alpha_var, pct),
                    ("text-shadow", emitted),
                )
            else:
                decls = (
                    (alpha_var, pct),
                    (val_var, emitted),
                    ("box-shadow", BOX_SHADOW_STACK),
                )
            return make_result(decls, sub_rules=sub_rules, used_vars=used_vars)
        source = raw_for_alpha if raw_for_alpha is not None else raw_expr
        wrapped = normalize_shadow_var_refs(source, color_var)
        if wrapped != source or (raw_for_alpha is not None and "rgb(" in source.lower()):
            if raw_for_alpha is not None:
                record_emittable_var_refs(source, theme, used_vars)
            emitted = wrapped
        else:
            emitted = raw_expr
        if kind == "text":
            return make_result((("text-shadow", emitted),), used_vars=used_vars)
        return make_result(
            ((val_var, emitted), ("box-shadow", BOX_SHADOW_STACK)), used_vars=used_vars
        )

    def _emit_theme_shadow(
        var_name: str,
        modifier: str | None,
        theme: Theme,
        used_vars: set[str],
    ) -> UtilityResult | None:
        raw_val = theme.resolve_var(var_name, follow_refs=True)
        if raw_val is None:
            return None
        normalized = normalize_shadow_var_refs(raw_val, color_var)
        will_inline = modifier is not None or normalized != raw_val or "rgb(" in raw_val.lower()
        if will_inline:
            return _emit_size(raw_val, modifier, theme, used_vars, raw_for_alpha=raw_val)
        expr = theme.get_value_expr(var_name, used_vars=used_vars)
        if expr is None:
            return None
        return _emit_size(expr, modifier, theme, used_vars, raw_for_alpha=raw_val)

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            if bare_var is None:
                return None
            return _emit_theme_shadow(bare_var, candidate.modifier, theme, used_vars)
        if allow_inner and value == "inner":
            return _emit_theme_shadow("--shadow-inner", candidate.modifier, theme, used_vars)
        if value == "none":
            if candidate.modifier is not None:
                return None
            if kind == "text":
                return make_result((("text-shadow", "none"),))
            return make_result(((val_var, "0 0 #0000"), ("box-shadow", BOX_SHADOW_STACK)))
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            arb = candidate.arbitrary_value
            if arb.startswith("--"):
                return None
            if hint == "shadow" or (
                hint is None and (is_shadow_like(arb) or arb.lower().startswith("var("))
            ):
                record_emittable_var_refs(arb, theme, used_vars)
                return _emit_size(
                    arb, candidate.modifier, theme, used_vars, is_arbitrary_or_var=True
                )
            if hint in (None, "color"):
                color_expr = resolve_color(None, candidate, theme, used_vars)
                if color_expr is None:
                    return None
                return _emit_shadow_color(
                    color_var, alpha_var, color_expr, candidate.modifier, theme, used_vars
                )
            return None
        if candidate.css_var is not None:
            hint = candidate.arbitrary_type
            expr = f"var({candidate.css_var})"
            record_emittable_var_refs(expr, theme, used_vars)
            if hint == "color":
                return _emit_shadow_color(
                    color_var, alpha_var, expr, candidate.modifier, theme, used_vars
                )
            return _emit_size(expr, candidate.modifier, theme, used_vars, is_arbitrary_or_var=True)
        if value is not None:
            themed = _emit_theme_shadow(f"--{ns}-{value}", candidate.modifier, theme, used_vars)
            if themed is not None:
                return themed
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        return _emit_shadow_color(
            color_var, alpha_var, color_expr, candidate.modifier, theme, used_vars
        )

    return handler


def _emit_shadow_color(
    color_var: str,
    alpha_var: str,
    color_expr: str,
    modifier: str | None,
    theme: Theme,
    used_vars: set[str],
    *,
    extra_decls: tuple[tuple[str, str], ...] = (),
) -> UtilityResult | None:
    if modifier is not None:
        return apply_opacity(
            color_var, color_expr, modifier, theme, used_vars, extra_decls=extra_decls
        )
    modern = f"color-mix(in oklab, {color_expr} var({alpha_var}), transparent)"
    return make_result(((color_var, modern), *extra_decls), used_vars=used_vars)


def _emit_drop_shadow_size(
    raw_value: str,
    modifier: str | None,
    theme: Theme,
    used_vars: set[str],
    *,
    ds_value: str | None = None,
) -> UtilityResult | None:
    if modifier is not None:
        parsed = parse_modifier_opacity_pct(modifier)
        if parsed is None:
            return None
        _op_raw, pct = parsed
        raw_parts = _split_top_level_commas_strict(raw_value)
        if raw_parts is None:
            return None
        norm_parts: list[str] = []
        mod_parts: list[str] = []
        for part in raw_parts:
            norm_p = normalize_shadow_var_refs(part, "--tw-drop-shadow-color")
            mod_p = apply_shadow_opacity(norm_p, pct)
            norm_parts.append(
                norm_p if norm_p.lower().startswith("drop-shadow(") else f"drop-shadow({norm_p})"
            )
            mod_parts.append(
                mod_p if mod_p.lower().startswith("drop-shadow(") else f"drop-shadow({mod_p})"
            )
        normalized_wrapped = " ".join(norm_parts)
        modified_wrapped = " ".join(mod_parts)
        record_emittable_var_refs(raw_value, theme, used_vars)
        sub_rules: tuple[SubRule, ...] = ()
        size_val = modified_wrapped
        if has_oklab_from_var(modified_wrapped):
            size_val = normalized_wrapped
            sub_rules = (
                SubRule(
                    declarations=(("--tw-drop-shadow-size", modified_wrapped),),
                    wrappers=(_LAB_FROM_SUPPORTS,),
                ),
            )
        return make_result(
            (
                ("--tw-drop-shadow-alpha", pct),
                ("--tw-drop-shadow-size", size_val),
                ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
                ("filter", FILTER_CHAIN),
            ),
            sub_rules=sub_rules,
            used_vars=used_vars,
        )
    normalized_raw = normalize_shadow_var_refs(raw_value, "--tw-drop-shadow-color")
    sized_wrapped = wrap_drop_shadow_layers(normalized_raw)
    if not sized_wrapped:
        return None
    record_emittable_var_refs(raw_value, theme, used_vars)
    final_ds = ds_value if ds_value is not None else "var(--tw-drop-shadow-size)"
    return make_result(
        (
            ("--tw-drop-shadow-size", sized_wrapped),
            ("--tw-drop-shadow", final_ds),
            ("filter", FILTER_CHAIN),
        ),
        used_vars=used_vars,
    )


def _handle_drop_shadow(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    ds_color_extra = (("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),)
    if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
        raw_ds = theme.resolve_var("--drop-shadow", follow_refs=True)
        if raw_ds is None:
            return None
        bare_val = wrap_drop_shadow_layers(raw_ds) if candidate.modifier is None else None
        return _emit_drop_shadow_size(
            raw_ds, candidate.modifier, theme, used_vars, ds_value=bare_val
        )
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if hint == "color" or (
            hint is None and is_color_like(arb) and not arb.lower().startswith("var(")
        ):
            color_expr = resolve_color(None, candidate, theme, used_vars)
            if color_expr is None:
                return None
            return _emit_shadow_color(
                "--tw-drop-shadow-color",
                "--tw-drop-shadow-alpha",
                color_expr,
                candidate.modifier,
                theme,
                used_vars,
                extra_decls=ds_color_extra,
            )
        return _emit_drop_shadow_size(arb, candidate.modifier, theme, used_vars)
    if candidate.css_var is not None:
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if candidate.arbitrary_type == "color":
            return _emit_shadow_color(
                "--tw-drop-shadow-color",
                "--tw-drop-shadow-alpha",
                expr,
                candidate.modifier,
                theme,
                used_vars,
                extra_decls=ds_color_extra,
            )
        if candidate.modifier is not None:
            parsed = parse_modifier_opacity_pct(candidate.modifier)
            if parsed is None:
                return None
            _op_raw, pct = parsed
            return make_result(
                (
                    ("--tw-drop-shadow-alpha", pct),
                    ("--tw-drop-shadow-size", f"drop-shadow({expr})"),
                    ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
                    ("filter", FILTER_CHAIN),
                ),
                used_vars=used_vars,
            )
        return make_result(
            (
                ("--tw-drop-shadow-size", f"drop-shadow({expr})"),
                ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
                ("filter", FILTER_CHAIN),
            ),
            used_vars=used_vars,
        )
    if value is not None:
        raw_tok = theme.resolve_var(f"--drop-shadow-{value}", follow_refs=True)
        if raw_tok is not None:
            if candidate.modifier is not None or len(split_top_level_commas(raw_tok)) > 1:
                ds_val = wrap_drop_shadow_layers(raw_tok) if candidate.modifier is None else None
                return _emit_drop_shadow_size(
                    raw_tok, candidate.modifier, theme, used_vars, ds_value=ds_val
                )
            tok = theme.get_value_expr(f"--drop-shadow-{value}", used_vars=used_vars) or raw_tok
            return _emit_drop_shadow_size(
                raw_tok, None, theme, used_vars, ds_value=f"drop-shadow({tok})"
            )
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return _emit_shadow_color(
        "--tw-drop-shadow-color",
        "--tw-drop-shadow-alpha",
        color_expr,
        candidate.modifier,
        theme,
        used_vars,
        extra_decls=ds_color_extra,
    )


def _handle_filter_root(backdrop: bool) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        # Locked decision (Edge Case #17): bare `filter` / `backdrop-filter` return None.
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            return None
        if value == "none":
            if backdrop:
                return make_result(
                    (("-webkit-backdrop-filter", "none"), ("backdrop-filter", "none"))
                )
            return make_result((("filter", "none"),))
        used_vars: set[str] = set()
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        if backdrop:
            return make_result(
                (("-webkit-backdrop-filter", expr), ("backdrop-filter", expr)),
                used_vars=used_vars,
            )
        return make_result((("filter", expr),), used_vars=used_vars)

    return handler


def _make_blur_handler(backdrop: bool) -> FunctionalHandler:
    var_name = "--tw-backdrop-blur" if backdrop else "--tw-blur"
    tail = (
        (
            ("-webkit-backdrop-filter", BACKDROP_FILTER_CHAIN),
            ("backdrop-filter", BACKDROP_FILTER_CHAIN),
        )
        if backdrop
        else (("filter", FILTER_CHAIN),)
    )

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        if value == "none":
            return make_result(((var_name, " "), *tail))
        if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            expr = theme.get_value_expr("--blur", used_vars=used_vars)
            if expr is None:
                return None
            return make_result(((var_name, f"blur({expr})"), *tail), used_vars=used_vars)
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            arb = _resolve_arb_or_var(candidate, theme, used_vars, allowed_types=(None, "length"))
            if arb is None:
                return None
            return make_result(((var_name, f"blur({arb})"), *tail), used_vars=used_vars)
        if value is not None:
            tok = theme.get_value_expr(f"--blur-{value}", used_vars=used_vars)
            if tok is not None:
                return make_result(((var_name, f"blur({tok})"), *tail), used_vars=used_vars)
        return None

    return handler


def _make_filter_fn_handler(
    fn_name: str,
    *,
    backdrop: bool,
    unit: str,
    allow_bare: bool = False,
    negatable: bool = False,
) -> FunctionalHandler:
    var_name = f"--tw-backdrop-{fn_name}" if backdrop else f"--tw-{fn_name}"
    tail = (
        (
            ("-webkit-backdrop-filter", BACKDROP_FILTER_CHAIN),
            ("backdrop-filter", BACKDROP_FILTER_CHAIN),
        )
        if backdrop
        else (("filter", FILTER_CHAIN),)
    )

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or (candidate.negative and not negatable):
            return None
        used_vars: set[str] = set()
        if (
            allow_bare
            and value is None
            and not candidate.negative
            and candidate.arbitrary_value is None
            and candidate.css_var is None
        ):
            return make_result(((var_name, f"{fn_name}(100%)"), *tail))
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(candidate, theme, used_vars)
            if expr is None:
                return None
            arg = f"calc({expr} * -1)" if candidate.negative else expr
            return make_result(((var_name, f"{fn_name}({arg})"), *tail), used_vars=used_vars)
        if value is not None and is_nonneg_number(value):
            raw = f"{value}{unit}"
            arg = f"calc({raw} * -1)" if candidate.negative else raw
            return make_result(((var_name, f"{fn_name}({arg})"), *tail))
        return None

    return handler


def _handle_transition(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    if value == "none":
        return make_result((("transition-property", "none"),))
    used_vars: set[str] = set()
    if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
        prop_val = _TRANSITION_DEFAULT
    elif value in _TRANSITION_MAP:
        prop_val = _TRANSITION_MAP[value]
    elif candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        prop_val = expr
    else:
        return None
    if theme.lookup("default", "transition-timing-function") is not None:
        used_vars.add("--default-transition-timing-function")
    if theme.lookup("default", "transition-duration") is not None:
        used_vars.add("--default-transition-duration")
    return make_result(
        (
            ("transition-property", prop_val),
            (
                "transition-timing-function",
                "var(--tw-ease, var(--default-transition-timing-function))",
            ),
            ("transition-duration", "var(--tw-duration, var(--default-transition-duration))"),
        ),
        used_vars=used_vars,
    )


def _handle_duration(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        return make_result(
            (("--tw-duration", expr), ("transition-duration", expr)), used_vars=used_vars
        )
    if value is not None and is_nonneg_number(value):
        ms = f"{value}ms"
        return make_result((("--tw-duration", ms), ("transition-duration", ms)))
    return None


def _handle_delay(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        return make_result((("transition-delay", expr),), used_vars=used_vars) if expr else None
    if value is not None and is_nonneg_number(value):
        return make_result((("transition-delay", f"{value}ms"),))
    return None


def _handle_ease(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if value == "linear":
        return make_result((("--tw-ease", "linear"), ("transition-timing-function", "linear")))
    if value == "initial":
        return make_result((("--tw-ease", "initial"),))
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        return make_result(
            (("--tw-ease", expr), ("transition-timing-function", expr)), used_vars=used_vars
        )
    if value is not None:
        tok = theme.get_value_expr(f"--ease-{value}", used_vars=used_vars)
        if tok is not None:
            return make_result(
                (("--tw-ease", tok), ("transition-timing-function", tok)), used_vars=used_vars
            )
    return None


def _handle_animate(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    if value == "none":
        return make_result((("animation", "none"),))
    used_vars: set[str] = set()
    used_kfs: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        idents = set(_ANIMATION_IDENT_RE.findall(expr))
        for kf_name in theme.keyframes:
            if kf_name in idents:
                used_kfs.add(kf_name)
        return make_result((("animation", expr),), used_vars=used_vars, used_keyframes=used_kfs)
    if value is not None:
        tok = theme.get_value_expr(f"--animate-{value}", used_vars=used_vars)
        if tok is not None:
            if value in theme.keyframes:
                used_kfs.add(value)
            raw_anim = theme.resolve_var(f"--animate-{value}", follow_refs=True)
            if raw_anim is not None:
                first_word = raw_anim.strip().split()[0] if raw_anim.strip() else ""
                if first_word in theme.keyframes:
                    used_kfs.add(first_word)
            return make_result((("animation", tok),), used_vars=used_vars, used_keyframes=used_kfs)
    return None


def _handle_transform(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    # Locked contradiction resolution (Edge Case #17): bare `transform` returns None.
    if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
        return None
    used_vars: set[str] = set()
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result((("transform", expr),), used_vars=used_vars)


def _handle_perspective(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    if value == "none":
        return make_result((("perspective", "none"),))
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars, allowed_types=(None, "length"))
        return make_result((("perspective", expr),), used_vars=used_vars) if expr else None
    if value is not None:
        tok = theme.get_value_expr(f"--perspective-{value}", used_vars=used_vars)
        if tok is not None:
            return make_result((("perspective", tok),), used_vars=used_vars)
    return None


def _make_translate_handler(axes: tuple[str, ...]) -> FunctionalHandler:
    has_z = "z" in axes
    prop_val = (
        "var(--tw-translate-x) var(--tw-translate-y) var(--tw-translate-z)"
        if has_z
        else "var(--tw-translate-x) var(--tw-translate-y)"
    )

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        used_vars: set[str] = set()
        resolved = resolve_spacing(
            value,
            candidate,
            theme,
            used_vars,
            negative=candidate.negative,
            allow_fraction=True,
            allow_full=True,
        )
        if resolved is None:
            return None
        expr, consumed_mod = resolved
        if candidate.modifier is not None and not consumed_mod:
            return None
        decls = (*((f"--tw-translate-{a}", expr) for a in axes), ("translate", prop_val))
        return make_result(decls, used_vars=used_vars)

    return handler


def _make_scale_handler(axes: tuple[str, ...], *, include_z: bool = False) -> FunctionalHandler:
    prop_val = (
        "var(--tw-scale-x) var(--tw-scale-y) var(--tw-scale-z)"
        if include_z
        else "var(--tw-scale-x) var(--tw-scale-y)"
    )

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(
                candidate, theme, used_vars, allowed_types=(None, "number", "percentage")
            )
            if expr is None:
                return None
            val = f"calc({expr} * -1)" if candidate.negative else expr
        elif value is not None and is_nonneg_number(value):
            val = f"calc({value}% * -1)" if candidate.negative else f"{value}%"
        else:
            return None
        decls = (*((f"--tw-scale-{a}", val) for a in axes), ("scale", prop_val))
        return make_result(decls, used_vars=used_vars)

    return handler


def _handle_rotate(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(candidate, theme, used_vars)
        if expr is None:
            return None
        val = f"calc({expr} * -1)" if candidate.negative else expr
        return make_result((("rotate", val),), used_vars=used_vars)
    if value is not None and is_nonneg_number(value):
        val = f"calc({value}deg * -1)" if candidate.negative else f"{value}deg"
        return make_result((("rotate", val),))
    return None


def _make_transform_fn_handler(fn_specs: tuple[tuple[str, str], ...]) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None:
            return None
        used_vars: set[str] = set()
        if candidate.arbitrary_value is not None or candidate.css_var is not None:
            expr = _resolve_arb_or_var(candidate, theme, used_vars)
            if expr is None:
                return None
            arg = f"calc({expr} * -1)" if candidate.negative else expr
        elif value is not None and is_nonneg_number(value):
            arg = f"calc({value}deg * -1)" if candidate.negative else f"{value}deg"
        else:
            return None
        decls = (
            *((var, f"{fn}({arg})") for var, fn in fn_specs),
            ("transform", TRANSFORM_CHAIN),
        )
        return make_result(decls, used_vars=used_vars)

    return handler


def _handle_zoom(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.modifier is not None or candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        expr = _resolve_arb_or_var(
            candidate, theme, used_vars, allowed_types=(None, "number", "percentage")
        )
        return make_result((("zoom", expr),), used_vars=used_vars) if expr else None
    if value is not None and is_nonneg_number(value):
        return make_result((("zoom", f"{value}%"),))
    return None


def _handle_accent(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    if value == "auto" and candidate.modifier is None:
        return make_result((("accent-color", "auto"),))
    used_vars: set[str] = set()
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("accent-color", color_expr, candidate.modifier, theme, used_vars)


def _make_scrollbar_handler(part: str) -> FunctionalHandler:
    var_name = f"--tw-scrollbar-{part}"

    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.negative:
            return None
        used_vars: set[str] = set()
        color_expr = resolve_color(value, candidate, theme, used_vars)
        if color_expr is None:
            return None
        return apply_opacity(
            var_name,
            color_expr,
            candidate.modifier,
            theme,
            used_vars,
            extra_decls=(
                ("scrollbar-color", "var(--tw-scrollbar-thumb) var(--tw-scrollbar-track)"),
            ),
        )

    return handler


def _handle_stroke(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    used_vars: set[str] = set()
    if candidate.arbitrary_value is not None:
        hint = candidate.arbitrary_type
        arb = candidate.arbitrary_value
        if arb.startswith("--"):
            return None
        if hint in ("length", "percentage", "number") or (hint is None and is_length_like(arb)):
            if candidate.modifier is not None:
                return None
            record_emittable_var_refs(arb, theme, used_vars)
            return make_result((("stroke-width", arb),), used_vars=used_vars)
        if hint in (None, "color"):
            color_expr = resolve_color(None, candidate, theme, used_vars)
            if color_expr is None:
                return None
            return apply_opacity("stroke", color_expr, candidate.modifier, theme, used_vars)
        return None
    if candidate.css_var is not None:
        expr = f"var({candidate.css_var})"
        record_emittable_var_refs(expr, theme, used_vars)
        if candidate.arbitrary_type in ("length", "percentage", "number"):
            if candidate.modifier is not None:
                return None
            return make_result((("stroke-width", expr),), used_vars=used_vars)
        if candidate.arbitrary_type in (None, "color"):
            return apply_opacity("stroke", expr, candidate.modifier, theme, used_vars)
        return None
    if value is not None and is_nonneg_number(value):
        if candidate.modifier is not None:
            return None
        return make_result((("stroke-width", value),))
    color_expr = resolve_color(value, candidate, theme, used_vars)
    if color_expr is None:
        return None
    return apply_opacity("stroke", color_expr, candidate.modifier, theme, used_vars)


def _handle_container(
    candidate: ParsedCandidate, _root: str, value: str | None, theme: Theme
) -> UtilityResult | None:
    if candidate.negative:
        return None
    container_name = candidate.modifier
    if container_name is not None and not is_valid_css_ident(container_name):
        return None
    name_decls: tuple[tuple[str, str], ...] = (
        (("container-name", container_name),) if container_name is not None else ()
    )
    if value is None and candidate.arbitrary_value is None and candidate.css_var is None:
        return make_result((("container-type", "inline-size"), *name_decls))
    if value in ("normal", "size", "inline-size"):
        return make_result((("container-type", value), *name_decls))
    used_vars: set[str] = set()
    expr = _resolve_arb_or_var(candidate, theme, used_vars)
    if expr is None:
        return None
    return make_result((("container-type", expr), *name_decls), used_vars=used_vars)


def _handle_sizing_with_screen(prop: str, screen_val: str) -> FunctionalHandler:
    return _make_spacing_handler(
        (prop,),
        allow_fraction=True,
        allow_auto=True,
        allow_full=True,
        allow_screen=screen_val,
        allow_container=prop in ("width", "min-width", "inline-size", "min-inline-size"),
    )


def _build_functional_roots() -> Mapping[str, FunctionalHandler]:
    roots: dict[str, FunctionalHandler] = {
        # 1. Positioning & Layout (19)
        "inset": _make_spacing_handler(
            ("inset",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "inset-x": _make_spacing_handler(
            ("inset-inline",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "inset-y": _make_spacing_handler(
            ("inset-block",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "inset-s": _make_spacing_handler(
            ("inset-inline-start",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "inset-e": _make_spacing_handler(
            ("inset-inline-end",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "inset-bs": _make_spacing_handler(
            ("inset-block-start",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "inset-be": _make_spacing_handler(
            ("inset-block-end",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "start": _make_spacing_handler(
            ("inset-inline-start",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "end": _make_spacing_handler(
            ("inset-inline-end",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "top": _make_spacing_handler(
            ("top",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "right": _make_spacing_handler(
            ("right",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "bottom": _make_spacing_handler(
            ("bottom",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "left": _make_spacing_handler(
            ("left",), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "z": _handle_z,
        "order": _handle_order,
        "columns": _handle_columns,
        "aspect": _handle_aspect,
        "contain": _make_simple_arb_handler("contain"),
        "object": _make_simple_arb_handler("object-position", keywords=_POSITION_AT_MAP),
        # 2. Spacing (24)
        "p": _make_spacing_handler(("padding",)),
        "px": _make_spacing_handler(("padding-inline",)),
        "py": _make_spacing_handler(("padding-block",)),
        "ps": _make_spacing_handler(("padding-inline-start",)),
        "pe": _make_spacing_handler(("padding-inline-end",)),
        "pbs": _make_spacing_handler(("padding-block-start",)),
        "pbe": _make_spacing_handler(("padding-block-end",)),
        "pt": _make_spacing_handler(("padding-top",)),
        "pr": _make_spacing_handler(("padding-right",)),
        "pb": _make_spacing_handler(("padding-bottom",)),
        "pl": _make_spacing_handler(("padding-left",)),
        "m": _make_spacing_handler(("margin",), allow_auto=True),
        "mx": _make_spacing_handler(("margin-inline",), allow_auto=True),
        "my": _make_spacing_handler(("margin-block",), allow_auto=True),
        "ms": _make_spacing_handler(("margin-inline-start",), allow_auto=True),
        "me": _make_spacing_handler(("margin-inline-end",), allow_auto=True),
        "mbs": _make_spacing_handler(("margin-block-start",), allow_auto=True),
        "mbe": _make_spacing_handler(("margin-block-end",), allow_auto=True),
        "mt": _make_spacing_handler(("margin-top",), allow_auto=True),
        "mr": _make_spacing_handler(("margin-right",), allow_auto=True),
        "mb": _make_spacing_handler(("margin-bottom",), allow_auto=True),
        "ml": _make_spacing_handler(("margin-left",), allow_auto=True),
        "space-x": _make_space_handler("x"),
        "space-y": _make_space_handler("y"),
        # 3. Sizing (15)
        "size": _make_spacing_handler(
            ("width", "height"), allow_fraction=True, allow_auto=True, allow_full=True
        ),
        "w": _handle_sizing_with_screen("width", "100vw"),
        "min-w": _handle_sizing_with_screen("min-width", "100vw"),
        "max-w": _handle_max_w,
        "max-w-screen": _handle_max_w_screen,
        "h": _handle_sizing_with_screen("height", "100vh"),
        "min-h": _handle_sizing_with_screen("min-height", "100vh"),
        "max-h": _handle_sizing_with_screen("max-height", "100vh"),
        "inline": _handle_sizing_with_screen("inline-size", "100vw"),
        "min-inline": _handle_sizing_with_screen("min-inline-size", "100vw"),
        "max-inline": _make_spacing_handler(
            ("max-inline-size",), allow_fraction=True, allow_full=True, allow_container=True
        ),
        "block": _handle_sizing_with_screen("block-size", "100vh"),
        "min-block": _handle_sizing_with_screen("min-block-size", "100vh"),
        "max-block": _make_spacing_handler(
            ("max-block-size",), allow_fraction=True, allow_full=True
        ),
        "basis": _make_spacing_handler(
            ("flex-basis",),
            allow_fraction=True,
            allow_auto=True,
            allow_full=True,
            allow_container=True,
        ),
        # 4. Flexbox & Grid (21)
        "flex": _handle_flex,
        "grow": _make_grow_shrink_handler("flex-grow"),
        "shrink": _make_grow_shrink_handler("flex-shrink"),
        "flex-grow": _make_grow_shrink_handler("flex-grow"),
        "flex-shrink": _make_grow_shrink_handler("flex-shrink"),
        "grid-cols": _make_grid_template_handler("grid-template-columns"),
        "grid-rows": _make_grid_template_handler("grid-template-rows"),
        "col": _make_grid_line_handler("grid-column"),
        "col-span": _make_grid_span_handler("grid-column"),
        "col-start": _make_grid_line_handler("grid-column-start"),
        "col-end": _make_grid_line_handler("grid-column-end"),
        "row": _make_grid_line_handler("grid-row"),
        "row-span": _make_grid_span_handler("grid-row"),
        "row-start": _make_grid_line_handler("grid-row-start"),
        "row-end": _make_grid_line_handler("grid-row-end"),
        "auto-cols": _make_auto_grid_handler("grid-auto-columns"),
        "auto-rows": _make_auto_grid_handler("grid-auto-rows"),
        "gap": _make_spacing_handler(("gap",)),
        "gap-x": _make_spacing_handler(("column-gap",)),
        "gap-y": _make_spacing_handler(("row-gap",)),
        "content": _handle_content,
        # 5. Typography (15)
        "text": _handle_text,
        "leading": _handle_leading,
        "tracking": _handle_tracking,
        "line-clamp": _handle_line_clamp,
        "indent": _make_spacing_handler(("text-indent",)),
        "align": _make_simple_arb_handler("vertical-align"),
        "font": _handle_font,
        "font-features": _make_simple_arb_handler("font-feature-settings"),
        "font-stretch": _handle_font_stretch,
        "placeholder": _make_color_handler("color", selector_template="&::placeholder"),
        "decoration": _handle_decoration,
        "underline-offset": _handle_underline_offset,
        "list": _handle_list,
        "list-image": _handle_list_image,
        "tab": _handle_tab,
        # 6. Backgrounds & Gradients (9)
        "bg": _handle_bg,
        "bg-size": _make_simple_arb_handler(
            "background-size", allowed_types=(None, "size", "bg-size", "length", "percentage")
        ),
        "bg-position": _make_simple_arb_handler(
            "background-position", allowed_types=(None, "position", "bg-position")
        ),
        "bg-linear": _handle_bg_linear,
        "bg-radial": _handle_bg_radial,
        "bg-conic": _handle_bg_conic,
        "from": _make_gradient_stop_handler("from"),
        "via": _make_gradient_stop_handler("via"),
        "to": _make_gradient_stop_handler("to"),
        # 7. Masks (25)
        "mask": _make_simple_arb_handler("mask-image"),
        "mask-size": _make_simple_arb_handler("mask-size"),
        "mask-position": _make_simple_arb_handler("mask-position"),
        "mask-x-from": _make_mask_edge_handler(("right", "left"), "from"),
        "mask-x-to": _make_mask_edge_handler(("right", "left"), "to"),
        "mask-y-from": _make_mask_edge_handler(("top", "bottom"), "from"),
        "mask-y-to": _make_mask_edge_handler(("top", "bottom"), "to"),
        "mask-t-from": _make_mask_edge_handler(("top",), "from"),
        "mask-t-to": _make_mask_edge_handler(("top",), "to"),
        "mask-r-from": _make_mask_edge_handler(("right",), "from"),
        "mask-r-to": _make_mask_edge_handler(("right",), "to"),
        "mask-b-from": _make_mask_edge_handler(("bottom",), "from"),
        "mask-b-to": _make_mask_edge_handler(("bottom",), "to"),
        "mask-l-from": _make_mask_edge_handler(("left",), "from"),
        "mask-l-to": _make_mask_edge_handler(("left",), "to"),
        "mask-linear": _make_mask_angle_handler("linear"),
        "mask-linear-from": _make_mask_gradient_stop_handler("linear", "from"),
        "mask-linear-to": _make_mask_gradient_stop_handler("linear", "to"),
        "mask-radial": _handle_mask_radial,
        "mask-radial-at": _handle_mask_radial_at,
        "mask-radial-from": _make_mask_gradient_stop_handler("radial", "from"),
        "mask-radial-to": _make_mask_gradient_stop_handler("radial", "to"),
        "mask-conic": _make_mask_angle_handler("conic"),
        "mask-conic-from": _make_mask_gradient_stop_handler("conic", "from"),
        "mask-conic-to": _make_mask_gradient_stop_handler("conic", "to"),
        # 8. Borders, Divides, Outlines, Rings & Tables (37)
        "rounded": _make_rounded_handler(("border-radius",)),
        "rounded-s": _make_rounded_handler(
            ("border-start-start-radius", "border-end-start-radius")
        ),
        "rounded-e": _make_rounded_handler(("border-start-end-radius", "border-end-end-radius")),
        "rounded-t": _make_rounded_handler(("border-top-left-radius", "border-top-right-radius")),
        "rounded-r": _make_rounded_handler(
            ("border-top-right-radius", "border-bottom-right-radius")
        ),
        "rounded-b": _make_rounded_handler(
            ("border-bottom-right-radius", "border-bottom-left-radius")
        ),
        "rounded-l": _make_rounded_handler(("border-top-left-radius", "border-bottom-left-radius")),
        "rounded-ss": _make_rounded_handler(("border-start-start-radius",)),
        "rounded-se": _make_rounded_handler(("border-start-end-radius",)),
        "rounded-ee": _make_rounded_handler(("border-end-end-radius",)),
        "rounded-es": _make_rounded_handler(("border-end-start-radius",)),
        "rounded-tl": _make_rounded_handler(("border-top-left-radius",)),
        "rounded-tr": _make_rounded_handler(("border-top-right-radius",)),
        "rounded-br": _make_rounded_handler(("border-bottom-right-radius",)),
        "rounded-bl": _make_rounded_handler(("border-bottom-left-radius",)),
        "border": _make_border_handler(("border-width",), ("border-style",), ("border-color",)),
        "border-x": _make_border_handler(
            ("border-inline-width",), ("border-inline-style",), ("border-inline-color",)
        ),
        "border-y": _make_border_handler(
            ("border-block-width",), ("border-block-style",), ("border-block-color",)
        ),
        "border-s": _make_border_handler(
            ("border-inline-start-width",),
            ("border-inline-start-style",),
            ("border-inline-start-color",),
        ),
        "border-e": _make_border_handler(
            ("border-inline-end-width",), ("border-inline-end-style",), ("border-inline-end-color",)
        ),
        "border-bs": _make_border_handler(
            ("border-block-start-width",),
            ("border-block-start-style",),
            ("border-block-start-color",),
        ),
        "border-be": _make_border_handler(
            ("border-block-end-width",), ("border-block-end-style",), ("border-block-end-color",)
        ),
        "border-t": _make_border_handler(
            ("border-top-width",), ("border-top-style",), ("border-top-color",)
        ),
        "border-r": _make_border_handler(
            ("border-right-width",), ("border-right-style",), ("border-right-color",)
        ),
        "border-b": _make_border_handler(
            ("border-bottom-width",), ("border-bottom-style",), ("border-bottom-color",)
        ),
        "border-l": _make_border_handler(
            ("border-left-width",), ("border-left-style",), ("border-left-color",)
        ),
        "border-spacing": _make_border_spacing_handler(("x", "y")),
        "border-spacing-x": _make_border_spacing_handler(("x",)),
        "border-spacing-y": _make_border_spacing_handler(("y",)),
        "divide": _make_color_handler("border-color", selector_template=_CHILD_SEL),
        "divide-x": _make_divide_axis_handler("x"),
        "divide-y": _make_divide_axis_handler("y"),
        "outline": _handle_outline,
        "outline-offset": _handle_outline_offset,
        "ring": _make_ring_handler(inset=False),
        "inset-ring": _make_ring_handler(inset=True),
        "ring-offset": _handle_ring_offset,
        # 9. Effects & Shadows (4)
        "opacity": _handle_opacity,
        "shadow": _make_shadow_handler("shadow", bare_var="--shadow", allow_inner=True),
        "inset-shadow": _make_shadow_handler("inset", bare_var=None),
        "text-shadow": _make_shadow_handler("text", bare_var=None),
        # 10. Filters & Backdrop Filters (20)
        "filter": _handle_filter_root(backdrop=False),
        "blur": _make_blur_handler(backdrop=False),
        "brightness": _make_filter_fn_handler("brightness", backdrop=False, unit="%"),
        "contrast": _make_filter_fn_handler("contrast", backdrop=False, unit="%"),
        "grayscale": _make_filter_fn_handler(
            "grayscale", backdrop=False, unit="%", allow_bare=True
        ),
        "hue-rotate": _make_filter_fn_handler(
            "hue-rotate", backdrop=False, unit="deg", negatable=True
        ),
        "invert": _make_filter_fn_handler("invert", backdrop=False, unit="%", allow_bare=True),
        "saturate": _make_filter_fn_handler("saturate", backdrop=False, unit="%"),
        "sepia": _make_filter_fn_handler("sepia", backdrop=False, unit="%", allow_bare=True),
        "drop-shadow": _handle_drop_shadow,
        "backdrop-filter": _handle_filter_root(backdrop=True),
        "backdrop-blur": _make_blur_handler(backdrop=True),
        "backdrop-brightness": _make_filter_fn_handler("brightness", backdrop=True, unit="%"),
        "backdrop-contrast": _make_filter_fn_handler("contrast", backdrop=True, unit="%"),
        "backdrop-grayscale": _make_filter_fn_handler(
            "grayscale", backdrop=True, unit="%", allow_bare=True
        ),
        "backdrop-hue-rotate": _make_filter_fn_handler(
            "hue-rotate", backdrop=True, unit="deg", negatable=True
        ),
        "backdrop-invert": _make_filter_fn_handler(
            "invert", backdrop=True, unit="%", allow_bare=True
        ),
        "backdrop-opacity": _make_filter_fn_handler("opacity", backdrop=True, unit="%"),
        "backdrop-saturate": _make_filter_fn_handler("saturate", backdrop=True, unit="%"),
        "backdrop-sepia": _make_filter_fn_handler(
            "sepia", backdrop=True, unit="%", allow_bare=True
        ),
        # 11. Transitions & Animations (6)
        "transition": _handle_transition,
        "duration": _handle_duration,
        "delay": _handle_delay,
        "ease": _handle_ease,
        "animate": _handle_animate,
        "will-change": _make_simple_arb_handler("will-change"),
        # 12. Transforms & Perspective (20)
        "transform": _handle_transform,
        "origin": _make_simple_arb_handler("transform-origin", keywords=_ORIGIN_MAP),
        "perspective": _handle_perspective,
        "perspective-origin": _make_simple_arb_handler("perspective-origin", keywords=_ORIGIN_MAP),
        "translate": _make_translate_handler(("x", "y")),
        "translate-x": _make_translate_handler(("x",)),
        "translate-y": _make_translate_handler(("y",)),
        "translate-z": _make_translate_handler(("z",)),
        "scale": _make_scale_handler(("x", "y", "z")),
        "scale-x": _make_scale_handler(("x",)),
        "scale-y": _make_scale_handler(("y",)),
        "scale-z": _make_scale_handler(("z",), include_z=True),
        "rotate": _handle_rotate,
        "rotate-x": _make_transform_fn_handler((("--tw-rotate-x", "rotateX"),)),
        "rotate-y": _make_transform_fn_handler((("--tw-rotate-y", "rotateY"),)),
        "rotate-z": _make_transform_fn_handler((("--tw-rotate-z", "rotateZ"),)),
        "skew": _make_transform_fn_handler((("--tw-skew-x", "skewX"), ("--tw-skew-y", "skewY"))),
        "skew-x": _make_transform_fn_handler((("--tw-skew-x", "skewX"),)),
        "skew-y": _make_transform_fn_handler((("--tw-skew-y", "skewY"),)),
        "zoom": _handle_zoom,
        # 13. Interactivity, Scroll & Scrollbars (27)
        "accent": _handle_accent,
        "caret": _make_color_handler("caret-color"),
        "cursor": _make_simple_arb_handler("cursor"),
        "scroll-m": _make_spacing_handler(("scroll-margin",)),
        "scroll-mx": _make_spacing_handler(("scroll-margin-inline",)),
        "scroll-my": _make_spacing_handler(("scroll-margin-block",)),
        "scroll-ms": _make_spacing_handler(("scroll-margin-inline-start",)),
        "scroll-me": _make_spacing_handler(("scroll-margin-inline-end",)),
        "scroll-mbs": _make_spacing_handler(("scroll-margin-block-start",)),
        "scroll-mbe": _make_spacing_handler(("scroll-margin-block-end",)),
        "scroll-mt": _make_spacing_handler(("scroll-margin-top",)),
        "scroll-mr": _make_spacing_handler(("scroll-margin-right",)),
        "scroll-mb": _make_spacing_handler(("scroll-margin-bottom",)),
        "scroll-ml": _make_spacing_handler(("scroll-margin-left",)),
        "scroll-p": _make_spacing_handler(("scroll-padding",)),
        "scroll-px": _make_spacing_handler(("scroll-padding-inline",)),
        "scroll-py": _make_spacing_handler(("scroll-padding-block",)),
        "scroll-ps": _make_spacing_handler(("scroll-padding-inline-start",)),
        "scroll-pe": _make_spacing_handler(("scroll-padding-inline-end",)),
        "scroll-pbs": _make_spacing_handler(("scroll-padding-block-start",)),
        "scroll-pbe": _make_spacing_handler(("scroll-padding-block-end",)),
        "scroll-pt": _make_spacing_handler(("scroll-padding-top",)),
        "scroll-pr": _make_spacing_handler(("scroll-padding-right",)),
        "scroll-pb": _make_spacing_handler(("scroll-padding-bottom",)),
        "scroll-pl": _make_spacing_handler(("scroll-padding-left",)),
        "scrollbar-thumb": _make_scrollbar_handler("thumb"),
        "scrollbar-track": _make_scrollbar_handler("track"),
        # 14. SVG (2)
        "fill": _make_color_handler("fill"),
        "stroke": _handle_stroke,
        # 15. Container Queries (1)
        "@container": _handle_container,
    }
    return MappingProxyType(roots)


def _make_border_spacing_handler(axes: tuple[str, ...]) -> FunctionalHandler:
    def handler(
        candidate: ParsedCandidate,
        _root: str,
        value: str | None,
        theme: Theme,
    ) -> UtilityResult | None:
        if candidate.modifier is not None or candidate.negative:
            return None
        used_vars: set[str] = set()
        resolved = resolve_spacing(value, candidate, theme, used_vars, allow_fraction=False)
        if resolved is None:
            return None
        expr = resolved[0]
        decls = (
            *((f"--tw-border-spacing-{a}", expr) for a in axes),
            ("border-spacing", "var(--tw-border-spacing-x) var(--tw-border-spacing-y)"),
        )
        return make_result(decls, used_vars=used_vars)

    return handler


FUNCTIONAL_ROOTS: Mapping[str, FunctionalHandler] = _build_functional_roots()


def _match_functional_root(
    candidate: ParsedCandidate,
) -> tuple[str, str | None, FunctionalHandler] | None:
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        handler = FUNCTIONAL_ROOTS.get(candidate.root)
        if handler is None:
            return None
        return (candidate.root, None, handler)
    stem = candidate.stem
    bare = FUNCTIONAL_ROOTS.get(stem)
    if bare is not None:
        return (stem, None, bare)
    idx = stem.rfind("-")
    while idx > 0:
        prefix = stem[:idx]
        handler = FUNCTIONAL_ROOTS.get(prefix)
        if handler is not None:
            value = stem[idx + 1 :]
            if not value:
                return None
            return (prefix, value, handler)
        idx = stem.rfind("-", 0, idx)
    return None


def resolve_functional_utility(candidate: ParsedCandidate, theme: Theme) -> UtilityResult | None:
    """Resolve any of the 315 Tailwind CSS v4.3.5 functional utility roots."""
    if candidate.is_arbitrary_property:
        return None
    matched = _match_functional_root(candidate)
    if matched is None:
        return None
    root, value, handler = matched
    if candidate.negative and root not in NEGATABLE_ROOTS:
        return None
    return handler(candidate, root, value, theme)


__all__ = [
    "FUNCTIONAL_ROOTS",
    "NEGATABLE_ROOTS",
    "resolve_functional_utility",
]
