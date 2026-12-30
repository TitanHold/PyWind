"""Differential parity tests comparing pywind.tw_merge() against live tailwind-merge@3.7.3."""

from __future__ import annotations

from diff_oracle import DiffNodeEnv, run_tw_merge_oracle

from pywind.merge import create_tw_merge, tw_merge

_MASK_DIRECTIONS = ("linear", "t", "r", "b", "l", "x", "y", "radial", "conic")


def _build_mask_cases() -> list[str]:
    cases: list[str] = []
    for direction in _MASK_DIRECTIONS:
        for stop in ("from", "to"):
            base = f"mask-{direction}-{stop}"
            cases.extend(
                [
                    f"{base}-[50%] {base}-10",
                    f"{base}-10 {base}-[50%]",
                    f"{base}-[#fff] {base}-[50%]",
                    f"{base}-[50%] {base}-[#fff]",
                    f"{base}-[rgba(0,0,0,0.5)] {base}-[50%]",
                    f"{base}-[color-mix(in_oklab,red,blue)] {base}-red-500",
                    f"{base}-[--alpha(red/50%)] {base}-blue-500",
                    f"{base}-[inherit] {base}-10",
                    f"{base}-[revert-layer] {base}-50%",
                    f"{base}-(--a) {base}-10",
                    f"{base}-(color:--a) {base}-(--b)",
                    f"{base}-(position:--a) {base}-[50%]",
                    f"{base}-[10px] {base}-10",
                    f"{base}-10 {base}-[10px]",
                    f"{base}-50% {base}-[50%]",
                ]
            )
    return cases


_CORE_AND_M5A_CASES: list[str] = [
    # M5a item #2: text-decoration-thickness
    "decoration-2 decoration-4",
    "decoration-2 decoration-solid",
    "decoration-2 decoration-red-500",
    "decoration-[2px] decoration-4",
    "decoration-[50%] decoration-4",
    "decoration-(position:--x) decoration-2",
    "decoration-(percentage:--x) decoration-2",
    "decoration-(length:--x) decoration-2",
    # M5a item #3: ring-offset-w
    "ring-offset-2 ring-offset-4",
    "ring-offset-2 ring-offset-red-500",
    "ring-offset-(length:--x) ring-offset-2",
    "ring-offset-(color:--x) ring-offset-2",
    "ring-offset-(--x) ring-offset-2",
    # M5a item #4: shouldMatchNoLabel
    "shadow-(--s) shadow-md",
    "shadow-(--s) shadow-red-500",
    "font-(--w) font-bold",
    "font-(--w) font-sans",
    "text-(--x) text-red-500",
    "text-(--x) text-lg",
    "bg-(--x) bg-red-500",
    "bg-(--x) bg-cover",
    # M5a item #5: isNamedContainerQuery
    "@container/ @container-normal",
    "@container-size/card @container-normal/card",
    "@container/card @container-normal/card",
    "@container/card @container-size/card",
    "@container/card @container-normal/other",
    "@container-size/card @container",
    "@container-normal/card @container",
    "@container-size/card @container-size",
    "@container-normal/card @container-normal",
    "@container-size/card @container-normal",
    "@container-size/ @container",
    "@container-normal/ @container",
    "@container-inline/card @container/card",
    "hover:@container/card hover:@container-size/card",
    "@container/card @container/sidebar",
    "-@container/card @container/card",
    "@container/card @container",
    # M5a item #6: empty arbitrary property value
    "[color:] [color:blue]",
    "[color:red] [color:]",
    "[foo:] [foo:1]",
    "[foo:1] [foo:]",
    "[a:] [a:b]",
    "[:foo] [color:red]",
    "[:foo] [:bar]",
    # Core §6 directional, cascade, shorthand vs longhand conflicts
    "px-2 py-1 p-4",
    "p-4 px-2 py-1",
    "pt-2 pb-4 py-1",
    "pl-2 pr-4 px-1",
    "ms-2 me-4 mx-1",
    "mt-2 mb-4 m-0",
    "m-0 mt-2",
    "gap-4 gap-x-2",
    "gap-x-2 gap-4",
    "inset-0 top-2 left-4",
    "top-2 left-4 inset-0",
    "rounded-lg rounded-t-none",
    "rounded-t-none rounded-lg",
    "border border-2 border-red-500 border-blue-600",
    "border-x-2 border-4",
    "border-4 border-x-2",
    "w-full w-1/2",
    "h-screen h-[calc(100vh-2rem)]",
    "flex grid",
    "block inline-flex hidden",
    "static absolute relative",
    "overflow-hidden overflow-x-auto",
    "overflow-x-auto overflow-hidden",
    # Postfix font-size/leading & opacity modifiers
    "text-lg/7 text-sm",
    "text-sm text-lg/7",
    "text-lg/7 leading-4",
    "leading-4 text-lg/7",
    "text-lg/7 text-base/6",
    "bg-teal-700/80 bg-emerald-600/50",
    "bg-teal-700/80 bg-teal-700",
    "text-white/50 text-black",
    "border-slate-200/50 border-slate-900",
    # Order-sensitive and stacked modifiers
    "hover:bg-red-500 hover:bg-blue-500",
    "hover:focus:bg-red-500 focus:hover:bg-blue-500",
    "hover:focus:bg-red-500 hover:focus:bg-blue-500",
    "*:p-2 *:p-4",
    "before:content-['a'] before:content-['b']",
    "after:block after:hidden",
    "dark:bg-slate-900 dark:bg-black bg-white",
    "sm:p-2 md:p-4 sm:p-6",
    "group-hover:text-white group-hover:text-black",
    "data-[open]:flex data-[open]:hidden",
    # Important prefix/suffix
    "!p-2 !p-4",
    "p-2! p-4!",
    "!p-2 p-4",
    "p-2 !p-4",
    "hover:!p-2 hover:!p-4",
    "hover:p-2! hover:p-4!",
    # Negatives & arbitrary values/variables
    "-mt-4 -mt-2",
    "-mt-4 mt-2",
    "mt-2 -mt-4",
    "p-[26px] p-4",
    "p-4 p-[26px]",
    "bg-[#0b6680] bg-teal-700",
    "bg-teal-700 bg-[#0b6680]",
    "w-[calc(100%-2rem)] w-full",
    "text-[length:var(--sz)] text-lg",
    "text-[color:var(--c)] text-red-500",
    "text-[length:var(--sz)] text-[color:var(--c)]",
    "font-[weight:600] font-bold",
    "font-[family-name:Inter] font-sans",
    "shadow-sm shadow-lg",
    "shadow-sm shadow-red-500/50",
    "rounded-xs rounded-4xl",
    "blur-xs blur-sm",
    # Font-relative CSS Values Level 4 length units (ic, ric, rcap, rch, rex)
    "text-[10ric] text-red-500",
    "text-[10ric] text-lg",
    "text-[0.5rch] text-red-500",
    "text-[.5rcap] text-lg",
    "text-[+1rex] text-red-500",
    "text-[-1ic] text-lg",
    "text-[1e2ric] text-red-500",
    "text-[1E-1ric] text-lg",
    "text-[10RIC] text-red-500",
    "text-[foo_10ric] text-red-500",
    "border-[2ric] border-red-500",
    "border-[2ic] border-4",
    "ring-[0.5rch] ring-red-500",
    "outline-[0.5rch] outline-2",
    "stroke-[0.5rch] stroke-red-500",
]


def test_diff_tw_merge_mask_positions_all_18_groups(diff_node_env: DiffNodeEnv) -> None:
    cases = _build_mask_cases()
    expected = run_tw_merge_oracle(diff_node_env, cases)
    diffs: list[tuple[str, str, str]] = []
    for case, tw_out in zip(cases, expected, strict=True):
        pw_out = tw_merge(case)
        if pw_out != tw_out:
            diffs.append((case, pw_out, tw_out))
    assert diffs == [], f"mask position diffs vs tailwind-merge@3.7.3: {diffs[:10]}"


def test_diff_tw_merge_m5a_and_core_matrix(diff_node_env: DiffNodeEnv) -> None:
    expected = run_tw_merge_oracle(diff_node_env, _CORE_AND_M5A_CASES)
    diffs: list[tuple[str, str, str]] = []
    for case, tw_out in zip(_CORE_AND_M5A_CASES, expected, strict=True):
        pw_out = tw_merge(case)
        if pw_out != tw_out:
            diffs.append((case, pw_out, tw_out))
    assert diffs == [], f"tw_merge diffs vs tailwind-merge@3.7.3: {diffs[:15]}"


def test_diff_tw_merge_custom_prefix(diff_node_env: DiffNodeEnv) -> None:
    cases = [
        "tw:px-2 tw:p-4",
        "tw:p-4 tw:px-2",
        "px-2 p-4",
        "tw:hover:bg-red-500 tw:hover:bg-blue-500",
        "tw:text-lg/7 tw:text-sm",
        "tw:mask-t-from-[50%] tw:mask-t-from-10",
        "tw:bg-teal-700/80 tw:bg-emerald-600/50",
        "tw:!p-2 tw:!p-4",
        "tw:p-2! tw:p-4!",
        "tw:@container/card tw:@container-size/card",
        "tw:@container/card tw:@container-normal/card",
        "tw:@container-size/card tw:@container",
        "tw:@container-normal/card tw:@container-normal",
        "tw:text-[10ric] tw:text-red-500",
        "tw:text-[10ric] tw:text-lg",
        "tw:border-[2ric] tw:border-red-500",
    ]
    expected = run_tw_merge_oracle(diff_node_env, cases, prefix="tw")
    pw_merge = create_tw_merge(prefix="tw")
    diffs: list[tuple[str, str, str]] = []
    for case, tw_out in zip(cases, expected, strict=True):
        pw_out = pw_merge(case)
        if pw_out != tw_out:
            diffs.append((case, pw_out, tw_out))
    assert diffs == [], f"prefixed tw_merge diffs vs tailwind-merge@3.7.3: {diffs}"
