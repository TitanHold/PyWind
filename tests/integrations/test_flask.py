"""Integration tests for ``pywind.flask`` (PyWind extension and lazy Click CLI)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from pywind.errors import ConfigError, IntegrationError
from pywind.flask import PyWind


def _bump_mtime(path: Path) -> None:
    prev = path.stat().st_mtime_ns
    target_ns = max(prev + 50_000_000, time.time_ns() + 50_000_000)
    os.utime(path, ns=(target_ns, target_ns))


def _make_flask_site(tmp_path: Path) -> Path:
    (tmp_path / "templates").mkdir(parents=True, exist_ok=True)
    (tmp_path / "styles").mkdir(parents=True, exist_ok=True)
    (tmp_path / "templates" / "index.html").write_text(
        "<!doctype html>"
        "<link rel=\"stylesheet\" href=\"{{ url_for('pywind', filename='app.css') }}\">"
        "<div class=\"{{ tw_merge('p-2 p-4', extra) }} bg-slate-50\">ok</div>",
        encoding="utf-8",
    )
    (tmp_path / "styles" / "input.css").write_text(
        '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html"]\n'
        "minify = false\n",
        encoding="utf-8",
    )
    return tmp_path


def test_flask_lazy_import_isolation() -> None:
    code = (
        "import sys\n"
        "sys.modules['flask'] = None\n"
        "sys.modules['click'] = None\n"
        "import pywind.flask\n"
        "from pywind.errors import IntegrationError\n"
        "ext = pywind.flask.PyWind()\n"
        "try:\n"
        "    ext.init_app(object())\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError when flask absent')\n"
        "try:\n"
        "    _ = pywind.flask.pywind_cli\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError when click absent')\n"
        "print('FLASK_LAZY_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "FLASK_LAZY_OK" in proc.stdout


def test_flask_validation_errors(tmp_path: Path) -> None:
    for bad_name in (
        "",
        ".",
        "..",
        "a/b.css",
        "a\\b.css",
        "C:a.css",
        "a\nb.css",
        "a?b.css",
        "a#b.css",
        "a b.css",
        'a"b.css',
        "a'b.css",
        "a<b>.css",
    ):
        with pytest.raises(IntegrationError):
            PyWind(filename=bad_name)
    for bad_route in (
        "/_pywind/app.css",
        "/_pywind/<path:filename>",
        "assets/<filename>",
        "/_pywind/<filename>/<filename>",
        "/_pywind/<filename>/<b>",
        "/_pywind/<a>/<filename>",
        "//evil.com/<filename>",
        "/_pywind/<filename> ",
        '/_pywind/"<filename>"',
        "/_pywind/'<filename>'",
    ):
        with pytest.raises(IntegrationError):
            PyWind(route=bad_route)
    with pytest.raises(IntegrationError):
        PyWind(endpoint=" ")
    bad_flag: Any = "yes"
    with pytest.raises(IntegrationError):
        PyWind(minify=bad_flag)
    with pytest.raises(IntegrationError):
        PyWind(dev=bad_flag)
    with pytest.raises(IntegrationError):
        PyWind().asset_url()
    with pytest.raises(ConfigError):
        PyWind(sources=["../*.html"], root=tmp_path)


def test_flask_direct_factory_debug_etag_head_and_security(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flask = pytest.importorskip("flask")
    root = _make_flask_site(tmp_path)
    monkeypatch.chdir(root)

    pw = PyWind(sources=["templates/**/*.html"])
    app = flask.Flask(__name__, template_folder=str(root / "templates"))
    pw.init_app(app)

    @app.get("/")
    def index() -> str:
        return str(flask.render_template("index.html", extra=flask.request.args.get("extra")))

    client = app.test_client()
    page = client.get("/?extra=p-6+hover:p-8")
    assert page.status_code == 200
    assert 'class="p-6 hover:p-8 bg-slate-50"' in page.get_data(as_text=True)
    assert "/_pywind/app.css" in page.get_data(as_text=True)
    assert pw.asset_url().startswith("/_pywind/app.css?v=")

    r1 = client.get("/_pywind/app.css")
    assert r1.status_code == 200
    assert r1.mimetype == "text/css"
    etag = r1.headers["ETag"]
    assert int(r1.headers["Content-Length"]) == len(r1.get_data())

    r304 = client.get("/_pywind/app.css", headers={"If-None-Match": f"W/{etag}"})
    assert r304.status_code == 304
    assert r304.get_data() == b""
    assert r304.headers["ETag"] == etag

    r_head = client.head("/_pywind/app.css")
    assert r_head.status_code == 200
    assert r_head.get_data() == b""
    assert int(r_head.headers["Content-Length"]) == len(r1.get_data())

    assert client.get("/_pywind/other.css").status_code == 404
    assert client.get("/_pywind/..%2F..%2Fpyproject.toml").status_code in (400, 404)

    # Dynamic app.config["DEBUG"] mutation after init_app
    app.config["DEBUG"] = True
    tpl = root / "templates" / "index.html"
    tpl.write_text('<div class="bg-amber-600">debug</div>', encoding="utf-8")
    _bump_mtime(tpl)
    r2 = client.get("/_pywind/app.css")
    assert ".bg-amber-600" in r2.get_data(as_text=True)

    app.config["DEBUG"] = False
    _ = client.get("/_pywind/app.css")
    tpl.write_text('<div class="bg-pink-500">frozen</div>', encoding="utf-8")
    _bump_mtime(tpl)
    r3 = client.get("/_pywind/app.css")
    assert ".bg-pink-500" not in r3.get_data(as_text=True)

    # ENV=prod auto-minify honors explicit minify=False even with pyproject minify=false
    monkeypatch.setenv("ENV", "prod")
    auto_app = flask.Flask(__name__)
    PyWind(auto_app, sources=["templates/**/*.html"], minify=None)
    exp_app = flask.Flask(__name__)
    PyWind(exp_app, sources=["templates/**/*.html"], minify=False)
    auto_css = auto_app.test_client().get("/_pywind/app.css").get_data(as_text=True)
    exp_css = exp_app.test_client().get("/_pywind/app.css").get_data(as_text=True)
    assert len(auto_css) < len(exp_css)

    bad_app = flask.Flask(__name__)
    with pytest.raises(IntegrationError, match=r"missing\.css"):
        PyWind(bad_app, input_css="styles/missing.css")


def test_flask_overrides_rollback_inheritance_and_filename_dots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flask = pytest.importorskip("flask")
    root = _make_flask_site(tmp_path)
    monkeypatch.chdir(root)

    pw = PyWind(sources=["templates/**/*.html"])
    app1 = flask.Flask(__name__)
    app1.config["DEBUG"] = True
    pw.init_app(app1, route="/assets/<filename>", filename="app..min.css", dev=False)
    url1 = pw.asset_url()
    assert url1.startswith("/assets/app..min.css?v=")
    assert app1.test_client().get("/assets/app..min.css").status_code == 200

    # dev=False from init_app overrides app1.debug=True
    tpl = root / "templates" / "index.html"
    tpl.write_text('<div class="bg-cyan-600">frozen</div>', encoding="utf-8")
    _bump_mtime(tpl)
    assert pw.asset_url() == url1
    frozen_css = app1.test_client().get("/assets/app..min.css").get_data(as_text=True)
    assert ".bg-cyan-600" not in frozen_css

    # Second init_app rebinds asset_url() to latest effective settings
    app2 = flask.Flask(__name__)
    pw.init_app(app2, route="/v2/<filename>", filename="bundle.css", dev=True)
    assert pw.asset_url().startswith("/v2/bundle.css?v=")
    assert ".bg-cyan-600" in app2.test_client().get("/v2/bundle.css").get_data(as_text=True)

    # Percent characters in filename are encoded to match Werkzeug url_for()
    pct_app = flask.Flask(__name__)
    pct_pw = PyWind(
        pct_app,
        sources=["templates/**/*.html"],
        route="/pct/<filename>",
        filename="app%20v1.css",
    )
    pct_url = pct_pw.asset_url()
    assert pct_url.startswith("/pct/app%2520v1.css?v=")
    assert pct_app.test_client().get(pct_url.split("?", 1)[0]).status_code == 200

    # Partial-state rollback on duplicate endpoint and bad route
    dup_app = flask.Flask(__name__)
    dup_app.add_url_rule(
        "/existing/<filename>",
        endpoint="pywind",
        view_func=lambda filename: filename,
    )
    prev_binding = pw._last_binding
    with pytest.raises(AssertionError):
        pw.init_app(dup_app)
    assert "pywind" not in dup_app.extensions
    assert "tw_merge" not in dup_app.jinja_env.globals
    assert pw._last_binding is prev_binding

    bad_route_app = flask.Flask(__name__)
    with pytest.raises(IntegrationError):
        pw.init_app(bad_route_app, route="/_pywind/<filename>/<b>")
    assert "pywind" not in bad_route_app.extensions
    assert "tw_merge" not in bad_route_app.jinja_env.globals
    assert pw._last_binding is prev_binding

    # Explicit input_css with omitted sources inherits pyproject.toml sources without overwriting
    # input_css.
    tpl.write_text('<div class="bg-cyan-600 bg-custom">inherited</div>', encoding="utf-8")
    _bump_mtime(tpl)
    (root / "styles" / "custom.css").write_text(
        '@import "pywind";\n@theme { --color-custom: #123456; }\n',
        encoding="utf-8",
    )
    inh_app = flask.Flask(__name__)
    PyWind(inh_app, input_css="styles/custom.css")
    inh_css = inh_app.test_client().get("/_pywind/app.css").get_data(as_text=True)
    assert "--color-custom: #123456" in inh_css
    assert ".bg-custom" in inh_css
    assert ".bg-cyan-600" in inh_css

    # Traversal in sources fails fast at init_app() (not deferred HTTP 500 under TESTING=False)
    sec_app = flask.Flask(__name__)
    sec_app.config["TESTING"] = False
    with pytest.raises(ConfigError):
        PyWind(sources=["../*.html"]).init_app(sec_app)


def test_flask_pywind_cli_build_and_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    click_testing = pytest.importorskip("click.testing")
    flask_cli = pytest.importorskip("flask.cli")
    from pywind.flask import pywind_cli

    root = _make_flask_site(tmp_path)
    monkeypatch.chdir(root)

    group = flask_cli.FlaskGroup()
    group.add_command(pywind_cli, name="pywind")
    runner = click_testing.CliRunner()

    res = runner.invoke(group, ["pywind", "build"])
    assert res.exit_code == 0, res.output
    out = root / "static" / "app.css"
    assert out.is_file()
    pretty_len = len(out.read_text(encoding="utf-8"))

    res_mini = runner.invoke(
        group,
        [
            "pywind",
            "build",
            "--input",
            "styles/input.css",
            "--output",
            "static/mini.css",
            "--minify",
            "--sourcemap",
            "inline",
        ],
    )
    assert res_mini.exit_code == 0, res_mini.output
    mini_text = (root / "static" / "mini.css").read_text(encoding="utf-8")
    assert "sourceMappingURL=data:application/json" in mini_text
    css_only = mini_text.split("/*# sourceMappingURL=", 1)[0].rstrip()
    assert len(css_only) < pretty_len
    assert "\n" not in css_only

    res_true = runner.invoke(group, ["pywind", "build", "--sourcemap", "true"])
    assert res_true.exit_code == 0, res_true.output
    assert (root / "static" / "app.css.map").is_file()

    res_false = runner.invoke(group, ["pywind", "build", "--sourcemap", "false", "--no-minify"])
    assert res_false.exit_code == 0, res_false.output

    res_path = runner.invoke(group, ["pywind", "build", "--sourcemap", "static/custom.map"])
    assert res_path.exit_code == 0, res_path.output
    assert (root / "static" / "custom.map").is_file()

    res_err = runner.invoke(group, ["pywind", "build", "--input", "../escape.css"])
    assert res_err.exit_code != 0

    for bad_sm in (
        "INLINE",
        " inline ",
        " true ",
        " false ",
        "\xa0true",
        "true\xa0",
        "true\x85",
        "out.css.map\u2029",
        "   ",
        " true\n",
        "inline\r",
    ):
        target = root / "static" / "should_not_exist.css"
        res_sm = runner.invoke(
            group,
            ["pywind", "build", "--output", "static/should_not_exist.css", "--sourcemap", bad_sm],
        )
        assert res_sm.exit_code != 0, bad_sm
        assert not target.exists()


def test_flask_pywind_cli_hardening_cache_and_defaults(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal

    click_testing = pytest.importorskip("click.testing")
    flask_cli = pytest.importorskip("flask.cli")
    from pywind.flask import pywind_cli

    root = _make_flask_site(tmp_path / "site")
    monkeypatch.chdir(root)

    group = flask_cli.FlaskGroup()
    group.add_command(pywind_cli, name="pywind")
    runner = click_testing.CliRunner()

    # Bug #1: FIFO input fails fast without hanging
    if hasattr(os, "mkfifo") and hasattr(signal, "SIGALRM"):
        fifo_path = root / "styles" / "pipe.css"
        os.mkfifo(fifo_path)

        def _on_alarm(_signum: int, _frame: Any) -> None:
            raise TimeoutError("SIGALRM: hung opening FIFO")

        prev_handler = signal.signal(signal.SIGALRM, _on_alarm)
        try:
            signal.alarm(2)
            res_fifo = runner.invoke(group, ["pywind", "build", "--input", "styles/pipe.css"])
            signal.alarm(0)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, prev_handler)
        assert res_fifo.exit_code != 0
        assert "Error:" in res_fifo.output
        assert "not a regular file" in res_fifo.output
        assert "SIGALRM" not in res_fifo.output

    # Bug #2: invalid UTF-8 input produces readable ClickException (no uncaught UnicodeDecodeError)
    bad_utf8 = root / "styles" / "bad.css"
    bad_utf8.write_bytes(b"\xff\xfe")
    res_utf8 = runner.invoke(group, ["pywind", "build", "--input", "styles/bad.css"])
    assert res_utf8.exit_code != 0
    assert not isinstance(res_utf8.exception, UnicodeDecodeError)
    assert "Error:" in res_utf8.output
    assert "could not be read" in res_utf8.output

    # Directory input fails cleanly
    res_dir_in = runner.invoke(group, ["pywind", "build", "--input", "styles"])
    assert res_dir_in.exit_code != 0
    assert "Error:" in res_dir_in.output

    # Bug #3: parent/child output & sourcemap fail BEFORE creating static/ or writing CSS
    res_sm_parent = runner.invoke(
        group,
        ["pywind", "build", "--output", "static/no_write.css", "--sourcemap", "static"],
    )
    assert res_sm_parent.exit_code != 0
    assert "Error:" in res_sm_parent.output
    assert not (root / "static").exists()

    # Reverse parent/child: output is ancestor of sourcemap
    res_out_parent = runner.invoke(
        group,
        ["pywind", "build", "--output", "static", "--sourcemap", "static/app.css.map"],
    )
    assert res_out_parent.exit_code != 0
    assert "Error:" in res_out_parent.output
    assert not (root / "static").exists()

    # Same conflict when static/ already exists
    (root / "static").mkdir()
    res_sm_existing_parent = runner.invoke(
        group,
        ["pywind", "build", "--output", "static/no_write.css", "--sourcemap", "static"],
    )
    assert res_sm_existing_parent.exit_code != 0
    assert "Error:" in res_sm_existing_parent.output
    assert not (root / "static" / "no_write.css").exists()

    # Existing directory as unrelated sourcemap target fails before writing output CSS
    (root / "other_dir").mkdir()
    res_sm_dir = runner.invoke(
        group,
        ["pywind", "build", "--output", "static/no_write.css", "--sourcemap", "other_dir"],
    )
    assert res_sm_dir.exit_code != 0
    assert "Error:" in res_sm_dir.output
    assert not (root / "static" / "no_write.css").exists()

    # Existing directory as output target fails cleanly
    res_out_dir = runner.invoke(
        group,
        ["pywind", "build", "--output", "other_dir", "--sourcemap", "false"],
    )
    assert res_out_dir.exit_code != 0
    assert "Error:" in res_out_dir.output

    # Exact output/sourcemap collision fails cleanly
    res_collide = runner.invoke(
        group,
        ["pywind", "build", "--output", "static/same.css", "--sourcemap", "static/same.css"],
    )
    assert res_collide.exit_code != 0
    assert not (root / "static" / "same.css").exists()

    # Regular file as parent component of output fails cleanly
    (root / "blocker.txt").write_text("not a dir", encoding="utf-8")
    res_nondir = runner.invoke(
        group,
        ["pywind", "build", "--output", "blocker.txt/app.css", "--sourcemap", "false"],
    )
    assert res_nondir.exit_code != 0
    assert "Error:" in res_nondir.output

    # Locked 0o000 parent directory fails cleanly when not running as root
    if os.geteuid() != 0:
        locked = root / "locked"
        locked.mkdir()
        locked.chmod(0o000)
        try:
            res_locked = runner.invoke(
                group,
                ["pywind", "build", "--output", "locked/app.css", "--sourcemap", "false"],
            )
        finally:
            locked.chmod(0o700)
        assert res_locked.exit_code != 0
        assert "Error:" in res_locked.output

    # cache_dir + sourcemap=true end-to-end (including warm rebuild)
    cache_site = _make_flask_site(tmp_path / "cache_site")
    (cache_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sources = ["templates/**/*.html"]\n'
        'cache_dir = ".pywind-cache"\n'
        "minify = false\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(cache_site)
    res_cached_1 = runner.invoke(group, ["pywind", "build", "--sourcemap", "true"])
    assert res_cached_1.exit_code == 0, res_cached_1.output
    assert (cache_site / "static" / "app.css").is_file()
    assert (cache_site / "static" / "app.css.map").is_file()
    assert (cache_site / ".pywind-cache").is_dir()
    assert any((cache_site / ".pywind-cache").iterdir())
    res_cached_2 = runner.invoke(group, ["pywind", "build", "--sourcemap", "true"])
    assert res_cached_2.exit_code == 0, res_cached_2.output

    # Default stylesheet (input = None) and in-memory build (output = None)
    default_site = _make_flask_site(tmp_path / "default_site")
    (default_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'sources = ["templates/**/*.html"]\n'
        "minify = false\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(default_site)
    res_mem = runner.invoke(group, ["pywind", "build"])
    assert res_mem.exit_code == 0, res_mem.output
    assert "<memory>" in res_mem.output
    res_def_out = runner.invoke(group, ["pywind", "build", "--output", "static/default.css"])
    assert res_def_out.exit_code == 0, res_def_out.output
    def_css = (default_site / "static" / "default.css").read_text(encoding="utf-8")
    assert ".bg-slate-50" in def_css


def test_flask_pywind_cli_dir_like_paths_and_memory_sourcemap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    click_testing = pytest.importorskip("click.testing")
    flask_cli = pytest.importorskip("flask.cli")
    from pywind.flask import pywind_cli

    group = flask_cli.FlaskGroup()
    group.add_command(pywind_cli, name="pywind")
    runner = click_testing.CliRunner()

    # 1. CLI dir-like --output and --sourcemap paths fail before creating any file
    cli_site = _make_flask_site(tmp_path / "cli_site")
    monkeypatch.chdir(cli_site)

    for bad_out, forbidden in (
        ("static/", cli_site / "static"),
        ("static/.", cli_site / "static"),
        ("newdir/sub/../", cli_site / "newdir"),
        ("newdir/sub/..", cli_site / "newdir"),
        ("static\\", cli_site / "static\\"),
        (".", None),
    ):
        res_out = runner.invoke(
            group,
            ["pywind", "build", "--output", bad_out, "--sourcemap", "false"],
        )
        assert res_out.exit_code != 0, bad_out
        assert "Error:" in res_out.output, bad_out
        assert "must not end with a path separator or directory marker" in res_out.output, bad_out
        if forbidden is not None:
            assert not forbidden.exists(), bad_out

    for bad_map, forbidden_map in (
        ("maps/", cli_site / "maps"),
        ("maps/.", cli_site / "maps"),
        ("maps/sub/../", cli_site / "maps"),
        (".", None),
    ):
        res_map = runner.invoke(
            group,
            ["pywind", "build", "--output", "out/app.css", "--sourcemap", bad_map],
        )
        assert res_map.exit_code != 0, bad_map
        assert "Error:" in res_map.output, bad_map
        assert "must not end with a path separator or directory marker" in res_map.output, bad_map
        assert not (cli_site / "out" / "app.css").exists(), bad_map
        if forbidden_map is not None:
            assert not forbidden_map.exists(), bad_map

    # 2. [tool.pywind] raw dir-like output and sourcemap paths fail before creating any file
    toml_site = _make_flask_site(tmp_path / "toml_site")
    monkeypatch.chdir(toml_site)

    for bad_out_toml in ("static/", "static/."):
        (toml_site / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            f'output = "{bad_out_toml}"\n'
            'sources = ["templates/**/*.html"]\n',
            encoding="utf-8",
        )
        res_toml_out = runner.invoke(group, ["pywind", "build"])
        assert res_toml_out.exit_code != 0, bad_out_toml
        assert "Error:" in res_toml_out.output, bad_out_toml
        assert not (toml_site / "static").exists(), bad_out_toml

    (toml_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'sourcemap = "maps/"\n'
        'sources = ["templates/**/*.html"]\n',
        encoding="utf-8",
    )
    res_toml_sm = runner.invoke(group, ["pywind", "build"])
    assert res_toml_sm.exit_code != 0
    assert "Error:" in res_toml_sm.output
    assert not (toml_site / "maps").exists()
    assert not (toml_site / "static" / "app.css").exists()

    # Overriding both dir-like config values via CLI flags succeeds cleanly
    (toml_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/"\n'
        'sourcemap = "maps/"\n'
        'sources = ["templates/**/*.html"]\n',
        encoding="utf-8",
    )
    res_override = runner.invoke(
        group,
        ["pywind", "build", "--output", "static/override.css", "--sourcemap", "false"],
    )
    assert res_override.exit_code == 0, res_override.output
    assert (toml_site / "static" / "override.css").is_file()

    # 3. External sourcemap with output=None fails; false and inline succeed in memory
    mem_site = _make_flask_site(tmp_path / "mem_site")
    (mem_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'sources = ["templates/**/*.html"]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(mem_site)

    for ext_sm in ("true", "maps/a.map"):
        res_ext = runner.invoke(group, ["pywind", "build", "--sourcemap", ext_sm])
        assert res_ext.exit_code != 0, ext_sm
        assert "Error:" in res_ext.output, ext_sm
        assert "External sourcemap requires an output path" in res_ext.output, ext_sm
        assert not (mem_site / "maps").exists(), ext_sm

    for mem_sm in ("false", "inline"):
        res_ok = runner.invoke(group, ["pywind", "build", "--sourcemap", mem_sm])
        assert res_ok.exit_code == 0, f"{mem_sm}: {res_ok.output}"
        assert "Built <memory>" in res_ok.output, mem_sm

    for toml_sm in ("true", '"maps/a.map"', '"maps/"'):
        (mem_site / "pyproject.toml").write_text(
            '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            f"sourcemap = {toml_sm}\n"
            'sources = ["templates/**/*.html"]\n',
            encoding="utf-8",
        )
        res_toml_mem = runner.invoke(group, ["pywind", "build"])
        assert res_toml_mem.exit_code != 0, toml_sm
        assert "Error:" in res_toml_mem.output, toml_sm
        assert not (mem_site / "maps").exists(), toml_sm

    # 4. Existing non-directory cache_dir fails before writing output CSS
    cache_err_site = _make_flask_site(tmp_path / "cache_err_site")
    (cache_err_site / "cache_file").write_text("not a dir", encoding="utf-8")
    (cache_err_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'cache_dir = "cache_file"\n'
        'sources = ["templates/**/*.html"]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(cache_err_site)
    res_cache_err = runner.invoke(group, ["pywind", "build"])
    assert res_cache_err.exit_code != 0
    assert "Error:" in res_cache_err.output
    assert "Cache directory path is not a directory" in res_cache_err.output
    assert not (cache_err_site / "static").exists()

    # 5. Ancestor-is-file cache_dir raises consistent ConfigError before writing output CSS
    anc_site = _make_flask_site(tmp_path / "anc_site")
    (anc_site / "blocker").write_text("not a dir", encoding="utf-8")
    (anc_site / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n\n'
        "[tool.pywind]\n"
        'input = "styles/input.css"\n'
        'output = "static/app.css"\n'
        'cache_dir = "blocker/sub"\n'
        'sources = ["templates/**/*.html"]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(anc_site)
    res_anc_err = runner.invoke(group, ["pywind", "build"])
    assert res_anc_err.exit_code != 0
    assert "Error:" in res_anc_err.output
    assert "Cache directory path is not a directory" in res_anc_err.output
    assert not (anc_site / "static").exists()
