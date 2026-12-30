"""Tailwind CSS v4.3.5 registered `@property` definitions and fallback renderer."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

PROPERTIES_SUPPORTS_QUERY: Final[str] = (
    "((-webkit-hyphens: none) and (not (margin-trim: block))) or "
    "((-moz-orient: inline) and (not (color:rgb(from red r g b))))"
)
PROPERTIES_SUPPORTS_QUERY_MINIFIED: Final[str] = (
    "((-webkit-hyphens:none) and (not (margin-trim:block))) or "
    "((-moz-orient:inline) and (not (color:rgb(from red r g b))))"
)
PROPERTIES_FALLBACK_SELECTOR: Final[str] = "*, ::before, ::after, ::backdrop"
PROPERTIES_FALLBACK_SELECTOR_MINIFIED: Final[str] = "*,::before,::after,::backdrop"

_TW_PROP_REF_RE: Final[re.Pattern[str]] = re.compile(r"--tw-[a-z0-9-]+", re.ASCII)


@dataclass(frozen=True, slots=True)
class PropertyDef:
    """Single registered CSS ``@property`` definition from Tailwind CSS v4.3.5."""

    name: str
    syntax: str
    inherits: bool = False
    initial_value: str | None = None


_RAW_PROPERTY_DEFS: tuple[PropertyDef, ...] = (
    PropertyDef("--tw-backdrop-blur", "*", False),
    PropertyDef("--tw-backdrop-brightness", "*", False),
    PropertyDef("--tw-backdrop-contrast", "*", False),
    PropertyDef("--tw-backdrop-grayscale", "*", False),
    PropertyDef("--tw-backdrop-hue-rotate", "*", False),
    PropertyDef("--tw-backdrop-invert", "*", False),
    PropertyDef("--tw-backdrop-opacity", "*", False),
    PropertyDef("--tw-backdrop-saturate", "*", False),
    PropertyDef("--tw-backdrop-sepia", "*", False),
    PropertyDef("--tw-blur", "*", False),
    PropertyDef("--tw-border-spacing-x", "<length>", False, "0"),
    PropertyDef("--tw-border-spacing-y", "<length>", False, "0"),
    PropertyDef("--tw-border-style", "*", False, "solid"),
    PropertyDef("--tw-brightness", "*", False),
    PropertyDef("--tw-contain-layout", "*", False),
    PropertyDef("--tw-contain-paint", "*", False),
    PropertyDef("--tw-contain-size", "*", False),
    PropertyDef("--tw-contain-style", "*", False),
    PropertyDef("--tw-contrast", "*", False),
    PropertyDef("--tw-divide-x-reverse", "*", False, "0"),
    PropertyDef("--tw-divide-y-reverse", "*", False, "0"),
    PropertyDef("--tw-drop-shadow", "*", False),
    PropertyDef("--tw-drop-shadow-alpha", "<percentage>", False, "100%"),
    PropertyDef("--tw-drop-shadow-color", "*", False),
    PropertyDef("--tw-drop-shadow-size", "*", False),
    PropertyDef("--tw-duration", "*", False),
    PropertyDef("--tw-ease", "*", False),
    PropertyDef("--tw-gradient-from", "<color>", False, "#0000"),
    PropertyDef("--tw-gradient-from-position", "<length-percentage>", False, "0%"),
    PropertyDef("--tw-gradient-position", "*", False),
    PropertyDef("--tw-gradient-stops", "*", False),
    PropertyDef("--tw-gradient-to", "<color>", False, "#0000"),
    PropertyDef("--tw-gradient-to-position", "<length-percentage>", False, "100%"),
    PropertyDef("--tw-gradient-via", "<color>", False, "#0000"),
    PropertyDef("--tw-gradient-via-position", "<length-percentage>", False, "50%"),
    PropertyDef("--tw-gradient-via-stops", "*", False),
    PropertyDef("--tw-grayscale", "*", False),
    PropertyDef("--tw-hue-rotate", "*", False),
    PropertyDef("--tw-inset-ring-color", "*", False),
    PropertyDef("--tw-inset-ring-shadow", "*", False, "0 0 #0000"),
    PropertyDef("--tw-inset-shadow", "*", False, "0 0 #0000"),
    PropertyDef("--tw-inset-shadow-alpha", "<percentage>", False, "100%"),
    PropertyDef("--tw-inset-shadow-color", "*", False),
    PropertyDef("--tw-invert", "*", False),
    PropertyDef("--tw-leading", "*", False),
    PropertyDef("--tw-mask-bottom", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-bottom-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-bottom-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-bottom-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-bottom-to-position", "*", False, "100%"),
    PropertyDef("--tw-mask-conic", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-conic-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-conic-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-conic-position", "*", False, "0deg"),
    PropertyDef("--tw-mask-conic-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-conic-to-position", "*", False, "100%"),
    PropertyDef("--tw-mask-left", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-left-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-left-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-left-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-left-to-position", "*", False, "100%"),
    PropertyDef("--tw-mask-linear", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-linear-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-linear-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-linear-position", "*", False, "0deg"),
    PropertyDef("--tw-mask-linear-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-linear-to-position", "*", False, "100%"),
    PropertyDef("--tw-mask-radial", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-radial-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-radial-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-radial-position", "*", False, "center"),
    PropertyDef("--tw-mask-radial-shape", "*", False, "ellipse"),
    PropertyDef("--tw-mask-radial-size", "*", False, "farthest-corner"),
    PropertyDef("--tw-mask-radial-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-radial-to-position", "*", False, "100%"),
    PropertyDef("--tw-mask-right", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-right-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-right-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-right-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-right-to-position", "*", False, "100%"),
    PropertyDef("--tw-mask-top", "*", False, "linear-gradient(#fff, #fff)"),
    PropertyDef("--tw-mask-top-from-color", "*", False, "black"),
    PropertyDef("--tw-mask-top-from-position", "*", False, "0%"),
    PropertyDef("--tw-mask-top-to-color", "*", False, "transparent"),
    PropertyDef("--tw-mask-top-to-position", "*", False, "100%"),
    PropertyDef("--tw-numeric-figure", "*", False),
    PropertyDef("--tw-numeric-fraction", "*", False),
    PropertyDef("--tw-numeric-spacing", "*", False),
    PropertyDef("--tw-opacity", "*", False),
    PropertyDef("--tw-ordinal", "*", False),
    PropertyDef("--tw-outline-style", "*", False, "solid"),
    PropertyDef("--tw-pan-x", "*", False),
    PropertyDef("--tw-pan-y", "*", False),
    PropertyDef("--tw-pinch-zoom", "*", False),
    PropertyDef("--tw-ring-color", "*", False),
    PropertyDef("--tw-ring-inset", "*", False),
    PropertyDef("--tw-ring-offset-color", "*", False, "#fff"),
    PropertyDef("--tw-ring-offset-shadow", "*", False, "0 0 #0000"),
    PropertyDef("--tw-ring-offset-width", "<length>", False, "0px"),
    PropertyDef("--tw-ring-shadow", "*", False, "0 0 #0000"),
    PropertyDef("--tw-rotate-x", "*", False),
    PropertyDef("--tw-rotate-y", "*", False),
    PropertyDef("--tw-rotate-z", "*", False),
    PropertyDef("--tw-saturate", "*", False),
    PropertyDef("--tw-scale-x", "*", False, "1"),
    PropertyDef("--tw-scale-y", "*", False, "1"),
    PropertyDef("--tw-scale-z", "*", False, "1"),
    PropertyDef("--tw-scroll-snap-strictness", "*", False, "proximity"),
    PropertyDef("--tw-scrollbar-thumb", "<color>", False, "#0000"),
    PropertyDef("--tw-scrollbar-track", "<color>", False, "#0000"),
    PropertyDef("--tw-sepia", "*", False),
    PropertyDef("--tw-shadow", "*", False, "0 0 #0000"),
    PropertyDef("--tw-shadow-alpha", "<percentage>", False, "100%"),
    PropertyDef("--tw-shadow-color", "*", False),
    PropertyDef("--tw-skew-x", "*", False),
    PropertyDef("--tw-skew-y", "*", False),
    PropertyDef("--tw-slashed-zero", "*", False),
    PropertyDef("--tw-space-x-reverse", "*", False, "0"),
    PropertyDef("--tw-space-y-reverse", "*", False, "0"),
    PropertyDef("--tw-text-shadow-alpha", "<percentage>", False, "100%"),
    PropertyDef("--tw-text-shadow-color", "*", False),
    PropertyDef("--tw-tracking", "*", False),
    PropertyDef("--tw-translate-x", "*", False, "0"),
    PropertyDef("--tw-translate-y", "*", False, "0"),
    PropertyDef("--tw-translate-z", "*", False, "0"),
)

PROPERTIES_ORDER: tuple[str, ...] = tuple(p.name for p in _RAW_PROPERTY_DEFS)
PROPERTY_DEFINITIONS: Mapping[str, PropertyDef] = MappingProxyType(
    {p.name: p for p in _RAW_PROPERTY_DEFS}
)


def get_property(name: str) -> PropertyDef | None:
    """Return the registered ``PropertyDef`` for ``name``, or ``None`` if unregistered."""
    return PROPERTY_DEFINITIONS.get(name)


def has_property(name: str) -> bool:
    """Return ``True`` if ``name`` is one of the 125 registered ``@property`` entries."""
    return name in PROPERTY_DEFINITIONS


def normalize_property_refs(property_refs: Iterable[str]) -> tuple[str, ...]:
    """Filter to registered ``--tw-*`` properties, deduplicate, and sort canonically."""
    matched = {name for name in property_refs if name in PROPERTY_DEFINITIONS}
    return tuple(sorted(matched))


def extract_property_refs(declarations: Iterable[tuple[str, str]]) -> frozenset[str]:
    """Extract registered ``--tw-*`` property names from declaration names and values."""
    refs: set[str] = set()
    for prop, value in declarations:
        if prop in PROPERTY_DEFINITIONS:
            refs.add(prop)
        if "--tw-" in value:
            for match in _TW_PROP_REF_RE.findall(value):
                if match in PROPERTY_DEFINITIONS:
                    refs.add(match)
    return frozenset(refs)


def render_property_rule(prop: str | PropertyDef, *, minify: bool = False) -> str:
    """Render a single ``@property`` CSS rule."""
    if isinstance(prop, str):
        found = PROPERTY_DEFINITIONS.get(prop)
        if found is None:
            raise KeyError(f"Unknown registered property: {prop}")
        pdef = found
    else:
        pdef = prop
    inherits_str = "true" if pdef.inherits else "false"
    if minify:
        parts = [f'syntax:"{pdef.syntax}"', f"inherits:{inherits_str}"]
        if pdef.initial_value is not None:
            parts.append(f"initial-value:{pdef.initial_value}")
        return f"@property {pdef.name}{{{(';').join(parts)}}}"
    lines = [
        f"@property {pdef.name} {{",
        f'  syntax: "{pdef.syntax}";',
        f"  inherits: {inherits_str};",
    ]
    if pdef.initial_value is not None:
        lines.append(f"  initial-value: {pdef.initial_value};")
    lines.append("}")
    return "\n".join(lines)


def render_property_rules(property_refs: Iterable[str], *, minify: bool = False) -> str:
    """Render deduplicated, canonically sorted ``@property`` rules."""
    ordered = normalize_property_refs(property_refs)
    if not ordered:
        return ""
    sep = "" if minify else "\n"
    return sep.join(render_property_rule(name, minify=minify) for name in ordered)


def render_properties_layer(property_refs: Iterable[str], *, minify: bool = False) -> str:
    """Render the backwards-compatibility ``@layer properties`` fallback block."""
    ordered = normalize_property_refs(property_refs)
    if not ordered:
        return ""
    if minify:
        decls = ";".join(
            f"{name}:{p.initial_value if p.initial_value is not None else 'initial'}"
            for name in ordered
            for p in (PROPERTY_DEFINITIONS[name],)
        )
        return (
            f"@layer properties{{@supports {PROPERTIES_SUPPORTS_QUERY_MINIFIED}"
            f"{{{PROPERTIES_FALLBACK_SELECTOR_MINIFIED}{{{decls}}}}}}}"
        )
    decl_lines = [
        f"      {name}: {p.initial_value if p.initial_value is not None else 'initial'};"
        for name in ordered
        for p in (PROPERTY_DEFINITIONS[name],)
    ]
    return "\n".join(
        [
            "@layer properties {",
            f"  @supports {PROPERTIES_SUPPORTS_QUERY} {{",
            f"    {PROPERTIES_FALLBACK_SELECTOR} {{",
            *decl_lines,
            "    }",
            "  }",
            "}",
        ]
    )


__all__ = [
    "PROPERTIES_FALLBACK_SELECTOR",
    "PROPERTIES_FALLBACK_SELECTOR_MINIFIED",
    "PROPERTIES_ORDER",
    "PROPERTIES_SUPPORTS_QUERY",
    "PROPERTIES_SUPPORTS_QUERY_MINIFIED",
    "PROPERTY_DEFINITIONS",
    "PropertyDef",
    "extract_property_refs",
    "get_property",
    "has_property",
    "normalize_property_refs",
    "render_properties_layer",
    "render_property_rule",
    "render_property_rules",
]
