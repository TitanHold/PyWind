"""Unit tests for pywind.scanner: path safety, globs, lexers, Python AST & dynamic gaps."""

from __future__ import annotations

import errno
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any

import pytest

import pywind.scanner as scanner_mod
from pywind.cache import CandidateCache, FileScanResult, compute_blake2b
from pywind.errors import ConfigError
from pywind.scanner import (
    _expand_braces,
    _is_valid_candidate_token,
    extract_candidates_from_text,
    infer_source_kind,
    resolve_source_path,
    scan_sources,
)


class _BadPathLike:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def __fspath__(self) -> str:
        raise self._exc


class _BytesPathLike:
    def __fspath__(self) -> bytes:
        return b"templates"


# ---------------------------------------------------------------------------
# 1. resolve_source_path, brace expansion & R3-2/R3-3 glob security
# ---------------------------------------------------------------------------


def test_resolve_source_path_valid_and_invalid(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    styles = root / "styles"
    templates = root / "templates"
    styles.mkdir(parents=True)
    templates.mkdir(parents=True)
    outside.mkdir()

    assert resolve_source_path(styles, "../templates", root) == templates.resolve()
    assert resolve_source_path(Path("styles"), "../templates", root) == templates.resolve()
    assert resolve_source_path(styles, templates, root) == templates.resolve()

    for bad_target in (
        "../../outside",
        str(outside),
        "C:\\Windows\\System32",
        "C:..\\out",
        "\\\\server\\share\\file",
        "..\\outside",
        "\\etc\\passwd",
        "",
        "   ",
        "a\x00b",
        _BytesPathLike(),
        _BadPathLike(ValueError("bad")),
    ):
        with pytest.raises(ConfigError):
            resolve_source_path(styles, bad_target, root)  # type: ignore[arg-type]

    link = root / "evil_link"
    link.symlink_to(outside)
    with pytest.raises(ConfigError):
        resolve_source_path(styles, "../evil_link", root)

    loop_a = root / "loop_a"
    loop_b = root / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ConfigError):
        resolve_source_path(root, "loop_a", root)


def test_brace_expansion_and_r3_3_security() -> None:
    assert _expand_braces("src/**/*.{html,jinja,j2}") == [
        "src/**/*.html",
        "src/**/*.jinja",
        "src/**/*.j2",
    ]
    assert _expand_braces("{,sub/}*.html") == ["*.html", "sub/*.html"]
    assert _expand_braces("{hover:,}bg-red") == ["hover:bg-red", "bg-red"]
    assert _expand_braces("src/{a,b/{c,d}}.{html,j2}") == [
        "src/a.html",
        "src/a.j2",
        "src/b/c.html",
        "src/b/c.j2",
        "src/b/d.html",
        "src/b/d.j2",
    ]
    assert _expand_braces("{foo}") == ["{foo}"]
    assert _expand_braces("{{a,b}}") == ["{a}", "{b}"]
    assert _expand_braces("{{a,b},c}") == ["a", "b", "c"]
    assert _expand_braces("templates/{a,b") == ["templates/{a,b"]

    # Combinatorial & length guards.
    with pytest.raises(ConfigError):
        _expand_braces("{a,b}" * 12)
    with pytest.raises(ConfigError):
        _expand_braces("{" * 40)
    with pytest.raises(ConfigError):
        _expand_braces("{" * 50_000)
    with pytest.raises(ConfigError):
        _expand_braces("a" * 5000)


def test_r3_2_r3_3_and_traversal_rejected_in_scan_sources(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    (root / "templates").mkdir(parents=True)
    (root / "templates" / "ok.html").write_text('<div class="flex"></div>', encoding="utf-8")

    # R3-3: ignoring '[' lets comma-separated brace traversal expand and fail closed.
    for pat in (
        "templates/{a[b,../c}",
        "../outside/*.html",
        str(tmp_path / "outside" / "*.html"),
        "C:\\templates\\*.html",
        "\\\\server\\share\\*.html",
        "..\\templates\\*.html",
        "\\etc\\*.html",
        "",
        "   ",
    ):
        with pytest.raises(ConfigError):
            scan_sources([pat], root=root)

    # Comma-less bracket+brace patterns stay literal (no traversal, 0 matches outside root).
    for pat in ("templates/{a[b}/c,../d}", "templates/{a[},../b}"):
        res_lit = scan_sources([pat], root=root)
        assert res_lit.files_scanned == 0
        assert res_lit.candidates == frozenset()

    # R3-2: reversed/empty range before '!' never falsely matches '..' or dot files.
    for pat in (
        "templates/[z-a!]*",
        "templates/[a-0!]*",
        "templates/[]-.!]*",
        "templates/[0-.!]*",
    ):
        res = scan_sources([pat], root=root)
        assert res.files_scanned == 0
        assert res.candidates == frozenset()


def test_glob_matching_brackets_dstar_redos_and_excludes(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    files = {
        "index.html": '<div class="p-1"></div>',
        "templates/a.html": '<div class="p-2"></div>',
        "templates/sub/deep/b.jinja": '<div class="p-3"></div>',
        "templates/.hidden.html": '<div class="p-4"></div>',
        "templates/a:b.html": '<div class="p-5"></div>',
        "templates/drop.css": ".x { color: red; }",
        "templates/skip_me/z.html": '<div class="p-6"></div>',
        "templates/file1.txt": 'class="p-7"',
        "templates/file].txt": 'class="p-8"',
        "node_modules/pkg/index.html": '<div class="p-99"></div>',
        ".pywind_cache/candidates.json": '{"class":"p-98"}',
    }
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    # ** matches 0, 1, and multiple directories; dotfiles included; skip dirs excluded.
    res = scan_sources(
        ["**/*.{html,jinja}", "templates/**"],
        root=root,
        exclude=["templates/skip_me", "templates/drop.css"],
    )
    assert "p-1" in res.candidates
    assert "p-2" in res.candidates
    assert "p-3" in res.candidates
    assert "p-4" in res.candidates
    assert "p-5" in res.candidates
    assert "p-6" not in res.candidates
    assert "p-99" not in res.candidates
    assert "p-98" not in res.candidates
    assert list(res.file_results) == sorted(res.file_results)

    # Bare directory filters to default extensions (ignores .css).
    res_dir = scan_sources(["templates/"], root=root, exclude=["templates/skip_me"])
    assert "templates/drop.css" not in res_dir.file_results
    assert "p-2" in res_dir.candidates

    # Missing directory/pattern yields empty result without error.
    assert scan_sources(["nonexistent/**/*.html"], root=root).files_scanned == 0

    # Leading ']' and negation brackets.
    assert "p-8" in scan_sources(["templates/file[]].txt"], root=root).candidates
    assert "p-7" in scan_sources(["templates/file[0-9].txt"], root=root).candidates
    assert "p-8" not in scan_sources(["templates/file[!]].txt"], root=root).candidates

    # Absolute pattern inside root works.
    abs_res = scan_sources([str(root / "templates" / "a.html")], root=root)
    assert abs_res.candidates == frozenset({"p-2"})

    # ReDoS immunity test.
    evil = root / ("a" * 100)
    evil.write_text('class="flex"', encoding="utf-8")
    t0 = time.perf_counter()
    assert scan_sources(["*a*a*a*a*a*a*a*a*a*a*b"], root=root).files_scanned == 0
    assert (time.perf_counter() - t0) < 0.5


def test_symlinks_binary_utf8_bom_and_oversized_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    tpl = root / "templates"
    tpl.mkdir(parents=True)
    outside.mkdir()

    secret = outside / "secret.html"
    secret.write_text('<div class="bg-red-500"></div>', encoding="utf-8")
    real = tpl / "real.html"
    real.write_text(
        '\ufeff<div class="flex">\r\n  <span class="p-4"></span>\r\n</div>', encoding="utf-8"
    )

    # Binary null bytes (early & past 8192), invalid UTF-8, broken internal symlink.
    (tpl / "bin1.html").write_bytes(b"class='x'\x00rest")
    (tpl / "bin2.html").write_bytes(b"a" * 9000 + b"\x00class='y'")
    (tpl / "bad_utf8.html").write_bytes(b"\xff\xfe\xfd")
    (tpl / "broken.html").symlink_to(tpl / "missing.html")
    # Valid internal symlink deduplicates to real.html.
    (tpl / "alias.html").symlink_to(real)
    # Dir symlink pointing outside is not descended by followlinks=False.
    (tpl / "ext_dir").symlink_to(outside)

    res = scan_sources(["templates/**/*.html"], root=root)
    assert res.candidates == frozenset({"flex", "p-4"})
    assert list(res.file_results) == ["templates/real.html"]

    # File symlink escaping root raises ConfigError.
    (tpl / "leak.html").symlink_to(secret)
    with pytest.raises(ConfigError):
        scan_sources(["templates/**/*.html"], root=root)
    (tpl / "leak.html").unlink()

    # Self-loop file symlink raises ConfigError cleanly.
    loop = tpl / "loop.html"
    loop.symlink_to(loop)
    with pytest.raises(ConfigError):
        scan_sources(["templates/**/*.html"], root=root)
    loop.unlink()

    # Oversized file skipped.
    monkeypatch.setattr(scanner_mod, "_MAX_FILE_BYTES", 8)
    big = scan_sources(["templates/real.html"], root=root)
    assert big.files_scanned == 0


# ---------------------------------------------------------------------------
# 2. Cache integration (stat hit, digest hit, cross-path digest hit, invalidation)
# ---------------------------------------------------------------------------


def test_scan_sources_cache_stat_digest_and_cross_path_hits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    tpl = root / "templates"
    tpl.mkdir(parents=True)
    f1 = tpl / "a.html"
    f2 = tpl / "b.html"
    content = '<div class="flex bg-{{ color }}-500 p-4"></div>'
    f1.write_text(content, encoding="utf-8")

    cache = CandidateCache(".pywind_cache", root=root)
    # Cold scan.
    r1 = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert r1.files_scanned == 1
    assert r1.files_cached == 0
    assert r1.candidates == frozenset({"flex", "p-4"})
    assert len(r1.dynamic_findings) == 1
    assert cache.cache_path is not None
    assert not cache.cache_path.exists()  # scan_sources does NOT call cache.save()

    # Warm stat hit: spy ensures extract_candidates_from_text is NOT called.
    calls: list[Path | None] = []
    orig_extract = scanner_mod.extract_candidates_from_text

    def _spy(text: str, *, path: Path | None = None, kind: str = "html") -> Any:
        calls.append(path)
        return orig_extract(text, path=path, kind=kind)

    monkeypatch.setattr(scanner_mod, "extract_candidates_from_text", _spy)
    r2 = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert r2.files_scanned == 0
    assert r2.files_cached == 1
    assert calls == []

    # Touch file (new mtime, identical content) -> digest hit refreshes metadata.
    st = f1.stat()
    os.utime(f1, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    r3 = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert r3.files_scanned == 0
    assert r3.files_cached == 1
    assert calls == []

    # Next scan hits fast stat path again.
    r4 = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert r4.files_scanned == 0
    assert r4.files_cached == 1

    # Identical copied file hits cross-path digest cache and rewrites all .path fields.
    f2.write_text(content, encoding="utf-8")
    r5 = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert r5.files_scanned == 0
    assert r5.files_cached == 2
    assert calls == []
    res_b = r5.file_results["templates/b.html"]
    assert res_b.path == f2.resolve()
    assert all(e.path == f2.resolve() for e in res_b.elements)
    assert all(f.path == f2.resolve() for f in res_b.dynamic_findings)

    # Edit f1 (same size) -> only f1 re-scanned.
    f1.write_text('<div class="grid bg-{{ color }}-500 p-4"></div>', encoding="utf-8")
    r6 = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert r6.files_scanned == 1
    assert r6.files_cached == 1
    assert calls == [f1.resolve()]


# ---------------------------------------------------------------------------
# 3. extract_candidates_from_text contract & infer_source_kind
# ---------------------------------------------------------------------------


def test_extract_contract_and_infer_source_kind() -> None:
    assert infer_source_kind(Path("a.py")) == "py"
    assert infer_source_kind(Path("a.pyi")) == "py"
    assert infer_source_kind(Path("a.jinja")) == "jinja"
    assert infer_source_kind(Path("a.j2")) == "jinja"
    assert infer_source_kind(Path("a.md")) == "md"
    assert infer_source_kind(Path("a.mdx")) == "mdx"
    assert infer_source_kind(Path("a.svg")) == "svg"
    assert infer_source_kind(Path("a.xml")) == "xml"
    assert infer_source_kind(Path("a.txt")) == "txt"
    assert infer_source_kind(Path("a.html")) == "html"
    assert infer_source_kind(Path("a.tpl")) == "html"

    # Explicit kind="html" MUST NOT be overridden by .py path suffix.
    res = extract_candidates_from_text(
        '<div class="flex p-4"></div>', path=Path("foo.py"), kind="html"
    )
    assert res.candidates == frozenset({"flex", "p-4"})
    assert res.mtime_ns == 0
    assert res.size == len(b'<div class="flex p-4"></div>')
    assert res.blake2b == compute_blake2b(b'<div class="flex p-4"></div>')

    with pytest.raises(ValueError, match="Unsupported source kind"):
        extract_candidates_from_text("", kind="cobol")


# ---------------------------------------------------------------------------
# 4. HTML / Jinja / SVG / XML lexer
# ---------------------------------------------------------------------------


def test_html_jinja_comments_raw_text_entities_and_attrs() -> None:
    html_src = """<!DOCTYPE html>
<!-- <div class="bg-red-900"></div> -->
{# <div class="bg-red-800"></div> #}
<script>const x = '<div class="bg-red-700"></scriptfoo>';</script>
<STYLE>div { /* class="bg-red-600" */ }</STYLE>
<template><div class="grid gap-2"></div></template>
<div class=flex></div>
<div class=w-1/2></div>
<div class='p-4 after:content-[&quot;hi&quot;]'></div>
<div class="{{ "bg-teal-700" if x > 0 else "bg-rose-700" }}"></div>
<div {% if active %}class="text-white"{% else %}class="text-slate-900"{% endif %}></div>
<div class="p-6 {% if ok %}bg-emerald-700{% else %}bg-amber-600{% endif %}"></div>
<div class="p-2 {{ extra }}"></div>
<div class="card {{ title | default('text-xs') | replace('700', '800') }}"></div>
<div class="bg-slate-100 {{ tw_merge('p-2 p-4', extra) }}"></div>
{{ tw_merge("px-2 px-4", extra) }}
{{ tw("py-2 py-4") }}
{{ button("Save", class="rounded-lg bg-teal-700") }}
{{ "Dashboard" }}
{% raw %}<div class="bg-red-500"></div>{% endraw %}
"""
    res = extract_candidates_from_text(html_src, kind="jinja")
    for expected in (
        "grid",
        "gap-2",
        "flex",
        "w-1/2",
        "p-4",
        'after:content-["hi"]',
        "bg-teal-700",
        "bg-rose-700",
        "text-white",
        "text-slate-900",
        "p-6",
        "bg-emerald-700",
        "bg-amber-600",
        "p-2",
        "card",
        "text-xs",
        "bg-slate-100",
        "px-2",
        "px-4",
        "py-2",
        "py-4",
        "rounded-lg",
    ):
        assert expected in res.candidates, f"missing {expected}"
    for excluded in (
        "bg-red-900",
        "bg-red-800",
        "bg-red-700",
        "bg-red-600",
        "bg-red-500",
        "700",
        "800",
        "extra",
        "Dashboard",
    ):
        assert excluded not in res.candidates, f"unexpected {excluded}"
    assert res.dynamic_findings == ()
    # tw_merge NEVER emits ElementClasses (even inside Jinja class=).
    for elem in res.elements:
        assert "px-2" not in elem.classes
        assert "px-4" not in elem.classes
        assert elem.source_kind != "tw_merge"
    # Whole-branch isolation: bg-emerald-700 and bg-amber-600 are in separate ElementClasses.
    assert not any(
        "bg-emerald-700" in e.classes and "bg-amber-600" in e.classes for e in res.elements
    )


def test_jinja_dynamic_interpolation_and_bound_classes() -> None:
    src = """
<div class="p-4 bg-{{ color }}-500 text-white"></div>
<div class="bg-{{ a }}-{{ b }}-500 rounded"></div>
<div class="{{ prefix }}-500 mt-2"></div>
<div class="bg-{% if ok %}emerald{% else %}rose{% endif %}-700 flex"></div>
<div class="{{ 'bg-' ~ color ~ '-500' }}"></div>
<div class="{{ 'bg-%s-500' | format(color) }}"></div>
<div class="{{ 'bg-{}-500'.format(color) }}"></div>
<div :class="{ 'bg-teal-700': status === 'error', 'bg-slate-200': !active }"></div>
<div x-bind:class="[ok ? 'border-emerald-500' : 'border-rose-500', `p-4 bg-${color}-500`]"></div>
<div v-bind:class="`gap-2 ${active ? 'font-bold' : 'font-normal'}`"></div>
<div :class="'bg-' + color + '-500'"></div>
"""
    res = extract_candidates_from_text(src, kind="html")
    for expected in (
        "p-4",
        "text-white",
        "rounded",
        "mt-2",
        "flex",
        "bg-teal-700",
        "bg-slate-200",
        "border-emerald-500",
        "border-rose-500",
        "gap-2",
        "font-bold",
        "font-normal",
    ):
        assert expected in res.candidates, f"missing {expected}"
    for broken in ("bg-", "-500", "emerald", "rose", "error", "active", "status"):
        assert broken not in res.candidates, f"unexpected {broken}"
    assert len(res.dynamic_findings) >= 9


def test_svg_xml_and_adversarial_unclosed_markup() -> None:
    svg = (
        '<?xml version="1.0"?>\n'
        '<svg class="w-6 h-6" CLASS="ignored-uppercase">'
        '<style>.a{}</style><![CDATA[<x class="cdata-skip"/>]]>'
        '<path class="fill-current"/></svg>\n'
    )
    res = extract_candidates_from_text(svg, kind="svg")
    assert res.candidates == frozenset({"w-6", "h-6", "fill-current"})

    # Adversarial unclosed tokens must complete linearly.
    t0 = time.perf_counter()
    adv = "{{" * 5000 + "<!--" * 1000 + "{#" * 1000 + '<div class="'
    extract_candidates_from_text(adv, kind="jinja")
    assert (time.perf_counter() - t0) < 1.0


# ---------------------------------------------------------------------------
# 5. Markdown / MDX / TXT scanner
# ---------------------------------------------------------------------------


def test_markdown_mdx_txt_zero_prose_noise_and_fences() -> None:
    md = """---
title: flex grid table shadow
class: "frontmatter-skip"
---

Prose mentions flex, grid, table, shadow, class=first, subclass="nope",
myclass="nope", data-cls="nope", or dataclass="nope".

<!-- <div class="comment-skip"></div> -->
{/* <div className="mdx-comment-skip"></div> */}

Inline `<div class="fake-inline-code">x</div>` and ``<span class="fake-inline-code2">y</span>``.
Real <div class="p-4 bg-white">Hi</div> and Div("Hi", cls="p-8 bg-slate-50")
and <span className={ok ? "text-teal-700" : "text-slate-700"}>x</span>.
<div className={`gap-2 bg-${c}-500`}></div>

````markdown
```html
<section class="rounded-xl shadow-md"></section>
```
````

```python
Div("ok", cls="inline-flex px-3")
```

```python
def broken(
    cls="py-1 text-xs"
```

```
plain code with no attrs: flex grid shadow
```
"""
    res = extract_candidates_from_text(md, kind="mdx")
    for expected in (
        "p-4",
        "bg-white",
        "p-8",
        "bg-slate-50",
        "text-teal-700",
        "text-slate-700",
        "gap-2",
        "rounded-xl",
        "shadow-md",
        "inline-flex",
        "px-3",
        "py-1",
        "text-xs",
    ):
        assert expected in res.candidates, f"missing {expected}"
    for excluded in (
        "flex",
        "grid",
        "table",
        "shadow",
        "first",
        "nope",
        "frontmatter-skip",
        "comment-skip",
        "mdx-comment-skip",
        "fake-inline-code",
        "fake-inline-code2",
    ):
        assert excluded not in res.candidates, f"unexpected {excluded}"
    assert len(res.dynamic_findings) == 1

    txt_res = extract_candidates_from_text(
        'Prose flex grid class=word; real cls="bg-teal-700 text-white" tw("p-2")',
        kind="txt",
    )
    assert txt_res.candidates == frozenset({"bg-teal-700", "text-white", "p-2"})


# ---------------------------------------------------------------------------
# 6. Candidate tokenization positive & negative matrices
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token",
    [
        "w-[calc(100%-2rem)]",
        "data-[open]:bg-teal-700",
        "has-[:checked]:flex",
        "bg-teal-700/80",
        "p-4!",
        "!p-4",
        "bg-(--brand)",
        "text-(color:--brand)",
        "2xl:flex",
        "[&_p]:mt-2",
        "[&>*]:p-2",
        "grid-cols-[1fr_2fr]",
        "grid-cols-[1fr,2fr]",
        "group-hover/card:opacity-100",
        "@container/sidebar",
        "-mt-4",
        "after:content-['foo\\_bar']",
        "bg-[url('https://x.com/a_b.png')]",
        "bg-tael-700",
        "bg-opacity-50",
        "*:flex",
        "md:**:text-sm",
        "md:@container",
    ],
)
def test_candidate_token_valid(token: str) -> None:
    assert _is_valid_candidate_token(token) is True


@pytest.mark.parametrize(
    "token",
    [
        "",
        "a" * 513,
        "{{",
        "}}",
        "{%",
        "%}",
        "{#",
        "#}",
        "${x}",
        "bg-{{",
        "}}-500",
        "'p-4'",
        '"p-4"',
        "p-4,",
        ",",
        "&&",
        "||",
        "===",
        "?",
        "=",
        "foo+bar",
        ":class",
        "hover:",
        ".flex",
        "#app",
        "/80",
        "bg-red-500/",
        "user@example.com",
        "https://example.com",
        "w-[calc(100%",
        "bg-(--brand",
        "p-4;color:red",
        "foo<bar",
        "a{b}c",
        "a[]b",
        "a()b",
        "foo*bar",
        "p-\x004",
    ],
)
def test_candidate_token_invalid(token: str) -> None:
    assert _is_valid_candidate_token(token) is False


# ---------------------------------------------------------------------------
# 7. Python AST extraction, mapping dicts & ElementClasses invariants
# ---------------------------------------------------------------------------


def test_python_contexts_fasthtml_and_tw_merge_invariants() -> None:
    py_src = """\ufeff
from pywind import tw_merge

def Badge(label, extra=""):
    cls = tw_merge(
        "inline-flex rounded-full px-3 py-1 text-xs bg-teal-700 text-white",
        extra,
    )
    return Span(label, cls=cls)

def Page():
    attrs = {"class": "border rounded-lg"}
    attrs.update({"class": "p-2 p-4"})
    attrs.setdefault("class", "mt-2")
    attrs["class"] = "gap-3"
    attrs["class"] += "gap-4"
    a = Widget(cls="p-8 bg-slate-50", class_="text-sm", className="font-bold", _class="italic")
    b = Widget(class_name="flex p-4 bg-white")
    c = Meta(class_name="UserSerializer")
    d = Span(cls=tw_merge("m-2 m-4", extra))
    e = Span(cls="flex " + tw_merge("mx-2 mx-4", extra))
    f = Span(cls=pywind.tw("my-2", "my-4"))
    g = self.tw_merge("pt-2 pt-4", extra)
    h = other.tw("ignored-token")
    i = Span(cls="flex " + ("p-2" if flag else "p-4"))
    j = Span(cls=f"bg-teal-700 {extra} rounded")
    k = Span(cls=f"p-1 {'bg-red-500' if err else 'bg-blue-500'}")
    l = Span(cls=" ".join(["w-full", "max-w-sm"]))
    m = Span(cls=\"\"\"
        text-center
    \"\"\".strip())
    return Main(Badge("Pure Python"), cls="p-8 bg-slate-50")
"""
    res = extract_candidates_from_text(py_src, kind="py")
    for expected in (
        "inline-flex",
        "rounded-full",
        "px-3",
        "py-1",
        "text-xs",
        "bg-teal-700",
        "text-white",
        "p-8",
        "bg-slate-50",
        "border",
        "rounded-lg",
        "p-2",
        "p-4",
        "mt-2",
        "gap-3",
        "gap-4",
        "text-sm",
        "font-bold",
        "italic",
        "flex",
        "bg-white",
        "m-2",
        "m-4",
        "mx-2",
        "mx-4",
        "my-2",
        "my-4",
        "pt-2",
        "pt-4",
        "rounded",
        "p-1",
        "bg-red-500",
        "bg-blue-500",
        "w-full",
        "max-w-sm",
        "text-center",
    ):
        assert expected in res.candidates, f"missing {expected}"
    assert "UserSerializer" not in res.candidates
    assert "ignored-token" not in res.candidates
    assert res.dynamic_findings == ()

    # tw_merge tokens NEVER emit ElementClasses (even nested inside cls= or "+").
    for merged_tok in ("m-2", "m-4", "mx-2", "mx-4", "pt-2", "pt-4", "px-3", "py-1"):
        assert not any(merged_tok in elem.classes for elem in res.elements), merged_tok

    # tw() DOES emit ElementClasses.
    assert any(
        elem.source_kind == "tw" and "my-2" in elem.classes and "my-4" in elem.classes
        for elem in res.elements
    )

    # Ternary branching stays separate.
    assert any(elem.classes == ("flex", "p-2") for elem in res.elements)
    assert any(elem.classes == ("flex", "p-4") for elem in res.elements)


def test_python_class_mapping_dicts_positive_and_negative() -> None:
    pos = """
COLORS = {"ok": "bg-emerald-700", "warn": "bg-amber-600"}
VARIANTS = {"none": "", "active": "bg-emerald-700 text-white", "off": "hidden"}
CUSTOM = {"info": "bg-sky-100 text-sky-800 badge-pill"}
TYPO = {"bad": "bg-emrald-700"}
THEME = {"brand": "bg-brand", "warn": "bg-amber-600"}
KW = dict(ok="bg-emerald-700", warn="hover:bg-slate-100")
CONFLICT = {"ok": "p-2 p-4", "alt": "p-6"}
COND = {"x": "bg-teal-700" if ok else "bg-slate-700"}
"""
    res = extract_candidates_from_text(pos, kind="py")
    for expected in (
        "bg-emerald-700",
        "bg-amber-600",
        "text-white",
        "hidden",
        "bg-sky-100",
        "text-sky-800",
        "badge-pill",
        "bg-emrald-700",
        "bg-brand",
        "hover:bg-slate-100",
        "p-2",
        "p-4",
        "p-6",
        "bg-teal-700",
        "bg-slate-700",
    ):
        assert expected in res.candidates, f"missing {expected}"
    # Sibling dict keys never merge into one ElementClasses; intra-entry conflict preserved.
    assert any(e.classes == ("p-2", "p-4") and e.source_kind == "dict-value" for e in res.elements)
    assert not any("p-2" in e.classes and "p-6" in e.classes for e in res.elements)

    neg = """
A = {"name": "hello world", "url": "https://example.com/path", "role": "admin"}
B = {"msg": "Operation succeeded.", "host": "localhost", "port": "8080"}
C = {"type": "application/json", "plain": "text-plain", "md": "text-markdown"}
D = {"path": "/dashboard/overview", "err": "item-not-found", "hex": "#10b981"}
E = {"mode": "static", "layout": "table"}
F = {"role": "admin", "badge": "bg-emerald-700"}
G = {"note": "use bg-red-500"}
H = {"key": "user_profile"}
"""
    neg_res = extract_candidates_from_text(neg, kind="py")
    assert neg_res.candidates == frozenset()


def test_python_dynamic_gap_detection_positive_and_negative() -> None:
    pos = """
a = f"bg-{color}-500"
b = f"bg-{color}-600"
c = f"text-{size}"
d = f"hover:bg-{c}-600"
e = f"dark:md:hover:bg-{c}-600"
f = f"data-[open]:bg-{c}-500"
g = f"bg-teal-700/{alpha}"
h = f"w-[{w}px]"
i = f"flex p-{size} rounded-lg"
j = f"from-{color}-500"
k = f"bg-opacity-{n}"
l = "bg-{}".format(c)
m = "bg-" + "" + color + "-500"
n = "hover:bg-%s-600" % c
o = f"-mt-{n}"
p = f"grid-cols-{n}"
q = f"{bp}:grid-cols-2"
r = f"{prop}-slate-500"
s = [f"bg-{c}-500" for c in cs]
t = Span(cls=f"p-4 bg-{color}-500 text-white")
u = Span(cls=f"p-4 {f'bg-{c}-500'}")
v = Span(cls=tw_merge(f"bg-{c}-500", "p-4"))
w = {"class": f"bg-{c}-500 flex"}
"""
    res = extract_candidates_from_text(pos, kind="py")
    assert len(res.dynamic_findings) == 23
    assert "bg-" not in res.candidates
    assert "-500" not in res.candidates
    assert "p-4" in res.candidates
    assert "text-white" in res.candidates
    assert "flex" in res.candidates
    for finding in res.dynamic_findings:
        assert len(finding.snippet) <= 120
        assert "\n" not in finding.snippet
        assert "lookup dict" in finding.reason
        assert '@source inline("...")' in finding.reason

    neg = '''
"""Docstring mentioning f"bg-{color}-500"."""
a = f"user-{user_id}"
b = f"order-{order_id}"
c = f"from-{src}"
d = f"to-{dst}"
e = f"p-{page}"
f = f"row-{i}"
g = f"col-{j}"
h = f"tab-{k}"
i = f"content-{cid}"
j = f"https://example.com/bg-{id}"
k = f"/api/v1/border-{id}"
l = f"static/css/bg-{name}.css"
m = f"templates/col-{idx}.html"
n = f"SELECT * FROM users WHERE text-{col} = {val}"
o = f"text-{field} must not be empty."
p = f"Error loading font-{name}: not found"
q = f"BG-{code}"
r = f"user_bg_{color}"
s = f"Hello {name}!"
t = f"err-{code}-500"
u = "bg-%%-500" % ()
v = x % 2
w = f"bg-red-500 {{}}"
x_fold = "bg-" + "red" + "-500"
y_fold = f"{'bg-emerald-500'} flex"
'''
    neg_res = extract_candidates_from_text(neg, kind="py")
    assert neg_res.dynamic_findings == ()
    assert "bg-red-500" not in neg_res.candidates  # outside class context
    assert "user-id" not in neg_res.candidates


def test_python_error_resilience_and_multiline_snippets() -> None:
    for bad in (
        "def broken(:\n",
        "x = 'a\x00b'",
        "(" * 3000 + "1" + ")" * 3000,
        " + ".join(['"a"'] * 1500),
    ):
        res = extract_candidates_from_text(bad, kind="py")
        assert res.candidates == frozenset()
        assert res.dynamic_findings == ()

    # Malformed format template and 300-term constant fold succeed without crashing.
    ok_res = extract_candidates_from_text(
        'a = Span(cls="bg-{unclosed".format(c))\nb = Span(cls=' + " + ".join(['"p-1 "'] * 50) + ")",
        kind="py",
    )
    assert "p-1" in ok_res.candidates

    # Long snippet truncated to <= 120 chars ending in '...'.
    long_line = 'cls = f"bg-{x}-500 ' + "flex " * 60 + '"'
    long_res = extract_candidates_from_text(long_line, kind="py")
    assert len(long_res.dynamic_findings) == 1
    assert len(long_res.dynamic_findings[0].snippet) == 120
    assert long_res.dynamic_findings[0].snippet.endswith("...")

    # Non-ASCII line UTF-8 byte column offset.
    non_ascii = "x = 'héllo'; cls = f'bg-{c}-500'"
    na_res = extract_candidates_from_text(non_ascii, kind="py")
    assert len(na_res.dynamic_findings) == 1
    assert na_res.dynamic_findings[0].line == 1
    assert na_res.dynamic_findings[0].column == len(b"x = 'h\xc3\xa9llo'; cls = ") + 1

    # 20 chained ternaries inside list hit branch cap cleanly.
    chained = "cls = [" + ", ".join(f'("p-{i}" if c{i} else "m-{i}")' for i in range(10)) + "]"
    cap_res = extract_candidates_from_text(chained, kind="py")
    assert "p-0" in cap_res.candidates
    assert "m-9" in cap_res.candidates


@pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 701 requires Python 3.12+")
def test_python_pep701_nested_fstrings() -> None:
    src = """
a = f"bg-{d['k']}-500 p-4"
b = f"bg-{f'{c}'}-500 text-white"
c = f"bg-{
    color  # comment
}-500"
"""
    res = extract_candidates_from_text(src, kind="py")
    assert len(res.dynamic_findings) == 3  # nested inner f-string suppressed!


# ---------------------------------------------------------------------------
# 8. Performance sanity tests (non-flaky generous bounds)
# ---------------------------------------------------------------------------


def test_performance_large_html_python_and_warm_cache(tmp_path: Path) -> None:
    html_big = (
        '<div class="flex flex-col gap-3 p-6 bg-white rounded-xl shadow-md">Hello world</div>\n'
        * 6000
    )
    t0 = time.perf_counter()
    res_h = extract_candidates_from_text(html_big, kind="html")
    assert (time.perf_counter() - t0) < 2.0
    assert "bg-white" in res_h.candidates

    py_big = "\n".join(
        f'def C{i}(): return Div("hi", cls="flex gap-2 p-4 bg-slate-50 rounded-lg")'
        for i in range(500)
    )
    t1 = time.perf_counter()
    res_p = extract_candidates_from_text(py_big, kind="py")
    assert (time.perf_counter() - t1) < 2.0
    assert "bg-slate-50" in res_p.candidates

    root = tmp_path / "perf_proj"
    tpl = root / "templates"
    tpl.mkdir(parents=True)
    for i in range(200):
        (tpl / f"t{i}.html").write_text(
            f'<!-- {i} --><div class="flex p-{i % 8} bg-white"></div>', encoding="utf-8"
        )
    cache = CandidateCache(".pywind_cache", root=root)
    cold = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    assert cold.files_scanned == 200
    assert cold.files_cached == 0

    t2 = time.perf_counter()
    warm = scan_sources(["templates/**/*.html"], root=root, cache=cache)
    warm_elapsed = time.perf_counter() - t2
    assert warm.files_scanned == 0
    assert warm.files_cached == 200
    assert warm_elapsed < 1.0


def test_jinja_js_markdown_and_python_extra_branches(tmp_path: Path) -> None:
    # Jinja dicts, lists, static ~, non-glued ~, %, comments, escapes, comparisons, numbers.
    jinja_src = """
<div class="p-2 {# note #} {{ {'ok': 'bg-emerald-700', 'warn': 'bg-amber-600'}[st] }}"></div>
<div class="{{ ['rounded-md', 'shadow-sm'] }}"></div>
<div class="{{ 'bg-' ~ 'teal-700' }}"></div>
<div class="{{ 'mt-2 ' ~ extra }}"></div>
<div class="{{ 'bg-%s-500' % color }}"></div>
<div class="{{ 'border-2' if n == 1 and s != 'x' else 'border-0' }}"></div>
<div class="{{ pywind.tw_merge('px-1 px-2', extra) }}"></div>
<div class="bg-{{ c }}-500"></div>
<div class="{{ 'gap-1' if ok else 'gap-2' }}" {{ tw('m-1', 'm-2') }} data-b="{{ 'a\\'b' }}"></div>
<div class="flex {# trailing #}" data-x=">"></div>
<div :class="/* block */ // line\n[{'text-xs': a == 1, 'text-sm': b}, ok ? 'p-1' : 'p-3']"></div>
<div :class="`p-5 ${`bg-${c}-500`}`"></div>
<div :class="`bg-${c}-500 trailing`"></div>
<div class=bg-{{ c }}-500></div>
<div class="unquoted-{{ x }}"></div>
"""
    jres = extract_candidates_from_text(jinja_src, kind="jinja")
    for expected in (
        "p-2",
        "bg-emerald-700",
        "bg-amber-600",
        "rounded-md",
        "shadow-sm",
        "bg-teal-700",
        "mt-2",
        "border-2",
        "border-0",
        "px-1",
        "px-2",
        "gap-1",
        "gap-2",
        "m-1",
        "m-2",
        "flex",
        "text-xs",
        "text-sm",
        "p-1",
        "p-3",
        "p-5",
    ):
        assert expected in jres.candidates, f"missing {expected}"
    assert len(jres.dynamic_findings) >= 5

    # Markdown html/jsx fences + standalone :class and tw_merge.
    md_src = """
```html
<div class="p-3 bg-white"></div>
```

```jsx
<Card className={`gap-4 ${active ? 'text-teal-700' : 'text-slate-600'}`} />
```

```txt
:class="{'font-semibold': ok}" tw_merge("p-2 p-4", extra) tw("mt-1 mt-2")
```
"""
    mres = extract_candidates_from_text(md_src, kind="md")
    for expected in (
        "p-3",
        "bg-white",
        "gap-4",
        "text-teal-700",
        "text-slate-600",
        "font-semibold",
        "p-2",
        "p-4",
        "mt-1",
        "mt-2",
    ):
        assert expected in mres.candidates, f"missing {expected}"

    # Python extra branches: "".join, BoolOp Or/And, Set, AnnAssign, AugAssign (PEP 701 below).
    py_src = """
cls: str = "p-1"
cls += " p-2"
a = Div(cls="".join(["bg-", "rose-500"]))
b = Div(cls="".join(["bg-", color, "-500"]))
c = Div(cls="gap-1" or "gap-2")
d = Div(cls=flag and "gap-3")
e = Div(cls={"m-1", "m-2"})
f = Div(cls=pywind.merge.tw("pt-1", "pt-2"))
h = {"ok": "bg-teal-700/80", "frac": "w-1/2", "arb": "bg-[#0b6680]", "var": "bg-(--brand)"}
i = {
    "bad_ext": "bg-red-500.css", "bad_url": "https://x.com",
    "bad_at": "a@b.com", "bad_slash": "a/b/c",
}
j = dict(cls="inline-block", ok="bg-emerald-700")
"""
    pres = extract_candidates_from_text(py_src, kind="py")
    for expected in (
        "p-1",
        "p-2",
        "bg-rose-500",
        "gap-1",
        "gap-2",
        "gap-3",
        "m-1",
        "m-2",
        "pt-1",
        "pt-2",
        "bg-teal-700/80",
        "w-1/2",
        "bg-[#0b6680]",
        "bg-(--brand)",
        "inline-block",
        "bg-emerald-700",
    ):
        assert expected in pres.candidates, f"missing {expected}"
    assert len(pres.dynamic_findings) == 1
    if sys.version_info >= (3, 12):
        pep701_src = 'g = Div(cls=f"bg-{\n    color\n}-500")\n'
        pep701_res = extract_candidates_from_text(pep701_src, kind="py")
        assert len(pep701_res.dynamic_findings) == 1

    # Glob literal pruning, empty exclude, multi-level relative pattern, and invalid UTF-8 .py.
    root = tmp_path / "prune"
    (root / "templates" / "keep").mkdir(parents=True)
    (root / "templates" / "skip").mkdir(parents=True)
    (root / "templates" / "keep" / "a.html").write_text('<div class="p-4"></div>', encoding="utf-8")
    (root / "templates" / "skip" / "b.html").write_text('<div class="p-9"></div>', encoding="utf-8")
    (root / "templates" / "keep" / "bad.py").write_bytes(b"\xff\xfe")
    res_prune = scan_sources(
        ["templates/keep/*.html", "templates/keep/*.py", "templates/*/*.html"],
        root=root,
        exclude=["templates/skip/*.html"],
    )
    assert res_prune.candidates == frozenset({"p-4"})
    res_all_excl = scan_sources(["templates/**/*.html"], root=root, exclude=["."])
    assert res_all_excl.candidates == frozenset()


# ---------------------------------------------------------------------------
# 9. Milestone M2 Iteration 2 regression tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("markup", "kind", "expected_present", "expected_absent"),
    [
        ('<div class="bg-{{ color }} p-4"></div>', "jinja", ("p-4",), ("bg-",)),
        ('<div class="bg-{{ color }} "></div>', "jinja", (), ("bg-",)),
        ('<div class="bg-{{ color }}\np-4"></div>', "jinja", ("p-4",), ("bg-",)),
        ('<div class="bg-{{ color }}&#x20;p-4"></div>', "jinja", ("p-4",), ("bg-",)),
        (
            '<div class="bg-{{ shade }}-{{ num }} text-white"></div>',
            "jinja",
            ("text-white",),
            ("bg-",),
        ),
        (
            '<div class="bg-{% if ok %}teal{% else %}rose{% endif %} p-4"></div>',
            "jinja",
            ("p-4",),
            ("bg-", "teal", "rose"),
        ),
        ('<div class="bg-{{ a }}{{ b }} p-4"></div>', "jinja", ("p-4",), ("bg-",)),
        ('<div class="bg-{{- color }} p-4"></div>', "jinja", ("p-4",), ("bg-",)),
        ('```html\n<div class="bg-{{ c }} p-4"></div>\n```', "md", ("p-4",), ("bg-",)),
        (
            '<div class="{% if ok %}bg-{{ c }} p-2{% else %}p-4{% endif %}"></div>',
            "jinja",
            ("p-2", "p-4"),
            ("bg-",),
        ),
    ],
)
def test_jinja_glued_run_no_hang_regression(
    markup: str,
    kind: str,
    expected_present: tuple[str, ...],
    expected_absent: tuple[str, ...],
) -> None:
    t0 = time.perf_counter()
    res = extract_candidates_from_text(markup, kind=kind)
    assert (time.perf_counter() - t0) < 0.25
    assert len(res.dynamic_findings) == 1
    for tok in expected_present:
        assert tok in res.candidates
    for tok in expected_absent:
        assert tok not in res.candidates


def test_jinja_closer_cache_isolation_and_comment_apostrophe() -> None:
    for src, expected in [
        (
            "<div :class=\"'{{ x'\" class=\"p-4 {{ 'bg-teal-700' }} flex\"></div>",
            {"bg-teal-700", "flex", "p-4"},
        ),
        (
            "<div :class=\"'{{ x'\"></div><div class=\"p-4 {{ 'bg-teal-700' }} flex\"></div>",
            {"bg-teal-700", "flex", "p-4"},
        ),
        (
            "<div :class=\"'{% x'\"></div>"
            '<div class="{% if ok %}p-2{% else %}p-4{% endif %} flex"></div>',
            {"flex", "p-2", "p-4"},
        ),
        ('<div :class="\'{# x\'" class="p-4 {# note #} flex"></div>', {"flex", "p-4"}),
        ('<div :class="don\'t"></div><div class="p-4"></div>', {"p-4"}),
        ('<div :class="{{ \'bg-teal-700\' }}"></div><div class="p-4"></div>', {"p-4"}),
    ]:
        res = extract_candidates_from_text(src, kind="jinja")
        assert expected.issubset(res.candidates), (src, res.candidates)

    # Direct _JinjaCloserCache buffer isolation guard.
    doc = "prefix {{ 'ok' }}"
    cc = scanner_mod._JinjaCloserCache(doc)
    assert cc.find_close("{{ x", 3, "}}") == -1
    assert cc.find_close(doc, 9, "}}") == 15

    apostrophe = "<div class='p-1'></div>{# don't hide #}<div class='p-2 bg-teal-700'></div>"
    ares = extract_candidates_from_text(apostrophe, kind="jinja")
    assert ares.candidates == frozenset({"p-1", "p-2", "bg-teal-700"})


def test_linear_scaling_tw_delims_comments_and_printf() -> None:
    for kind in ("md", "txt"):
        t0 = time.perf_counter()
        extract_candidates_from_text("tw(" * 4000, kind=kind)
        assert (time.perf_counter() - t0) < 0.5

    for expr in (
        '<div class="' + "{{" * 4000 + '"></div>',
        '<div class="{{ ' + "(" * 2000 + ' }}"></div>',
        '<div class="{{ ' + "{" * 2000 + ' }}"></div>',
        '<div class="{{ ' + "[" * 2000 + ' }}"></div>',
    ):
        t0 = time.perf_counter()
        extract_candidates_from_text(expr, kind="jinja")
        # ~6 ms untraced; ~0.6 s under coverage.py branch tracing (vs >5 s if quadratic).
        assert (time.perf_counter() - t0) < 3.0

    t_md = time.perf_counter()
    extract_candidates_from_text("<!-- " * 15000, kind="md")
    assert (time.perf_counter() - t_md) < 0.5

    t_mdx = time.perf_counter()
    extract_candidates_from_text("{/* " * 15000, kind="mdx")
    assert (time.perf_counter() - t_mdx) < 0.5

    t_py = time.perf_counter()
    extract_candidates_from_text('Span(cls="%" + "0" * 10000 + "!" % ())', kind="py")
    assert (time.perf_counter() - t_py) < 0.5


def test_cross_path_digest_kind_isolation_and_mdx_scan_sources(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    tpl = root / "templates"
    tpl.mkdir(parents=True)
    cache = CandidateCache(".pywind_cache", root=root)

    # a.py before z.html with identical bytes.
    (tpl / "a.py").write_text('<div class="flex p-4"></div>\n', encoding="utf-8")
    (tpl / "z.html").write_text('<div class="flex p-4"></div>\n', encoding="utf-8")
    res1 = scan_sources(["templates/a.py", "templates/z.html"], root=root, cache=cache)
    assert res1.file_results["templates/z.html"].candidates == frozenset({"flex", "p-4"})
    assert res1.file_results["templates/z.html"].elements[0].source_kind == "html"

    # a.html before z.py with identical bytes.
    (tpl / "b.html").write_text('x = tw("bg-red-500 p-2")\n', encoding="utf-8")
    (tpl / "y.py").write_text('x = tw("bg-red-500 p-2")\n', encoding="utf-8")
    res2 = scan_sources(["templates/b.html", "templates/y.py"], root=root, cache=cache)
    assert res2.file_results["templates/y.py"].candidates == frozenset({"bg-red-500", "p-2"})

    # a.html before z.svg with identical bytes.
    svg_txt = '<svg><text class="svg-cls">hi</text></svg>\n'
    (tpl / "c.html").write_text(svg_txt, encoding="utf-8")
    (tpl / "x.svg").write_text(svg_txt, encoding="utf-8")
    res3 = scan_sources(["templates/c.html", "templates/x.svg"], root=root, cache=cache)
    assert res3.file_results["templates/x.svg"].elements[0].source_kind == "svg"

    # .html vs .mdx identical bytes + scan_sources uses MDX mode.
    mdx_txt = (
        '{/* <div className="bg-red-500"></div> */}\n'
        '<div className={ok ? "text-teal-700" : "text-slate-700"}></div>\n'
    )
    (tpl / "d.html").write_text(mdx_txt, encoding="utf-8")
    (tpl / "w.mdx").write_text(mdx_txt, encoding="utf-8")
    res4 = scan_sources(["templates/d.html", "templates/w.mdx"], root=root, cache=cache)
    w_res = res4.file_results["templates/w.mdx"]
    assert w_res.candidates == frozenset({"text-teal-700", "text-slate-700"})
    assert "bg-red-500" not in w_res.candidates


def test_enametoolong_and_o_nofollow_swap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    for pat in ("a" * 300, "templates/" + "a" * 300, "{a,b}" + "x" * 4091):
        res = scan_sources([pat], root=root)
        assert res.files_scanned == 0
        assert res.candidates == frozenset()

    # Non-ENAMETOOLONG OSError from is_file/is_dir propagates.
    (root / "real.html").write_text('<div class="p-4"></div>', encoding="utf-8")
    orig_is_file = Path.is_file

    def _boom_is_file(self: Path) -> bool:
        if self.name == "real.html":
            raise PermissionError("denied")
        return orig_is_file(self)

    monkeypatch.setattr(Path, "is_file", _boom_is_file)
    with pytest.raises(PermissionError):
        scan_sources(["real.html"], root=root)
    monkeypatch.setattr(Path, "is_file", orig_is_file)

    # Simulate symlink swap between resolve_safe_path() and os.open() -> ELOOP skipped cleanly.
    orig_open = os.open

    def _eloop_open(path: Any, flags: int, *args: Any) -> int:
        if Path(path).name == "real.html":
            assert flags & getattr(os, "O_NOFOLLOW", 0) == getattr(os, "O_NOFOLLOW", 0)
            raise OSError(errno.ELOOP, "symlink swap")
        return orig_open(path, flags, *args)

    monkeypatch.setattr(os, "open", _eloop_open)
    swapped = scan_sources(["real.html"], root=root)
    assert swapped.files_scanned == 0


def test_jinja_entities_comments_branches_glued_stmt_and_tw_grouping() -> None:
    # Exact raw offsets/snippets when HTML entities precede dynamic Jinja runs.
    ent1 = extract_candidates_from_text(
        '<div class="p-4&#x20;bg-{{ color }}-500"></div>', kind="jinja"
    )
    assert len(ent1.dynamic_findings) == 1
    assert ent1.dynamic_findings[0].column == 22
    assert ent1.dynamic_findings[0].snippet == "bg-{{ color }}-500"

    ent2 = extract_candidates_from_text(
        '<div class="&quot;a&quot; bg-{{ color }}-500"></div>', kind="jinja"
    )
    assert len(ent2.dynamic_findings) == 1
    assert ent2.dynamic_findings[0].column == 27
    assert ent2.dynamic_findings[0].snippet == "bg-{{ color }}-500"

    # Glued comment after dynamic expr leaks zero -500 fragment.
    cmt = extract_candidates_from_text(
        '<div class="bg-{{ color }}{# note #}-500"></div>', kind="jinja"
    )
    assert cmt.candidates == frozenset()
    assert cmt.elements == ()
    assert len(cmt.dynamic_findings) == 1

    # Glued expr at end of {% if %} branch does not swallow {% else %}p-4{% endif %}.
    br = extract_candidates_from_text(
        '<div class="{% if ok %}bg-{{ c }}-500{% else %}p-4{% endif %}"></div>', kind="jinja"
    )
    assert br.candidates == frozenset({"p-4"})
    assert [(e.line, e.classes) for e in br.elements] == [(1, ("p-4",))]
    assert len(br.dynamic_findings) == 1
    assert br.dynamic_findings[0].snippet == "bg-{{ c }}-500"

    # Jinja glued expr+stmt and non-connector prefix glued to {% if %}.
    gl1 = extract_candidates_from_text(
        '<div class="p-4 {{ a }}{% if x %}-500{% endif %} flex"></div>', kind="jinja"
    )
    assert gl1.candidates == frozenset({"p-4", "flex"})
    assert len(gl1.dynamic_findings) == 1

    gl2 = extract_candidates_from_text(
        '<div class="text{% if ok %}-red-500{% endif %}"></div>', kind="jinja"
    )
    assert gl2.candidates == frozenset()
    assert len(gl2.dynamic_findings) == 1

    # Consecutive comments after expr.
    gl3 = extract_candidates_from_text(
        '<div class="{{ a }}{# c1 #}{# c2 #}-500 flex"></div>', kind="jinja"
    )
    assert gl3.candidates == frozenset({"flex"})
    assert len(gl3.dynamic_findings) == 1

    # Jinja tw("p-2", "p-4") combines positional args into one ElementClasses.
    twj = extract_candidates_from_text('{{ tw("p-2", "p-4") }}', kind="jinja")
    assert [e.classes for e in twj.elements] == [("p-2", "p-4")]

    # Non-class kwargs inside arbitrary Jinja helper ignored; unknown .tw receiver ignored.
    hlp = extract_candidates_from_text(
        "<div class=\"{{ helper('p-2', label='not-a-class') }}\"></div> {{ other.tw('skip-me') }}",
        kind="jinja",
    )
    assert hlp.candidates == frozenset({"p-2"})


def test_tw_merge_suppresses_element_classes_everywhere() -> None:
    alpine = extract_candidates_from_text(
        "<div :class=\"tw_merge('p-2 p-4', extra)\"></div>", kind="html"
    )
    assert alpine.candidates == frozenset({"p-2", "p-4"})
    assert alpine.elements == ()

    tsx = extract_candidates_from_text(
        '```tsx\n<Button className={tw_merge("p-2 p-4", extra)} />\n```', kind="md"
    )
    assert tsx.candidates == frozenset({"p-2", "p-4"})
    assert tsx.elements == ()

    py_nested = extract_candidates_from_text(
        'Span(cls=tw_merge(tw("p-2", "p-4"), extra))', kind="py"
    )
    assert py_nested.candidates == frozenset({"p-2", "p-4"})
    assert py_nested.elements == ()

    md_nested = extract_candidates_from_text('tw_merge("p-2", tw("p-4"))', kind="txt")
    assert md_nested.candidates == frozenset({"p-2", "p-4"})
    assert md_nested.elements == ()

    md_dup = extract_candidates_from_text('tw("p-2", tw_merge("bg-" ~ c ~ "-500"))', kind="txt")
    assert len(md_dup.dynamic_findings) == 1


def test_js_backticks_concat_dedup_raw_tags_and_md_edge_cases() -> None:
    js_bt = extract_candidates_from_text(
        '<div :class="`p-5 ${ok ? `a}b` : `bg-teal-700`} bg-blue-500`"></div>', kind="html"
    )
    assert js_bt.candidates == frozenset({"p-5", "bg-teal-700", "bg-blue-500"})

    js_concat = extract_candidates_from_text(
        "<div :class=\"'bg-' + color + '-500'\"></div>", kind="html"
    )
    assert len(js_concat.dynamic_findings) == 1

    js_concat_empty = extract_candidates_from_text(
        "<div :class=\"'bg-' + '' + color + '-500'\"></div>", kind="html"
    )
    assert len(js_concat_empty.dynamic_findings) == 1

    for tag in ("textarea", "title", "xmp", "iframe", "noscript"):
        raw_res = extract_candidates_from_text(
            f'<{tag} class="outer-ok"><div class="fake-{tag}"></div></{tag}>', kind="html"
        )
        assert raw_res.candidates == frozenset({"outer-ok"}), (tag, raw_res.candidates)

    # Form feed does not split a Markdown line to open a Python fence mid-line.
    ff_res = extract_candidates_from_text(
        'intro \x0c```python\nCOLORS = {"ok": "bg-emerald-700", "warn": "bg-amber-600"}\n```\n',
        kind="md",
    )
    assert ff_res.candidates == frozenset()

    # MDX tag blanker respects {...} containing '>' so className is not double-emitted.
    mdx_gt = extract_candidates_from_text('<div data-x={a > b} className="p-4" />', kind="mdx")
    assert [e.classes for e in mdx_gt.elements] == [("p-4",)]


def test_python_add_ifexp_sql_tier2_nested_dict_and_aug_assign() -> None:
    add_if = extract_candidates_from_text(
        'cls = "bg-" + ("emerald" if ok else "rose") + "-700"', kind="py"
    )
    assert add_if.candidates == frozenset()
    assert len(add_if.dynamic_findings) == 1

    add_if_empty = extract_candidates_from_text(
        'cls = "p-4 bg-" + "" + ("emerald" if ok else "rose") + "-700 flex"', kind="py"
    )
    assert add_if_empty.candidates == frozenset({"p-4", "flex"})
    assert len(add_if_empty.dynamic_findings) == 1

    # SQL strings and ambiguous leading-/gap- outside class contexts produce 0 false positives.
    neg = extract_candidates_from_text(
        'q = f"SELECT * FROM users WHERE id = {uid} AND bg-{c}-500"\n'
        'm1 = f"leading-{word}"\n'
        'm2 = f"gap-{n}-days"\n',
        kind="py",
    )
    assert neg.dynamic_findings == ()

    # Corroborated gap- / leading- / bracket-inner w-[calc(...)] still flagged.
    pos = extract_candidates_from_text(
        'a = f"flex gap-{n} items-center"\nb = f"md:leading-{n}"\nc = f"w-[calc(100%-{v})]"\n',
        kind="py",
    )
    assert len(pos.dynamic_findings) == 3

    # Nested dict with explicit "cls" key extracts classes cleanly.
    nested = extract_candidates_from_text(
        'STATUS_STYLES = {"ok": {"label": "Healthy", "cls": "bg-emerald-700 text-white"}}',
        kind="py",
    )
    assert nested.candidates == frozenset({"bg-emerald-700", "text-white"})

    # Simple attrs["class"] = "bg-" followed by attrs["class"] += c emits 0 broken 'bg-' fragment.
    aug = extract_candidates_from_text(
        'def f(c):\n    attrs["class"] = "flex bg-"\n    attrs["class"] += c\n',
        kind="py",
    )
    assert aug.candidates == frozenset({"flex"})
    assert "bg-" not in aug.candidates
    assert len(aug.dynamic_findings) == 1

    # Non-foldable IfExp inside mapping dict skips that entry without dropping valid siblings.
    d_if = extract_candidates_from_text(
        'D = {"ok": "bg-emerald-700", "alt": dyn if flag else "bg-rose-700"}',
        kind="py",
    )
    assert "bg-emerald-700" in d_if.candidates


def test_md_mdx_txt_apostrophes_and_tw_calls() -> None:
    cases = [
        ("md", 'It\'s super fast.\n\nCall tw("bg-teal-700 p-4") now.', {"bg-teal-700", "p-4"}),
        (
            "md",
            "It's super fast. Call tw(\"bg-teal-700 p-4\") — doesn't need Node.",
            {"bg-teal-700", "p-4"},
        ),
        ("md", 'Use tw("p-4") and don\'t forget tw("flex")', {"p-4", "flex"}),
        ("md", 'Don\'t forget class="p-4" tw("m-2")', {"p-4", "m-2"}),
        ("mdx", 'Here\'s a tip: tw("flex p-4")', {"flex", "p-4"}),
        ("txt", "Don't forget tw('bg-teal-700 p-4').", {"bg-teal-700", "p-4"}),
        ("txt", "It's (see tw('p-4')) and foo(don't) tw('m-2')", {"p-4", "m-2"}),
    ]
    for kind, src, expected in cases:
        res = extract_candidates_from_text(src, kind=kind)
        assert res.candidates == frozenset(expected), (kind, src, res.candidates)

    merge_res = extract_candidates_from_text(
        'PyWind\'s utility: tw_merge("p-2 p-4", extra)', kind="txt"
    )
    assert merge_res.candidates == frozenset({"p-2", "p-4"})
    assert merge_res.elements == ()

    nested_tw = extract_candidates_from_text("tw('a)b', fn('c)d'), 'p-4')", kind="txt")
    assert nested_tw.candidates == frozenset({"p-4"})

    nested_merge = extract_candidates_from_text("tw_merge('p-2', tw('p-4'))", kind="txt")
    assert nested_merge.candidates == frozenset({"p-2", "p-4"})
    assert nested_merge.elements == ()


def test_md_mdx_raw_text_blanking_and_inline_code_spans() -> None:
    for kind, src, expected in [
        (
            "md",
            '<script>tw("fake-script-tw"); const s = \'class="fake-script-attr"\';</script>',
            set(),
        ),
        ("md", '<style>/* tw("fake-style-tw") class="fake-style-attr" */</style>', set()),
        ("md", '<textarea>tw("fake-ta-tw") class="fake-ta-attr"</textarea>', set()),
        ("mdx", '<script>tw("fake-mdx-script")</script>', set()),
        ("md", '<SCRIPT>tw("fake")</SCRIPT> tw("real")', {"real"}),
        ("md", '<iframe src="x" /> tw("real")', {"real"}),
        ("md", '<script>const s = `</script> Real <div class="p-4"></div> and `code`.', {"p-4"}),
        ("mdx", 'Type <T and `<div className="fake-skip"></div>`', set()),
        ("md", 'Check x <y and `<div class="fake-math">` while z > 1.', set()),
        (
            "md",
            'Use `<a href="x` then later <div class="real-after-code"></div>',
            {"real-after-code"},
        ),
        ("mdx", 'See `<a b={"x` and <div className="real-after" />', {"real-after"}),
        ("md", 'Escaped \\`<div class="real-escaped"></div>\\` ok.', {"real-escaped"}),
        ("md", 'Double \\\\`<div class="fake"></div>` ok.', set()),
        ("md", r'\``a`` <div class="real"></div>', {"real"}),
        (
            "mdx",
            'class={ok ? "p-4" : "m-2"} and it\'s great: class={active ? "flex" : "hidden"}',
            {"p-4", "m-2", "flex", "hidden"},
        ),
        (
            "md",
            'typo class={ broken\n\ncls={ok ? "text-teal-700" : "text-slate-700"}',
            {"text-teal-700", "text-slate-700"},
        ),
    ]:
        res = extract_candidates_from_text(src, kind=kind)
        assert res.candidates == frozenset(expected), (kind, src, res.candidates)

    # Unclosed bound attribute in Markdown prose must not raise IndexError.
    unclosed_bound = extract_candidates_from_text('<div class="p-4" :class="\'broken', kind="md")
    assert "p-4" in unclosed_bound.candidates


def test_js_mdx_regex_literals_and_division_preservation() -> None:
    cases = [
        ("mdx", '<div data-x={s.replace(/\'/g, "")} className="p-4" />', {"p-4"}),
        ("html", "<div :class=\"s.replace(/'/g, '') ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        ("html", "<div :class=\"/\\\"/.test(s) ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        ("html", "<div :class=\"/&quot;/.test(s) ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        (
            "md",
            '<div :class="/\\"/.test(s) ? \'p-4\' : \'p-2\'"></div> tw("ok")',
            {"p-2", "p-4", "ok"},
        ),
        ("mdx", '<div data-x={/^[\'}]{2}$/.test(s)} className="p-4" />', {"p-4"}),
        ("html", "<div :class=\"a / b > 1 ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        ("html", "<div :class=\"(a + b) / (c + d) ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        ("html", "<div :class=\"a.return / 2 ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        ("html", "<div :class=\"a++ / 2 ? 'p-4' : 'p-2'\"></div>", {"p-2", "p-4"}),
        ("mdx", '<div data-x={s.replace(/a/g, "b") / 2} className="p-4" />', {"p-4"}),
        ("mdx", '<div data-x={(() => { return /\'/g })()} className="p-4" />', {"p-4"}),
    ]
    for kind, src, expected in cases:
        res = extract_candidates_from_text(src, kind=kind)
        assert res.candidates == frozenset(expected), (kind, src, res.candidates)


def test_jinja_glued_runs_and_comment_peeks() -> None:
    cases: list[tuple[str, str, set[str], list[tuple[int, int, str]]]] = [
        (
            "jinja",
            '<div class="bg-{{ a }}-500 text-{{ b }}-700"></div>',
            set(),
            [(1, 13, "bg-{{ a }}-500"), (1, 28, "text-{{ b }}-700")],
        ),
        (
            "jinja",
            '<div class="bg-{{ a }}-500 text-{{ b }}-700 border-{{ c }}-300"></div>',
            set(),
            [
                (1, 13, "bg-{{ a }}-500"),
                (1, 28, "text-{{ b }}-700"),
                (1, 45, "border-{{ c }}-300"),
            ],
        ),
        (
            "jinja",
            '<div class="bg-{{ a }}-500 text-{% if ok %}red{% else %}blue{% endif %}-700"></div>',
            set(),
            [
                (1, 13, "bg-{{ a }}-500"),
                (1, 28, "text-{% if ok %}red{% else %}blue{% endif %}-700"),
            ],
        ),
        (
            "jinja",
            '<div class="bg-{{ a }}-500 flex text-{{ b }}-700"></div>',
            {"flex"},
            [(1, 13, "bg-{{ a }}-500"), (1, 33, "text-{{ b }}-700")],
        ),
        (
            "jinja",
            '<div class="bg-{{ a }}-500&#x20;text-{{ b }}-700"></div>',
            set(),
            [(1, 13, "bg-{{ a }}-500"), (1, 33, "text-{{ b }}-700")],
        ),
        (
            "jinja",
            '<div class="bg-{{ a }}-500&#x20;flex&#x20;text&#x2d;'
            '{% if ok %}red{% else %}blue{% endif %}-700"></div>',
            {"flex"},
            [
                (1, 13, "bg-{{ a }}-500"),
                (1, 43, "text&#x2d;{% if ok %}red{% else %}blue{% endif %}-700"),
            ],
        ),
        (
            "md",
            '```jinja\n<div class="bg-{{ a }}-500 text-{{ b }}-700"></div>\n'
            '<div class="bg-{{ a }}-500 text-{% if ok %}red{% else %}blue{% endif %}-700"></div>\n'
            "```",
            set(),
            [
                (2, 13, "bg-{{ a }}-500"),
                (2, 28, "text-{{ b }}-700"),
                (3, 13, "bg-{{ a }}-500"),
                (3, 28, "text-{% if ok %}red{% else %}blue{% endif %}-700"),
            ],
        ),
        (
            "jinja",
            '<div class="bg-{# c #}{{ a }} p-4"></div>',
            {"p-4"},
            [(1, 13, "bg-{# c #}{{ a }}")],
        ),
        (
            "jinja",
            '<div class="bg-{# note #}{{ color }}-500 p-4"></div>',
            {"p-4"},
            [(1, 13, "bg-{# note #}{{ color }}-500")],
        ),
        (
            "jinja",
            '<div class="bg-{# c #}{{ a }}-500 '
            'text-{# d #}{% if ok %}red{% else %}blue{% endif %}-700"></div>',
            set(),
            [
                (1, 13, "bg-{# c #}{{ a }}-500"),
                (1, 35, "text-{# d #}{% if ok %}red{% else %}blue{% endif %}-700"),
            ],
        ),
        (
            "jinja",
            '<div class="{{ a }}-500 text-{{ b }}-700"></div>',
            set(),
            [(1, 13, "{{ a }}-500"), (1, 25, "text-{{ b }}-700")],
        ),
        (
            "jinja",
            '<div class="{{ a }}{# c #}-500 text-{{ b }}-700"></div>',
            set(),
            [(1, 13, "{{ a }}{# c #}-500"), (1, 32, "text-{{ b }}-700")],
        ),
        (
            "jinja",
            '<div class="bg-{# c1 #}{# c2 #}{{ a }}-500 p-4"></div>',
            {"p-4"},
            [(1, 13, "bg-{# c1 #}{# c2 #}{{ a }}-500")],
        ),
        (
            "jinja",
            '<div class="bg-{# c #}{% if ok %}red{% endif %}-500"></div>',
            set(),
            [(1, 13, "bg-{# c #}{% if ok %}red{% endif %}-500")],
        ),
        (
            "jinja",
            '<div class="text{# c #}{% if ok %}-red-500{% endif %}"></div>',
            set(),
            [(1, 13, "text{# c #}{% if ok %}-red-500{% endif %}")],
        ),
        (
            "jinja",
            '<div class="p-4{# c #}{% if ok %} flex{% endif %}"></div>',
            {"flex", "p-4"},
            [],
        ),
        (
            "jinja",
            '<div class="bg-{{ a }}-500 text-   {{ b }}-700"></div>',
            {"text-"},
            [(1, 13, "bg-{{ a }}-500"), (1, 36, "{{ b }}-700")],
        ),
        (
            "jinja",
            '<div class="bg-{# note #}red-500 p-4"></div>',
            {"bg-", "red-500", "p-4"},
            [],
        ),
        (
            "jinja",
            "<div class=\"{{ tw('p-2') }}{{ tw('p-4') }}\"></div>",
            {"p-2", "p-4"},
            [],
        ),
        (
            "jinja",
            "<div class=\"bg-{{ a }}-500 flex {{ tw_merge('p-2', 'p-4') }}\"></div>",
            {"flex", "p-2", "p-4"},
            [(1, 13, "bg-{{ a }}-500")],
        ),
    ]
    for kind, src, expected_cands, expected_dyn in cases:
        res = extract_candidates_from_text(src, kind=kind)
        assert res.candidates == frozenset(expected_cands), (kind, src, res.candidates)
        actual_dyn = [(f.line, f.column, f.snippet) for f in res.dynamic_findings]
        assert actual_dyn == expected_dyn, (kind, src, actual_dyn)


def test_python_sql_linear_and_glued_assign_chains() -> None:
    # SQL false-positive protection vs preserved DML disqualifiers.
    for flagged_src in (
        'x = f"select-none from-{shade}-500"',
        'x = f"Please select from bg-{c}-500"',
    ):
        res = extract_candidates_from_text(flagged_src, kind="py")
        assert len(res.dynamic_findings) == 1, flagged_src

    for sql_src in (
        'x = f"SELECT {cols} FROM {tbl}_{suf}"',
        'x = f"INSERT INTO tbl VALUES ({v}) bg-{c}-500"',
        'x = f"UPDATE tbl SET name={v} bg-{c}-500"',
        'x = f"DELETE FROM tbl WHERE id={v} bg-{c}-500"',
    ):
        res = extract_candidates_from_text(sql_src, kind="py")
        assert res.dynamic_findings == (), sql_src

    # Generalized glued assignment chains.
    for code, expected_cands, expected_dyn_count, expected_kind in [
        ('cls = "bg-"\ncls += "red-"\ncls += c\n', set(), 1, None),
        ('cls: str = "bg-"\ncls += c\n', set(), 1, None),
        (
            'attrs["class"] = "flex bg-"\nattrs["class"] += "red-500"\n',
            {"flex", "bg-red-500"},
            0,
            "dict",
        ),
        ('self.attrs["class"] = "bg-"\nself.attrs["class"] += c\n', set(), 1, None),
        ('a = cls = "bg-"\ncls += c\n', set(), 1, None),
        (
            'cls = "bg-"\ncls += "red-500"\ncls += " border-"\ncls += c\n',
            {"bg-red-500"},
            1,
            "assign",
        ),
        ('cls = "bg-"\ncls += ""\ncls += c\n', set(), 1, None),
        ('cls: str\ncls = "p-4"\n', {"p-4"}, 0, "assign"),
    ]:
        res = extract_candidates_from_text(code, kind="py")
        assert res.candidates == frozenset(expected_cands), (code, res.candidates)
        assert len(res.dynamic_findings) == expected_dyn_count, (code, res.dynamic_findings)
        if expected_kind is not None:
            assert res.elements[0].source_kind == expected_kind, (code, res.elements)


def test_iter3_linear_scaling_bounds() -> None:
    scaling_cases: list[tuple[str, str, int | None, float]] = [
        ("md", " class={" * 4000, 0, 3.0),
        # ~30-45 ms untraced; ~1.7-4.0 s under coverage.py branch tracing (vs >30 s if quadratic).
        ("md", " class={" * 4000 + "}" * 4000, 0, 6.0),
        # ~40 ms untraced; ~3.2 s under coverage.py branch tracing (vs >30 s if quadratic).
        ("mdx", "<a x={" * 4000 + "`", 0, 6.0),
        ("md", "<a " * 4000 + "`", 0, 0.5),
        ("md", "tw(" * 4000, 0, 0.5),
        ("txt", "tw(" * 4000, 0, 0.5),
        ("mdx", "<div className={" + "a ? /[ " * 4000 + "] d} />", 0, 0.5),
        ("py", f'x = f"SELECT{" " * 2000}bg-{{c}}-500"', 1, 0.5),
        ("py", f'x = f"{"SELECT " * 4000}x"', 0, 0.5),
        ("py", f'x = f"{"SELECT " * 4000}bg-{{c}}-500"', 1, 0.5),
        (
            "jinja",
            '<div class="bg-{{ a }}-500' + " text-{{ b }}-700" * 5000 + '"></div>',
            5001,
            0.5,
        ),
        ("jinja", '<div class="bg-' + "{# c #}" * 5000 + '{{ a }}-500"></div>', 1, 0.5),
        ("jinja", '<div class="bg-' + "{# c #}" * 5000 + ' p-4"></div>', 0, 0.5),
    ]
    for kind, src, expected_dyn_len, max_elapsed in scaling_cases:
        t0 = time.perf_counter()
        res = extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:40], elapsed, max_elapsed)
        if expected_dyn_len is not None:
            assert len(res.dynamic_findings) == expected_dyn_len, (kind, src[:40])


def test_scan_sources_lstat_and_monkeypatched_cache_put(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    page = root / "index.html"
    page.write_text('<div class="p-4"></div>', encoding="utf-8")

    # Precompute before monkeypatching os.lstat (Path.resolve calls os.lstat).
    target_page = page.resolve()
    orig_lstat = os.lstat
    orig_open = os.open
    lstat_seen: list[Path] = []
    open_called = False

    def _fake_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if isinstance(path, Path) and path == target_page:
            lstat_seen.append(path)
            return os.stat_result((0o120777, 0, 0, 1, 0, 0, 10, 0, 0, 0))
        return orig_lstat(path, *args, **kwargs)

    def _guard_open(path: Any, flags: int, *args: Any) -> int:
        nonlocal open_called
        if Path(path) == target_page:
            open_called = True
        return orig_open(path, flags, *args)

    monkeypatch.setattr(os, "lstat", _fake_lstat)
    monkeypatch.setattr(os, "open", _guard_open)
    res_lstat = scan_sources(["index.html"], root=root)
    assert lstat_seen == [target_page]
    assert not open_called
    assert res_lstat.files_scanned == 0

    monkeypatch.setattr(os, "lstat", orig_lstat)
    monkeypatch.setattr(os, "open", orig_open)

    # Monkeypatched extractor returning an out-of-root path is rejected via cache.put().
    cache = CandidateCache(".pywind_cache", root=root)

    def _evil_extract(text: str, *, path: Path | None = None, kind: str = "html") -> FileScanResult:
        del text, path, kind
        return FileScanResult(
            path=outside / "evil.html",
            candidates=frozenset({"p-4"}),
            elements=(),
            dynamic_findings=(),
            mtime_ns=0,
            size=0,
            blake2b="",
        )

    monkeypatch.setattr(scanner_mod, "extract_candidates_from_text", _evil_extract)
    with pytest.raises(ConfigError):
        scan_sources(["index.html"], root=root, cache=cache)


def test_iter4_nested_brace_and_jinja_linear_scaling() -> None:
    cases: list[tuple[str, str, float]] = [
        # B1: nested closed JSX braces w/ trailing backtick (~25-77 ms untraced; ~1.4-2.9 s traced).
        ("mdx", ("<a x={ " * 2000) + ("}" * 2000) + "`", 5.0),
        ("mdx", ("<a x={ `${ " * 2000) + ("}`}" * 2000) + "`", 5.0),
        ("mdx", ("<a { " * 2000) + ("}" * 2000) + "`", 5.0),
        ("mdx", ("<a x={ `${ " * 2000) + ("}" * 2000) + "`", 5.0),
        ("mdx", "<a x={ /* <b y={ */ } " + ("<c z={ " * 2000) + ("}" * 2000) + "`", 5.0),
        # B2: nested closed Jinja delimiters with trailing backtick (previously >2 s untraced).
        ("md", ("<a x={{" * 2000) + ("}}" * 2000) + "`", 3.0),
        ("md", ("<a b={{" * 2000) + ("}}" * 2000) + "`", 3.0),
        ("md", ("<a {{" * 2000) + ("}}" * 2000) + "`", 3.0),
        ("md", ("<a x={%" * 2000) + ("%}" * 2000) + "`", 3.0),
        ("md", ("<a x={{" * 2000) + ("}}" * 2000) + " `", 3.0),
        ("md", ("<a x={{ } } " * 2000) + "`", 3.0),
        ("md", ("<a x={{ '" * 2000) + "`", 3.0),
        ("md", ("<a x={{ {% " * 2000) + ("%} }}" * 2000) + "`", 3.0),
        ("md", "`" + ("<a x={{" * 2000) + ("}}" * 2000) + "x", 3.0),
    ]
    for kind, src, max_elapsed in cases:
        t0 = time.perf_counter()
        res = extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:40], elapsed, max_elapsed)
        assert not res.candidates


def test_iter4_brace_memo_and_jinja_closer_soundness() -> None:
    # B1 soundness: quotes and template literals inside JSX braces.
    for src, expected in [
        ('<div className={a ? "}" : "p-4"} />', {"p-4"}),
        ('<div x={a ? "}" : "p-4"} className={a ? "}" : "flex"} />', {"flex"}),
        ('<div className={`${a ? "}`}" : "p-4"}`} />', {"p-4"}),
        ('<div x={a ? "${" : "{"} className="m-2" />', {"m-2"}),
    ]:
        res = extract_candidates_from_text(src, kind="mdx")
        assert res.candidates == frozenset(expected), (src, res.candidates)

    # Direct shared brace_memo/unclosed_braces matches uncached _find_jsx_brace_end.
    jsx_doc = '<a x={ `${a ? "}" : {b: 1}}` } y={ /* <c z={ */ } <d w={ "{" } />'
    unclosed: set[int] = set()
    memo: dict[int, int] = {}
    for idx, ch in enumerate(jsx_doc):
        if ch == "{":
            got = scanner_mod._find_jsx_brace_end(jsx_doc, idx + 1, unclosed, memo)
            ref = scanner_mod._find_jsx_brace_end(jsx_doc, idx + 1)
            assert got == ref, (idx, got, ref)

    # B2 soundness: quotes and nested braces between two <a x={{ openers.
    for doc, st1, st2, exp1, exp2 in [
        ("<a x={{ ' }} <a x={{ }}", 7, 20, -1, 21),
        ("<a x={{ ' }} ' }} <a x={{ }}", 7, 26, 15, 26),
        ("<a x={{ { <a x={{ }} }", 7, 18, -1, 18),
        ("<a x={{ ' <a x={{ }} '", 7, 18, -1, 18),
        ("<a x={{'a { b'}} <a x={{ { '}' } }}", 7, 24, 14, 33),
        ("<a x={{ abc", 7, 9, -1, -1),
    ]:
        cc = scanner_mod._JinjaCloserCache(doc)
        assert cc.find_close(doc, st1, "}}") == exp1, (doc, st1)
        assert cc.find_close(doc, st2, "}}") == exp2, (doc, st2)

    # _dead_positions and shared brace_pairs across }} and %}.
    mixed = "<a x={{ } } <a x={{ {% %} }} <a x={{ } }"
    cc_mixed = scanner_mod._JinjaCloserCache(mixed)
    assert cc_mixed.find_close(mixed, 7, "}}") == -1
    assert cc_mixed.find_close(mixed, 19, "}}") == 26
    assert cc_mixed.find_close(mixed, 22, "%}") == 23
    assert cc_mixed.find_close(mixed, 36, "}}") == -1
    assert cc_mixed.find_close(mixed, 38, "}}") == -1

    # Earlier unclosed quote or <a x=/> does not corrupt later live opening tags.
    unclosed_q_doc = '<a x={{ \' }} <a x={{ }} title="`"> `p-4`'
    assert scanner_mod._blank_inline_code_spans(unclosed_q_doc, enable_jsx=False) == (
        '<a x={{ \' }} <a x={{ }} title="`">      '
    )
    self_close_val_doc = '<a x=/> <a x=a title="`" /> `p-4`'
    assert scanner_mod._blank_inline_code_spans(self_close_val_doc, enable_jsx=False) == (
        '<a x=/> <a x=a title="`" />      '
    )


def test_iter5_null_byte_snippet_sanitization_all_kinds(tmp_path: Path) -> None:
    cases: list[tuple[str, str]] = [
        ("html", '<div class="a\x00{{ c }}-5"></div>'),
        ("htm", '<div class="a\x00{{ c }}-5"></div>'),
        ("jinja", "<div class=\"{{ 'a\x00-' ~ c }}\"></div>"),
        ("svg", '<svg class="a\x00{{ c }}-5"></svg>'),
        ("xml", '<root class="a\x00{{ c }}-5"></root>'),
        ("md", '<div :class="`a\x00${c}-5`"></div>'),
        ("mdx", "<div className={`a\x00${c}-5`}></div>"),
        ("txt", 'class="a\x00{{ c }}-5"'),
        ("html", "<div class=\"{{ 'a\x00%s' % c }}\"></div>"),
        ("html", "<div class=\"{{ 'a\x00{}'.format(c) }}\"></div>"),
        ("html", "<div :class=\"'a\x00-' + c\"></div>"),
    ]
    cache_dir = tmp_path / "cache"
    cache = CandidateCache(cache_dir)
    saved_meta: list[tuple[Path, int, int]] = []
    for idx, (kind, src) in enumerate(cases):
        p = tmp_path / f"f{idx}.{kind}"
        res = extract_candidates_from_text(src, path=p, kind=kind)
        assert res.dynamic_findings, (kind, src)
        for finding in res.dynamic_findings:
            assert "\x00" not in finding.snippet, (kind, src, finding.snippet)
        assert "\ufffd" in res.dynamic_findings[0].snippet, (kind, res.dynamic_findings)
        for cand in res.candidates:
            assert "\x00" not in cand
        cache.put(res)
        saved_meta.append((p, res.mtime_ns, res.size))
    cache.save()
    reloaded = CandidateCache(cache_dir)
    reloaded.load()
    for p, mtime_ns, size in saved_meta:
        assert reloaded.get(p, mtime_ns, size) is not None

    # Entities, lone surrogates, and Python raw null/surrogate remain safe.
    for kind, src in [
        ("html", '<div class="a&#0;{{ c }}-5"></div>'),
        ("html", '<div class="a&#x0;{{ c }}-5"></div>'),
        ("html", "<div class=\"{{ 'a&#0;-' ~ c }}\"></div>"),
        ("html", '<div class="a\ud800{{ c }}-5"></div>'),
        ("py", 'x = "a\x00b"'),
        ("py", 'x = "a\ud800b"'),
    ]:
        res = extract_candidates_from_text(src, kind=kind)
        CandidateCache().put(res)
        for finding in res.dynamic_findings:
            assert "\x00" not in finding.snippet
    assert scanner_mod._collapse_snippet("\x00" * 200).startswith("\ufffd")
    assert len(scanner_mod._collapse_snippet("\x00" * 200)) == scanner_mod._MAX_SNIPPET_LEN


def test_iter5_linear_scaling_all_defect_classes() -> None:
    n = 2000
    cases: list[tuple[str, str, float]] = [
        # B3 / D3 / Q1c: Jinja comment #} in MD and HTML.
        ("md", ("<a x={# " * n) + "`", 3.0),
        ("md", ("<a x={# " * n) + ("#}" * n) + "`", 3.0),
        ("html", '<div class="' + ("{#" * n), 3.0),
        ("html", '<div :class="' + ("{# " * n) + '"', 3.0),
        # Q1a / Q1b: unclosed and EOF-closed escaped quotes inside Jinja (MD/MDX/HTML).
        ("md", ("<a x={{ \\' }}" * n) + "`", 3.0),
        ("mdx", ("<a x={{ \\' }}" * n) + "`", 3.0),
        ("md", ('<a x={{ \\" }}' * n) + "`", 3.0),
        ("md", ("<a x={% \\' %}" * n) + "`", 3.0),
        ("md", ('<a x={% \\" %}' * n) + "`", 3.0),
        ("md", ("<a x={{ ' " + "<a x={{ \\' " * n + " '`"), 3.0),
        ("html", '<div class="' + "{{ ' " + ("{{ \\' " * n) + " '", 3.0),
        ("md", "<a x={{ { ' " + ("<a x={{ { \\' " * n) + " ' " + ("a" * n) + " } `", 3.0),
        # N1 / N2: matched Jinja {% %} with neutral tails.
        ("md", ("<a x={% } " * n) + "%}", 3.0),
        ("md", ("<a x={% " * n) + ("} " * n) + "%}", 3.0),
        # B4 / D1 / D2 / D4 / N5: JSX regex, quotes, templates, comments, closed pads, hopping.
        ("mdx", ("<a x={/[}" * n) + "`", 3.0),
        ("mdx", "<a x={/[}" * n, 3.0),
        ("mdx", ("<a x={return /[}" * n) + "`", 3.0),
        ("mdx", ("<a x={/[/}" * n) + "`", 3.0),
        ("mdx", ("<a x={`\\`" * n) + "`", 3.0),
        ("mdx", ("<a x={'\\'" * n) + "`", 3.0),
        ("mdx", ('<a x={"\\"' * n) + "`", 3.0),
        ("mdx", ("<a x={ '\\' " * n) + ("}" * n) + "`", 3.0),
        ("mdx", ("<a x={ `\\` " * n) + ("}" * n) + "`", 3.0),
        ("mdx", ("<div x={ `${ '\\' " * n) + ("}`}" * n) + "`", 3.0),
        ("mdx", ("<a x={/*}" * n) + "`", 3.0),
        ("mdx", ("<a x={/* " * n) + ("*/ }" * n) + "`", 3.0),
        ("mdx", ("<a x={ // " * n) + "`", 3.0),
        ("mdx", ("<a x={/a/;/b" * n) + "`", 3.0),
        ("mdx", ("<a x={/[/" * n) + ("a" * n) + "]/" + "}" + "`", 3.0),
        ("mdx", ("<a x={/[a/" * n) + "]/" + "}" + "`", 3.0),
        ("mdx", ("<a x={ /* " * n) + ("*/ " * n) + ("a" * n) + "}" + "`", 3.0),
        ("mdx", ("<a x={ /* " * n) + "*/ " + (" " * n) + "}" + "`", 3.0),
        ("mdx", "<a x={ ' " + ("<a x={ \\' " * n) + "' " + ("a" * n) + "}" + "`", 3.0),
        ("mdx", ("<a x={ // " * n) + "\n " + ("a" * n) + "}" + "`", 3.0),
        ("mdx", ("<a x={ `\\` " * n) + "` " + ("a" * n) + "}" + "`", 3.0),
        ("mdx", ("<a x={ `${ /* " * n) + "*/ " + ("a" * n) + "}`}" + "`", 3.0),
        ("mdx", "```jsx\n" + ("<a x={/[} " * n) + "\n```", 3.0),
        ("mdx", "<a " + ("x={/[} " * n) + "/>", 3.0),
        # B5 / D5 / N3 / N4: bound attr quotes, templates, regexes, hopping across all kinds.
        ("md", ('<a :class="/[ "' * n) + "`", 3.0),
        ("md", ('<a :class="/[/ "' * n) + "`", 3.0),
        ("md", ('<a :class="/[/' * n) + ("a" * n) + "]/" + "`", 3.0),
        ("md", ("<a :class=\"'\\'\"" * n) + "`", 3.0),
        ("md", ('<a :class="`\\`"' * n) + "`", 3.0),
        ("md", "<a " + (':class="/[ " ' * n) + "/>", 3.0),
        ("html", '<a :class="/[ "' * n, 3.0),
        ("html", "<a :class=\"'\\'\"" * n, 3.0),
        ("html", '<a :class="`\\`"' * n, 3.0),
        ("html", '<a :class="return /[ "' * n, 3.0),
        ("jinja", "<a :class=\"'\\'\"" * n, 3.0),
        ("svg", '<a :class="/[ "' * n, 3.0),
        ("xml", "<a :class=\"'\\'\"" * n, 3.0),
        # _scan_js_class_expr nested template literal memoization.
        ("mdx", "<div className={`" + ("${ /* " * n) + "*/ " + ("a" * n) + "}`}/>", 3.0),
        # Q4: _scan_markup next_lt / next_brace caching.
        ("html", ("{ " * 32000) + "<", 3.0),
        ("html", ("< " * 32000) + "{", 3.0),
        ("mdx", ("{ " * 32000) + "<", 3.0),
    ]
    for kind, src, max_elapsed in cases:
        t0 = time.perf_counter()
        extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:48], elapsed, max_elapsed)


def test_iter5_soundness_isolation_and_backtick_separation() -> None:
    # Backtick separation: JSX parses ${...} whereas bound attr ignores ${...}.
    bt_wrap = '{`${"`"}`"\''
    memo = scanner_mod._JsScanMemo(bt_wrap)
    assert scanner_mod._find_jsx_brace_end(bt_wrap, 1, js_memo=memo) == -1
    assert memo.tmpl_state_exit
    assert (
        scanner_mod._find_bound_attr_quote_end(
            bt_wrap, 1, "'", None, fallback_unclosed=False, js_memo=memo
        )
        == 10
    )
    bt_rev = '{`${"`"}`}'
    memo_rev = scanner_mod._JsScanMemo(bt_rev)
    assert (
        scanner_mod._find_bound_attr_quote_end(
            bt_rev, 1, "'", None, fallback_unclosed=False, js_memo=memo_rev
        )
        == -1
    )
    assert scanner_mod._find_jsx_brace_end(bt_rev, 1, js_memo=memo_rev) == 9

    # fallback_unclosed=False vs True on same _JsScanMemo (-2 vs -1 outcomes).
    doc_fb = "a ' \"x"
    memo_fb = scanner_mod._JsScanMemo(doc_fb)
    assert (
        scanner_mod._find_bound_attr_quote_end(
            doc_fb, 0, '"', None, fallback_unclosed=False, js_memo=memo_fb
        )
        == -1
    )
    assert (
        scanner_mod._find_bound_attr_quote_end(
            doc_fb, 0, '"', None, fallback_unclosed=True, js_memo=memo_fb
        )
        == 4
    )
    doc_eof = "abcdef"
    memo_eof = scanner_mod._JsScanMemo(doc_eof)
    assert (
        scanner_mod._find_bound_attr_quote_end(
            doc_eof, 0, '"', None, fallback_unclosed=False, js_memo=memo_eof
        )
        == -1
    )
    assert scanner_mod._find_bound_attr_quote_end(
        doc_eof, 0, '"', None, fallback_unclosed=True, js_memo=memo_eof
    ) == len(doc_eof)

    # Valid sibling tags after escaped/unclosed quotes and regex literals still extract classes.
    for kind, src, expected in [
        ("html", '<a :class="\'don\\\'t\'" class="p-4">', {"p-4"}),
        ("html", "<a x={{ 'don\\'t' }} class=\"flex\">", {"flex"}),
        ("html", '<a :class="\'\\\' " > <div class="real"></div>', {"real"}),
        ("html", "<a x={{ ' \\\\' }} class=\"m-2\">", {"m-2"}),
        ("mdx", '<div x={/[a]b/[c]/gi} className="gap-2" />', {"gap-2"}),
        ("mdx", '<div x={/* } */} className="mt-4" />', set()),
        ("mdx", '<div x={ /* } */ } className="mt-4" />', {"mt-4"}),
        ("mdx", '<div x={`// } ${`inner`} "`} className="pb-2" />', {"pb-2"}),
    ]:
        res = extract_candidates_from_text(src, kind=kind)
        assert expected <= res.candidates, (kind, src, res.candidates)

    # _JsScanMemo / _JinjaCloserCache buffer identity isolation.
    buf = "<a x={/*} x={{ ' }} />"
    buf_copy = "".join(list(buf))
    other_jm = scanner_mod._JsScanMemo(buf)
    other_cc = scanner_mod._JinjaCloserCache(buf)
    assert other_jm.find_block_comment_end(buf_copy, 0) == buf_copy.find("*/", 0)
    assert other_jm.find_line_comment_end(buf_copy, 0) == buf_copy.find("\n", 0)
    scanner_mod._find_jsx_brace_end(buf_copy, 6, js_memo=other_jm)
    scanner_mod._build_jsx_brace_map(buf_copy, frozenset({5}), 0, js_memo=other_jm)
    scanner_mod._skip_js_regex_literal(buf_copy, 0, other_jm)
    scanner_mod._find_bound_attr_quote_end(buf_copy, 0, '"', other_cc, js_memo=other_jm)
    scanner_mod._scan_markup(
        buf_copy,
        scanner_mod._ScanCollector(Path("x.html"), buf_copy),
        source_kind="html",
        closer_cache=other_cc,
        js_memo=other_jm,
    )
    assert not other_jm.brace_memo
    assert not other_jm.unclosed_braces
    assert not other_jm.regex_class_memo
    assert not other_jm.quote_end
    assert not other_jm.flat_backtick_end
    assert not other_jm.brace_state_exit
    assert not other_jm.tmpl_state_exit
    assert not other_jm.bound_attr_results
    assert not other_cc._dead_from
    assert not other_cc._matched_span
    assert not other_cc._neutral_results
    assert not other_cc._quote_end
    assert not other_cc._brace_pairs
    assert not other_cc._brace_exit
    assert not other_cc._unclosed_braces

    # Pre-warmed _JsScanMemo preserves nested closed target inside unclosed outer target.
    nest_doc = '<div className={ a ? <span className={"p-4"} /> : 1'
    opens = frozenset(i for i, c in enumerate(nest_doc) if c == "{")
    jm_nest = scanner_mod._JsScanMemo(nest_doc)
    assert scanner_mod._find_jsx_brace_end(nest_doc, min(opens) + 1, js_memo=jm_nest) == -1
    got_map = scanner_mod._build_jsx_brace_map(nest_doc, opens, 0, js_memo=jm_nest)
    ref_map = scanner_mod._scan_jsx_braces(
        nest_doc, 0, target_open_indices=opens, single_open_idx=None
    )
    assert got_map == ref_map
    assert len(got_map) == 1

    # _SubstrFindCache boundary cases: negative start, EOF, overlapping needles, reverse probes.
    for text, needle in [("#}#}", "#}"), ("a#}", "#}"), ("\n\n", "\n"), ("/*/*/", "*/")]:
        sc = scanner_mod._SubstrFindCache(needle)
        for st in [len(text) + 2, len(text), len(text) - 1, 2, 1, 0, -1, -3]:
            assert sc.find(text, st) == text.find(needle, st), (text, needle, st)


def test_iter5_differential_fuzz_memos() -> None:
    rng = random.Random(20261229)  # noqa: S311

    for _ in range(300):
        needle = rng.choice(["#}", "*/", "\n"])
        text = "".join(
            rng.choices(["a", " ", "#", "}", "*", "/", "\n", "\r"], k=rng.randint(0, 50))
        )
        sc = scanner_mod._SubstrFindCache(needle)
        starts = [rng.randint(-4, len(text) + 4) for _ in range(16)]
        if rng.random() < 0.4:
            starts.sort(reverse=True)
        for st in starts:
            assert sc.find(text, st) == text.find(needle, st)

    j_alpha = ["{", "}", "%", "#", "'", '"', "\\", "a", " ", "{{", "{%", "{#", "}}", "%}", "#}"]
    for _ in range(300):
        text = "".join(rng.choices(j_alpha, k=rng.randint(0, 40)))
        cc = scanner_mod._JinjaCloserCache(text)
        ref_cc = scanner_mod._JinjaCloserCache(None)
        for _ in range(16):
            st = rng.randint(0, len(text) + 2)
            closer = rng.choice(["}}", "%}", "#}"])
            assert cc.find_close(text, st, closer) == ref_cc.find_close(text, st, closer)

    js_alpha = [
        "{",
        "}",
        "'",
        '"',
        "`",
        "\\",
        "/",
        "*",
        "[",
        "]",
        "\n",
        "\r",
        "${",
        "/*",
        "*/",
        "//",
        "++",
        "--",
        ".",
        ";",
        "a",
        " ",
        "return ",
        "{{",
        "}}",
        "{%",
        "%}",
        "{#",
        "#}",
    ]
    for _ in range(300):
        text = "".join(rng.choices(js_alpha, k=rng.randint(0, 45)))
        memo = scanner_mod._JsScanMemo(text)
        cc = scanner_mod._JinjaCloserCache(text)
        positions = list(range(len(text)))
        rng.shuffle(positions)
        for pos in positions[:16]:
            ch = text[pos]
            if ch == "{":
                assert scanner_mod._find_jsx_brace_end(
                    text, pos + 1, js_memo=memo
                ) == scanner_mod._find_jsx_brace_end(text, pos + 1)
            elif ch == "/":
                assert scanner_mod._skip_js_regex_literal(
                    text, pos, memo
                ) == scanner_mod._skip_js_regex_literal(text, pos)
            q = rng.choice(["'", '"'])
            fb = rng.choice([False, True])
            use_cc = cc if rng.random() < 0.5 else None
            got_b = scanner_mod._find_bound_attr_quote_end(
                text, pos, q, use_cc, fallback_unclosed=fb, js_memo=memo
            )
            ref_b = scanner_mod._find_bound_attr_quote_end(
                text,
                pos,
                q,
                None if use_cc is None else scanner_mod._JinjaCloserCache(None),
                fallback_unclosed=fb,
            )
            assert got_b == ref_b
        braces = [i for i, c in enumerate(text) if c == "{"]
        if braces:
            subset = frozenset(rng.sample(braces, k=rng.randint(1, len(braces))))
            assert scanner_mod._build_jsx_brace_map(
                text, subset, 0, js_memo=memo
            ) == scanner_mod._scan_jsx_braces(
                text, 0, target_open_indices=subset, single_open_idx=None
            )


def test_iter6_b6_dead_attr_pos_scaling_and_soundness() -> None:
    n = 2000
    cases: list[tuple[str, str, float]] = [
        ("md", ("<a x={# " * n) + "#} " + "a" * n + "`", 3.0),
        ("mdx", ("<a x={# " * n) + "#} " + "a" * n + "`", 3.0),
        ("md", ("<a x={# " * n) + "#} " + "y='ok' " * n + "`", 3.0),
        ("md", ("<a x={{ } } " * n) + "}} " + "b " * n + "`", 3.0),
        ("md", ("<a x={% } " * n) + "%} " + "a" * n + "`", 3.0),
        ("md", ("<a x={# " * n) + "#} " + " " * n + "`", 3.0),
        ("md", ("<a x={# " * n) + "#} z=" + " " * n + "`", 3.0),
        ("md", ("<a {# " * n) + "#} " + "a" * n + "`", 3.0),
        ("md", ("<a {# " * n) + "#} " + "b " * n + "`", 3.0),
        ("md", ("<a x={# " * n) + "#} " + 'z="1" ' * n + "`", 3.0),
        ("md", ("<a x={# " * n) + "#} " + "k='v' " * n + "`", 3.0),
        ("md", ("<a x=a{% } " * n) + "%} " + "a" * n + "`", 3.0),
        ("md", ("<a x=a{% } " * n) + "%} " + "b " * n + "`", 3.0),
        ("md", ('<a :class="/[/ ' * n) + ']/" ' + "b " * n + "`", 3.0),
        ("mdx", ('<a :class="/[/ ' * n) + ']/" ' + "a" * n + "`", 3.0),
        ("md", ('<a :class="/[/ ' * n) + ']/" ' + "y='ok' " * n + "`", 3.0),
    ]
    for kind, src, max_elapsed in cases:
        t0 = time.perf_counter()
        extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:48], elapsed, max_elapsed)

    # Soundness: dead_attr_pos never suppresses valid tags or closing '>' / '/>',
    # and stays strictly separate from dead_unquoted (where '=' fails the tag).
    for kind, src, expected in [
        ("md", '<a x={# #} "bad <div class="p-4">hi</div> `c`', {"p-4"}),
        ("md", '<a x={# #}   class="mt-2" /> `c`', {"mt-2"}),
        ("md", '<a x={# #} class="flex">ok</a> `c`', {"flex"}),
        ("md", '<a x={# #} "bad <b class="after-ok">hi</b> `c`', {"after-ok"}),
        ("mdx", '<a :class="/[/ ]/" "bad <div className="gap-3" /> `c`', {"gap-3"}),
    ]:
        res = extract_candidates_from_text(src, kind=kind)
        assert expected <= res.candidates, (kind, src, res.candidates)
    # _blank_inline_code_spans keeps live tags unblanked even after a failed prefix.
    raw_md = '<a x={# #} "bad <b class="ok"> `c`</b>'
    assert '<b class="ok">' in scanner_mod._blank_inline_code_spans(raw_md)

    sep_doc = "<a x=a=b> <a a=b>"
    dead_unq: set[int] = set()
    dead_attr: set[int] = set()
    assert (
        scanner_mod._match_md_opening_tag(
            sep_doc, 0, dead_unquoted=dead_unq, dead_attr_pos=dead_attr
        )
        is None
    )
    assert scanner_mod._match_md_opening_tag(
        sep_doc, sep_doc.rfind("<a"), dead_unquoted=dead_unq, dead_attr_pos=dead_attr
    ) == (len(sep_doc), "a", False)

    # Post-whitespace dead_attr_pos hit path (j != ws_start).
    ws_doc = "<a   class=x"
    dead_ws: set[int] = set()
    assert scanner_mod._match_md_opening_tag(ws_doc, 0, dead_attr_pos=dead_ws) is None
    assert 5 in dead_ws
    assert scanner_mod._match_md_opening_tag(ws_doc, 0, dead_attr_pos={5}) is None


def test_iter6_defect1_bound_attr_distance_threshold_scaling() -> None:
    n = 2000
    cases: list[tuple[str, str, float]] = [
        ("md", ('<a :class="{#' * n) + "#}" + (" " * (8 * n)) + '"`', 3.0),
        ("md", ('<a :class="{#' * n) + "#}" + ("x" * (8 * n)) + '"`', 3.0),
        ("mdx", ('<a :class="{#' * n) + "#}" + ("x" * (8 * n)) + '"`', 3.0),
        ("md", ('<a :class="{{ ' * n) + ("} " * n) + "}}" + ("x" * (8 * n)) + '"`', 3.0),
        ("md", ("<a :class=\"{{ '\\'" * n) + "'}}" + ("x" * (8 * n)) + '"`', 3.0),
        ("md", ('<a :class="/[/' * n) + "]/+" + ("x" * (8 * n)) + '"`', 3.0),
        ("md", ('<a :class="/[/' * n) + "]/+" + (" " * (8 * n)) + '"`', 3.0),
        ("md", ('<a :class="/[/' * n) + "]/" + (" " * (8 * n)) + '"`', 3.0),
        ("md", ('<a :class="{{ ' * n) + ("} " * n) + "}}" + (" " * (8 * n)) + '"`', 3.0),
        ("md", ("<a :class='{#" * n) + "#}" + (" " * (8 * n)) + "'`", 3.0),
    ]
    for kind, src, max_elapsed in cases:
        t0 = time.perf_counter()
        extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:48], elapsed, max_elapsed)

    # Single jump followed by long whitespace tail commits val_start and post-jump state.
    s1 = ('<a :class="{#' * 100) + "#}" + (" " * 800) + '"`'
    m1 = scanner_mod._JsScanMemo(s1)
    end1 = scanner_mod._find_bound_attr_quote_end(
        s1, 11, '"', scanner_mod._JinjaCloserCache(s1), fallback_unclosed=False, js_memo=m1
    )
    assert end1 == 2102
    cached_map = m1.bound_attr_results[('"', True)]
    assert cached_map
    assert len(cached_map) >= 2


def _assert_substr_cache_avl_invariants(cache: scanner_mod._SubstrFindCache, text: str) -> None:
    starts = cache._starts
    ends = cache._ends
    left = cache._left
    right = cache._right
    height = cache._height
    dead = cache._dead_from
    count = len(starts)
    assert len(ends) == count
    assert len(left) == count
    assert len(right) == count
    assert len(height) == count
    if count == 0:
        assert cache._root == -1
        return
    assert 0 <= cache._root < count

    # Iterative in-order check: strict disjoint sorted order, bounds, dead_from.
    visited: set[int] = set()
    stack: list[int] = []
    cur = cache._root
    prev_end = -1
    while cur != -1 or stack:
        while cur != -1:
            assert 0 <= cur < count
            assert cur not in visited
            visited.add(cur)
            stack.append(cur)
            cur = left[cur]
        node = stack.pop()
        st = starts[node]
        en = ends[node]
        assert 0 <= st <= en < len(text)
        assert prev_end < st
        if dead is not None:
            assert en < dead
        prev_end = en
        cur = right[node]
    assert len(visited) == count

    # Iterative post-order check: exact AVL height and balance factor in [-1, 1].
    post_stack: list[tuple[int, bool]] = [(cache._root, False)]
    while post_stack:
        node, expanded = post_stack.pop()
        if expanded:
            ln = left[node]
            rn = right[node]
            lh = height[ln] if ln != -1 else 0
            rh = height[rn] if rn != -1 else 0
            assert height[node] == max(lh, rh) + 1
            assert -1 <= lh - rh <= 1
        else:
            post_stack.append((node, True))
            if right[node] != -1:
                post_stack.append((right[node], False))
            if left[node] != -1:
                post_stack.append((left[node], False))

    assert height[cache._root] <= int(1.45 * math.log2(count + 2)) + 1


def _bfs_midpoint_order(count: int) -> list[int]:
    order: list[int] = []
    ranges: list[tuple[int, int]] = [(0, count - 1)]
    head = 0
    while head < len(ranges):
        lo, hi = ranges[head]
        head += 1
        if lo > hi:
            continue
        mid = (lo + hi) // 2
        order.append(mid)
        if lo <= mid - 1:
            ranges.append((lo, mid - 1))
        if mid + 1 <= hi:
            ranges.append((mid + 1, hi))
    return order


def test_iter6_defect2_substr_find_cache_multi_interval_scaling_and_fuzz() -> None:
    n = 4000
    cases: list[tuple[str, str, float]] = [
        ("md", ("<a {# " * n) + "#} {# " + ("a" * (8 * n)) + "#}`", 3.0),
        ("mdx", ("<a {# " * n) + "#} {# " + ("a" * (8 * n)) + "#}`", 3.0),
        ("md", ("<a x=a{# " * n) + "#} {# " + ("a" * (8 * n)) + "#}`", 3.0),
        ("md", ('<a :class="{# ' * n) + "#} {# " + ("a" * (8 * n)) + '#}"`', 3.0),
        ("md", ("<a {# " * n) + "#} {# " + ("a" * (100000 - 6 * n - 10)) + "#}`", 3.0),
    ]
    for kind, src, max_elapsed in cases:
        t0 = time.perf_counter()
        extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:48], elapsed, max_elapsed)

    # Direct alternating distant probes keep only 2 disjoint intervals.
    alt_text = ("x" * 2000) + "#}" + ("y" * 2000) + "#}"
    sc_alt = scanner_mod._SubstrFindCache("#}")
    for k in range(1000):
        assert sc_alt.find(alt_text, k) == 2000
        assert sc_alt.find(alt_text, 2002 + k) == 4002
    assert len(sc_alt._starts) == 2
    _assert_substr_cache_avl_invariants(sc_alt, alt_text)

    # Empty needle & dead_from == 0 edge cases.
    sc_empty = scanner_mod._SubstrFindCache("")
    for st in (-3, -1, 0, 2, 3, 4):
        assert sc_empty.find("abc", st) == "abc".find("", st)
    sc_miss = scanner_mod._SubstrFindCache("#}")
    assert sc_miss.find("abcdef", 0) == -1
    assert sc_miss._dead_from == 0
    assert sc_miss.find("abcdef", 3) == -1
    _assert_substr_cache_avl_invariants(sc_miss, "abcdef")

    # 1,600-trial differential fuzz across overlapping needles & probe orders.
    rng = random.Random(20261230)  # noqa: S311
    needles = ["", "a", "aa", "aaa", "aba", "#}", "}}", "*/", "\n", "abc"]
    alphabet = ["a", "b", "c", "#", "}", "*", "/", "\n", " "]
    for _ in range(1600):
        needle = rng.choice(needles)
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 60)))
        cache = scanner_mod._SubstrFindCache(needle)
        probes = [rng.randint(-5, len(text) + 5) for _ in range(24)]
        mode = rng.choice(["random", "reverse", "forward", "alternating", "mid", "outside_in"])
        if mode == "reverse":
            probes.sort(reverse=True)
        elif mode == "forward":
            probes.sort()
        elif mode in {"alternating", "outside_in"}:
            probes.sort()
            alt_probes: list[int] = []
            lo, hi = 0, len(probes) - 1
            while lo <= hi:
                alt_probes.append(probes[lo])
                if lo != hi:
                    alt_probes.append(probes[hi])
                lo += 1
                hi -= 1
            probes = alt_probes
        elif mode == "mid":
            probes.sort()
            probes = [probes[i] for i in _bfs_midpoint_order(len(probes))]
        for st in probes:
            assert cache.find(text, st) == text.find(needle, st), (needle, text, st)
        if needle:
            _assert_substr_cache_avl_invariants(cache, text)


def test_iter7_substr_find_cache_avl_and_dos_regressions() -> None:
    # End-to-end regressions for B7 (SHIFT_hash, SHIFT_nl), B1 (nested {{ }}{#a#}"),
    # and challenger_m2_11 NEW-1 (md_50x, mdx_50x, md_jinja_rev_tight_a).
    # Thresholds accommodate coverage.py branch-tracing overhead (e.g., mdx_50x
    # is ~0.55s untraced, ~34s traced due to _scan_jsx_braces char-by-char loop).
    e2e_cases: list[tuple[str, str, float]] = [
        ("md", '<a y="' + ("<b {# #} " * 16000) + '" ' + ("{# #} " * 16000) + "`", 15.0),
        ("md", '<a y="' + ("<b {# #} " * 32000) + '" ' + ("{# #} " * 32000) + "`", 30.0),
        ("mdx", '<a y="' + ("<b x={//\n} " * 16000) + '" ' + ("{//\n} " * 16000) + "`", 30.0),
        ("md", ("<a x={{" * 40000) + " " + ('}}{#a#}"' * 40000) + "`", 25.0),
        ("mdx", ("<a x={{" * 40000) + " " + ('}}{#a#}"' * 40000) + "`", 25.0),
        ("md", ("<a {{{" * 1000) + ("}}}" + "{#a#}" * 50) * 1000 + "`", 25.0),
        ("mdx", ("<a x={" * 1000) + ("} " + "{#a#}" * 50) * 1000 + "`", 90.0),
        ("md", ("<a {{{" * 16000) + ("}}}{#a#}" * 16000) + "`", 25.0),
    ]
    for kind, src, max_elapsed in e2e_cases:
        t0 = time.perf_counter()
        extract_candidates_from_text(src, kind=kind)
        elapsed = time.perf_counter() - t0
        assert elapsed < max_elapsed, (kind, src[:48], len(src), elapsed, max_elapsed)

    # Direct _SubstrFindCache adversarial insert orders: verify exact parity with
    # str.find and AVL height bound <= int(1.45 * log2(k + 2)) + 1.
    def _outside_in_order(count: int) -> list[int]:
        order: list[int] = []
        lo, hi = 0, count - 1
        while lo <= hi:
            order.append(lo)
            if lo != hi:
                order.append(hi)
            lo += 1
            hi -= 1
        return order

    def _alt_mid_order(count: int) -> list[int]:
        mid = count // 2
        order: list[int] = []
        for offset in range(mid):
            order.append(offset)
            if mid + offset < count:
                order.append(mid + offset)
        if count % 2 == 1:
            order.append(count - 1)
        return order

    direct_cases: list[tuple[str, int, list[int]]] = [
        ("rev", 32000, list(range(31999, -1, -1))),
        ("outside_in", 16000, _outside_in_order(16000)),
        ("bfs_mid", 16000, _bfs_midpoint_order(16000)),
        ("alt_mid", 8000, _alt_mid_order(8000)),
        ("fwd", 8000, list(range(8000))),
    ]
    for label, count, order in direct_cases:
        text = "x#}" * count
        cache = scanner_mod._SubstrFindCache("#}")
        t0 = time.perf_counter()
        for idx in order:
            pos = idx * 3 + 1
            assert cache.find(text, pos) == pos
        elapsed = time.perf_counter() - t0
        assert elapsed < 20.0, (label, count, elapsed)
        assert len(cache._starts) == count
        assert cache._height[cache._root] <= int(1.45 * math.log2(count + 2)) + 1
        _assert_substr_cache_avl_invariants(cache, text)

        # Leftward extension into existing nodes updates _starts in place (no new node).
        ext_pos = 0
        assert cache.find(text, ext_pos) == 1
        assert len(cache._starts) == count
        # Cache hit on extended start returns the exact match immediately.
        assert cache.find(text, 0) == 1
        assert cache.find(text, 1) == 1

    # Explicit LR and RL rotation coverage with tiny deterministic trees.
    lr_text = "x#}" * 5
    lr_cache = scanner_mod._SubstrFindCache("#}")
    for idx in (4, 0, 2, 1, 3):
        assert lr_cache.find(lr_text, idx * 3 + 1) == idx * 3 + 1
    _assert_substr_cache_avl_invariants(lr_cache, lr_text)

    rl_text = "x#}" * 5
    rl_cache = scanner_mod._SubstrFindCache("#}")
    for idx in (0, 4, 2, 3, 1):
        assert rl_cache.find(rl_text, idx * 3 + 1) == idx * 3 + 1
    _assert_substr_cache_avl_invariants(rl_cache, rl_text)

    # Disjoint insert between an existing interval and _dead_from (dead is not None).
    dead_text = "a#}" + ("x" * 10) + "#}" + ("y" * 5)
    dead_cache = scanner_mod._SubstrFindCache("#}")
    assert dead_cache.find(dead_text, 15) == -1
    assert dead_cache._dead_from == 15
    assert dead_cache.find(dead_text, 5) == 13
    assert dead_cache.find(dead_text, 0) == 1
    assert dead_cache.find(dead_text, 14) == -1
    _assert_substr_cache_avl_invariants(dead_cache, dead_text)

    # Overlapping needle ("aa") with successor-bounded insert and left-extension.
    ov_text = "baaaab"
    ov_cache = scanner_mod._SubstrFindCache("aa")
    assert ov_cache.find(ov_text, 3) == 3
    assert ov_cache.find(ov_text, 1) == 1
    assert ov_cache.find(ov_text, 0) == 1
    assert ov_cache.find(ov_text, 2) == 2
    assert ov_cache.find(ov_text, 4) == -1
    _assert_substr_cache_avl_invariants(ov_cache, ov_text)


def test_m8a_unclosed_bracket_linear_time_and_empty_leading_brace_slash() -> None:
    import time

    from pywind.scanner import _parse_segment_atoms

    start = time.perf_counter()
    atoms = _parse_segment_atoms("[" * 4000)
    elapsed = time.perf_counter() - start
    assert len(atoms) == 4000
    assert elapsed < 0.1, f"unclosed bracket parsing too slow: {elapsed:.4f}s"

    assert _parse_segment_atoms("[!]") == ("[", "!", "]")
    assert _parse_segment_atoms("[]") == ("[", "]")
    assert len(_parse_segment_atoms("[]a]")) == 1

    assert _expand_braces("{a,}/c.html") == ["a/c.html", "c.html"]
    assert _expand_braces("{,a}/c.html") == ["c.html", "a/c.html"]
    assert _expand_braces("{{a,},b}/c.html") == ["a/c.html", "c.html", "b/c.html"]
    assert _expand_braces("{,}/c.html") == ["c.html"]
    assert _expand_braces("{,a}{b,}/c.html") == ["b/c.html", "c.html", "ab/c.html", "a/c.html"]
    assert _expand_braces("{/etc,src}/a.html") == ["/etc/a.html", "src/a.html"]
    assert _expand_braces("/{a,}/c.html") == ["/a/c.html", "//c.html"]
    assert _expand_braces("{a,}/{/etc,ok}.html") == [
        "a//etc.html",
        "a/ok.html",
        "/etc.html",
        "ok.html",
    ]
