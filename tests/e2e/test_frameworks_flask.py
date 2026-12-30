"""Opaque-box E2E tests for Flask ``pywind.flask.PyWind`` integration (Feature #27)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import css_inspect
import pytest
from helpers import assert_minified_css, bump_mtime, extract_link_hrefs


def _make_flask_app(app_dir: Path, **kwargs):
    from flask import Flask, render_template, request

    from pywind.flask import PyWind

    app = Flask(__name__, template_folder=str(app_dir / "templates"))
    ext = PyWind(app, **kwargs)

    @app.get("/status")
    def status() -> str:
        return render_template("status.html", ok=True, extra=request.args.get("extra"))

    return app, ext


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.tier1
def test_flask_direct_init_serves_css_endpoint(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    client = app.test_client()
    page = client.get("/status")
    assert page.status_code == 200
    hrefs = extract_link_hrefs(page.get_data(as_text=True))
    assert hrefs
    css_resp = client.get(hrefs[0])
    assert css_resp.status_code == 200
    assert css_resp.mimetype == "text/css"
    assert css_inspect.find_rules(
        css_resp.get_data(as_text=True), selector_exact=".bg-slate-50", layer="utilities"
    )


@pytest.mark.framework
@pytest.mark.tier1
def test_flask_init_app_factory_pattern(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flask import Flask, url_for

    from pywind.flask import PyWind

    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    pw = PyWind(sources=["templates/**/*.html"])
    app = Flask(__name__, template_folder=str(app_dir / "templates"))
    pw.init_app(app)
    with app.test_request_context():
        css_url = url_for("pywind", filename="app.css")
    resp = app.test_client().get(css_url)
    assert resp.status_code == 200
    assert resp.mimetype == "text/css"


@pytest.mark.framework
@pytest.mark.tier1
def test_flask_jinja_global_tw_merge(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    client = app.test_client()
    merged = client.get("/status?extra=p-6+hover:p-8").get_data(as_text=True)
    assert 'class="p-6 hover:p-8"' in merged
    assert "p-2" not in merged
    base = client.get("/status").get_data(as_text=True)
    assert 'class="p-4"' in base


@pytest.mark.framework
@pytest.mark.tier1
def test_flask_debug_live_rebuild(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    app.config["DEBUG"] = True
    client = app.test_client()
    first = client.get("/_pywind/app.css").get_data(as_text=True)
    assert not css_inspect.find_rules(first, selector_exact=".bg-amber-600", layer="utilities")
    tpl = app_dir / "templates" / "status.html"
    tpl.write_text(
        tpl.read_text(encoding="utf-8").replace("bg-slate-50", "bg-amber-600"), encoding="utf-8"
    )
    bump_mtime(tpl)
    second = client.get("/_pywind/app.css").get_data(as_text=True)
    assert css_inspect.find_rules(second, selector_exact=".bg-amber-600", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier1
def test_flask_cli_pywind_build_via_clirunner(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from click.testing import CliRunner
    from flask.cli import FlaskGroup

    from pywind.flask import pywind_cli

    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    group = FlaskGroup(create_app=lambda: app)
    group.add_command(pywind_cli, name="pywind")
    result = CliRunner().invoke(group, ["pywind", "build"])
    assert result.exit_code == 0, result.output
    out_css = app_dir / "static" / "app.css"
    assert out_css.is_file()
    assert css_inspect.find_rules(
        out_css.read_text(encoding="utf-8"), selector_exact=".bg-slate-50", layer="utilities"
    )


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_flask_cli_entrypoint_subprocess(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    flask_exe = Path(sys.executable).parent / "flask"
    assert flask_exe.is_file()
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{app_dir}{os.pathsep}{env.get('PYTHONPATH', '')}".rstrip(os.pathsep)
    proc = subprocess.run(
        [str(flask_exe), "--app", "app:app", "pywind", "build"],
        cwd=app_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (app_dir / "static" / "app.css").is_file()


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.tier2
def test_flask_unknown_filename_returns_404(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    assert app.test_client().get("/_pywind/other.css").status_code == 404


@pytest.mark.framework
@pytest.mark.tier2
@pytest.mark.parametrize(
    "bad_path",
    [
        "/_pywind/../../pyproject.toml",
        "/_pywind/..%2F..%2Fpyproject.toml",
    ],
)
def test_flask_path_traversal_filename_rejected(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
    bad_path: str,
) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    resp = app.test_client().get(bad_path)
    assert resp.status_code in (400, 404)
    assert "[project]" not in resp.get_data(as_text=True)


@pytest.mark.framework
@pytest.mark.tier2
def test_flask_custom_route_endpoint_filename_and_minify(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from flask import url_for

    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(
        app_dir,
        sources=["templates/**/*.html"],
        route="/assets/<filename>",
        endpoint="styles",
        filename="bundle.css",
        minify=True,
    )
    with app.test_request_context():
        url = url_for("styles", filename="bundle.css")
    assert url == "/assets/bundle.css"
    resp = app.test_client().get(url)
    assert resp.status_code == 200
    css = resp.get_data(as_text=True)
    assert_minified_css(css)
    assert css_inspect.find_rules(css, selector_exact=".bg-slate-50", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".p-6", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier2
def test_flask_non_debug_no_per_request_rebuild(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"])
    app.config["DEBUG"] = False
    client = app.test_client()
    first = client.get("/_pywind/app.css").get_data(as_text=True)
    tpl = app_dir / "templates" / "status.html"
    tpl.write_text('<div class="bg-pink-500">later</div>', encoding="utf-8")
    bump_mtime(tpl)
    second = client.get("/_pywind/app.css").get_data(as_text=True)
    assert second == first
    assert not css_inspect.find_rules(second, selector_exact=".bg-pink-500", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier2
def test_flask_missing_source_dir_and_missing_input_css(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pywind import ConfigError, IntegrationError

    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    empty_app, _ = _make_flask_app(app_dir, sources=["missing_dir/**/*.html"])
    assert empty_app.test_client().get("/_pywind/app.css").status_code == 200

    def _trigger() -> None:
        bad_app, _ = _make_flask_app(app_dir, input_css="styles/missing.css")
        bad_app.test_client().get("/_pywind/app.css")

    with pytest.raises((IntegrationError, ConfigError, FileNotFoundError)):
        _trigger()


@pytest.mark.framework
@pytest.mark.tier2
def test_flask_env_prod_minify_when_none_and_explicit_false(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "prod")
    app_dir = copy_fixture_to_tmp("flask_app")
    monkeypatch.chdir(app_dir)
    auto_app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"], minify=None)
    exp_app, _ = _make_flask_app(app_dir, sources=["templates/**/*.html"], minify=False)
    auto_css = auto_app.test_client().get("/_pywind/app.css").get_data(as_text=True)
    exp_css = exp_app.test_client().get("/_pywind/app.css").get_data(as_text=True)
    assert len(auto_css) < len(exp_css)
