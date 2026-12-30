"""Candidate parser and Tailwind CSS v4.3.5 static/functional utility registry."""

from __future__ import annotations

from pywind.errors import CompileError
from pywind.theme import Theme, extract_css_var_refs
from pywind.utilities.functional import (
    FUNCTIONAL_ROOTS,
    NEGATABLE_ROOTS,
    resolve_functional_utility,
)
from pywind.utilities.helpers import SubRule, UtilityResult
from pywind.utilities.parser import (
    MAX_BRACKET_DEPTH,
    MAX_CANDIDATE_LENGTH,
    MAX_VARIANTS,
    Candidate,
    ParsedCandidate,
    decode_arbitrary_value,
    is_safe_arbitrary_value,
    parse_candidate,
)
from pywind.utilities.static import STATIC_UTILITIES, resolve_static_utility


def resolve_builtin_utility(candidate: ParsedCandidate, theme: Theme) -> UtilityResult | None:
    """Resolve an arbitrary property, static utility, or functional utility."""
    if candidate.is_arbitrary_property:
        if candidate.arbitrary_property is None or candidate.modifier is not None:
            return None
        prop, val = candidate.arbitrary_property
        if not prop or not val or not is_safe_arbitrary_value(val):
            return None
        try:
            refs = frozenset(extract_css_var_refs(val))
        except CompileError:
            return None
        return UtilityResult(declarations=((prop, val),), used_vars=refs)
    static_result = resolve_static_utility(candidate, theme)
    if static_result is not None:
        return static_result
    return resolve_functional_utility(candidate, theme)


__all__ = [
    "FUNCTIONAL_ROOTS",
    "MAX_BRACKET_DEPTH",
    "MAX_CANDIDATE_LENGTH",
    "MAX_VARIANTS",
    "NEGATABLE_ROOTS",
    "STATIC_UTILITIES",
    "Candidate",
    "ParsedCandidate",
    "SubRule",
    "UtilityResult",
    "decode_arbitrary_value",
    "is_safe_arbitrary_value",
    "parse_candidate",
    "resolve_builtin_utility",
    "resolve_functional_utility",
    "resolve_static_utility",
]
