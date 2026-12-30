"""Opaque-box E2E tests for public error hierarchy and ``[tool.pywind]`` config (Feature #4)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest


@pytest.mark.tier1
def test_error_hierarchy_public_imports() -> None:
    import pywind

    for name in ("ConfigError", "CSSParseError", "CompileError", "IntegrationError"):
        cls = getattr(pywind, name)
        assert issubclass(cls, pywind.PyWindError)
        assert issubclass(cls, Exception)


@pytest.mark.tier1
@pytest.mark.parametrize(
    ("line", "column", "source"),
    [
        (1, 1, "styles/input.css"),
        (12, 4, "styles/app.css"),
        (5, None, None),
        (None, None, None),
    ],
)
def test_css_parse_error_location_formatting(
    line: int | None,
    column: int | None,
    source: str | None,
) -> None:
    from pywind import CSSParseError

    err = CSSParseError("unexpected token", line=line, column=column, source=source)
    assert err.line == line
    assert err.column == column
    assert err.source == source
    assert "unexpected token" in str(err)


@pytest.mark.tier1
def test_load_config_verbatim_index_html_toml(make_project) -> None:
    import pywind

    toml_text = (
        "[tool.pywind]\n"
        'input   = "styles/input.css"\n'
        'output  = "static/dist/app.css"\n'
        'sources = ["templates/**/*.html", "src/**/*.py"]\n'
        "minify  = true\n"
    )
    root = make_project(pyproject_toml=toml_text)
    cfg = pywind.load_config(root)
    assert cfg.input == (root / "styles/input.css").resolve()
    assert cfg.output == (root / "static/dist/app.css").resolve()
    assert cfg.sources == ("templates/**/*.html", "src/**/*.py")
    assert cfg.minify is True


@pytest.mark.tier1
@pytest.mark.parametrize(
    ("files", "pyproject", "expected"),
    [
        (
            {},
            '[project]\nname="a"\ndependencies=["fastapi>=0.115"]\n',
            "fastapi",
        ),
        (
            {"manage.py": "print('django')\n"},
            '[project]\nname="b"\ndependencies=["django>=4.2"]\n',
            "django",
        ),
        (
            {},
            '[project]\nname="c"\ndependencies=["flask>=3.0"]\n',
            "flask",
        ),
        (
            {},
            '[project]\nname="d"\ndependencies=["python-fasthtml>=0.15"]\n',
            "fasthtml",
        ),
        (
            {},
            '[project]\nname="e"\ndependencies=[]\n',
            "generic",
        ),
    ],
)
def test_detect_framework_all_four_plus_generic(
    make_project,
    files: dict[str, str],
    pyproject: str,
    expected: str,
) -> None:
    import pywind

    root = make_project(pyproject_toml=pyproject, files=files)
    assert pywind.detect_framework(root) == expected


@pytest.mark.tier1
def test_resolve_safe_path_valid_nested_and_normalized(tmp_path: Path) -> None:
    import pywind

    resolved = pywind.resolve_safe_path(tmp_path, "styles/input.css")
    assert resolved == (tmp_path / "styles/input.css").resolve()
    normalized = pywind.resolve_safe_path(tmp_path, "./styles/../templates/index.html")
    assert normalized == (tmp_path / "templates/index.html").resolve()


@pytest.mark.tier2
def test_load_config_missing_pyproject_or_tool_table(make_project) -> None:
    import pywind

    empty_root = make_project()
    cfg = pywind.load_config(empty_root)
    assert cfg.root == empty_root.resolve()
    assert cfg.minify is False
    assert cfg.sourcemap is False
    assert cfg.sources == ()

    no_table = make_project(pyproject_toml='[project]\nname="x"\n')
    cfg2 = pywind.load_config(no_table)
    assert cfg2.sources == ()


@pytest.mark.tier2
def test_load_config_rejects_malformed_toml_and_unknown_keys(make_project) -> None:
    import pywind

    bad_toml = make_project(pyproject_toml="[tool.pywind\ninvalid = true\n")
    with pytest.raises(pywind.ConfigError, match=r"TOML|parse|invalid"):
        pywind.load_config(bad_toml)

    bad_utf8 = make_project(files={"pyproject.toml": b"\xff\xfe\x00"})
    with pytest.raises(pywind.ConfigError, match=r"UTF-8|decode|encoding"):
        pywind.load_config(bad_utf8)

    unknown = make_project(pyproject_toml="[tool.pywind]\nfoo = 1\n")
    with pytest.raises(pywind.ConfigError, match=r"foo|unknown"):
        pywind.load_config(unknown)


@pytest.mark.tier2
@pytest.mark.parametrize(
    "bad_target",
    [
        "../outside.css",
        "/etc/passwd",
        "..\\outside.css",
        "C:\\win\\a.css",
        "\\\\srv\\share",
        "a\x00b",
    ],
)
def test_resolve_safe_path_rejects_traversal_and_absolute_paths(
    tmp_path: Path,
    bad_target: str,
) -> None:
    import pywind

    with pytest.raises(
        pywind.ConfigError,
        match=r"escape|traversal|outside|absolute|null|invalid|drive|UNC|not allowed",
    ):
        pywind.resolve_safe_path(tmp_path, bad_target)


@pytest.mark.tier2
def test_resolve_safe_path_rejects_symlink_escape(tmp_path: Path) -> None:
    import pywind

    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside.css"
    outside.write_text("body { color: red; }", encoding="utf-8")
    link = project / "escape.css"
    link.symlink_to(outside)
    with pytest.raises(pywind.ConfigError, match=r"escape|outside|symlink|traversal"):
        pywind.resolve_safe_path(project, "escape.css")


@pytest.mark.tier2
@pytest.mark.parametrize(
    "toml_body",
    [
        'sources = ["../**/*.html"]',
        'sources = ["{.}/../a.html"]',
        'sourcemap = "true"',
        'sourcemap = "INLINE"',
    ],
)
def test_load_config_rejects_glob_traversal_and_invalid_sourcemap(
    make_project,
    toml_body: str,
) -> None:
    import pywind

    root = make_project(pyproject_toml=f"[tool.pywind]\n{toml_body}\n")
    with pytest.raises(pywind.ConfigError, match=r"sourcemap|source|traversal|escape|invalid"):
        pywind.load_config(root)


@pytest.mark.tier2
def test_pywind_config_is_immutable_and_slotted() -> None:
    import pywind

    cfg = pywind.PyWindConfig()
    assert not hasattr(cfg, "__dict__")
    with pytest.raises(FrozenInstanceError):
        cfg.minify = True  # type: ignore[misc]
