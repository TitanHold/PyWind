"""Unit tests for pywind.properties and pywind.utilities (parser, helpers, static, functional)."""

from __future__ import annotations

import time

import pytest

from pywind.css_parser import parse_css
from pywind.properties import (
    PROPERTIES_FALLBACK_SELECTOR,
    PROPERTIES_ORDER,
    PROPERTIES_SUPPORTS_QUERY,
    PROPERTIES_SUPPORTS_QUERY_MINIFIED,
    PROPERTY_DEFINITIONS,
    extract_property_refs,
    get_property,
    has_property,
    normalize_property_refs,
    render_properties_layer,
    render_property_rule,
    render_property_rules,
)
from pywind.theme import Theme
from pywind.utilities import (
    FUNCTIONAL_ROOTS,
    NEGATABLE_ROOTS,
    STATIC_UTILITIES,
    ParsedCandidate,
    decode_arbitrary_value,
    is_safe_arbitrary_value,
    parse_candidate,
    resolve_builtin_utility,
    resolve_functional_utility,
    resolve_static_utility,
)
from pywind.utilities.helpers import (
    BOX_SHADOW_STACK,
    FILTER_CHAIN,
    LINEAR_GRADIENT_SUPPORTS,
    apply_opacity,
    apply_shadow_opacity,
    is_angle_like,
    is_color_like,
    is_image_like,
    is_length_like,
    is_nonneg_int,
    is_nonneg_number,
    is_percentage,
    is_pos_int,
    is_position_like,
    is_shadow_like,
    is_signed_number,
    is_size_like,
    is_time_like,
    is_valid_css_ident,
    is_valid_css_var_name,
    is_weight_number,
    negate_expr,
    normalize_opacity_modifier,
    normalize_shadow_var_refs,
    parse_fraction_expr,
    parse_length_px,
    parse_modifier_opacity_pct,
    parse_raw_ratio,
    resolve_line_height_modifier,
    wrap_drop_shadow_layers,
)


def _resolve_decls(candidate: str, theme: Theme | None = None) -> tuple[tuple[str, str], ...]:
    parsed = parse_candidate(candidate)
    assert parsed is not None, f"Failed to parse {candidate!r}"
    res = resolve_builtin_utility(parsed, theme or Theme.defaults())
    assert res is not None, f"Failed to resolve {candidate!r}"
    return res.declarations


def test_properties_registry_all_125_and_renderers() -> None:
    assert len(PROPERTY_DEFINITIONS) == 125
    assert len(PROPERTIES_ORDER) == 125
    assert list(PROPERTIES_ORDER) == sorted(PROPERTIES_ORDER)
    assert all(not p.inherits for p in PROPERTY_DEFINITIONS.values())
    with_init = [p for p in PROPERTY_DEFINITIONS.values() if p.initial_value is not None]
    without_init = [p for p in PROPERTY_DEFINITIONS.values() if p.initial_value is None]
    assert len(with_init) == 74
    assert len(without_init) == 51

    assert get_property("--tw-border-spacing-x") is not None
    assert get_property("--tw-border-spacing-x").initial_value == "0"
    assert get_property("--tw-ring-offset-width").initial_value == "0px"
    assert get_property("--tw-nonexistent") is None
    assert has_property("--tw-blur")
    assert not has_property("--tw-content")
    assert not has_property("--tw-font-weight")
    assert not has_property("--tw-mask-linear-stops")

    assert "margin-trim: block" in PROPERTIES_SUPPORTS_QUERY
    assert "margin-trim:block" in PROPERTIES_SUPPORTS_QUERY_MINIFIED
    assert ": " not in PROPERTIES_SUPPORTS_QUERY_MINIFIED
    assert PROPERTIES_FALLBACK_SELECTOR == "*, ::before, ::after, ::backdrop"

    refs = extract_property_refs(
        [
            ("--tw-content", "''"),
            ("--tw-blur", "blur(4px)"),
            ("box-shadow", "var(--tw-shadow), var(--tw-ring-shadow)"),
        ]
    )
    assert refs == frozenset({"--tw-blur", "--tw-shadow", "--tw-ring-shadow"})
    assert normalize_property_refs(["--tw-shadow", "--tw-fake", "--tw-blur", "--tw-shadow"]) == (
        "--tw-blur",
        "--tw-shadow",
    )

    assert render_property_rules([]) == ""
    assert render_properties_layer([]) == ""
    single = render_property_rule("--tw-translate-x")
    assert "@property --tw-translate-x {" in single
    assert "initial-value: 0;" in single
    assert render_property_rule("--tw-translate-x", minify=True) == (
        '@property --tw-translate-x{syntax:"*";inherits:false;initial-value:0}'
    )
    no_init = render_property_rule(PROPERTY_DEFINITIONS["--tw-blur"])
    assert "initial-value" not in no_init
    assert render_property_rule("--tw-blur", minify=True) == (
        '@property --tw-blur{syntax:"*";inherits:false}'
    )
    with pytest.raises(KeyError):
        render_property_rule("--tw-does-not-exist")

    multi = render_property_rules(["--tw-shadow", "--tw-blur"])
    assert multi.index("--tw-blur") < multi.index("--tw-shadow")
    layer = render_properties_layer(["--tw-blur", "--tw-border-style"])
    assert "--tw-blur: initial;" in layer
    assert "--tw-border-style: solid;" in layer
    layer_min = render_properties_layer(["--tw-blur", "--tw-border-style"], minify=True)
    assert layer_min.count("{") == layer_min.count("}") == 3
    assert ": " not in layer_min.split("@supports ", 1)[1].split("{", 1)[0]
    assert "--tw-blur:initial;--tw-border-style:solid" in layer_min


def test_all_894_static_utilities_and_aliases() -> None:
    theme = Theme.defaults()
    assert len(STATIC_UTILITIES) == 894
    neg_count = sum(1 for k in STATIC_UTILITIES if k.startswith("-"))
    assert neg_count == 58
    for name in STATIC_UTILITIES:
        parsed = parse_candidate(name)
        assert parsed is not None, f"Failed to parse static utility {name!r}"
        res = resolve_static_utility(parsed, theme)
        assert res is not None, f"Failed to resolve static {name!r}"
        assert res.declarations, f"Empty declarations for static {name!r}"
        with_mod = parse_candidate(f"{name}/50")
        if with_mod is not None:
            assert resolve_static_utility(with_mod, theme) is None

    assert _resolve_decls("overflow-ellipsis") == (("text-overflow", "ellipsis"),)
    assert _resolve_decls("decoration-slice") == (
        ("-webkit-box-decoration-break", "slice"),
        ("box-decoration-break", "slice"),
    )
    assert _resolve_decls("break-words") == (("overflow-wrap", "break-word"),)
    assert _resolve_decls("bg-left-top") == (("background-position", "left top"),)
    assert _resolve_decls("object-left-top") == (("object-position", "left top"),)
    assert _resolve_decls("transform-none") == (("transform", "none"),)
    assert _resolve_decls("filter-none") == (("filter", "none"),)
    assert _resolve_decls("backdrop-filter-none") == (
        ("-webkit-backdrop-filter", "none"),
        ("backdrop-filter", "none"),
    )
    assert resolve_builtin_utility(parse_candidate("transform-gpu"), theme) is not None
    assert resolve_builtin_utility(parse_candidate("transform-cpu"), theme) is not None


def test_outline_hidden_vs_none_gradient_and_dynamic_container() -> None:
    theme = Theme.defaults()
    oh = resolve_builtin_utility(parse_candidate("outline-hidden"), theme)
    on = resolve_builtin_utility(parse_candidate("outline-none"), theme)
    assert oh is not None
    assert len(oh.sub_rules) == 1
    assert oh.sub_rules[0].wrappers == ("@media (forced-colors: active)",)
    assert on is not None
    assert not on.sub_rules

    grad = resolve_builtin_utility(parse_candidate("bg-gradient-to-r"), theme)
    assert grad is not None
    assert not grad.sub_rules
    assert ("--tw-gradient-position", "to right in oklab") in grad.declarations

    cont_default = resolve_builtin_utility(parse_candidate("container"), theme)
    assert cont_default is not None
    assert len(cont_default.sub_rules) == 5
    sheet = parse_css(
        "@import 'pywind'; @theme { --breakpoint-*: initial; --breakpoint-tab: 50rem; "
        "--breakpoint-dyn: calc(40rem + 2px); }"
    )
    cont_custom = resolve_builtin_utility(
        parse_candidate("container"), Theme.from_stylesheet(sheet)
    )
    assert cont_custom is not None
    assert [s.wrappers[0] for s in cont_custom.sub_rules] == [
        "@media (width >= 50rem)",
        "@media (width >= calc(40rem + 2px))",
    ]


def test_all_315_functional_roots_and_70_negatives_covered() -> None:
    theme = Theme.defaults()
    assert len(FUNCTIONAL_ROOTS) == 245
    assert len(NEGATABLE_ROOTS) == 70
    assert len(FUNCTIONAL_ROOTS) + len(NEGATABLE_ROOTS) == 315
    assert FUNCTIONAL_ROOTS.keys() >= NEGATABLE_ROOTS

    samples: dict[str, str] = {
        "inset": "inset-4",
        "inset-x": "inset-x-4",
        "inset-y": "inset-y-4",
        "inset-s": "inset-s-4",
        "inset-e": "inset-e-4",
        "inset-bs": "inset-bs-4",
        "inset-be": "inset-be-4",
        "start": "start-4",
        "end": "end-4",
        "top": "top-1/2",
        "right": "right-4",
        "bottom": "bottom-4",
        "left": "left-4",
        "z": "z-10",
        "order": "order-first",
        "columns": "columns-3",
        "aspect": "aspect-4/3",
        "contain": "contain-[strict]",
        "object": "object-[50%,50%]",
        "p": "p-4",
        "px": "px-4",
        "py": "py-2",
        "ps": "ps-2",
        "pe": "pe-2",
        "pbs": "pbs-2",
        "pbe": "pbe-2",
        "pt": "pt-0",
        "pr": "pr-2",
        "pb": "pb-0",
        "pl": "pl-2",
        "m": "m-auto",
        "mx": "mx-auto",
        "my": "my-4",
        "ms": "ms-4",
        "me": "me-4",
        "mbs": "mbs-4",
        "mbe": "mbe-4",
        "mt": "mt-4",
        "mr": "mr-4",
        "mb": "mb-0",
        "ml": "ml-4",
        "space-x": "space-x-4",
        "space-y": "space-y-4",
        "size": "size-4",
        "w": "w-1/2",
        "min-w": "min-w-full",
        "max-w": "max-w-prose",
        "max-w-screen": "max-w-screen-md",
        "h": "h-screen",
        "min-h": "min-h-screen",
        "max-h": "max-h-96",
        "inline": "inline-4",
        "min-inline": "min-inline-4",
        "max-inline": "max-inline-md",
        "block": "block-4",
        "min-block": "min-block-4",
        "max-block": "max-block-4",
        "basis": "basis-1/2",
        "flex": "flex-1",
        "grow": "grow",
        "shrink": "shrink-0",
        "flex-grow": "flex-grow-0",
        "flex-shrink": "flex-shrink-0",
        "grid-cols": "grid-cols-12",
        "grid-rows": "grid-rows-subgrid",
        "col": "col-2",
        "col-span": "col-span-full",
        "col-start": "col-start-1",
        "col-end": "col-end-auto",
        "row": "row-auto",
        "row-span": "row-span-2",
        "row-start": "row-start-1",
        "row-end": "row-end-2",
        "auto-cols": "auto-cols-fr",
        "auto-rows": "auto-rows-min",
        "gap": "gap-4",
        "gap-x": "gap-x-2",
        "gap-y": "gap-y-2",
        "content": "content-['foo\\_bar']",
        "text": "text-lg/7",
        "leading": "leading-tight",
        "tracking": "tracking-wide",
        "line-clamp": "line-clamp-3",
        "indent": "indent-4",
        "align": "align-[middle]",
        "font": "font-sans",
        "font-features": "font-features-['smcp']",
        "font-stretch": "font-stretch-50%",
        "placeholder": "placeholder-slate-400",
        "decoration": "decoration-2",
        "underline-offset": "underline-offset-4",
        "list": "list-disc",
        "list-image": "list-image-none",
        "tab": "tab-4",
        "bg": "bg-teal-700/80",
        "bg-size": "bg-size-[10px]",
        "bg-position": "bg-position-[10px_20px]",
        "bg-linear": "bg-linear-to-r",
        "bg-radial": "bg-radial",
        "bg-conic": "bg-conic-45",
        "from": "from-red-500",
        "via": "via-amber-500",
        "to": "to-teal-500",
        "mask": "mask-[url(/a_b.png)]",
        "mask-size": "mask-size-[10px]",
        "mask-position": "mask-position-[center]",
        "mask-x-from": "mask-x-from-50%",
        "mask-x-to": "mask-x-to-4",
        "mask-y-from": "mask-y-from-[10px]",
        "mask-y-to": "mask-y-to-red-500/50",
        "mask-t-from": "mask-t-from-4",
        "mask-t-to": "mask-t-to-4",
        "mask-r-from": "mask-r-from-4",
        "mask-r-to": "mask-r-to-4",
        "mask-b-from": "mask-b-from-4",
        "mask-b-to": "mask-b-to-4",
        "mask-l-from": "mask-l-from-4",
        "mask-l-to": "mask-l-to-4",
        "mask-linear": "mask-linear-45",
        "mask-linear-from": "mask-linear-from-50%",
        "mask-linear-to": "mask-linear-to-red-500/50",
        "mask-radial": "mask-radial-[10px]",
        "mask-radial-at": "mask-radial-at-center",
        "mask-radial-from": "mask-radial-from-[10px]",
        "mask-radial-to": "mask-radial-to-4",
        "mask-conic": "mask-conic-45",
        "mask-conic-from": "mask-conic-from-4",
        "mask-conic-to": "mask-conic-to-4",
        "rounded": "rounded",
        "rounded-s": "rounded-s-lg",
        "rounded-e": "rounded-e-lg",
        "rounded-t": "rounded-t-xl",
        "rounded-r": "rounded-r-none",
        "rounded-b": "rounded-b-full",
        "rounded-l": "rounded-l-[10px]",
        "rounded-ss": "rounded-ss-sm",
        "rounded-se": "rounded-se-sm",
        "rounded-ee": "rounded-ee-sm",
        "rounded-es": "rounded-es-sm",
        "rounded-tl": "rounded-tl-md",
        "rounded-tr": "rounded-tr-md",
        "rounded-br": "rounded-br-md",
        "rounded-bl": "rounded-bl-md",
        "border": "border",
        "border-x": "border-x-2",
        "border-y": "border-y-red-500",
        "border-s": "border-s-[3px]",
        "border-e": "border-e-(--bw)",
        "border-bs": "border-bs",
        "border-be": "border-be-2",
        "border-t": "border-t-slate-200/50",
        "border-r": "border-r-0",
        "border-b": "border-b-4",
        "border-l": "border-l-(length:--bw)",
        "border-spacing": "border-spacing-4",
        "border-spacing-x": "border-spacing-x-2",
        "border-spacing-y": "border-spacing-y-2",
        "divide": "divide-slate-200",
        "divide-x": "divide-x-2",
        "divide-y": "divide-y",
        "outline": "outline-2",
        "outline-offset": "outline-offset-4",
        "ring": "ring",
        "inset-ring": "inset-ring",
        "ring-offset": "ring-offset-2",
        "opacity": "opacity-50",
        "shadow": "shadow-lg/50",
        "inset-shadow": "inset-shadow-sm",
        "text-shadow": "text-shadow-lg/50",
        "filter": "filter-[blur(4px)]",
        "blur": "blur",
        "brightness": "brightness-110",
        "contrast": "contrast-125",
        "grayscale": "grayscale",
        "hue-rotate": "hue-rotate-90",
        "invert": "invert",
        "saturate": "saturate-150",
        "sepia": "sepia",
        "drop-shadow": "drop-shadow",
        "backdrop-filter": "backdrop-filter-[blur(4px)]",
        "backdrop-blur": "backdrop-blur-md",
        "backdrop-brightness": "backdrop-brightness-90",
        "backdrop-contrast": "backdrop-contrast-110",
        "backdrop-grayscale": "backdrop-grayscale",
        "backdrop-hue-rotate": "backdrop-hue-rotate-30",
        "backdrop-invert": "backdrop-invert",
        "backdrop-opacity": "backdrop-opacity-80",
        "backdrop-saturate": "backdrop-saturate-125",
        "backdrop-sepia": "backdrop-sepia",
        "transition": "transition",
        "duration": "duration-200",
        "delay": "delay-100",
        "ease": "ease-in-out",
        "animate": "animate-spin",
        "will-change": "will-change-[transform]",
        "transform": "transform-[translateX(10px)]",
        "origin": "origin-top-right",
        "perspective": "perspective-normal",
        "perspective-origin": "perspective-origin-center",
        "translate": "translate-4",
        "translate-x": "translate-x-1/2",
        "translate-y": "translate-y-4",
        "translate-z": "translate-z-4",
        "scale": "scale-105",
        "scale-x": "scale-x-50",
        "scale-y": "scale-y-75",
        "scale-z": "scale-z-100",
        "rotate": "rotate-45",
        "rotate-x": "rotate-x-45",
        "rotate-y": "rotate-y-45",
        "rotate-z": "rotate-z-45",
        "skew": "skew-6",
        "skew-x": "skew-x-6",
        "skew-y": "skew-y-6",
        "zoom": "zoom-4",
        "accent": "accent-teal-500",
        "caret": "caret-red-500",
        "cursor": "cursor-[grab]",
        "scroll-m": "scroll-m-4",
        "scroll-mx": "scroll-mx-4",
        "scroll-my": "scroll-my-4",
        "scroll-ms": "scroll-ms-4",
        "scroll-me": "scroll-me-4",
        "scroll-mbs": "scroll-mbs-4",
        "scroll-mbe": "scroll-mbe-4",
        "scroll-mt": "scroll-mt-4",
        "scroll-mr": "scroll-mr-4",
        "scroll-mb": "scroll-mb-4",
        "scroll-ml": "scroll-ml-4",
        "scroll-p": "scroll-p-4",
        "scroll-px": "scroll-px-4",
        "scroll-py": "scroll-py-4",
        "scroll-ps": "scroll-ps-4",
        "scroll-pe": "scroll-pe-4",
        "scroll-pbs": "scroll-pbs-4",
        "scroll-pbe": "scroll-pbe-4",
        "scroll-pt": "scroll-pt-4",
        "scroll-pr": "scroll-pr-4",
        "scroll-pb": "scroll-pb-4",
        "scroll-pl": "scroll-pl-4",
        "scrollbar-thumb": "scrollbar-thumb-red-500",
        "scrollbar-track": "scrollbar-track-slate-200",
        "fill": "fill-red-500",
        "stroke": "stroke-2",
        "@container": "@container/card",
    }
    assert set(samples) == set(FUNCTIONAL_ROOTS)
    for root, sample in samples.items():
        parsed = parse_candidate(sample)
        assert parsed is not None, f"Failed parse for {root}: {sample}"
        res = resolve_functional_utility(parsed, theme)
        assert res is not None, f"Failed resolve for {root}: {sample}"
        assert res.declarations, f"Empty declarations for {root}: {sample}"

    for neg_root in NEGATABLE_ROOTS:
        cand = "-tracking-tight" if neg_root == "tracking" else f"-{neg_root}-4"
        parsed = parse_candidate(cand)
        assert parsed is not None, neg_root
        res = resolve_functional_utility(parsed, theme)
        assert res is not None, f"Failed negative {cand}"
        assert res.declarations, f"Empty negative declarations {cand}"

    assert _resolve_decls("mask-x-from-4") == (
        ("mask-image", "var(--tw-mask-linear), var(--tw-mask-radial), var(--tw-mask-conic)"),
        ("mask-composite", "intersect"),
        (
            "--tw-mask-linear",
            "var(--tw-mask-left), var(--tw-mask-right), var(--tw-mask-bottom), var(--tw-mask-top)",
        ),
        (
            "--tw-mask-right",
            "linear-gradient(to right, var(--tw-mask-right-from-color) "
            "var(--tw-mask-right-from-position), var(--tw-mask-right-to-color) "
            "var(--tw-mask-right-to-position))",
        ),
        ("--tw-mask-right-from-position", "calc(var(--spacing) * 4)"),
        (
            "--tw-mask-left",
            "linear-gradient(to left, var(--tw-mask-left-from-color) "
            "var(--tw-mask-left-from-position), var(--tw-mask-left-to-color) "
            "var(--tw-mask-left-to-position))",
        ),
        ("--tw-mask-left-from-position", "calc(var(--spacing) * 4)"),
    )
    assert _resolve_decls("mask-x-to-4")[4] == (
        "--tw-mask-right-to-position",
        "calc(var(--spacing) * 4)",
    )
    assert _resolve_decls("mask-y-from-4")[4] == (
        "--tw-mask-top-from-position",
        "calc(var(--spacing) * 4)",
    )
    assert _resolve_decls("mask-y-to-4")[4] == (
        "--tw-mask-top-to-position",
        "calc(var(--spacing) * 4)",
    )


def test_drop_shadow_and_shadow_wrapping_alpha_and_used_vars() -> None:
    theme = Theme.defaults()

    # C3 / R1-H2 / C2-F-01: drop-shadow wraps every layer in drop-shadow(...) joined by spaces.
    ds = resolve_builtin_utility(parse_candidate("drop-shadow"), theme)
    assert ds is not None
    assert ds.declarations == (
        (
            "--tw-drop-shadow-size",
            "drop-shadow(0 1px 2px var(--tw-drop-shadow-color, rgb(0 0 0 / 0.1))) "
            "drop-shadow(0 1px 1px var(--tw-drop-shadow-color, rgb(0 0 0 / 0.06)))",
        ),
        (
            "--tw-drop-shadow",
            "drop-shadow(0 1px 2px rgb(0 0 0 / 0.1)) drop-shadow(0 1px 1px rgb(0 0 0 / 0.06))",
        ),
        ("filter", FILTER_CHAIN),
    )
    assert ds.used_vars == frozenset()

    ds50 = resolve_builtin_utility(parse_candidate("drop-shadow/50"), theme)
    assert ds50 is not None
    assert ds50.declarations == (
        ("--tw-drop-shadow-alpha", "50%"),
        (
            "--tw-drop-shadow-size",
            "drop-shadow(0 1px 2px var(--tw-drop-shadow-color, "
            "oklab(from rgb(0 0 0 / 0.1) l a b / 50%))) "
            "drop-shadow(0 1px 1px var(--tw-drop-shadow-color, "
            "oklab(from rgb(0 0 0 / 0.06) l a b / 50%)))",
        ),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
        ("filter", FILTER_CHAIN),
    )

    ds_md = resolve_builtin_utility(parse_candidate("drop-shadow-md"), theme)
    assert ds_md is not None
    assert ds_md.declarations == (
        (
            "--tw-drop-shadow-size",
            "drop-shadow(0 3px 3px var(--tw-drop-shadow-color, rgb(0 0 0 / 0.12)))",
        ),
        ("--tw-drop-shadow", "drop-shadow(var(--drop-shadow-md))"),
        ("filter", FILTER_CHAIN),
    )
    assert ds_md.used_vars == frozenset({"--drop-shadow-md"})

    ds_lg50 = resolve_builtin_utility(parse_candidate("drop-shadow-lg/50"), theme)
    assert ds_lg50 is not None
    assert ds_lg50.declarations == (
        ("--tw-drop-shadow-alpha", "50%"),
        (
            "--tw-drop-shadow-size",
            "drop-shadow(0 4px 4px var(--tw-drop-shadow-color, "
            "oklab(from rgb(0 0 0 / 0.15) l a b / 50%)))",
        ),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
        ("filter", FILTER_CHAIN),
    )
    assert ds_lg50.used_vars == frozenset()

    ds_red = resolve_builtin_utility(parse_candidate("drop-shadow-red-500"), theme)
    assert ds_red is not None
    assert ds_red.declarations == (
        (
            "--tw-drop-shadow-color",
            "color-mix(in oklab, var(--color-red-500) var(--tw-drop-shadow-alpha), transparent)",
        ),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
    )
    assert _resolve_decls("drop-shadow-[0_4px_4px_red]/50") == (
        ("--tw-drop-shadow-alpha", "50%"),
        (
            "--tw-drop-shadow-size",
            "drop-shadow(0 4px 4px var(--tw-drop-shadow-color, oklab(from red l a b / 50%)))",
        ),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
        ("filter", FILTER_CHAIN),
    )
    assert _resolve_decls("drop-shadow-[var(--ds)]") == (
        ("--tw-drop-shadow-size", "drop-shadow(var(--ds))"),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
        ("filter", FILTER_CHAIN),
    )
    assert _resolve_decls("drop-shadow-(--ds)") == (
        ("--tw-drop-shadow-size", "drop-shadow(var(--ds))"),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
        ("filter", FILTER_CHAIN),
    )
    assert _resolve_decls("shadow-[0_4px_6px_red]/50") == (
        ("--tw-shadow-alpha", "50%"),
        ("--tw-shadow", "0 4px 6px var(--tw-shadow-color, oklab(from red l a b / 50%))"),
        ("box-shadow", BOX_SHADOW_STACK),
    )
    assert _resolve_decls("shadow-[var(--sh)]") == (
        ("--tw-shadow", "var(--sh)"),
        ("box-shadow", BOX_SHADOW_STACK),
    )
    assert _resolve_decls("text-shadow-[var(--ts)]") == (("text-shadow", "var(--ts)"),)
    assert _resolve_decls("inset-shadow-[var(--ish)]") == (
        ("--tw-inset-shadow", "inset var(--ish)"),
        ("box-shadow", BOX_SHADOW_STACK),
    )

    # R1-L1: avoid leaking unused --shadow-lg / --text-shadow-lg / --inset-shadow-sm into used_vars.
    assert resolve_builtin_utility(parse_candidate("shadow-lg"), theme).used_vars == frozenset()
    assert (
        resolve_builtin_utility(parse_candidate("text-shadow-lg"), theme).used_vars == frozenset()
    )
    assert (
        resolve_builtin_utility(parse_candidate("inset-shadow-sm"), theme).used_vars == frozenset()
    )
    assert wrap_drop_shadow_layers("drop-shadow(0 1px 2px red), 0 2px 3px blue") == (
        "drop-shadow(0 1px 2px red) drop-shadow(0 2px 3px blue)"
    )

    # M7 / C2-F-07: paren-balanced shadow scanner preserves nested rgb(from var(--c) ...).
    nested = "0 2px 4px rgb(from var(--c) r g b / 0.5)"
    norm = normalize_shadow_var_refs(nested, "--tw-shadow-color")
    assert norm == "0 2px 4px var(--tw-shadow-color, rgb(from var(--c) r g b / 0.5))"
    assert apply_shadow_opacity(norm, "50%") == (
        "0 2px 4px var(--tw-shadow-color, oklab(from rgb(from var(--c) r g b / 0.5) l a b / 50%))"
    )
    sh_var_a = resolve_builtin_utility(parse_candidate("shadow-[0_4px_6px_var(--c)]/50"), theme)
    assert sh_var_a is not None
    assert ("--tw-shadow", "0 4px 6px var(--tw-shadow-color, var(--c))") in sh_var_a.declarations
    assert sh_var_a.sub_rules[0].wrappers == ("@supports (color: lab(from red l a b))",)
    assert sh_var_a.sub_rules[0].declarations == (
        ("--tw-shadow", "0 4px 6px var(--tw-shadow-color, oklab(from var(--c) l a b / 50%))"),
    )
    assert _resolve_decls("shadow-[0_4px_6px_#ff0000]/50")[1] == (
        "--tw-shadow",
        "0 4px 6px var(--tw-shadow-color, oklab(from #ff0000 l a b / 50%))",
    )
    assert _resolve_decls("shadow-[calc(1px+1px)_4px_#ff0000]/50")[1] == (
        "--tw-shadow",
        "calc(1px+1px) 4px var(--tw-shadow-color, oklab(from #ff0000 l a b / 50%))",
    )
    assert apply_shadow_opacity("0 2px 4px 'a,b' rgb(1 2 3)", "50%") == (
        "0 2px 4px 'a,b' oklab(from rgb(1 2 3) l a b / 50%)"
    )
    unclosed = "rgb(" + "1 " * 200
    assert apply_shadow_opacity(unclosed, "50%") == unclosed


def test_overloaded_var_precedence_named_colors_and_var_underscores() -> None:
    # C4 / R1-H3 / R2-B5 / C2-F-02: all overloaded roots route bare [var(--x)] correctly.
    assert _resolve_decls("bg-[var(--brand)]") == (("background-color", "var(--brand)"),)
    assert _resolve_decls("bg-[var(--brand)]/50") == (
        ("background-color", "color-mix(in srgb, var(--brand) 50%, transparent)"),
    )
    assert _resolve_decls("text-[var(--brand)]") == (("color", "var(--brand)"),)
    assert _resolve_decls("border-[var(--bd)]") == (("border-color", "var(--bd)"),)
    assert _resolve_decls("border-[var(--bd)]/50") == (
        ("border-color", "color-mix(in srgb, var(--bd) 50%, transparent)"),
    )
    assert _resolve_decls("ring-[var(--r)]") == (("--tw-ring-color", "var(--r)"),)
    assert _resolve_decls("ring-[var(--r)]/50") == (
        ("--tw-ring-color", "color-mix(in srgb, var(--r) 50%, transparent)"),
    )
    assert _resolve_decls("outline-[var(--o)]") == (("outline-color", "var(--o)"),)
    assert _resolve_decls("outline-[var(--o)]/50") == (
        ("outline-color", "color-mix(in srgb, var(--o) 50%, transparent)"),
    )
    assert _resolve_decls("stroke-[var(--s)]") == (("stroke", "var(--s)"),)
    assert _resolve_decls("decoration-[var(--d)]") == (("text-decoration-color", "var(--d)"),)
    assert _resolve_decls("from-[var(--g)]")[0] == ("--tw-gradient-from", "var(--g)")
    assert _resolve_decls("via-[var(--g)]")[0] == ("--tw-gradient-via", "var(--g)")
    assert _resolve_decls("to-[var(--g)]")[0] == ("--tw-gradient-to", "var(--g)")
    assert _resolve_decls("border-[length:var(--bw)]") == (
        ("border-style", "var(--tw-border-style)"),
        ("border-width", "var(--bw)"),
    )
    assert _resolve_decls("text-[length:var(--sz)]") == (("font-size", "var(--sz)"),)
    assert _resolve_decls("bg-[length:var(--sz)]") == (("background-size", "var(--sz)"),)
    assert _resolve_decls("bg-[position:var(--pos)]") == (("background-position", "var(--pos)"),)
    assert _resolve_decls("divide-x-[var(--dw)]")[0] == ("--tw-divide-x-reverse", "0")
    assert _resolve_decls("mask-x-from-[var(--m)]")[4] == (
        "--tw-mask-right-from-position",
        "var(--m)",
    )

    # H4 / C2-F-03: underscores preserved inside var(--my_var) heads, decoded in fallback.
    assert _resolve_decls("bg-[var(--my_var)]") == (("background-color", "var(--my_var)"),)
    assert _resolve_decls("p-[var(--my_var)]") == (("padding", "var(--my_var)"),)
    assert _resolve_decls("w-[calc(var(--my_var)+1px)]") == (("width", "calc(var(--my_var)+1px)"),)
    assert _resolve_decls("text-[var(--my_var)]") == (("color", "var(--my_var)"),)
    assert decode_arbitrary_value("var(--my_var,_var(--other_var))") == (
        "var(--my_var, var(--other_var))"
    )
    assert decode_arbitrary_value("var(--my_var,1px_solid_red)") == "var(--my_var,1px solid red)"

    # H5 / C2-F-04 / R2-LOW-9: standard CSS Color Level 4 named & system colors.
    for cname in ("gold", "crimson", "indigo", "cornflowerblue", "salmon", "hotpink", "canvastext"):
        assert is_color_like(cname), cname
        assert _resolve_decls(f"bg-[{cname}]") == (("background-color", cname),)
        assert _resolve_decls(f"border-[{cname}]") == (("border-color", cname),)
    assert _resolve_decls("drop-shadow-[hotpink]")[0] == (
        "--tw-drop-shadow-color",
        "color-mix(in oklab, hotpink var(--tw-drop-shadow-alpha), transparent)",
    )


def test_gradients_scale_used_vars_opacity_and_spacing_reset() -> None:
    theme = Theme.defaults()

    # H6 / C2-F-05: gradient hue interpolation & @supports.
    lin = resolve_builtin_utility(parse_candidate("bg-linear-to-r"), theme)
    assert lin is not None
    assert len(lin.sub_rules) == 1
    assert lin.sub_rules[0].wrappers == (LINEAR_GRADIENT_SUPPORTS,)
    assert lin.sub_rules[0].declarations == (("--tw-gradient-position", "to right in oklab"),)

    lin_oklch = resolve_builtin_utility(parse_candidate("bg-linear-to-r/oklch"), theme)
    assert lin_oklch is not None
    assert lin_oklch.declarations == (
        ("--tw-gradient-position", "to right"),
        ("background-image", "linear-gradient(var(--tw-gradient-stops))"),
    )
    assert lin_oklch.sub_rules[0].wrappers == (LINEAR_GRADIENT_SUPPORTS,)
    assert lin_oklch.sub_rules[0].declarations == (("--tw-gradient-position", "to right in oklch"),)

    for mode in ("longer", "shorter", "increasing", "decreasing"):
        res = resolve_builtin_utility(parse_candidate(f"bg-linear-to-r/{mode}"), theme)
        assert res is not None
        assert res.declarations[0] == ("--tw-gradient-position", "to right")
        assert res.sub_rules[0].wrappers == (LINEAR_GRADIENT_SUPPORTS,)
        assert res.sub_rules[0].declarations == (
            ("--tw-gradient-position", f"to right in oklch {mode} hue"),
        )
    lin45 = resolve_builtin_utility(parse_candidate("bg-linear-45/longer"), theme)
    assert lin45 is not None
    assert lin45.sub_rules[0].declarations == (
        ("--tw-gradient-position", "45deg in oklch longer hue"),
    )
    assert _resolve_decls("bg-conic/longer") == (
        ("--tw-gradient-position", "in oklch longer hue"),
        ("background-image", "conic-gradient(var(--tw-gradient-stops))"),
    )
    assert _resolve_decls("bg-radial-[at_25%_25%]") == (
        ("--tw-gradient-position", "at 25% 25%"),
        ("background-image", "radial-gradient(var(--tw-gradient-stops, at 25% 25%))"),
    )
    assert resolve_builtin_utility(parse_candidate("bg-radial-[at_25%_25%]/oklch"), theme) is None
    assert (
        resolve_builtin_utility(parse_candidate("bg-radial-[circle_at_top]/oklch"), theme) is None
    )

    # M1 / R1-M1 / C2-F-06: scale 2-axis vs scale-z 3-axis.
    assert _resolve_decls("scale-4") == (
        ("--tw-scale-x", "4%"),
        ("--tw-scale-y", "4%"),
        ("--tw-scale-z", "4%"),
        ("scale", "var(--tw-scale-x) var(--tw-scale-y)"),
    )
    assert _resolve_decls("-scale-4") == (
        ("--tw-scale-x", "calc(4% * -1)"),
        ("--tw-scale-y", "calc(4% * -1)"),
        ("--tw-scale-z", "calc(4% * -1)"),
        ("scale", "var(--tw-scale-x) var(--tw-scale-y)"),
    )
    assert _resolve_decls("scale-95")[3] == ("scale", "var(--tw-scale-x) var(--tw-scale-y)")
    assert _resolve_decls("scale-[1.2]")[3] == ("scale", "var(--tw-scale-x) var(--tw-scale-y)")
    assert _resolve_decls("scale-z-50") == (
        ("--tw-scale-z", "50%"),
        ("scale", "var(--tw-scale-x) var(--tw-scale-y) var(--tw-scale-z)"),
    )

    # M2 / R1-M2 / R2-B7: all 10 css_var branches record theme vars in used_vars.
    var_sheet = parse_css('@import "pywind"; @theme { --my-len: 3px; --my-col: #123456; }')
    vtheme = Theme.from_stylesheet(var_sheet)
    for root in ("decoration", "outline", "ring", "ring-offset", "stroke"):
        rl = resolve_builtin_utility(parse_candidate(f"{root}-(length:--my-len)"), vtheme)
        assert rl is not None, root
        assert "--my-len" in rl.used_vars, root
        rc = resolve_builtin_utility(parse_candidate(f"{root}-(color:--my-col)"), vtheme)
        assert rc is not None, root
        assert "--my-col" in rc.used_vars, root

    # R1-L6: animate-[go,2s] records keyframe ref via identifier regex.
    kf_theme = Theme.from_stylesheet(
        parse_css('@import "pywind"; @theme { @keyframes go { to { opacity: 1; } } }')
    )
    anim = resolve_builtin_utility(parse_candidate("animate-[go,2s]"), kf_theme)
    assert anim is not None
    assert "go" in anim.used_keyframes

    # M8 / C2-F-08: p-0 disabled after --*: initial or --spacing-*: initial.
    for reset_css in (
        "@import 'pywind'; @theme { --*: initial; }",
        "@import 'pywind'; @theme { --spacing-*: initial; }",
    ):
        rt = Theme.from_stylesheet(parse_css(reset_css))
        assert resolve_builtin_utility(parse_candidate("p-0"), rt) is None
        assert resolve_line_height_modifier("0", rt, set()) is None

    # M9 / C2-F-09: bg-red-500/100.0 rejected while /100 and /50.5 stay accepted.
    assert resolve_builtin_utility(parse_candidate("bg-red-500/100.0"), theme) is None
    assert resolve_builtin_utility(parse_candidate("bg-red-500/50.5"), theme) is not None
    assert _resolve_decls("bg-white/100") == (("background-color", "var(--color-white)"),)


def test_modifiers_colors_typography_and_theme_resets() -> None:
    theme = Theme.defaults()
    assert theme.lookup("color", "black") == "#000"
    for fam in ("mauve", "olive", "mist", "taupe"):
        assert _resolve_decls(f"bg-{fam}-500") == (("background-color", f"var(--color-{fam}-500)"),)

    sy = resolve_builtin_utility(parse_candidate("space-y-4"), theme)
    assert sy is not None
    assert sy.selector_template == ":where(& > :not(:last-child))"
    assert dict(sy.declarations)["margin-block-start"].startswith("calc(")
    assert _resolve_decls("zoom-4") == (("zoom", "4%"),)

    ring_val = dict(_resolve_decls("ring"))["--tw-ring-shadow"]
    assert "1px" in ring_val
    assert "currentcolor" in ring_val
    assert _resolve_decls("text-[shadow:1px_1px_2px_black]") == (("color", "1px 1px 2px black"),)

    bg80 = resolve_builtin_utility(parse_candidate("bg-teal-700/80"), theme)
    assert bg80 is not None
    assert len(bg80.sub_rules) == 1
    assert "color-mix(in srgb," in bg80.declarations[0][1]
    assert (
        "color-mix(in oklab, var(--color-teal-700) 80%, transparent)"
        in (bg80.sub_rules[0].declarations[0][1])
    )
    assert "--color-teal-700" in bg80.used_vars
    assert "37%" in _resolve_decls("bg-teal-700/[0.37]")[0][1]
    assert "var(--my-alpha)" in _resolve_decls("bg-teal-700/(--my-alpha)")[0][1]
    assert resolve_builtin_utility(parse_candidate("bg-teal-700/150"), theme) is None
    assert resolve_builtin_utility(parse_candidate("bg-teal-700/bad"), theme) is None

    assert dict(_resolve_decls("text-lg/7"))["line-height"] == "calc(var(--spacing) * 7)"
    assert dict(_resolve_decls("text-lg/tight"))["line-height"] == "var(--leading-tight)"
    assert dict(_resolve_decls("text-lg/none"))["line-height"] == "1"
    assert dict(_resolve_decls("text-lg/[1.3]"))["line-height"] == "1.3"
    assert dict(_resolve_decls("text-[20px]/[1.2]"))["line-height"] == "1.2"
    assert dict(_resolve_decls("text-lg/(--lh)"))["line-height"] == "var(--lh)"
    assert resolve_builtin_utility(parse_candidate("text-lg/nope"), theme) is None
    assert _resolve_decls("bg-[url('/a_b.png')]") == (("background-image", "url('/a_b.png')"),)
    assert _resolve_decls("grid-cols-[1fr,2fr]") == (("grid-template-columns", "1fr,2fr"),)
    assert _resolve_decls("grid-cols-[1fr_500px_2fr]") == (
        ("grid-template-columns", "1fr 500px 2fr"),
    )
    assert _resolve_decls("z-auto") == (("z-index", "auto"),)

    reset_sheet = parse_css(
        "@import 'pywind'; @theme { --spacing-*: initial; --radius-*: initial; "
        "--blur-*: initial; --shadow-*: initial; --drop-shadow-*: initial; }"
    )
    rtheme = Theme.from_stylesheet(reset_sheet)
    for gone in (
        "p-4",
        "text-lg/7",
        "mask-x-from-4",
        "mask-linear-to-4",
        "rounded",
        "shadow",
        "blur",
        "drop-shadow",
    ):
        assert resolve_builtin_utility(parse_candidate(gone), rtheme) is None


def test_parser_security_unicode_controls_and_100kb_stress() -> None:
    assert parse_candidate("!p-4").important is True
    assert parse_candidate("p-4!").important is True
    assert parse_candidate("hover:p-4!").important is True
    assert parse_candidate("hover:!p-4").important is True
    for bad_imp in ("!hover:p-4", "!p-4!", "!!p-4", "p-4!!", "hover:!", "-!m-4", "-[color:red]"):
        assert parse_candidate(bad_imp) is None

    assert parse_candidate("w-[calc(100%-2rem)]").arbitrary_value == "calc(100%-2rem)"
    assert decode_arbitrary_value("1fr,2fr") == "1fr,2fr"
    assert decode_arbitrary_value("50%,50%") == "50%,50%"
    assert decode_arbitrary_value("'foo\\_bar'") == "'foo_bar'"
    assert decode_arbitrary_value("'foo_bar'") == "'foo bar'"
    assert decode_arbitrary_value("url('/a_b.png')") == "url('/a_b.png')"
    assert decode_arbitrary_value("url(/a_b.png)") == "url(/a_b.png)"
    assert decode_arbitrary_value("oklch(0.6_0.2_25_/_0.5)") == "oklch(0.6 0.2 25 / 0.5)"

    for unsafe in (
        "10\\3bpx",
        "10\\\\3bpx",
        "url(javascript:alert(1))",
        "url(vbscript:msgbox(1))",
        "expression(alert(1))",
        "url(\u00a0javascript:alert(1))",
        "url(\u2000javascript:alert(1))",
        "a\u2028b",
        "a\x9bb",
        "a\ud800b",
        "a\ufeffb",
        "a\u202eb",
        "a\u200bb",
        "a\x00b",
        "a)b",
        "a" * 9000,
        "a(" * 40 + ")" * 40,
    ):
        assert decode_arbitrary_value(unsafe) is None, f"Should reject {unsafe!r}"

    assert is_safe_arbitrary_value("calc(100% - 2rem)")
    assert is_safe_arbitrary_value("'a'") is True
    assert is_safe_arbitrary_value("fooexpression(1)") is True
    for bad_val in (
        "red; background: blue",
        "red}",
        "</style><script>",
        "red/*comment*/",
        "a*/b",
        "red\x00",
        "calc(100%",
        "[a)",
        "url('javascript:alert(1)')",
        "url(foo)_url(javascript:alert(1))",
        "url(\u00a0javascript:alert(1))",
        "a\x80b",
        "a\ud800b",
        "a\u202eb",
        "a" * 9000,
        "[" * 40 + "]" * 40,
    ):
        assert not is_safe_arbitrary_value(bad_val), f"Should reject {bad_val!r}"

    for bad_cand in (
        "",
        "p-4 ",
        "p-4\n",
        "p-[10px\x9b]",
        "content-['\u202e']",
        "content-['\ud800']",
        ":p-4",
        "hover::p-4",
        "hover:",
        "bg-red-500/50/20",
        "bg-red-500/",
        "/50",
        "--foo",
        "-",
        "(foo)",
        "w-[]",
        "bg-()",
        "w-[10px",
        "w-[10px]foo",
        "w-[10px]-[20px]",
        "text-[color:]",
        "bg-(bad:foo)",
        "bg-(123:--x)",
        "bg-(--bad!name)",
        "[color:red]/50",
        "[&_p]",
        "[]",
        "[color:]",
        "[a;b:c]",
        "[color:red]extra",
        "[-bad!name:red]",
        "[1bad:red]",
        "[-1:red]",
    ):
        assert parse_candidate(bad_cand) is None, f"Should reject {bad_cand!r}"

    start = time.monotonic()
    assert parse_candidate("w-[" + "a" * 100_000 + "]") is None
    assert parse_candidate("hover:" * 40 + "p-4") is None
    assert parse_candidate("w-[" + "(" * 40 + "1" + ")" * 40 + "]") is None
    assert time.monotonic() - start < 0.2


def test_helpers_predicates_4300_digit_ints_and_line_height_hints() -> None:
    theme = Theme.defaults()
    # H3 / R2-B2: 4400-digit integer strings must not raise ValueError.
    huge = "9" * 4400
    assert is_pos_int(huge) is True
    assert is_pos_int("0" * 4400) is False
    assert parse_fraction_expr("1", huge) == f"calc(1 / {huge} * 100%)"
    assert parse_fraction_expr("1", "0" * 4400) is None
    assert parse_raw_ratio("1", huge) == f"1/{huge}"
    assert parse_raw_ratio("1", "0" * 4400) is None
    for cand in (
        f"grid-cols-{huge}",
        f"col-span-{huge}",
        f"row-span-{huge}",
        f"w-1/{huge}",
        f"aspect-1/{huge}",
    ):
        assert resolve_builtin_utility(parse_candidate(cand), theme) is not None

    # R2-LOW-6: \Z rejects trailing newline in direct helper calls.
    assert not is_nonneg_int("12\n")
    assert not is_nonneg_number("1.5\n")
    assert not is_valid_css_ident("foo\n")
    assert not is_valid_css_var_name("--foo\n")

    # R1-L5 / R2-B5: empty comma segments rejected by is_position_like.
    assert not is_position_like(",,,")
    assert not is_position_like("50%,")
    assert is_position_like("50%,50%")
    assert resolve_builtin_utility(parse_candidate("bg-[,,,]"), theme) is None

    # R1-L4 / R2-LOW-7: hyphenated unknown hints rejected by resolve_line_height_modifier.
    assert resolve_line_height_modifier("[foo-bar:1.5]", theme, set()) is None
    assert resolve_line_height_modifier("[length:2rem]", theme, set()) == "2rem"
    assert resolve_line_height_modifier("[color:red]", theme, set()) is None
    assert resolve_line_height_modifier("0", theme, set()) == "0px"
    assert resolve_line_height_modifier("(bad)", theme, set()) is None
    assert resolve_line_height_modifier("[--x]", theme, set()) is None

    assert is_nonneg_number("0.5")
    assert not is_nonneg_number("-1")
    assert is_signed_number("-1.5")
    assert not is_signed_number("abc")
    assert is_nonneg_int("42")
    assert not is_nonneg_int("4.2")
    assert is_pos_int("1")
    assert not is_pos_int("0")
    assert is_percentage("50%")
    assert not is_percentage("50")
    assert is_valid_css_var_name("--brand")
    assert not is_valid_css_var_name("--")
    assert is_valid_css_ident("card_1")
    assert not is_valid_css_ident("1card")
    assert is_length_like("10px")
    assert is_length_like("0")
    assert is_length_like("calc(10px)")
    for unit in ("cap", "ic", "rcap", "rch", "rex", "ric"):
        assert is_length_like(f"10{unit}")
        assert is_length_like(f"0.5{unit}")
        assert is_length_like(f".5{unit}")
        assert is_length_like(f"+1{unit}")
        assert is_length_like(f"-1{unit}")
    assert not is_length_like("10CAP")
    assert not is_length_like("10RIC")
    assert not is_length_like("--foo")
    assert not is_length_like("var(--brand)")
    assert is_angle_like("45deg")
    assert is_angle_like("0")
    assert not is_angle_like("45px")
    assert is_time_like("150ms")
    assert is_time_like("1s")
    assert not is_time_like("150")
    assert is_image_like("url(/a.png)")
    assert is_image_like("linear-gradient(red,blue)")
    assert is_position_like("top left")
    assert not is_position_like("")
    assert is_size_like("cover")
    assert is_size_like("100% auto")
    assert not is_size_like("a b c")
    assert is_shadow_like("0 1px 2px black")
    assert is_shadow_like("none")
    assert not is_shadow_like("red")
    assert is_color_like("#0b6680")
    assert is_color_like("#fff")
    assert not is_color_like("#zzz")
    assert is_weight_number("700")
    assert not is_weight_number("2000")
    assert parse_length_px("40rem") == 640.0
    assert parse_length_px("12pt") == pytest.approx(16.0)
    assert parse_length_px("calc(10px)") is None
    assert parse_length_px("10vw") is None
    assert negate_expr("0px") == "0px"
    assert negate_expr("1px") == "-1px"
    assert negate_expr("100%") == "-100%"
    assert negate_expr("4px") == "calc(4px * -1)"
    assert parse_fraction_expr("1", "2", negative=True) == "calc(calc(1 / 2 * 100%) * -1)"
    assert parse_raw_ratio("4", "3") == "4/3"
    assert normalize_opacity_modifier("50") == "50%"
    assert normalize_opacity_modifier("100.0") is None
    assert normalize_opacity_modifier("[0.4]") == "0.4"
    assert normalize_opacity_modifier("(--a)") == "var(--a)"
    assert normalize_opacity_modifier("(bad)") is None
    assert normalize_opacity_modifier("[]") is None
    assert normalize_opacity_modifier("[bad\\3b]") is None
    assert parse_modifier_opacity_pct("999") is None
    assert apply_opacity("color", "red", "invalid", theme, set()) is None
    assert apply_shadow_opacity("0 1px rgb(0 0 0 / 0.1)", "50%") == (
        "0 1px oklab(from rgb(0 0 0 / 0.1) l a b / 50%)"
    )


def test_removed_and_invalid_functional_utilities() -> None:
    theme = Theme.defaults()
    invalid_cases = (
        "transform",
        "filter",
        "backdrop-filter",
        "bg-opacity-50",
        "text-opacity-50",
        "border-opacity-50",
        "divide-opacity-50",
        "ring-opacity-50",
        "placeholder-opacity-50",
        "interpolate-size",
        "mask-linear-to-r",
        "p-1/2",
        "p-nope",
        "p-[color:red]",
        "p-(color:--x)",
        "p-[--x]",
        "p-[unknown:10px]",
        "-p-4",
        "space-y-1/2",
        "space-y-nope",
        "rounded-1/2",
        "rounded-nope",
        "-rounded-md",
        "rounded-[color:red]",
        "border-1/2",
        "-border-2",
        "border-[--x]",
        "border-[unknown:2px]",
        "border-(unknown:--x)",
        "border-[image:url(/a.png)]",
        "border-nope",
        "border-spacing-1/2",
        "border-spacing-nope",
        "divide-x-1/2",
        "-divide-x-2",
        "divide-x-nope",
        "divide-x-[red]",
        "-divide-red-500",
        "divide-nope",
        "z-nope",
        "z-1/2",
        "-z-auto",
        "order-nope",
        "order-1/2",
        "-order-first",
        "columns-nope",
        "columns-1/2",
        "-columns-2",
        "aspect-nope",
        "aspect-1/0",
        "aspect-[1/1]/2",
        "-aspect-square",
        "max-w-screen-nope",
        "max-w-screen-md/2",
        "max-w-nope",
        "max-w-1/2/3",
        "max-w-1/0",
        "max-w-md/2",
        "flex-nope",
        "flex-1/0",
        "flex-[1]/2",
        "-flex-1",
        "grow-nope",
        "grow-1/2",
        "-grow-1",
        "grid-cols-0",
        "grid-cols-nope",
        "grid-cols-1/2",
        "-grid-cols-2",
        "col-nope",
        "col-1/2",
        "-col-auto",
        "col-span-0",
        "col-span-nope",
        "col-span-1/2",
        "-col-span-2",
        "auto-cols-nope",
        "auto-cols-1/2",
        "-auto-cols-fr",
        "content-4",
        "content-['a']/2",
        "-content-['a']",
        "-text-red-500",
        "text-nope",
        "text-[--x]",
        "text-[20px]/bad",
        "text-(length:--x)/bad",
        "text-lg/bad",
        "leading-nope",
        "leading-1/2",
        "-leading-tight",
        "tracking-nope",
        "tracking-1/2",
        "line-clamp-nope",
        "line-clamp-1/2",
        "-line-clamp-2",
        "font-nope",
        "font-1/2",
        "-font-bold",
        "font-[--x]",
        "font-[url:foo]",
        "font-(url:--x)",
        "font-stretch-nope",
        "font-stretch-50%/2",
        "-font-stretch-50%",
        "decoration-nope",
        "-decoration-2",
        "decoration-2/50",
        "decoration-[--x]",
        "decoration-[image:url(/a)]",
        "decoration-(image:--x)",
        "underline-offset-nope",
        "underline-offset-1/2",
        "-underline-offset-auto",
        "list-nope",
        "list-1/2",
        "-list-disc",
        "list-image-nope",
        "list-image-1/2",
        "-list-image-none",
        "tab-nope",
        "tab-1/2",
        "-tab-4",
        "bg-nope",
        "-bg-red-500",
        "bg-[--x]",
        "bg-[url(/a.png)]/50",
        "bg-[size:10px]/50",
        "bg-[position:center]/50",
        "bg-[weight:bold]",
        "bg-(image:--x)/50",
        "bg-(size:--x)/50",
        "bg-(position:--x)/50",
        "bg-(weight:--x)",
        "bg-linear-nope",
        "bg-linear-to-r/badspace",
        "-bg-linear-to-r",
        "bg-radial-nope",
        "bg-radial/badspace",
        "bg-radial-[circle_at_top]/oklch",
        "-bg-radial",
        "bg-conic-nope",
        "bg-conic/badspace",
        "from-nope",
        "-from-red-500",
        "from-10%/50",
        "from-[10px]/50",
        "from-[--x]",
        "mask-x-from-nope",
        "-mask-x-from-4",
        "mask-x-from-4/50",
        "mask-x-from-50%/50",
        "mask-x-from-[10px]/50",
        "mask-x-from-[--x]",
        "-mask-linear-to-4",
        "mask-linear-to-4/50",
        "mask-linear-to-50%/50",
        "mask-linear-to-[10px]/50",
        "mask-linear-to-[--x]",
        "mask-linear-nope",
        "mask-linear-45/50",
        "mask-radial-4",
        "mask-radial-[10px]/50",
        "-mask-radial-[10px]",
        "mask-radial-at-nope",
        "mask-radial-at-center/50",
        "-mask-radial-at-center",
        "outline-nope",
        "-outline-2",
        "outline/50",
        "outline-2/50",
        "outline-[--x]",
        "outline-[2px]/50",
        "outline-[image:url(/a)]",
        "outline-(length:--x)/50",
        "outline-(image:--x)",
        "outline-offset-nope",
        "outline-offset-1/2",
        "ring-nope",
        "-ring-2",
        "ring/50",
        "ring-2/50",
        "ring-[--x]",
        "ring-[2px]/50",
        "ring-[image:url(/a)]",
        "ring-(length:--x)/50",
        "ring-(image:--x)",
        "ring-offset-nope",
        "-ring-offset-2",
        "ring-offset-2/50",
        "ring-offset-[--x]",
        "ring-offset-[2px]/50",
        "ring-offset-[image:url(/a)]",
        "ring-offset-(length:--x)/50",
        "ring-offset-(image:--x)",
        "opacity-nope",
        "opacity-50/2",
        "-opacity-50",
        "shadow-nope",
        "-shadow-md",
        "shadow-none/50",
        "shadow-lg/bad",
        "shadow-[--x]",
        "shadow-[image:url(/a)]",
        "inset-shadow",
        "drop-shadow-nope",
        "-drop-shadow-md",
        "drop-shadow/bad",
        "drop-shadow-lg/bad",
        "drop-shadow-[--x]",
        "filter-nope",
        "filter-[blur(4px)]/50",
        "-filter-[blur(4px)]",
        "blur-nope",
        "blur-md/50",
        "-blur-md",
        "brightness-nope",
        "brightness-100/50",
        "-brightness-100",
        "transition-nope",
        "transition/50",
        "-transition",
        "duration-nope",
        "duration-100/50",
        "-duration-100",
        "delay-nope",
        "delay-100/50",
        "-delay-100",
        "ease-nope",
        "ease-in/50",
        "-ease-in",
        "animate-nope",
        "animate-spin/50",
        "-animate-spin",
        "transform-nope",
        "transform-[scale(1)]/50",
        "-transform-[scale(1)]",
        "perspective-nope",
        "perspective-normal/50",
        "-perspective-normal",
        "translate-x-1/0",
        "translate-x-nope",
        "translate-x-[10px]/50",
        "scale-nope",
        "scale-100/50",
        "rotate-nope",
        "rotate-45/50",
        "skew-x-nope",
        "skew-x-6/50",
        "zoom-nope",
        "zoom-4/50",
        "-zoom-4",
        "accent-nope",
        "-accent-red-500",
        "scrollbar-thumb-nope",
        "-scrollbar-thumb-red-500",
        "stroke-nope",
        "-stroke-2",
        "stroke-2/50",
        "stroke-[--x]",
        "stroke-[2px]/50",
        "stroke-[image:url(/a)]",
        "stroke-(length:--x)/50",
        "stroke-(image:--x)",
        "@container-nope",
        "@container/1bad",
        "-@container",
        "origin-center/50",
        "-origin-center",
    )
    for bad in invalid_cases:
        parsed = parse_candidate(bad)
        res = resolve_builtin_utility(parsed, theme) if parsed else None
        assert res is None, f"Expected None for {bad!r}, got {res}"

    assert (
        resolve_builtin_utility(ParsedCandidate(raw="x", is_arbitrary_property=True), theme) is None
    )
    assert (
        resolve_builtin_utility(
            ParsedCandidate(
                raw="x",
                is_arbitrary_property=True,
                arbitrary_property=("color", "var(--a;evil)"),
            ),
            theme,
        )
        is None
    )
    assert (
        resolve_functional_utility(ParsedCandidate(raw="x", is_arbitrary_property=True), theme)
        is None
    )


def test_valid_negative_and_overloaded_variants() -> None:
    theme = Theme.defaults()
    for good in (
        "-z-[10]",
        "-order-[5]",
        "-col-[2]",
        "-tracking-[0.1em]",
        "-underline-offset-[2px]",
        "-outline-offset-[2px]",
        "-bg-linear-45",
        "-bg-linear-[45deg]",
        "-bg-conic-45",
        "-bg-conic-[45deg]",
        "-hue-rotate-[30deg]",
        "-mask-linear-[45deg]",
        "-translate-x-[10px]",
        "-scale-[1.2]",
        "-rotate-[15deg]",
        "-skew-x-[10deg]",
        "backdrop-blur-none",
        "backdrop-blur-[6px]",
        "backdrop-blur-(--bb)",
        "backdrop-grayscale-[50%]",
        "backdrop-hue-rotate-[45deg]",
        "bg-(--my-bg)/50",
        "bg-[rgba(1,2,3,0.5)]/50",
        "bg-[100%_auto]",
        "bg-[center_top]",
        "bg-[image:var(--img)]",
        "bg-[size:100%_auto]",
        "bg-[position:top_left]",
        "bg-(image:--img)",
        "bg-(size:--sz)",
        "bg-(position:--pos)",
        "border-(--my-bc)/50",
        "border-s-[2px]",
        "border-t-2",
        "border-x-[length:var(--bw)]",
        "text-(--my-tc)/50",
        "text-[red]/50",
        "text-[18px]/7",
        "text-[18px]/(--my-lh)",
        "text-(color:--brand)",
        "text-(length:--sz)",
        "font-bold",
        "font-[650]",
        "font-[family-name:Inter]",
        "font-(family-name:--ff)",
        "font-(weight:--fw)",
        "ring-inset",
        "shadow-[0_2px_4px_black]",
        "shadow-[0_2px_4px_rgb(0_0_0_/_0.2)]/50",
        "shadow-[red]/50",
        "shadow-(color:--sc)/50",
        "inset-shadow-red-500/50",
        "inset-shadow-none",
        "text-shadow-none",
        "text-shadow-red-500/50",
        "text-shadow-[0_1px_1px_black]",
        "drop-shadow-[rgba(0,0,0,0.5)]",
        "drop-shadow-[0_2px_2px_black]/50",
        "drop-shadow-red-500/50",
        "drop-shadow-(color:--dc)",
        "mask-x-to-red-500/50",
        "mask-radial-from-red-500/50",
        "mask-radial-from-50%",
        "mask-conic-to-50%",
        "mask-conic-to-red-500/50",
        "bg-radial-(--rad)",
        "bg-radial-[circle_at_center]",
        "bg-linear-[120deg]",
        "bg-conic/oklch",
        "bg-conic-[45deg]",
        "max-w-screen",
        "border-spacing-[4px]",
        "inset-1/2",
        "-inset-1/2",
        "-m-4",
        "w-(--my-w)",
        "-m-(--my-m)",
        "w-[10px]",
        "-mt-px",
        "mt-px",
        "w-full",
        "-translate-x-full",
        "translate-x-0",
        "rounded-(--my-r)",
        "p-(--my-p)",
        "font-mono",
        "leading-(--my-lh)",
        "bg-white/50",
        "bg-current/50",
        "text-red-500/100",
        "border-y-red-500/50",
        "placeholder-red-500/50",
        "accent-red-500/50",
        "caret-red-500/50",
        "fill-red-500/50",
        "stroke-red-500/50",
        "from-red-500/50",
        "via-red-500/50",
        "to-red-500/50",
        "divide-red-500/50",
        "scrollbar-thumb-red-500/50",
        "outline-red-500/50",
        "ring-offset-red-500/50",
        "decoration-red-500/50",
        "inset-ring-red-500/50",
        "inset-ring-[2px]",
        "inset-ring-(length:--irw)",
        "inset-ring-(--irc)",
        "object-center",
        "contain-(--c)",
        "@container-[inline-size]",
        "@container-normal",
        "@container-size/sidebar",
        "blur-none",
        "blur-md",
        "blur-[5px]",
        "transition-none",
        "transition-colors",
        "transition-[width]",
        "duration-[250ms]",
        "delay-[100ms]",
        "ease-linear",
        "ease-initial",
        "ease-[cubic-bezier(0,0,1,1)]",
        "animate-none",
        "animate-[spin_2s_linear]",
        "perspective-none",
        "perspective-[400px]",
        "translate-x-[10px]",
        "zoom-[1.25]",
        "accent-auto",
        "aspect-auto",
        "aspect-square",
        "aspect-video",
        "columns-auto",
        "columns-md",
        "z-[99]",
        "order-last",
        "order-none",
        "order-[5]",
        "line-clamp-none",
        "line-clamp-[3]",
        "leading-none",
        "leading-[1.4]",
        "tracking-[0.1em]",
        "tab-[8]",
        "list-[square]",
        "list-image-[url(/bullet.png)]",
        "font-stretch-[125%]",
        "opacity-[0.42]",
        "col-[span_2]",
        "col-span-[2]",
        "flex-1/2",
        "flex-[2_2_0%]",
        "divide-x-[2px]",
        "outline-[2px]",
        "outline-offset-[2px]",
        "ring-[3px]",
        "ring-blue-500/50",
        "ring-offset-[2px]",
        "ring-offset-red-500",
        "decoration-[2px]",
        "decoration-red-500",
        "stroke-[2px]",
        "stroke-red-500",
        "underline-offset-auto",
        "underline-offset-[3px]",
        "from-10%",
        "from-[12px]",
        "via-50%",
        "to-90%",
    ):
        parsed = parse_candidate(good)
        assert parsed is not None, f"Should parse {good!r}"
        res = resolve_builtin_utility(parsed, theme)
        assert res is not None, f"Should resolve {good!r}"


def test_iteration3_bg_gradients_shadows_opacity_and_unicode_fixes() -> None:
    from pywind.utilities.helpers import has_oklab_from_var

    theme = Theme.defaults()

    # R4 / C4-N-01: bg-[...] position-before-size and paren-aware calc().
    for cand, exp in (
        ("bg-[20px]", (("background-position", "20px"),)),
        ("bg-[1rem_2rem]", (("background-position", "1rem 2rem"),)),
        ("bg-[50%]", (("background-position", "50%"),)),
        ("bg-[50%_50%]", (("background-position", "50% 50%"),)),
        ("bg-[calc(100%_-_20px)]", (("background-position", "calc(100% - 20px)"),)),
        ("bg-[calc(100%-20px)]", (("background-position", "calc(100%-20px)"),)),
        ("bg-[50%_50%,25%_25%]", (("background-size", "50% 50%,25% 25%"),)),
        ("bg-[100%_auto]", (("background-size", "100% auto"),)),
        ("bg-[cover]", (("background-size", "cover"),)),
        ("bg-[size:20px]", (("background-size", "20px"),)),
    ):
        assert _resolve_decls(cand, theme) == exp, cand
    assert is_position_like("calc(100% - 20px)")
    assert not is_size_like(",,,")
    assert not is_size_like("50% 50%,")

    # R5 / C4-N-02: arbitrary/var linear & conic gradients omit @supports and reject modifiers.
    for cand, exp_decls in (
        (
            "bg-linear-[45deg,red,blue]",
            (
                ("--tw-gradient-position", "45deg,red,blue"),
                ("background-image", "linear-gradient(var(--tw-gradient-stops, 45deg,red,blue))"),
            ),
        ),
        (
            "bg-linear-[to_right]",
            (
                ("--tw-gradient-position", "to right"),
                ("background-image", "linear-gradient(var(--tw-gradient-stops, to right))"),
            ),
        ),
        (
            "bg-linear-(--angle)",
            (
                ("--tw-gradient-position", "var(--angle)"),
                ("background-image", "linear-gradient(var(--tw-gradient-stops, var(--angle)))"),
            ),
        ),
        (
            "-bg-linear-[45deg]",
            (
                ("--tw-gradient-position", "calc(45deg * -1)"),
                (
                    "background-image",
                    "linear-gradient(var(--tw-gradient-stops, calc(45deg * -1)))",
                ),
            ),
        ),
        (
            "bg-conic-[from_90deg]",
            (
                ("--tw-gradient-position", "from 90deg"),
                ("background-image", "conic-gradient(var(--tw-gradient-stops, from 90deg))"),
            ),
        ),
        (
            "bg-conic-[90deg]",
            (
                ("--tw-gradient-position", "90deg"),
                ("background-image", "conic-gradient(var(--tw-gradient-stops, 90deg))"),
            ),
        ),
    ):
        res = resolve_builtin_utility(parse_candidate(cand), theme)
        assert res is not None, cand
        assert not res.sub_rules, cand
        assert res.declarations == exp_decls, cand
    for bad in (
        "bg-linear-[45deg,red,blue]/oklch",
        "bg-linear-[to_right]/oklch",
        "bg-linear-[125deg]/longer",
        "bg-linear-(--angle)/oklch",
        "bg-conic-[from_90deg]/oklch",
        "bg-conic-(--ang)/oklch",
    ):
        assert resolve_builtin_utility(parse_candidate(bad), theme) is None, bad

    # R6 / R4-B4 + C4-N-06 + R4-LOW-3/4: drop-shadow empty commas, (--ds)/50, shadow-custom/50.
    for bad_ds in (
        "drop-shadow-[,,,]",
        "drop-shadow-[,]",
        "drop-shadow-[0_2px_4px_red,,0_4px_8px_blue]",
        "drop-shadow-[,,,]/50",
        "drop-shadow-(--ds)/bad",
    ):
        assert resolve_builtin_utility(parse_candidate(bad_ds), theme) is None, bad_ds
    assert _resolve_decls("drop-shadow-(--ds)/50", theme) == (
        ("--tw-drop-shadow-alpha", "50%"),
        ("--tw-drop-shadow-size", "drop-shadow(var(--ds))"),
        ("--tw-drop-shadow", "var(--tw-drop-shadow-size)"),
        ("filter", FILTER_CHAIN),
    )
    cust_theme = Theme.from_stylesheet(
        parse_css(
            '@import "pywind"; '
            "@theme { --shadow-custom: 0 4px 6px rgb(from var(--c) r g b / 0.5); }"
        )
    )
    sc50 = resolve_builtin_utility(parse_candidate("shadow-custom/50"), cust_theme)
    assert sc50 is not None
    assert len(sc50.sub_rules) == 1
    assert sc50.sub_rules[0].wrappers == ("@supports (color: lab(from red l a b))",)
    assert has_oklab_from_var("oklab(from rgb(from var(--c) r g b / 0.5) l a b / 50%)")
    assert not has_oklab_from_var("oklab(from rgb(0 0 0 / 0.5) l a b / 50%)")
    assert apply_shadow_opacity("0 2px 4px rgb(from var(--c)", "50%") == (
        "0 2px 4px rgb(from var(--c)"
    )

    sh8k = parse_candidate("shadow-[" + ",".join(["0_1px_red"] * 817) + "]/50")
    ds8k = parse_candidate("drop-shadow-[" + ",".join(["0_1px_red"] * 816) + "]/50")
    assert sh8k is not None
    assert ds8k is not None
    t0 = time.monotonic()
    assert resolve_builtin_utility(sh8k, theme) is not None
    assert resolve_builtin_utility(ds8k, theme) is not None
    assert apply_shadow_opacity("rgb(" + "1 " * 50_000, "50%").startswith("rgb(")
    assert time.monotonic() - t0 < 1.5

    # R7 / C4-N-05: strict bare numeric opacity format matching live TW4.
    for bad_op in ("00", "050", ".5", "0.0", "50.0", "50.50", "100.0", "100.00", "0100.0", "100."):
        assert normalize_opacity_modifier(bad_op) is None, bad_op
        assert resolve_builtin_utility(parse_candidate(f"bg-red-500/{bad_op}"), theme) is None
        assert resolve_builtin_utility(parse_candidate(f"shadow-lg/{bad_op}"), theme) is None
        assert resolve_builtin_utility(parse_candidate(f"drop-shadow-md/{bad_op}"), theme) is None
    for good_op in ("0", "5", "50", "50.5", "100", "[0.5]", "[1]", "[100%]", "(--op)"):
        assert normalize_opacity_modifier(good_op) is not None, good_op
        assert resolve_builtin_utility(parse_candidate(f"bg-red-500/{good_op}"), theme) is not None

    # R11: omit unused --tw-text-shadow on text-shadow-*/<alpha> and block extra Unicode controls.
    ts50 = resolve_builtin_utility(parse_candidate("text-shadow-lg/50"), theme)
    assert ts50 is not None
    assert all(k != "--tw-text-shadow" for k, _ in ts50.declarations)
    assert all(all(k != "--tw-text-shadow" for k, _ in sr.declarations) for sr in ts50.sub_rules)
    for bad_u in ("\u200e", "\u200f", "\u061c", "\u2060", "\u00ad", "\u180e", "\ufffe", "\uffff"):
        assert decode_arbitrary_value(f"a{bad_u}b") is None, repr(bad_u)
        assert not is_safe_arbitrary_value(f"a{bad_u}b"), repr(bad_u)
        assert parse_candidate(f"content-['a{bad_u}b']") is None, repr(bad_u)
    assert decode_arbitrary_value("'a\u200cb\u200dc'") == "'a\u200cb\u200dc'"

    from pywind.utilities.helpers import (
        _build_paren_close_map,
        _layer_has_explicit_color,
        _split_top_level_commas_strict,
        _split_top_level_whitespace,
    )

    assert _split_top_level_whitespace(r"""'a\'b' (c d)""") == [r"'a\'b'", "(c d)"]
    assert _split_top_level_whitespace("a)b") == []
    assert _split_top_level_whitespace("'unclosed") == []
    assert _split_top_level_commas_strict(r"""'a\',b', c[1,2]""") == [r"'a\',b'", "c[1,2]"]
    assert _split_top_level_commas_strict("a)b") is None
    assert _split_top_level_commas_strict("'unclosed") is None
    assert _build_paren_close_map(r"""'a\')'(b)""") == {6: 8}
    assert _layer_has_explicit_color(r"""'a\'red' red""", {})
    assert not _layer_has_explicit_color("rgb(from var(--c)", {})
    assert apply_shadow_opacity("0 2px 4px var(--tw-shadow-color, red", "50%") == (
        "0 2px 4px var(--tw-shadow-color, red"
    )
    assert apply_shadow_opacity("0 2px 4px red rgb(from var(--c)", "50%") == (
        "0 2px 4px oklab(from red l a b / 50%) rgb(from var(--c)"
    )
    assert apply_shadow_opacity(r"""0 2px 4px 'a\'b' rgb(1 2 3)""", "50%") == (
        r"""0 2px 4px 'a\'b' oklab(from rgb(1 2 3) l a b / 50%)"""
    )
    assert _layer_has_explicit_color("0 2px 4px #123456", {})
    assert not _layer_has_explicit_color("0 2px 4px calc(1px)", {14: 18})
    assert not _layer_has_explicit_color("0 2px 4px (1px)", {10: 14})
    assert not has_oklab_from_var("rgb(1 2 3)")


def test_iteration4_gradients_multilayer_bg_oklab_perf_opacity_and_commas() -> None:
    from pywind.utilities.helpers import (
        has_oklab_from_var,
        is_canonical_nonneg_int,
        is_literal_angle,
        is_plain_multi_layer_size,
        split_top_level_commas,
    )

    theme = Theme.defaults()

    # V7 / C6-N1: negated bg-linear-* allows only literal <angle>; bg-conic-* preserves verbatim.
    for bad in (
        "-bg-linear-[to_right]",
        "-bg-linear-[to_top_right]",
        "-bg-linear-(--angle)",
        "-bg-linear-[calc(45deg)]",
        "-bg-linear-[var(--a)]",
        "-bg-linear-[length:45deg]",
        "bg-linear-45.5",
        "bg-linear-45.0",
        "bg-linear-045",
        "bg-conic-45.5",
        "bg-conic-090",
    ):
        assert resolve_builtin_utility(parse_candidate(bad), theme) is None, bad

    for good_lin, exp_pos in (
        ("-bg-linear-[45deg]", "calc(45deg * -1)"),
        ("-bg-linear-[0.5turn]", "calc(0.5turn * -1)"),
        ("-bg-linear-[1rad]", "calc(1rad * -1)"),
        ("-bg-linear-[100grad]", "calc(100grad * -1)"),
        ("bg-linear-0", "0deg"),
        ("bg-linear-45", "45deg"),
    ):
        res = resolve_builtin_utility(parse_candidate(good_lin), theme)
        assert res is not None, good_lin
        assert res.declarations[0] == ("--tw-gradient-position", exp_pos)

    for cand, exp_pos in (
        ("-bg-conic-[from_90deg]", "from 90deg"),
        ("-bg-conic-[at_50%_50%]", "at 50% 50%"),
        ("-bg-conic-[90deg]", "90deg"),
        ("-bg-conic-(--ang)", "var(--ang)"),
    ):
        assert _resolve_decls(cand, theme) == (
            ("--tw-gradient-position", exp_pos),
            ("background-image", f"conic-gradient(var(--tw-gradient-stops, {exp_pos}))"),
        ), cand

    assert is_canonical_nonneg_int("0")
    assert not is_canonical_nonneg_int("045")
    assert is_literal_angle("0.5turn")
    assert not is_literal_angle("calc(45deg)")

    # V8 / C6-N2: comma-first is_position_like() and plain multi-layer size dispatch.
    for cand, exp in (
        (
            "bg-[calc(100%_-_20px)_50%,25%_25%]",
            (("background-position", "calc(100% - 20px) 50%,25% 25%"),),
        ),
        (
            "bg-[left_10px_top_20px,right_10px_bottom_20px]",
            (("background-position", "left 10px top 20px,right 10px bottom 20px"),),
        ),
        ("bg-[left_top,right_bottom]", (("background-position", "left top,right bottom"),)),
        ("bg-[50%,25%]", (("background-size", "50%,25%"),)),
        ("bg-[50%_50%,25%_25%]", (("background-size", "50% 50%,25% 25%"),)),
        (
            "bg-[50%_50%,_calc(100%_-_10px)_auto]",
            (("background-size", "50% 50%, calc(100% - 10px) auto"),),
        ),
    ):
        assert _resolve_decls(cand, theme) == exp, cand
    assert is_position_like("left 10px top 20px, right 10px bottom 20px")
    assert is_position_like("calc(100% - 20px) 50%, 25% 25%")
    assert not is_position_like("50% 50%, calc(100% - 10px) auto")
    assert not is_position_like("   ")
    assert not is_position_like("50%,,25%")
    assert is_plain_multi_layer_size("50%, 25%")
    assert not is_plain_multi_layer_size("50%,,25%")
    assert not is_plain_multi_layer_size("10px 20px 30px, 40px")

    # V9 / C6-N3: strictly O(n) has_oklab_from_var() on k=5000 nested expressions.
    nested_oklab = "oklab(from " * 5000 + "a" + ")" * 5000 + " var(--x)"
    t0 = time.monotonic()
    assert not has_oklab_from_var(nested_oklab)
    assert time.monotonic() - t0 < 0.05
    assert has_oklab_from_var("oklab(from a) oklab(from var(--x))")
    assert not has_oklab_from_var("oklab(from a) oklab(from b)")
    assert not has_oklab_from_var("oklab(from a)")

    # V10 / C6-N4: exact live tailwindcss@4.3.5 quarter-step bare opacity modifier parity.
    for good_op in ("0", "5", "50", "50.25", "50.5", "50.75", "100", "[0.37]", "[0.5]", "[1]"):
        assert normalize_opacity_modifier(good_op) is not None, good_op
    assert normalize_opacity_modifier("[100%]") is not None
    assert normalize_opacity_modifier("(--op)") is not None
    for bad_op in (
        "0.05",
        "0.1",
        "12.3",
        "33.33",
        "50.2",
        "99.9",
        "00",
        "050",
        ".5",
        "0.0",
        "50.0",
        "50.50",
        "100.0",
    ):
        assert normalize_opacity_modifier(bad_op) is None, bad_op
        assert resolve_builtin_utility(parse_candidate(f"bg-red-500/{bad_op}"), theme) is None

    # C6-N5 #1: backslash-escaped quotes in non-strict comma splitters.
    assert split_top_level_commas(r"'a\',b', c") == [r"'a\',b'", "c"]
    assert apply_shadow_opacity(r"0 2px 4px 'a\',b' red, 0 4px 8px blue", "50%") == (
        r"0 2px 4px 'a\',b' oklab(from red l a b / 50%), "
        r"0 4px 8px oklab(from blue l a b / 50%)"
    )


def test_iteration6_ascii_lower_turkish_i() -> None:
    from pywind.utilities.helpers import _ascii_lower, has_oklab_from_var, normalize_shadow_var_refs

    assert _ascii_lower("İABCxyz") == "İabcxyz"
    assert has_oklab_from_var("İ oklab(from var(--c) l a b)") is True
    assert has_oklab_from_var("0 2px 4px İ oklab(from var(--c) l a b / 50%)") is True
    assert has_oklab_from_var("oklab(from İ l a b) var(--x)") is False
    assert has_oklab_from_var("oklab(from red l a b) İ oklab(from var(--c) l a b)") is True
    assert has_oklab_from_var("İ OKLAB(FROM var(--c) l a b)") is True
    assert apply_shadow_opacity('0 2px 4px "İ" red, 0 2px 4px var(--c)', "50%") == (
        '0 2px 4px "İ" oklab(from red l a b / 50%), 0 2px 4px oklab(from var(--c) l a b / 50%)'
    )
    assert normalize_shadow_var_refs(
        '0 2px 4px "İ" red, 0 2px 4px var(--c)', "--tw-shadow-color"
    ) == ('0 2px 4px "İ" var(--tw-shadow-color, red), 0 2px 4px var(--tw-shadow-color, var(--c))')


def test_m8a_object_corner_positions_match_tw4_order() -> None:
    theme = Theme.defaults()
    assert _resolve_decls("object-top-left", theme) == (("object-position", "left top"),)
    assert _resolve_decls("object-top-right", theme) == (("object-position", "right top"),)
    assert _resolve_decls("object-bottom-left", theme) == (("object-position", "left bottom"),)
    assert _resolve_decls("object-bottom-right", theme) == (("object-position", "right bottom"),)
