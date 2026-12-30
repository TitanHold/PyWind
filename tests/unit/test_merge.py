"""Unit tests for pywind.merge (tailwind-merge@3.7.3 parity)."""

from __future__ import annotations

import concurrent.futures
import inspect
import time
from dataclasses import FrozenInstanceError
from typing import Any

import pytest

import pywind.merge as merge_mod
from pywind.merge import (
    ClassConflict,
    ClassInfo,
    classify_class,
    create_tw_merge,
    find_conflicts,
    tw,
    tw_merge,
)

# ---------------------------------------------------------------------------
# 1. Public API, dataclasses & tw() helper
# ---------------------------------------------------------------------------


class TestPublicAPIAndTwHelper:
    def test_all_exports_sorted_and_present(self) -> None:
        expected = [
            "ClassConflict",
            "ClassInfo",
            "classify_class",
            "create_tw_merge",
            "find_conflicts",
            "tw",
            "tw_merge",
        ]
        assert merge_mod.__all__ == expected
        assert merge_mod.__all__ == sorted(merge_mod.__all__)
        for name in expected:
            assert hasattr(merge_mod, name)

    def test_tw_merge_signature_is_variadic_positional(self) -> None:
        sig = inspect.signature(tw_merge)
        params = list(sig.parameters.values())
        assert len(params) == 1
        assert params[0].kind is inspect.Parameter.VAR_POSITIONAL
        assert params[0].name == "class_lists"

    def test_dataclasses_frozen_and_slotted(self) -> None:
        info = classify_class("hover:p-4!")
        assert isinstance(info, ClassInfo)
        assert hasattr(ClassInfo, "__slots__")
        assert not hasattr(info, "__dict__")
        with pytest.raises(FrozenInstanceError):
            info.base = "p-8"  # type: ignore[misc]

        conflicts = find_conflicts("p-2 p-4")
        assert len(conflicts) == 1
        conflict = conflicts[0]
        assert isinstance(conflict, ClassConflict)
        assert hasattr(ClassConflict, "__slots__")
        assert not hasattr(conflict, "__dict__")
        with pytest.raises(FrozenInstanceError):
            conflict.overriding = "p-8"  # type: ignore[misc]

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ((), ""),
            ((None,), ""),
            (("", "   ", None, "\t\n\r\f\v"), ""),
            (("\ufeff",), ""),
            (("p-2", "p-4"), "p-2 p-4"),
            (("p-2", "p-2"), "p-2 p-2"),
            (("  p-2  ", None, "flex\titems-center"), "p-2 flex items-center"),
            (("\ufeffp-2\u00a0p-4", "bg-white"), "p-2 p-4 bg-white"),
        ],
    )
    def test_tw_helper_joins_without_merging(
        self,
        args: tuple[str | None, ...],
        expected: str,
    ) -> None:
        result = tw(*args)
        assert type(result) is str
        assert result == expected

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ((), ""),
            ((None,), ""),
            ((None, "", "   "), ""),
            (("\t\n\r\f\v",), ""),
            (("\ufeff   \u00a0",), ""),
            (("p-4",), "p-4"),
            (("  p-4  ",), "p-4"),
            (("p-2", None, "p-4"), "p-4"),
            (("p-2", "p-4"), "p-4"),
            (("   ", "p-2", "   "), "p-2"),
            (("", None, "   "), ""),
            ((None, ""), ""),
        ],
    )
    def test_tw_merge_empty_and_simple_inputs(
        self,
        args: tuple[str | None, ...],
        expected: str,
    ) -> None:
        result = tw_merge(*args)
        assert type(result) is str
        assert result == expected

    def test_tw_merge_does_not_mutate_input_list(self) -> None:
        items: list[str | None] = ["px-2", None, "p-4", "flex"]
        snapshot = list(items)
        result = tw_merge(*items)
        assert type(result) is str
        assert result == "p-4 flex"
        assert items == snapshot

    def test_index_html_verbatim_snippets(self) -> None:
        base_badge = "inline-flex rounded-full px-3 py-1 text-xs bg-teal-700 text-white"
        assert tw_merge(base_badge, "") == base_badge
        assert (
            tw_merge(base_badge, "bg-emerald-700 px-5")
            == "inline-flex rounded-full py-1 text-xs text-white bg-emerald-700 px-5"
        )
        assert tw_merge("p-2 p-4", "p-6") == "p-6"
        assert tw_merge("p-2 hover:p-4 p-6", "") == "hover:p-4 p-6"


# ---------------------------------------------------------------------------
# 2. Config integrity sanity checks
# ---------------------------------------------------------------------------


class TestConfigIntegrity:
    def test_counts_and_no_dangling_references(self) -> None:
        assert len(merge_mod._DEFAULT_THEME) == 19
        assert len(merge_mod._DEFAULT_CLASS_GROUPS) == 388
        assert len(merge_mod._DEFAULT_CONFLICTING_CLASS_GROUPS) == 72
        assert len(merge_mod._ORDER_SENSITIVE_MODIFIERS) == 12
        assert merge_mod._DEFAULT_CONFLICTING_CLASS_GROUP_MODIFIERS == {"font-size": ("leading",)}
        assert frozenset({"container-type"}) == merge_mod._DEFAULT_POSTFIX_LOOKUP_CLASS_GROUPS

        groups = merge_mod._DEFAULT_CLASS_GROUPS
        for source, targets in merge_mod._DEFAULT_CONFLICTING_CLASS_GROUPS.items():
            assert source in groups
            for target in targets:
                assert target in groups

        for source, targets in merge_mod._DEFAULT_CONFLICTING_CLASS_GROUP_MODIFIERS.items():
            assert source in groups
            for target in targets:
                assert target in groups

        theme_refs = 0

        def walk(items: tuple[Any, ...] | list[Any]) -> None:
            nonlocal theme_refs
            for item in items:
                if isinstance(item, merge_mod._ThemeRef):
                    theme_refs += 1
                    assert item.key in merge_mod._DEFAULT_THEME
                elif isinstance(item, dict):
                    for nested in item.values():
                        walk(nested)

        for pattern in groups.values():
            walk(pattern)
        assert theme_refs == 175


# ---------------------------------------------------------------------------
# 3. All 45 verified tailwind-merge@3.7.3 vectors (tw_merge_spec.md §6)
# ---------------------------------------------------------------------------

_VERIFIED_SPEC_VECTORS: tuple[tuple[str, str], ...] = (
    ("p-4 px-2", "p-4 px-2"),
    ("px-2 p-4", "p-4"),
    ("px-2 pl-4", "px-2 pl-4"),
    ("pl-4 px-2", "px-2"),
    ("p-4 p-8", "p-8"),
    ("text-lg text-red-500", "text-lg text-red-500"),
    ("text-lg/6 leading-8", "text-lg/6 leading-8"),
    ("leading-8 text-lg/6", "text-lg/6"),
    ("leading-8 text-lg", "text-lg"),
    ("text-lg leading-8", "text-lg leading-8"),
    ("text-[14px] text-[#fff]", "text-[14px] text-[#fff]"),
    (
        "text-[length:var(--a)] text-[color:var(--b)]",
        "text-[length:var(--a)] text-[color:var(--b)]",
    ),
    ("text-(--a) text-(length:--b)", "text-(--a) text-(length:--b)"),
    ("bg-red-500/50 bg-blue-600", "bg-blue-600"),
    ("bg-red-500 bg-cover", "bg-red-500 bg-cover"),
    ("font-bold font-sans", "font-bold font-sans"),
    ("font-[700] font-[Inter]", "font-[Inter]"),
    ("font-[family-name:Inter] font-bold", "font-[family-name:Inter] font-bold"),
    ("font-[family-name:Inter] font-sans", "font-sans"),
    ("p-4! p-8", "p-4! p-8"),
    ("p-4! p-8!", "p-8!"),
    ("!p-4 p-8", "!p-4 p-8"),
    ("!p-4 p-8!", "p-8!"),
    ("hover:p-4 focus:p-8 hover:p-6", "focus:p-8 hover:p-6"),
    ("hover:focus:p-4 focus:hover:p-8", "focus:hover:p-8"),
    ("before:hover:p-4 hover:before:p-8", "before:hover:p-4 hover:before:p-8"),
    ("*:hover:p-4 hover:*:p-8", "*:hover:p-4 hover:*:p-8"),
    ("w-full size-10", "size-10"),
    ("size-10 w-full", "size-10 w-full"),
    ("shadow-sm shadow-red-500", "shadow-sm shadow-red-500"),
    ("shadow-lg/50 shadow-red-500/25", "shadow-lg/50 shadow-red-500/25"),
    ("shadow-lg shadow-none", "shadow-none"),
    ("ring ring-3 ring-blue-500", "ring-3 ring-blue-500"),
    ("outline outline-hidden outline-none", "outline outline-none"),
    ("rounded rounded-t-lg", "rounded rounded-t-lg"),
    ("rounded-t-lg rounded", "rounded"),
    ("border border-2 border-red-500 border-x-4", "border-2 border-red-500 border-x-4"),
    ("bg-linear-to-r bg-radial", "bg-radial"),
    ("flex grid block inline-flex hidden", "hidden"),
    ("truncate overflow-visible", "truncate overflow-visible"),
    ("sr-only not-sr-only", "not-sr-only"),
    ("@container @container/card", "@container/card"),
    ("px-2 m-4 px-4 custom-cls", "m-4 px-4 custom-cls"),
    ("text-shadow-sm text-shadow-red-500", "text-shadow-sm text-shadow-red-500"),
    ("inset-shadow-xs inset-shadow-blue-500", "inset-shadow-xs inset-shadow-blue-500"),
)


class TestVerifiedSpecVectors:
    @pytest.mark.parametrize(("raw", "expected"), _VERIFIED_SPEC_VECTORS)
    def test_verified_vector(self, raw: str, expected: str) -> None:
        assert tw_merge(raw) == expected


# ---------------------------------------------------------------------------
# 4. All 72 conflictingClassGroups & conflictingClassGroupModifiers
# ---------------------------------------------------------------------------

_CONFLICT_GROUP_SAMPLES: dict[str, str] = {
    "container-named": "@container/card",
    "container-type": "@container",
    "overflow": "overflow-hidden",
    "overflow-x": "overflow-x-auto",
    "overflow-y": "overflow-y-scroll",
    "overscroll": "overscroll-contain",
    "overscroll-x": "overscroll-x-none",
    "overscroll-y": "overscroll-y-auto",
    "inset": "inset-0",
    "inset-x": "inset-x-2",
    "inset-y": "inset-y-2",
    "inset-bs": "inset-bs-2",
    "inset-be": "inset-be-2",
    "start": "start-2",
    "end": "end-2",
    "top": "top-2",
    "right": "right-2",
    "bottom": "bottom-2",
    "left": "left-2",
    "flex": "flex-1",
    "basis": "basis-1/2",
    "grow": "grow",
    "shrink": "shrink-0",
    "gap": "gap-4",
    "gap-x": "gap-x-2",
    "gap-y": "gap-y-2",
    "place-content": "place-content-center",
    "align-content": "content-start",
    "justify-content": "justify-end",
    "place-items": "place-items-center",
    "align-items": "items-start",
    "justify-items": "justify-items-end",
    "place-self": "place-self-center",
    "align-self": "self-start",
    "justify-self": "justify-self-end",
    "p": "p-4",
    "px": "px-2",
    "py": "py-2",
    "ps": "ps-2",
    "pe": "pe-2",
    "pbs": "pbs-2",
    "pbe": "pbe-2",
    "pt": "pt-2",
    "pr": "pr-2",
    "pb": "pb-2",
    "pl": "pl-2",
    "m": "m-4",
    "mx": "mx-2",
    "my": "my-2",
    "ms": "ms-2",
    "me": "me-2",
    "mbs": "mbs-2",
    "mbe": "mbe-2",
    "mt": "mt-2",
    "mr": "mr-2",
    "mb": "mb-2",
    "ml": "ml-2",
    "size": "size-10",
    "w": "w-full",
    "h": "h-full",
    "font-size": "text-lg",
    "leading": "leading-8",
    "fvn-normal": "normal-nums",
    "fvn-ordinal": "ordinal",
    "fvn-slashed-zero": "slashed-zero",
    "fvn-figure": "lining-nums",
    "fvn-spacing": "tabular-nums",
    "fvn-fraction": "diagonal-fractions",
    "line-clamp": "line-clamp-3",
    "display": "flex",
    "truncate": "truncate",
    "text-overflow": "text-ellipsis",
    "whitespace": "whitespace-nowrap",
    "sr": "sr-only",
    "not-sr": "not-sr-only",
    "position": "absolute",
    "rounded": "rounded-lg",
    "rounded-s": "rounded-s-md",
    "rounded-e": "rounded-e-md",
    "rounded-t": "rounded-t-md",
    "rounded-r": "rounded-r-md",
    "rounded-b": "rounded-b-md",
    "rounded-l": "rounded-l-md",
    "rounded-ss": "rounded-ss-sm",
    "rounded-se": "rounded-se-sm",
    "rounded-ee": "rounded-ee-sm",
    "rounded-es": "rounded-es-sm",
    "rounded-tl": "rounded-tl-sm",
    "rounded-tr": "rounded-tr-sm",
    "rounded-br": "rounded-br-sm",
    "rounded-bl": "rounded-bl-sm",
    "border-spacing": "border-spacing-4",
    "border-spacing-x": "border-spacing-x-2",
    "border-spacing-y": "border-spacing-y-2",
    "border-w": "border-2",
    "border-w-x": "border-x-2",
    "border-w-y": "border-y-2",
    "border-w-s": "border-s-2",
    "border-w-e": "border-e-2",
    "border-w-bs": "border-bs-2",
    "border-w-be": "border-be-2",
    "border-w-t": "border-t-2",
    "border-w-r": "border-r-2",
    "border-w-b": "border-b-2",
    "border-w-l": "border-l-2",
    "border-color": "border-red-500",
    "border-color-x": "border-x-blue-500",
    "border-color-y": "border-y-blue-500",
    "border-color-s": "border-s-green-500",
    "border-color-e": "border-e-green-500",
    "border-color-bs": "border-bs-green-500",
    "border-color-be": "border-be-green-500",
    "border-color-t": "border-t-green-500",
    "border-color-r": "border-r-green-500",
    "border-color-b": "border-b-green-500",
    "border-color-l": "border-l-green-500",
    "mask-image-x-from-pos": "mask-x-from-10%",
    "mask-image-r-from-pos": "mask-r-from-20%",
    "mask-image-l-from-pos": "mask-l-from-20%",
    "mask-image-x-to-pos": "mask-x-to-80%",
    "mask-image-r-to-pos": "mask-r-to-90%",
    "mask-image-l-to-pos": "mask-l-to-90%",
    "mask-image-x-from-color": "mask-x-from-red-500",
    "mask-image-r-from-color": "mask-r-from-blue-500",
    "mask-image-l-from-color": "mask-l-from-blue-500",
    "mask-image-x-to-color": "mask-x-to-red-500",
    "mask-image-r-to-color": "mask-r-to-blue-500",
    "mask-image-l-to-color": "mask-l-to-blue-500",
    "mask-image-y-from-pos": "mask-y-from-10%",
    "mask-image-t-from-pos": "mask-t-from-20%",
    "mask-image-b-from-pos": "mask-b-from-20%",
    "mask-image-y-to-pos": "mask-y-to-80%",
    "mask-image-t-to-pos": "mask-t-to-90%",
    "mask-image-b-to-pos": "mask-b-to-90%",
    "mask-image-y-from-color": "mask-y-from-red-500",
    "mask-image-t-from-color": "mask-t-from-blue-500",
    "mask-image-b-from-color": "mask-b-from-blue-500",
    "mask-image-y-to-color": "mask-y-to-red-500",
    "mask-image-t-to-color": "mask-t-to-blue-500",
    "mask-image-b-to-color": "mask-b-to-blue-500",
    "translate": "translate-4",
    "translate-x": "translate-x-2",
    "translate-y": "translate-y-2",
    "translate-z": "translate-z-2",
    "translate-none": "translate-none",
    "translate-3d": "translate-3d",
    "scroll-m": "scroll-m-4",
    "scroll-mx": "scroll-mx-2",
    "scroll-my": "scroll-my-2",
    "scroll-ms": "scroll-ms-2",
    "scroll-me": "scroll-me-2",
    "scroll-mbs": "scroll-mbs-2",
    "scroll-mbe": "scroll-mbe-2",
    "scroll-mt": "scroll-mt-2",
    "scroll-mr": "scroll-mr-2",
    "scroll-mb": "scroll-mb-2",
    "scroll-ml": "scroll-ml-2",
    "scroll-p": "scroll-p-4",
    "scroll-px": "scroll-px-2",
    "scroll-py": "scroll-py-2",
    "scroll-ps": "scroll-ps-2",
    "scroll-pe": "scroll-pe-2",
    "scroll-pbs": "scroll-pbs-2",
    "scroll-pbe": "scroll-pbe-2",
    "scroll-pt": "scroll-pt-2",
    "scroll-pr": "scroll-pr-2",
    "scroll-pb": "scroll-pb-2",
    "scroll-pl": "scroll-pl-2",
    "contain": "contain-strict",
    "contain-size": "contain-size",
    "contain-layout": "contain-layout",
    "contain-paint": "contain-paint",
    "contain-style": "contain-style",
    "touch": "touch-none",
    "touch-x": "touch-pan-x",
    "touch-y": "touch-pan-y",
    "touch-pz": "touch-pinch-zoom",
}


class TestAllConflictingClassGroups:
    def test_all_72_groups_forward_and_reverse(self) -> None:
        table = merge_mod._DEFAULT_CONFLICTING_CLASS_GROUPS
        assert len(table) == 72

        for winner_group, overridden_groups in table.items():
            winner_cls = _CONFLICT_GROUP_SAMPLES[winner_group]
            assert classify_class(winner_cls).class_group_id == winner_group

            for overridden_group in overridden_groups:
                overridden_cls = _CONFLICT_GROUP_SAMPLES[overridden_group]
                assert classify_class(overridden_cls).class_group_id == overridden_group
                assert tw_merge(f"{overridden_cls} {winner_cls}") == winner_cls

                reverse_conflicts = (
                    overridden_group in table and winner_group in table[overridden_group]
                )
                expected_rev = (
                    overridden_cls if reverse_conflicts else f"{winner_cls} {overridden_cls}"
                )
                assert tw_merge(f"{winner_cls} {overridden_cls}") == expected_rev

    def test_conflicting_class_group_modifiers(self) -> None:
        assert tw_merge("leading-8 text-lg/6") == "text-lg/6"
        assert tw_merge("text-lg/6 leading-8") == "text-lg/6 leading-8"
        assert tw_merge("leading-8 text-red-500/50") == "leading-8 text-red-500/50"
        assert tw_merge("text-red-500/50 leading-8") == "text-red-500/50 leading-8"
        assert tw_merge("!leading-8 !text-lg/6") == "!text-lg/6"
        assert tw_merge("leading-8 text-[color:var(--a)]/6") == "leading-8 text-[color:var(--a)]/6"


# ---------------------------------------------------------------------------
# 5. Validators, arbitrary disambiguation & Python-vs-JS traps
# ---------------------------------------------------------------------------


class TestValidatorsAndArbitraryDisambiguation:
    def test_length_units_and_functions(self) -> None:
        for val in (
            "0",
            "12px",
            "1.5rem",
            "2em",
            "50%",
            "10svh",
            "10dvw",
            "10lvb",
            "12Q",
            "1.5rlh",
            "10cqw",
            "1cap",
            "2ch",
            "1ex",
            "10ic",
            "10ric",
            "10rcap",
            "10rch",
            "10rex",
            "0.5ric",
            ".5ic",
            "+2rcap",
            "-3rch",
            "1e2rex",
            "1E-1ric",
            "--spacing(4)",
            "--spacing(4)_foo",
            "--spacing(4)+foo",
            "--spacing(4)\nfoo",
            "--spacing(4)\rfoo",
            "--spacing(4)\u2028foo",
            "--spacing(4)\u2029foo",
            "--spacing(4)\x85foo",
            "calc(100%-2rem)",
            "min(10px,20px)",
            "max(10px,20px)",
            "clamp(1rem,2vw,3rem)",
            "calc(a)",
            "a\ncalc(1\x85)",
        ):
            assert merge_mod._is_length_only(val), f"expected length: {val!r}"
            assert merge_mod._matches_length(val), f"expected match: {val!r}"

        for val in (
            "0\n",
            "0\u2028",
            "10ric\n",
            "foo 10ric",
            "10ricpx",
            "10RIC",
            "1.ric",
            "calc()",
            "calc(1\u2028)",
            "--spacing()",
            "--spacing()\nfoo)",
            "--spacing(4\n)",
            "--spacing(4\r)",
            "--spacing(4\u2028)",
            "--spacing(4\u2029)",
            "red",
            "",
        ):
            assert not merge_mod._is_length_only(val), f"expected non-length: {val!r}"
            assert not merge_mod._matches_length(val), f"expected non-match: {val!r}"

    def test_font_relative_length_units_merge_and_classify(self) -> None:
        assert tw_merge("text-[10ric] text-red-500") == "text-[10ric] text-red-500"
        assert tw_merge("text-[10ric] text-lg") == "text-lg"
        assert tw_merge("text-[0.5rch] text-red-500") == "text-[0.5rch] text-red-500"
        assert tw_merge("text-[.5rcap] text-lg") == "text-lg"
        assert tw_merge("text-[+1rex] text-red-500") == "text-[+1rex] text-red-500"
        assert tw_merge("text-[-1ic] text-lg") == "text-lg"
        assert tw_merge("text-[1e2ric] text-red-500") == "text-[1e2ric] text-red-500"
        assert tw_merge("text-[1E-1ric] text-lg") == "text-lg"
        assert tw_merge("text-[10RIC] text-red-500") == "text-red-500"
        assert tw_merge("border-[2ric] border-red-500") == "border-[2ric] border-red-500"
        assert tw_merge("border-[2ic] border-4") == "border-4"
        assert tw_merge("ring-[0.5rch] ring-red-500") == "ring-[0.5rch] ring-red-500"
        assert tw_merge("outline-[0.5rch] outline-2") == "outline-2"
        assert tw_merge("stroke-[0.5rch] stroke-red-500") == "stroke-[0.5rch] stroke-red-500"
        twm = create_tw_merge(prefix="tw")
        assert twm("tw:text-[10ric] tw:text-red-500") == "tw:text-[10ric] tw:text-red-500"
        assert merge_mod.classify_class("text-[10ric]").class_group_id == "font-size"
        assert merge_mod.find_conflicts("text-[10ric] text-red-500") == ()
        assert len(merge_mod.find_conflicts("text-[10ric] text-lg")) == 1

    def test_spacing_function_trailing_tokens_and_line_terminators(self) -> None:
        assert tw_merge("leading-8 text-[--spacing(4)_foo]") == "text-[--spacing(4)_foo]"
        assert (
            tw_merge("text-[--spacing(4)_foo] text-red-500")
            == "text-[--spacing(4)_foo] text-red-500"
        )
        assert (
            tw_merge("border-[--spacing(4)_foo] border-red-500")
            == "border-[--spacing(4)_foo] border-red-500"
        )
        assert (
            tw_merge("stroke-[--spacing(4)_foo] stroke-red-500")
            == "stroke-[--spacing(4)_foo] stroke-red-500"
        )
        assert tw_merge("text-lg text-[--spacing(4)_*_2]") == "text-[--spacing(4)_*_2]"
        assert (
            tw_merge("text-red-500 text-[--spacing(4)_*_2]")
            == "text-red-500 text-[--spacing(4)_*_2]"
        )
        assert tw_merge("border-2 border-[--spacing(1)_*_2]") == "border-[--spacing(1)_*_2]"
        assert (
            tw_merge("border-red-500 border-[--spacing(1)_*_2]")
            == "border-red-500 border-[--spacing(1)_*_2]"
        )
        assert tw_merge("text-lg text-[--spacing(4)_auto]") == "text-[--spacing(4)_auto]"
        assert (
            tw_merge("text-red-500 text-[--spacing(4)_auto]")
            == "text-red-500 text-[--spacing(4)_auto]"
        )
        assert tw_merge("leading-8 text-[--spacing(4)+foo]") == "text-[--spacing(4)+foo]"
        assert (
            tw_merge("decoration-2 decoration-[--spacing(1)_*_2]")
            == "decoration-[--spacing(1)_*_2]"
        )
        assert (
            tw_merge("decoration-red-500 decoration-[--spacing(1)_*_2]")
            == "decoration-red-500 decoration-[--spacing(1)_*_2]"
        )
        assert tw_merge("from-10% from-[--spacing(4)_*_2]") == "from-[--spacing(4)_*_2]"
        assert (
            tw_merge("from-red-500 from-[--spacing(4)_*_2]")
            == "from-red-500 from-[--spacing(4)_*_2]"
        )
        assert tw_merge("leading-8 text-[--spacing()]") == "leading-8 text-[--spacing()]"
        assert classify_class("text-[--spacing(4)_foo]").class_group_id == "font-size"
        assert classify_class("border-[--spacing(4)_foo]").class_group_id == "border-w"
        assert classify_class("stroke-[--spacing(4)_foo]").class_group_id == "stroke-w"
        assert classify_class("text-[--spacing()]").class_group_id == "text-color"
        assert classify_class("text-[calc(1\n)]").class_group_id == "text-color"
        assert classify_class("text-[calc(1\u2028)]").class_group_id == "text-color"
        assert classify_class("text-[calc(1\u2029)]").class_group_id == "text-color"
        assert classify_class("[a\u2028b:1]").class_group_id is None
        assert classify_class("[a\u2029b:1]").class_group_id is None

    def test_color_functions_excluded_from_length_only(self) -> None:
        for color in (
            "rgb(1,2,3)",
            "rgba(1,2,3,0.5)",
            "hsl(120,100%,50%)",
            "oklch(70%_0.15_180)",
            "color-mix(in_oklab,red_50%,blue)",
            "light-dark(black,white)",
            "--alpha(red/50%)",
        ):
            assert merge_mod._is_color_function(color)
            assert not merge_mod._is_length_only(color)

        assert (
            tw_merge("text-[hsl(120,100%,50%)] text-[18px]")
            == "text-[hsl(120,100%,50%)] text-[18px]"
        )
        assert (
            tw_merge("text-[oklch(70%_0.15_180)] text-[18px]")
            == "text-[oklch(70%_0.15_180)] text-[18px]"
        )
        assert (
            tw_merge("text-[color-mix(in_oklab,red_50%,blue)] text-[18px]")
            == "text-[color-mix(in_oklab,red_50%,blue)] text-[18px]"
        )
        assert (
            tw_merge("leading-8 text-[hsl(120,100%,50%)]") == "leading-8 text-[hsl(120,100%,50%)]"
        )
        assert tw_merge("leading-8 text-[14px]") == "text-[14px]"

    def test_python_vs_js_regex_and_numeric_traps(self) -> None:
        assert not merge_mod._is_arbitrary_value("[a]\n")
        assert not merge_mod._is_arbitrary_value("[a\nb]")
        assert not merge_mod._is_arbitrary_value("[]")
        assert not merge_mod._is_arbitrary_variable("(a)\n")
        assert not merge_mod._is_arbitrary_variable("()")
        assert not merge_mod._is_fraction("1/2\n")
        assert not merge_mod._is_fraction("\u0661/\u0662")
        assert merge_mod._is_fraction("1.5/2.5")
        assert not merge_mod._is_tshirt_size("2xl\n")
        assert not merge_mod._is_tshirt_size("\uff12xl")
        assert not merge_mod._is_tshirt_size("2XL")
        assert merge_mod._is_tshirt_size("2xl")
        assert not merge_mod._is_color_function("rgb(1,2,3)\n")
        assert not merge_mod._is_image("url(x)\n")
        assert not merge_mod._is_image("URL(x)")
        assert merge_mod._is_image("repeating-linear-gradient(red,blue)")

        for bad_num in ("", "inf", "-inf", "nan", "NaN", "1_000", "1e5", " 4 ", "4\n", "\u0660"):
            assert not merge_mod._is_number(bad_num)
        for bad_int in ("", "4.0", "4.5", "1e5", "1_000", "\u00b2", "\u0660", "4\n"):
            assert not merge_mod._is_integer(bad_int)

        assert tw_merge("p-\u0660 p-4") == "p-\u0660 p-4"
        assert tw_merge("z-\u00b2 z-10") == "z-\u00b2 z-10"
        assert tw_merge("p-inf p-4") == "p-inf p-4"
        assert tw_merge("p-nan p-4") == "p-nan p-4"
        assert tw_merge("p-1_000 p-4") == "p-1_000 p-4"
        assert tw_merge("z-1e5 z-10") == "z-1e5 z-10"
        big_z = "z-" + ("1" * 5000)
        assert tw_merge(f"{big_z} z-10") == "z-10"

    def test_bracket_label_backtracking_edge_cases(self) -> None:
        assert merge_mod._parse_bracketed("[color:]", "[", "]") == (None, "color:")
        assert merge_mod._parse_bracketed("[:red]", "[", "]") == (None, ":red")
        assert merge_mod._parse_bracketed("[a:b:c]", "[", "]") == ("a", "b:c")
        assert merge_mod._parse_bracketed("[bad label:x]", "[", "]") == (None, "bad label:x")
        assert merge_mod._parse_bracketed("[length:var(--a)]", "[", "]") == ("length", "var(--a)")
        assert not merge_mod._is_arbitrary_length("plain")
        assert not merge_mod._is_arbitrary_variable_length("plain")
        assert not merge_mod._is_arbitrary_mask_position("plain")
        assert not merge_mod._is_arbitrary_variable_mask_position("plain")

    def test_shadow_weight_font_and_stroke_arbitrary_rules(self) -> None:
        assert tw_merge("font-[700] font-[Inter]") == "font-[Inter]"
        assert tw_merge("font-[Inter] font-bold") == "font-bold"
        assert tw_merge("font-[Inter] font-sans") == "font-[Inter] font-sans"
        assert (
            tw_merge("font-[family-name:Inter] font-bold") == "font-[family-name:Inter] font-bold"
        )
        assert tw_merge("font-[family-name:Inter] font-sans") == "font-sans"
        assert tw_merge("font-[weight:700] font-bold") == "font-bold"
        assert tw_merge("font-[weight:700] font-sans") == "font-[weight:700] font-sans"

        assert tw_merge("font-(--w) font-bold") == "font-bold"
        assert tw_merge("font-(family-name:--f) font-bold") == "font-(family-name:--f) font-bold"
        assert tw_merge("font-(family-name:--f) font-sans") == "font-sans"
        assert tw_merge("shadow-(--s) shadow-lg") == "shadow-lg"
        assert tw_merge("shadow-(color:--c) shadow-lg") == "shadow-(color:--c) shadow-lg"
        assert (
            tw_merge("shadow-(shadow:--s) shadow-red-500") == "shadow-(shadow:--s) shadow-red-500"
        )
        assert (
            tw_merge("shadow-[0_4px_6px_black] shadow-red-500")
            == "shadow-[0_4px_6px_black] shadow-red-500"
        )
        assert tw_merge("shadow-[inset_.5rem_-2px_0_#000] shadow-lg") == "shadow-lg"
        assert tw_merge("shadow-[#000] shadow-lg") == "shadow-[#000] shadow-lg"

        assert (
            tw_merge("bg-[url(https://x.com/a/b)] bg-red-500")
            == "bg-[url(https://x.com/a/b)] bg-red-500"
        )
        assert (
            tw_merge("bg-[length:200px_100px] bg-red-500") == "bg-[length:200px_100px] bg-red-500"
        )
        assert tw_merge("bg-[position:left_top] bg-red-500") == "bg-[position:left_top] bg-red-500"
        assert tw_merge("bg-(--brand) bg-(--accent)") == "bg-(--accent)"
        assert tw_merge("bg-(--brand) bg-red-500") == "bg-red-500"
        assert tw_merge("stroke-[2] stroke-red-500") == "stroke-[2] stroke-red-500"
        assert tw_merge("stroke-[2px] stroke-red-500") == "stroke-[2px] stroke-red-500"
        assert tw_merge("from-10% from-red-500") == "from-10% from-red-500"
        assert tw_merge("mask-t-from-[#fff] mask-t-from-red-500") == "mask-t-from-red-500"
        assert (
            tw_merge("mask-t-from-[position:50%] mask-t-from-red-500")
            == "mask-t-from-[position:50%] mask-t-from-red-500"
        )
        assert tw_merge("mask-t-from-(color:--c) mask-t-from-red-500") == "mask-t-from-red-500"
        assert (
            tw_merge("mask-t-from-(percentage:--p) mask-t-from-red-500")
            == "mask-t-from-(percentage:--p) mask-t-from-red-500"
        )
        assert (
            tw_merge("decoration-2 decoration-solid decoration-red-500")
            == "decoration-2 decoration-solid decoration-red-500"
        )


# ---------------------------------------------------------------------------
# 6. Modifiers, important (!), whitespace & delimiters
# ---------------------------------------------------------------------------


class TestModifiersAndImportant:
    @pytest.mark.parametrize(
        "modifier",
        sorted(merge_mod._ORDER_SENSITIVE_MODIFIERS),
    )
    def test_all_12_order_sensitive_modifiers_act_as_barriers(self, modifier: str) -> None:
        a = f"{modifier}:hover:p-4"
        b = f"hover:{modifier}:p-8"
        assert tw_merge(f"{a} {b}") == f"{a} {b}"

        c = f"{modifier}:focus:hover:p-4"
        d = f"{modifier}:hover:focus:p-8"
        assert tw_merge(f"{c} {d}") == d

    def test_arbitrary_modifier_barrier_and_commutation(self) -> None:
        assert tw_merge("[&_p]:hover:p-4 hover:[&_p]:p-8") == "[&_p]:hover:p-4 hover:[&_p]:p-8"
        assert tw_merge("[&_p]:focus:hover:p-4 [&_p]:hover:focus:p-8") == "[&_p]:hover:focus:p-8"
        assert tw_merge("data-[open]:hover:p-4 hover:data-[open]:p-8") == "hover:data-[open]:p-8"
        assert tw_merge("md:sm:before:p-4 sm:md:before:p-8") == "sm:md:before:p-8"
        assert tw_merge("before:after:p-4 after:before:p-8") == "before:after:p-4 after:before:p-8"
        assert (
            tw_merge("hover:before:focus:p-4 focus:before:hover:p-8")
            == "hover:before:focus:p-4 focus:before:hover:p-8"
        )

    def test_named_groups_peers_and_containers(self) -> None:
        assert tw_merge("group-hover/card:p-4 group-hover/card:p-8") == "group-hover/card:p-8"
        assert (
            tw_merge("group-hover/card:p-4 group-hover/nav:p-8")
            == "group-hover/card:p-4 group-hover/nav:p-8"
        )
        assert (
            tw_merge("group-hover/card:p-4 group-hover:p-8")
            == "group-hover/card:p-4 group-hover:p-8"
        )
        assert (
            tw_merge("peer-checked/draft:text-sky-500 peer-checked/draft:text-red-500")
            == "peer-checked/draft:text-red-500"
        )
        assert tw_merge("@container/card @container") == "@container/card @container"
        assert tw_merge("@container/a @container/b") == "@container/b"
        assert tw_merge("@container-size @container/card") == "@container/card"
        assert tw_merge("@container/card @container-normal/card") == "@container-normal/card"
        assert tw_merge("@container/card @container-size/card") == "@container-size/card"
        assert tw_merge("@container/card @container-normal/other") == "@container-normal/other"
        assert tw_merge("@container-size/card @container-normal/card") == "@container-normal/card"
        assert tw_merge("@container-size/card @container") == "@container-size/card @container"
        assert tw_merge("@container-normal/card @container") == "@container-normal/card @container"
        assert (
            tw_merge("@container-size/card @container-size")
            == "@container-size/card @container-size"
        )
        assert (
            tw_merge("@container-normal/card @container-normal")
            == "@container-normal/card @container-normal"
        )
        assert (
            tw_merge("@container-size/card @container-normal")
            == "@container-size/card @container-normal"
        )
        assert (
            tw_merge("hover:@container/card hover:@container-size/card")
            == "hover:@container-size/card"
        )
        assert tw_merge("-@container/card @container/card") == "@container/card"
        assert (
            create_tw_merge(prefix="tw")("tw:@container/card tw:@container-size/card")
            == "tw:@container-size/card"
        )
        assert (
            create_tw_merge(prefix="tw")("tw:@container/card tw:@container-normal/card")
            == "tw:@container-normal/card"
        )
        assert tw_merge("@sm/card:flex @sm/card:grid") == "@sm/card:grid"
        assert tw_merge("@sm/card:flex @sm/sidebar:grid") == "@sm/card:flex @sm/sidebar:grid"

        info_named = classify_class("@container/card")
        assert info_named.class_group_id == "container-named"
        assert not info_named.has_postfix_modifier

        info_size_named = classify_class("@container-size/card")
        assert info_size_named.class_group_id == "container-named"
        assert not info_size_named.has_postfix_modifier

        info_normal_named = classify_class("@container-normal/card")
        assert info_normal_named.class_group_id == "container-named"
        assert not info_normal_named.has_postfix_modifier

        info_empty_name = classify_class("@container/")
        assert info_empty_name.class_group_id == "container-type"
        assert info_empty_name.has_postfix_modifier

        info_empty_size = classify_class("@container-size/")
        assert info_empty_size.class_group_id == "container-type"
        assert info_empty_size.has_postfix_modifier

        info_empty_normal = classify_class("@container-normal/")
        assert info_empty_normal.class_group_id == "container-type"
        assert info_empty_normal.has_postfix_modifier

        info_neg_named = classify_class("-@container/card")
        assert info_neg_named.class_group_id == "container-named"
        assert not info_neg_named.has_postfix_modifier

        info_other_named = classify_class("@container-inline/card")
        assert info_other_named.class_group_id is None
        assert not info_other_named.has_postfix_modifier

        conflicts = find_conflicts("@container/card @container-size/card")
        assert len(conflicts) == 1
        assert conflicts[0].overridden == "@container/card"
        assert conflicts[0].overriding == "@container-size/card"
        assert conflicts[0].overridden_group == "container-named"
        assert conflicts[0].overriding_group == "container-named"

        pref_conflicts = find_conflicts("tw:@container/card tw:@container-size/card", prefix="tw")
        assert len(pref_conflicts) == 1
        assert pref_conflicts[0].overridden == "tw:@container/card"
        assert pref_conflicts[0].overriding == "tw:@container-size/card"

    def test_important_edge_cases(self) -> None:
        assert tw_merge("! p-4") == "! p-4"
        assert tw_merge("!! p-4") == "!! p-4"
        assert classify_class("!").base == ""
        assert classify_class("!").important is True
        assert classify_class("!").class_group_id is None
        assert classify_class("!!").base == "!"
        assert classify_class("!!").important is True
        assert classify_class("!!").class_group_id is None
        assert tw_merge("!!p-4 p-8") == "!!p-4 p-8"
        assert tw_merge("p-4!! p-8!") == "p-4!! p-8!"
        assert tw_merge("!p-4! p-8!") == "!p-4! p-8!"
        assert tw_merge("!hover:p-4 hover:p-8") == "!hover:p-4 hover:p-8"
        assert tw_merge("!hover:p-4 hover:!p-8") == "!hover:p-4 hover:!p-8"
        assert tw_merge("hover:p-4! hover:!p-8") == "hover:!p-8"
        assert tw_merge("hover:p-4! hover:p-8") == "hover:p-4! hover:p-8"
        assert tw_merge("!bg-red-500/50 bg-blue-600") == "!bg-red-500/50 bg-blue-600"
        assert tw_merge("!bg-red-500/50 !bg-blue-600") == "!bg-blue-600"
        assert tw_merge("bg-red-500/50! bg-blue-600!") == "bg-blue-600!"
        assert tw_merge("[color:red]! [color:blue]") == "[color:red]! [color:blue]"
        assert tw_merge("[color:red]! [color:blue]!") == "[color:blue]!"
        assert classify_class("!hover:p-4").important is False
        assert classify_class("!hover:p-4").modifiers == ("!hover",)
        assert classify_class("!bg-red-500/50").has_postfix_modifier is True
        assert classify_class("hover:!/foo").class_group_id is None

    def test_whitespace_unicode_and_malformed_delimiters(self) -> None:
        assert tw_merge("\u00a0p-2\u00a0p-4") == "p-4"
        assert tw_merge("\ufeffp-2 p-4") == "p-4"
        assert tw_merge("\x1cp-2 p-4") == "\x1cp-2 p-4"
        assert tw_merge("custom custom") == "custom custom"
        assert tw_merge("custom-caf\u00e9 \U0001f389 p-2 p-4") == "custom-caf\u00e9 \U0001f389 p-4"
        assert tw_merge("[] () : :: :p-4 p-4: / /p-4 p-4/") == "[] () : :: :p-4 p-4: / /p-4 p-4/"
        assert tw_merge("[p-4 p-8") == "[p-4 p-8"
        assert tw_merge("p-4] p-8") == "p-4] p-8"
        assert tw_merge("bg-[red]]:p-4 bg-[red]]:p-8") == "bg-[red]]:p-8"
        assert classify_class("bg-[red]]:p-4").modifiers == ("bg-[red]]",)
        assert tw_merge("((p-4 p-8") == "((p-4 p-8"
        assert tw_merge("p-4)) p-8") == "p-4)) p-8"
        assert tw_merge("bg-(red)):p-4 bg-(red)):p-8") == "bg-(red)):p-8"
        assert classify_class("bg-(red)):p-4").modifiers == ("bg-(red))",)
        assert tw_merge("content-['(']:p-4 content-['(']:p-8") == "content-['(']:p-8"
        assert tw_merge("bg-(foo[bar):p-4 bg-(foo[bar):p-8") == "bg-(foo[bar):p-8"
        assert tw_merge("bg-red-500/50/60 bg-blue-600") == "bg-blue-600"
        assert tw_merge("w-1/2/3 w-full") == "w-full"


# ---------------------------------------------------------------------------
# 7. Negative values & arbitrary properties
# ---------------------------------------------------------------------------


class TestNegativeValuesAndArbitraryProperties:
    def test_negative_utilities(self) -> None:
        assert tw_merge("-mt-4 mt-2") == "mt-2"
        assert tw_merge("mt-2 -mt-4") == "-mt-4"
        assert tw_merge("-mt-4 -m-2") == "-m-2"
        assert tw_merge("-m-2 -mt-4") == "-m-2 -mt-4"
        assert tw_merge("-translate-x-1/2 translate-x-4") == "translate-x-4"
        assert tw_merge("hover:-mt-4 hover:mt-8") == "hover:mt-8"
        assert tw_merge("-z-10 z-20") == "z-20"
        assert tw_merge("-rotate-45 rotate-90") == "rotate-90"
        assert tw_merge("-mt-[10px] mt-[20px]") == "mt-[20px]"
        assert tw_merge("- --foo bar") == "- --foo bar"
        assert classify_class("-").class_group_id is None
        assert classify_class("--foo").class_group_id is None
        assert classify_class("-[color:red]").class_group_id is None

    def test_arbitrary_properties(self) -> None:
        assert tw_merge("[color:red] [color:blue]") == "[color:blue]"
        assert tw_merge("[--a:1] [--a:2]") == "[--a:2]"
        assert tw_merge("[--a:1] [--b:2]") == "[--a:1] [--b:2]"
        assert tw_merge("[--a:1]/2 [--a:2]") == "[--a:2]"
        assert tw_merge("[background:url(a/b)] [background:url(c/d)]") == "[background:url(c/d)]"
        assert tw_merge("[display:grid] flex") == "[display:grid] flex"
        assert tw_merge("[Color:red] [color:blue]") == "[Color:red] [color:blue]"
        assert tw_merge("hover:[color:red] hover:[color:blue]") == "hover:[color:blue]"
        assert tw_merge("[:foo] [foo:] [nocolon] [a\nb:1]") == "[:foo] [foo:] [nocolon] [a b:1]"
        assert classify_class("[a]").class_group_id is None
        assert classify_class("[a\nb:1]").class_group_id is None
        assert classify_class("[color:red]/50").class_group_id == "arbitrary..color"
        assert classify_class("[color:red]/50").has_postfix_modifier is True


# ---------------------------------------------------------------------------
# 8. All 19 theme scales & deep multi-level trie paths
# ---------------------------------------------------------------------------


class TestThemeCoverageAndComplexTriePaths:
    @pytest.mark.parametrize(
        ("pair", "expected"),
        [
            ("animate-spin animate-bounce", "animate-bounce"),
            ("aspect-4/3 aspect-video", "aspect-video"),
            ("blur-sm blur-xl", "blur-xl"),
            ("max-w-screen-md max-w-lg", "max-w-lg"),
            ("text-red-500 text-teal-700", "text-teal-700"),
            ("w-sm w-lg", "w-lg"),
            ("drop-shadow-sm drop-shadow-lg", "drop-shadow-lg"),
            ("ease-in ease-out", "ease-out"),
            ("font-sans font-mono", "font-mono"),
            ("font-light font-extrabold", "font-extrabold"),
            ("inset-shadow-xs inset-shadow-md", "inset-shadow-md"),
            ("leading-tight leading-loose", "leading-loose"),
            ("perspective-near perspective-distant", "perspective-distant"),
            ("rounded-sm rounded-3xl", "rounded-3xl"),
            ("shadow-xs shadow-2xl", "shadow-2xl"),
            ("p-px p-4", "p-4"),
            ("text-xs text-2xl", "text-2xl"),
            ("text-shadow-xs text-shadow-lg", "text-shadow-lg"),
            ("tracking-tight tracking-widest", "tracking-widest"),
        ],
    )
    def test_all_19_theme_scales(self, pair: str, expected: str) -> None:
        assert tw_merge(pair) == expected

    def test_deep_multi_level_trie_paths(self) -> None:
        assert tw_merge("bg-linear-to-r bg-linear-45 bg-radial bg-conic-90") == "bg-conic-90"
        assert tw_merge("bg-repeat bg-repeat-x bg-no-repeat") == "bg-no-repeat"
        assert tw_merge("bg-repeat-foo bg-red-500") == "bg-red-500"
        assert tw_merge("bg-size-[auto_100px] bg-cover") == "bg-cover"
        assert tw_merge("bg-position-[center_top] bg-center") == "bg-center"
        assert tw_merge("bg-top-left bg-bottom-right") == "bg-bottom-right"
        assert tw_merge("bg- bg-red-500") == "bg- bg-red-500"
        assert tw_merge("items-baseline items-baseline-last") == "items-baseline-last"
        assert tw_merge("col-span-2 col-span-full col-auto") == "col-auto"
        assert (
            tw_merge("mask-radial-closest-side mask-radial-farthest-corner")
            == "mask-radial-farthest-corner"
        )
        assert tw_merge("mask-no-clip mask-clip-border") == "mask-clip-border"
        assert tw_merge("divide-x divide-x-2 divide-red-500") == "divide-x-2 divide-red-500"
        assert tw_merge("divide-x-reverse divide-x-2") == "divide-x-reverse divide-x-2"
        assert tw_merge("stroke-2 stroke-red-500") == "stroke-2 stroke-red-500"
        assert tw_merge("grow- grow") == "grow- grow"
        assert (
            tw_merge("outline-2 outline-dashed outline-red-500")
            == "outline-2 outline-dashed outline-red-500"
        )
        assert tw_merge("ring-2 ring-inset ring-red-500") == "ring-2 ring-inset ring-red-500"


# ---------------------------------------------------------------------------
# 9. classify_class & find_conflicts
# ---------------------------------------------------------------------------


class TestClassifyAndFindConflicts:
    def test_classify_class_fields(self) -> None:
        info = classify_class("md:hover:bg-teal-700/80!")
        assert info == ClassInfo(
            raw="md:hover:bg-teal-700/80!",
            base="bg-teal-700/80",
            modifiers=("md", "hover"),
            modifier_id="hover:md!",
            important=True,
            class_group_id="bg-color",
            has_postfix_modifier=True,
        )
        assert classify_class("").class_group_id is None
        assert classify_class("custom-cls").class_group_id is None

    def test_find_conflicts_behavior(self) -> None:
        assert find_conflicts(()) == ()
        assert find_conflicts("") == ()
        assert find_conflicts("p-4") == ()
        assert find_conflicts("p-4 p-4") == ()
        assert find_conflicts("p-4 px-2") == ()
        assert find_conflicts("p-4! p-8") == ()
        assert find_conflicts("before:hover:p-4 hover:before:p-8") == ()
        assert find_conflicts("custom-a custom-b") == ()

        assert find_conflicts(("px-2", "p-4")) == (
            ClassConflict(
                overridden="px-2",
                overriding="p-4",
                modifier_id="",
                overridden_group="px",
                overriding_group="p",
            ),
        )
        assert find_conflicts("p-2 p-4 p-6") == (
            ClassConflict("p-2", "p-6", "", "p", "p"),
            ClassConflict("p-4", "p-6", "", "p", "p"),
        )
        assert find_conflicts("!p-4 p-8!") == (ClassConflict("!p-4", "p-8!", "!", "p", "p"),)
        assert find_conflicts("hover:focus:p-4 focus:hover:p-8") == (
            ClassConflict("hover:focus:p-4", "focus:hover:p-8", "focus:hover", "p", "p"),
        )
        assert find_conflicts(["px-2 m-4", "p-8"]) == (ClassConflict("px-2", "p-8", "", "px", "p"),)
        assert find_conflicts("leading-8 text-lg/6") == (
            ClassConflict("leading-8", "text-lg/6", "", "leading", "font-size"),
        )

    def test_classify_class_and_find_conflicts_with_prefix(self) -> None:
        info = classify_class("tw:hover:p-4!", prefix="tw")
        assert info == ClassInfo(
            raw="tw:hover:p-4!",
            base="p-4",
            modifiers=("hover",),
            modifier_id="hover!",
            important=True,
            class_group_id="p",
            has_postfix_modifier=False,
        )
        assert classify_class("p-4", prefix="tw").class_group_id is None
        assert classify_class("tw:p-4", prefix="tw:").class_group_id is None
        assert classify_class("tw::p-4", prefix="tw:").class_group_id == "p"
        assert classify_class("p-4", prefix="").class_group_id == "p"

        assert find_conflicts("tw:hover:p-2 hover:tw:p-4", prefix="tw") == ()
        assert find_conflicts("p-2 p-4", prefix="tw") == ()
        assert find_conflicts("tw:p-2 p-4", prefix="tw") == ()
        assert find_conflicts("tw:p-2 tw:p-4", prefix="tw") == (
            ClassConflict("tw:p-2", "tw:p-4", "", "p", "p"),
        )
        assert find_conflicts("tw:hover:p-2 tw:hover:p-4", prefix="tw") == (
            ClassConflict("tw:hover:p-2", "tw:hover:p-4", "hover", "p", "p"),
        )
        assert find_conflicts("p-2 p-4", prefix="") == (ClassConflict("p-2", "p-4", "", "p", "p"),)
        assert find_conflicts("tw:p-2 tw:p-4", prefix="") == (
            ClassConflict("tw:p-2", "tw:p-4", "tw", "p", "p"),
        )
        assert find_conflicts("tw:p-2 tw:p-4", prefix="tw:") == ()
        assert find_conflicts("tw::p-2 tw::p-4", prefix="tw:") == (
            ClassConflict("tw::p-2", "tw::p-4", "", "p", "p"),
        )


# ---------------------------------------------------------------------------
# 10. Cache, prefix, isolation & concurrency
# ---------------------------------------------------------------------------


class TestCachePrefixIsolationAndConcurrency:
    def test_lru_eviction_at_exact_500_and_oversized_bypass(self) -> None:
        merger = create_tw_merge()
        assert isinstance(merger, merge_mod._TwMerger)
        info = merger._cache_info()
        assert info == (0, 0, 500, 0)

        for i in range(500):
            assert merger(f"u{i} p-2 p-4") == f"u{i} p-4"
        assert merger._cache_info() == (0, 500, 500, 500)

        # Touch entry 0 so entry 1 becomes least-recently-used.
        assert merger("u0 p-2 p-4") == "u0 p-4"
        assert merger._cache_info() == (1, 500, 500, 500)

        # Insert entry 500 -> evicts entry 1, keeps entry 0.
        assert merger("u500 p-2 p-4") == "u500 p-4"
        assert merger._cache_info() == (1, 501, 500, 500)

        assert merger("u0 p-2 p-4") == "u0 p-4"
        assert merger._cache_info() == (2, 501, 500, 500)

        assert merger("u1 p-2 p-4") == "u1 p-4"
        assert merger._cache_info() == (2, 502, 500, 500)

        # Oversized (> 4096 chars) bypasses cache completely.
        oversized = " ".join(f"x{i}" for i in range(1000))
        assert len(oversized) > 4096
        before = merger._cache_info()
        assert merger(oversized) == oversized
        assert merger._cache_info() == before

    def test_multi_arg_and_single_arg_share_cache_entry(self) -> None:
        merger = create_tw_merge()
        assert isinstance(merger, merge_mod._TwMerger)
        assert merger("p-2", "p-4") == "p-4"
        assert merger("p-2 p-4") == "p-4"
        assert merger("p-2", None, "p-4") == "p-4"
        assert merger._cache_info() == (2, 1, 500, 1)

    def test_cache_disabled_and_instance_isolation(self) -> None:
        no_cache = create_tw_merge(cache_size=0)
        assert isinstance(no_cache, merge_mod._TwMerger)
        assert no_cache._cache_info() is None
        assert no_cache("") == ""
        assert no_cache("p-2 p-4") == "p-4"

        neg_cache = create_tw_merge(cache_size=-5)
        assert isinstance(neg_cache, merge_mod._TwMerger)
        assert neg_cache._cache_info() is None

        with pytest.raises(TypeError, match="cache_size must be an int, not bool"):
            create_tw_merge(cache_size=True)
        with pytest.raises(TypeError, match="cache_size must be an int, not bool"):
            create_tw_merge(cache_size=False)

        m1 = create_tw_merge()
        m2 = create_tw_merge()
        assert isinstance(m1, merge_mod._TwMerger)
        assert isinstance(m2, merge_mod._TwMerger)
        m1("p-2 p-4")
        assert m1._cache_info() == (0, 1, 500, 1)
        assert m2._cache_info() == (0, 0, 500, 0)

    def test_prefix_support(self) -> None:
        merger = create_tw_merge(prefix="tw")
        assert merger("tw:p-2 tw:p-4") == "tw:p-4"
        assert merger("p-2 p-4") == "p-2 p-4"
        assert merger("tw:p-2 p-4") == "tw:p-2 p-4"
        assert merger("tw:px-2 tw:p-4") == "tw:p-4"
        assert merger("tw:hover:p-2 tw:hover:p-4") == "tw:hover:p-4"
        assert merger("tw:bg-red-500/50 tw:bg-blue-600") == "tw:bg-blue-600"
        assert merger("tw: tw:p-4") == "tw: tw:p-4"
        assert classify_class("tw:", prefix="tw").base == ""
        assert classify_class("tw:", prefix="tw").class_group_id is None
        assert create_tw_merge(prefix="tw:")("tw:p-2 tw:p-4") == "tw:p-2 tw:p-4"
        assert create_tw_merge(prefix="tw:")("tw::p-2 tw::p-4") == "tw::p-4"
        assert create_tw_merge(prefix="")("p-2 p-4") == "p-4"

    def test_thread_safety_under_eviction(self) -> None:
        merger = create_tw_merge(cache_size=64)

        def work(worker_id: int) -> bool:
            for step in range(200):
                key = (worker_id * 17 + step) % 120
                if merger(f"tok-{key} p-2 hover:p-6 p-4") != f"tok-{key} hover:p-6 p-4":
                    return False
            return True

        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(work, range(16)))
        assert all(results)


# ---------------------------------------------------------------------------
# 11. ReDoS, recursion safety & performance (all 14 adversarial vectors)
# ---------------------------------------------------------------------------


class TestReDoSRecursionAndPerformance:
    @pytest.mark.parametrize(
        "payload",
        [
            f"shadow-[{'1' * 100_000}!]",
            f"shadow-[{'1' * 50_000}px_{'1' * 50_000}!]",
            f"text-[{'calc(' * 20_000}a]",
            f"w-[{' min(' * 20_000}]",
            "[" + (":" * 50_000) + "!",
            ("a-" * 50_000) + "b",
            "-" * 100_000,
            ("hover:" * 20_000) + "p-4",
            ("[" * 10_000) + "p-4" + ("]" * 10_000),
            ("(" * 10_000) + "p-4" + (")" * 10_000),
            "p-4 " * 25_000,
            "cls-" + ("a" * 100_000),
            " ".join(f"u{i}" for i in range(10_000)),
            ("border-" * 10_000) + "red-500",
        ],
    )
    def test_adversarial_100kb_inputs_finish_under_1s(self, payload: str) -> None:
        start = time.perf_counter()
        result = tw_merge(payload)
        elapsed = time.perf_counter() - start
        assert type(result) is str
        assert elapsed < 1.0, f"slow ({elapsed:.3f}s) on payload len={len(payload)}"

    def test_adversarial_expected_results(self) -> None:
        assert tw_merge("p-4 " * 25_000) == "p-4"
        long_cls = "cls-" + ("a" * 100_000)
        assert tw_merge(long_cls) == long_cls
        ten_k = " ".join(f"u{i}" for i in range(10_000))
        assert tw_merge(ten_k) == ten_k
        assert tw_merge(("border-" * 10_000) + "red-500") == ("border-" * 10_000) + "red-500"
        assert tw_merge("z-" + ("1" * 5000)) == "z-" + ("1" * 5000)

    def test_line_terminator_and_spacing_100kb_scaling(self) -> None:
        for payload in (
            "--spacing(" + ("a" * 100_000),
            "--spacing(" + ("a" * 100_000) + "\u2028)",
            "text-[" + ("--spacing(" * 10_000) + "a]",
            "[" + ("a" * 50_000) + "\u2028" + ("b" * 50_000) + ":1]",
        ):
            start = time.perf_counter()
            if payload.startswith("--spacing("):
                assert merge_mod._matches_length(payload) is False
            else:
                assert classify_class(payload).class_group_id in {None, "text-color"}
            elapsed = time.perf_counter() - start
            assert elapsed < 1.0, f"slow ({elapsed:.3f}s) on payload len={len(payload)}"


def test_m8a_mask_position_and_empty_arbitrary_property_parity() -> None:
    assert tw_merge("mask-t-from-[50%] mask-t-from-10") == "mask-t-from-10"
    assert tw_merge("mask-t-from-[#fff] mask-t-from-[50%]") == (
        "mask-t-from-[#fff] mask-t-from-[50%]"
    )
    assert tw_merge("mask-t-from-[rgba(0,0,0,0.5)] mask-t-from-[50%]") == (
        "mask-t-from-[rgba(0,0,0,0.5)] mask-t-from-[50%]"
    )
    assert tw_merge("mask-t-from-(--a) mask-t-from-10") == "mask-t-from-10"
    assert tw_merge("mask-t-from-(color:--a) mask-t-from-(--b)") == (
        "mask-t-from-(color:--a) mask-t-from-(--b)"
    )
    assert tw_merge("mask-t-from-[inherit] mask-t-from-10") == "mask-t-from-10"
    assert tw_merge("mask-radial-to-[revert-layer] mask-radial-to-50%") == "mask-radial-to-50%"
    assert tw_merge("mask-conic-from-[calc(10%+5px)] mask-conic-from-10") == "mask-conic-from-10"
    assert tw_merge("[color:] [color:blue]") == "[color:blue]"
    assert tw_merge("[color:red] [color:]") == "[color:]"
    assert tw_merge("[foo:] [foo:1]") == "[foo:1]"
    assert tw_merge("[a:] [a:b]") == "[a:b]"
