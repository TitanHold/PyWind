"""Tier 3 opaque-box E2E tests: 16 cross-feature pairwise combinations (P01-P16)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import css_inspect
import pytest
from helpers import (
    assert_minified_css,
    bump_mtime,
    extract_link_hrefs,
    find_pywind_cli,
    run_cli,
    run_python_subprocess,
    stop_watcher,
    wait_for_text,
)


@pytest.mark.tier3
def test_p01_theme_opacity_layer_and_minify() -> None:
    import pywind

    res = pywind.compile(
        css='@import "pywind"; @theme { --color-brand: #0b6680; }',
        classes="bg-brand/80 text-brand/50",
        minify=True,
        preflight=False,
    )
    css = str(res)
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.get_layer_blocks(css, "utilities")
    assert "color-mix(in srgb" in css
    assert "color-mix(in oklab" in css
    assert "#0b6680" in css


@pytest.mark.tier3
def test_p02_custom_utility_stacked_variants_and_important() -> None:
    import pywind

    css_input = '@import "pywind"; @utility tab-* { tab-size: --value(integer); }'
    res = pywind.compile(
        css=css_input,
        classes="dark:md:hover:tab-4! dark:md:hover:p-2",
        preflight=False,
    )
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.find_duplicate_at_blocks(css) == []
    tab_rules = css_inspect.find_rules(css, selector_contains=r"tab-4\!", layer="utilities")
    assert tab_rules
    assert css_inspect.rule_has_decl(tab_rules[0][1], "tab-size", value_exact="4", important=True)


@pytest.mark.tier3
def test_p03_custom_variant_group_hover_data_and_has() -> None:
    import pywind

    css_input = (
        '@import "pywind"; '
        "@custom-variant theme-midnight (&:where(.theme-midnight, .theme-midnight *));"
    )
    classes = "theme-midnight:group-hover:has-[:checked]:bg-teal-700 data-[open]:flex"
    res = pywind.compile(css=css_input, classes=classes, preflight=False)
    css = str(res)
    assert res.unknown_candidates == ()
    assert ":where(.theme-midnight, .theme-midnight *)" in css
    assert ":where(.group):hover" in css
    assert ":has(" in css
    assert "[data-open]" in css


@pytest.mark.tier3
def test_p04_source_inline_dead_class_and_check(make_project) -> None:
    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/app.css"\n'
            'sources = ["templates/**/*.html", "src/**/*.py"]\n'
        ),
        files={
            "styles/input.css": (
                '@import "pywind";\n@source inline("{hover:,}bg-emerald-{600,700}");\n'
            ),
            "templates/page.html": '<div class="flex">hi</div>\n',
            "src/dyn.py": 'def cls(c: str) -> str:\n    return f"bg-{c}-500"\n',
        },
    )
    assert run_cli(["build"], cwd=root).returncode == 0
    css = (root / "static" / "app.css").read_text(encoding="utf-8")
    assert css_inspect.find_rules(css, selector_exact=".bg-emerald-600", layer="utilities")
    assert css_inspect.find_rules(
        css, selector_contains=r"hover\:bg-emerald-700", layer="utilities"
    )
    assert not css_inspect.find_rules(css, selector_exact=".bg-purple-900", layer="utilities")
    assert run_cli(["build", "--check"], cwd=root).returncode == 0


@pytest.mark.tier3
def test_p05_source_not_with_blake2b_cache_invalidation(make_project) -> None:
    import pywind

    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/app.css"\n'
            'sources = ["templates/**/*.html", "docs/**/*.html"]\n'
            'cache_dir = ".pywind_cache"\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n@source not "../docs";\n',
            "templates/a.html": '<div class="flex">a</div>',
            "templates/b.html": '<div class="grid">b</div>',
            "docs/d.html": '<div class="bg-fuchsia-500">ignored</div>',
        },
    )
    pywind.compile_project(root=root)
    doc = root / "docs" / "d.html"
    doc.write_text('<div class="bg-pink-500">still ignored</div>', encoding="utf-8")
    bump_mtime(doc)
    tpl = root / "templates" / "a.html"
    tpl.write_text('<div class="flex p-4">edited</div>', encoding="utf-8")
    bump_mtime(tpl)
    warm = pywind.compile_project(root=root)
    css = str(warm)
    assert warm.stats.files_cached >= 1
    assert warm.stats.files_scanned == 1
    assert css_inspect.find_rules(css, selector_exact=".p-4", layer="utilities")
    assert not css_inspect.find_rules(css, selector_exact=".bg-fuchsia-500", layer="utilities")
    assert not css_inspect.find_rules(css, selector_exact=".bg-pink-500", layer="utilities")


@pytest.mark.tier3
def test_p06_apply_reference_and_sourcemaps(tmp_path: Path) -> None:
    import pywind

    in_css = tmp_path / "input.css"
    out_css = tmp_path / "out.css"
    in_css.write_text(
        '@reference "pywind";\n'
        "@theme { --color-brand: #0b6680; }\n"
        ".btn { @apply px-4 py-2 rounded-lg bg-brand text-white; }\n",
        encoding="utf-8",
    )
    ext = pywind.compile_file(in_css, out_css, sourcemap=True)
    map_path = out_css.with_name("out.css.map")
    assert map_path.is_file()
    ok_ext, err_ext = css_inspect.validate_sourcemap_v3(
        json.loads(map_path.read_text(encoding="utf-8")), require_nonempty_mappings=True
    )
    assert ok_ext is True, err_ext

    inline = pywind.compile(in_css, sourcemap="inline")
    ok_in, err_in = css_inspect.validate_sourcemap_v3(
        css_inspect.decode_inline_sourcemap(inline.css), require_nonempty_mappings=True
    )
    assert ok_in is True, err_in
    assert css_inspect.find_rules(ext.css, selector_exact=".btn")


@pytest.mark.tier3
def test_p07_pyproject_cli_flag_override_and_report(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    (root / "pyproject.toml").write_text(
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/a.css"\n'
        'sources = ["templates/**/*.html", "src/**/*.py"]\n'
        "minify = false\n",
        encoding="utf-8",
    )
    proc = run_cli(["build", "-o", "static/b.css", "--minify", "--report"], cwd=root)
    assert proc.returncode == 0, proc.stderr
    assert not (root / "static" / "a.css").exists()
    b_css = (root / "static" / "b.css").read_text(encoding="utf-8")
    assert_minified_css(b_css)
    assert css_inspect.find_rules(b_css, selector_exact=".flex", layer="utilities")
    assert css_inspect.find_rules(b_css, selector_exact=".bg-brand", layer="utilities")
    assert "gzip" in proc.stdout.lower() or "bytes" in proc.stdout.lower()


@pytest.mark.tier3
def test_p08_tw_merge_tw_scanner_and_fasthtml_headers(tmp_path: Path) -> None:
    from pywind.fasthtml import pywind_headers

    comp = tmp_path / "comp.py"
    comp.write_text(
        "from pywind import tw, tw_merge\n"
        'def box(extra=""):\n'
        '    a = tw("p-2 bg-white")\n'
        '    b = tw_merge("p-2 hover:p-4 p-6", extra)\n'
        '    return dict(cls="w-[calc(100%-2rem)] " + a + " " + b)\n',
        encoding="utf-8",
    )
    hdrs = pywind_headers("comp.py", root=tmp_path)
    rendered = hdrs[0].__html__() if hasattr(hdrs[0], "__html__") else str(hdrs[0])
    assert ".p-6" in rendered
    assert r"hover\:p-4" in rendered
    assert "calc(" in rendered


@pytest.mark.tier3
def test_p09_doctor_reports_all_issue_categories(make_project) -> None:
    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/app.css"\n'
            'sources = ["templates/**/*.html", "src/**/*.py"]\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n',
            "templates/all.html": '<div class="bg-opacity-50 ring shadow p-2 p-4 flxe">bad</div>\n',
            "src/dyn.py": 'def x(color: str) -> str:\n    return f"bg-{color}-500"\n',
        },
    )
    build_proc = run_cli(["build"], cwd=root)
    assert build_proc.returncode == 0, build_proc.stderr
    proc = run_cli(["doctor", "--strict"], cwd=root)
    out = (proc.stdout + proc.stderr).lower()
    assert proc.returncode != 0
    assert "bg-opacity-50" in out
    assert "flxe" in out
    assert "conflict" in out
    assert "dynamic" in out or "f-string" in out or "bg-{color}-500" in out


@pytest.mark.tier3
def test_p10_doctor_clean_and_check_after_build(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    (root / "pyproject.toml").write_text(
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html", "src/**/*.py"]\n',
        encoding="utf-8",
    )
    assert run_cli(["build"], cwd=root).returncode == 0
    assert run_cli(["build", "--check"], cwd=root).returncode == 0
    doc = run_cli(["doctor", "--strict"], cwd=root)
    assert doc.returncode == 0, doc.stdout + doc.stderr


@pytest.mark.framework
@pytest.mark.tier3
def test_p11_asgi_env_prod_custom_theme_and_etag_304(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route

    from pywind.asgi import PyWindMiddleware

    monkeypatch.setenv("ENV", "prod")
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = PyWindMiddleware(
        Starlette(routes=[Route("/", lambda _r: PlainTextResponse("ok"))]),
        sources=["templates/**/*.html", "app/**/*.py"],
        input_css="styles/input.css",
        minify=None,
        root=app_dir,
    )

    async def _run() -> tuple[Any, Any]:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r1 = await client.get("/static/pywind.css")
            r2 = await client.get(
                "/static/pywind.css", headers={"If-None-Match": r1.headers["etag"]}
            )
            return r1, r2

    r1, r2 = asyncio.run(_run())
    assert r1.status_code == 200
    assert "#0b6680" in r1.text
    assert css_inspect.find_rules(r1.text, selector_exact=".bg-slate-50", layer="utilities")
    assert css_inspect.find_rules(r1.text, selector_exact=".text-brand", layer="utilities")
    assert_minified_css(r1.text)
    assert r2.status_code == 304


@pytest.mark.framework
@pytest.mark.tier3
def test_p12_flask_tw_merge_url_for_and_debug_rebuild(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flask import Flask, render_template, request

    from pywind.flask import PyWind

    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app = Flask(__name__, template_folder=str(app_dir / "templates"))
    app.config["DEBUG"] = True
    PyWind(app, sources=["templates/**/*.html"])

    @app.get("/status")
    def status() -> str:
        return render_template("status.html", ok=True, extra=request.args.get("extra"))

    client = app.test_client()
    html = client.get("/status?extra=inline-flex+text-sm").get_data(as_text=True)
    href = extract_link_hrefs(html)[0]
    assert "p-4 inline-flex text-sm" in html
    tpl = app_dir / "templates" / "status.html"
    tpl.write_text(
        tpl.read_text(encoding="utf-8").replace("bg-slate-50", "bg-teal-700/80"), encoding="utf-8"
    )
    bump_mtime(tpl)
    css = client.get(href).get_data(as_text=True)
    assert "color-mix(" in css


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier3
def test_p13_django_manifest_forms_and_theme(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "mysite.settings"
    env["PYWIND_TEST_MODE"] = "manifest"
    env["PYTHONPATH"] = f"{app_dir}{os.pathsep}{env.get('PYTHONPATH', '')}".rstrip(os.pathsep)
    code = (
        "import django, json; django.setup(); "
        "from django.core.management import call_command; "
        "from django.test import Client; "
        "from pathlib import Path; "
        "call_command('collectstatic', interactive=False, verbosity=0); "
        "manifest = json.loads(Path('staticfiles/staticfiles.json').read_text()); "
        "hashed = manifest['paths']['css/pywind.css']; "
        "css = Path('staticfiles', hashed).read_text(); "
        "assert '#0b6680' in css and '.bg-brand' in css; "
        "html = Client().get('/').content.decode(); "
        "assert hashed in html; "
        "print('DJANGO_P13_OK')"
    )
    proc = run_python_subprocess(code, cwd=app_dir, env=env, timeout=45.0)
    assert proc.returncode == 0, proc.stderr
    assert "DJANGO_P13_OK" in proc.stdout


@pytest.mark.slow
@pytest.mark.tier3
def test_p14_watch_poll_fallback_and_sigint(make_project) -> None:
    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input="styles/input.css"\noutput="static/app.css"\n'
            'sources=["templates/**/*.html"]\ncache_dir=".pywind_cache"\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
        },
    )
    runner = (
        "import importlib.metadata, sys; "
        "sys.modules['watchfiles'] = None; "
        "ep = next(e for e in importlib.metadata.entry_points(group='console_scripts') "
        "if e.name == 'pywind'); "
        "sys.argv = ['pywind', 'watch', '--poll-interval', '0.05', '--backend', 'auto']; "
        "raise SystemExit(ep.load()())"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", runner],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out = root / "static" / "app.css"
    try:
        wait_for_text(out, ".flex")
        tpl = root / "templates" / "a.html"
        tpl.write_text('<div class="flex bg-amber-600">b</div>\n', encoding="utf-8")
        bump_mtime(tpl)
        assert ".bg-amber-600" in wait_for_text(out, ".bg-amber-600")
    finally:
        _, _, stderr = stop_watcher(proc)
    assert "ModuleNotFoundError" not in stderr
    assert "Traceback" not in stderr


@pytest.mark.slow
@pytest.mark.tier3
def test_p15_watch_native_watchfiles_rapid_edits(make_project) -> None:
    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input="styles/input.css"\noutput="static/app.css"\n'
            'sources=["templates/**/*.html"]\n'
        ),
        files={
            "styles/input.css": '@import "pywind";\n',
            "templates/a.html": '<div class="flex">a</div>\n',
            "templates/b.html": '<div class="grid">b</div>\n',
        },
    )
    proc = subprocess.Popen(
        [str(find_pywind_cli()), "watch", "--poll-interval", "0.05", "--backend", "watchfiles"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    out = root / "static" / "app.css"
    try:
        wait_for_text(out, ".flex")
        (root / "templates" / "a.html").write_text(
            '<div class="bg-sky-700">a</div>', encoding="utf-8"
        )
        bump_mtime(root / "templates" / "a.html")
        (root / "templates" / "b.html").write_text(
            '<div class="bg-rose-700">b</div>', encoding="utf-8"
        )
        bump_mtime(root / "templates" / "b.html")
        deadline = time.monotonic() + 8.0
        final = ""
        while time.monotonic() < deadline:
            if out.is_file():
                final = out.read_text(encoding="utf-8")
                if ".bg-sky-700" in final and ".bg-rose-700" in final:
                    break
            time.sleep(0.05)
        assert out.is_file(), f"Timed out waiting for rebuilt CSS at {out}"
        assert ".bg-sky-700" in final
        assert ".bg-rose-700" in final
    finally:
        _, _, stderr = stop_watcher(proc)
    assert "Traceback" not in stderr


@pytest.mark.tier3
def test_p16_security_escaping_and_important_merge(tmp_path: Path) -> None:
    import pywind

    res = pywind.compile(
        classes="2xl:flex bg-[red;color:blue] bg-[#0b6680]",
        preflight=False,
    )
    css = str(res)
    assert "bg-[red;color:blue]" in res.unknown_candidates
    assert css_inspect.detect_css_injection(css) == []
    assert css_inspect.find_rules(css, selector_exact=r".\32 xl\:flex", layer="utilities")
    assert "#0b6680" in css
    assert pywind.tw_merge("p-4! p-8") == "p-4! p-8"
    with pytest.raises(pywind.ConfigError):
        pywind.resolve_safe_path(tmp_path, "../escape")
