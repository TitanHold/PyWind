"""Opaque-box E2E tests for FastHTML ``pywind.fasthtml.pywind_headers`` (Feature #28)."""

from __future__ import annotations

from pathlib import Path

import css_inspect
import pytest
from helpers import assert_minified_css, extract_style_contents, run_python_subprocess


def _render_headers_html(headers: tuple[object, ...]) -> str:
    from fasthtml.common import to_xml

    parts: list[str] = []
    for item in headers:
        if hasattr(item, "__html__"):
            parts.append(str(item.__html__()))
        else:
            parts.append(str(to_xml(item)))
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Tier 1 — Happy Path (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.tier1
def test_fasthtml_real_app_fixture(copy_fixture_to_tmp, monkeypatch: pytest.MonkeyPatch) -> None:
    app_dir = copy_fixture_to_tmp("fasthtml_app")
    monkeypatch.chdir(app_dir)
    code = (
        "import importlib.util; "
        "from starlette.testclient import TestClient; "
        "spec = importlib.util.spec_from_file_location('fh_main', 'main.py'); "
        "mod = importlib.util.module_from_spec(spec); "
        "spec.loader.exec_module(mod); "
        "resp = TestClient(mod.app).get('/'); "
        "assert resp.status_code == 200; "
        "print(resp.text)"
    )
    proc = run_python_subprocess(code, cwd=app_dir)
    assert proc.returncode == 0, proc.stderr
    html = proc.stdout
    assert "Pure Python" in html
    assert "<style" in html.lower()
    for cls in (
        ".inline-flex",
        ".rounded-full",
        ".px-3",
        ".py-1",
        ".text-xs",
        ".bg-teal-700",
        ".p-8",
    ):
        assert cls in html, cls


@pytest.mark.framework
@pytest.mark.tier1
def test_fasthtml_standalone_duck_typed_without_fasthtml_import(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fasthtml_app")
    code = (
        "import sys; "
        "sys.modules['fasthtml'] = None; "
        "sys.modules['fasthtml.common'] = None; "
        "from pathlib import Path; "
        "from pywind.fasthtml import pywind_headers; "
        "hdrs = pywind_headers('main.py', root=Path.cwd()); "
        "assert isinstance(hdrs, tuple) and len(hdrs) >= 1; "
        "rendered = hdrs[0].__html__() if hasattr(hdrs[0], '__html__') else str(hdrs[0].__ft__()); "
        "assert '<style' in rendered.lower() and '.bg-teal-700' in rendered; "
        "print('DUCK_OK')"
    )
    proc = run_python_subprocess(code, cwd=app_dir)
    assert proc.returncode == 0, proc.stderr
    assert "DUCK_OK" in proc.stdout


@pytest.mark.framework
@pytest.mark.tier1
def test_fasthtml_scans_cls_tw_and_tw_merge(copy_fixture_to_tmp) -> None:
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    hdrs = pywind_headers("components.py", root=app_dir)
    html = _render_headers_html(hdrs)
    for cls in (".grid", ".gap-4", ".flex", ".items-center", ".p-4", ".text-emerald-700"):
        assert cls in html, cls


@pytest.mark.framework
@pytest.mark.tier1
def test_fasthtml_inline_true_vs_false(copy_fixture_to_tmp) -> None:
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    inline_html = _render_headers_html(pywind_headers("main.py", root=app_dir, inline=True))
    link_html = _render_headers_html(pywind_headers("main.py", root=app_dir, inline=False))
    assert "<style" in inline_html.lower()
    assert ".bg-teal-700" in inline_html
    assert "<link" in link_html.lower()
    assert 'rel="stylesheet"' in link_html.lower()


@pytest.mark.framework
@pytest.mark.tier1
def test_fasthtml_multiple_sources_custom_input_theme_minify(copy_fixture_to_tmp) -> None:
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    (app_dir / "theme_tokens.py").write_text('cls = "bg-brand text-accent"\n', encoding="utf-8")
    hdrs = pywind_headers(
        "main.py",
        "components.py",
        "theme_tokens.py",
        input_css="styles/input.css",
        theme={"--color-accent": "#d97706"},
        minify=True,
        root=app_dir,
    )
    html = _render_headers_html(hdrs)
    assert ".bg-teal-700" in html
    assert ".text-emerald-700" in html
    assert "--color-brand" in html
    assert "--color-accent" in html
    styles = extract_style_contents(html)
    assert styles, html
    assert_minified_css(styles[0])


# ---------------------------------------------------------------------------
# Tier 2 — Boundary & Corner Cases (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.tier2
def test_fasthtml_missing_source_file_error(copy_fixture_to_tmp) -> None:
    from pywind import ConfigError, IntegrationError
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    with pytest.raises((FileNotFoundError, ConfigError, IntegrationError)):
        pywind_headers("nonexistent.py", root=app_dir)


@pytest.mark.framework
@pytest.mark.tier2
def test_fasthtml_missing_input_css_error(copy_fixture_to_tmp) -> None:
    from pywind import ConfigError, IntegrationError
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    with pytest.raises((FileNotFoundError, ConfigError, IntegrationError)):
        pywind_headers("main.py", input_css="styles/missing.css", root=app_dir)


@pytest.mark.framework
@pytest.mark.tier2
@pytest.mark.parametrize("bad_src", ["../../etc/passwd", "../outside.py"])
def test_fasthtml_path_traversal_rejected(copy_fixture_to_tmp, bad_src: str) -> None:
    from pywind import ConfigError, IntegrationError
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    with pytest.raises((ConfigError, IntegrationError)):
        pywind_headers(bad_src, root=app_dir)


@pytest.mark.framework
@pytest.mark.tier2
def test_fasthtml_empty_or_comment_only_py_file(tmp_path: Path) -> None:
    from pywind.fasthtml import pywind_headers

    empty_py = tmp_path / "empty.py"
    empty_py.write_text("# comment only\npass\n", encoding="utf-8")
    hdrs = pywind_headers("empty.py", root=tmp_path)
    assert isinstance(hdrs, tuple)
    assert len(hdrs) >= 1
    html = _render_headers_html(hdrs)
    assert "<style" in html.lower()


@pytest.mark.framework
@pytest.mark.tier2
def test_fasthtml_path_object_sources(copy_fixture_to_tmp) -> None:
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    hdrs = pywind_headers(app_dir / "main.py", root=app_dir)
    html = _render_headers_html(hdrs)
    assert ".bg-teal-700" in html


@pytest.mark.framework
@pytest.mark.tier2
def test_fasthtml_inline_style_tag_breakout_safe(copy_fixture_to_tmp) -> None:
    from pywind.fasthtml import pywind_headers

    app_dir = copy_fixture_to_tmp("fasthtml_app")
    (app_dir / "styles" / "evil.css").write_text(
        '@import "pywind";\n/* </style><script>alert(1)</script> */\n',
        encoding="utf-8",
    )
    (app_dir / "evil_comp.py").write_text(
        "CLS = \"content-['</style><script>x</script>'] flex\"\n",
        encoding="utf-8",
    )
    hdrs = pywind_headers("evil_comp.py", input_css="styles/evil.css", root=app_dir, inline=True)
    html = _render_headers_html(hdrs)
    assert "</style><script>" not in html.lower()
    styles = extract_style_contents(html)
    assert styles, html
    for style_css in styles:
        assert css_inspect.detect_css_injection(style_css) == []
