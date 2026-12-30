"""Unit tests for pywind exports, error hierarchy, configuration, and path safety."""

from __future__ import annotations

import fnmatch
import importlib.metadata
import importlib.util
import os
import re
import time
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import pywind
from pywind.config import (
    _AST_MAX_BYTES,
    _AST_MAX_DEPTH,
    _AST_MAX_FILES,
    PyWindConfig,
    _bracket_matches_dot,
    detect_framework,
    load_config,
    resolve_safe_path,
)
from pywind.errors import (
    CompileError,
    ConfigError,
    CSSParseError,
    IntegrationError,
    PyWindError,
)

if TYPE_CHECKING:
    from conftest import ProjectFactory

_EXTRA_CLAUSE_RE = re.compile(
    r"""^(?:extra\s*==\s*(['"])[A-Za-z0-9_.-]+\1|(['"])[A-Za-z0-9_.-]+\2\s*==\s*extra)$"""
)


def _split_outside_quotes(text: str, sep: str) -> list[str] | None:
    parts: list[str] = []
    start = 0
    in_quote: str | None = None
    for idx, ch in enumerate(text):
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == sep:
            parts.append(text[start:idx])
            start = idx + 1
    if in_quote is not None:
        return None
    parts.append(text[start:])
    return parts


def _strip_outer_parens(expr: str) -> str | None:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        in_quote: str | None = None
        matches_end = False
        for idx, ch in enumerate(s):
            if in_quote is not None:
                if ch == in_quote:
                    in_quote = None
            elif ch in ("'", '"'):
                in_quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth < 0:
                    return None
                if depth == 0:
                    matches_end = idx == len(s) - 1
                    break
        if in_quote is not None or depth != 0:
            return None
        if not matches_end:
            break
        s = s[1:-1].strip()
    return s


def _split_top_level_keyword(expr: str, kw: str) -> list[str] | None:
    parts: list[str] = []
    start = 0
    depth = 0
    in_quote: str | None = None
    i = 0
    n = len(expr)
    klen = len(kw)
    while i < n:
        ch = expr[i]
        if in_quote is not None:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_quote = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0 and expr.startswith(kw, i):
            left_ok = i == 0 or not (expr[i - 1].isalnum() or expr[i - 1] == "_")
            end = i + klen
            right_ok = end == n or not (expr[end].isalnum() or expr[end] == "_")
            if left_ok and right_ok:
                part = expr[start:i].strip()
                if not part:
                    return None
                parts.append(part)
                start = end
                i = end
                continue
        i += 1
    if in_quote is not None or depth != 0:
        return None
    tail = expr[start:].strip()
    if not tail:
        return None
    parts.append(tail)
    return parts


def _is_extra_clause(expr: str) -> bool:
    raw = expr.strip()
    s = _strip_outer_parens(raw)
    if not s:
        return False
    if _EXTRA_CLAUSE_RE.match(s):
        return True
    return raw.startswith("(") and raw.endswith(")") and s != raw and _is_extra_only_marker(s)


def _is_extra_only_marker(expr: str) -> bool:
    s = _strip_outer_parens(expr)
    if not s:
        return False
    or_parts = _split_top_level_keyword(s, "or")
    if or_parts is None:
        return False
    if len(or_parts) >= 2:
        return all(_is_extra_only_marker(part) for part in or_parts)
    and_parts = _split_top_level_keyword(s, "and")
    if and_parts is None:
        return False
    if len(and_parts) >= 2:
        return any(_is_extra_clause(part) for part in and_parts)
    return _is_extra_clause(s)


def _is_extra_only_requirement(req: str) -> bool:
    parts = _split_outside_quotes(req, ";")
    if parts is None or len(parts) != 2:
        return False
    if not parts[0].strip() or not parts[1].strip():
        return False
    return _is_extra_only_marker(parts[1])


class _BytesPathLike:
    def __fspath__(self) -> bytes:
        return b"styles/input.css"


class _ValueErrorPathLike:
    def __fspath__(self) -> str:
        raise ValueError("boom-val")


# ---------------------------------------------------------------------------
# Public exports, py.typed, and zero-dependency packaging metadata
# ---------------------------------------------------------------------------


def test_public_exports_and_version() -> None:
    expected = [
        "CSSParseError",
        "CompileError",
        "CompileResult",
        "CompileStats",
        "ConfigError",
        "IntegrationError",
        "PyWindConfig",
        "PyWindError",
        "__version__",
        "compile",
        "compile_file",
        "compile_project",
        "detect_framework",
        "load_config",
        "resolve_safe_path",
        "tw",
        "tw_merge",
    ]
    assert pywind.__version__ == "0.1.0"
    assert pywind.__all__ == expected
    for name in expected:
        assert hasattr(pywind, name)


def test_py_typed_marker_is_empty_file() -> None:
    assert pywind.__file__ is not None
    marker = Path(pywind.__file__).with_name("py.typed")
    assert marker.is_file()
    assert marker.stat().st_size == 0


def test_package_metadata_has_zero_unconditional_runtime_deps() -> None:
    assert importlib.metadata.version("pywind-css") == "0.1.0"
    requires = importlib.metadata.requires("pywind-css") or []
    unconditional = [req for req in requires if not _is_extra_only_requirement(req)]
    assert unconditional == []


def test_entry_points_registered() -> None:
    console_eps = {ep.name: ep for ep in importlib.metadata.entry_points(group="console_scripts")}
    assert "pywind" in console_eps
    assert console_eps["pywind"].value == "pywind.cli:main"
    assert callable(console_eps["pywind"].load())

    flask_eps = {ep.name: ep for ep in importlib.metadata.entry_points(group="flask.commands")}
    assert "pywind" in flask_eps
    assert flask_eps["pywind"].value == "pywind.flask:pywind_cli"
    if importlib.util.find_spec("click") is not None:
        assert callable(flask_eps["pywind"].load())


@pytest.mark.parametrize(
    ("req", "expected"),
    [
        ("foo>=1.0", False),
        ("foo>=1.0; python_version < '3.12'", False),
        ("foo>=1.0; extra == 'all' or python_version < '3.12'", False),
        ("foo>=1.0; sys_platform == 'win32' or extra == 'all'", False),
        ("foo>=1.0; (sys_platform == 'win32' or extra == 'all') and extra == 'all'", True),
        ("foo>=1.0; sys_platform == 'win32' and extra == 'watch'", True),
        ("foo>=1.0; (python_version < '3.12') and extra == 'all'", True),
        ("foo>=1.0; extra == 'foo' and extra == 'bar'", True),
        ("foo>=1.0; extra == 'watch'", True),
        ('foo>=1.0; extra == "watch"', True),
        (
            "foo>=1.0; sys_platform == 'linux' or python_version >= '3.11' and extra == 'all'",
            False,
        ),
        ("foo>=1.0; os_name == 'posix' or os_name == 'nt' and extra == 'watch'", False),
        ("foo>=1.0; python_version >= '3.0' or '1' == '1' and extra == 'all'", False),
        (
            "foo>=1.0; (sys_platform == 'linux') or python_version >= '3.11' and extra == 'all'",
            False,
        ),
        (
            "foo>=1.0; sys_platform == 'linux' or (python_version >= '3.11' and extra == 'all')",
            False,
        ),
        ("foo>=1.0; extra != 'foo' and extra == 'watch'", True),
        ("foo>=1.0; extra != 'watch'", False),
        ("foo>=1.0; sys_platform == 'linux' and extra != 'watch'", False),
        ("foo>=1.0; sys_platform == 'linux'; extra == 'watch'", False),
        ("foo>=1.0; 'linux' in sys_platform and extra == 'watch'", True),
        ("foo>=1.0; (extra == 'watch')", True),
        ("foo>=1.0; extra == 'watch' and sys_platform == 'linux'", True),
        ("foo>=1.0; (extra == 'a' or extra == 'b')", True),
        ("foo>=1.0; 'watch' == extra", True),
        ("foo>=1.0; extra == 'watch' or extra == 'all'", True),
        (
            "foo>=1.0; (sys_platform == 'linux' or extra == 'a') "
            "and (python_version >= '3.11' or extra == 'b')",
            False,
        ),
        ("foo>=1.0; sys_platform == 'linux' and extra == 'a' or extra == 'b'", True),
        ("foo>=1.0; (extra == 'a') and ((extra == 'b') or (extra == 'c'))", True),
        ("foo>=1.0; extra == 'watch", False),
        ("foo>=1.0; (extra == 'watch'", False),
        ("foo>=1.0; extra == 'watch' and", False),
        ("foo>=1.0; 'a;b' == 'a;b' and extra == 'watch'", True),
    ],
)
def test_extra_only_requirement_evaluator(req: str, expected: bool) -> None:
    assert _is_extra_only_requirement(req) is expected


# ---------------------------------------------------------------------------
# Error hierarchy
# ---------------------------------------------------------------------------


def test_error_hierarchy_relationships() -> None:
    assert issubclass(PyWindError, Exception)
    subclasses = (ConfigError, CSSParseError, CompileError, IntegrationError)
    for cls in subclasses:
        assert issubclass(cls, PyWindError)
    assert len(set(subclasses)) == len(subclasses)


def test_css_parse_error_defaults_and_positional_args() -> None:
    default_err = CSSParseError("bad syntax")
    assert default_err.message == "bad syntax"
    assert default_err.args == ("bad syntax",)
    assert default_err.line is None
    assert default_err.column is None
    assert default_err.source is None

    pos_err = CSSParseError("unexpected token", 0, 0, "input.css")
    assert pos_err.line == 0
    assert pos_err.column == 0
    assert pos_err.source == "input.css"
    assert str(pos_err) == "input.css:0:0: unexpected token"


@pytest.mark.parametrize(
    ("source", "line", "column", "expected"),
    [
        (None, None, None, "boom"),
        ("", None, None, "boom"),
        ("app.css", None, None, "app.css: boom"),
        ("app.css", 4, None, "app.css:4: boom"),
        ("app.css", 4, 12, "app.css:4:12: boom"),
        ("app.css", None, 12, "app.css (column 12): boom"),
        (None, 4, None, "line 4: boom"),
        (None, 4, 12, "line 4:12: boom"),
        (None, None, 12, "column 12: boom"),
        ("", 0, 0, "line 0:0: boom"),
    ],
)
def test_css_parse_error_str_formatting(
    source: str | None,
    line: int | None,
    column: int | None,
    expected: str,
) -> None:
    err = CSSParseError("boom", line=line, column=column, source=source)
    assert str(err) == expected
    assert err.message == "boom"
    assert err.args[0] == "boom"


# ---------------------------------------------------------------------------
# PyWindConfig dataclass
# ---------------------------------------------------------------------------


def test_pywind_config_defaults_immutability_and_slots() -> None:
    cfg = PyWindConfig()
    assert cfg.input is None
    assert cfg.output is None
    assert cfg.sources == ()
    assert cfg.minify is False
    assert cfg.sourcemap is False
    assert cfg.cache_dir is None
    assert cfg.root == Path(".")
    assert hasattr(PyWindConfig, "__slots__")
    assert not hasattr(cfg, "__dict__")

    with pytest.raises(FrozenInstanceError):
        cfg.minify = True  # type: ignore[misc]


# ---------------------------------------------------------------------------
# resolve_safe_path
# ---------------------------------------------------------------------------


def test_resolve_safe_path_allows_valid_paths(tmp_path: Path) -> None:
    base = tmp_path / "app"
    (base / "styles").mkdir(parents=True)
    input_css = base / "styles" / "input.css"
    input_css.write_text("", encoding="utf-8")

    assert resolve_safe_path(base, ".") == base.resolve()
    assert resolve_safe_path(base, "styles/input.css") == input_css.resolve()
    assert resolve_safe_path(base, "dist/new/out.css") == (base / "dist" / "new" / "out.css")
    assert resolve_safe_path(base, str(input_css)) == input_css.resolve()
    assert resolve_safe_path(base, "styles/../templates/index.html") == (
        base.resolve() / "templates" / "index.html"
    )
    assert resolve_safe_path(base, "styles\\literal.css") == (
        base.resolve() / "styles\\literal.css"
    )


def test_resolve_safe_path_rejects_traversal_and_invalid_inputs(tmp_path: Path) -> None:
    base = tmp_path / "app"
    sibling = tmp_path / "app2"
    base.mkdir()
    sibling.mkdir()

    # Note: pathlib normalizes Path("") to "." (os.fspath(Path("")) == "."), so
    # empty-string base rejection applies to str / whitespace PathLike inputs.
    with pytest.raises(ConfigError, match="must not be empty"):
        resolve_safe_path("", "x")  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="must not be empty"):
        resolve_safe_path("   ", "x")  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="must not be empty"):
        resolve_safe_path(Path("   "), "x")
    with pytest.raises(ConfigError, match="must not be empty"):
        resolve_safe_path(base, "")
    with pytest.raises(ConfigError, match="must not be empty"):
        resolve_safe_path(base, "   ")
    with pytest.raises(ConfigError, match="null byte"):
        resolve_safe_path(base, "styles/a\x00.css")
    with pytest.raises(ConfigError, match="null byte"):
        resolve_safe_path(Path(f"{base}\x00"), "styles/a.css")
    with pytest.raises(ConfigError, match="path string or str PathLike"):
        resolve_safe_path(base, 123)  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="path string or str PathLike"):
        resolve_safe_path(base, _ValueErrorPathLike())
    with pytest.raises(ConfigError, match="not bytes"):
        resolve_safe_path(base, _BytesPathLike())  # type: ignore[arg-type]

    with pytest.raises(ConfigError, match="escapes project root"):
        resolve_safe_path(base, "../secret.css")
    with pytest.raises(ConfigError, match="escapes project root"):
        resolve_safe_path(base, "styles/../../secret.css")
    with pytest.raises(ConfigError, match="escapes project root"):
        resolve_safe_path(base, str(sibling / "evil.css"))
    with pytest.raises(ConfigError, match="escapes project root"):
        resolve_safe_path(base, "../app2/evil.css")


@pytest.mark.skipif(os.name == "nt", reason="POSIX cross-platform Windows-syntax guards")
@pytest.mark.parametrize(
    ("target", "match"),
    [
        (r"..\outside.css", "backslash traversal"),
        (r"styles\..\..\outside.css", "backslash traversal"),
        (r"\etc\passwd", "rooted backslash"),
        (r"C:\Windows\win.ini", "Windows drive path"),
        ("c:/Windows/win.ini", "Windows drive path"),
        (r"C:..\out", "Windows drive path"),
        ("C:../out", "Windows drive path"),
        ("C:..", "Windows drive path"),
        (r"\\server\share\file.css", "UNC path"),
        (r"\\", "UNC path"),
    ],
)
def test_resolve_safe_path_rejects_windows_and_unc_syntax_on_posix(
    tmp_path: Path,
    target: str,
    match: str,
) -> None:
    base = tmp_path / "app"
    base.mkdir()
    with pytest.raises(ConfigError, match=match):
        resolve_safe_path(base, target)


def test_resolve_safe_path_symlink_containment_and_loops(tmp_path: Path) -> None:
    base = tmp_path / "app"
    outside = tmp_path / "outside"
    base.mkdir()
    outside.mkdir()

    secret = outside / "secret.css"
    secret.write_text("body {}", encoding="utf-8")
    internal = base / "real.css"
    internal.write_text("p {}", encoding="utf-8")

    (base / "ok_link.css").symlink_to(internal)
    (base / "escape_link.css").symlink_to(secret)
    (base / "dangling_abs.css").symlink_to(outside / "missing.css")
    (base / "dangling_rel.css").symlink_to("../outside/missing.css")
    (base / "dir_escape").symlink_to(outside)

    loop_a = base / "loop_a"
    loop_b = base / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    assert resolve_safe_path(base, "ok_link.css") == internal.resolve()

    for bad in (
        "escape_link.css",
        "dangling_abs.css",
        "dangling_rel.css",
        "dir_escape/sub/evil.css",
    ):
        with pytest.raises(ConfigError, match="escapes project root"):
            resolve_safe_path(base, bad)

    with pytest.raises(ConfigError, match="Failed to resolve path"):
        resolve_safe_path(base, "loop_a")
    with pytest.raises(ConfigError, match="Failed to resolve path"):
        resolve_safe_path(base, "loop_a/sub/file.css")
    with pytest.raises(ConfigError, match="Failed to resolve base path"):
        resolve_safe_path(loop_a, "styles.css")


# ---------------------------------------------------------------------------
# load_config
# ---------------------------------------------------------------------------


def test_load_config_defaults_and_root_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    cfg = load_config()
    assert cfg == PyWindConfig(root=tmp_path.resolve())

    missing_root = tmp_path / "does-not-exist"
    assert load_config(root=missing_root) == PyWindConfig(root=missing_root.resolve())

    regular_file = tmp_path / "not_a_dir.toml"
    regular_file.write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="not a directory"):
        load_config(root=regular_file)

    with pytest.raises(ConfigError, match="must not be empty"):
        load_config(root="")
    with pytest.raises(ConfigError, match="must not be empty"):
        load_config(root="   ")

    loop = tmp_path / "root_loop"
    loop.symlink_to(loop)
    with pytest.raises(ConfigError, match="Failed to resolve project root"):
        load_config(root=loop)


def test_load_config_pyproject_path_errors_and_overrides(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    outside = tmp_path / "shared.toml"
    outside.write_text("[tool.pywind]\nminify = true\n", encoding="utf-8")

    # Explicit absolute pyproject_path outside root is permitted.
    cfg_abs = load_config(root=root, pyproject_path=outside)
    assert cfg_abs.minify is True
    assert cfg_abs.root == root.resolve()

    # Explicit relative pyproject_path resolves relative to root.
    make_project(
        root=root,
        files={"configs/pywind.toml": '[tool.pywind]\ninput = "styles/in.css"\n'},
    )
    cfg_rel = load_config(root=root, pyproject_path="configs/pywind.toml")
    assert cfg_rel.input == root.resolve() / "styles" / "in.css"

    # Empty / missing / directory explicit pyproject_path.
    with pytest.raises(ConfigError, match="must not be empty"):
        load_config(root=root, pyproject_path="  ")
    with pytest.raises(ConfigError, match="not found"):
        load_config(root=root, pyproject_path="missing.toml")
    with pytest.raises(ConfigError, match="not a file"):
        load_config(root=root, pyproject_path="configs")

    # Dangling symlink at default pyproject.toml raises ConfigError instead of defaulting.
    dangling_root = tmp_path / "dangling"
    dangling_root.mkdir()
    (dangling_root / "pyproject.toml").symlink_to(tmp_path / "nope.toml")
    with pytest.raises(ConfigError, match="broken or unreadable"):
        load_config(root=dangling_root)

    # Default pyproject.toml symlink pointing outside root is rejected.
    ext_link_root = tmp_path / "ext_link"
    ext_link_root.mkdir()
    (ext_link_root / "pyproject.toml").symlink_to(outside)
    with pytest.raises(ConfigError, match="escapes project root"):
        load_config(root=ext_link_root)

    # Default pyproject.toml symlink staying inside root is allowed.
    int_link_root = make_project(
        root=tmp_path / "int_link",
        files={"configs/base.toml": "[tool.pywind]\nminify = true\n"},
    )
    (int_link_root / "pyproject.toml").symlink_to(int_link_root / "configs" / "base.toml")
    assert load_config(root=int_link_root).minify is True

    # Directory named pyproject.toml raises ConfigError.
    dir_cfg_root = tmp_path / "dir_cfg"
    (dir_cfg_root / "pyproject.toml").mkdir(parents=True)
    with pytest.raises(ConfigError, match="not a file"):
        load_config(root=dir_cfg_root)


def test_load_config_toml_syntax_utf8_and_table_shapes(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    bad_toml = make_project(root=tmp_path / "bad_toml", pyproject_toml="[tool.pywind\n")
    with pytest.raises(ConfigError, match="Invalid TOML"):
        load_config(root=bad_toml)

    bad_utf8 = make_project(
        root=tmp_path / "bad_utf8",
        files={"pyproject.toml": b"\xff\xfeinvalid"},
    )
    with pytest.raises(ConfigError, match="Invalid UTF-8"):
        load_config(root=bad_utf8)

    huge_pos = make_project(
        root=tmp_path / "huge_pos",
        pyproject_toml="x = " + "9" * 4301 + "\n",
    )
    with pytest.raises(ConfigError, match="Failed to read"):
        load_config(root=huge_pos)

    huge_neg = make_project(
        root=tmp_path / "huge_neg",
        pyproject_toml="x = -" + "9" * 5000 + "\n",
    )
    with pytest.raises(ConfigError, match="Failed to read"):
        load_config(root=huge_neg)

    bad_tool = make_project(root=tmp_path / "bad_tool", pyproject_toml='tool = "oops"\n')
    with pytest.raises(ConfigError, match=r"\[tool\]"):
        load_config(root=bad_tool)

    bad_table = make_project(
        root=tmp_path / "bad_table",
        pyproject_toml='[tool]\npywind = ["nope"]\n',
    )
    with pytest.raises(ConfigError, match=r"\[tool\.pywind\]"):
        load_config(root=bad_table)

    no_tool = make_project(
        root=tmp_path / "no_tool",
        pyproject_toml='[project]\nname = "demo"\n',
    )
    assert load_config(root=no_tool) == PyWindConfig(root=no_tool.resolve())

    no_pywind = make_project(
        root=tmp_path / "no_pywind",
        pyproject_toml="[tool.ruff]\nline-length = 100\n",
    )
    assert load_config(root=no_pywind) == PyWindConfig(root=no_pywind.resolve())


def test_load_config_valid_full_and_unknown_keys(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    root = make_project(
        root=tmp_path / "full",
        pyproject_toml=(
            "[tool.pywind]\n"
            'input = "styles/input.css"\n'
            'output = "static/pywind.css"\n'
            'sources = ["templates/**/*.html", "*/forms.py", "templates/v1..v2/*.html",'
            ' "src/**/*.{py,html}"]\n'
            "minify = true\n"
            'sourcemap = "inline"\n'
            'cache_dir = ".pywind_cache"\n'
        ),
    )
    cfg = load_config(root=root)
    assert cfg.input == root.resolve() / "styles" / "input.css"
    assert cfg.output == root.resolve() / "static" / "pywind.css"
    assert cfg.sources == (
        "templates/**/*.html",
        "*/forms.py",
        "templates/v1..v2/*.html",
        "src/**/*.{py,html}",
    )
    assert cfg.minify is True
    assert cfg.sourcemap == "inline"
    assert cfg.cache_dir == root.resolve() / ".pywind_cache"
    assert cfg.root == root.resolve()

    typo_root = make_project(
        root=tmp_path / "typo",
        pyproject_toml="[tool.pywind]\nminfy = true\n",
    )
    with pytest.raises(ConfigError, match=r"Unknown \[tool\.pywind\] key"):
        load_config(root=typo_root)

    override_root = make_project(
        root=tmp_path / "override_root",
        pyproject_toml='[tool.pywind]\nroot = "."\n',
    )
    with pytest.raises(ConfigError, match=r"Unknown \[tool\.pywind\] key"):
        load_config(root=override_root)


@pytest.mark.parametrize(
    ("raw_line", "expected"),
    [
        ("sourcemap = false", False),
        ("sourcemap = true", True),
        ('sourcemap = "inline"', "inline"),
    ],
)
def test_load_config_sourcemap_valid_scalars(
    tmp_path: Path,
    make_project: ProjectFactory,
    raw_line: str,
    expected: bool | str,
) -> None:
    root = make_project(root=tmp_path / "sm", pyproject_toml=f"[tool.pywind]\n{raw_line}\n")
    assert load_config(root=root).sourcemap == expected


def test_load_config_sourcemap_path_and_invalid_values(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    sm_path_root = make_project(
        root=tmp_path / "sm_path",
        pyproject_toml='[tool.pywind]\nsourcemap = "static/app.css.map"\n',
    )
    assert load_config(root=sm_path_root).sourcemap == (
        sm_path_root.resolve() / "static" / "app.css.map"
    )

    bad_cases = [
        ('sourcemap = "../evil.map"', "escapes project root"),
        ('sourcemap = ""', "must not be empty"),
        ('sourcemap = "   "', "must not be empty"),
        ('sourcemap = "true"', "TOML boolean"),
        ('sourcemap = "true "', "TOML boolean"),
        ('sourcemap = " false"', "TOML boolean"),
        ('sourcemap = "FALSE"', "TOML boolean"),
        ('sourcemap = "inline "', "TOML boolean"),
        ('sourcemap = "INLINE"', "TOML boolean"),
        ("sourcemap = 1", "boolean, 'inline', or a file path"),
    ]
    if os.name != "nt":
        bad_cases.append(('sourcemap = "C:\\\\out.map"', "Windows drive"))
        bad_cases.append(('sourcemap = "C:..\\\\out.map"', "Windows drive"))
    for idx, (line, match) in enumerate(bad_cases):
        bad_root = make_project(
            root=tmp_path / f"sm_bad_{idx}",
            pyproject_toml=f"[tool.pywind]\n{line}\n",
        )
        with pytest.raises(ConfigError, match=match):
            load_config(root=bad_root)


def test_load_config_minify_and_optional_path_validation(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    for idx, val in enumerate(("1", "0", '"true"', "[]")):
        root = make_project(
            root=tmp_path / f"min_bad_{idx}",
            pyproject_toml=f"[tool.pywind]\nminify = {val}\n",
        )
        with pytest.raises(ConfigError, match="boolean"):
            load_config(root=root)

    for key in ("input", "output", "cache_dir"):
        for idx, (val, match) in enumerate(
            [
                ("123", "must be a string"),
                ("true", "must be a string"),
                ("[]", "must be a string"),
                ('""', "must not be empty"),
                ('"   "', "must not be empty"),
                ('"../escape"', "escapes project root"),
            ]
        ):
            root = make_project(
                root=tmp_path / f"path_bad_{key}_{idx}",
                pyproject_toml=f"[tool.pywind]\n{key} = {val}\n",
            )
            with pytest.raises(ConfigError, match=match):
                load_config(root=root)


def test_load_config_sources_valid_and_invalid(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    root = tmp_path / "src_ok"
    abs_glob = (root.resolve() / "templates" / "**" / "*.html").as_posix()
    ok_sources = (
        "templates/**/*.html",
        "*/templates/**/*.html",
        abs_glob,
        "src/**/*.{py,html}",
        "templates/v1..v2/*.html",
        "templates/file[1-9].html",
        "templates/a[b.c]d.html",
        "templates/.../x.html",
        "templates/{.,a}../x.html",
        "templates/{a,b/c}.html",
        "templates/[a/b.html",
        "templates/{unclosed/a.html",
        "templates/[!.][!.]/ok.html",
        "templates/[!.-.][!.-.]/ok.html",
        "templates/[!--0][!--0]/ok.html",
        "templates/[^.][^.]",
        "templates/[!a]/ok.html",
        "app/routes/[id]/page.tsx",
        "templates/[]-.][.]/ok.html",
        "templates/[]-.][]-.]/ok.html",
    )
    make_project(
        root=root,
        pyproject_toml=(
            "[tool.pywind]\nsources = [" + ", ".join(f'"{s}"' for s in ok_sources) + "]\n"
        ),
    )
    assert load_config(root=root).sources == ok_sources

    empty_root = make_project(
        root=tmp_path / "src_empty",
        pyproject_toml="[tool.pywind]\nsources = []\n",
    )
    assert load_config(root=empty_root).sources == ()

    bad_sources = [
        ('sources = "templates/**/*.html"', "list of strings"),
        ("sources = [123]", "must be strings"),
        ('sources = [""]', "must not be empty"),
        ('sources = ["   "]', "must not be empty"),
        ('sources = ["a\\u0000.html"]', "null byte"),
        ('sources = ["../templates/**/*.html"]', r"\.\."),
        ('sources = ["templates/../../etc/*"]', r"\.\."),
        ('sources = ["templates/*/../../etc/*"]', r"\.\."),
        ('sources = ["templates/../src/*.py"]', r"\.\."),
        ('sources = ["..\\\\secret\\\\*.py"]', r"\.\."),
        ('sources = ["\\\\etc\\\\*.html"]', "rooted backslash"),
        ('sources = ["/etc/**/*.conf"]', "escapes project root"),
        ('sources = ["/*.html"]', "escapes project root"),
        ('sources = ["templates/{a,..}/**"]', r"\.\."),
        ('sources = ["{..,templates}/**/*.html"]', r"\.\."),
        ('sources = ["templates/{a,../secret.html}"]', r"\.\."),
        (f'sources = ["{root.resolve().as_posix()}/{{..,outside}}/**/*.html"]', r"\.\."),
        ('sources = ["templates/[.][.]/secret"]', r"\.\."),
        ('sources = ["templates/.[.]/secret"]', r"\.\."),
        ('sources = ["templates/[.]./secret"]', r"\.\."),
        ('sources = ["templates/[.-.][.-.]/secret"]', r"\.\."),
        # In POSIX/fnmatch, leading '-' after '!' is literal, so [!-0] matches '.'.
        ('sources = ["templates/[!-0][!-0]/secret"]', r"\.\."),
        ('sources = ["templates/[!a][!a]/secret.html"]', r"\.\."),
        ('sources = ["templates/.[!a]/secret.html"]', r"\.\."),
        ('sources = ["templates/[!a]./secret.html"]', r"\.\."),
        ('sources = ["templates/[!]][!]]/secret.html"]', r"\.\."),
        ('sources = ["templates/[!a-z][!a-z]/secret.html"]', r"\.\."),
        ('sources = ["templates/[!-][!-]/secret.html"]', r"\.\."),
        ('sources = ["templates/[!#-%][!#-%]/secret.html"]', r"\.\."),
        ('sources = ["templates/[^a][^a]/secret.html"]', r"\.\."),
        ('sources = ["templates/{a,[!b][!b]}/secret.html"]', r"\.\."),
        ('sources = ["templates/{a[}],../b}"]', r"\.\."),
        ('sources = ["templates/{a[b,../c}"]', r"\.\."),
        ('sources = ["templates/.{./x}"]', r"\.\."),
        ('sources = ["templates/[]a.][]a.]/secret"]', r"\.\."),
        ('sources = ["a\\\\b\\\\{a,..}\\\\c"]', r"\.\."),
        ('sources = ["{/etc,templates}/**/*.html"]', "must not be rooted"),
        ('sources = ["templates/{a,{b,..}}/c"]', r"\.\."),
        ('sources = ["templates/.{.,a}/secret"]', r"\.\."),
        ('sources = ["templates/{a,b/..}/secret"]', r"\.\."),
        ('sources = ["templates/{a,b/..}/c/d"]', r"\.\."),
        ('sources = ["templates/{a,b/../c}/d"]', r"\.\."),
        ('sources = ["templates/a{../secret.html}"]', r"\.\."),
        ('sources = ["templates/{a,b/.}."]', r"\.\."),
        ('sources = ["templates/[a/../../../outside]/*.html"]', r"\.\."),
        ('sources = ["templates/[a/../../../outside]/secret.html"]', r"\.\."),
        ('sources = ["templates/[a/../../../outside/secret.html]"]', r"\.\."),
        ('sources = ["templates/[a/../../../outside/a]/*.html"]', r"\.\."),
        ('sources = ["templates/a[b/../../../outside]/secret.html"]', r"\.\."),
        ('sources = ["templates/**/[a/../../../outside]/secret.html"]', r"\.\."),
        ('sources = ["templates/[a\\\\../../../outside]/secret.html"]', r"\.\."),
        ('sources = ["templates/{a,[b}/../../../outside]/secret.html"]', r"\.\."),
        ('sources = ["templates/{a,b[}/../../secret.html]}"]', r"\.\."),
        ('sources = ["templates/{a[b/c,../d}"]', r"\.\."),
        ('sources = ["templates/[!]-.][!]-.]/secret"]', r"\.\."),
        ('sources = ["templates/[!]-.a][!]-.a]/secret"]', r"\.\."),
        ('sources = ["templates/[!]-.][.]/secret"]', r"\.\."),
    ]
    deep_braces = "{" * 35 + "a" + "}" * 35
    bad_sources.append((f'sources = ["templates/{deep_braces}/x"]', "too deep"))
    if os.name != "nt":
        bad_sources.extend(
            [
                ('sources = ["C:\\\\templates\\\\*.html"]', "Windows drive"),
                ('sources = ["C:..\\\\out"]', "Windows drive"),
                ('sources = ["C:../out"]', "Windows drive"),
                ('sources = ["C:.."]', "Windows drive"),
                ('sources = ["{C:..\\\\out,templates}/*.html"]', "Windows drive"),
                ('sources = ["{templates,\\\\\\\\server\\\\share}/*.html"]', "UNC path"),
                ('sources = ["\\\\\\\\server\\\\share\\\\*.html"]', "UNC source"),
            ]
        )
    for idx, (line, match) in enumerate(bad_sources):
        bad_root = make_project(
            root=tmp_path / f"src_bad_{idx}",
            pyproject_toml=f"[tool.pywind]\n{line}\n",
        )
        with pytest.raises(ConfigError, match=match):
            load_config(root=bad_root)

    # Symlinked static prefix escaping root is rejected.
    outside = tmp_path / "ext_dir"
    outside.mkdir()
    sym_root = make_project(
        root=tmp_path / "src_sym",
        pyproject_toml='[tool.pywind]\nsources = ["link_out/**/*.html"]\n',
    )
    (sym_root / "link_out").symlink_to(outside)
    with pytest.raises(ConfigError, match="escapes project root"):
        load_config(root=sym_root)


def test_load_config_rejects_bracket_across_slash_escape_fixture(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    root = tmp_path / "proj"
    esc = tmp_path / "outside]"
    (root / "templates" / "[a").mkdir(parents=True)
    esc.mkdir()
    (esc / "secret.html").write_text("TOP_SECRET", encoding="utf-8")

    make_project(
        root=root,
        pyproject_toml='[tool.pywind]\nsources = ["templates/[a/../../../outside]/*.html"]\n',
    )
    with pytest.raises(ConfigError, match=r"\.\."):
        load_config(root=root)


@pytest.mark.parametrize(
    ("pattern", "expect_error"),
    [
        ("{" * 10_000, None),
        ("[" * 10_000, None),
        ("[" + "a" * 25_000 + "/" + "b" * 25_000, None),
        ("[a/" * 10_000, None),
        ("{{}" * 3_000, None),
        ("[{[" * 3_000, None),
        ("{" * 2_000 + "a" + "}" * 1_000, "too deep"),
    ],
)
def test_load_config_sources_glob_validation_linear_time(
    tmp_path: Path,
    make_project: ProjectFactory,
    pattern: str,
    expect_error: str | None,
) -> None:
    root = make_project(
        root=tmp_path / "glob_perf",
        pyproject_toml=f'[tool.pywind]\nsources = ["{pattern}"]\n',
    )
    start = time.perf_counter()
    if expect_error is not None:
        with pytest.raises(ConfigError, match=expect_error):
            load_config(root=root)
    else:
        assert load_config(root=root).sources == (pattern,)
    assert (time.perf_counter() - start) < 1.0


@pytest.mark.parametrize(
    "pat",
    [
        "[.]",
        "[.-.]",
        "[!-0]",
        "[!--0]",
        "[!a]",
        "[!.]",
        "[!.-.]",
        "[!]]",
        "[]]",
        "[!-]",
        "[!a-z]",
        "[!#-%]",
        "[]a.]",
        "[]-.]",
        "[!]-.]",
        "[!]-.a]",
        "[1-9]",
        "[b.c]",
    ],
)
def test_bracket_matches_dot_fnmatch_parity(pat: str) -> None:
    assert _bracket_matches_dot(pat[1:-1]) is fnmatch.fnmatch(".", pat)


def test_bracket_matches_dot_empty_and_caret_negation() -> None:
    assert _bracket_matches_dot("") is False
    assert _bracket_matches_dot("^a") is True
    assert _bracket_matches_dot("^.") is False
    assert _bracket_matches_dot("^.-.") is False
    assert _bracket_matches_dot("z-a") is False
    assert _bracket_matches_dot("!a-") is True


# ---------------------------------------------------------------------------
# detect_framework
# ---------------------------------------------------------------------------


def test_detect_framework_edge_inputs(tmp_path: Path) -> None:
    assert detect_framework(tmp_path / "missing") == "generic"
    f = tmp_path / "plain.txt"
    f.write_text("hello", encoding="utf-8")
    assert detect_framework(f) == "generic"

    empty = tmp_path / "empty"
    empty.mkdir()
    assert detect_framework(empty) == "generic"

    with pytest.raises(ConfigError, match="null byte"):
        detect_framework(f"{empty}\x00")


@pytest.mark.parametrize(
    ("dep", "expected"),
    [
        ("fastapi>=0.115", "fastapi"),
        ("fastapi[standard]>=0.115", "fastapi"),
        ("Django>=4.2,<6", "django"),
        ("Flask[async]>=3.0; python_version >= '3.11'", "flask"),
        ("python-fasthtml>=0.15", "fasthtml"),
        ("python_fasthtml>=0.15", "fasthtml"),
        ("Python.FastHTML[all]", "fasthtml"),
        ("fastapi-cli>=0.0.5", "generic"),
        ("django-filter>=24", "generic"),
        ("flask-cors>=5.0", "generic"),
        ("flask", "flask"),
        ("flask   ", "flask"),
        ("flask @ file:///tmp/flask.whl", "flask"),
        ("flask # comment", "flask"),
        ("flask >= 3.0", "flask"),
        ("django-", "generic"),
        ("flask.", "generic"),
        ("fastapi_", "generic"),
        ("flask/not-a-package", "generic"),
        ("django:latest", "generic"),
        ("fastapi+extra", "generic"),
        ("flask(foo)", "generic"),
        ("django,something", "generic"),
        ("flask$bad", "generic"),
        ("django\\u0000evil", "generic"),
        ("flask is cool", "generic"),
        ("django#comment", "generic"),
        ("flask#egg=bar", "generic"),
        ("flask\\r\\n==4.2", "generic"),
        ("flask\\n[extra]", "generic"),
        ("flask\\n", "generic"),
        ("flask\\u000b==4.2", "generic"),
        ("flask\\u000c==4.2", "generic"),
        ("flask\\u00a0>=3", "generic"),
    ],
)
def test_detect_framework_pyproject_primary_deps(
    tmp_path: Path,
    make_project: ProjectFactory,
    dep: str,
    expected: str,
) -> None:
    root = make_project(
        root=tmp_path / "proj",
        pyproject_toml=f'[project]\nname = "app"\ndependencies = ["{dep}"]\n',
    )
    assert detect_framework(root) == expected


def test_detect_framework_poetry_optional_groups_and_corrupt_toml(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    poetry = make_project(
        root=tmp_path / "poetry",
        pyproject_toml='[tool.poetry.dependencies]\npython = "^3.11"\nflask = "^3.0"\n',
    )
    assert detect_framework(poetry) == "flask"

    bad_poetry = make_project(
        root=tmp_path / "bad_poetry",
        pyproject_toml='[tool.poetry.dependencies]\n"flask." = "^3.0"\n"django-" = "^5"\n',
    )
    assert detect_framework(bad_poetry) == "generic"

    opt = make_project(
        root=tmp_path / "opt",
        pyproject_toml='[project.optional-dependencies]\nweb = ["django>=4.2"]\n',
    )
    assert detect_framework(opt) == "django"

    groups = make_project(
        root=tmp_path / "groups",
        pyproject_toml=(
            "[dependency-groups]\n"
            'dev = [{include-group = "base"}, "flask>=3.0"]\n'
            'base = ["pytest>=8"]\n'
        ),
    )
    assert detect_framework(groups) == "flask"

    corrupt = make_project(
        root=tmp_path / "corrupt",
        pyproject_toml="[project\n",
        files={"manage.py": ""},
    )
    assert detect_framework(corrupt) == "django"


def test_detect_framework_requirements_and_symlink_safety(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    root = make_project(
        root=tmp_path / "reqs",
        files={
            "requirements.txt": (
                b"\xef\xbb\xbf# main deps\n"
                b"\n"
                b"-r base.txt\n"
                b"--extra-index-url https://example.invalid/simple\n"
                b"Flask[async]>=3.0 # inline comment\n"
            ),
        },
    )
    assert detect_framework(root) == "flask"

    dev_req = make_project(
        root=tmp_path / "req_dev",
        files={"requirements-dev.txt": "fastapi @ https://example.invalid/fastapi.whl\n"},
    )
    assert detect_framework(dev_req) == "fastapi"

    dir_req = make_project(
        root=tmp_path / "req_dir",
        files={"requirements/prod.txt": "Django>=5.2; python_version >= '3.11'\n"},
    )
    assert detect_framework(dir_req) == "django"

    bad_req = make_project(
        root=tmp_path / "req_bad",
        files={"requirements.txt": b"django\x00evil\nflask is cool\n"},
    )
    assert detect_framework(bad_req) == "generic"

    outside = tmp_path / "outside_req"
    outside.mkdir()
    (outside / "requirements.txt").write_text("django>=5.2\n", encoding="utf-8")
    sym_root = tmp_path / "req_sym"
    sym_root.mkdir()
    (sym_root / "requirements.txt").symlink_to(outside / "requirements.txt")
    assert detect_framework(sym_root) == "generic"

    sym_dir_root = tmp_path / "req_dir_sym"
    sym_dir_root.mkdir()
    (sym_dir_root / "requirements").symlink_to(outside)
    assert detect_framework(sym_dir_root) == "generic"


def test_detect_framework_ast_imports_and_bounds(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    for fw_name, code in [
        ("fastapi", "def make():\n    import fastapi\n    return fastapi\n"),
        ("fasthtml", "from fasthtml.common import fast_app\n"),
        ("flask", "from flask import Flask\n"),
        ("django", "import django\n"),
    ]:
        root = make_project(
            root=tmp_path / f"ast_{fw_name}",
            files={"app.py": code},
        )
        assert detect_framework(root) == fw_name

    bom_root = make_project(
        root=tmp_path / "ast_bom",
        files={"app.py": b"\xef\xbb\xbfimport fastapi\n"},
    )
    assert detect_framework(bom_root) == "fastapi"

    # Comments, docstrings, strings, relative imports, bad syntax/utf-8, skipped dirs.
    ignored = make_project(
        root=tmp_path / "ast_ignored",
        files={
            "notes.py": (
                '"""import django"""\n'
                "# import fastapi\n"
                'MSG = "from flask import Flask"\n'
                "from .fastapi import helper\n"
            ),
            "broken.py": "def (:\n",
            "bad_utf8.py": b"\xff\xfeimport flask\n",
            ".venv/site.py": "import fastapi\n",
            "tests/test_app.py": "import flask\n",
            "build/gen.py": "import django\n",
            "pkg.egg-info/entry.py": "import fastapi\n",
        },
    )
    assert detect_framework(ignored) == "generic"

    # Depth bound: deeper than _AST_MAX_DEPTH is ignored.
    too_deep_rel = "/".join(f"d{i}" for i in range(_AST_MAX_DEPTH + 1)) + "/app.py"
    deep_root = make_project(
        root=tmp_path / "ast_deep",
        files={too_deep_rel: "import fastapi\n"},
    )
    assert detect_framework(deep_root) == "generic"

    # Size bound: larger than _AST_MAX_BYTES is skipped.
    huge_src = ("# " + "x" * _AST_MAX_BYTES) + "\nimport flask\n"
    huge_root = make_project(
        root=tmp_path / "ast_huge",
        files={"huge.py": huge_src},
    )
    assert detect_framework(huge_root) == "generic"

    # File count bound: file #(_AST_MAX_FILES + 1) is not scanned.
    many_files = {f"f{i:03d}.py": "x = 1\n" for i in range(_AST_MAX_FILES)}
    many_files[f"f{_AST_MAX_FILES:03d}.py"] = "import django\n"
    many_root = make_project(root=tmp_path / "ast_many", files=many_files)
    assert detect_framework(many_root) == "generic"


def test_detect_framework_precedence_and_tie_breaks(
    tmp_path: Path,
    make_project: ProjectFactory,
) -> None:
    # Tier 1 (pyproject primary) beats Tier 2, Tier 3, Tier 4, and Tier 5.
    t1 = make_project(
        root=tmp_path / "t1",
        pyproject_toml=(
            '[project]\ndependencies = ["fastapi"]\n'
            '[project.optional-dependencies]\ndev = ["django"]\n'
        ),
        files={"requirements.txt": "flask\n", "manage.py": "", "app.py": "import fasthtml\n"},
    )
    assert detect_framework(t1) == "fastapi"

    # Tier 2 (requirements) beats Tier 3 (manage.py) and Tier 4 (AST).
    t2 = make_project(
        root=tmp_path / "t2",
        files={"requirements.txt": "flask\n", "manage.py": "", "app.py": "import fastapi\n"},
    )
    assert detect_framework(t2) == "flask"

    # Tier 3 (manage.py) beats Tier 4 (AST).
    t3 = make_project(
        root=tmp_path / "t3",
        files={"manage.py": "", "app.py": "import flask\n"},
    )
    assert detect_framework(t3) == "django"

    # Tier 4 (AST) beats Tier 5 (optional/dependency-groups).
    t4 = make_project(
        root=tmp_path / "t4",
        pyproject_toml='[dependency-groups]\ndev = ["django"]\n',
        files={"app.py": "import flask\n"},
    )
    assert detect_framework(t4) == "flask"

    # Within-tier priority: fasthtml > django > fastapi > flask.
    tie = make_project(
        root=tmp_path / "tie",
        pyproject_toml=(
            '[project]\ndependencies = ["flask", "fastapi", "django", "python-fasthtml"]\n'
        ),
    )
    assert detect_framework(tie) == "fasthtml"


def test_resolve_path_strict_loops_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import errno

    from pywind.config import _resolve_path_strict_loops

    base = tmp_path / "sym_helper"
    base.mkdir()
    real_file = base / "real.txt"
    real_file.write_text("ok", encoding="utf-8")

    # Fast path for existing file and fallbacks for missing, dangling, ENOTDIR, ENAMETOOLONG.
    assert _resolve_path_strict_loops(real_file) == real_file.resolve()
    missing = base / "missing" / "file.css"
    assert _resolve_path_strict_loops(missing) == missing.resolve(strict=False)

    dangling = base / "dangling.css"
    dangling.symlink_to(base / "missing.css")
    assert _resolve_path_strict_loops(dangling) == (base / "missing.css").resolve(strict=False)

    not_a_dir = real_file / "child.css"
    assert _resolve_path_strict_loops(not_a_dir) == not_a_dir.resolve(strict=False)

    too_long = base / ("a" * 300)
    assert _resolve_path_strict_loops(too_long) == too_long.resolve(strict=False)

    if os.name != "nt" and os.geteuid() != 0:
        no_perm = base / "noperm"
        no_perm.mkdir()
        os.chmod(no_perm, 0o000)
        try:
            unreadable = no_perm / "inside.txt"
            assert _resolve_path_strict_loops(unreadable) == unreadable.resolve(strict=False)
        finally:
            os.chmod(no_perm, 0o700)

    # Real symlink loops across direct, nested missing, dangling, '..', and missing/../loop.
    loop_a = base / "loop_a"
    loop_b = base / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    self_loop = base / "self_loop"
    self_loop.symlink_to(self_loop)
    dangling_loop = base / "dangling_loop"
    dangling_loop.symlink_to(loop_a)
    for bad in (
        loop_a,
        self_loop,
        loop_a / "sub" / "missing.css",
        dangling_loop,
        base / "missing_dir" / ".." / "loop_a",
    ):
        with pytest.raises((OSError, RuntimeError)) as exc_info:
            _resolve_path_strict_loops(bad)
        if isinstance(exc_info.value, OSError):
            assert exc_info.value.errno == errno.ELOOP

    # Explicitly exercise Python 3.13 ELOOP branches on both strict=True and trailing os.stat.
    orig_resolve = Path.resolve
    orig_stat = os.stat
    fake_loop = base / "fake_eloop"
    fake_dotdot = base / "fake_dotdot"

    def _fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == fake_loop and strict:
            raise OSError(errno.ELOOP, "Too many levels of symbolic links")
        if self == fake_dotdot:
            if strict:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory")
            return fake_dotdot
        return orig_resolve(self, strict=strict)

    def _fake_stat(target: object, *args: object, **kwargs: object) -> os.stat_result:
        if target == fake_dotdot:
            raise OSError(errno.ELOOP, "Too many levels of symbolic links")
        return orig_stat(target, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    monkeypatch.setattr(os, "stat", _fake_stat)
    for fake in (fake_loop, fake_dotdot):
        with pytest.raises(OSError, match="Too many levels of symbolic links") as eloop_exc:
            _resolve_path_strict_loops(fake)
        assert eloop_exc.value.errno == errno.ELOOP
