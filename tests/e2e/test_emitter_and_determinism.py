"""Opaque-box E2E tests for deterministic layered CSS emitter (Feature #16)."""

from __future__ import annotations

import hashlib
import itertools
from pathlib import Path

import css_inspect
import pytest

# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_layer_order_declaration_and_sequence() -> None:
    import pywind

    css = str(
        pywind.compile(
            css='@import "pywind"; @layer components { .card { padding: 1rem; } }',
            classes="border flex p-4",
            preflight=True,
        )
    )
    order = css_inspect.parse_layer_order(css)
    assert order[:5] == ["properties", "theme", "base", "components", "utilities"] or order == [
        "theme",
        "base",
        "components",
        "utilities",
    ]
    present = {
        name
        for name in ("theme", "base", "components", "utilities")
        if css_inspect.get_layer_blocks(css, name)
    }
    assert {"theme", "base", "components", "utilities"}.issubset(present), present
    assert css_inspect.find_rules(css, selector_exact=".card", layer="components")
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")


@pytest.mark.tier1
def test_canonical_variant_sorting_order() -> None:
    import pywind

    css = str(pywind.compile(classes="dark:p-4 sm:p-4 hover:p-4 focus:p-4 flex", preflight=False))
    css_inspect.assert_rule_order(
        css,
        [".flex", r".hover\:p-4", r".focus\:p-4", r".sm\:p-4", r".dark\:p-4"],
        layer="utilities",
    )


@pytest.mark.tier1
def test_duplicate_media_blocks_merged() -> None:
    import pywind

    css = str(pywind.compile(classes="sm:flex sm:p-4 sm:gap-2 md:grid md:p-6", preflight=False))
    assert css_inspect.find_duplicate_at_blocks(css) == []
    assert len(css_inspect.find_all_blocks_matching(css, "width >= 40rem", layer="utilities")) == 1
    assert len(css_inspect.find_all_blocks_matching(css, "width >= 48rem", layer="utilities")) == 1


@pytest.mark.tier1
def test_css_escaping_punctuation_and_leading_digit() -> None:
    import pywind

    classes = "2xl:flex bg-teal-700/80 w-[calc(100%-2rem)] data-[open]:flex"
    css = str(pywind.compile(classes=classes, preflight=False))
    for candidate in classes.split():
        expected_sel = css_inspect.escape_class_selector(candidate)
        if candidate == "data-[open]:flex":
            expected_sel = f"{expected_sel}[data-open]"
        assert css_inspect.find_rules(css, selector_exact=expected_sel, layer="utilities"), (
            f"Missing escaped selector {expected_sel!r} for {candidate!r}"
        )


@pytest.mark.tier1
def test_minify_strips_comments_trailing_semicolons_and_leading_zeros() -> None:
    import pywind

    css_input = '@import "pywind"; /* normal comment */ /*! license banner */'
    expanded = str(pywind.compile(css=css_input, classes="p-1 flex", minify=False, preflight=False))
    minified = str(pywind.compile(css=css_input, classes="p-1 flex", minify=True, preflight=False))
    assert "normal comment" not in minified
    assert "/*! license banner */" in minified
    assert ";} " not in minified
    assert ";}" not in minified
    assert ".25rem" in minified
    assert len(minified) < len(expanded)
    assert css_inspect.check_brace_balance(minified) == (True, None)


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_byte_for_byte_determinism_across_repeated_runs() -> None:
    import pywind

    classes = "dark:bg-slate-900 sm:flex hover:scale-105 p-4 bg-teal-700/80 text-white"
    outputs = [str(pywind.compile(classes=classes)) for _ in range(5)]
    digests = {hashlib.sha256(out.encode("utf-8")).hexdigest() for out in outputs}
    assert len(digests) == 1
    css = outputs[0]
    assert css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")
    assert css_inspect.find_rules(
        css,
        selector_contains=r"dark\:bg-slate-900",
        layer="utilities",
        wrapper_contains="prefers-color-scheme: dark",
    )
    assert css_inspect.find_rules(
        css,
        selector_contains=r"sm\:flex",
        layer="utilities",
        wrapper_contains="width >= 40rem",
    )


@pytest.mark.tier2
def test_byte_for_byte_determinism_across_permuted_class_and_file_orders(
    tmp_path: Path,
) -> None:
    import pywind

    tokens = ("flex", "p-4", "sm:grid", "hover:bg-teal-700", "dark:text-white")
    baseline = str(pywind.compile(classes=" ".join(tokens), preflight=False))
    assert css_inspect.find_rules(baseline, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(baseline, selector_contains=r"sm\:grid", layer="utilities")
    for perm in itertools.islice(itertools.permutations(tokens), 12):
        assert str(pywind.compile(classes=" ".join(perm), preflight=False)) == baseline

    dir_a = tmp_path / "order_a"
    dir_b = tmp_path / "order_b"
    for root, names in (
        (dir_a, ("z.html", "m.html", "a.html")),
        (dir_b, ("a.html", "z.html", "m.html")),
    ):
        (root / "styles").mkdir(parents=True)
        (root / "templates").mkdir(parents=True)
        (root / "styles" / "input.css").write_text('@import "pywind";\n', encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[tool.pywind]\ninput="styles/input.css"\noutput="out.css"\n'
            'sources=["templates/**/*.html"]\n',
            encoding="utf-8",
        )
        mapping = {
            "a.html": '<div class="flex sm:p-4">a</div>',
            "m.html": '<div class="grid md:p-6">m</div>',
            "z.html": '<div class="dark:bg-slate-900 hover:text-white">z</div>',
        }
        for name in names:
            (root / "templates" / name).write_text(mapping[name], encoding="utf-8")

    css_a = str(pywind.compile_project(root=dir_a))
    css_b = str(pywind.compile_project(root=dir_b))
    assert css_inspect.find_rules(css_a, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(css_a, selector_exact=".grid", layer="utilities")
    assert css_inspect.find_rules(css_a, selector_contains=r"dark\:bg-slate-900", layer="utilities")
    assert css_a == css_b


@pytest.mark.tier2
def test_dead_class_elimination() -> None:
    import pywind

    css = str(pywind.compile(classes="flex p-4", preflight=False))
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")
    for dead in (".grid", ".hidden", ".bg-rose-500"):
        assert not css_inspect.find_rules(css, selector_exact=dead, layer="utilities")
    assert css_inspect.get_keyframes(css) == {}


@pytest.mark.tier2
def test_empty_classes_emits_valid_css() -> None:
    import pywind

    css = str(pywind.compile(classes="", preflight=False))
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css == str(pywind.compile(classes="", preflight=False))


@pytest.mark.tier2
def test_minified_css_preserves_semantics_and_calc_spaces() -> None:
    import pywind

    css = str(
        pywind.compile(
            classes="w-[calc(100%-2rem)] basis-[calc(50%_-_1rem)] grid-cols-[1fr_2fr]",
            minify=True,
            preflight=False,
        )
    )
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert "calc(50% - 1rem)" in css
    assert "1fr 2fr" in css
