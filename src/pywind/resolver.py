"""Pass 02 resolver: utility resolution, variant stacking, `@utility`, `@apply`, and IR graph."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from pywind.css_parser import (
    ApplyDirective,
    AtRule,
    CSSNode,
    CSSRule,
    CustomVariantDirective,
    ImportDirective,
    KeyframesBlock,
    LayerBlock,
    LayerOrderDirective,
    RawComment,
    ReferenceDirective,
    SourceDirective,
    Stylesheet,
    ThemeBlock,
    UnsupportedDirective,
    UtilityBlock,
    VariantDirective,
    expand_source_inline,
)
from pywind.errors import CompileError
from pywind.properties import PROPERTY_DEFINITIONS, extract_property_refs
from pywind.theme import (
    Theme,
    ValueArg,
    find_functional_calls,
)
from pywind.utilities import (
    Candidate,
    UtilityResult,
    decode_arbitrary_value,
    is_safe_arbitrary_value,
    parse_candidate,
    resolve_builtin_utility,
)
from pywind.utilities.helpers import (
    is_length_like,
    is_nonneg_int,
    is_nonneg_number,
    is_percentage,
    is_valid_css_var_name,
    parse_raw_ratio,
    record_emittable_var_refs,
)
from pywind.utilities.parser import _match_delimiter
from pywind.utilities.static import resolve_container_utility
from pywind.variants import (
    ParsedVariant,
    VariantRegistry,
    VariantSortKey,
    VariantTransform,
    _safe_replace_amp,
    parse_variant_token,
)

CANONICAL_LAYERS: tuple[str, ...] = ("properties", "theme", "base", "components", "utilities")

_LAYER_RANK: dict[str, int] = {name: idx for idx, name in enumerate(CANONICAL_LAYERS)}
_MAX_APPLY_DEPTH = 32
_MAX_APPLY_STEPS = 4_096
_MAX_APPLY_DECLS = 4_096
_MAX_APPLY_CHILDREN = 512
_MAX_TOTAL_APPLY_DECLS = 65_536
_MAX_TOTAL_APPLY_CHILDREN = 16_384
_MAX_RULES_PER_CANDIDATE = 64
_MAX_VIRTUAL_RULES_PER_CANDIDATE = 512
_MAX_VIRTUAL_NODES_PER_CANDIDATE = 1024
_MAX_VARIANT_DEPTH = 32


class _VariantFanoutError(CompileError):
    """Internal marker raised when a single candidate exceeds variant fan-out limit."""


_FULL_IMPORTS: frozenset[str] = frozenset(
    {"pywind", "pywind/index", "tailwindcss", "tailwindcss/index"}
)
_THEME_IMPORTS: frozenset[str] = frozenset({"pywind/theme", "tailwindcss/theme"})
_UTILITIES_IMPORTS: frozenset[str] = frozenset({"pywind/utilities", "tailwindcss/utilities"})
_PREFLIGHT_IMPORTS: frozenset[str] = frozenset({"pywind/preflight", "tailwindcss/preflight"})
_ALL_FRAMEWORK_IMPORTS: frozenset[str] = (
    _FULL_IMPORTS | _THEME_IMPORTS | _UTILITIES_IMPORTS | _PREFLIGHT_IMPORTS
)

_UTILITY_ORDER_GROUPS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("sr-only", "not-sr-only", "pointer-events", "visible", "invisible", "collapse"), 10),
    (("static", "fixed", "absolute", "relative", "sticky"), 20),
    (("inset", "start", "end", "top", "right", "bottom", "left"), 30),
    (("z",), 40),
    (("order",), 50),
    (("col", "row"), 60),
    (("float", "clear"), 70),
    (("m", "mx", "my", "ms", "me", "mbs", "mbe", "mt", "mr", "mb", "ml"), 80),
    (("box", "line-clamp"), 90),
    (
        (
            "block",
            "inline",
            "flex",
            "grid",
            "table",
            "contents",
            "flow-root",
            "hidden",
            "container",
        ),
        100,
    ),
    (("aspect", "size", "h", "max-h", "min-h", "w", "max-w", "min-w", "basis"), 110),
    (("shrink", "grow", "flex-shrink", "flex-grow"), 120),
    (("translate", "scale", "rotate", "skew", "transform", "origin", "perspective"), 130),
    (("animate",), 140),
    (("cursor", "touch", "select", "resize", "scroll", "snap", "appearance"), 150),
    (
        (
            "columns",
            "grid-cols",
            "grid-rows",
            "auto-cols",
            "auto-rows",
            "items",
            "justify",
            "content",
            "self",
            "place",
        ),
        160,
    ),
    (("gap", "gap-x", "gap-y", "space-x", "space-y"), 170),
    (("divide",), 180),
    (("overflow", "overscroll", "truncate"), 190),
    (("rounded",), 200),
    (("border",), 210),
    (("bg", "from", "via", "to", "mask"), 220),
    (("p",), 230),
    (("px", "py"), 235),
    (("ps", "pe", "pbs", "pbe", "pt", "pr", "pb", "pl"), 240),
    (("text",), 250),
    (
        (
            "font",
            "leading",
            "tracking",
            "italic",
            "uppercase",
            "lowercase",
            "capitalize",
            "underline",
            "line-through",
            "decoration",
            "indent",
            "whitespace",
            "break",
            "wrap",
            "hyphens",
            "list",
            "align",
            "tab",
        ),
        260,
    ),
    (("opacity",), 270),
    (
        ("shadow", "inset-shadow", "ring", "inset-ring", "outline", "drop-shadow", "text-shadow"),
        280,
    ),
    (
        (
            "blur",
            "brightness",
            "contrast",
            "grayscale",
            "hue-rotate",
            "invert",
            "saturate",
            "sepia",
            "filter",
            "backdrop",
        ),
        290,
    ),
    (("transition", "delay", "duration", "ease", "will-change"), 300),
    (("fill", "stroke", "accent", "caret", "scrollbar"), 310),
)
_ROOT_ORDER_MAP: dict[str, int] = {
    name: rank for names, rank in _UTILITY_ORDER_GROUPS for name in names
}
_PROPERTY_NAME_RE = re.compile(r"^--tw-[a-z0-9-]+$", re.ASCII)
_BUILD_TIME_FN_MARKERS: tuple[str, ...] = ("--spacing(", "--alpha(", "--theme(", "theme(")
_ANIMATION_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*", re.ASCII)
_CSS_FUNC_CALL_RE = re.compile(r"--(?:value|modifier|default)\(")

OrderKey = tuple[int, tuple[VariantSortKey, ...], int, int, str]


@dataclass(frozen=True, slots=True)
class ResolvedRule:
    """Single resolved CSS rule (or raw passthrough node) ready for M5 emission."""

    layer: str | None
    selector: str
    declarations: tuple[tuple[str, str], ...] = ()
    wrappers: tuple[str, ...] = ()
    children: tuple[ResolvedRule, ...] = ()
    order_key: OrderKey = (4, (), 0, 0, "")
    property_refs: frozenset[str] = frozenset()
    keyframe_refs: frozenset[str] = frozenset()
    raw_candidate: str | None = None
    important: bool = False
    raw_css: str | None = None
    source_order: int = 0


@dataclass(frozen=True, slots=True)
class ResolvedGraph:
    """Complete Pass 02 IR consumed by M5 ``emitter.py``."""

    layer_order: tuple[str, ...]
    preflight_enabled: bool
    emit_utilities: bool
    theme: Theme
    rules: tuple[ResolvedRule, ...]
    raw_rules: tuple[ResolvedRule, ...]
    used_vars: frozenset[str]
    used_keyframes: frozenset[str]
    property_refs: frozenset[str]
    custom_keyframes: tuple[KeyframesBlock, ...] = ()
    css_imports: tuple[ImportDirective, ...] = ()
    diagnostics: tuple[str, ...] = ()
    unknown_candidates: tuple[str, ...] = ()
    sources_directives: tuple[SourceDirective, ...] = ()
    framework_import_options: Mapping[str, str | bool] = field(default_factory=dict)


@dataclass(slots=True)
class _ApplyBudget:
    steps: int = 0
    decls: int = 0
    children: int = 0
    total_decls: int = 0
    total_children: int = 0
    max_steps: int = _MAX_APPLY_STEPS
    max_decls: int = _MAX_APPLY_DECLS
    max_children: int = _MAX_APPLY_CHILDREN
    max_total_decls: int = _MAX_TOTAL_APPLY_DECLS
    max_total_children: int = _MAX_TOTAL_APPLY_CHILDREN
    memo: dict[tuple[str, str | None, bool], tuple[ResolvedRule | None, frozenset[str]]] = field(
        default_factory=dict
    )

    def reset_expansion(self) -> None:
        self.steps = 0
        self.decls = 0
        self.children = 0

    def step(self) -> None:
        self.steps += 1
        if self.steps > self.max_steps:
            raise CompileError(f"@apply expansion exceeded step budget ({self.max_steps}).")

    def add_total_decls(self, count: int) -> None:
        self.total_decls += count
        if self.total_decls > self.max_total_decls:
            raise CompileError(
                f"@apply expansion exceeded stylesheet declaration budget ({self.max_total_decls})."
            )

    def add_total_children(self, count: int) -> None:
        self.total_children += count
        if self.total_children > self.max_total_children:
            raise CompileError(
                "@apply expansion exceeded stylesheet child rule budget "
                f"({self.max_total_children})."
            )

    def add_decls(self, count: int) -> None:
        self.decls += count
        if self.decls > self.max_decls:
            raise CompileError(f"@apply expansion exceeded declaration budget ({self.max_decls}).")
        self.add_total_decls(count)

    def add_children(self, count: int) -> None:
        self.children += count
        if self.children > self.max_children:
            raise CompileError(
                f"@apply expansion exceeded child rule budget ({self.max_children})."
            )
        self.add_total_children(count)


def _count_rule_tree(
    rule: ResolvedRule,
    *,
    max_decls: int | None = None,
    max_children: int | None = None,
    memo: dict[tuple[int, int | None, int | None], tuple[int, int]] | None = None,
) -> tuple[int, int]:
    """Return ``(total_decls, total_child_rules)`` with memoization and saturating caps."""
    decl_cap = max_decls + 1 if max_decls is not None else None
    child_cap = max_children + 1 if max_children is not None else None
    if memo is None:
        memo = {}
    root_key = (id(rule), decl_cap, child_cap)
    if root_key in memo:
        return memo[root_key]
    stack: list[tuple[ResolvedRule, bool]] = [(rule, False)]
    while stack:
        node, expanded = stack.pop()
        node_key = (id(node), decl_cap, child_cap)
        if node_key in memo:
            continue
        if not expanded:
            if node.children:
                stack.append((node, True))
                stack.extend(
                    (child, False)
                    for child in node.children
                    if (id(child), decl_cap, child_cap) not in memo
                )
            else:
                d_cnt = len(node.declarations)
                if decl_cap is not None and d_cnt >= decl_cap:
                    d_cnt = decl_cap
                memo[node_key] = (d_cnt, 0)
        else:
            total_decls = len(node.declarations)
            total_children = len(node.children)
            if decl_cap is not None and total_decls >= decl_cap:
                total_decls = decl_cap
            if child_cap is not None and total_children >= child_cap:
                total_children = child_cap
            for child in node.children:
                c_decls, c_children = memo[(id(child), decl_cap, child_cap)]
                total_decls += c_decls
                total_children += c_children
                if decl_cap is not None and total_decls >= decl_cap:
                    total_decls = decl_cap
                if child_cap is not None and total_children >= child_cap:
                    total_children = child_cap
                if (
                    decl_cap is not None
                    and total_decls >= decl_cap
                    and child_cap is not None
                    and total_children >= child_cap
                ):
                    break
            memo[node_key] = (total_decls, total_children)
    return memo[root_key]


def escape_class_selector(candidate: str) -> str:
    """Escape a candidate token using CSSOM ``CSS.escape()`` rules with leading ``.``."""
    if not candidate:
        raise ValueError("Candidate selector must not be empty.")
    out: list[str] = ["."]
    length = len(candidate)
    for i, ch in enumerate(candidate):
        code = ord(ch)
        if code == 0:
            out.append("\ufffd")
        elif (
            (0x01 <= code <= 0x1F)
            or code == 0x7F
            or (i == 0 and "0" <= ch <= "9")
            or (i == 1 and candidate[0] == "-" and "0" <= ch <= "9")
        ):
            out.append(f"\\{code:x} ")
        elif i == 0 and length == 1 and ch == "-":
            out.append(r"\-")
        elif (
            code >= 0x80
            or ch in ("-", "_")
            or ("0" <= ch <= "9")
            or ("A" <= ch <= "Z")
            or ("a" <= ch <= "z")
        ):
            out.append(ch)
        else:
            out.append(f"\\{ch}")
    return "".join(out)


def _replace_unescaped_amp(template: str, replacement: str) -> str:
    return _safe_replace_amp(template, replacement)


def _utility_order_rank(candidate: Candidate, *, is_custom: bool = False) -> int:
    if candidate.is_arbitrary_property:
        return 400
    if is_custom:
        return 500
    stem = candidate.stem
    if stem in _ROOT_ORDER_MAP:
        return _ROOT_ORDER_MAP[stem]
    root = candidate.root
    if root in _ROOT_ORDER_MAP:
        return _ROOT_ORDER_MAP[root]
    dash = stem.find("-")
    if dash != -1:
        prefix = stem[:dash]
        if prefix in _ROOT_ORDER_MAP:
            return _ROOT_ORDER_MAP[prefix]
    return 350


def _mark_important_decls(decls: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    out: list[tuple[str, str]] = []
    for prop, val in decls:
        stripped = val.strip()
        if stripped.lower().endswith("!important"):
            out.append((prop, stripped))
        else:
            out.append((prop, f"{stripped} !important"))
    return tuple(out)


def _mark_important_rule(rule: ResolvedRule) -> ResolvedRule:
    return replace(
        rule,
        declarations=_mark_important_decls(rule.declarations),
        children=tuple(_mark_important_rule(child) for child in rule.children),
        important=True,
    )


def _normalize_custom_utilities(
    custom_utilities: Mapping[str, Sequence[UtilityBlock] | UtilityBlock] | None,
) -> dict[str, list[UtilityBlock]]:
    if not custom_utilities:
        return {}
    normalized: dict[str, list[UtilityBlock]] = {}
    for name, entry in custom_utilities.items():
        if isinstance(entry, UtilityBlock):
            normalized[name] = [entry]
        else:
            normalized[name] = list(entry)
    return normalized


def _normalize_custom_utility_map(
    utilities: Sequence[UtilityBlock],
) -> dict[str, list[UtilityBlock]]:
    out: dict[str, list[UtilityBlock]] = {}
    for block in utilities:
        out.setdefault(block.name, []).append(block)
    return out


def _matches_value_arg(
    arg: ValueArg,
    raw_value: str | None,
    candidate: Candidate,
    theme: Theme,
    used_vars: set[str],
    *,
    is_modifier: bool = False,
) -> str | None:
    if is_modifier:
        mod = candidate.modifier
        if mod is None:
            return arg.value if arg.kind == "default" else None
        if arg.kind == "default":
            return None
        if arg.kind == "literal":
            return mod if mod == arg.value else None
        if arg.kind == "theme":
            return _lookup_custom_theme_arg(arg, mod, theme, used_vars)
        if arg.kind == "arbitrary":
            if mod.startswith("[") and mod.endswith("]"):
                if _match_delimiter(mod, 0) != len(mod) - 1:
                    return None
                decoded = decode_arbitrary_value(mod[1:-1])
                if decoded is None or not decoded:
                    return None
                matched = _match_typed_value(arg.value, decoded)
                if matched is not None:
                    record_emittable_var_refs(matched, theme, used_vars)
                return matched
            if mod.startswith("(") and mod.endswith(")"):
                var_name = mod[1:-1]
                if is_valid_css_var_name(var_name):
                    expr = f"var({var_name})"
                    record_emittable_var_refs(expr, theme, used_vars)
                    return expr
            return None
        if arg.kind == "bare":
            if not is_safe_arbitrary_value(mod):
                return None
            return _match_typed_value(arg.value, mod)
        return None

    if arg.kind == "default":
        if raw_value is None and candidate.arbitrary_value is None and candidate.css_var is None:
            return arg.value
        return None
    if arg.kind == "literal":
        return raw_value if raw_value == arg.value else None
    if arg.kind == "theme":
        if raw_value is None:
            return None
        return _lookup_custom_theme_arg(arg, raw_value, theme, used_vars)
    if arg.kind == "arbitrary":
        if candidate.css_var is not None:
            expr = f"var({candidate.css_var})"
            record_emittable_var_refs(expr, theme, used_vars)
            return expr
        if candidate.arbitrary_value is not None:
            hint = candidate.arbitrary_type
            if hint is not None and arg.value not in ("any", hint):
                return None
            matched = _match_typed_value(arg.value, candidate.arbitrary_value)
            if matched is not None:
                record_emittable_var_refs(matched, theme, used_vars)
            return matched
        return None
    if arg.kind == "bare":
        if (
            raw_value is None
            or candidate.arbitrary_value is not None
            or candidate.css_var is not None
        ):
            return None
        if not is_safe_arbitrary_value(raw_value):
            return None
        if arg.value == "ratio" and candidate.modifier is not None:
            return parse_raw_ratio(raw_value, candidate.modifier)
        return _match_typed_value(arg.value, raw_value)
    return None


def _lookup_custom_theme_arg(
    arg: ValueArg,
    raw_value: str,
    theme: Theme,
    used_vars: set[str],
) -> str | None:
    pattern = arg.value
    if pattern.startswith("--") and "*" in pattern:
        star_idx = pattern.index("*")
        prefix = pattern[:star_idx]
        suffix = pattern[star_idx + 1 :]
        var_name = f"{prefix}{raw_value}{suffix}"
        return theme.get_value_expr(var_name, used_vars=used_vars)
    if pattern.startswith("--"):
        return theme.get_value_expr(pattern, used_vars=used_vars)
    return None


def _match_typed_value(type_name: str, value: str) -> str | None:
    if not is_safe_arbitrary_value(value):
        return None
    t = type_name.strip().lower()
    if t == "any":
        return value
    if t == "integer":
        return value if is_nonneg_int(value) else None
    if t == "number":
        return value if is_nonneg_number(value) else None
    if t == "percentage":
        return value if is_percentage(value) else None
    if t == "length":
        return value if is_length_like(value) else None
    if t in ("color", "shadow", "image", "url", "position", "size", "family-name", "weight"):
        return value
    return None


def _find_call_outside_quotes(text: str, marker: str, start: int) -> int:
    in_quote: str | None = None
    n = len(text)
    i = start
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
            i += 1
            continue
        if text.startswith(marker, i):
            return i
        i += 1
    return -1


def _nodes_accept_slash_modifier(nodes: Sequence[CSSNode]) -> bool:
    for node in nodes:
        if isinstance(node, CSSRule):
            for _prop, raw_val in node.declarations:
                if _CSS_FUNC_CALL_RE.search(raw_val) and any(
                    call.name == "--modifier"
                    or (
                        call.name == "--value"
                        and any(arg.kind == "bare" and arg.value == "ratio" for arg in call.args)
                    )
                    for call in find_functional_calls(raw_val)
                ):
                    return True
            if _nodes_accept_slash_modifier(node.children):
                return True
        elif isinstance(node, AtRule):
            if _nodes_accept_slash_modifier(node.children):
                return True
        elif isinstance(node, VariantDirective) and _nodes_accept_slash_modifier(node.body):
            return True
    return False


def _eval_custom_utility_decl(
    prop: str,
    raw_val: str,
    value_key: str | None,
    candidate: Candidate,
    theme: Theme,
    used_vars: set[str],
) -> tuple[str, str] | None:
    if not _CSS_FUNC_CALL_RE.search(raw_val):
        evaluated = _eval_raw_functions(raw_val, theme, used_vars)
        return (prop, evaluated)

    calls = find_functional_calls(raw_val)
    if not calls:
        evaluated = _eval_raw_functions(raw_val, theme, used_vars)
        return (prop, evaluated)
    decl_vars: set[str] = set()
    out = raw_val
    search_from = 0
    for call in calls:
        resolved: str | None = None
        is_mod = call.name == "--modifier"
        if call.name == "--default":
            if call.args:
                resolved = call.args[0].value
        else:
            for arg in call.args:
                hit = _matches_value_arg(
                    arg, value_key, candidate, theme, decl_vars, is_modifier=is_mod
                )
                if hit is not None:
                    resolved = hit
                    break
        if resolved is None:
            return None
        # Substitute matching functional call span while advancing past prior replacements.
        idx = _find_call_outside_quotes(out, f"{call.name}(", search_from)
        if idx == -1:
            return None
        end = _find_matching_paren(out, idx + len(call.name))
        if end is None:
            return None
        out = out[:idx] + resolved + out[end + 1 :]
        search_from = idx + len(resolved)
    evaluated = _eval_raw_functions(out, theme, decl_vars)
    used_vars.update(decl_vars)
    return (prop, evaluated)


def _find_matching_paren(text: str, open_idx: int) -> int | None:
    depth = 0
    in_quote: str | None = None
    n = len(text)
    i = open_idx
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
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _eval_raw_functions(value: str, theme: Theme, used_vars: set[str]) -> str:
    if any(marker in value.lower() for marker in _BUILD_TIME_FN_MARKERS):
        evaluated = theme.evaluate_css_functions(value, used_vars=used_vars)
    else:
        evaluated = value
    record_emittable_var_refs(evaluated, theme, used_vars)
    return evaluated


def _collect_keyframe_refs(declarations: Iterable[tuple[str, str]], theme: Theme) -> frozenset[str]:
    found: set[str] = set()
    if not theme.keyframes:
        return frozenset()
    for prop, value in declarations:
        low_prop = prop.lower()
        if low_prop not in ("animation", "animation-name"):
            continue
        for match in _ANIMATION_IDENT_RE.findall(value):
            if match in theme.keyframes:
                found.add(match)
    return frozenset(found)


def _safe_css_fragment(text: str) -> bool:
    if "\x00" in text:
        return False
    low = text.lower()
    return "</style" not in low


def _expand_apply_utilities(
    utilities: Sequence[str],
    theme: Theme,
    custom_utilities: Mapping[str, list[UtilityBlock]],
    variant_registry: VariantRegistry,
    *,
    used_vars: set[str],
    used_keyframes: set[str],
    property_refs: set[str],
    apply_stack: tuple[str, ...],
    apply_budget: _ApplyBudget,
    target_layer: str | None,
) -> tuple[list[tuple[str, str]], list[ResolvedRule]]:
    decls: list[tuple[str, str]] = []
    children: list[ResolvedRule] = []
    for token in utilities:
        apply_budget.step()
        if len(apply_stack) > _MAX_APPLY_DEPTH:
            raise CompileError(f"@apply exceeded maximum nesting depth ({_MAX_APPLY_DEPTH}).")
        parsed = parse_candidate(token)
        if parsed is None:
            raise CompileError(f"Unknown or invalid utility in @apply: '{token}'.")
        if theme.prefix is not None:
            pref_tok = token
            if parsed.variants and parsed.variants[0] == theme.prefix:
                pref_tok = token[len(theme.prefix) + 1 :]
                parsed = parse_candidate(pref_tok)
                if parsed is None:
                    raise CompileError(f"Unknown or invalid utility in @apply: '{token}'.")
        decls_before = apply_budget.decls
        children_before = apply_budget.children
        base_rule = resolve_utility(
            parsed,
            theme,
            custom_utilities,
            used_vars=used_vars,
            used_keyframes=used_keyframes,
            property_refs=property_refs,
            variant_registry=variant_registry,
            _apply_stack=apply_stack,
            _apply_budget=apply_budget,
        )
        if base_rule is None:
            raise CompileError(f"Unknown utility in @apply: '{token}'.")
        delta_decls = apply_budget.decls - decls_before
        delta_children = apply_budget.children - children_before
        decl_rem = min(
            apply_budget.max_decls - apply_budget.decls,
            apply_budget.max_total_decls - apply_budget.total_decls,
        )
        child_rem = min(
            apply_budget.max_children - apply_budget.children,
            apply_budget.max_total_children - apply_budget.total_children,
        )
        decl_cap = max(0, decl_rem) + delta_decls
        child_cap = max(0, child_rem) + delta_children
        if parsed.variants:
            variant_rules = apply_variants(
                replace(base_rule, selector="&", layer=target_layer),
                parsed.variants,
                variant_registry,
                theme=theme,
            )
            if variant_rules is None:
                raise CompileError(f"Invalid variant in @apply: '{token}'.")
            total_v_decls = 0
            total_v_children = 0
            tree_memo: dict[tuple[int, int | None, int | None], tuple[int, int]] = {}
            for vr in variant_rules:
                v_decls, v_children = _count_rule_tree(
                    vr,
                    max_decls=decl_cap,
                    max_children=child_cap,
                    memo=tree_memo,
                )
                total_v_decls += v_decls
                total_v_children += 1 + v_children
                if total_v_decls > decl_cap or total_v_children > child_cap:
                    break
            apply_budget.add_decls(max(0, total_v_decls - delta_decls))
            apply_budget.add_children(max(0, total_v_children - delta_children))
            children.extend(variant_rules)
        else:
            b_decls, b_children = _count_rule_tree(
                base_rule,
                max_decls=decl_cap,
                max_children=child_cap,
            )
            apply_budget.add_decls(max(0, b_decls - delta_decls))
            apply_budget.add_children(max(0, b_children - delta_children))
            decls.extend(base_rule.declarations)
            children.extend(base_rule.children)
    return (decls, children)


def _expand_block_nodes(
    nodes: Sequence[CSSNode],
    theme: Theme,
    custom_utilities: Mapping[str, list[UtilityBlock]],
    variant_registry: VariantRegistry,
    *,
    value_key: str | None,
    candidate: Candidate | None,
    used_vars: set[str],
    used_keyframes: set[str],
    property_refs: set[str],
    apply_stack: tuple[str, ...],
    apply_budget: _ApplyBudget,
    target_layer: str | None,
    _variant_depth: int = 0,
) -> tuple[list[tuple[str, str]], list[ResolvedRule]] | None:
    direct_decls: list[tuple[str, str]] = []
    children: list[ResolvedRule] = []
    for node in nodes:
        if isinstance(node, ApplyDirective):
            a_decls, a_children = _expand_apply_utilities(
                node.utilities,
                theme,
                custom_utilities,
                variant_registry,
                used_vars=used_vars,
                used_keyframes=used_keyframes,
                property_refs=property_refs,
                apply_stack=apply_stack,
                apply_budget=apply_budget,
                target_layer=target_layer,
            )
            direct_decls.extend(a_decls)
            children.extend(a_children)
        elif isinstance(node, CSSRule):
            if candidate is None:
                apply_budget.reset_expansion()
            if not _safe_css_fragment(node.selector):
                raise CompileError(f"Unsafe CSS selector: {node.selector!r}")
            rule_decls: list[tuple[str, str]] = []
            had_value_decl = False
            matched_value_decl = False
            had_mod_decl = False
            matched_mod_decl = False
            had_func_decl = False
            matched_func_decl = False
            for prop, raw_val in node.declarations:
                if candidate is not None:
                    calls = (
                        find_functional_calls(raw_val) if _CSS_FUNC_CALL_RE.search(raw_val) else ()
                    )
                    call_names = {c.name for c in calls}
                    has_func = bool(calls)
                    has_value_call = "--value" in call_names
                    has_mod_call = "--modifier" in call_names
                    if has_func:
                        had_func_decl = True
                    if has_value_call:
                        had_value_decl = True
                    if has_mod_call:
                        had_mod_decl = True
                    evaluated_pair = _eval_custom_utility_decl(
                        prop, raw_val, value_key, candidate, theme, used_vars
                    )
                    if evaluated_pair is None:
                        if has_func:
                            continue
                        return None
                    if not _safe_css_fragment(evaluated_pair[1]):
                        raise CompileError(f"Unsafe CSS value in @utility: {evaluated_pair[1]!r}")
                    if has_func:
                        matched_func_decl = True
                    if has_value_call:
                        matched_value_decl = True
                    if has_mod_call:
                        matched_mod_decl = True
                    rule_decls.append(evaluated_pair)
                else:
                    ev = _eval_raw_functions(raw_val, theme, used_vars)
                    if not _safe_css_fragment(ev):
                        raise CompileError(f"Unsafe CSS value in rule: {ev!r}")
                    rule_decls.append((prop, ev))
            if (
                (had_value_decl and not matched_value_decl)
                or (
                    had_mod_decl
                    and candidate is not None
                    and candidate.modifier is not None
                    and not matched_mod_decl
                )
                or (had_func_decl and not matched_func_decl)
            ):
                return None
            rule_children: list[ResolvedRule] = []
            for apply_dir in node.applies:
                a_decls, a_children = _expand_apply_utilities(
                    apply_dir.utilities,
                    theme,
                    custom_utilities,
                    variant_registry,
                    used_vars=used_vars,
                    used_keyframes=used_keyframes,
                    property_refs=property_refs,
                    apply_stack=apply_stack,
                    apply_budget=apply_budget,
                    target_layer=target_layer,
                )
                rule_decls.extend(a_decls)
                rule_children.extend(a_children)
            if node.children:
                nested = _expand_block_nodes(
                    node.children,
                    theme,
                    custom_utilities,
                    variant_registry,
                    value_key=value_key,
                    candidate=candidate,
                    used_vars=used_vars,
                    used_keyframes=used_keyframes,
                    property_refs=property_refs,
                    apply_stack=apply_stack,
                    apply_budget=apply_budget,
                    target_layer=target_layer,
                    _variant_depth=_variant_depth,
                )
                if nested is None:
                    return None
                rule_decls.extend(nested[0])
                rule_children.extend(nested[1])
            p_refs = extract_property_refs(rule_decls)
            k_refs = _collect_keyframe_refs(rule_decls, theme)
            property_refs.update(p_refs)
            used_keyframes.update(k_refs)
            if node.selector == "&":
                direct_decls.extend(rule_decls)
                children.extend(rule_children)
            else:
                children.append(
                    ResolvedRule(
                        layer=target_layer,
                        selector=node.selector,
                        declarations=tuple(rule_decls),
                        children=tuple(rule_children),
                        property_refs=p_refs,
                        keyframe_refs=k_refs,
                    )
                )
        elif isinstance(node, AtRule):
            # Always read AtRule.children (nested grouping at-rules leave AtRule.body == "").
            nested = _expand_block_nodes(
                node.children,
                theme,
                custom_utilities,
                variant_registry,
                value_key=value_key,
                candidate=candidate,
                used_vars=used_vars,
                used_keyframes=used_keyframes,
                property_refs=property_refs,
                apply_stack=apply_stack,
                apply_budget=apply_budget,
                target_layer=target_layer,
                _variant_depth=_variant_depth,
            )
            if nested is None:
                return None
            header = f"@{node.name} {node.params}".strip() if node.params else f"@{node.name}"
            if not _safe_css_fragment(header):
                raise CompileError(f"Unsafe CSS at-rule: {header!r}")
            if nested[0] or nested[1]:
                children.append(
                    ResolvedRule(
                        layer=target_layer,
                        selector="",
                        declarations=tuple(nested[0]),
                        wrappers=(header,),
                        children=tuple(nested[1]),
                    )
                )
        elif isinstance(node, VariantDirective):
            if _variant_depth >= _MAX_VARIANT_DEPTH:
                raise CompileError(
                    f"@variant exceeded maximum nesting depth ({_MAX_VARIANT_DEPTH})."
                )
            v_transforms = variant_registry.resolve(node.name)
            if v_transforms is None:
                raise CompileError(f"Unknown variant in @variant '{node.name}'.")
            if len(v_transforms) > _MAX_RULES_PER_CANDIDATE:
                raise CompileError(
                    f"@variant '{node.name}' exceeded expansion limit ({_MAX_RULES_PER_CANDIDATE})."
                )
            nested = _expand_block_nodes(
                node.body,
                theme,
                custom_utilities,
                variant_registry,
                value_key=value_key,
                candidate=candidate,
                used_vars=used_vars,
                used_keyframes=used_keyframes,
                property_refs=property_refs,
                apply_stack=apply_stack,
                apply_budget=apply_budget,
                target_layer=target_layer,
                _variant_depth=_variant_depth + 1,
            )
            if nested is None:
                return None
            inner_rule = ResolvedRule(
                layer=target_layer,
                selector="&",
                declarations=tuple(nested[0]),
                children=tuple(nested[1]),
            )
            t_count = len(v_transforms)
            if t_count:
                decl_rem = max(
                    0,
                    min(
                        apply_budget.max_decls - apply_budget.decls,
                        apply_budget.max_total_decls - apply_budget.total_decls,
                    ),
                )
                child_rem = max(
                    0,
                    min(
                        apply_budget.max_children - apply_budget.children,
                        apply_budget.max_total_children - apply_budget.total_children,
                    ),
                )
                d_cnt, c_cnt = _count_rule_tree(
                    inner_rule,
                    max_decls=decl_rem,
                    max_children=child_rem,
                )
                mult = t_count - 1
                if mult > 0:
                    extra_decls = (
                        decl_rem + 1 if d_cnt > 0 and d_cnt > decl_rem // mult else mult * d_cnt
                    )
                    extra_children = (
                        child_rem + 1
                        if c_cnt > 0 and c_cnt > child_rem // mult
                        else mult * c_cnt + t_count
                    )
                else:
                    extra_decls = 0
                    extra_children = t_count
                apply_budget.add_decls(extra_decls)
                apply_budget.add_children(extra_children)
                children.extend(_apply_transforms_to_rule(inner_rule, v_transforms))
    return (direct_decls, children)


def _match_custom_utility(
    candidate: Candidate,
    custom_utilities: Mapping[str, list[UtilityBlock]],
) -> list[tuple[UtilityBlock, str | None]]:
    if not custom_utilities or candidate.negative or candidate.is_arbitrary_property:
        return []
    matches: list[tuple[UtilityBlock, str | None]] = []
    # Exact static match (only when no value/arbitrary/css_var suffix)
    if candidate.arbitrary_value is None and candidate.css_var is None:
        blocks = custom_utilities.get(candidate.stem)
        if blocks:
            matches.extend(
                (block, None) for block in blocks if block.functional or candidate.modifier is None
            )
    # Functional match when arbitrary/css_var suffix parsed by parser
    if candidate.arbitrary_value is not None or candidate.css_var is not None:
        blocks = custom_utilities.get(candidate.root)
        if blocks:
            matches.extend((block, None) for block in blocks if block.functional)
        return matches
    # Functional longest-prefix match on hyphenated stem
    stem = candidate.stem
    idx = stem.rfind("-")
    while idx > 0:
        prefix = stem[:idx]
        val = stem[idx + 1 :]
        blocks = custom_utilities.get(prefix)
        if blocks and val:
            matches.extend((block, val) for block in blocks if block.functional)
        idx = stem.rfind("-", 0, idx)
    return matches


def _utility_result_to_rule(
    result: UtilityResult,
    candidate: Candidate,
    *,
    layer: str | None = "utilities",
    is_custom: bool = False,
) -> ResolvedRule:
    base_sel = escape_class_selector(candidate.raw)
    selector = _replace_unescaped_amp(result.selector_template, base_sel)
    children = tuple(
        ResolvedRule(
            layer=layer,
            selector=(
                _replace_unescaped_amp(sub.selector_template, base_sel)
                if sub.selector_template is not None
                else ""
            ),
            declarations=sub.declarations,
            wrappers=sub.wrappers,
        )
        for sub in result.sub_rules
    )
    rank = _utility_order_rank(candidate, is_custom=is_custom)
    layer_rank = _LAYER_RANK.get(layer or "", 5)
    return ResolvedRule(
        layer=layer,
        selector=selector,
        declarations=result.declarations,
        wrappers=(),
        children=children,
        order_key=(layer_rank, (), rank, 0, candidate.raw),
        property_refs=result.property_refs,
        keyframe_refs=result.used_keyframes,
        raw_candidate=candidate.raw,
        important=False,
    )


def resolve_utility(
    candidate: Candidate,
    theme: Theme,
    custom_utilities: Mapping[str, Sequence[UtilityBlock] | UtilityBlock] | None = None,
    *,
    used_vars: set[str] | None = None,
    used_keyframes: set[str] | None = None,
    property_refs: set[str] | None = None,
    variant_registry: VariantRegistry | None = None,
    _apply_stack: tuple[str, ...] = (),
    _apply_budget: _ApplyBudget | None = None,
) -> ResolvedRule | None:
    """Resolve a single parsed ``Candidate`` into an unvarianted ``ResolvedRule``."""
    vars_sink = used_vars if used_vars is not None else set()
    kf_sink = used_keyframes if used_keyframes is not None else set()
    prop_sink = property_refs if property_refs is not None else set()
    budget = _apply_budget if _apply_budget is not None else _ApplyBudget()
    v_reg = variant_registry if variant_registry is not None else VariantRegistry(theme)
    custom_map = _normalize_custom_utilities(custom_utilities)

    apply_important = candidate.important or theme.important_mode
    cache_key = (candidate.base, candidate.modifier, apply_important)
    if _apply_stack and cache_key in budget.memo:
        cached, cached_vars = budget.memo[cache_key]
        if cached is not None:
            vars_sink.update(cached_vars)
            prop_sink.update(cached.property_refs)
            kf_sink.update(cached.keyframe_refs)
        return cached

    # 1. Arbitrary property
    if candidate.is_arbitrary_property:
        res = resolve_builtin_utility(candidate, theme)
        if res is None:
            return None
        record_emittable_var_refs(res.declarations[0][1], theme, vars_sink)
        rule = _utility_result_to_rule(res, candidate)
        if apply_important:
            rule = _mark_important_rule(rule)
        rule = replace(rule, order_key=(4, (), 400, 1 if apply_important else 0, candidate.raw))
        prop_sink.update(rule.property_refs)
        return rule

    # 2. Custom `@utility` blocks (multiple same-name blocks tried in source order)
    custom_matches = _match_custom_utility(candidate, custom_map)
    if custom_matches:
        matched_decls: list[tuple[str, str]] = []
        matched_children: list[ResolvedRule] = []
        matched_any = False
        agg_vars: set[str] = set()
        agg_kfs: set[str] = set()
        agg_props: set[str] = set()
        # Special Tailwind v4 rule: `@utility container` extends built-in `container`.
        if (
            candidate.stem == "container"
            and not candidate.arbitrary_value
            and not candidate.css_var
        ):
            base_c = resolve_container_utility(theme)
            base_rule = _utility_result_to_rule(base_c, candidate)
            matched_decls.extend(base_rule.declarations)
            matched_children.extend(base_rule.children)
            agg_vars.update(base_c.used_vars)
            agg_kfs.update(base_c.used_keyframes)
            agg_props.update(base_rule.property_refs)
        for block, val_key in custom_matches:
            cycle_id = block.name if not block.functional else f"{block.name}-{val_key or ''}"
            if cycle_id in _apply_stack or candidate.stem in _apply_stack:
                chain_origin = cycle_id if cycle_id in _apply_stack else candidate.stem
                idx = _apply_stack.index(chain_origin)
                chain = " -> ".join([*_apply_stack[idx:], chain_origin])
                raise CompileError(f"Circular @apply dependency: {chain}")
            if (
                candidate.modifier is not None
                and block.functional
                and not _nodes_accept_slash_modifier(block.nodes)
            ):
                continue
            local_vars: set[str] = set()
            local_kfs: set[str] = set()
            local_props: set[str] = set()
            expanded = _expand_block_nodes(
                block.nodes,
                theme,
                custom_map,
                v_reg,
                value_key=val_key,
                candidate=candidate,
                used_vars=local_vars,
                used_keyframes=local_kfs,
                property_refs=local_props,
                apply_stack=(*_apply_stack, candidate.stem),
                apply_budget=budget,
                target_layer="utilities",
            )
            if expanded is None:
                continue
            matched_any = True
            matched_decls.extend(expanded[0])
            matched_children.extend(expanded[1])
            agg_vars.update(local_vars)
            agg_kfs.update(local_kfs)
            agg_props.update(local_props)
        if matched_any:
            all_props = agg_props | extract_property_refs(matched_decls)
            all_kfs = agg_kfs | _collect_keyframe_refs(matched_decls, theme)
            vars_sink.update(agg_vars)
            kf_sink.update(all_kfs)
            prop_sink.update(all_props)
            rule = ResolvedRule(
                layer="utilities",
                selector=escape_class_selector(candidate.raw),
                declarations=tuple(matched_decls),
                children=tuple(matched_children),
                order_key=(
                    4,
                    (),
                    _utility_order_rank(candidate, is_custom=True),
                    1 if apply_important else 0,
                    candidate.raw,
                ),
                property_refs=frozenset(all_props),
                keyframe_refs=frozenset(all_kfs),
                raw_candidate=candidate.raw,
                important=False,
            )
            if apply_important:
                rule = _mark_important_rule(rule)
            if _apply_stack:
                budget.memo[cache_key] = (rule, frozenset(agg_vars))
            return rule

    # 3-5. Built-in container, static (890), and functional (315) registries
    res = resolve_builtin_utility(candidate, theme)
    if res is None:
        if _apply_stack:
            budget.memo[cache_key] = (None, frozenset())
        return None
    vars_sink.update(res.used_vars)
    kf_sink.update(res.used_keyframes)
    prop_sink.update(res.property_refs)
    rule = _utility_result_to_rule(res, candidate)
    if apply_important:
        rule = _mark_important_rule(rule)
    rule = replace(
        rule,
        order_key=(
            rule.order_key[0],
            (),
            _utility_order_rank(candidate),
            1 if apply_important else 0,
            candidate.raw,
        ),
    )
    if _apply_stack:
        budget.memo[cache_key] = (rule, res.used_vars)
    return rule


def _prepend_declarations(
    base_decls: tuple[tuple[str, str], ...],
    prepended: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    if not prepended:
        return base_decls
    existing_set = set(base_decls)
    prefix = tuple(item for item in prepended if item not in existing_set)
    return prefix + base_decls


def _apply_transforms_to_rule(
    rule: ResolvedRule,
    transforms: Sequence[VariantTransform],
) -> list[ResolvedRule]:
    out: list[ResolvedRule] = []
    for tr in transforms:
        new_sel = _replace_unescaped_amp(tr.selector_template, rule.selector)
        new_decls = _prepend_declarations(rule.declarations, tr.prepend_declarations)
        new_children = tuple(
            replace(
                child,
                selector=(
                    _replace_unescaped_amp(tr.selector_template, child.selector)
                    if child.selector
                    else ""
                ),
            )
            for child in rule.children
        )
        new_sort = (*rule.order_key[1], tr.sort_key)
        out.append(
            replace(
                rule,
                selector=new_sel,
                declarations=new_decls,
                wrappers=(*rule.wrappers, *tr.wrappers),
                children=new_children,
                order_key=(
                    rule.order_key[0],
                    new_sort,
                    rule.order_key[2],
                    rule.order_key[3],
                    rule.order_key[4],
                ),
            )
        )
    return out


def _apply_variants_bounded(
    rule: ResolvedRule,
    parsed_list: Sequence[ParsedVariant],
    registry: VariantRegistry,
    *,
    _depth: int = 0,
    _max_decls: int | None = None,
    _max_children: int | None = None,
) -> tuple[list[ResolvedRule], int, int] | None:
    """Apply parsed variants returning ``(rules, virtual_rules, virtual_nodes)``."""
    if not parsed_list:
        return ([rule], 1, 1)

    # Check outer-to-inner `before:` / `after:` nesting case (Edge Case #16).
    for idx, pv in enumerate(parsed_list):
        transforms = registry.resolve(pv)
        if transforms is None:
            return None
        if (
            idx < len(parsed_list) - 1
            and len(transforms) == 1
            and transforms[0].nest_inner
            and transforms[0].prepend_declarations
        ):
            tr = transforms[0]
            outer_sel = _replace_unescaped_amp(tr.selector_template, rule.selector)
            inner_base = replace(rule, selector="&", wrappers=())
            if _depth + 1 >= _MAX_VARIANT_DEPTH:
                raise _VariantFanoutError(
                    f"Variant expansion exceeded nesting depth ({_MAX_VARIANT_DEPTH})."
                )
            inner_res = _apply_variants_bounded(
                inner_base,
                parsed_list[idx + 1 :],
                registry,
                _depth=_depth + 1,
                _max_decls=_max_decls,
                _max_children=_max_children,
            )
            if inner_res is None:
                return None
            inner_rules, inner_vrules, inner_vnodes = inner_res
            outer_vnodes = 1 + inner_vnodes
            if (
                inner_vrules > _MAX_VIRTUAL_RULES_PER_CANDIDATE
                or outer_vnodes > _MAX_VIRTUAL_NODES_PER_CANDIDATE
            ):
                raise _VariantFanoutError(
                    f"Variant expansion exceeded virtual node limit "
                    f"({_MAX_VIRTUAL_NODES_PER_CANDIDATE})."
                )
            adjusted_inner: list[ResolvedRule] = []
            for r in inner_rules:
                if r.selector.startswith(("& ::marker", "& ::-webkit-details-marker")):
                    r = replace(r, selector=f"& *::{r.selector[4:]}")
                adjusted_inner.append(r)
            inner_keys: list[VariantSortKey] = []
            for r in adjusted_inner:
                for key in r.order_key[1]:
                    if key not in inner_keys:
                        inner_keys.append(key)
            # Apply remaining prefix variants (before `idx`) around the outer rule.
            outer_rule = ResolvedRule(
                layer=rule.layer,
                selector=outer_sel,
                declarations=tr.prepend_declarations,
                wrappers=(*rule.wrappers, *tr.wrappers),
                children=tuple(adjusted_inner),
                order_key=(
                    rule.order_key[0],
                    (tr.sort_key, *inner_keys),
                    rule.order_key[2],
                    rule.order_key[3],
                    rule.order_key[4],
                ),
                property_refs=rule.property_refs,
                keyframe_refs=rule.keyframe_refs,
                raw_candidate=rule.raw_candidate,
                important=rule.important,
            )
            if idx == 0:
                return ([outer_rule], inner_vrules, outer_vnodes)
            # Prefix variants wrap the outer rule without re-running `idx`.
            prefix_rules = [replace(rule, declarations=(), children=())]
            for p_idx in range(idx):
                p_tr = registry.resolve(parsed_list[p_idx])
                if p_tr is None:
                    return None
                projected_total = len(prefix_rules) * len(p_tr)
                if projected_total > _MAX_RULES_PER_CANDIDATE:
                    raise _VariantFanoutError(
                        f"Variant expansion exceeded limit ({_MAX_RULES_PER_CANDIDATE})."
                    )
                if (
                    projected_total * inner_vrules > _MAX_VIRTUAL_RULES_PER_CANDIDATE
                    or projected_total * outer_vnodes > _MAX_VIRTUAL_NODES_PER_CANDIDATE
                ):
                    raise _VariantFanoutError(
                        f"Variant expansion exceeded virtual node limit "
                        f"({_MAX_VIRTUAL_NODES_PER_CANDIDATE})."
                    )
                next_prefix: list[ResolvedRule] = []
                for cur in prefix_rules:
                    next_prefix.extend(_apply_transforms_to_rule(cur, p_tr))
                prefix_rules = next_prefix
            wrapped_rules = [
                replace(
                    pr,
                    selector=_replace_unescaped_amp(tr.selector_template, pr.selector),
                    declarations=tr.prepend_declarations,
                    wrappers=(*pr.wrappers, *tr.wrappers),
                    children=tuple(adjusted_inner),
                    order_key=(
                        pr.order_key[0],
                        (*pr.order_key[1], tr.sort_key, *inner_keys),
                        pr.order_key[2],
                        pr.order_key[3],
                        pr.order_key[4],
                    ),
                )
                for pr in prefix_rules
            ]
            return (
                wrapped_rules,
                len(wrapped_rules) * inner_vrules,
                len(wrapped_rules) * outer_vnodes,
            )

    resolved_transforms: list[list[VariantTransform]] = []
    projected_total = 1
    for pv in parsed_list:
        transforms = registry.resolve(pv)
        if transforms is None:
            return None
        resolved_transforms.append(transforms)
        projected_total *= len(transforms)
        if projected_total > _MAX_RULES_PER_CANDIDATE:
            raise _VariantFanoutError(
                f"Variant expansion exceeded limit ({_MAX_RULES_PER_CANDIDATE})."
            )
    if projected_total > 0 and (_max_decls is not None or _max_children is not None):
        r_decls, r_children = _count_rule_tree(
            rule, max_decls=_max_decls, max_children=_max_children
        )
        if (
            _max_children is not None
            and r_children > 0
            and projected_total > _max_children // r_children
        ):
            raise CompileError(
                "@apply expansion exceeded stylesheet child rule budget "
                f"({_MAX_TOTAL_APPLY_CHILDREN})."
            )
        if _max_decls is not None and r_decls > 0 and projected_total > _max_decls // r_decls:
            raise CompileError(
                "@apply expansion exceeded stylesheet declaration budget "
                f"({_MAX_TOTAL_APPLY_DECLS})."
            )
    current: list[ResolvedRule] = [rule]
    for transforms in resolved_transforms:
        next_rules: list[ResolvedRule] = []
        for cur in current:
            next_rules.extend(_apply_transforms_to_rule(cur, transforms))
        current = next_rules
    return (current, len(current), len(current))


def apply_variants(
    rule: ResolvedRule,
    variants: Sequence[ParsedVariant | str],
    registry: VariantRegistry,
    *,
    theme: Theme | None = None,
) -> list[ResolvedRule] | None:
    """Apply stacked variants left-to-right (outer-to-inner) to ``rule``.

    Preserves Tailwind v4.3.5 CSS nesting semantics for ``before:hover:`` vs
    ``hover:before:`` (Edge Case #16) and enforces expansion fan-out limits.
    """
    if not variants:
        return [rule]
    _ = theme
    parsed_list: list[ParsedVariant] = []
    for v in variants:
        pv = parse_variant_token(v) if isinstance(v, str) else v
        if pv is None:
            return None
        parsed_list.append(pv)
    result = _apply_variants_bounded(rule, parsed_list, registry)
    return result[0] if result is not None else None


def _determine_import_flags(
    stylesheet: Stylesheet,
    include_preflight: bool,
) -> tuple[bool, bool, dict[str, str | bool], list[ImportDirective]]:
    fw_imports: list[ImportDirective] = []
    css_imports: list[ImportDirective] = []
    fw_opts: dict[str, str | bool] = {}
    for imp in stylesheet.imports:
        if imp.target in _ALL_FRAMEWORK_IMPORTS:
            fw_imports.append(imp)
            fw_opts.update(imp.options)
        else:
            css_imports.append(imp)
    has_reference = bool(stylesheet.references)
    if not fw_imports:
        if has_reference:
            return (False, False, fw_opts, css_imports)
        return (include_preflight, True, fw_opts, css_imports)
    emit_preflight = False
    emit_utilities = False
    for imp in fw_imports:
        if imp.target in _FULL_IMPORTS:
            emit_preflight = include_preflight
            emit_utilities = True
        elif imp.target in _PREFLIGHT_IMPORTS:
            emit_preflight = include_preflight
        elif imp.target in _UTILITIES_IMPORTS:
            emit_utilities = True
    return (emit_preflight, emit_utilities, fw_opts, css_imports)


def _walk_raw_nodes(
    nodes: Sequence[CSSNode],
    theme: Theme,
    custom_utilities: Mapping[str, list[UtilityBlock]],
    variant_registry: VariantRegistry,
    *,
    layer: str | None,
    wrappers: tuple[str, ...],
    out_raw: list[ResolvedRule],
    custom_keyframes: list[KeyframesBlock],
    user_properties: set[str],
    used_vars: set[str],
    used_keyframes: set[str],
    property_refs: set[str],
    counter: list[int],
    apply_budget: _ApplyBudget,
) -> None:
    for node in nodes:
        if isinstance(
            node, (ImportDirective, LayerOrderDirective, SourceDirective, ReferenceDirective)
        ):
            continue
        if isinstance(
            node,
            (
                CustomVariantDirective,
                ThemeBlock,
                UnsupportedDirective,
                UtilityBlock,
            ),
        ):
            continue
        if isinstance(node, KeyframesBlock):
            custom_keyframes.append(node)
            for kf_rule in node.rules:
                for _p, v in kf_rule.declarations:
                    record_emittable_var_refs(v, theme, used_vars)
            continue
        if isinstance(node, RawComment):
            if not _safe_css_fragment(node.text):
                raise CompileError(f"Unsafe CSS comment: {node.text!r}")
            counter[0] += 1
            out_raw.append(
                ResolvedRule(
                    layer=layer,
                    selector="",
                    wrappers=wrappers,
                    raw_css=node.text,
                    important=node.important,
                    source_order=counter[0],
                )
            )
            continue
        if isinstance(node, LayerBlock):
            next_layer = node.name if node.name else layer
            _walk_raw_nodes(
                node.body,
                theme,
                custom_utilities,
                variant_registry,
                layer=next_layer,
                wrappers=wrappers,
                out_raw=out_raw,
                custom_keyframes=custom_keyframes,
                user_properties=user_properties,
                used_vars=used_vars,
                used_keyframes=used_keyframes,
                property_refs=property_refs,
                counter=counter,
                apply_budget=apply_budget,
            )
            continue
        if isinstance(node, AtRule):
            if node.name == "property" and node.params.strip().startswith("--"):
                prop_name = node.params.strip()
                if not _safe_css_fragment(prop_name) or not is_valid_css_var_name(prop_name):
                    raise CompileError(f"Unsafe @property name: {prop_name!r}")
                if _PROPERTY_NAME_RE.match(prop_name):
                    user_properties.add(prop_name)
                decls: list[tuple[str, str]] = []
                for child in node.children:
                    if isinstance(child, CSSRule):
                        for p, v in child.declarations:
                            ev = _eval_raw_functions(v, theme, used_vars)
                            if not _safe_css_fragment(p) or not _safe_css_fragment(ev):
                                raise CompileError(f"Unsafe CSS value in @property: {ev!r}")
                            decls.append((p, ev))
                counter[0] += 1
                out_raw.append(
                    ResolvedRule(
                        layer=None,
                        selector=f"@property {prop_name}",
                        declarations=tuple(decls),
                        wrappers=wrappers,
                        source_order=counter[0],
                    )
                )
                continue
            header = f"@{node.name} {node.params}".strip() if node.params else f"@{node.name}"
            if not _safe_css_fragment(header):
                raise CompileError(f"Unsafe CSS at-rule: {header!r}")
            if node.children:
                # Always traverse AtRule.children (never rely on AtRule.body when nested!).
                inner_rules: list[ResolvedRule] = []
                _walk_raw_nodes(
                    node.children,
                    theme,
                    custom_utilities,
                    variant_registry,
                    layer=layer,
                    wrappers=(*wrappers, header),
                    out_raw=inner_rules,
                    custom_keyframes=custom_keyframes,
                    user_properties=user_properties,
                    used_vars=used_vars,
                    used_keyframes=used_keyframes,
                    property_refs=property_refs,
                    counter=counter,
                    apply_budget=apply_budget,
                )
                out_raw.extend(inner_rules)
            else:
                counter[0] += 1
                raw_text = f"{header} {{ {node.body} }}" if node.body else f"{header};"
                if not _safe_css_fragment(raw_text):
                    raise CompileError(f"Unsafe CSS at-rule: {raw_text!r}")
                out_raw.append(
                    ResolvedRule(
                        layer=layer,
                        selector="",
                        wrappers=wrappers,
                        raw_css=raw_text,
                        source_order=counter[0],
                    )
                )
            continue
        if isinstance(node, CSSRule):
            apply_budget.reset_expansion()
            if not _safe_css_fragment(node.selector):
                raise CompileError(f"Unsafe CSS selector: {node.selector!r}")
            rule_decls: list[tuple[str, str]] = []
            rule_children: list[ResolvedRule] = []
            for p, v in node.declarations:
                ev = _eval_raw_functions(v, theme, used_vars)
                if not _safe_css_fragment(ev):
                    raise CompileError(f"Unsafe CSS value in rule: {ev!r}")
                rule_decls.append((p, ev))
            for apply_dir in node.applies:
                a_decls, a_children = _expand_apply_utilities(
                    apply_dir.utilities,
                    theme,
                    custom_utilities,
                    variant_registry,
                    used_vars=used_vars,
                    used_keyframes=used_keyframes,
                    property_refs=property_refs,
                    apply_stack=(),
                    apply_budget=apply_budget,
                    target_layer=layer,
                )
                rule_decls.extend(a_decls)
                rule_children.extend(a_children)
            if node.children:
                nested = _expand_block_nodes(
                    node.children,
                    theme,
                    custom_utilities,
                    variant_registry,
                    value_key=None,
                    candidate=None,
                    used_vars=used_vars,
                    used_keyframes=used_keyframes,
                    property_refs=property_refs,
                    apply_stack=(),
                    apply_budget=apply_budget,
                    target_layer=layer,
                )
                if nested is not None:
                    rule_decls.extend(nested[0])
                    rule_children.extend(nested[1])
            p_refs = extract_property_refs(rule_decls)
            k_refs = _collect_keyframe_refs(rule_decls, theme)
            property_refs.update(p_refs)
            used_keyframes.update(k_refs)
            counter[0] += 1
            out_raw.append(
                ResolvedRule(
                    layer=layer,
                    selector=node.selector,
                    declarations=tuple(rule_decls),
                    wrappers=wrappers,
                    children=tuple(rule_children),
                    property_refs=p_refs,
                    keyframe_refs=k_refs,
                    source_order=counter[0],
                )
            )


def _strip_prefix(raw: str, prefix: str | None) -> str | None:
    if prefix is None:
        return raw
    marker = f"{prefix}:"
    if not raw.startswith(marker):
        return None
    stripped = raw[len(marker) :]
    return stripped if stripped else None


def resolve_candidates(
    candidates: Iterable[str],
    stylesheet: Stylesheet,
    theme: Theme,
    *,
    include_preflight: bool = True,
) -> ResolvedGraph:
    """Resolve scanned candidates and stylesheet directives into a sorted ``ResolvedGraph``."""
    preflight_enabled, emit_utilities, fw_opts, css_imports = _determine_import_flags(
        stylesheet, include_preflight
    )
    custom_utilities = _normalize_custom_utility_map(stylesheet.utilities)
    variant_registry = VariantRegistry.from_stylesheet(stylesheet, theme)

    diagnostics: list[str] = []
    for unsup in stylesheet.unsupported:
        if unsup.name == "config":
            diagnostics.append(
                "Unsupported directive '@config': PyWind runs pure Python without Node.js; "
                "use '@theme' in CSS or '[tool.pywind]' in pyproject.toml."
            )
        elif unsup.name == "plugin":
            diagnostics.append(
                "Unsupported directive '@plugin': PyWind runs pure Python without Node.js; "
                "use '@utility' or '@custom-variant' instead."
            )
        else:
            diagnostics.append(f"Unsupported directive '@{unsup.name}'.")

    # Apply @source inline / @source not inline directives.
    active_candidates: set[str] = set(candidates)
    blocked_candidates: set[str] = set()
    for src in stylesheet.sources:
        if src.inline is None:
            continue
        expanded = expand_source_inline(src.inline)
        if src.negated:
            blocked_candidates.update(expanded)
        else:
            active_candidates.update(expanded)
    active_candidates.difference_update(blocked_candidates)

    used_vars: set[str] = set()
    used_keyframes: set[str] = set()
    property_refs: set[str] = set()
    unknown: set[str] = set()
    resolved_rules: list[ResolvedRule] = []
    apply_budget = _ApplyBudget()

    if emit_utilities:
        for raw_tok in sorted(active_candidates):
            if not raw_tok:
                continue
            unprefixed = _strip_prefix(raw_tok, theme.prefix)
            if unprefixed is None:
                unknown.add(raw_tok)
                continue
            parsed = parse_candidate(unprefixed)
            if parsed is None:
                unknown.add(raw_tok)
                continue
            if theme.prefix is not None:
                parsed = replace(parsed, raw=raw_tok)
            local_vars: set[str] = set()
            local_kfs: set[str] = set()
            local_props: set[str] = set()
            apply_budget.reset_expansion()
            decls_before = apply_budget.total_decls
            children_before = apply_budget.total_children
            base_rule = resolve_utility(
                parsed,
                theme,
                custom_utilities,
                used_vars=local_vars,
                used_keyframes=local_kfs,
                property_refs=local_props,
                variant_registry=variant_registry,
                _apply_budget=apply_budget,
            )
            if base_rule is None:
                unknown.add(raw_tok)
                continue
            delta_total_decls = apply_budget.total_decls - decls_before
            delta_total_children = apply_budget.total_children - children_before
            decl_rem = max(0, apply_budget.max_total_decls - apply_budget.total_decls)
            child_rem = max(0, apply_budget.max_total_children - apply_budget.total_children)
            decl_cap = decl_rem + delta_total_decls
            child_cap = child_rem + delta_total_children
            if not parsed.variants:
                applied: list[ResolvedRule] | None = [base_rule]
            else:
                parsed_variants: list[ParsedVariant] = []
                bad_variant = False
                for v_tok in parsed.variants:
                    pv = parse_variant_token(v_tok)
                    if pv is None:
                        bad_variant = True
                        break
                    parsed_variants.append(pv)
                if bad_variant:
                    unknown.add(raw_tok)
                    continue
                try:
                    bounded = _apply_variants_bounded(
                        base_rule,
                        parsed_variants,
                        variant_registry,
                        _max_decls=decl_cap,
                        _max_children=child_cap,
                    )
                except _VariantFanoutError:
                    unknown.add(raw_tok)
                    continue
                applied = bounded[0] if bounded is not None else None
            if applied is None:
                unknown.add(raw_tok)
                continue
            applied_decls = 0
            applied_children = 0
            tree_memo: dict[tuple[int, int | None, int | None], tuple[int, int]] = {}
            for rule in applied:
                r_decls, r_children = _count_rule_tree(
                    rule,
                    max_decls=decl_cap,
                    max_children=child_cap,
                    memo=tree_memo,
                )
                applied_decls += r_decls
                applied_children += r_children
                if applied_decls > decl_cap or applied_children > child_cap:
                    break
            if applied_decls > delta_total_decls:
                apply_budget.add_total_decls(applied_decls - delta_total_decls)
            if applied_children > delta_total_children:
                apply_budget.add_total_children(applied_children - delta_total_children)
            used_vars.update(local_vars)
            used_keyframes.update(local_kfs)
            property_refs.update(local_props)
            resolved_rules.extend(applied)

    raw_rules: list[ResolvedRule] = []
    custom_keyframes: list[KeyframesBlock] = []
    user_properties: set[str] = set()
    counter = [0]
    _walk_raw_nodes(
        stylesheet.nodes,
        theme,
        custom_utilities,
        variant_registry,
        layer=None,
        wrappers=(),
        out_raw=raw_rules,
        custom_keyframes=custom_keyframes,
        user_properties=user_properties,
        used_vars=used_vars,
        used_keyframes=used_keyframes,
        property_refs=property_refs,
        counter=counter,
        apply_budget=apply_budget,
    )

    # Filter property_refs to registered built-ins not overridden by user `@property`.
    effective_prop_refs = frozenset(
        name
        for name in property_refs
        if name in PROPERTY_DEFINITIONS and name not in user_properties
    )

    # Determine layer order honoring LayerOrderDirective if supplied.
    if stylesheet.layer_orders:
        ordered: list[str] = []
        for order_dir in stylesheet.layer_orders:
            for lname in order_dir.layers:
                if lname not in ordered:
                    ordered.append(lname)
        if effective_prop_refs and "properties" not in ordered:
            ordered.insert(0, "properties")
        layer_order = tuple(ordered)
    else:
        layer_order = CANONICAL_LAYERS

    resolved_rules.sort(key=lambda r: r.order_key)

    return ResolvedGraph(
        layer_order=layer_order,
        preflight_enabled=preflight_enabled,
        emit_utilities=emit_utilities,
        theme=theme,
        rules=tuple(resolved_rules),
        raw_rules=tuple(raw_rules),
        used_vars=frozenset(used_vars),
        used_keyframes=frozenset(used_keyframes),
        property_refs=effective_prop_refs,
        custom_keyframes=tuple(custom_keyframes),
        css_imports=tuple(css_imports),
        diagnostics=tuple(diagnostics),
        unknown_candidates=tuple(sorted(unknown)),
        sources_directives=stylesheet.sources,
        framework_import_options=fw_opts,
    )


def validate_candidate(
    candidate: str,
    theme: Theme | None = None,
    custom_utilities: Mapping[str, Sequence[UtilityBlock] | UtilityBlock] | None = None,
    custom_variants: Mapping[str, CustomVariantDirective] | None = None,
) -> bool:
    """Return ``True`` if ``candidate`` resolves to a valid utility (and variants)."""
    if not candidate:
        return False
    active_theme = theme if theme is not None else Theme.defaults()
    unprefixed = _strip_prefix(candidate, active_theme.prefix)
    if unprefixed is None:
        return False
    parsed = parse_candidate(unprefixed)
    if parsed is None:
        return False
    registry = VariantRegistry(active_theme)
    if custom_variants:
        try:
            for directive in custom_variants.values():
                registry.register_custom_variant(directive)
        except CompileError:
            return False
    try:
        rule = resolve_utility(
            parsed,
            active_theme,
            custom_utilities,
            variant_registry=registry,
        )
        if rule is None:
            return False
        applied = apply_variants(rule, parsed.variants, registry, theme=active_theme)
    except CompileError:
        return False
    return applied is not None and len(applied) > 0


__all__ = [
    "CANONICAL_LAYERS",
    "OrderKey",
    "ResolvedGraph",
    "ResolvedRule",
    "apply_variants",
    "escape_class_selector",
    "resolve_candidates",
    "resolve_utility",
    "validate_candidate",
]
