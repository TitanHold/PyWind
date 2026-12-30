"""Tier 4 opaque-box E2E tests: real-world apps, all 9 verbatim snippets, wheel & CLI lifecycle.

Scenarios S1-S9 validate PyWind end-to-end as a public user experiences it.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import statistics
import subprocess
import time
from pathlib import Path

import css_inspect
import pytest
from helpers import (
    bump_mtime,
    find_pywind_cli,
    parse_extra_from_req,
    parse_wheel_metadata,
    run_cli,
    run_python_subprocess,
    stop_watcher,
    wait_for_text,
)


@pytest.mark.tier4
def test_s1_design_system_landing_app_snippets_1_8_9(copy_fixture_to_tmp) -> None:
    import pywind

    root = copy_fixture_to_tmp("design_system")
    res = pywind.compile_project(root=root)
    css = str(res)
    assert res.unknown_candidates == ()
    assert css_inspect.check_brace_balance(css) == (True, None)
    assert css_inspect.find_duplicate_at_blocks(css) == []
    assert "#0f1419" not in css.lower()
    vars_map = css_inspect.get_theme_vars(css)
    assert vars_map.get("--color-brand") == "#0b6680"
    assert vars_map.get("--radius-card") == ".875rem"
    assert vars_map.get("--color-black", "").lower() in ("#000", "#000000")
    for token in (
        "w-[calc(100%-2rem)]",
        "bg-teal-700/80",
        "bg-[#0b6680]",
        "p-[26px]",
        "bg-brand",
        "font-display",
        "rounded-card",
        "bg-emerald-700",
        "bg-amber-600",
        "rounded-2xl",
        "shadow-xl",
        "max-w-xs",
    ):
        assert css_inspect.find_rules(
            css, selector_exact=css_inspect.escape_class_selector(token), layer="utilities"
        ), token
    for variant_tok in (
        "group-hover:opacity-100",
        "data-[open]:flex",
        "has-[:checked]:border-teal-700",
        "dark:bg-slate-900",
        "hover:scale-105",
    ):
        assert css_inspect.find_rules(
            css, selector_contains=css_inspect.escape_class_selector(variant_tok), layer="utilities"
        ), variant_tok
    focus_rules = css_inspect.find_rules(css, selector_contains=r"focus\:ring-2", layer="utilities")
    assert focus_rules
    assert ":focus-visible" not in focus_rules[0][1].header
    sy = css_inspect.find_rules(
        css, selector_contains=":where(.space-y-2 > :not(:last-child))", layer="utilities"
    )
    assert sy
    assert not css_inspect.rule_has_decl(sy[0][1], "gap")
    assert pywind.tw_merge("p-2 p-6") == "p-6"

    # Append dynamic f-string snippet from index.html:2940,2971 and confirm doctor flags it.
    (root / "src" / "dyn.py").write_text(
        'def pill(color: str) -> str:\n    return f"bg-{color}-500"\n', encoding="utf-8"
    )
    doc = run_cli(["doctor", "--strict"], cwd=root)
    assert doc.returncode != 0
    assert (
        "bg-{color}-500" in (doc.stdout + doc.stderr)
        or "dynamic" in (doc.stdout + doc.stderr).lower()
    )


@pytest.mark.framework
@pytest.mark.tier4
def test_s2_fastapi_starlette_htmx_dashboard_snippet_4(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.routing import Route
    from starlette.templating import Jinja2Templates

    from pywind.asgi import PyWindMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    templates = Jinja2Templates(directory=str(app_dir / "templates"))

    async def home(request):
        return templates.TemplateResponse(request, "index.html", {"title": "PyWind"})

    async def card(request):
        return Response('<div class="bg-emerald-700 text-white">HTMX</div>', media_type="text/html")

    monkeypatch.setenv("ENV", "prod")
    app = PyWindMiddleware(
        Starlette(routes=[Route("/", home), Route("/htmx/card", card)]),
        sources=["templates/**/*.html", "app/**/*.py"],
        route="/static/pywind.css",
        input_css="styles/input.css",
        minify=False,
        root=app_dir,
        dev=True,
    )

    async def _flow() -> None:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_home = await client.get("/")
            assert r_home.status_code == 200
            assert "/static/pywind.css" in r_home.text
            r_htmx = await client.get("/htmx/card", headers={"HX-Request": "true"})
            assert r_htmx.status_code == 200
            r_css = await client.get("/static/pywind.css")
            assert r_css.status_code == 200
            assert "\n" in (
                css_inspect.mask_comments_and_strings(
                    r_css.text, consume_comment_newline=True
                ).strip()
            )
            assert css_inspect.find_rules(
                r_css.text, selector_exact=".text-brand", layer="utilities"
            )
            etag = r_css.headers["etag"]
            assert (
                await client.get("/static/pywind.css", headers={"If-None-Match": etag})
            ).status_code == 304

    asyncio.run(_flow())


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier4
def test_s3_django_storefront_snippet_5(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "mysite.settings"
    env["PYWIND_TEST_MODE"] = "manifest"
    env["PYTHONPATH"] = (
        f"{app_dir}{os.pathsep}{Path(__file__).resolve().parent}"
        f"{os.pathsep}{env.get('PYTHONPATH', '')}".rstrip(os.pathsep)
    )
    code = (
        "import django, json, css_inspect; django.setup(); "
        "from django.core.management import call_command; "
        "from django.test import Client; "
        "from pathlib import Path; "
        "call_command('collectstatic', interactive=False, verbosity=0); "
        "manifest = json.loads(Path('staticfiles/staticfiles.json').read_text()); "
        "hashed = manifest['paths']['css/pywind.css']; "
        "css = Path('staticfiles', hashed).read_text(); "
        "assert css_inspect.find_rules("
        "css, selector_contains=r'focus\\:border-teal-600', layer='utilities'); "
        "assert css_inspect.find_rules(css, selector_exact='.bg-indigo-700', layer='utilities'); "
        "resp = Client().get('/'); "
        "assert resp.status_code == 200 and hashed in resp.content.decode(); "
        "print('S3_OK')"
    )
    proc = run_python_subprocess(code, cwd=app_dir, env=env, timeout=45.0)
    assert proc.returncode == 0, proc.stderr
    assert "S3_OK" in proc.stdout


@pytest.mark.framework
@pytest.mark.tier4
def test_s4_flask_status_app_snippet_6(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from click.testing import CliRunner
    from flask import Flask, render_template, request
    from flask.cli import FlaskGroup

    from pywind.flask import PyWind, pywind_cli

    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app = Flask(__name__, template_folder=str(app_dir / "templates"))
    PyWind(app, sources=["templates/**/*.html"])

    @app.get("/status")
    def status() -> str:
        return render_template("status.html", ok=True, extra=request.args.get("extra"))

    html = app.test_client().get("/status?extra=bg-teal-700").get_data(as_text=True)
    assert "p-4 bg-teal-700" in html
    assert "/_pywind/app.css" in html
    group = FlaskGroup(create_app=lambda: app)
    group.add_command(pywind_cli, name="pywind")
    cli_res = CliRunner().invoke(group, ["pywind", "build"])
    assert cli_res.exit_code == 0, cli_res.output
    assert (app_dir / "static" / "app.css").is_file()


@pytest.mark.framework
@pytest.mark.tier4
def test_s5_fasthtml_verbatim_snippet_7(tmp_path: Path) -> None:
    # Exact verbatim snippet from spec_miner_survey_1 §I.7 (index.html:2562-2577).
    verbatim = (
        "from fasthtml.common import *\n"
        "from pywind import tw_merge\n"
        "from pywind.fasthtml import pywind_headers\n\n"
        'app, rt = fast_app(hdrs=pywind_headers("main.py"))\n\n'
        'def Badge(label, extra=""):\n'
        "    cls = tw_merge(\n"
        '        "inline-flex rounded-full px-3 py-1 text-xs bg-teal-700 text-white",\n'
        "        extra,\n"
        "    )\n"
        "    return Span(label, cls=cls)\n\n"
        '@rt("/")\n'
        "def get():\n"
        '    return Main(Badge("Pure Python"), cls="p-8 bg-slate-50")\n'
    )
    (tmp_path / "main.py").write_text(verbatim, encoding="utf-8")
    code = (
        "import importlib.util; "
        "from starlette.testclient import TestClient; "
        "spec = importlib.util.spec_from_file_location('fh_verbatim', 'main.py'); "
        "mod = importlib.util.module_from_spec(spec); "
        "spec.loader.exec_module(mod); "
        "resp = TestClient(mod.app).get('/'); "
        "assert resp.status_code == 200; "
        "html = resp.text; "
        "assert 'Pure Python' in html; "
        "assert '.bg-teal-700' in html and '.p-8' in html; "
        "print('S5_OK')"
    )
    proc = run_python_subprocess(code, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "S5_OK" in proc.stdout


@pytest.mark.slow
@pytest.mark.tier4
def test_s6_full_cli_lifecycle_snippets_2_3(copy_fixture_to_tmp) -> None:
    root = copy_fixture_to_tmp("cli_generic")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "lifecycle"\nversion = "0.1.0"\ndependencies = ["fastapi>=0.115"]\n',
        encoding="utf-8",
    )
    assert run_cli(["init"], cwd=root).returncode == 0
    assert (root / "styles" / "input.css").is_file()
    build = run_cli(
        ["build", "-i", "styles/input.css", "-o", "static/app.css", "--minify", "--report"],
        cwd=root,
    )
    assert build.returncode == 0, build.stderr
    assert run_cli(["build", "--check"], cwd=root).returncode == 0

    out_css = root / "static" / "app.css"
    stale_bytes = out_css.read_bytes()
    tpl = root / "templates" / "index.html"
    tpl.write_text(
        tpl.read_text(encoding="utf-8").replace("bg-white", "bg-amber-600"), encoding="utf-8"
    )
    bump_mtime(tpl)
    assert run_cli(["build", "--check"], cwd=root).returncode != 0
    assert out_css.read_bytes() == stale_bytes
    stale_doc = run_cli(["doctor", "--strict"], cwd=root)
    assert stale_doc.returncode != 0
    assert "stale" in (stale_doc.stdout + stale_doc.stderr).lower(), (
        stale_doc.stdout + stale_doc.stderr
    )

    assert (
        run_cli(["build", "-i", "styles/input.css", "-o", "static/app.css"], cwd=root).returncode
        == 0
    )
    assert run_cli(["doctor", "--strict"], cwd=root).returncode == 0

    proc = subprocess.Popen(
        [
            str(find_pywind_cli()),
            "watch",
            "-i",
            "styles/input.css",
            "-o",
            "static/app.css",
            "--poll-interval",
            "0.05",
        ],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        tpl.write_text('<div class="bg-pink-500">watched</div>', encoding="utf-8")
        bump_mtime(tpl, seconds=4.0)
        assert ".bg-pink-500" in wait_for_text(out_css, ".bg-pink-500")
    finally:
        _, _, stderr = stop_watcher(proc)
    assert "Traceback" not in stderr


@pytest.mark.packaging
@pytest.mark.slow
@pytest.mark.tier4
def test_s7_wheel_packaging_clean_venv_strict_warnings(
    built_artifacts: tuple[Path, Path],
    tmp_path: Path,
    record_property,
) -> None:
    wheel_path, _ = built_artifacts
    assert wheel_path.name.endswith("-py3-none-any.whl")
    meta = parse_wheel_metadata(wheel_path)
    reqs = meta.get_all("Requires-Dist") or []
    assert [r for r in reqs if parse_extra_from_req(r) is None] == []
    record_property("s7_wheel_kb", round(wheel_path.stat().st_size / 1024.0, 2))

    venv_dir = tmp_path / "isolated_venv"
    subprocess.run(
        [shutil.which("python3") or "python3", "-m", "venv", str(venv_dir)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    venv_py = venv_dir / "bin" / "python"
    venv_pip = venv_dir / "bin" / "pip"
    venv_cli = venv_dir / "bin" / "pywind"
    subprocess.run(
        [str(venv_pip), "install", "--no-deps", "--quiet", str(wheel_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    smoke = (
        "import pywind; "
        "from pywind.asgi import PyWindMiddleware; "
        "css = str(pywind.compile(classes='flex p-4 bg-teal-700/80')); "
        "assert '.flex' in css and 'color-mix(' in css; "
        "assert pywind.tw_merge('p-2 p-6') == 'p-6'; "
        "assert pywind.tw('flex', None, 'gap-2') == 'flex gap-2'; "
        "assert PyWindMiddleware is not None; "
        "print('S7_PY_OK')"
    )
    py_proc = run_python_subprocess(
        smoke, cwd=tmp_path, executable=venv_py, extra_args=("-I", "-W", "error")
    )
    assert py_proc.returncode == 0, py_proc.stderr
    assert "S7_PY_OK" in py_proc.stdout

    proj = tmp_path / "cli_smoke"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname="s7"\nversion="0.1.0"\n', encoding="utf-8"
    )
    (proj / "templates").mkdir()
    (proj / "templates" / "index.html").write_text(
        '<div class="flex p-4">hi</div>', encoding="utf-8"
    )
    for argv in (["--help"], ["init"], ["build"], ["build", "--check"], ["doctor"]):
        proc = subprocess.run(
            [str(venv_cli), *argv],
            cwd=proj,
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        assert proc.returncode == 0, f"{argv}: {proc.stdout}\n{proc.stderr}"


@pytest.mark.tier4
def test_s8_determinism_across_permuted_directory_order(tmp_path: Path) -> None:
    import pywind

    templates = [
        (
            f"sub_{i % 4}/tpl_{i:02d}.html",
            f'<div class="flex p-{(i % 5) + 1} sm:grid dark:bg-slate-900">t{i}</div>',
        )
        for i in range(20)
    ]
    orders = (
        list(range(20)),
        list(reversed(range(20))),
        [i for i in range(20) if i % 2 == 0] + [i for i in range(20) if i % 2 == 1],
    )
    hashes: list[str] = []
    for run_idx, order in enumerate(orders):
        root = tmp_path / f"det_{run_idx}"
        (root / "styles").mkdir(parents=True)
        (root / "styles" / "input.css").write_text('@import "pywind";\n', encoding="utf-8")
        (root / "pyproject.toml").write_text(
            '[tool.pywind]\ninput="styles/input.css"\noutput="out.css"\n'
            'sources=["templates/**/*.html"]\n',
            encoding="utf-8",
        )
        for idx in order:
            rel, content = templates[idx]
            dest = root / "templates" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
        css = str(pywind.compile_project(root=root))
        assert css_inspect.find_rules(css, selector_exact=".flex", layer="utilities")
        assert css_inspect.find_rules(css, selector_contains=r"sm\:grid", layer="utilities")
        assert css_inspect.find_rules(
            css, selector_contains=r"dark\:bg-slate-900", layer="utilities"
        )
        hashes.append(hashlib.sha256(css.encode("utf-8")).hexdigest())
    assert len(set(hashes)) == 1


@pytest.mark.perf
@pytest.mark.slow
@pytest.mark.tier4
def test_s9_incremental_blake2b_latency_200_templates(
    make_project,
    record_property,
) -> None:
    import pywind

    files: dict[str, str | bytes] = {
        "styles/input.css": '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
    }
    colors = ("teal", "slate", "emerald", "amber", "sky", "indigo", "rose", "zinc")
    for idx in range(200):
        c = colors[idx % len(colors)]
        files[f"templates/p_{idx:03d}.html"] = (
            f'<section class="flex flex-col gap-2 p-{(idx % 6) + 1} '
            f'bg-{c}-{(idx % 5 + 3) * 100} hover:opacity-90 dark:bg-slate-900">'
            f"tpl {idx}</section>\n"
        )
    root = make_project(
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/app.css"\n'
            'sources = ["templates/**/*.html"]\n'
            'cache_dir = ".pywind_cache"\n'
        ),
        files=files,
    )
    t0 = time.perf_counter_ns()
    cold = pywind.compile_project(root=root)
    cold_ms = (time.perf_counter_ns() - t0) / 1e6

    t_noop = time.perf_counter_ns()
    noop = pywind.compile_project(root=root)
    noop_ms = (time.perf_counter_ns() - t_noop) / 1e6
    assert noop.stats.files_cached == 200
    assert noop.stats.files_scanned == 0
    assert str(noop) == str(cold)

    edit_samples_ms: list[float] = []
    target = root / "templates" / "p_042.html"
    for iteration in range(5):
        target.write_text(
            f'<div class="bg-brand p-{iteration + 1}">edit {iteration}</div>\n', encoding="utf-8"
        )
        bump_mtime(target, seconds=2.0 + iteration)
        ts = time.perf_counter_ns()
        warm = pywind.compile_project(root=root)
        edit_samples_ms.append((time.perf_counter_ns() - ts) / 1e6)
        assert warm.stats.files_cached == 199
        assert warm.stats.files_scanned == 1
        assert css_inspect.find_rules(str(warm), selector_exact=".bg-brand", layer="utilities")

    median_ms = statistics.median(edit_samples_ms)
    record_property("s9_cold_200_ms", round(cold_ms, 3))
    record_property("s9_noop_200_ms", round(noop_ms, 3))
    record_property("s9_warm_edit_200_median_ms", round(median_ms, 3))
    record_property("s9_warm_edit_200_max_ms", round(max(edit_samples_ms), 3))

    # Corrupt cache recovery check on 200-template project.
    for cache_file in (root / ".pywind_cache").glob("*.json"):
        cache_file.write_text("{corrupt", encoding="utf-8")
    recovered = pywind.compile_project(root=root)
    assert recovered.stats.files_scanned == 200
    assert css_inspect.find_rules(str(recovered), selector_exact=".bg-brand", layer="utilities")
