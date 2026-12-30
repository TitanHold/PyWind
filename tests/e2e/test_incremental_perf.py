"""Opaque-box E2E tests for incremental blake2b rebuild latency & stats (Feature #18)."""

from __future__ import annotations

import statistics
import time
from pathlib import Path

import css_inspect
import pytest
from helpers import bump_mtime


def _build_synthetic_project(make_project, count: int) -> Path:
    files: dict[str, str | bytes] = {
        "styles/input.css": '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
    }
    colors = ("teal", "slate", "emerald", "amber", "sky")
    for idx in range(count):
        color = colors[idx % len(colors)]
        files[f"templates/t_{idx:03d}.html"] = (
            f'<div class="flex gap-2 p-{(idx % 6) + 1} bg-{color}-500 hover:opacity-90">'
            f"item {idx}</div>\n"
        )
    pyproject = (
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html"]\n'
        'cache_dir = ".pywind_cache"\n'
    )
    return make_project(pyproject_toml=pyproject, files=files)


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.perf
@pytest.mark.tier1
def test_warm_rebuild_faster_than_cold_on_100_templates(
    make_project,
    record_property,
) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 100)
    t0 = time.perf_counter_ns()
    cold = pywind.compile_project(root=root)
    cold_ms = (time.perf_counter_ns() - t0) / 1e6

    tpl = root / "templates" / "t_000.html"
    tpl.write_text('<div class="flex p-2 bg-brand">edited</div>\n', encoding="utf-8")
    bump_mtime(tpl)

    t1 = time.perf_counter_ns()
    warm = pywind.compile_project(root=root)
    warm_ms = (time.perf_counter_ns() - t1) / 1e6

    record_property("cold_100_ms", round(cold_ms, 3))
    record_property("warm_100_single_edit_ms", round(warm_ms, 3))
    assert cold.stats.files_scanned == 100
    assert warm.stats.files_scanned == 1
    assert warm.stats.files_cached == 99
    assert warm_ms < cold_ms * 2.0 + 50.0
    assert css_inspect.find_rules(str(warm), selector_exact=".bg-brand", layer="utilities")


@pytest.mark.perf
@pytest.mark.tier1
def test_zero_change_warm_rebuild_scans_zero_files(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 100)
    cold = pywind.compile_project(root=root)
    warm = pywind.compile_project(root=root)
    assert warm.stats.files_scanned == 0
    assert warm.stats.files_cached == 100
    assert str(warm) == str(cold)


@pytest.mark.tier1
def test_single_template_edit_reflects_new_utility_immediately(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 20)
    pywind.compile_project(root=root)
    tpl = root / "templates" / "t_005.html"
    tpl.write_text('<div class="bg-teal-700/80">updated</div>\n', encoding="utf-8")
    bump_mtime(tpl)
    warm = pywind.compile_project(root=root)
    assert css_inspect.find_rules(
        str(warm),
        selector_exact=css_inspect.escape_class_selector("bg-teal-700/80"),
        layer="utilities",
    )


@pytest.mark.tier1
def test_compile_stats_fields_populated_accurately(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 10)
    res = pywind.compile_project(root=root)
    stats = res.stats
    assert stats.files_scanned == 10
    assert stats.files_cached == 0
    assert stats.candidates_found > 0
    assert stats.utilities_emitted > 0
    assert stats.raw_bytes == len(res.css.encode("utf-8"))
    assert 0 < stats.gzip_bytes <= stats.raw_bytes
    assert stats.elapsed_ms >= 0.0
    counts = [count for _, count in stats.top_utilities]
    assert counts == sorted(counts, reverse=True)


@pytest.mark.perf
@pytest.mark.tier1
def test_incremental_rebuild_latency_recorded_50_templates(
    make_project,
    record_property,
) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 50)
    pywind.compile_project(root=root)
    durations_ms: list[float] = []
    tpl = root / "templates" / "t_001.html"
    for idx in range(5):
        tpl.write_text(f'<div class="p-{idx + 1} flex">iter {idx}</div>\n', encoding="utf-8")
        bump_mtime(tpl, seconds=2.0 + idx)
        t0 = time.perf_counter_ns()
        res = pywind.compile_project(root=root)
        durations_ms.append((time.perf_counter_ns() - t0) / 1e6)
        assert res.stats.files_cached == 49
        assert res.stats.files_scanned == 1

    median_ms = statistics.median(durations_ms)
    record_property("warm_50_median_ms", round(median_ms, 3))
    record_property("warm_50_max_ms", round(max(durations_ms), 3))
    assert median_ms < 2000.0


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
def test_adding_new_template_invalidates_only_addition(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 15)
    pywind.compile_project(root=root)
    (root / "templates" / "t_extra.html").write_text(
        '<div class="rounded-4xl">new</div>\n', encoding="utf-8"
    )
    warm = pywind.compile_project(root=root)
    assert warm.stats.files_cached == 15
    assert warm.stats.files_scanned == 1
    assert css_inspect.find_rules(str(warm), selector_exact=".rounded-4xl", layer="utilities")


@pytest.mark.tier2
def test_deleting_template_drops_dead_class(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 10)
    extra = root / "templates" / "t_drop.html"
    extra.write_text('<div class="rounded-4xl">drop</div>\n', encoding="utf-8")
    first = pywind.compile_project(root=root)
    assert css_inspect.find_rules(str(first), selector_exact=".rounded-4xl", layer="utilities")
    extra.unlink()
    second = pywind.compile_project(root=root)
    assert not css_inspect.find_rules(str(second), selector_exact=".rounded-4xl", layer="utilities")


@pytest.mark.tier2
def test_changing_input_css_theme_token_rebuilds_css(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 10)
    (root / "templates" / "t_000.html").write_text(
        '<div class="bg-brand">b</div>', encoding="utf-8"
    )
    first = pywind.compile_project(root=root)
    assert css_inspect.get_theme_vars(str(first)).get("--color-brand") == "#0b6680"

    input_css = root / "styles" / "input.css"
    input_css.write_text(
        '@import "pywind";\n@theme { --color-brand: #dc2626; }\n', encoding="utf-8"
    )
    bump_mtime(input_css)
    second = pywind.compile_project(root=root)
    assert css_inspect.get_theme_vars(str(second)).get("--color-brand") == "#dc2626"
    assert second.stats.files_cached == 10


@pytest.mark.tier2
def test_uncached_output_matches_cached_output_byte_for_byte(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 12)
    cached_first = pywind.compile_project(root=root)
    cached_second = pywind.compile_project(root=root)
    uncached = pywind.compile_project(
        pywind.PyWindConfig(
            input=root / "styles/input.css",
            output=root / "static/app.css",
            sources=("templates/**/*.html",),
            cache_dir=None,
            root=root,
        ),
        write=False,
    )
    assert str(cached_first) == str(cached_second)
    assert str(uncached) == str(cached_second)


@pytest.mark.tier2
def test_minifying_reduces_raw_bytes_and_preserves_gzip_invariants(make_project) -> None:
    import pywind

    root = _build_synthetic_project(make_project, 20)
    pretty = pywind.compile_project(
        pywind.load_config(root),
        write=False,
    )
    minified_cfg = pywind.PyWindConfig(
        input=root / "styles/input.css",
        output=root / "static/min.css",
        sources=("templates/**/*.html",),
        minify=True,
        cache_dir=root / ".pywind_cache",
        root=root,
    )
    minified = pywind.compile_project(minified_cfg, write=False)
    assert minified.stats.raw_bytes < pretty.stats.raw_bytes
    assert 0 < minified.stats.gzip_bytes <= minified.stats.raw_bytes
