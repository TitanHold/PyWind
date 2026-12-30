"""Opaque-box E2E tests for Pass 01 scanning and persistent blake2b cache (Features #6-#7).

Exercises scanning and caching strictly through public ``pywind.compile_project`` /
``pywind.load_config`` / ``pywind doctor`` CLI / persisted cache JSON files.
"""

from __future__ import annotations

import json
from pathlib import Path

import css_inspect
import pytest
from helpers import bump_mtime, run_cli


def _make_cached_project(
    make_project, files: dict[str, str | bytes], *, sources: list[str]
) -> Path:
    src_toml = ", ".join(f'"{s}"' for s in sources)
    pyproject = (
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        f"sources = [{src_toml}]\n"
        'cache_dir = ".pywind_cache"\n'
    )
    all_files: dict[str, str | bytes] = {"styles/input.css": '@import "pywind";\n', **files}
    return make_project(pyproject_toml=pyproject, files=all_files)


# ---------------------------------------------------------------------------
# Feature #6: Pass 01 incremental candidate scanner (via public API + CLI)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_scan_html_and_jinja_templates(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/page.html": (
                "<div class=\"flex gap-2\n  p-4\" data-x='single'>"
                "<span class='text-teal-700'>hi</span></div>"
            ),
            "templates/status.jinja": (
                '{% if ok %}<span class="bg-emerald-700">ok</span>'
                '{% else %}<span class="bg-amber-600">warn</span>{% endif %}'
            ),
            "templates/card.j2": '<article class="rounded-xl shadow-md">card</article>',
        },
        sources=["templates/**/*.html", "templates/**/*.jinja", "templates/**/*.j2"],
    )
    result = pywind.compile_project(root=root)
    css = str(result)
    for cls in (
        "flex",
        "gap-2",
        "p-4",
        "text-teal-700",
        "bg-emerald-700",
        "bg-amber-600",
        "rounded-xl",
    ):
        assert css_inspect.find_rules(css, selector_exact=f".{cls}", layer="utilities"), cls


@pytest.mark.tier1
def test_scan_python_fasthtml_and_django_patterns(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "src/views.py": (
                "from pywind import tw, tw_merge\n"
                'widget = {"attrs": {"class": "rounded-lg border-slate-300"}}\n'
                'def comp(): return tw("flex gap-3")\n'
                'def badge(extra=""): '
                'return tw_merge("inline-flex bg-teal-700 text-white", extra)\n'
                'def fh(): return dict(cls="p-8 bg-slate-50", class_="shadow-sm")\n'
            ),
        },
        sources=["src/**/*.py"],
    )
    result = pywind.compile_project(root=root)
    css = str(result)
    for cls in (
        "rounded-lg",
        "border-slate-300",
        "flex",
        "gap-3",
        "inline-flex",
        "bg-teal-700",
        "text-white",
        "p-8",
        "bg-slate-50",
        "shadow-sm",
    ):
        assert css_inspect.find_rules(css, selector_exact=f".{cls}", layer="utilities"), cls


@pytest.mark.tier1
def test_scan_markdown_fenced_and_inline_html(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "docs/guide.md": (
                "# Title\n\n"
                '<div class="p-6 bg-white rounded-2xl">Inline HTML</div>\n\n'
                '```html\n<span class="text-emerald-700 font-semibold">Code</span>\n```\n'
            ),
        },
        sources=["docs/**/*.md"],
    )
    result = pywind.compile_project(root=root)
    css = str(result)
    for cls in ("p-6", "bg-white", "rounded-2xl", "text-emerald-700", "font-semibold"):
        assert css_inspect.find_rules(css, selector_exact=f".{cls}", layer="utilities"), cls


@pytest.mark.tier1
def test_scan_element_scoped_conflicts_surfaced_by_doctor(make_project) -> None:
    root = _make_cached_project(
        make_project,
        {
            "templates/conflict.html": '<div class="p-2 p-4 flex grid">Conflict</div>\n',
        },
        sources=["templates/**/*.html"],
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    doc_proc = run_cli(["doctor", "--strict"], cwd=root)
    output = (doc_proc.stdout + doc_proc.stderr).lower()
    assert doc_proc.returncode != 0
    assert "conflict" in output


@pytest.mark.tier1
def test_scan_dynamic_fstring_patterns_surfaced_by_doctor(make_project) -> None:
    root = _make_cached_project(
        make_project,
        {
            "src/dynamic.py": (
                'def pill(color: str) -> str:\n    return f"bg-{color}-500 text-white"\n'
            ),
        },
        sources=["src/**/*.py"],
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    doc_proc = run_cli(["doctor", "--strict"], cwd=root)
    output = (doc_proc.stdout + doc_proc.stderr).lower()
    assert doc_proc.returncode != 0
    assert "dynamic" in output or "f-string" in output or "interpolat" in output


@pytest.mark.tier2
def test_scan_deduplicates_candidates_and_excludes_legacy_dir(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "styles/input.css": '@import "pywind";\n@source not "../legacy";\n',
            "templates/a.html": '<div class="flex flex p-4 bg-white">a</div>',
            "templates/b.html": '<div class="flex p-4">b</div>',
            "legacy/old.html": '<div class="bg-fuchsia-500">dead</div>',
        },
        sources=["templates/**/*.html", "legacy/**/*.html"],
    )
    result = pywind.compile_project(root=root)
    css = str(result)
    assert len(css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")) == 1
    assert len(css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")) == 1
    assert not css_inspect.find_rules(css, selector_exact=".bg-fuchsia-500", layer="utilities")


@pytest.mark.tier2
def test_scan_ignores_html_comments_for_dead_classes(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/comments.html": (
                '<!-- <div class="bg-rose-500">commented out</div> -->\n'
                '<div class="flex">live</div>\n'
            ),
        },
        sources=["templates/**/*.html"],
    )
    result = pywind.compile_project(root=root)
    css = str(result)
    assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
    assert not css_inspect.find_rules(css, selector_exact=".bg-rose-500", layer="utilities")


@pytest.mark.tier2
def test_scan_handles_arbitrary_brackets_and_escaped_underscore(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/arb.html": (
                '<div class="w-[calc(100%-2rem)] data-[open]:bg-teal-700 '
                "content-['foo\\_bar'] has-[:checked]:flex\">ok</div>"
            ),
        },
        sources=["templates/**/*.html"],
    )
    result = pywind.compile_project(root=root)
    assert result.unknown_candidates == ()
    css = str(result)
    w_rule = css_inspect.find_rules(
        css,
        selector_exact=css_inspect.escape_class_selector("w-[calc(100%-2rem)]"),
        layer="utilities",
    )
    assert w_rule
    assert css_inspect.rule_has_decl(w_rule[0][1], "width", value_contains="calc(100%")
    assert "foo_bar" in css


@pytest.mark.tier2
def test_scan_rejects_path_traversal_and_ignores_escaping_symlinks(
    make_project,
    tmp_path: Path,
) -> None:
    import pywind

    outside = tmp_path / "outside_dir"
    outside.mkdir()
    secret_tpl = outside / "secret.html"
    secret_tpl.write_text('<div class="bg-pink-500">outside</div>', encoding="utf-8")

    traversal_root = make_project(
        root=tmp_path / "proj_traversal",
        pyproject_toml=(
            '[tool.pywind]\ninput="styles/input.css"\nsources=["../outside_dir/*.html"]\n'
        ),
        files={"styles/input.css": '@import "pywind";\n'},
    )
    with pytest.raises(pywind.ConfigError):
        pywind.compile_project(root=traversal_root)

    sym_root = make_project(
        root=tmp_path / "proj_symlink",
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/app.css"\n'
            'sources = ["templates/**/*.html"]\n'
            'cache_dir = ".pywind_cache"\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n',
            "templates/ok.html": '<div class="flex">ok</div>',
        },
    )
    link_path = sym_root / "templates" / "escape.html"
    link_path.symlink_to(secret_tpl)
    with pytest.raises(pywind.ConfigError):
        pywind.compile_project(root=sym_root)

    link_path.unlink()
    dir_link = sym_root / "templates" / "escape_dir"
    dir_link.symlink_to(outside)
    result = pywind.compile_project(root=sym_root)
    assert not css_inspect.find_rules(str(result), selector_exact=".bg-pink-500", layer="utilities")


@pytest.mark.tier2
def test_scan_handles_empty_invalid_utf8_and_syntax_error_py(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/empty.html": "",
            "templates/bad_utf8.html": b"\xff\xfe<div class='flex'>ok</div>",
            "src/broken.py": 'def oops(:\n    cls = "bg-teal-700"\n',
            "templates/good.html": '<div class="p-4">good</div>',
        },
        sources=["templates/**/*.html", "src/**/*.py"],
    )
    result = pywind.compile_project(root=root)
    ok, err = css_inspect.check_brace_balance(str(result))
    assert ok is True, err
    assert css_inspect.find_rules(str(result), selector_exact=".p-4", layer="utilities")


# ---------------------------------------------------------------------------
# Feature #7: mtime + size + blake2b cache (via compile_project + cache JSON)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
def test_cache_cold_then_warm_hit_skips_rescan(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/a.html": '<div class="flex p-4">a</div>',
            "templates/b.html": '<div class="grid gap-2">b</div>',
            "templates/c.html": '<div class="bg-white text-black">c</div>',
        },
        sources=["templates/**/*.html"],
    )
    cold = pywind.compile_project(root=root)
    assert cold.stats.files_scanned == 3
    assert cold.stats.files_cached == 0

    warm = pywind.compile_project(root=root)
    assert warm.stats.files_scanned == 0
    assert warm.stats.files_cached == 3
    assert str(warm) == str(cold)


@pytest.mark.tier1
def test_cache_persists_blake2b_digest_and_metadata(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="flex p-4">a</div>'},
        sources=["templates/**/*.html"],
    )
    pywind.compile_project(root=root)
    cache_dir = root / ".pywind_cache"
    json_files = list(cache_dir.glob("*.json"))
    assert len(json_files) >= 1
    raw = json_files[0].read_text(encoding="utf-8")
    payload = json.loads(raw)
    assert isinstance(payload, dict)

    def _has_cache_entry_fields(obj: object) -> bool:
        if isinstance(obj, dict):
            if {"blake2b", "mtime_ns", "size"}.issubset(obj.keys()):
                digest = obj["blake2b"]
                return (
                    isinstance(digest, str) and len(digest) >= 16 and isinstance(obj["size"], int)
                )
            return any(_has_cache_entry_fields(v) for v in obj.values())
        if isinstance(obj, list):
            return any(_has_cache_entry_fields(item) for item in obj)
        return False

    assert _has_cache_entry_fields(payload), payload


@pytest.mark.tier1
def test_cache_invalidates_only_modified_file(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/a.html": '<div class="bg-white">a</div>',
            "templates/b.html": '<div class="flex">b</div>',
            "templates/c.html": '<div class="grid">c</div>',
        },
        sources=["templates/**/*.html"],
    )
    pywind.compile_project(root=root)
    tpl_a = root / "templates" / "a.html"
    tpl_a.write_text('<div class="bg-teal-700">a</div>', encoding="utf-8")
    bump_mtime(tpl_a)

    warm = pywind.compile_project(root=root)
    assert warm.stats.files_scanned == 1
    assert warm.stats.files_cached == 2
    css = str(warm)
    assert css_inspect.find_rules(css, selector_exact=".bg-teal-700", layer="utilities")
    assert not css_inspect.find_rules(css, selector_exact=".bg-white", layer="utilities")


@pytest.mark.tier1
def test_cache_detects_same_size_rewrite_with_bumped_mtime(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="p-4">a</div>'},
        sources=["templates/**/*.html"],
    )
    pywind.compile_project(root=root)
    tpl_a = root / "templates" / "a.html"
    tpl_a.write_text('<div class="p-6">a</div>', encoding="utf-8")
    bump_mtime(tpl_a)

    warm = pywind.compile_project(root=root)
    css = str(warm)
    assert warm.stats.files_scanned == 1
    assert css_inspect.find_rules(css, selector_exact=".p-6", layer="utilities")
    assert not css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")


@pytest.mark.tier1
def test_cache_atomic_save_leaves_no_temp_files(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="flex">a</div>'},
        sources=["templates/**/*.html"],
    )
    pywind.compile_project(root=root)
    cache_dir = root / ".pywind_cache"
    entries = [p.name for p in cache_dir.iterdir()]
    assert entries
    assert not any(name.endswith(".tmp") or ".tmp" in name for name in entries)


@pytest.mark.tier2
def test_cache_recovers_from_corrupt_json(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="flex">a</div>'},
        sources=["templates/**/*.html"],
    )
    pywind.compile_project(root=root)
    for cache_file in (root / ".pywind_cache").glob("*.json"):
        cache_file.write_text("{not valid json", encoding="utf-8")

    recovered = pywind.compile_project(root=root)
    assert css_inspect.find_rules(str(recovered), selector_exact=".flex", layer="utilities")
    assert recovered.stats.files_scanned == 1


@pytest.mark.tier2
@pytest.mark.parametrize("bad_payload", ["[1, 2, 3]", "", '{"version": 999}'])
def test_cache_recovers_from_wrong_schema_or_truncated_file(
    make_project,
    bad_payload: str,
) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="flex">a</div>'},
        sources=["templates/**/*.html"],
    )
    pywind.compile_project(root=root)
    for cache_file in (root / ".pywind_cache").glob("*.json"):
        cache_file.write_text(bad_payload, encoding="utf-8")

    recovered = pywind.compile_project(root=root)
    assert css_inspect.find_rules(str(recovered), selector_exact=".flex", layer="utilities")


@pytest.mark.tier2
def test_cache_handles_deleted_source_file(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {
            "templates/keep.html": '<div class="flex">keep</div>',
            "templates/drop.html": '<div class="bg-purple-900">drop</div>',
        },
        sources=["templates/**/*.html"],
    )
    first = pywind.compile_project(root=root)
    assert css_inspect.find_rules(str(first), selector_exact=".bg-purple-900", layer="utilities")

    (root / "templates" / "drop.html").unlink()
    second = pywind.compile_project(root=root)
    assert css_inspect.find_rules(str(second), selector_exact=".flex", layer="utilities")
    assert not css_inspect.find_rules(
        str(second), selector_exact=".bg-purple-900", layer="utilities"
    )


@pytest.mark.tier2
def test_cache_unchanged_content_with_bumped_mtime_keeps_identical_css(make_project) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="flex p-4">a</div>'},
        sources=["templates/**/*.html"],
    )
    first = pywind.compile_project(root=root)
    bump_mtime(root / "templates" / "a.html", seconds=5.0)
    second = pywind.compile_project(root=root)
    assert str(second) == str(first)


@pytest.mark.tier2
def test_cache_normalizes_paths_across_relative_and_resolved_roots(
    make_project,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pywind

    root = _make_cached_project(
        make_project,
        {"templates/a.html": '<div class="flex">a</div>'},
        sources=["templates/**/*.html"],
    )
    first = pywind.compile_project(root=root.resolve())
    monkeypatch.chdir(root)
    second = pywind.compile_project(root=Path("."))
    assert str(second) == str(first)
    assert second.stats.files_cached == 1
    assert second.stats.files_scanned == 0
