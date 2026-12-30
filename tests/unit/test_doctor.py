"""Unit tests for ``pywind.doctor`` read-only project diagnostics."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast

import pytest

from pywind.cache import CandidateCache
from pywind.compiler import compile_project
from pywind.config import PyWindConfig, SourceMapMode, load_config
from pywind.doctor import DoctorIssue, DoctorReport, diagnose_project, format_report
from pywind.errors import ConfigError


def _write_files(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")


def _make_built_project(
    tmp_path: Path,
    files: dict[str, str | bytes],
    *,
    minify: bool = False,
    sourcemap: bool | str | Path = False,
    cache_dir: str | None = None,
    sources: tuple[str, ...] = ("templates/**/*.html", "src/**/*.py"),
    input_rel: str | None = "styles/input.css",
    output_rel: str | None = "static/app.css",
    build: bool = True,
) -> PyWindConfig:
    root = tmp_path / "proj"
    root.mkdir(parents=True, exist_ok=True)
    all_files: dict[str, str | bytes] = {}
    if input_rel is not None and input_rel not in files:
        all_files[input_rel] = '@import "pywind";\n'
    all_files.update(files)
    _write_files(root, all_files)

    sm_val: SourceMapMode = (
        root / sourcemap
        if isinstance(sourcemap, str) and sourcemap != "inline"
        else cast(SourceMapMode, sourcemap)
    )

    cfg = PyWindConfig(
        root=root,
        input=(root / input_rel) if input_rel is not None else None,
        output=(root / output_rel) if output_rel is not None else None,
        sources=sources,
        minify=minify,
        sourcemap=sm_val,
        cache_dir=(root / cache_dir) if cache_dir is not None else None,
    )
    if build:
        compile_project(cfg, root=root, write=True)
    return cfg


def test_clean_project_and_report_formatting(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": (
                '@import "pywind";\n'
                "@theme { --color-brand: #0b6680; }\n"
                "@utility my-card { padding: 1rem; }\n"
                "@custom-variant hocus (&:hover, &:focus);\n"
                '@source inline("bg-emerald-700");\n'
            ),
            "templates/a.html": (
                '<div class="flex p-4 bg-brand my-card">ok</div>\n'
                '<div class="hocus:underline bg-emerald-700">ok</div>\n'
            ),
        },
    )
    report = diagnose_project(cfg, strict=True)
    assert report.issues == ()
    assert report.stale_css is False
    assert report.missing_css is False
    assert report.exit_code == 0
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.info_count == 0
    assert report.classes_checked == 6
    assert report.files_checked == 1
    rendered = format_report(report, root=cfg.root)
    assert rendered == (
        "All 6 template classes valid.\nZero dynamic f-string gaps or stale CSS output detected."
    )


def test_empty_project_and_default_stylesheet_no_output(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    cfg = PyWindConfig(root=root, input=None, output=None, sources=())
    report = diagnose_project(cfg)
    assert report.issues == ()
    assert report.classes_checked == 0
    assert report.files_checked == 0
    assert report.exit_code == 0
    rendered = format_report(report, root=root)
    assert "0 template classes found (clean)." in rendered
    assert "Zero dynamic f-string gaps or stale CSS output detected." in rendered


def test_theme_only_import_and_implicit_defaults(tmp_path: Path) -> None:
    cfg_theme = _make_built_project(
        tmp_path / "t",
        {
            "styles/input.css": '@import "pywind/theme";\n',
            "templates/a.html": '<div class="unknown-ok-here">x</div>\n',
        },
    )
    report_theme = diagnose_project(cfg_theme, strict=True)
    assert report_theme.exit_code == 0
    assert report_theme.issues == ()

    cfg_implicit = _make_built_project(
        tmp_path / "imp",
        {
            "styles/input.css": "@theme { --color-brand: #0b6680; }\n",
            "templates/a.html": (
                '<div class="bg-teal-700">a</div>\n<div class="bg-brand">b</div>\n'
            ),
        },
    )
    report_implicit = diagnose_project(cfg_implicit, strict=True)
    assert report_implicit.exit_code == 0
    assert report_implicit.issues == ()


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        ("flx", "flex"),
        ("flexcol", "flex-col"),
        ("bg-tael-700", "bg-teal-700"),
        ("bg-brnad", "bg-brand"),
        ("hovre:flex", "hover:flex"),
        ("hover:bg-tael-700/80", "hover:bg-teal-700/80"),
        ("hovre:flx", "hover:flex"),
        ("gird-cols-3", "grid-cols-3"),
        ("bgd-teal-700", "bg-teal-700"),
        ("rounded-lgg", "rounded-lg"),
        ("text-xll", "text-xl"),
        ("font-semibld", "font-semibold"),
        ("my-crad", "my-card"),
        ("tabb-4", "tab-4"),
        ("bg-[--brand]", "bg-(--brand)"),
        ("bg-[color:--brand]", "bg-(color:--brand)"),
        ("nonexistent-xyzzy-12345", None),
    ],
)
def test_typo_suggestions_and_unmatchable_tokens(
    tmp_path: Path, bad: str, expected: str | None
) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": (
                '@import "pywind";\n'
                "@theme { --color-brand: #0b6680; }\n"
                "@utility my-card { padding: 1rem; }\n"
                "@utility tab-* { tab-size: --value(integer); }\n"
            ),
            "templates/a.html": f'<div class="{bad}">x</div>\n',
        },
    )
    report = diagnose_project(cfg)
    assert report.exit_code == 1
    unknown = [i for i in report.issues if i.code == "unknown-class" and i.token == bad]
    assert len(unknown) == 1
    assert unknown[0].suggestion == expected
    if expected is not None:
        assert expected in unknown[0].message


def test_long_token_and_arbitrary_variant_typo_skip_crash(tmp_path: Path) -> None:
    from pywind import doctor as doctor_mod
    from pywind.theme import Theme
    from pywind.variants import VariantRegistry

    long_tok = "a" * 95
    many_hyphens = "-".join(["x"] * 12)
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": (
                f'<div class="{long_tok} {many_hyphens} data-[open]:flx">x</div>\n'
            ),
        },
    )
    report = diagnose_project(cfg)
    by_tok = {i.token: i for i in report.issues if i.code == "unknown-class"}
    assert by_tok[long_tok].suggestion is None
    assert by_tok[many_hyphens].suggestion is None
    assert by_tok["data-[open]:flx"].suggestion == "data-[open]:flex"
    th = Theme.defaults()
    reg = VariantRegistry(th)
    assert (
        doctor_mod._suggest_candidate(
            "not-a-valid-token:",
            theme=th,
            registry=reg,
            custom_utilities={},
            custom_variants={},
            static_vocab=(),
            functional_vocab=(),
            variant_vocab=(),
        )
        is None
    )


def test_prefixed_project_suggestions_and_conflicts(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": '@import "pywind" prefix(tw);\n',
            "templates/a.html": (
                '<div class="tw:flx tw-flex hover:tw-flex flex tw:!hover:p-4 '
                'tw:p-2 tw:p-6 p-6 bg-opacity-50">x</div>\n'
            ),
        },
    )
    report = diagnose_project(cfg)
    assert report.exit_code == 1
    by_tok = {(i.code, i.token): i for i in report.issues}
    assert by_tok[("unknown-class", "tw:flx")].suggestion == "tw:flex"
    assert by_tok[("unknown-class", "tw-flex")].suggestion == "tw:flex"
    assert by_tok[("unknown-class", "hover:tw-flex")].suggestion == "tw:hover:flex"
    assert by_tok[("unknown-class", "flex")].suggestion == "tw:flex"
    assert by_tok[("removed-v3-utility", "tw:!hover:p-4")].suggestion == "tw:hover:p-4!"
    conflicts = [i for i in report.issues if i.code == "class-conflict"]
    assert [(c.token, c.suggestion) for c in conflicts] == [("tw:p-2", "tw:p-6")]


def test_inline_source_and_tw_merge_locations(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": '@import "pywind";\n@source inline("flx bg-emerald-700");\n',
            "src/ui.py": 'from pywind import tw_merge\ncls = tw_merge("bg-tael-700 p-2 p-6")\n',
        },
    )
    report = diagnose_project(cfg)
    by_tok = {i.token: i for i in report.issues if i.code == "unknown-class"}
    assert by_tok["flx"].path == cfg.root / "styles" / "input.css"
    assert by_tok["flx"].line == 2
    assert by_tok["bg-tael-700"].path == cfg.root / "src" / "ui.py"
    assert by_tok["bg-tael-700"].line is None
    assert not [i for i in report.issues if i.code == "class-conflict"]


def test_removed_v3_utilities_all_ten_rows(tmp_path: Path) -> None:
    removed = [
        "bg-opacity-50",
        "text-opacity-75",
        "border-opacity-50",
        "divide-opacity-50",
        "ring-opacity-50",
        "placeholder-opacity-50",
        "transform",
        "filter",
        "backdrop-filter",
        "!hover:p-4",
        "!data-[open]:p-4",
        "!hover:p-4!",
    ]
    valid_neighbors = [
        "transform-none",
        "transform-gpu",
        "transform-cpu",
        "filter-none",
        "backdrop-filter-none",
    ]
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": (
                "".join(f'<div class="{cls} bg-teal-700">x</div>\n' for cls in removed)
                + "".join(f'<div class="{cls}">x</div>\n' for cls in valid_neighbors)
            ),
        },
    )
    report = diagnose_project(cfg)
    assert report.exit_code == 1
    rem_issues = [i for i in report.issues if i.code == "removed-v3-utility"]
    assert {i.token for i in rem_issues} == set(removed)
    rem_by_tok = {i.token: i for i in rem_issues}
    assert rem_by_tok["!hover:p-4"].suggestion == "hover:p-4!"
    assert rem_by_tok["!data-[open]:p-4"].suggestion == "data-[open]:p-4!"
    assert rem_by_tok["!hover:p-4!"].suggestion == "hover:p-4!"
    assert not [i for i in report.issues if i.code == "class-conflict"]
    assert not [i for i in report.issues if i.token in valid_neighbors]


def test_scale_shifted_v3_utilities_all_thirteen_rows(tmp_path: Path) -> None:
    cases = {
        "shadow-sm": "shadow-xs",
        "shadow": "shadow-sm",
        "shadow-inner": "inset-shadow-sm",
        "drop-shadow-sm": "drop-shadow-xs",
        "drop-shadow": "drop-shadow-sm",
        "blur-sm": "blur-xs",
        "blur": "blur-sm",
        "backdrop-blur-sm": "backdrop-blur-xs",
        "backdrop-blur": "backdrop-blur-sm",
        "rounded-sm": "rounded-xs",
        "rounded": "rounded-sm",
        "outline-none": "outline-hidden",
        "ring": "ring-3",
        "hover:shadow-sm": "hover:shadow-xs",
    }
    clean = ["shadow-md", "rounded-lg", "ring-2", "ring-3", "blur-md"]
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": "".join(
                f'<div class="{cls}">x</div>\n' for cls in [*cases.keys(), *clean]
            ),
        },
    )
    report_lenient = diagnose_project(cfg, strict=False)
    assert report_lenient.exit_code == 0
    report_strict = diagnose_project(cfg, strict=True)
    assert report_strict.exit_code == 1
    shifted = {
        i.token: i.suggestion for i in report_strict.issues if i.code == "scale-shifted-v3-utility"
    }
    assert shifted == cases
    assert not [i for i in report_strict.issues if i.token in clean]


def test_deprecated_v3_aliases_all_rows_and_edge_cases(tmp_path: Path) -> None:
    aliases = {
        "flex-shrink": "shrink",
        "flex-shrink-0": "shrink-0",
        "flex-grow": "grow",
        "flex-grow-0": "grow-0",
        "overflow-ellipsis": "text-ellipsis",
        "decoration-slice": "box-decoration-slice",
        "decoration-clone": "box-decoration-clone",
        "bg-gradient-to-r": "bg-linear-to-r",
        "max-w-prose": "max-w-[65ch]",
        "max-w-screen-md": "max-w-md",
        "break-words": "wrap-break-word",
        "bg-left-top": "bg-top-left",
        "bg-right-top": "bg-top-right",
        "bg-left-bottom": "bg-bottom-left",
        "bg-right-bottom": "bg-bottom-right",
        "object-left-top": "object-top-left",
        "object-right-top": "object-top-right",
        "object-left-bottom": "object-bottom-left",
        "object-right-bottom": "object-bottom-right",
        "start-4": "inset-s-4",
        "-start-4": "-inset-s-4",
        "end-4": "inset-e-4",
        "!p-4": "p-4!",
        "hover:!p-4": "hover:p-4!",
        "![color:red]": "[color:red]!",
    }
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": (
                f'<div class="{" ".join(aliases.keys())} start-foo !start-4">x</div>\n'
            ),
        },
    )
    report = diagnose_project(cfg, strict=True)
    assert report.exit_code == 1
    found = [(i.token, i.suggestion) for i in report.issues if i.code == "deprecated-v3-alias"]
    for tok, repl in aliases.items():
        assert (tok, repl) in found, (tok, repl)
    assert ("!start-4", "inset-s-4!") in found
    assert ("!start-4", "start-4!") not in found
    unknown = [i.token for i in report.issues if i.code == "unknown-class"]
    assert "start-foo" in unknown
    assert not [
        i for i in report.issues if i.code == "deprecated-v3-alias" and i.token in {"start-foo"}
    ]


def test_section4_directives_legacy_js_commas_and_transform_info(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "tailwind.config.js": "module.exports = {};\n",
            "styles/input.css": (
                "@tailwind base;\n"
                "@layer base { @tailwind components; }\n"
                "@tailwind utilities;\n"
                '@config "./tailwind.config.js";\n'
                '@plugin "some-plugin";\n'
                '@import "pywind";\n'
            ),
            "templates/a.html": (
                '<div class="grid-cols-[1fr,2fr] grid-cols-[minmax(0,1fr),2fr] '
                "font-[Inter,sans-serif] bg-[rgb(1,2,3)] "
                'transition-[opacity,transform]">x</div>\n'
            ),
        },
    )
    report = diagnose_project(cfg, strict=True)
    assert report.exit_code == 1
    codes = [i.code for i in report.issues]
    assert codes.count("removed-v3-directive") == 3
    assert codes.count("unsupported-directive") == 2
    assert codes.count("legacy-js-config") == 1
    assert "compile-diagnostic" not in codes
    commas = {i.token: i.suggestion for i in report.issues if i.code == "arbitrary-comma-v3"}
    assert commas == {
        "grid-cols-[1fr,2fr]": "grid-cols-[1fr_2fr]",
        "grid-cols-[minmax(0,1fr),2fr]": "grid-cols-[minmax(0,1fr)_2fr]",
    }
    infos = [i for i in report.issues if i.code == "transition-transform-note"]
    assert len(infos) == 1
    assert infos[0].severity == "info"


def test_info_only_report_exits_zero_under_strict(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": '<div class="transition-[opacity,transform]">x</div>\n',
        },
    )
    report = diagnose_project(cfg, strict=True)
    assert report.info_count == 1
    assert report.warning_count == 0
    assert report.error_count == 0
    assert report.exit_code == 0


def test_same_element_conflicts_and_deduplication(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": (
                '<div class="p-2 p-6 flex grid">bad</div>\n'
                '<div class="p-2 hover:p-6">ok</div>\n'
                '<div class="p-2 p-2">dup</div>\n'
                '<div class="bg-opacity-50 bg-teal-700">removed</div>\n'
                '<div class="bg-tael-700 bg-white">typo</div>\n'
            ),
            "src/ui.py": 'from pywind import tw\nx = tw("p-2 p-6 flex grid")\n',
        },
    )
    report = diagnose_project(cfg, strict=True)
    conflicts = [i for i in report.issues if i.code == "class-conflict"]
    assert len(conflicts) == 4
    assert all("conflict" in c.message.lower() for c in conflicts)
    assert not any(c.token in ("bg-opacity-50", "bg-tael-700") for c in conflicts)


def test_dynamic_patterns_no_false_positives(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {
            "src/dyn.py": (
                'COLORS = {"ok": "bg-emerald-700", "warn": "bg-amber-600"}\n'
                "def bad(color: str) -> str:\n"
                '    return f"bg-{color}-500"\n'
                "def good(ok: bool, cls: str) -> str:\n"
                "    return f\"p-4 {'bg-teal-700' if ok else 'bg-slate-200'} {cls}\"\n"
            ),
            "templates/a.html": (
                '<div class="bg-{{ color }}-500 '
                "{{ 'bg-teal-700' if ok else 'bg-red-500' }}\">x</div>\n"
            ),
        },
    )
    lenient = diagnose_project(cfg, strict=False)
    assert lenient.exit_code == 0
    strict = diagnose_project(cfg, strict=True)
    assert strict.exit_code == 1
    dyn = [i for i in strict.issues if i.code == "dynamic-pattern"]
    assert len(dyn) == 2


def test_stale_missing_inline_sourcemap_and_output_dir(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path / "stale",
        {"templates/a.html": '<div class="flex">a</div>\n'},
        sourcemap="inline",
    )
    assert diagnose_project(cfg, strict=True).exit_code == 0
    _write_files(cfg.root, {"templates/a.html": '<div class="flex bg-teal-700">a</div>\n'})
    stale_rep = diagnose_project(cfg, strict=True)
    assert stale_rep.stale_css is True
    assert stale_rep.missing_css is False
    assert stale_rep.exit_code == 1
    assert diagnose_project(cfg, strict=False).exit_code == 0

    cfg_miss = _make_built_project(
        tmp_path / "miss",
        {"templates/a.html": '<div class="flex">a</div>\n'},
        build=False,
    )
    miss_rep = diagnose_project(cfg_miss, strict=True)
    assert miss_rep.missing_css is True
    assert miss_rep.stale_css is False
    assert miss_rep.exit_code == 1
    assert not (cfg_miss.root / "static" / "app.css").exists()

    cfg_dir = _make_built_project(
        tmp_path / "dir",
        {"templates/a.html": '<div class="flex">a</div>\n'},
        build=False,
    )
    (cfg_dir.root / "static" / "app.css").mkdir(parents=True)
    dir_rep = diagnose_project(cfg_dir)
    assert dir_rep.exit_code == 1
    assert any(i.code == "output-error" for i in dir_rep.issues)


def test_missing_input_parse_error_cyclic_variant_and_bad_inline(tmp_path: Path) -> None:
    cfg_no_in = _make_built_project(
        tmp_path / "noin",
        {"templates/a.html": '<div class="flex">a</div>\n'},
        build=False,
    )
    (cfg_no_in.root / "styles" / "input.css").unlink()
    rep_no_in = diagnose_project(cfg_no_in)
    assert rep_no_in.exit_code == 1
    assert rep_no_in.issues[0].code == "missing-input"

    cfg_parse = _make_built_project(
        tmp_path / "parse",
        {"styles/input.css": '@import "pywind"; .broken { color: red;\n'},
        build=False,
    )
    rep_parse = diagnose_project(cfg_parse)
    assert rep_parse.exit_code == 1
    assert rep_parse.issues[0].code == "css-parse-error"
    assert rep_parse.issues[0].line is not None
    assert rep_parse.issues[0].column is not None

    cfg_cyc = _make_built_project(
        tmp_path / "cyc",
        {
            "styles/input.css": (
                '@import "pywind";\n'
                "@custom-variant a { @variant b { @slot; } }\n"
                "@custom-variant b { @variant a { @slot; } }\n"
            ),
            "templates/a.html": '<div class="flex">a</div>\n',
        },
        build=False,
    )
    rep_cyc = diagnose_project(cfg_cyc)
    assert rep_cyc.exit_code == 1
    assert any(i.code == "compile-error" for i in rep_cyc.issues)
    assert not [i for i in rep_cyc.issues if i.code == "unknown-class" and i.token in {"flex"}]

    cfg_bad_inline = _make_built_project(
        tmp_path / "badinline",
        {
            "styles/input.css": '@import "pywind";\n@source inline("bg-{red,blue");\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
        build=False,
    )
    rep_inline = diagnose_project(cfg_bad_inline)
    assert any(i.code == "css-parse-error" for i in rep_inline.issues)


def test_read_only_cache_and_path_escape_and_determinism(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path / "ro",
        {
            "templates/b.html": '<div class="flx p-2 p-6">b</div>\n',
            "templates/a.html": '<div class="bg-tael-700 bg-opacity-50">a</div>\n',
        },
        cache_dir=".pywind_cache",
        build=False,
    )
    cache_dir = cfg.root / ".pywind_cache"
    assert not cache_dir.exists()
    rep1 = diagnose_project(cfg)
    assert not cache_dir.exists()
    cache = CandidateCache(cache_dir, root=cfg.root)
    rep2 = diagnose_project(
        PyWindConfig(
            root=cfg.root,
            input=cfg.input,
            output=cfg.output,
            sources=("src/**/*.py", "templates/**/*.html"),
            minify=False,
        ),
        cache=cache,
    )
    assert not cache_dir.exists()
    assert rep1.issues == rep2.issues
    assert format_report(rep1, root=cfg.root) == format_report(rep2, root=cfg.root)

    bad_cfg = PyWindConfig(
        root=cfg.root,
        input=cfg.root.parent / "escape.css",
        output=cfg.output,
        sources=("templates/**/*.html",),
    )
    with pytest.raises(ConfigError, match="escapes"):
        diagnose_project(bad_cfg)


def test_format_report_locations_and_load_config_integration(tmp_path: Path) -> None:
    root = tmp_path / "fmt"
    root.mkdir()
    outside = tmp_path / "outside.html"
    outside.write_text("", encoding="utf-8")
    issues = (
        DoctorIssue(
            severity="error",
            code="unknown-class",
            message="Unknown class 'flx'.",
            path=root / "templates" / "a.html",
            line=3,
            column=7,
            **{"token": "flx", "suggestion": "flex"},
        ),
        DoctorIssue(
            severity="warning",
            code="stale-css",
            message="Output CSS is stale.",
            path=outside,
        ),
        DoctorIssue(
            severity="info",
            code="note",
            message="General note.",
            path=None,
        ),
    )
    report = DoctorReport(
        issues=issues,
        classes_checked=10,
        stale_css=True,
        exit_code=1,
    )
    text = format_report(report, root=root)
    assert "ERROR [unknown-class] templates/a.html:3:7: Unknown class 'flx'. (try: flex)" in text
    assert f"WARNING [stale-css] {outside.as_posix()}: Output CSS is stale." in text
    assert "INFO [note] <project>: General note." in text
    assert "Found 1 error(s), 1 warning(s), 1 info(s) across 10 class(es)." in text

    _write_files(
        root,
        {
            "pyproject.toml": (
                "[tool.pywind]\n"
                'input = "styles/input.css"\n'
                'output = "static/app.css"\n'
                'sources = ["templates/**/*.html"]\n'
            ),
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">ok</div>\n',
        },
    )
    loaded = load_config(root=root)
    compile_project(loaded, root=root, write=True)
    assert diagnose_project(loaded, strict=True).exit_code == 0


def test_source_none_and_unreadable_output_and_forward_variant(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path / "fwd",
        {
            "styles/input.css": (
                '@import "pywind" source(none);\n'
                '@source "./templates";\n'
                "@custom-variant combo { @variant inner { @slot; } }\n"
                "@custom-variant inner (&:hover);\n"
            ),
            "templates/a.html": '<div class="combo:flex">ok</div>\n',
            "ignored/b.html": '<div class="totally-bad-class">ignored</div>\n',
        },
        sources=("ignored/**/*.html",),
    )
    rep = diagnose_project(cfg, strict=True)
    assert rep.exit_code == 0
    assert rep.issues == ()


def test_doctor_handles_output_read_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_built_project(
        tmp_path,
        {"templates/a.html": '<div class="flex">ok</div>\n'},
    )
    real_open = os.open

    def _fail_open(path: str | bytes | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        if Path(os.fsdecode(path)) == cfg.output:
            raise PermissionError("denied")
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", _fail_open)
    rep = diagnose_project(cfg)
    assert rep.exit_code == 1
    assert any(i.code == "output-error" for i in rep.issues)


def test_doctor_handles_emit_compile_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pywind import doctor as doctor_mod
    from pywind.errors import CompileError

    cfg = _make_built_project(
        tmp_path,
        {"templates/a.html": '<div class="flex">ok</div>\n'},
    )

    def _boom(*_args: object, **_kwargs: object) -> tuple[str, str | None]:
        raise CompileError("emit boom")

    monkeypatch.setattr(doctor_mod, "emit_css", _boom)
    rep = diagnose_project(cfg)
    assert rep.exit_code == 1
    assert any(i.code == "compile-error" and "emit boom" in i.message for i in rep.issues)


def test_doctor_comma_escape_quotes_and_transition_and_inline_compile_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pywind import doctor as doctor_mod
    from pywind.errors import CSSParseError
    from pywind.utilities.parser import parse_candidate

    assert doctor_mod._replace_top_level_commas(r"'a,b'\,c,[d,e],(f,g),h") == (
        True,
        r"'a,b'\,c_[d,e]_(f,g)_h",
    )
    parsed_t = parse_candidate("transition-[opacity,'a,b',calc(1,2),transform]")
    assert parsed_t is not None
    assert doctor_mod._is_transition_transform(parsed_t) is True

    # Simulate CSSParseError thrown specifically during expand_source_inline.
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": (
                '@import "pywind";\n'
                '@source inline("bg-emerald-700");\n'
                '@source not inline("hidden");\n'
            ),
            "templates/a.html": '<div class="flex">ok</div>\n',
        },
        build=False,
    )

    def _bad_expand(*_args: object, **_kwargs: object) -> tuple[str, ...]:
        raise CSSParseError("bad inline", line=2, column=1)

    monkeypatch.setattr(doctor_mod, "expand_source_inline", _bad_expand)
    rep = diagnose_project(cfg)
    assert [i for i in rep.issues if i.code == "compile-error" and "bad inline" in i.message]
    assert len([i for i in rep.issues if i.code == "compile-error"]) == 1
    assert doctor_mod._check_removed_v3("flex", prefix="tw", loc_path=None, loc_line=None) is None
    assert (
        doctor_mod._check_valid_v3_and_notes("flex", prefix="tw", loc_path=None, loc_line=None)
        == []
    )
    assert doctor_mod._osa_distance("flex", "flex", 1) == 0


def test_doctor_d1_fuzzy_budget_memo_and_exact_fixes_unconditional(tmp_path: Path) -> None:
    import sys
    import time

    from pywind import doctor as doctor_mod

    # Verify banded OSA distance matches unbanded exact values on edge cases.
    assert doctor_mod._osa_distance("ca", "abc", 2) is None
    assert doctor_mod._osa_distance("teh", "the", 1) == 1
    assert doctor_mod._osa_distance("flxe", "flex", 1) == 1
    assert doctor_mod._osa_distance("abcdef", "abcfed", 2) == 2

    # 8,192 unknown tokens via @source inline(...) + exact deterministic fixes after sorted budget.
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": (
                '@import "pywind";\n'
                "@theme { --color-brand: #0b6680; }\n"
                '@source inline("{a,b}{c,d}{e,f}{g,h}{i,j}{k,l}{m,n}{o,p}'
                '{q,r}{s,t}{u,v}{w,x}{y,z}");\n'
            ),
            "templates/a.html": '<div class="flex bg-[--brand] zzzz-bg-[--brand]">ok</div>\n',
        },
        build=False,
    )
    t0 = time.monotonic()
    rep = diagnose_project(cfg)
    elapsed = time.monotonic() - t0
    if sys.gettrace() is None:
        assert elapsed < 5.0
    by_tok = {i.token: i for i in rep.issues if i.code == "unknown-class"}
    # Exact deterministic fix runs even when the unknown set exceeds the fuzzy budget.
    assert by_tok["bg-[--brand]"].suggestion == "bg-(--brand)"
    assert by_tok["zzzz-bg-[--brand]"].suggestion is None


def test_doctor_d2_raw_arbitrary_comma_and_position_roots(tmp_path: Path) -> None:
    from pywind import doctor as doctor_mod

    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": (
                '<div class="grid-cols-[1fr_2fr,3fr] grid-cols-[1fr\\_2fr,3fr] '
                "bg-position-[left_top,right_bottom] mask-position-[top,bottom] "
                'grid-cols-[length:1fr_2fr,3fr]">x</div>\n'
            ),
        },
    )
    rep = diagnose_project(cfg, strict=True)
    commas = {i.token: i.suggestion for i in rep.issues if i.code == "arbitrary-comma-v3"}
    assert commas == {
        "grid-cols-[1fr_2fr,3fr]": "grid-cols-[1fr_2fr_3fr]",
        r"grid-cols-[1fr\_2fr,3fr]": r"grid-cols-[1fr\_2fr_3fr]",
        "grid-cols-[length:1fr_2fr,3fr]": "grid-cols-[length:1fr_2fr_3fr]",
    }
    assert "bg-position-[left_top,right_bottom]" not in commas
    assert "mask-position-[top,bottom]" not in commas

    # Escaped quote inside transition-[...] does not break quote tracking.
    from pywind.utilities.parser import ParsedCandidate

    parsed_q = ParsedCandidate(
        raw=r"transition-[opacity,'a\',b',transform]",
        variants=(),
        base=r"transition-[opacity,'a\',b',transform]",
        stem=r"transition-[opacity,'a\',b',transform]",
        root="transition",
        value=r"[opacity,'a\',b',transform]",
        arbitrary_value=r"opacity,'a\',b',transform",
    )
    assert doctor_mod._is_transition_transform(parsed_q) is True
    assert doctor_mod._extract_raw_arbitrary_slice(parsed_q) == (
        "",
        r"opacity,'a\',b',transform",
    )


def test_doctor_d3_bang_variants_combined_aliases_and_prefixed_repairs(tmp_path: Path) -> None:
    # Unprefixed project.
    cfg = _make_built_project(
        tmp_path / "plain",
        {
            "styles/input.css": '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
            "templates/a.html": (
                '<div class="hover:!focus:p-4 dark:md:!hover:p-4 data-[open]:!hover:p-4 '
                "sm:!hover:flex dark:!md:p-4 tw:!md:p-4 hover:!hover:p-4 "
                "!hover:!p-4 !hover:bg-opacity-50 !hover:transform !hover:bg-[--brand] "
                "!hover:start-4 !foo:bar !hover:not-a-utility "
                '!start-4 !-start-4 !bg-gradient-to-r hover:!bg-gradient-to-r">x</div>\n'
            ),
        },
    )
    rep = diagnose_project(cfg, strict=True)
    rem = {i.token: i.suggestion for i in rep.issues if i.code == "removed-v3-utility"}
    assert rem["hover:!focus:p-4"] == "hover:focus:p-4!"
    assert rem["dark:md:!hover:p-4"] == "dark:md:hover:p-4!"
    assert rem["data-[open]:!hover:p-4"] == "data-[open]:hover:p-4!"
    assert rem["sm:!hover:flex"] == "sm:hover:flex!"
    assert rem["dark:!md:p-4"] == "dark:md:p-4!"
    assert rem["tw:!md:p-4"] is None
    assert rem["!hover:!p-4"] == "hover:p-4!"
    assert rem["!hover:bg-opacity-50"] is None
    assert rem["!hover:transform"] is None
    assert rem["!hover:bg-[--brand]"] == "hover:bg-(--brand)!"
    assert rem["!hover:start-4"] == "hover:inset-s-4!"
    assert rem["!foo:bar"] is None
    assert rem["!hover:not-a-utility"] is None
    assert "hover:!hover:p-4" in rem

    aliases = [(i.token, i.suggestion) for i in rep.issues if i.code == "deprecated-v3-alias"]
    assert ("!start-4", "inset-s-4!") in aliases
    assert ("!start-4", "start-4!") not in aliases
    assert ("!-start-4", "-inset-s-4!") in aliases
    assert ("!-start-4", "-start-4!") not in aliases
    assert ("!bg-gradient-to-r", "bg-linear-to-r!") in aliases
    assert ("!bg-gradient-to-r", "bg-gradient-to-r!") not in aliases
    assert ("hover:!bg-gradient-to-r", "hover:bg-linear-to-r!") in aliases
    assert ("hover:!bg-gradient-to-r", "hover:bg-gradient-to-r!") not in aliases

    # Prefixed project.
    cfg_p = _make_built_project(
        tmp_path / "pref",
        {
            "styles/input.css": '@import "pywind" prefix(tw);\n',
            "templates/a.html": (
                '<div class="!tw:p-4 !tw:hover:p-4 hover:!tw:p-4 '
                'tw:hover:!hover:p-4 tw:hover:tw-flex tw:!start-4 !hover:p-4">x</div>\n'
            ),
        },
    )
    rep_p = diagnose_project(cfg_p, strict=True)
    rem_p = {i.token: i.suggestion for i in rep_p.issues if i.code == "removed-v3-utility"}
    assert rem_p["!tw:p-4"] == "tw:p-4!"
    assert rem_p["!tw:hover:p-4"] == "tw:hover:p-4!"
    assert rem_p["hover:!tw:p-4"] == "tw:hover:p-4!"
    assert "tw:hover:!hover:p-4" in rem_p
    assert "!hover:p-4" not in rem_p
    unk_p = {i.token: i.suggestion for i in rep_p.issues if i.code == "unknown-class"}
    assert unk_p["tw:hover:tw-flex"] == "tw:hover:flex"
    aliases_p = [(i.token, i.suggestion) for i in rep_p.issues if i.code == "deprecated-v3-alias"]
    assert ("tw:!start-4", "tw:inset-s-4!") in aliases_p
    assert ("tw:!start-4", "tw:start-4!") not in aliases_p


def test_doctor_d4_external_sourcemap_checks_and_relative_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_built_project(
        tmp_path,
        {"templates/a.html": '<div class="flex">ok</div>\n'},
        sourcemap=True,
    )
    assert diagnose_project(cfg, strict=True).exit_code == 0
    map_path = cfg.root / "static" / "app.css.map"

    # Missing external .map.
    map_path.unlink()
    rep_miss = diagnose_project(cfg, strict=True)
    assert rep_miss.missing_css is True
    assert rep_miss.exit_code == 1
    miss_issues = [i for i in rep_miss.issues if i.code == "missing-sourcemap"]
    assert len(miss_issues) == 1
    assert "static/app.css.map" in miss_issues[0].message
    assert str(cfg.root) not in miss_issues[0].message

    # Stale external .map.
    map_path.write_text("CORRUPT", encoding="utf-8")
    rep_stale = diagnose_project(cfg, strict=True)
    assert rep_stale.stale_css is True
    assert rep_stale.exit_code == 1
    stale_issues = [i for i in rep_stale.issues if i.code == "stale-sourcemap"]
    assert len(stale_issues) == 1
    assert "static/app.css.map" in stale_issues[0].message
    assert str(cfg.root) not in stale_issues[0].message

    # Directory external .map.
    map_path.unlink()
    map_path.mkdir()
    rep_dir = diagnose_project(cfg)
    assert rep_dir.exit_code == 1
    assert any(
        i.code == "output-error" and "directory" in i.message and "static/app.css.map" in i.message
        for i in rep_dir.issues
    )
    map_path.rmdir()

    # Unreadable external .map.
    map_path.write_text("{}", encoding="utf-8")
    real_open = os.open

    def _fail_map_open(path: str | bytes | os.PathLike[str], flags: int, mode: int = 0o777) -> int:
        if Path(os.fsdecode(path)) == map_path:
            raise PermissionError("map denied")
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", _fail_map_open)
    rep_err = diagnose_project(cfg)
    assert rep_err.exit_code == 1
    assert any(i.code == "output-error" and "map denied" in i.message for i in rep_err.issues)


def test_doctor_d5_scale_shifted_modifiers_and_d6_no_deprecated_root_leaks(
    tmp_path: Path,
) -> None:
    cases = {
        "shadow-sm/50": "shadow-xs/50",
        "shadow/50": "shadow-sm/50",
        "shadow-inner/50": "inset-shadow-sm/50",
        "drop-shadow-sm/50": "drop-shadow-xs/50",
        "drop-shadow/50": "drop-shadow-sm/50",
    }
    cfg = _make_built_project(
        tmp_path,
        {
            "templates/a.html": (
                f'<div class="{" ".join(cases.keys())} '
                'max-w-screen-3xl max-w-screen-m start-1a end-1a">x</div>\n'
            ),
        },
    )
    rep = diagnose_project(cfg, strict=True)
    shifted = {i.token: i.suggestion for i in rep.issues if i.code == "scale-shifted-v3-utility"}
    assert shifted == cases
    unknown = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
    for bad_tok in ("max-w-screen-3xl", "max-w-screen-m", "start-1a", "end-1a"):
        sugg = unknown[bad_tok]
        if sugg is not None:
            assert not sugg.startswith(("max-w-screen", "start-", "end-"))


def test_doctor_d7_input_errors_nested_directives_and_source_not_inline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Invalid UTF-8 input.css.
    cfg_utf8 = _make_built_project(
        tmp_path / "utf8",
        {"styles/input.css": b"\x80\x81\x82"},
        build=False,
    )
    rep_utf8 = diagnose_project(cfg_utf8)
    assert rep_utf8.exit_code == 1
    assert rep_utf8.issues[0].code == "input-error"
    assert str(cfg_utf8.root) not in rep_utf8.issues[0].message

    # Directory input.css.
    dirin_root = tmp_path / "dirin" / "proj"
    _write_files(dirin_root, {"templates/a.html": '<div class="flex">ok</div>\n'})
    (dirin_root / "styles").mkdir(parents=True, exist_ok=True)
    cfg_dir = PyWindConfig(
        root=dirin_root,
        input=dirin_root / "styles",
        output=dirin_root / "static" / "app.css",
        sources=("templates/**/*.html",),
    )
    rep_dir = diagnose_project(cfg_dir)
    assert rep_dir.exit_code == 1
    assert rep_dir.issues[0].code == "input-error"
    assert "Input CSS path is a directory: styles" in rep_dir.issues[0].message

    # Unreadable input.css OSError.
    cfg_os = _make_built_project(
        tmp_path / "oserr",
        {"templates/a.html": '<div class="flex">ok</div>\n'},
        build=False,
    )
    real_open = os.open

    def _fail_input_open(
        path: str | bytes | os.PathLike[str], flags: int, mode: int = 0o777
    ) -> int:
        if Path(os.fsdecode(path)) == cfg_os.input:
            raise PermissionError("in denied")
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", _fail_input_open)
    rep_os = diagnose_project(cfg_os)
    assert rep_os.exit_code == 1
    assert rep_os.issues[0].code == "input-error"
    monkeypatch.undo()

    # Nested @tailwind inside CSSRule and UtilityBlock (without double reporting),
    # plus @source not inline(...) blocking an unknown class from being flagged.
    cfg_nested = _make_built_project(
        tmp_path / "nested",
        {
            "styles/input.css": (
                '@import "pywind";\n'
                ".x { @tailwind base; }\n"
                "@utility foo { @tailwind components; }\n"
                '@source not inline("bogus-blocked");\n'
            ),
            "templates/a.html": '<div class="flex bogus-blocked">ok</div>\n',
        },
        build=False,
    )
    rep_nested = diagnose_project(cfg_nested)
    tw_issues = [i for i in rep_nested.issues if i.code == "removed-v3-directive"]
    assert {i.token for i in tw_issues} == {"@tailwind base", "@tailwind components"}
    assert len(tw_issues) == 2
    assert "bogus-blocked" not in {i.token for i in rep_nested.issues}


def test_doctor_d3_1_bang_with_all_scale_shifted_utilities(tmp_path: Path) -> None:
    from pywind import doctor as doctor_mod

    shifted_map = doctor_mod._SCALE_SHIFTED_UTILITIES
    assert len(shifted_map) == 13
    tokens: list[str] = []
    for util in shifted_map:
        tokens.extend((f"!{util}", f"!hover:{util}", f"hover:!{util}"))
    tokens.extend(("!shadow-sm/50", "hover:!shadow-sm/50", "!hover:shadow-sm/50"))
    html_lines = "\n".join(f'<div class="{tok}">x</div>' for tok in tokens) + "\n"
    cfg = _make_built_project(
        tmp_path / "plain",
        {"templates/a.html": html_lines},
        build=False,
    )
    rep = diagnose_project(cfg, strict=True)
    by_tok: dict[str, list[doctor_mod.DoctorIssue]] = {}
    for issue in rep.issues:
        if issue.token is not None:
            by_tok.setdefault(issue.token, []).append(issue)

    for util, (repl, _reason) in shifted_map.items():
        lead_issues = by_tok[f"!{util}"]
        assert len(lead_issues) == 1
        assert lead_issues[0].code == "scale-shifted-v3-utility"
        assert lead_issues[0].suggestion == f"{repl}!"

        hover_lead = by_tok[f"hover:!{util}"]
        assert len(hover_lead) == 1
        assert hover_lead[0].code == "scale-shifted-v3-utility"
        assert hover_lead[0].suggestion == f"hover:{repl}!"

        var_lead = by_tok[f"!hover:{util}"]
        assert len(var_lead) == 1
        assert var_lead[0].code == "removed-v3-utility"
        assert var_lead[0].suggestion == f"hover:{repl}!"

    assert by_tok["!shadow-sm/50"][0].suggestion == "shadow-xs/50!"
    assert len(by_tok["!shadow-sm/50"]) == 1
    assert by_tok["hover:!shadow-sm/50"][0].suggestion == "hover:shadow-xs/50!"
    assert len(by_tok["hover:!shadow-sm/50"]) == 1
    assert by_tok["!hover:shadow-sm/50"][0].suggestion == "hover:shadow-xs/50!"

    # Prefixed variant + scale-shifted combinations.
    cfg_p = _make_built_project(
        tmp_path / "pref",
        {
            "styles/input.css": '@import "pywind" prefix(tw);\n',
            "templates/a.html": (
                '<div class="!tw:hover:shadow-sm !tw:hover:shadow-sm/50 '
                'tw:!shadow-sm tw:hover:!shadow-sm/50">x</div>\n'
            ),
        },
        build=False,
    )
    rep_p = diagnose_project(cfg_p, strict=True)
    p_by_tok: dict[str, list[doctor_mod.DoctorIssue]] = {}
    for issue in rep_p.issues:
        if issue.token is not None:
            p_by_tok.setdefault(issue.token, []).append(issue)
    assert [i.suggestion for i in p_by_tok["!tw:hover:shadow-sm"]] == ["tw:hover:shadow-xs!"]
    assert [i.suggestion for i in p_by_tok["!tw:hover:shadow-sm/50"]] == ["tw:hover:shadow-xs/50!"]
    assert [i.suggestion for i in p_by_tok["tw:!shadow-sm"]] == ["tw:shadow-xs!"]
    assert [i.suggestion for i in p_by_tok["tw:hover:!shadow-sm/50"]] == ["tw:hover:shadow-xs/50!"]


def test_doctor_d3_2_prefix_legacy_dash_and_bang_var_combinations(tmp_path: Path) -> None:
    from pywind import doctor as doctor_mod

    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": (
                '@import "pywind" prefix(tw);\n'
                "@theme { --color-brand: #0b6680; }\n"
                "@utility tw-custom { color: red; }\n"
            ),
            "templates/a.html": (
                '<div class="!tw:hover:tw-flex tw:!hover:tw-flex '
                "tw:hover:tw-bg-[--brand] tw:hover:!tw-bg-[--brand]/50 "
                "tw-bg-[--brand] hover:tw-bg-[--brand] "
                "!hover:tw:p-4 tw:hover:!tw-flex "
                "!tw:hover:tw-bg-opacity-50 !tw:hover:tw-transform "
                "!hover:tw:bg-opacity-50 !tw:hover:tw-custom "
                'foo:tw:!hover:p-4">x</div>\n'
            ),
        },
        build=False,
    )
    rep = diagnose_project(cfg, strict=True)
    rem = {i.token: i for i in rep.issues if i.code == "removed-v3-utility"}
    assert rem["!tw:hover:tw-flex"].suggestion == "tw:hover:flex!"
    assert rem["tw:!hover:tw-flex"].suggestion == "tw:hover:flex!"
    assert rem["!hover:tw:p-4"].suggestion == "tw:hover:p-4!"
    assert rem["!tw:hover:tw-custom"].suggestion == "tw:hover:tw-custom!"
    assert rem["!tw:hover:tw-bg-opacity-50"].suggestion is None
    assert "opacity" in rem["!tw:hover:tw-bg-opacity-50"].message.lower()
    assert rem["!hover:tw:bg-opacity-50"].suggestion is None
    assert "opacity" in rem["!hover:tw:bg-opacity-50"].message.lower()
    assert rem["!tw:hover:tw-transform"].suggestion is None

    unk = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
    assert unk["tw:hover:tw-bg-[--brand]"] == "tw:hover:bg-(--brand)"
    assert unk["tw:hover:!tw-bg-[--brand]/50"] == "tw:hover:bg-(--brand)/50!"
    assert unk["tw-bg-[--brand]"] == "tw:bg-(--brand)"
    assert unk["hover:tw-bg-[--brand]"] == "tw:hover:bg-(--brand)"
    assert unk["tw:hover:!tw-flex"] == "tw:hover:flex!"
    assert unk["foo:tw:!hover:p-4"] is None
    assert (
        doctor_mod._check_removed_v3("foo:tw:!hover:p-4", prefix="tw", loc_path=None, loc_line=1)
        is None
    )


def test_doctor_d3_3_long_and_hyphen_heavy_tokens_do_not_starve_fuzzy_budget(
    tmp_path: Path,
) -> None:
    long_tokens = [f"a{i:03d}{'x' * 81}" for i in range(255)]
    hyphen_tokens = [f"b{i:03d}-c-d-e-f-g-h-i-j-k" for i in range(255)]
    inline_str = " ".join(long_tokens + hyphen_tokens + [f"hovr:{'z' * 85}"])
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": f'@import "pywind";\n@source inline("{inline_str}");\n',
            "templates/a.html": '<div class="flx zz-flx zzzz-flx">x</div>\n',
        },
        build=False,
    )
    rep = diagnose_project(cfg)
    unk = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
    assert unk["flx"] == "flex"
    assert unk[f"hovr:{'z' * 85}"] is None


def test_doctor_custom_external_sourcemap_path(tmp_path: Path) -> None:
    cfg = _make_built_project(
        tmp_path,
        {"templates/a.html": '<div class="flex">ok</div>\n'},
        sourcemap=Path("maps/custom.map"),
    )
    assert diagnose_project(cfg, strict=True).exit_code == 0
    (cfg.root / "maps" / "custom.map").unlink()
    rep = diagnose_project(cfg, strict=True)
    assert rep.missing_css is True
    assert any(i.code == "missing-sourcemap" and "maps/custom.map" in i.message for i in rep.issues)


def test_doctor_d4_1_prefix_bang_and_legacy_modernization_combos(tmp_path: Path) -> None:
    expected = {
        "!flex": "tw:flex!",
        "!tw-brand": "tw:tw-brand!",
        "tw:hover:!tw-shadow-sm": "tw:hover:shadow-xs!",
        "tw:hover:tw-shadow-sm": "tw:hover:shadow-xs",
        "!tw-shadow-sm": "tw:shadow-xs!",
        "tw:!tw-shadow-sm": "tw:shadow-xs!",
        "tw-shadow-sm": "tw:shadow-xs",
        "tw:hover:tw-start-4": "tw:hover:inset-s-4",
        "tw:hover:!tw-start-4": "tw:hover:inset-s-4!",
        "!tw-start-4": "tw:inset-s-4!",
        "tw:!tw-start-4": "tw:inset-s-4!",
        "tw-start-4": "tw:inset-s-4",
        "tw:hover:tw-overflow-ellipsis": "tw:hover:text-ellipsis",
        "tw:hover:tw-bg-gradient-to-r": "tw:hover:bg-linear-to-r",
    }
    html = " ".join(expected.keys())
    cfg = _make_built_project(
        tmp_path / "d4_1",
        {
            "styles/input.css": (
                '@import "pywind" prefix(tw);\n@utility tw-brand { color: red; }\n'
            ),
            "templates/a.html": f'<div class="{html}">x</div>\n',
        },
        build=False,
    )
    rep = diagnose_project(cfg, strict=True)
    unk = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
    for tok, want in expected.items():
        assert unk[tok] == want

    # Re-auditing every suggested token produces zero alias/shift/removed/unknown issues.
    re_cfg = _make_built_project(
        tmp_path / "d4_1_reaudit",
        {
            "styles/input.css": (
                '@import "pywind" prefix(tw);\n@utility tw-brand { color: red; }\n'
            ),
            "templates/a.html": f'<div class="{" ".join(expected.values())}">x</div>\n',
        },
        build=False,
    )
    re_rep = diagnose_project(re_cfg, strict=True)
    bad = [
        i
        for i in re_rep.issues
        if i.code
        in (
            "deprecated-v3-alias",
            "scale-shifted-v3-utility",
            "removed-v3-utility",
            "unknown-class",
        )
    ]
    assert bad == []


def test_doctor_d4_2_variant_budget_guard_and_cached_variant_reuse(tmp_path: Path) -> None:
    from pywind import doctor as doctor_mod

    hyphen_variants = [f"a{i:03d}-b-c-d-e-f-g-h-i-j:flex" for i in range(255)]
    long_variants = [f"a{i:03d}{'x' * 81}:flex" for i in range(255)]
    w_long = "hovr:w-[calc(" + "+".join(["1px"] * 23) + ")]"
    h_long = "hovr:h-[calc(" + "+".join(["1px"] * 23) + ")]"
    want_w = "hover:" + w_long[5:]
    want_h = "hover:" + h_long[5:]

    tokens = hyphen_variants + long_variants + ["bg-tael-700", "flx", "zzzqqq:flx", w_long, h_long]
    cfg = _make_built_project(
        tmp_path,
        {
            "styles/input.css": f'@import "pywind";\n@source inline("{" ".join(tokens)}");\n',
            "templates/a.html": '<div class="zzzqqq:flex">x</div>\n',
        },
        build=False,
    )
    rep = diagnose_project(cfg)
    unk = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
    assert unk["bg-tael-700"] == "bg-teal-700"
    assert unk["flx"] == "flex"
    assert unk["zzzqqq:flx"] is None
    assert unk[w_long] == want_w
    assert unk[h_long] == want_h

    # Direct check: cached positive variant fix succeeds even with fuzzy_budget == [0].
    theme = doctor_mod.Theme.defaults()
    reg = doctor_mod.VariantRegistry(theme)
    sugg = doctor_mod._suggest_candidate(
        "hovr:flex",
        theme=theme,
        registry=reg,
        custom_utilities={},
        custom_variants={},
        static_vocab=("flex",),
        functional_vocab=(),
        variant_vocab=("hover",),
        variant_memo={"hovr": "hover"},
        fuzzy_budget=[0],
    )
    assert sugg == "hover:flex"


def test_doctor_i5_invalid_complex_variants_do_not_starve_fuzzy_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pywind import doctor as doctor_mod

    invalid_slash = [f"a{i:03d}/foo:flex" for i in range(255)]
    invalid_bracket = [f"a{i:03d}[bar]:flex" for i in range(255)]
    invalid_paren = [f"a{i:03d}(bar):flex" for i in range(255)]
    invalid_long = [f"a{i:03d}{'x' * 200}[bar]:flex" for i in range(255)]
    valid_complex_typos = [
        "group-hover/card:flx",
        "data-[open]:flx",
        "aria-[expanded=true]:flx",
        "[&_p]:flx",
    ]
    for label, flood in (
        ("slash", invalid_slash),
        ("bracket", invalid_bracket),
        ("paren", invalid_paren),
        ("long", invalid_long),
    ):
        tokens = flood + valid_complex_typos + ["bg-tael-700", "flx", "a000[bar]:flx"]
        cfg = _make_built_project(
            tmp_path / f"i5_{label}",
            {
                "styles/input.css": f'@import "pywind";\n@source inline("{" ".join(tokens)}");\n',
                "templates/a.html": '<div class="flex">x</div>\n',
            },
            build=False,
        )
        rep = diagnose_project(cfg)
        unk = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
        assert unk["bg-tael-700"] == "bg-teal-700"
        assert unk["flx"] == "flex"
        assert unk["group-hover/card:flx"] == "group-hover/card:flex"
        assert unk["data-[open]:flx"] == "data-[open]:flex"
        assert unk["aria-[expanded=true]:flx"] == "aria-[expanded=true]:flex"
        assert unk["[&_p]:flx"] == "[&_p]:flex"
        assert unk["a000[bar]:flx"] is None

    # Repeated complex variant uses variant_valid_memo; CompileError fails closed cleanly.
    theme = doctor_mod.Theme.defaults()
    reg = doctor_mod.VariantRegistry(theme)
    valid_memo: dict[str, bool] = {}
    assert doctor_mod._is_resolvable_complex_variant("group-hover/card", reg, valid_memo) is True
    assert doctor_mod._is_resolvable_complex_variant("group-hover/card", reg, valid_memo) is True
    assert valid_memo["group-hover/card"] is True
    assert doctor_mod._is_resolvable_complex_variant("a000[bar]", reg, valid_memo) is False
    assert valid_memo["a000[bar]"] is False

    def _boom(_variant: str) -> None:
        raise doctor_mod.CompileError("boom")

    monkeypatch.setattr(reg, "resolve", _boom)
    assert doctor_mod._is_resolvable_complex_variant("group-bad/x", reg, valid_memo) is False


def test_doctor_i5_legacy_bang_relocation_and_custom_prefixed_utility(tmp_path: Path) -> None:
    expected = {
        "tw-!flex": "tw:flex!",
        "tw:hover:tw-!flex": "tw:hover:flex!",
        "!tw-flex": "tw:tw-flex!",
        "tw-flex": "tw:tw-flex",
        "!tw-brand": "tw:tw-brand!",
        "tw-brand": "tw:tw-brand",
        "!tw-pill-sm": "tw:tw-pill-sm!",
        "!tw-cssvar-[--my-val]": "tw:tw-cssvar-(--my-val)!",
    }
    html = " ".join(expected.keys()) + " tw:!tw-flex tw:!tw-brand !tw-!flex !tw-flex!"
    css = (
        '@import "pywind" prefix(tw);\n'
        "@utility tw-flex { color: red; }\n"
        "@utility tw-brand { color: blue; }\n"
        "@utility brand { color: green; }\n"
        "@utility tw-pill-* { border-radius: 999px; }\n"
        "@utility tw-cssvar-* { color: --value([any]); }\n"
    )
    cfg = _make_built_project(
        tmp_path / "i5_prefix",
        {
            "styles/input.css": css,
            "templates/a.html": f'<div class="{html}">x</div>\n',
        },
        build=False,
    )
    rep = diagnose_project(cfg, strict=True)
    unk = {i.token: i.suggestion for i in rep.issues if i.code == "unknown-class"}
    for tok, want in expected.items():
        assert unk[tok] == want
    assert unk["!tw-!flex"] is None

    # Valid tw:!tw-* tokens emit deprecated-v3-alias with matching literal custom name.
    dep = {i.token: i.suggestion for i in rep.issues if i.code == "deprecated-v3-alias"}
    assert dep["tw:!tw-flex"] == "tw:tw-flex!"
    assert dep["tw:!tw-brand"] == "tw:tw-brand!"

    # Re-auditing the suggested tokens is clean of unknown/deprecated/removed/shifted issues.
    re_cfg = _make_built_project(
        tmp_path / "i5_prefix_reaudit",
        {
            "styles/input.css": css,
            "templates/a.html": f'<div class="{" ".join(expected.values())}">x</div>\n',
        },
        build=False,
    )
    re_rep = diagnose_project(re_cfg, strict=True)
    bad = [
        i
        for i in re_rep.issues
        if i.code
        in (
            "deprecated-v3-alias",
            "scale-shifted-v3-utility",
            "removed-v3-utility",
            "unknown-class",
        )
    ]
    assert bad == []


def test_doctor_fifo_paths_and_invalid_cache_dir(tmp_path: Path) -> None:
    if hasattr(os, "mkfifo"):
        # FIFO output CSS must fail fast with output-error (no hang).
        out_cfg = _make_built_project(
            tmp_path / "fifo_out",
            {"templates/a.html": '<div class="flex">ok</div>\n'},
            build=False,
        )
        assert out_cfg.output is not None
        out_cfg.output.parent.mkdir(parents=True, exist_ok=True)
        os.mkfifo(out_cfg.output)
        rep_out = diagnose_project(out_cfg, strict=True)
        assert rep_out.exit_code == 1
        assert any(
            i.code == "output-error" and "not a regular file" in i.message for i in rep_out.issues
        )

        # FIFO sourcemap must fail fast with output-error (no hang).
        map_cfg = _make_built_project(
            tmp_path / "fifo_map",
            {"templates/a.html": '<div class="flex">ok</div>\n'},
            sourcemap=True,
            build=True,
        )
        assert map_cfg.output is not None
        map_path = map_cfg.output.with_name(f"{map_cfg.output.name}.map")
        map_path.unlink()
        os.mkfifo(map_path)
        rep_map = diagnose_project(map_cfg, strict=True)
        assert rep_map.exit_code == 1
        assert any(
            i.code == "output-error" and "not a regular file" in i.message for i in rep_map.issues
        )

        # FIFO input CSS must fail fast with input-error (no hang).
        in_cfg = _make_built_project(
            tmp_path / "fifo_in",
            {"templates/a.html": '<div class="flex">ok</div>\n'},
            build=False,
        )
        assert in_cfg.input is not None
        in_cfg.input.unlink()
        os.mkfifo(in_cfg.input)
        rep_in = diagnose_project(in_cfg, strict=True)
        assert rep_in.exit_code == 1
        assert any(
            i.code == "input-error" and "not a regular file" in i.message for i in rep_in.issues
        )
        assert str(in_cfg.root) not in rep_in.issues[0].message

    # Non-directory cache_dir and ancestor-is-file cache_dir raise ConfigError.
    cache_cfg = _make_built_project(
        tmp_path / "bad_cache",
        {"templates/a.html": '<div class="flex">ok</div>\n', "cfile": "not a dir"},
        cache_dir="cfile",
        build=False,
    )
    with pytest.raises(ConfigError, match="Cache directory path is not a directory"):
        diagnose_project(cache_cfg)

    anc_cfg = _make_built_project(
        tmp_path / "anc_cache",
        {"templates/a.html": '<div class="flex">ok</div>\n', "blocker": "file"},
        cache_dir="blocker/sub",
        build=False,
    )
    with pytest.raises(ConfigError, match="Cache directory path is not a directory"):
        diagnose_project(anc_cfg)


def test_doctor_output_and_map_oserror_sanitizes_abs_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno

    from pywind import doctor as doctor_mod

    # Real NotADirectoryError on output CSS and source map must not leak absolute host paths.
    blk_out_cfg = _make_built_project(
        tmp_path / "blk_out",
        {"templates/a.html": '<div class="flex">ok</div>\n', "blocker": "file"},
        output_rel="blocker/out.css",
        build=False,
    )
    rep_blk_out = diagnose_project(blk_out_cfg, strict=True)
    assert rep_blk_out.exit_code == 1
    out_errs = [i for i in rep_blk_out.issues if i.code == "output-error"]
    assert out_errs
    assert str(blk_out_cfg.root) not in out_errs[0].message
    assert "blocker/out.css" in out_errs[0].message

    blk_map_cfg = _make_built_project(
        tmp_path / "blk_map",
        {"templates/a.html": '<div class="flex">ok</div>\n', "blocker": "file"},
        output_rel="static/app.css",
        sourcemap="blocker/out.map",
        build=False,
    )
    rep_blk_map = diagnose_project(blk_map_cfg, strict=True)
    assert rep_blk_map.exit_code == 1
    map_errs = [i for i in rep_blk_map.issues if i.code == "output-error"]
    assert map_errs
    assert str(blk_map_cfg.root) not in map_errs[0].message
    assert "blocker/out.map" in map_errs[0].message

    # PermissionError embedding the full resolved path must be sanitized (even if running as root).
    perm_cfg = _make_built_project(
        tmp_path / "perm_out",
        {"templates/a.html": '<div class="flex">ok</div>\n'},
        sourcemap=True,
        build=True,
    )
    assert perm_cfg.output is not None
    perm_map = perm_cfg.output.with_name(f"{perm_cfg.output.name}.map")

    def _deny_both(path: Path, *, label: str) -> bytes:
        raise PermissionError(errno.EACCES, "Permission denied", str(path))

    monkeypatch.setattr(doctor_mod, "_read_bytes_safe", _deny_both)
    rep_perm = diagnose_project(perm_cfg, strict=True)
    assert rep_perm.exit_code == 1
    perm_errs = [i for i in rep_perm.issues if i.code == "output-error"]
    assert len(perm_errs) == 2
    for issue in perm_errs:
        assert str(perm_cfg.root) not in issue.message
        assert str(perm_cfg.output) not in issue.message
        assert str(perm_map) not in issue.message
    assert any("static/app.css" in i.message for i in perm_errs)
    assert any("static/app.css.map" in i.message for i in perm_errs)
