"""Unit tests for public compiler API: compile, compile_file, compile_project, and exports."""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import pywind
from pywind.cache import CandidateCache
from pywind.compiler import (
    CompileResult,
    CompileStats,
    _atomic_write_text,
    _is_framework_import,
    _looks_like_html_snippet,
    _split_source_target,
)
from pywind.config import PyWindConfig, load_config
from pywind.errors import CompileError, ConfigError


def test_compile_defaults_str_and_stats() -> None:
    res = pywind.compile(classes="flex p-4 p-4 bg-white")
    assert isinstance(res, CompileResult)
    assert isinstance(res.stats, CompileStats)
    assert str(res) == res.css
    assert res.source_map is None
    assert "flex" in res.candidates
    assert res.unknown_candidates == ()
    css_bytes = res.css.encode("utf-8")
    assert res.stats.raw_bytes == len(css_bytes)
    assert res.stats.gzip_bytes == len(gzip.compress(css_bytes, mtime=0))
    assert res.stats.utilities_emitted == 3
    assert res.stats.candidates_found == 3
    assert res.stats.elapsed_ms >= 0.0
    assert res.stats.top_utilities[0] == ("p-4", 2)


def test_compile_css_string_without_import_enables_defaults() -> None:
    res = pywind.compile(
        css="@theme { --color-brand: #0b6680; }",
        classes="bg-brand p-4",
        preflight=False,
    )
    assert res.unknown_candidates == ()
    assert ".bg-brand {" in res.css
    assert ".p-4 {" in res.css


def test_compile_css_dot_css_suffix_import() -> None:
    res = pywind.compile(
        css='@import "pywind.css";\n@theme { --color-accent: #123456; }\n',
        classes="bg-accent",
        preflight=False,
    )
    assert ".bg-accent {" in res.css


def test_compile_classes_html_snippet_vs_malicious_arbitrary_token() -> None:
    assert _looks_like_html_snippet('<div class="flex">x</div>') is True
    assert _looks_like_html_snippet('class="flex p-4"') is True
    assert _looks_like_html_snippet("content-['</style><script>x</script>'] flex") is False
    assert _looks_like_html_snippet("flex data-[class=foo]:block") is False

    bare_res = pywind.compile(classes='class="flex p-4"', preflight=False)
    assert bare_res.candidates == frozenset({"flex", "p-4"})
    assert ".flex {" in bare_res.css
    assert ".p-4 {" in bare_res.css

    html_res = pywind.compile(classes='<button class="flex p-2">hi</button>', preflight=False)
    assert html_res.candidates == frozenset({"flex", "p-2"})

    sec_res = pywind.compile(
        classes="content-['</style><script>x</script>'] flex",
        preflight=False,
    )
    assert "content-['</style><script>x</script>']" in sec_res.unknown_candidates
    assert "</style" not in sec_res.css.lower()
    assert "<script" not in sec_res.css.lower()


def test_compile_classes_iterables_and_theme_overrides() -> None:
    tokens = ["flex", "bg-brand", "p-4"]
    base = pywind.compile(
        classes=tokens,
        theme={"--color-brand": "#0b6680"},
        preflight=False,
    )
    assert (
        base.css
        == pywind.compile(
            classes=tuple(reversed(tokens)),
            theme={"--color-brand": "#0b6680"},
            preflight=False,
        ).css
    )
    assert (
        base.css
        == pywind.compile(
            classes=set(tokens),
            theme={"--color-brand": "#0b6680"},
            preflight=False,
        ).css
    )
    assert (
        base.css
        == pywind.compile(
            classes=(tok for tok in tokens),
            theme={"--color-brand": "#0b6680"},
            preflight=False,
        ).css
    )
    with pytest.raises(ConfigError):
        pywind.compile(classes="flex", theme={"color-brand": "#0b6680"})


def test_compile_css_path_and_invalid_inputs() -> None:
    with pytest.raises(CompileError, match="Expected CSS string"):
        pywind.compile(123)  # type: ignore[arg-type]
    with pytest.raises(CompileError, match="Invalid sourcemap mode"):
        pywind.compile(classes="flex", sourcemap="bad")  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="null byte"):
        pywind.compile(classes="flex", root="a\x00b")
    with pytest.raises(ConfigError, match="must not be empty"):
        pywind.compile(classes="flex", root="   ")


def test_compile_file_source_directives_negation_and_inline(tmp_path: Path) -> None:
    (tmp_path / "styles").mkdir()
    (tmp_path / "templates").mkdir()
    (tmp_path / "legacy").mkdir()
    in_css = tmp_path / "styles" / "input.css"
    in_css.write_text(
        '@import "pywind";\n'
        '@source "../templates";\n'
        '@source not "../legacy";\n'
        '@source inline("{hover:,}bg-emerald-{600,700}");\n'
        '@source not inline("hover:bg-emerald-600");\n',
        encoding="utf-8",
    )
    (tmp_path / "templates" / "a.html").write_text('<div class="flex">a</div>', encoding="utf-8")
    (tmp_path / "legacy" / "b.html").write_text(
        '<div class="bg-pink-500">b</div>', encoding="utf-8"
    )
    res = pywind.compile_file(in_css)
    assert ".flex {" in res.css
    assert ".bg-emerald-600 {" in res.css
    assert ".bg-emerald-700 {" in res.css
    assert r".hover\:bg-emerald-700:hover {" in res.css
    assert r".hover\:bg-emerald-600" not in res.css
    assert ".bg-pink-500" not in res.css

    # compile(Path) matches compile_file(Path) without output_path.
    assert pywind.compile(in_css).css == res.css


def test_compile_file_source_none_and_atomic_outputs(tmp_path: Path) -> None:
    (tmp_path / "styles").mkdir()
    (tmp_path / "templates").mkdir()
    in_css = tmp_path / "styles" / "input.css"
    in_css.write_text(
        '@import "pywind" source(none) prefix(tw) important;\n@theme { --color-brand: #0b6680; }\n',
        encoding="utf-8",
    )
    (tmp_path / "templates" / "a.html").write_text('<div class="tw:flex">x</div>', encoding="utf-8")
    res_none = pywind.compile_file(in_css, preflight=False)
    assert ".tw\\:flex" not in res_none.css

    out_css = tmp_path / "dist" / "nested" / "app.css"
    res_out = pywind.compile_file(in_css, out_css, classes="tw:flex flex", sourcemap=True)
    assert out_css.is_file()
    map_path = out_css.with_name("app.css.map")
    assert map_path.is_file()
    assert out_css.read_text(encoding="utf-8") == res_out.css
    assert "flex" in res_out.unknown_candidates
    assert "sourceMappingURL=app.css.map" in res_out.css
    smap = json.loads(map_path.read_text(encoding="utf-8"))
    assert smap["version"] == 3
    assert any("--color-brand: #0b6680" in (c or "") for c in smap["sourcesContent"])

    custom_map = tmp_path / "maps" / "custom.css.map"
    res_custom = pywind.compile_file(in_css, out_css, classes="tw:flex", sourcemap=custom_map)
    assert custom_map.is_file()
    assert "/*# sourceMappingURL=../../maps/custom.css.map */" in res_custom.css


def test_compile_file_missing_and_source_traversal_guards(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        pywind.compile_file(tmp_path / "missing.css")

    (tmp_path / "styles").mkdir()
    in_css = tmp_path / "styles" / "input.css"
    in_css.write_text('@import "pywind";\n@source "../../outside";\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        pywind.compile_file(in_css, root=tmp_path)

    # Globbed @source with '..' splits static prefix cleanly when inside root.
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "x.html").write_text('<div class="grid">x</div>', encoding="utf-8")
    in_css.write_text('@import "pywind";\n@source "../templates/**/*.html";\n', encoding="utf-8")
    res_glob = pywind.compile_file(in_css, root=tmp_path, preflight=False)
    assert ".grid {" in res_glob.css

    # Reject escaping symlink when root is None.
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    link = tmp_path / "styles" / "evil_link"
    link.symlink_to(outside)
    in_css.write_text('@import "pywind";\n@source "evil_link";\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        pywind.compile_file(in_css)

    # _split_source_target rejects invalid cross-platform/glob-tail traversal.
    with pytest.raises(ConfigError):
        _split_source_target("templates/{a,../evil}/*.html")
    with pytest.raises(ConfigError):
        _split_source_target("C:/windows/path")
    with pytest.raises(ConfigError):
        _split_source_target("\\\\server\\share\\file")
    with pytest.raises(ConfigError):
        _split_source_target("foo\\..\\bar")
    assert _split_source_target("*.html") == (".", "*.html")


def test_compile_project_cache_lifecycle_and_write_false(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "styles").mkdir()
    (tmp_path / "templates").mkdir()
    (tmp_path / "styles" / "input.css").write_text(
        '@import "pywind";\n@config "tailwind.config.js";\n@plugin "foo";\n',
        encoding="utf-8",
    )
    (tmp_path / "templates" / "index.html").write_text(
        '<div class="flex p-4">hi</div>', encoding="utf-8"
    )
    (tmp_path / "pyproject.toml").write_text(
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html"]\n'
        'cache_dir = ".pywind_cache"\n',
        encoding="utf-8",
    )

    # write=False does not write output or cache.
    dry = pywind.compile_project(root=tmp_path, write=False)
    assert not (tmp_path / "static" / "app.css").exists()
    assert not (tmp_path / ".pywind_cache").exists()
    diag_text = " ".join(dry.diagnostics).lower()
    assert "config" in diag_text
    assert "plugin" in diag_text

    # First real write populates output and cache.
    first = pywind.compile_project(root=tmp_path.resolve())
    assert first.stats.files_scanned == 1
    assert first.stats.files_cached == 0
    assert (tmp_path / "static" / "app.css").is_file()
    assert (tmp_path / ".pywind_cache").is_dir()

    # Second run via relative Path(".") after chdir hits cache cleanly.
    monkeypatch.chdir(tmp_path)
    second = pywind.compile_project(root=Path("."))
    assert second.stats.files_scanned == 0
    assert second.stats.files_cached == 1
    assert second.css == first.css

    # Corrupt cache recovers gracefully.
    cache_file = next((tmp_path / ".pywind_cache").glob("*.json"))
    cache_file.write_text("{corrupt", encoding="utf-8")
    recovered = pywind.compile_project(root=tmp_path)
    assert recovered.stats.files_scanned == 1
    assert recovered.css == first.css

    # Caller-supplied cache is NOT saved to disk by compile_project.
    mem_cache_dir = tmp_path / "mem_cache"
    caller_cache = CandidateCache(mem_cache_dir, root=tmp_path)
    cfg = load_config(tmp_path)
    pywind.compile_project(cfg, cache=caller_cache, write=True)
    assert not mem_cache_dir.exists()


def test_compile_project_default_input_and_traversal_rejection(tmp_path: Path) -> None:
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "a.html").write_text('<div class="grid">a</div>', encoding="utf-8")
    cfg = PyWindConfig(
        input=None,
        output=tmp_path / "out.css",
        sources=("templates/**/*.html",),
        sourcemap=tmp_path / "maps" / "out.css.map",
        root=tmp_path,
    )
    res = pywind.compile_project(cfg)
    assert ".grid {" in res.css
    assert (tmp_path / "out.css").is_file()
    assert (tmp_path / "maps" / "out.css.map").is_file()

    bad_cfg = PyWindConfig(
        sources=("../outside/*.html",),
        root=tmp_path,
    )
    with pytest.raises(ConfigError):
        pywind.compile_project(bad_cfg)


def test_public_exports_and_no_eager_framework_imports() -> None:
    assert len(pywind.__all__) == 17
    assert pywind.__all__ == sorted(pywind.__all__)
    assert len(set(pywind.__all__)) == 17
    for name in pywind.__all__:
        assert hasattr(pywind, name)

    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            (
                "import sys, pywind; "
                "bad = [m for m in ('django','flask','fasthtml','watchfiles','starlette') "
                "if m in sys.modules]; "
                "assert not bad, bad; "
                "assert pywind.tw('p-2', 'p-4') == 'p-2 p-4'; "
                "assert pywind.tw_merge('p-2 p-4') == 'p-4'"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0


def test_compiler_edge_cases_and_path_validation(tmp_path: Path) -> None:
    from pywind.compiler import _coerce_path, _validate_raw_source_target

    with pytest.raises(ConfigError, match="PathLike"):
        _coerce_path(123, label="Test")  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="not bytes"):
        _coerce_path(b"abc", label="Test")  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="null byte"):
        _validate_raw_source_target("a\x00b")
    with pytest.raises(ConfigError, match="empty"):
        _validate_raw_source_target("   ")
    assert _looks_like_html_snippet(r"content-['a\'b'] flex") is False
    assert _looks_like_html_snippet("prefix <span class='x'>ok</span>") is True

    # Relative @source escaping all the way to filesystem root raises ConfigError.
    deep_css = tmp_path / "styles" / "input.css"
    deep_css.parent.mkdir()
    depth = len(deep_css.parent.parts)
    ups = "/".join([".."] * depth)
    deep_css.write_text(f'@import "pywind";\n@source "{ups}";\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="filesystem root"):
        pywind.compile_file(deep_css)

    # compile(css=str) with inline @source inside cwd resolves cleanly.
    res_inline_src = pywind.compile(
        css='@import "pywind";\n@source "src/pywind/py.typed";\n',
        preflight=False,
    )
    assert res_inline_src.stats.files_scanned == 1
    assert res_inline_src.diagnostics == ()
    assert "@layer utilities" not in res_inline_src.css

    # compile_file with explicit root + Path sourcemap inside root writes both files.
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "p.html").write_text('<div class="block">p</div>', encoding="utf-8")
    deep_css.write_text('@import "pywind";\n@source "../templates";\n', encoding="utf-8")
    out_css = tmp_path / "dist" / "app.css"
    sm_path = tmp_path / "dist" / "app.map"
    res_rooted = pywind.compile_file(
        deep_css,
        out_css,
        root=tmp_path,
        sourcemap=sm_path,
        preflight=False,
    )
    assert ".block {" in res_rooted.css
    assert sm_path.is_file()

    # compile() with explicit root and Path input outside root rejects escape.
    outside_css = tmp_path / "outside.css"
    outside_css.write_text('@import "pywind";', encoding="utf-8")
    proj = tmp_path / "proj"
    proj.mkdir()
    with pytest.raises(ConfigError):
        pywind.compile(outside_css, root=proj)
    assert _split_source_target("/abs/path/*.html") == ("/abs/path", "*.html")
    assert _split_source_target("templates/page.html") == ("templates/page.html", "")


# ---------------------------------------------------------------------------
# Iteration 2 regression tests (H1, M1-M3, L1-L3, L5, R1/R2 findings)
# ---------------------------------------------------------------------------


def test_dot_css_framework_imports_match_unsuffixed_and_unknown_rejected() -> None:
    pairs = (
        ('@import "pywind";', '@import "pywind.css";'),
        ('@import "tailwindcss";', '@import "tailwindcss.css";'),
        ('@import "pywind/index";', '@import "pywind/index.css";'),
        ('@import "pywind/theme";', '@import "pywind/theme.css";'),
        ('@import "pywind/utilities";', '@import "pywind/utilities.css";'),
        ('@import "pywind/preflight";', '@import "pywind/preflight.css";'),
        ('@import "pywind" prefix(tw);', '@import "pywind.css" prefix(tw);'),
        ('@import "pywind" source(none);', '@import "pywind.css" source(none);'),
    )
    for unsuffixed, suffixed in pairs:
        ra = pywind.compile(unsuffixed, classes="flex p-4 bg-teal-700 tw:flex")
        rb = pywind.compile(suffixed, classes="flex p-4 bg-teal-700 tw:flex")
        assert ra.css == rb.css, suffixed
    assert _is_framework_import("pywind/unknown.css") is False
    assert _is_framework_import("tailwindcss/other.css") is False


def test_classes_extraction_cls_bare_mixed_quotes_comments_and_type_errors() -> None:
    assert pywind.compile(classes='<div cls="inline-flex rounded-full">x</div>').candidates == (
        frozenset({"inline-flex", "rounded-full"})
    )
    assert pywind.compile(
        classes="<div class='flex items-center' cls='gap-2'>hi</div>"
    ).candidates == frozenset({"flex", "items-center", "gap-2"})
    assert pywind.compile(classes='<div className="block text-sm">hi</div>').candidates == (
        frozenset({"block", "text-sm"})
    )
    assert pywind.compile(classes='cls="inline-flex rounded-full"').candidates == frozenset(
        {"inline-flex", "rounded-full"}
    )
    assert pywind.compile(classes="class=flex").candidates == frozenset({"flex"})
    assert pywind.compile(classes="flex [a=b] <span class='p-4'></span>").candidates == frozenset(
        {"flex", "[a=b]", "p-4"}
    )
    assert pywind.compile(
        classes='bg-teal-700 text-white <div class="p-4">x</div>'
    ).candidates == frozenset({"bg-teal-700", "text-white", "p-4"})
    assert pywind.compile(
        classes="flex <!-- <div class='nope'> --> <br> <img class='rounded'/> p-4"
    ).candidates == frozenset({"flex", "rounded", "p-4"})
    assert pywind.compile(classes="flex </style><script>alert(1)</script>").candidates == frozenset(
        {"flex"}
    )
    unmatched_arb = pywind.compile(classes='content-[foo\'bar] <div class="p-4"></div>')
    assert {"content-[foo'bar]", "p-4"} <= unmatched_arb.candidates
    unmatched_prose = pywind.compile(classes='don\'t class="flex p-4"')
    assert {"flex", "p-4"} <= unmatched_prose.candidates
    assert _looks_like_html_snippet('content-[foo\'bar] <div class="p-4"></div>') is True
    assert _looks_like_html_snippet('don\'t class="flex p-4"') is True
    assert _looks_like_html_snippet('className="flex p-4"') is True

    with pytest.raises(TypeError, match="not bytes"):
        pywind.compile(classes=b"flex")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="must be strings"):
        pywind.compile(classes=["flex", 123])  # type: ignore[list-item]


def test_compile_file_root_none_does_not_widen_caller_sources(tmp_path: Path) -> None:
    (tmp_path / "proj" / "src").mkdir(parents=True)
    (tmp_path / "sibling").mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "proj" / "src" / "local.html").write_text(
        '<div class="flex">local</div>', encoding="utf-8"
    )
    (tmp_path / "proj" / "src" / "ignored.html").write_text(
        '<div class="hidden">ignored</div>', encoding="utf-8"
    )
    (tmp_path / "sibling" / "s.html").write_text(
        '<div class="bg-blue-500">s</div>', encoding="utf-8"
    )
    (tmp_path / "outside" / "secret.html").write_text(
        '<div class="bg-red-500 text-secret">x</div>', encoding="utf-8"
    )

    css1 = tmp_path / "proj" / "src" / "app.css"
    css1.write_text(
        '@import "pywind";\n@source "../../sibling";\n@source not "ignored.html";\n',
        encoding="utf-8",
    )
    res1 = pywind.compile_file(css1, sources=["**/*.html"])
    assert "flex" in res1.candidates
    assert "bg-blue-500" in res1.candidates
    assert "hidden" not in res1.candidates
    assert "text-secret" not in res1.candidates
    assert "bg-red-500" not in res1.candidates

    css2 = tmp_path / "proj" / "src" / "app2.css"
    css2.write_text('@import "pywind" source("../../sibling");\n', encoding="utf-8")
    res2 = pywind.compile_file(css2, sources=["**/*.html"])
    assert "bg-blue-500" in res2.candidates
    assert "text-secret" not in res2.candidates

    # source(none) suppresses config.sources in compile_project.
    (tmp_path / "proj" / "tpl").mkdir()
    (tmp_path / "proj" / "tpl" / "a.html").write_text('<div class="grid">g</div>', encoding="utf-8")
    css_none = tmp_path / "proj" / "none.css"
    css_none.write_text('@import "pywind" source(none);\n@source "tpl";\n', encoding="utf-8")
    cfg_none = PyWindConfig(
        input=css_none,
        sources=("src/**/*.html",),
        root=tmp_path / "proj",
    )
    res_none = pywind.compile_project(cfg_none, write=False)
    assert res_none.candidates == frozenset({"grid"})


def test_sourcemap_confinement_dir_guard_permissions_and_path_parity(tmp_path: Path) -> None:
    from pywind.compiler import _coerce_path

    proj = tmp_path / "proj"
    outside = tmp_path / "outside"
    (proj / "tpl").mkdir(parents=True)
    outside.mkdir()
    (proj / "tpl" / "a.html").write_text('<div class="flex">x</div>', encoding="utf-8")
    app_css = proj / "app.css"
    app_css.write_text('@import "pywind";\n', encoding="utf-8")

    # L1: compile() rejects escaping Path sourcemap under explicit root.
    with pytest.raises(ConfigError):
        pywind.compile('@import "pywind";', root=proj, sourcemap=Path("../evil.map"))

    # M3: symlinked implicit <output>.map escaping root rejected in compile_file & compile_project.
    evil_map = outside / "evil.map"
    (proj / "out_sm.css.map").symlink_to(evil_map)
    with pytest.raises(ConfigError):
        pywind.compile_file(app_css, proj / "out_sm.css", root=proj, sourcemap=True)
    with pytest.raises(ConfigError):
        pywind.compile_project(
            PyWindConfig(
                output=Path("out_sm.css"),
                sources=("tpl/**/*.html",),
                sourcemap=True,
                root=proj,
            )
        )

    # L3: directory at out.css.map raises before writing out.css or saving cache.
    l3_proj = tmp_path / "l3"
    (l3_proj / "tpl").mkdir(parents=True)
    (l3_proj / "tpl" / "a.html").write_text('<div class="flex">x</div>', encoding="utf-8")
    (l3_proj / "out.css.map").mkdir()
    with pytest.raises(IsADirectoryError):
        pywind.compile_project(
            PyWindConfig(
                output=Path("out.css"),
                sources=("tpl/**/*.html",),
                cache_dir=Path(".cache"),
                sourcemap=True,
                root=l3_proj,
            )
        )
    assert not (l3_proj / "out.css").exists()
    assert not (l3_proj / ".cache").exists()

    # R2-MINOR-1: new outputs get 0o644; existing regular file mode is preserved.
    if os.name != "nt":
        new_out = l3_proj / "ok.css"
        pywind.compile_project(
            PyWindConfig(
                output=Path("ok.css"),
                sources=("tpl/**/*.html",),
                sourcemap=True,
                root=l3_proj,
            )
        )
        assert (new_out.stat().st_mode & 0o777) == 0o644
        assert ((l3_proj / "ok.css.map").stat().st_mode & 0o777) == 0o644
        new_out.chmod(0o640)
        _atomic_write_text(new_out, "body{}")
        assert (new_out.stat().st_mode & 0o777) == 0o640

    # L2: _split_source_target matches config._validate_source_pattern guards.
    for bad_pat in (
        "templates/{/etc,a}/*.html",
        "templates/[.][.]/*.html",
        "templates/.[.]/*.html",
        "templates/{.,.}{.,.}/**/*.html",
        "templates/{a,\\..}/b",
        "templates/{a,..\\b}/c",
        "templates/{a,C:foo}",
    ):
        with pytest.raises(ConfigError):
            _split_source_target(bad_pat)

    # R2-MINOR-6: _coerce_path wraps ValueError from __fspath__.
    class _BadPathLike:
        def __fspath__(self) -> str:
            raise ValueError("boom")

    with pytest.raises(ConfigError, match="PathLike"):
        _coerce_path(_BadPathLike(), label="Test")


# ---------------------------------------------------------------------------
# Iteration 3 regression tests (BLOCKING-1, N1-N8)
# ---------------------------------------------------------------------------


def test_classes_non_tag_lt_inside_html_element_terminates() -> None:
    cases = (
        ("<div>1 < 2</div>", frozenset()),
        ("<div><</div>", frozenset()),
        ("<div>1<2</div>", frozenset()),
        ("<div>a <3 b</div>", frozenset()),
        ("<div><?xml?></div>", frozenset()),
        ("<div>< </div>", frozenset()),
        ('<div class="flex">a < b</div>', frozenset({"flex"})),
        ('<div class="flex">1 < 2 <span class="p-4">ok</span></div>', frozenset({"flex", "p-4"})),
    )
    for snippet, expected in cases:
        res = pywind.compile(classes=snippet, preflight=False)
        assert res.candidates == expected, snippet


def test_classes_rawtext_turkish_i_quote_scoping_and_html5_rcdata() -> None:
    from pywind.compiler import _extract_classes_from_string

    # N2: Turkish dotted capital I (\u0130) expands on .lower(); regex avoids offset shift.
    turkish_cases = (
        (
            "\u0130" * 10
            + "<script>const s = 'class=\"bg-red-500\"';</script>"
            + '<p class="bg-teal-700">ok</p>',
            {"bg-teal-700"},
        ),
        ("a\u0130" * 5 + '<script></script> <div class="bg-teal-700"></div>', {"bg-teal-700"}),
        ("\u0130" * 50 + '<style>body{}</style><div class="bg-teal-700">ok</div>', {"bg-teal-700"}),
        (
            "<script>" + "\u0130" * 20 + '</script><div class="bg-teal-700">ok</div>',
            {"bg-teal-700"},
        ),
        (
            "<script>"
            + "\u0130" * 15
            + '</script><p class="bg-teal-700">a</p><div class="bg-red-500">b</div>',
            {"bg-teal-700", "bg-red-500"},
        ),
    )
    for snippet, required in turkish_cases:
        cands, _ = _extract_classes_from_string(snippet)
        assert required <= cands, (snippet, cands)
        if "const s =" in snippet:
            assert "bg-red-500" not in cands

    # N1/N3 sanity: many rawtext tags & HTML tags parse cleanly and accurately.
    assert _extract_classes_from_string("<script></script>" * 2000)[0] == set()
    assert _extract_classes_from_string("<style></style>" * 1000)[0] == set()
    assert _extract_classes_from_string('<div class="p-1"></div>' * 4000)[0] == {"p-1"}

    # N4: apostrophes / unmatched quotes inside earlier tokens do not leak fake classes.
    p1 = "content-['] class=\"bg-red-500\"']"
    p2 = "content-[foo'bar] content-['] class=\"bg-red-500\"']"
    p3 = "content-[foo'bar] content-['a] class=\"bg-red-500\"']"
    for payload in (p1, p2, p3):
        res = pywind.compile(classes=payload, preflight=False)
        assert "bg-red-500" not in res.candidates
        assert "bg-red-500" not in res.css
    assert _extract_classes_from_string("x-[a'b] class='flex'")[0] == {"x-[a'b]", "flex"}
    assert _extract_classes_from_string(r"content-['a\'b'] flex")[0] == {
        r"content-['a\'b']",
        "flex",
    }
    assert _extract_classes_from_string(r"content-['a\\'] flex")[0] == {
        r"content-['a\\']",
        "flex",
    }
    assert _extract_classes_from_string("'" * 5000)[0] == {"'" * 5000}
    assert _looks_like_html_snippet('CLASS="flex p-4"') is True
    assert _looks_like_html_snippet('<?xml version="1.0"?>') is True
    assert _looks_like_html_snippet('content-["unclosed') is False

    # N5: RCDATA/rawtext elements, abrupt comments, PIs, unquoted trailing '/', <script/>.
    assert _extract_classes_from_string('<textarea class="t"><div class="bad"></div></textarea>')[
        0
    ] == {"t"}
    assert _extract_classes_from_string(
        '<title><div class="bad"></div></title><p class="bg-teal-700">ok</p>'
    )[0] == {"bg-teal-700"}
    assert _extract_classes_from_string(
        '<xmp><div class="bad"></div></xmp><p class="bg-teal-700">ok</p>'
    )[0] == {"bg-teal-700"}
    assert _extract_classes_from_string(
        '<noscript><div class="bad"></div></noscript><p class="bg-teal-700">ok</p>'
    )[0] == {"bg-teal-700"}
    assert _extract_classes_from_string(
        '<iframe class="w-full"><div class="bad"></div></iframe><p class="bg-teal-700">ok</p>'
    )[0] == {"w-full", "bg-teal-700"}
    assert _extract_classes_from_string(
        '<a class="p-1" href=https://example.com/>class="bg-red-500"</a>'
    )[0] == {"p-1"}
    assert _extract_classes_from_string(
        '<script src="x.js" class="hidden"/> <div class="p-4">ok</div>'
    )[0] == {"hidden"}
    assert _extract_classes_from_string('<!--> <div class="bg-teal-700"></div>')[0] == {
        "bg-teal-700"
    }
    assert _extract_classes_from_string('<!---><div class="bg-teal-700"></div>')[0] == {
        "bg-teal-700"
    }
    assert _extract_classes_from_string('<?xml version="1.0"?><div class="bg-teal-700"></div>')[
        0
    ] == {"bg-teal-700"}


def test_braced_source_not_telemetry_dedup_and_dual_write_atomicity(tmp_path: Path) -> None:
    from pywind.cache import ElementClasses, FileScanResult, ScanResult
    from pywind.compiler import _merge_scan_results, _project_exclude_pattern

    # N6: braced @source not under widened root=None excludes matching caller files.
    d7 = tmp_path / "d7"
    (d7 / "proj" / "src" / "sub").mkdir(parents=True)
    (d7 / "sibling").mkdir()
    (d7 / "proj" / "src" / "ok.html").write_text('<div class="bg-teal-700">ok</div>')
    (d7 / "proj" / "src" / "sub" / "secret.html").write_text('<div class="bg-red-500">s</div>')
    (d7 / "sibling" / "s.html").write_text('<div class="bg-blue-500">sib</div>')
    app_brace = d7 / "proj" / "src" / "app_brace.css"
    app_brace.write_text(
        '@import "pywind";\n@source "../../sibling";\n@source not "../{src,other}/sub/*.html";\n'
    )
    res_brace = pywind.compile_file(app_brace, root=None, sources=["**/*.html"], preflight=False)
    assert res_brace.candidates == frozenset({"bg-blue-500", "bg-teal-700"})
    assert "bg-red-500" not in res_brace.css

    assert _project_exclude_pattern("**/secret.html", d7, d7 / "proj" / "src") == ["**/secret.html"]
    assert _project_exclude_pattern("proj/{a,{src,b}}/sub/*.html", d7, d7 / "proj" / "src") == [
        "sub/*.html"
    ]
    assert _project_exclude_pattern("other/sub", d7, d7 / "proj" / "src") == []
    assert _project_exclude_pattern("proj", d7, d7 / "proj" / "src") == ["**"]

    # N7: overlapping sources= and @source deduplicate files_scanned/files_cached.
    d1 = tmp_path / "d1"
    (d1 / "src").mkdir(parents=True)
    (d1 / "src" / "local.html").write_text('<div class="grid gap-2">x</div>')
    app2 = d1 / "src" / "app2.css"
    app2.write_text('@import "pywind";\n@source "../src";\n')
    res_dedup = pywind.compile_file(app2, root=None, sources=["**/*.html"], preflight=False)
    assert res_dedup.stats.files_scanned == 1
    assert res_dedup.stats.files_cached == 0
    assert res_dedup.stats.top_utilities == (("gap-2", 1), ("grid", 1))

    p_a = d1 / "src" / "a.html"
    p_b = d1 / "src" / "b.html"
    f_a = FileScanResult(
        p_a, frozenset({"flex"}), (ElementClasses(p_a, 1, ("flex",), "html"),), (), 0, 1, "a"
    )
    f_b = FileScanResult(
        p_b, frozenset({"grid"}), (ElementClasses(p_b, 1, ("grid",), "html"),), (), 0, 1, "b"
    )
    sr1 = ScanResult(frozenset({"flex"}), f_a.elements, (), 1, 0, {str(p_a): f_a})
    sr2 = ScanResult(
        frozenset({"flex", "grid"}),
        f_a.elements + f_b.elements,
        (),
        1,
        1,
        {str(p_a): f_a, str(p_b): f_b},
    )
    sr3 = ScanResult(frozenset({"p-4"}), (), (), 0, 1, {str(p_a): f_a})
    _, elems, sc, ca = _merge_scan_results([(d1, sr1), (d1, sr2), (d1, sr3)])
    assert len(elems) == 2
    assert (sc, ca) == (2, 0)

    # N8: read-only .map parent fails during staging before output CSS or cache is written.
    if os.name != "nt" and os.geteuid() != 0:
        d8 = tmp_path / "d8"
        (d8 / "tpl").mkdir(parents=True)
        ro_dir = d8 / "ro"
        ro_dir.mkdir(mode=0o555)
        (d8 / "tpl" / "a.html").write_text('<div class="flex">x</div>')
        try:
            with pytest.raises(PermissionError):
                pywind.compile_project(
                    PyWindConfig(
                        output=Path("out.css"),
                        sources=("tpl/**/*.html",),
                        sourcemap=Path("ro/evil.map"),
                        cache_dir=Path(".cache"),
                        root=d8,
                    )
                )
        finally:
            ro_dir.chmod(0o755)
        assert not (d8 / "out.css").exists()
        assert not (d8 / ".cache").exists()
        assert list(d8.glob(".*.tmp")) == []


def test_iter4_scaling_exclude_collisions_html5_quotes_and_merge(tmp_path: Path) -> None:
    import time

    from pywind.cache import FileScanResult, ScanResult
    from pywind.compiler import (
        _extract_classes_from_string,
        _looks_like_html_snippet,
        _merge_scan_results,
        _project_exclude_pattern,
    )

    # NEW-1: _match_bare_class_attr scales linearly on distant/missing '='.
    s_small = "x " * 10_000 + "="
    s_large = "x " * 80_000 + "="
    _extract_classes_from_string("x " * 2_000 + "=")
    t0 = time.perf_counter()
    _extract_classes_from_string(s_small)
    t_small = max(time.perf_counter() - t0, 1e-4)
    t1 = time.perf_counter()
    _extract_classes_from_string(s_large)
    t_large = time.perf_counter() - t1
    assert t_large / t_small < 18.0
    assert t_large < 2.0

    # NEW-2: all 7 @source not projection bypasses fixed.
    root = tmp_path / "proj"
    (root / "styles" / "sub").mkdir(parents=True)
    (root / "other").mkdir()
    (root / "styles" / "sub" / "secret.html").write_text('<div class="m-99"></div>')
    (root / "styles" / "ok.html").write_text('<div class="m-1"></div>')
    (root / "other" / "sib.html").write_text('<div class="m-2"></div>')
    # Ancestor directory exclude from styles/sub/app.css excludes all of styles/sub/.
    anc_css = root / "styles" / "sub" / "app.css"
    anc_css.write_text('@import "pywind";\n@source "../../other";\n@source not "..";\n')
    res_anc = pywind.compile_file(anc_css, root=None, sources=["**/*.html"], preflight=False)
    assert "m-99" not in res_anc.candidates
    assert "m-2" in res_anc.candidates

    # Wildcard/brace/qmark/bracket exclusions from styles/app.css match styles/sub/secret.html.
    for exc_line in (
        '@source not "../*/sub/*.html";',
        '@source not "../{styles,other}*/sub/*.html";',
        '@source not "../styl?s/sub/*.html";',
        '@source not "../[s]tyles/sub/*.html";',
    ):
        css_file = root / "styles" / "app.css"
        css_file.write_text(f'@import "pywind";\n@source "../other";\n{exc_line}\n')
        res = pywind.compile_file(css_file, root=None, sources=["**/*.html"], preflight=False)
        assert "m-99" not in res.candidates, exc_line
        assert "m-1" in res.candidates, exc_line
        assert "m-2" in res.candidates, exc_line

    # Negative: ../*/sub/*.html from styles/sub/app.css resolves to styles/*/sub/*.html (no match).
    nomatch_css = root / "styles" / "sub" / "nomatch.css"
    nomatch_css.write_text(
        '@import "pywind";\n@source "../../other";\n@source not "../*/sub/*.html";\n'
    )
    res_nm = pywind.compile_file(nomatch_css, root=None, sources=["**/*.html"], preflight=False)
    assert "m-99" in res_nm.candidates

    # 11-level {.,.} and >1024-alt brace group fail closed with ConfigError.
    deep_css = root / "styles" / "sub" / "deep.css"
    deep_exc = "../" + "{.,.}/" * 11 + "styles/sub/secret.html"
    deep_css.write_text(f'@import "pywind";\n@source "../../other";\n@source not "{deep_exc}";\n')
    with pytest.raises(ConfigError, match="limit"):
        pywind.compile_file(deep_css, root=None, sources=["**/*.html"], preflight=False)
    wide_brace = "{" + ",".join(f"d{i}" for i in range(1030)) + ",src}/secret.html"
    with pytest.raises(ConfigError, match="maximum length"):
        _project_exclude_pattern(wide_brace, tmp_path, tmp_path / "src")
    wide_brace_short = "{" + ",".join(["a"] * 1030) + ",src}/secret.html"
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(wide_brace_short, tmp_path, tmp_path / "src")

    # Bracket containing '{', empty brace alt, '**' mid-segment, single-alt brace, non-matching.
    assert _project_exclude_pattern("[{]{a,b}/sub/*.html", tmp_path, tmp_path / "{a") == [
        "sub/*.html"
    ]
    assert _project_exclude_pattern("{,src}/secret.html", tmp_path, tmp_path / "src") == [
        "secret.html"
    ]
    assert _project_exclude_pattern("**/b/secret.html", tmp_path, tmp_path / "a" / "b") == [
        "**/b/secret.html",
        "secret.html",
    ]
    assert _project_exclude_pattern("{styles}/sub/*.html", tmp_path, tmp_path / "styles") == []
    assert (
        _project_exclude_pattern("proj/{a,b}/sub/*.html", tmp_path, tmp_path / "proj" / "src") == []
    )
    assert _project_exclude_pattern(
        "proj/{styles,other}/sub", tmp_path, tmp_path / "proj" / "styles" / "sub"
    ) == ["**"]
    assert _project_exclude_pattern("./{styles,other}", tmp_path, tmp_path / "styles" / "sub") == [
        "**"
    ]
    assert _project_exclude_pattern("{a/b,other}/c.html", tmp_path, tmp_path / "a" / "b") == [
        "c.html"
    ]
    assert _project_exclude_pattern(
        "proj/./styles/*.html", tmp_path, tmp_path / "proj" / "styles"
    ) == ["*.html"]
    assert _project_exclude_pattern("proj/.", tmp_path, tmp_path / "proj" / "styles") == ["**"]
    assert _project_exclude_pattern("proj/**", tmp_path, tmp_path / "proj" / "styles") == ["**"]

    # NEW-3: output_path == target_map (including symlink alias) rejected with ConfigError.
    d3 = tmp_path / "d3"
    d3.mkdir()
    in_css = d3 / "in.css"
    out_css = d3 / "out.css"
    in_css.write_text('@import "pywind";\n')
    (d3 / "index.html").write_text('<div class="flex"></div>')
    out_css.write_text("SENTINEL")
    with pytest.raises(ConfigError, match="same path"):
        pywind.compile_file(
            in_css, out_css, sources=["index.html"], root=d3, sourcemap=Path("out.css")
        )
    assert out_css.read_text() == "SENTINEL"
    with pytest.raises(ConfigError, match="same path"):
        pywind.compile_project(
            PyWindConfig(
                root=d3,
                input=Path("in.css"),
                output=Path("out.css"),
                sources=("index.html",),
                sourcemap=Path("out.css"),
            )
        )
    assert out_css.read_text() == "SENTINEL"
    if os.name != "nt":
        alias_map = d3 / "alias.map"
        alias_map.symlink_to(out_css)
        with pytest.raises(ConfigError, match="same path"):
            pywind.compile_file(
                in_css, out_css, sources=["index.html"], root=d3, sourcemap=Path("alias.map")
            )
        with pytest.raises(ConfigError, match="same path"):
            pywind.compile_file(
                in_css, out_css, sources=["index.html"], root=None, sourcemap=alias_map
            )
        default_map = d3 / "out.css.map"
        default_map.symlink_to(out_css)
        with pytest.raises(ConfigError, match="same path"):
            pywind.compile_file(in_css, out_css, sources=["index.html"], root=d3, sourcemap=True)
        assert out_css.read_text() == "SENTINEL"

    # NEW-4: HTML5 unquoted quotes, stray '/', abrupt --!>, CDATA, escaped script data.
    assert _extract_classes_from_string(
        '<div class="p-4" data-x=don\'t></div><span class="m-2"></span>'
    )[0] == {"p-4", "m-2"}
    assert _extract_classes_from_string(
        '<div data-x=don\'t class="p-4"></div><span class="m-2"></span>'
    )[0] == {"p-4", "m-2"}
    assert _extract_classes_from_string('<div data-x=a"b></div><span class="m-2"></span>')[0] == {
        "m-2"
    }
    assert _extract_classes_from_string(
        '<div data-x=a"b class="p-4"></div><span class="m-2"></span>'
    )[0] == {"p-4", "m-2"}
    assert _extract_classes_from_string('<div/class="p-4"></div>')[0] == {"p-4"}
    assert _extract_classes_from_string('<div a / class="p-4"></div>')[0] == {"p-4"}
    assert _extract_classes_from_string('<!-- --!><div class="p-5"></div>')[0] == {"p-5"}
    assert _extract_classes_from_string(
        '<![CDATA[<div class="bad"></div>]]><div class="good"></div>'
    )[0] == {"good"}
    assert _extract_classes_from_string(
        '<script><!--<script></script>--></script><div class="ok"></div>'
    )[0] == {"ok"}
    assert _extract_classes_from_string(
        "<script><!-- alert('x') </script><div class=\"ok\"></div>"
    )[0] == {"ok"}
    assert _extract_classes_from_string(
        '<script><!--<script>x</script></script><div class="ok"></div>'
    )[0] == {"ok"}
    assert _extract_classes_from_string(
        '<!DOCTYPE html PUBLIC "a>b"><div a = "x>y" class = "ok"></div>'
    )[0] == {"ok"}
    assert _extract_classes_from_string("<script><!--<script>unclosed")[0] == set()
    assert _extract_classes_from_string('<div/class="p-4" />')[0] == {"p-4"}
    assert _extract_classes_from_string("<div data-x=unclosed")[0] == set()
    assert _extract_classes_from_string('<div data-x = ></div><span class="m-2"></span>')[0] == {
        "m-2"
    }
    assert _extract_classes_from_string('<div a   b="1" class="m-2"></div>')[0] == {"m-2"}

    # MINOR: _is_quote_opener treats _ and - as non-alnum so fake class= inside [...] is ignored.
    for fake in (
        "content-[_'a] class=\"bg-red-500\"']",
        "content-[-'a] class=\"bg-red-500\"']",
    ):
        assert _looks_like_html_snippet(fake) is False
        res_fake = pywind.compile(classes=fake, preflight=False)
        assert "bg-red-500" not in res_fake.candidates
    assert "flex" in _extract_classes_from_string('don\'t class="flex"')[0]
    assert "flex" in _extract_classes_from_string('foo_bar\'s class="flex"')[0]
    assert _extract_classes_from_string("content-['a_b']")[0] == {"content-['a_b']"}
    assert _extract_classes_from_string("content-[foo'bar] flex")[0] == {
        "content-[foo'bar]",
        "flex",
    }
    assert _extract_classes_from_string(r"content-['a\'b'] flex")[0] == {
        r"content-['a\'b']",
        "flex",
    }
    assert _extract_classes_from_string(r"content-['a\\'] class='flex'")[0] == {
        r"content-['a\\']",
        "flex",
    }

    # NEW-5: exact attribution in _merge_scan_results when cached_paths is provided.
    f1 = d3 / "f1.html"
    f2 = d3 / "f2.html"
    f3 = d3 / "f3.html"
    fr1 = FileScanResult(f1, frozenset({"flex"}), (), (), 0, 1, "1")
    fr2 = FileScanResult(f2, frozenset({"grid"}), (), (), 0, 1, "2")
    fr3 = FileScanResult(f3, frozenset({"p-4"}), (), (), 0, 1, "3")
    sr1 = ScanResult(frozenset({"flex", "grid"}), (), (), 1, 1, {str(f1): fr1, str(f2): fr2})
    sr2 = ScanResult(
        frozenset({"flex", "grid", "p-4"}),
        (),
        (),
        1,
        2,
        {str(f1): fr1, str(f2): fr2, str(f3): fr3},
    )
    _, _, scanned_cnt, cached_cnt = _merge_scan_results(
        [(d3, sr1), (d3, sr2)],
        cached_paths=[{f1}, {f2, f3}],
    )
    assert (scanned_cnt, cached_cnt) == (1, 2)


def test_iteration5_fixes(tmp_path: Path) -> None:
    import time

    from pywind import scanner
    from pywind.compiler import (
        _expand_first_brace_in_segment,
        _extract_classes_from_string,
        _match_glob_segment,
        _parse_glob_segment,
        _project_exclude_pattern,
    )

    def _best_time(fn: object, arg: str) -> float:
        assert callable(fn)
        best = float("inf")
        for _ in range(3):
            t0 = time.perf_counter()
            fn(arg)
            best = min(best, time.perf_counter() - t0)
        return max(best, 1e-5)

    # ITER4-NEW-1: linear O(n) scaling on standard, abrupt, empty, and mixed HTML comments.
    for payload_fn in (
        lambda n: "<!-- -->" * n,
        lambda n: "<!-- --!>" * n,
        lambda n: "<!---->" * n,
        lambda n: "<!-- -->" * n + "<!-- --!>",
        lambda n: "<!-- --!>" * n + "<!-- -->",
    ):
        t_small = _best_time(_extract_classes_from_string, payload_fn(2_000))
        t_large = _best_time(_extract_classes_from_string, payload_fn(4_000))
        assert t_large / t_small < 2.5
        assert t_large < 0.25
    assert _extract_classes_from_string('<!----><div class="a"></div>')[0] == {"a"}
    assert _extract_classes_from_string('<!----!><div class="b"></div>')[0] == {"b"}
    assert _extract_classes_from_string('<!-- a ---><div class="c"></div>')[0] == {"c"}
    assert _extract_classes_from_string('<!-- unclosed <div class="d"></div>')[0] == set()

    # MAJOR-1 / ITER4-NEW-2: @source not bracket/brace parity with scanner._expand_braces().
    root = tmp_path / "brace_proj"
    for d in ("a", "a/b", "[]a", "a[x", "other"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "other" / "sib.html").write_text('<div class="m-2"></div>')
    for pat, sub, secret_rel in (
        ("[{a,b}]/secret.html", "a", "a/secret.html"),
        ("[{,x}]{a,b}/secret.html", "[]a", "[]a/secret.html"),
        ("{a[x,y]z}/secret.html", "a[x", "a[x/secret.html"),
        ("{a[x,b]}/secret.html", "a[x", "a[x/secret.html"),
    ):
        secret_file = root / secret_rel
        ok_file = root / sub / "ok.html"
        css_file = root / sub / "app.css"
        secret_file.write_text('<div class="m-99"></div>')
        ok_file.write_text('<div class="m-1"></div>')
        css_file.write_text(f'@import "pywind";\n@source "../other";\n@source not "../{pat}";\n')
        gt = scanner.scan_sources(["**/*.html"], root=root, exclude=[pat])
        r_none = pywind.compile_file(css_file, root=None, sources=["**/*.html"], preflight=False)
        r_exp = pywind.compile_file(css_file, root=root, sources=["**/*.html"], preflight=False)
        assert r_none.candidates == r_exp.candidates == gt.candidates == frozenset({"m-1", "m-2"})
        secret_file.unlink()
        ok_file.unlink()
        css_file.unlink()

    # Nested brace expansion picks leftmost outermost multi-alt group (preserving scanner parity).
    assert _expand_first_brace_in_segment("{{a,b},c}") == ["{a,b}", "c"]
    assert _expand_first_brace_in_segment("{a,{b,c}}") == ["a", "{b,c}"]
    assert _expand_first_brace_in_segment("{{a,b}}") == ["{a}", "{b}"]
    assert _expand_first_brace_in_segment("{a,{b,c}") == ["{a,b", "{a,c"]
    assert _expand_first_brace_in_segment("[{]{a,b}") == ["[{]a", "[{]b"]
    assert _expand_first_brace_in_segment("{styles}") is None
    with pytest.raises(ConfigError, match="limit"):
        _expand_first_brace_in_segment("{a,b,c}", max_alts=2)

    # ITER4-NEW-3: O(n) scaling on unclosed '[' + parity + queue overflow guards.
    for pat_fn in (lambda n: "[a" * n, lambda n: "[" * n + "x"):
        t_200 = _best_time(
            lambda p: _project_exclude_pattern(p, tmp_path, tmp_path / "a"), pat_fn(200)
        )
        t_800 = _best_time(
            lambda p: _project_exclude_pattern(p, tmp_path, tmp_path / "a"), pat_fn(800)
        )
        t_1600 = _best_time(
            lambda p: _project_exclude_pattern(p, tmp_path, tmp_path / "a"), pat_fn(1600)
        )
        assert t_800 < 0.05
        assert t_1600 < 0.05
        assert t_1600 / t_200 < 20.0

    for seg, txt, expected in (
        ("[!a]", "b", True),
        ("[!a]", "a", False),
        ("[^a]", "b", True),
        ("[]a]", "]", True),
        ("[]a]", "a", True),
        ("[!]a]", "]", False),
        ("[!]a]", "b", True),
        ("[a-z]", "m", True),
        ("[a-]", "-", True),
        ("[]", "[]", True),
        ("[!]", "[!]", True),
        ("[a", "[a", True),
        ("a*b?c", "axxxbyc", True),
        ("a*b?c", "abc", False),
        ("a**b", "ab", True),
    ):
        assert _match_glob_segment(_parse_glob_segment(seg), txt) is expected

    a500 = "{" + ",".join(["a"] * 500) + "}"
    b500 = "{" + ",".join(["b"] * 500) + "}"
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(f"{a500}/{b500}/x.html", tmp_path, tmp_path / "a" / "b")
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(f"a/{a500}/{b500}/x.html", tmp_path, tmp_path / "a")
    # Tail brace expansion overflow on resolved_prefix == caller_root fails closed.
    deep_tail = "a/" + "{.,.}/" * 11 + "c.html"
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(deep_tail, tmp_path, tmp_path / "a")
    # '**' queue-limit guard fails closed when remaining budget is exhausted.
    dstar_overflow = "{a,b}/" * 10 + "**/x.html"
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(dstar_overflow, tmp_path, tmp_path / "a")

    # MINOR-1: ../a/{b,}/c.html expands tail braces cleanly without leading '/' ConfigError.
    (root / "a" / "b" / "c.html").write_text('<div class="m-7"></div>')
    (root / "a" / "c.html").write_text('<div class="m-8"></div>')
    (root / "a" / "ok.html").write_text('<div class="m-3"></div>')
    css_m1 = root / "a" / "app.css"
    css_m1.write_text('@import "pywind";\n@source "../other";\n@source not "../a/{b,}/c.html";\n')
    r_m1_none = pywind.compile_file(css_m1, root=None, sources=["**/*.html"], preflight=False)
    r_m1_exp = pywind.compile_file(css_m1, root=root, sources=["**/*.html"], preflight=False)
    assert r_m1_none.candidates == r_m1_exp.candidates == frozenset({"m-2", "m-3"})
    assert _project_exclude_pattern("a/{b,}/c.html", root, root / "a") == ["b/c.html", "c.html"]
    assert _project_exclude_pattern("{a,}/c.html", root, root / "a") == ["c.html"]
    assert _project_exclude_pattern("a/{b,}/", root, root / "a") == ["b", "**"]
    assert _project_exclude_pattern("a/sub/{b,}/c.html", root, root / "a") == ["sub/{b,}/c.html"]

    # MINOR-3: consistent '\' -> '/' normalization for non-glob and glob patterns.
    assert _split_source_target("a\\b/secret.html") == ("a/b/secret.html", "")
    assert _project_exclude_pattern("a\\b/secret.html", root, root / "a" / "b") == ["secret.html"]
    assert _project_exclude_pattern("a\\{b,c}\\secret.html", root, root / "a" / "b") == [
        "secret.html"
    ]

    # MINOR-4: symlink loop in _ensure_distinct_output_paths() wrapped as ConfigError.
    if os.name != "nt":
        loop_dir = tmp_path / "symlink_loop"
        loop_dir.mkdir()
        in_f = loop_dir / "in.css"
        in_f.write_text('@import "pywind";\n')
        la = loop_dir / "la.css"
        lb = loop_dir / "lb.map"
        la.symlink_to(lb)
        lb.symlink_to(la)
        with pytest.raises(ConfigError, match="Failed to resolve"):
            pywind.compile_file(in_f, la, root=None, sourcemap=lb)
        plain_out = loop_dir / "plain.css"
        with pytest.raises(ConfigError, match="Failed to resolve"):
            pywind.compile_file(in_f, plain_out, root=None, sourcemap=lb)

    # LOW-1 & NOTE-1: quoted '>' in end-tag attrs and HTML5 <!-->/<!---> transitions.
    assert _extract_classes_from_string('<script>1</script attr="a>b"><div class="ok">')[0] == {
        "ok"
    }
    assert _extract_classes_from_string('<style>a{}</style attr="a>b"><div class="ok">')[0] == {
        "ok"
    }
    assert _extract_classes_from_string('<script><!--><script></script><div class="ok"></div>')[
        0
    ] == {"ok"}
    assert _extract_classes_from_string('<script><!---><script></script><div class="ok"></div>')[
        0
    ] == {"ok"}
    assert _extract_classes_from_string('<script><!--<script><!--></script><div class="ok"></div>')[
        0
    ] == {"ok"}


def test_iteration6_compiler_fixes(tmp_path: Path) -> None:
    import time

    import pywind
    from pywind import scanner
    from pywind.compiler import _project_exclude_pattern, _split_tail_segments

    # ITER5-NEW-1: comma-aware, bracket-ignoring segment splitting matches scanner._expand_braces().
    assert _split_tail_segments("{a/b}/secret.html") == ("{a", "b}", "secret.html")
    assert _split_tail_segments("{{a/b},c}/secret.html") == ("{{a/b},c}", "secret.html")
    assert _split_tail_segments("{a/{b,c}}/secret.html") == ("{a", "{b,c}}", "secret.html")
    assert _split_tail_segments("{a[x/y}/secret.html") == ("{a[x", "y}", "secret.html")
    assert _split_tail_segments("[{a/b}]/secret.html") == ("[{a", "b}]", "secret.html")

    # All 8 E2E @source not cases: compile_file(root=None) == root=root == scanner.scan_sources().
    cases = [
        ("{a/b}/secret.html", "{a", "{a/b}/secret.html", ["m-1", "m-2"], ""),
        ("{a/b}/**", "{a", "{a/b}/secret.html", ["m-1", "m-2"], ""),
        ("{a/b}/*.html", "{a", "{a/b}/secret.html", ["m-1", "m-2"], ""),
        (
            "{{a/b},c}/secret.html",
            "{a",
            "{a/b}/secret.html",
            ["m-1", "m-2", "m-88"],
            '@source "../c";\n',
        ),
        ("{a/b}x/secret.html", "{a", "{a/b}x/secret.html", ["m-1", "m-2"], ""),
        ("{a/{b,c}}/secret.html", "{a", "{a/b}/secret.html", ["m-1", "m-2"], ""),
        ("{a[x/y}/secret.html", "{a[x", "{a[x/y}/secret.html", ["m-1", "m-2"], ""),
        ("[{a/b}]/secret.html", "[{a", "[{a/b}]/secret.html", ["m-1", "m-2"], ""),
    ]
    for idx, (pat, caller_rel, secret_rel, expected_keys, extra_src) in enumerate(cases):
        root = tmp_path / f"iter6_e2e_{idx}"
        (root / "other").mkdir(parents=True)
        (root / "other" / "ok.html").write_text('<div class="m-1"></div>', encoding="utf-8")
        caller_dir = root / caller_rel
        caller_dir.mkdir(parents=True, exist_ok=True)
        (caller_dir / "ok2.html").write_text('<div class="m-2"></div>', encoding="utf-8")
        secret_path = root / secret_rel
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        secret_path.write_text('<div class="m-99"></div>', encoding="utf-8")
        if pat == "{{a/b},c}/secret.html":
            (root / "c").mkdir(parents=True, exist_ok=True)
            (root / "c" / "keep.html").write_text('<div class="m-88"></div>', encoding="utf-8")
            (root / "c" / "secret.html").write_text('<div class="m-77"></div>', encoding="utf-8")
        if pat == "{a/{b,c}}/secret.html":
            (root / "{a/c}").mkdir(parents=True, exist_ok=True)
            (root / "{a/c}" / "secret.html").write_text(
                '<div class="m-88"></div>', encoding="utf-8"
            )
        css = caller_dir / "app.css"
        css.write_text(
            f'@import "pywind";\n@source "../other";\n{extra_src}@source not "../{pat}";\n',
            encoding="utf-8",
        )
        gt = sorted(scanner.scan_sources(["**/*.html"], root=root, exclude=[pat]).candidates)
        r_root = sorted(
            pywind.compile_file(css, sources=["**/*.html"], root=root, preflight=False).candidates
        )
        r_none = sorted(
            pywind.compile_file(css, sources=["**/*.html"], root=None, preflight=False).candidates
        )
        r_path = sorted(
            pywind.compile(css, sources=["**/*.html"], root=None, preflight=False).candidates
        )
        assert gt == r_root == r_none == r_path == expected_keys, pat

    # ITER5-NEW-2: _MAX_PATTERN_LEN and cumulative expanded byte cap fail fast.
    dos_root = tmp_path / "iter6_dos"
    (dos_root / "sub").mkdir(parents=True)
    for pat in (
        "x" * 100_000 + "{" + ",".join(f"a{i}" for i in range(1021)) + "}",
        "a/" + "x" * 100_000 + "{" + ",".join(f"a{i}" for i in range(1021)) + "}",
        "x" * 8000 + "{" + ",".join(f"a{i}" for i in range(500)) + "}",
        "x" * 2000 + "{" + ",".join(f"a{i}" for i in range(400)) + "}",
    ):
        t0 = time.perf_counter()
        with pytest.raises(ConfigError):
            _project_exclude_pattern(pat, dos_root, dos_root / "sub")
        assert (time.perf_counter() - t0) < 0.25
    # Verify non-zero prefix + multi-alt brace under 4096 chars exceeding cumulative byte budget.
    sub_4k_other = "{" + ",".join(f"a{i}" for i in range(100)) + "}/" + "y" * 1000 + "/secret.html"
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(sub_4k_other, dos_root, dos_root / "sub")
    # Also verify dstar_seen byte guard.
    dstar_pat = "**/" + "z" * 1500 + "/secret.html"
    deep_caller = dos_root
    for idx in range(50):
        deep_caller = deep_caller / f"d{idx}"
    with pytest.raises(ConfigError, match="limit"):
        _project_exclude_pattern(dstar_pat, dos_root, deep_caller)

    # ITER5-LOW-1: symlink loop inside _project_exclude_pattern raises ConfigError.
    sym_root = tmp_path / "iter6_sym"
    (sym_root / "sub").mkdir(parents=True)
    la = sym_root / "la.css"
    lb = sym_root / "lb.css"
    la.symlink_to(lb)
    lb.symlink_to(la)
    with pytest.raises(ConfigError, match="Failed to resolve exclude path"):
        _project_exclude_pattern("la.css/secret.html", sym_root, sym_root / "sub")


def test_m8a_compiler_hardening_source_cap_safe_reads_and_output_guards(tmp_path: Path) -> None:
    import os

    from pywind.compiler import (
        _MAX_PATTERN_LEN,
        _split_source_target,
        compile_file,
        compile_project,
    )
    from pywind.compiler import compile as pywind_compile

    # _split_source_target rejects oversized @source patterns immediately.
    with pytest.raises(ConfigError, match="maximum pattern length"):
        _split_source_target("{" + "a," * (_MAX_PATTERN_LEN // 2) + "a}")

    # compile() and compile_file() with root=None wrap symlink loops as ConfigError.
    loop_a = tmp_path / "loop_a.css"
    loop_b = tmp_path / "loop_b.css"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ConfigError, match="Failed to resolve"):
        pywind_compile(loop_a, root=None)
    with pytest.raises(ConfigError, match="Failed to resolve"):
        compile_file(loop_a, root=None)

    # FIFO input file is rejected without blocking.
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "input.css"
        os.mkfifo(fifo)
        with pytest.raises(ConfigError, match="regular file"):
            compile_file(fifo, root=tmp_path)

    # Directory input raises IsADirectoryError.
    dir_in = tmp_path / "dir_in"
    dir_in.mkdir()
    with pytest.raises(IsADirectoryError):
        compile_file(dir_in, root=tmp_path)

    # Parent/child output vs sourcemap path overlap raises ConfigError.
    css_in = tmp_path / "in.css"
    css_in.write_text('@import "pywind";\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="parent/child"):
        compile_file(
            css_in,
            tmp_path / "out",
            root=tmp_path,
            sourcemap=tmp_path / "out" / "app.css.map",
        )

    # Non-directory ancestor for output raises NotADirectoryError.
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        compile_file(css_in, blocker / "app.css", root=tmp_path)

    # cache_dir pointing to a regular file fails before creating output file.
    proj = tmp_path / "proj_bad_cache"
    proj.mkdir()
    (proj / "in.css").write_text('@import "pywind";\n', encoding="utf-8")
    cache_file = proj / "not_a_dir"
    cache_file.write_text("x", encoding="utf-8")
    out_css = proj / "out.css"
    cfg = PyWindConfig(
        root=proj,
        input=proj / "in.css",
        output=out_css,
        sources=(),
        cache_dir=cache_file,
    )
    with pytest.raises(ConfigError, match="Cache directory"):
        compile_project(cfg)
    assert not out_css.exists()
