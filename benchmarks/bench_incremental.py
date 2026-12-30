"""Reproducible incremental rebuild benchmark for PyWind (stdlib only).

Creates a temporary synthetic template project, measures a cold full build,
a zero-change warm rebuild, and repeated single-file-edit warm rebuilds using
``CandidateCache``, then prints environment metadata and timing summaries.

Example:
    python benchmarks/bench_incremental.py --templates 100 --edits 5
    python benchmarks/bench_incremental.py --templates 50 --edits 3 --json
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

from pywind.cache import CandidateCache
from pywind.compiler import compile_file

_COLORS = ("slate", "teal", "emerald", "amber", "indigo", "rose")
_INPUT_CSS = (
    '@import "pywind";\n@theme {\n  --color-brand: #0b6680;\n  --radius-card: 0.875rem;\n}\n'
)


def _write_synthetic_project(root: Path, template_count: int) -> list[Path]:
    styles_dir = root / "styles"
    templates_dir = root / "templates"
    styles_dir.mkdir(parents=True, exist_ok=True)
    templates_dir.mkdir(parents=True, exist_ok=True)
    input_path = styles_dir / "input.css"
    input_path.write_text(_INPUT_CSS, encoding="utf-8")

    created: list[Path] = []
    for idx in range(template_count):
        color = _COLORS[idx % len(_COLORS)]
        pad = (idx % 6) + 1
        tpl = templates_dir / f"page_{idx:04d}.html"
        tpl.write_text(
            f'<div class="flex gap-2 p-{pad} bg-{color}-500 hover:opacity-90 text-brand">'
            f"Page {idx}</div>\n",
            encoding="utf-8",
        )
        created.append(tpl)
    return created


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def _summarize_ms(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "min_ms": round(ordered[0], 3),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(_percentile(ordered, 95.0), 3),
        "max_ms": round(ordered[-1], 3),
    }


def _bump_and_write(target: Path, content: str) -> None:
    prev_stat = target.stat()
    target.write_text(content, encoding="utf-8")
    new_ns = max(prev_stat.st_mtime_ns + 10_000_000, time.time_ns() + 10_000_000)
    os.utime(target, ns=(new_ns, new_ns))


def run_benchmark(template_count: int, edit_count: int) -> dict[str, Any]:
    """Run cold, zero-change warm, and single-file-edit warm benchmarks."""
    if template_count < 1:
        raise ValueError("--templates must be >= 1")
    if edit_count < 1:
        raise ValueError("--edits must be >= 1")

    with tempfile.TemporaryDirectory(prefix="pywind-bench-") as tmp:
        root = Path(tmp).resolve()
        templates = _write_synthetic_project(root, template_count)
        input_path = root / "styles" / "input.css"
        cache = CandidateCache(root=root)

        t0 = time.perf_counter()
        cold = compile_file(
            input_path,
            sources=["templates/**/*.html"],
            root=root,
            cache=cache,
        )
        cold_ms = (time.perf_counter() - t0) * 1000.0

        t1 = time.perf_counter()
        noop = compile_file(
            input_path,
            sources=["templates/**/*.html"],
            root=root,
            cache=cache,
        )
        noop_ms = (time.perf_counter() - t1) * 1000.0

        edit_samples: list[float] = []
        last_scanned = 0
        last_cached = 0
        for step in range(edit_count):
            target = templates[step % len(templates)]
            _bump_and_write(
                target,
                f'<div class="flex gap-3 p-{(step % 6) + 1} bg-teal-700/80 rounded-lg">'
                f"Edit {step}</div>\n",
            )
            ts = time.perf_counter()
            warm = compile_file(
                input_path,
                sources=["templates/**/*.html"],
                root=root,
                cache=cache,
            )
            edit_samples.append((time.perf_counter() - ts) * 1000.0)
            last_scanned = warm.stats.files_scanned
            last_cached = warm.stats.files_cached

        return {
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "machine": platform.machine(),
                "cpu_count": os.cpu_count(),
            },
            "parameters": {
                "templates": template_count,
                "edits": edit_count,
            },
            "cold_build": {
                "elapsed_ms": round(cold_ms, 3),
                "files_scanned": cold.stats.files_scanned,
                "files_cached": cold.stats.files_cached,
                "raw_bytes": cold.stats.raw_bytes,
                "gzip_bytes": cold.stats.gzip_bytes,
            },
            "zero_change_warm": {
                "elapsed_ms": round(noop_ms, 3),
                "files_scanned": noop.stats.files_scanned,
                "files_cached": noop.stats.files_cached,
                "raw_bytes": noop.stats.raw_bytes,
                "gzip_bytes": noop.stats.gzip_bytes,
            },
            "single_edit_warm": {
                **_summarize_ms(edit_samples),
                "samples_ms": [round(val, 3) for val in edit_samples],
                "last_files_scanned": last_scanned,
                "last_files_cached": last_cached,
            },
        }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure PyWind cold, zero-change warm, and single-edit warm rebuild times."
    )
    parser.add_argument(
        "--templates",
        type=int,
        default=100,
        help="Number of synthetic HTML templates to generate (default: 100).",
    )
    parser.add_argument(
        "--edits",
        type=int,
        default=5,
        help="Number of single-file edit warm rebuild iterations (default: 5).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print structured JSON instead of plain text.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for running the synthetic incremental rebuild benchmark."""
    args = _parse_args(argv)
    report = run_benchmark(args.templates, args.edits)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0

    env = report["environment"]
    params = report["parameters"]
    cold = report["cold_build"]
    noop = report["zero_change_warm"]
    edit = report["single_edit_warm"]
    print(
        f"PyWind benchmark | Python {env['python']} | {env['platform']} | "
        f"{env['machine']} (cpus={env['cpu_count']})"
    )
    print(f"Templates: {params['templates']} | Single-file edits: {params['edits']}")
    print(
        f"Cold build       : {cold['elapsed_ms']:.3f} ms "
        f"(scanned={cold['files_scanned']}, cached={cold['files_cached']}, "
        f"raw={cold['raw_bytes']} B, gzip={cold['gzip_bytes']} B)"
    )
    print(
        f"Zero-change warm : {noop['elapsed_ms']:.3f} ms "
        f"(scanned={noop['files_scanned']}, cached={noop['files_cached']})"
    )
    print(
        f"Single-edit warm : min={edit['min_ms']:.3f} ms, median={edit['median_ms']:.3f} ms, "
        f"p95={edit['p95_ms']:.3f} ms, max={edit['max_ms']:.3f} ms "
        f"(last scanned={edit['last_files_scanned']}, cached={edit['last_files_cached']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
