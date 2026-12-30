"""Opaque-box subprocess-isolated E2E tests for ``pywind.django`` (Feature #26).

Every test runs in a fresh Python subprocess so ``django.setup()`` and
``DJANGO_SETTINGS_MODULE`` never pollute the pytest runner process.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import css_inspect
import pytest
from helpers import extract_link_hrefs, run_python_subprocess


def _run_django(app_dir: Path, mode: str, code: str) -> tuple[int, str, str]:
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "mysite.settings"
    env["PYWIND_TEST_MODE"] = mode
    env["PYTHONPATH"] = f"{app_dir}{os.pathsep}{env.get('PYTHONPATH', '')}".rstrip(os.pathsep)
    proc = run_python_subprocess(code, cwd=app_dir, env=env, timeout=45.0)
    return proc.returncode, proc.stdout, proc.stderr


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_django_settings_path_input_and_template_tag(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.test import Client; "
        "resp = Client().get('/'); "
        "assert resp.status_code == 200; "
        "print(resp.content.decode('utf-8'))"
    )
    rc, stdout, stderr = _run_django(app_dir, "path", code)
    assert rc == 0, stderr
    hrefs = extract_link_hrefs(stdout)
    assert any("pywind" in h and h.endswith(".css") for h in hrefs), stdout
    assert "{% pywind_css %}" not in stdout


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_django_settings_str_input_matches_path_input(copy_fixture_to_tmp, tmp_path: Path) -> None:
    app_dir_path = copy_fixture_to_tmp("django_app", tmp_path / "p")
    app_dir_str = copy_fixture_to_tmp("django_app", tmp_path / "s")
    code = (
        "import django, hashlib; django.setup(); "
        "from django.core.management import call_command; "
        "from pathlib import Path; "
        "call_command('collectstatic', interactive=False, verbosity=0); "
        "css = Path('staticfiles/css/pywind.css').read_bytes(); "
        "print(hashlib.sha256(css).hexdigest())"
    )
    rc1, out1, err1 = _run_django(app_dir_path, "path", code)
    rc2, out2, err2 = _run_django(app_dir_str, "str", code)
    assert rc1 == 0, err1
    assert rc2 == 0, err2
    assert out1.strip() == out2.strip()


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_django_scans_forms_py_widget_attrs(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, "path", code)
    assert rc == 0, stderr
    css = (app_dir / "staticfiles" / "css" / "pywind.css").read_text(encoding="utf-8")
    for cls in ("rounded-lg", "border-slate-300", "px-3", "py-2", "bg-brand"):
        assert css_inspect.find_rules(css, selector_exact=f".{cls}", layer="utilities"), cls
    assert css_inspect.find_rules(
        css, selector_contains=r"focus\:border-teal-600", layer="utilities"
    )


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_django_collectstatic_compiles_css(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, "path", code)
    assert rc == 0, stderr
    css_path = app_dir / "staticfiles" / "css" / "pywind.css"
    assert css_path.is_file()
    css = css_path.read_text(encoding="utf-8")
    assert css_inspect.parse_layer_order(css)
    assert css_inspect.get_theme_vars(css).get("--color-brand") == "#0b6680"
    assert css_inspect.find_rules(css, selector_exact=".bg-white", layer="utilities")


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_django_manifest_staticfiles_storage_compat(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    collect_code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc1, _, err1 = _run_django(app_dir, "manifest", collect_code)
    assert rc1 == 0, err1
    manifest_file = app_dir / "staticfiles" / "staticfiles.json"
    assert manifest_file.is_file()
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    hashed_rel = manifest["paths"]["css/pywind.css"]
    assert hashed_rel != "css/pywind.css"
    assert (app_dir / "staticfiles" / hashed_rel).is_file()

    render_code = (
        "import django; django.setup(); "
        "from django.test import Client; "
        "resp = Client().get('/'); "
        "assert resp.status_code == 200; "
        "print(resp.content.decode('utf-8'))"
    )
    rc2, out2, err2 = _run_django(app_dir, "manifest", render_code)
    assert rc2 == 0, err2
    assert hashed_rel in out2


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier1
def test_django_minify_option_true_vs_false(copy_fixture_to_tmp, tmp_path: Path) -> None:
    mini_dir = copy_fixture_to_tmp("django_app", tmp_path / "mini")
    pretty_dir = copy_fixture_to_tmp("django_app", tmp_path / "pretty")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc1, _, err1 = _run_django(mini_dir, "minify_true", code)
    rc2, _, err2 = _run_django(pretty_dir, "minify_false", code)
    assert rc1 == 0, err1
    assert rc2 == 0, err2
    mini_css = (mini_dir / "staticfiles" / "css" / "pywind.css").read_text(encoding="utf-8")
    pretty_css = (pretty_dir / "staticfiles" / "css" / "pywind.css").read_text(encoding="utf-8")
    assert len(mini_css) < len(pretty_css)


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (7 tests)
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
def test_django_missing_pywind_setting_raises_clear_error(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, "missing", code)
    assert rc != 0
    assert "PYWIND" in stderr
    assert "AttributeError" not in stderr


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
def test_django_missing_input_file_error(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, "missing_input", code)
    assert rc != 0
    assert "does_not_exist.css" in stderr


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
def test_django_bad_output_traversal_rejected(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, "bad_output", code)
    assert rc != 0
    assert not (app_dir / "outside.css").exists()
    err_lower = stderr.lower()
    assert any(
        tok in err_lower
        for tok in (
            "traversal",
            "outside",
            "escape",
            "suspicious",
            "configerror",
            "integrationerror",
        )
    ), stderr


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
def test_django_multi_app_template_discovery(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, "path", code)
    assert rc == 0, stderr
    css = (app_dir / "staticfiles" / "css" / "pywind.css").read_text(encoding="utf-8")
    assert css_inspect.find_rules(css, selector_exact=".bg-white", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".bg-indigo-700", layer="utilities")


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
@pytest.mark.parametrize("bad_mode", ["invalid_type", "invalid_input_type"])
def test_django_invalid_pywind_config_type(copy_fixture_to_tmp, bad_mode: str) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc, _, stderr = _run_django(app_dir, bad_mode, code)
    assert rc != 0
    assert "PYWIND" in stderr or "INPUT" in stderr or "dict" in stderr or "Path" in stderr


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
def test_django_finder_contract_and_empty_sources(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.contrib.staticfiles import finders; "
        "found = finders.find('css/pywind.css'); "
        "assert found, 'staticfiles finder did not locate css/pywind.css'; "
        "entries = []; "
        "[entries.extend(f.list([])) for f in finders.get_finders()]; "
        "matches = [pair for pair in entries if pair[0] == 'css/pywind.css']; "
        "assert matches, f'finder.list() missing css/pywind.css: {entries}'; "
        "assert matches[0][1].exists('css/pywind.css'); "
        "print('FINDER_OK')"
    )
    rc, stdout, stderr = _run_django(app_dir, "path", code)
    assert rc == 0, stderr
    assert "FINDER_OK" in stdout

    empty_code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "call_command('collectstatic', interactive=False, verbosity=0)"
    )
    rc_e, _, err_e = _run_django(app_dir, "empty_sources", empty_code)
    assert rc_e == 0, err_e


@pytest.mark.framework
@pytest.mark.slow
@pytest.mark.tier2
def test_django_whitenoise_middleware_compat(copy_fixture_to_tmp) -> None:
    pytest.importorskip("whitenoise")
    app_dir = copy_fixture_to_tmp("django_app")
    code = (
        "import django; django.setup(); "
        "from django.core.management import call_command; "
        "from django.test import Client; "
        "call_command('collectstatic', interactive=False, verbosity=0); "
        "resp = Client().get('/static/css/pywind.css'); "
        "assert resp.status_code == 200"
    )
    rc, _, stderr = _run_django(app_dir, "whitenoise", code)
    assert rc == 0, stderr
