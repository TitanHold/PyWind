"""Opaque-box E2E tests for packaging, metadata, extras, and repo polish (Features #1-#3, #5)."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import re
import shutil
import subprocess
import sys
import tarfile
import textwrap
import tomllib
import zipfile
from pathlib import Path

import pytest
from helpers import REPO_ROOT, parse_extra_from_req, parse_wheel_metadata, run_python_subprocess

_ACTION_SHA_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")
_EXPECTED_CHECKOUT_SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
_PKG_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")


def _req_package_name(req: str) -> str:
    match = _PKG_NAME_RE.match(req)
    assert match is not None, f"Could not parse package name from requirement: {req!r}"
    return match.group(1).lower().replace("_", "-")


def _discover_python_interpreters() -> list[Path]:
    """Discover available Python 3.11-3.13 interpreters portably (always includes active)."""
    candidates: list[Path] = []
    seen: set[Path] = set()

    def _add(path: Path) -> None:
        if path.is_file():
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                candidates.append(path)

    _add(Path(sys.executable))
    uv_bin = shutil.which("uv")
    for minor in (11, 12, 13):
        if sys.version_info[:2] == (3, minor):
            continue
        found = shutil.which(f"python3.{minor}")
        if found:
            _add(Path(found))
            continue
        if uv_bin:
            try:
                proc = subprocess.run(
                    [uv_bin, "python", "find", "--offline", f"3.{minor}"],
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                continue
            out = proc.stdout.strip()
            if proc.returncode == 0 and out:
                _add(Path(out))
    return candidates


def _extract_workflow_uses(text: str) -> list[str]:
    """Extract all step ``uses:`` targets from a GitHub Actions YAML file using stdlib."""
    uses: list[str] = []
    for raw_line in text.splitlines():
        match = re.match(r"^\s*(?:-\s+)?uses:\s*([^\s#]+)", raw_line)
        if match:
            uses.append(match.group(1).strip("'\""))
    return uses


def _parse_workflow_jobs_and_checkout(text: str) -> tuple[dict[str, bool], list[bool]]:
    """Inspect top-level jobs for ``timeout-minutes`` and checkout ``persist-credentials``."""
    lines = text.splitlines()
    job_has_timeout: dict[str, bool] = {}
    checkout_persists_false: list[bool] = []
    in_jobs = False
    current_job: str | None = None
    in_checkout_step = False
    checkout_indent = 0
    checkout_seen_false = False

    def _flush_checkout() -> None:
        nonlocal in_checkout_step, checkout_seen_false
        if in_checkout_step:
            checkout_persists_false.append(checkout_seen_false)
            in_checkout_step = False
            checkout_seen_false = False

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        if indent == 0:
            _flush_checkout()
            in_jobs = stripped == "jobs:"
            current_job = None
            continue
        if not in_jobs:
            continue
        if indent == 2 and stripped.endswith(":"):
            _flush_checkout()
            current_job = stripped[:-1].strip()
            job_has_timeout[current_job] = False
            continue
        if current_job is not None and indent == 4 and stripped.startswith("timeout-minutes:"):
            job_has_timeout[current_job] = True
            continue
        if in_checkout_step and indent <= checkout_indent and stripped.startswith("- "):
            _flush_checkout()
        uses_match = re.match(r"^(?:-\s+)?uses:\s*([^\s#]+)", stripped)
        if uses_match:
            _flush_checkout()
            target = uses_match.group(1).strip("'\"")
            if target.startswith("actions/checkout@"):
                in_checkout_step = True
                checkout_indent = indent
                checkout_seen_false = False
            continue
        if in_checkout_step and re.match(r"^persist-credentials:\s*false\b", stripped):
            checkout_seen_false = True
    _flush_checkout()
    return job_has_timeout, checkout_persists_false


# ---------------------------------------------------------------------------
# Feature #1: Pure-Python universal wheel & zero deps
# ---------------------------------------------------------------------------


@pytest.mark.packaging
@pytest.mark.tier1
def test_wheel_build_produces_universal_py3_none_any(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, sdist_path = built_artifacts
    assert wheel_path.name.endswith("-py3-none-any.whl")
    assert wheel_path.name.startswith("pywind_css-0.1.0-")
    assert sdist_path.name.endswith(".tar.gz")
    assert sdist_path.name.startswith("pywind_css-0.1.0")


@pytest.mark.packaging
@pytest.mark.tier1
def test_wheel_metadata_zero_unconditional_requires_dist(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    reqs = meta.get_all("Requires-Dist") or []
    unconditional = [req for req in reqs if parse_extra_from_req(req) is None]
    assert unconditional == []


@pytest.mark.packaging
@pytest.mark.tier1
def test_wheel_contains_py_typed_and_mit_license(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = set(zf.namelist())
        assert "pywind/py.typed" in names
        license_entries = [n for n in names if n.endswith(".dist-info/licenses/LICENSE")]
        assert len(license_entries) == 1
        license_text = zf.read(license_entries[0]).decode("utf-8")
    assert "MIT License" in license_text
    assert "Copyright (c) 2026 TitanHold" in license_text


@pytest.mark.packaging
@pytest.mark.slow
@pytest.mark.tier1
def test_wheel_clean_venv_no_deps_import_smoke(
    built_artifacts: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    wheel_path, _ = built_artifacts
    venv_dir = tmp_path / "clean_venv"
    subprocess.run(
        [shutil.which("python3") or "python3", "-m", "venv", str(venv_dir)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    venv_py = venv_dir / "bin" / "python"
    venv_pip = venv_dir / "bin" / "pip"
    subprocess.run(
        [str(venv_pip), "install", "--no-deps", "--quiet", str(wheel_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60.0,
    )
    code = textwrap.dedent(
        """\
        import importlib.metadata, pathlib, re, sys, pywind
        assert pywind.__version__ == "0.1.0"
        assert pathlib.Path(sys.prefix).resolve() in pathlib.Path(pywind.__file__).resolve().parents
        reqs = importlib.metadata.requires("pywind-css") or []
        extra_re = re.compile(r"(?:^|;\\s*|\\band\\s+)extra\\s*==\\s*['\\"][^'\\"]+['\\"]")
        assert all(extra_re.search(r) for r in reqs), reqs
        print("OK")
        """
    )
    proc = run_python_subprocess(code, cwd=tmp_path, executable=venv_py, extra_args=("-I",))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "OK"


@pytest.mark.packaging
@pytest.mark.slow
@pytest.mark.tier1
def test_wheel_cross_python_matrix_smoke(
    built_artifacts: tuple[Path, Path],
    tmp_path: Path,
    record_property,
) -> None:
    wheel_path, _ = built_artifacts
    interpreters = _discover_python_interpreters()
    assert interpreters, "Expected at least the active Python interpreter"
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import pywind; "
        "assert pywind.__version__ == '0.1.0'; "
        "print(f'{sys.version_info[0]}.{sys.version_info[1]}')"
    )
    tested_versions: list[str] = []
    for py_exe in interpreters:
        proc = subprocess.run(
            [str(py_exe), "-I", "-c", code, str(wheel_path)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        assert proc.returncode == 0, f"{py_exe}: {proc.stderr}"
        tested_versions.append(proc.stdout.strip())
    record_property("tested_python_versions", ",".join(tested_versions))
    assert tested_versions


@pytest.mark.packaging
@pytest.mark.tier2
def test_wheel_no_native_extensions_or_binaries(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    forbidden = (".so", ".pyd", ".dylib", ".dll", ".exe", ".js", ".mjs", ".wasm")
    with zipfile.ZipFile(wheel_path, "r") as zf:
        bad = [n for n in zf.namelist() if n.lower().endswith(forbidden)]
    assert bad == []


@pytest.mark.packaging
@pytest.mark.tier2
def test_sdist_excludes_caches_and_agent_metadata(
    built_artifacts: tuple[Path, Path],
) -> None:
    _, sdist_path = built_artifacts
    forbidden_parts = (
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".coverage",
        ".agents",
        ".git",
        ".venv",
    )
    with tarfile.open(sdist_path, "r:gz") as tf:
        names = tf.getnames()
    leaked = [n for n in names if any(part in Path(n).parts for part in forbidden_parts)]
    assert leaked == []


@pytest.mark.packaging
@pytest.mark.tier2
def test_sdist_contains_required_source_and_docs(
    built_artifacts: tuple[Path, Path],
) -> None:
    _, sdist_path = built_artifacts
    required = (
        "pyproject.toml",
        "LICENSE",
        "README.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        ".gitattributes",
        ".mailmap",
        "src/pywind/py.typed",
    )
    with tarfile.open(sdist_path, "r:gz") as tf:
        stripped = {
            "/".join(Path(name).parts[1:]) for name in tf.getnames() if len(Path(name).parts) > 1
        }
    for rel in required:
        assert rel in stripped, f"Missing {rel} in sdist"


@pytest.mark.tier2
def test_core_import_and_compile_make_zero_network_calls(tmp_path: Path) -> None:
    code = textwrap.dedent(
        """\
        import socket

        def _deny(*a, **kw):
            raise RuntimeError("network forbidden")

        socket.socket.connect = _deny
        socket.create_connection = _deny
        import pywind
        res = pywind.compile(classes="flex p-4 bg-teal-700")
        assert ".flex" in str(res)
        print("OFFLINE_OK")
        """
    )
    proc = run_python_subprocess(code, cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "OFFLINE_OK" in proc.stdout


@pytest.mark.packaging
@pytest.mark.tier2
def test_wheel_size_is_lightweight_pure_python(
    built_artifacts: tuple[Path, Path],
    record_property,
) -> None:
    wheel_path, _ = built_artifacts
    size_bytes = wheel_path.stat().st_size
    record_property("wheel_size_kb", round(size_bytes / 1024.0, 2))
    assert 0 < size_bytes < 2 * 1024 * 1024


# ---------------------------------------------------------------------------
# Feature #2: PyPI name & honest metadata
# ---------------------------------------------------------------------------


@pytest.mark.packaging
@pytest.mark.tier1
def test_metadata_distribution_name_is_pywind_css(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    assert meta["Name"] == "pywind-css"
    assert importlib.metadata.version("pywind-css") == "0.1.0"


@pytest.mark.packaging
@pytest.mark.tier1
def test_metadata_alpha_classifier_and_python_range(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    assert meta["Requires-Python"] == ">=3.11"
    classifiers = set(meta.get_all("Classifier") or [])
    assert "Development Status :: 3 - Alpha" in classifiers
    assert "Typing :: Typed" in classifiers
    assert "Programming Language :: Python :: 3.11" in classifiers
    assert "Programming Language :: Python :: 3.12" in classifiers
    assert "Programming Language :: Python :: 3.13" in classifiers


@pytest.mark.packaging
@pytest.mark.tier1
def test_metadata_project_urls_point_to_titanhold_pywind(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    urls = meta.get_all("Project-URL") or []
    assert any("https://github.com/TitanHold/PyWind" in u for u in urls)


@pytest.mark.tier1
def test_readme_discloses_pypi_collision() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "pywind-css" in readme
    assert "pip install pywind" in readme or "pywind` on PyPI" in readme
    assert "1.2.0" in readme or "2017" in readme


@pytest.mark.tier1
def test_readme_discloses_pywind_site_js_playground() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    lower = readme.lower()
    assert "TitanHold/pywind-site" in readme
    assert "simulates" in lower
    assert "javascript" in lower


@pytest.mark.packaging
@pytest.mark.tier2
def test_version_matches_across_pyproject_package_and_changelog(
    built_artifacts: tuple[Path, Path],
) -> None:
    import pywind

    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    expected = pyproject["project"]["version"]
    assert expected == pywind.__version__
    assert expected == meta["Version"]
    assert f"[{expected}]" in changelog or f"## {expected}" in changelog


@pytest.mark.tier2
def test_import_package_remains_pywind_not_pywind_css() -> None:
    assert importlib.util.find_spec("pywind") is not None
    assert importlib.util.find_spec("pywind_css") is None


@pytest.mark.packaging
@pytest.mark.tier2
def test_wheel_license_expression_and_file_pep639(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    assert meta["License-Expression"] == "MIT"
    license_files = meta.get_all("License-File") or []
    assert "LICENSE" in license_files


@pytest.mark.tier2
def test_pyproject_author_and_keywords_valid() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    authors = pyproject["project"]["authors"]
    keywords = set(pyproject["project"]["keywords"])
    assert any(a.get("name") == "TitanHold" for a in authors)
    assert "tailwind" in keywords
    assert "css" in keywords


@pytest.mark.packaging
@pytest.mark.tier2
def test_entry_points_registered_in_wheel_metadata(
    built_artifacts: tuple[Path, Path],
) -> None:
    wheel_path, _ = built_artifacts
    with zipfile.ZipFile(wheel_path, "r") as zf:
        ep_names = [n for n in zf.namelist() if n.endswith(".dist-info/entry_points.txt")]
        assert len(ep_names) == 1, "Expected entry_points.txt for pywind CLI and Flask command"
        ep_text = zf.read(ep_names[0]).decode("utf-8")
    assert "[console_scripts]" in ep_text
    assert "pywind = pywind.cli:main" in ep_text
    assert "[flask.commands]" in ep_text
    assert "pywind = pywind.flask:pywind_cli" in ep_text


# ---------------------------------------------------------------------------
# Feature #3: Optional dependency extras
# ---------------------------------------------------------------------------


@pytest.mark.packaging
@pytest.mark.tier1
def test_provides_extra_exact_set(built_artifacts: tuple[Path, Path]) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    extras = set(meta.get_all("Provides-Extra") or [])
    assert extras == {"all", "asgi", "dev", "django", "fasthtml", "flask", "watch"}


@pytest.mark.packaging
@pytest.mark.tier1
def test_extra_watch_spec(built_artifacts: tuple[Path, Path]) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    watch_reqs = [
        r for r in (meta.get_all("Requires-Dist") or []) if parse_extra_from_req(r) == "watch"
    ]
    assert any("watchfiles>=1.0" in r for r in watch_reqs)


@pytest.mark.packaging
@pytest.mark.tier1
def test_extra_django_floor_supports_python_311(built_artifacts: tuple[Path, Path]) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    dj_reqs = [
        r for r in (meta.get_all("Requires-Dist") or []) if parse_extra_from_req(r) == "django"
    ]
    assert any("django>=4.2" in r.lower() for r in dj_reqs)
    assert all("django>=6" not in r.lower() for r in dj_reqs)


@pytest.mark.packaging
@pytest.mark.tier1
@pytest.mark.parametrize(
    ("extra_name", "expected_prefix"),
    [
        ("asgi", "starlette>=0.40"),
        ("flask", "flask>=3.0"),
        ("fasthtml", "python-fasthtml>=0.15"),
    ],
)
def test_extra_web_frameworks_present(
    built_artifacts: tuple[Path, Path],
    extra_name: str,
    expected_prefix: str,
) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    reqs = [
        r for r in (meta.get_all("Requires-Dist") or []) if parse_extra_from_req(r) == extra_name
    ]
    assert any(expected_prefix in r.lower() for r in reqs)


@pytest.mark.packaging
@pytest.mark.tier1
def test_extra_all_references_all_runtime_extras(built_artifacts: tuple[Path, Path]) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    all_reqs = [
        r for r in (meta.get_all("Requires-Dist") or []) if parse_extra_from_req(r) == "all"
    ]
    pkg_names = {_req_package_name(r) for r in all_reqs}
    expected_runtime_pkgs = {"watchfiles", "starlette", "django", "flask", "python-fasthtml"}
    assert expected_runtime_pkgs.issubset(pkg_names), sorted(pkg_names)
    assert pkg_names.isdisjoint({"pytest", "ruff", "mypy"})


@pytest.mark.packaging
@pytest.mark.tier2
def test_dev_extra_excluded_from_all(built_artifacts: tuple[Path, Path]) -> None:
    wheel_path, _ = built_artifacts
    meta = parse_wheel_metadata(wheel_path)
    reqs = meta.get_all("Requires-Dist") or []
    for dev_pkg in ("pytest", "ruff", "mypy"):
        matching = [r for r in reqs if _req_package_name(r) == dev_pkg]
        assert matching, f"Missing {dev_pkg} in dev extra"
        assert all(parse_extra_from_req(r) == "dev" for r in matching)


@pytest.mark.tier2
def test_optional_imports_absent_in_core_import(tmp_path: Path) -> None:
    code = (
        "import sys, pywind; "
        "loaded = set(sys.modules); "
        "bad = [m for m in ('django', 'flask', 'fasthtml', 'watchfiles', 'starlette') "
        "if m in loaded]; "
        "assert not bad, bad; "
        "print('CLEAN')"
    )
    proc = run_python_subprocess(code, cwd=tmp_path, extra_args=("-I",))
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "CLEAN"


@pytest.mark.tier2
def test_single_and_double_quoted_extra_markers_parsed() -> None:
    assert parse_extra_from_req("django>=4.2; extra == 'django'") == "django"
    assert parse_extra_from_req('starlette>=0.40; extra == "asgi"') == "asgi"
    assert parse_extra_from_req("tomli>=2.0; python_version < '3.11' and extra == 'toml'") == "toml"
    assert parse_extra_from_req("watchfiles>=1.0") is None


@pytest.mark.tier2
def test_pyproject_extras_have_no_python_311_incompatible_floor() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = pyproject["project"]["optional-dependencies"]
    assert pyproject["project"]["requires-python"] == ">=3.11"
    for name, entries in extras.items():
        for entry in entries:
            assert "python_version<'3.11'" not in entry.replace(" ", ""), f"Bad marker in {name}"


@pytest.mark.tier2
def test_no_duplicate_extra_entries() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = pyproject["project"]["optional-dependencies"]
    for name, entries in extras.items():
        normalized = [e.strip().lower() for e in entries]
        assert len(normalized) == len(set(normalized)), f"Duplicate entries in extra {name}"


# ---------------------------------------------------------------------------
# Feature #5: Public repo polish & SHA-256 CI
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.parametrize(
    "rel_path",
    [
        "LICENSE",
        "README.md",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "CHANGELOG.md",
        ".gitignore",
        ".gitattributes",
        ".mailmap",
    ],
)
def test_required_community_health_files_exist_and_nonempty(rel_path: str) -> None:
    path = REPO_ROOT / rel_path
    assert path.is_file()
    assert path.stat().st_size > 0


@pytest.mark.tier1
def test_ci_workflow_pins_all_actions_by_40_char_sha() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    uses_entries = _extract_workflow_uses(wf_path.read_text(encoding="utf-8"))
    assert uses_entries
    for entry in uses_entries:
        assert _ACTION_SHA_RE.match(entry), f"Unpinned action: {entry}"
    checkout_entries = [u for u in uses_entries if u.startswith("actions/checkout@")]
    assert checkout_entries
    assert all(u.endswith(f"@{_EXPECTED_CHECKOUT_SHA}") for u in checkout_entries)


@pytest.mark.tier1
def test_codeql_workflow_pins_actions_and_guards_private() -> None:
    wf_path = REPO_ROOT / ".github" / "workflows" / "codeql.yml"
    raw = wf_path.read_text(encoding="utf-8")
    assert "github.event.repository.private == false" in raw
    assert "build-mode: none" in raw
    assert "python" in raw
    assert "actions" in raw
    uses_entries = _extract_workflow_uses(raw)
    assert uses_entries
    for entry in uses_entries:
        assert _ACTION_SHA_RE.match(entry), f"Unpinned CodeQL action: {entry}"


@pytest.mark.tier1
def test_security_md_documents_local_guarantee_and_reporting() -> None:
    text = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "security@titanhold.ca" in text
    assert "Private Vulnerability Reporting" in text
    assert "72 hours" in text
    assert "network" in text.lower()


@pytest.mark.tier1
def test_contributing_md_documents_sha256_and_checks() -> None:
    text = (REPO_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "2.41" in text
    assert "SHA-256" in text
    for tool in ("ruff", "mypy", "pytest"):
        assert tool in text


@pytest.mark.tier2
def test_gitattributes_enforces_lf_line_endings() -> None:
    text = (REPO_ROOT / ".gitattributes").read_text(encoding="utf-8")
    for pattern in ("*.py", "*.css", "*.html", "*.toml", "*.yml", "*.md"):
        assert pattern in text
    assert "eol=lf" in text
    assert "binary" in text


@pytest.mark.tier2
def test_gitignore_covers_pywind_cache_and_build_outputs() -> None:
    text = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    for pattern in (".pywind_cache", ".venv", "dist", "build", ".coverage", "node_modules"):
        assert pattern in text


@pytest.mark.tier2
def test_no_agent_metadata_inside_repo_root() -> None:
    for forbidden in (".agents", "TEST_READY.md", "TEST_INFRA.md", "PROJECT.md"):
        assert not (REPO_ROOT / forbidden).exists()


@pytest.mark.tier2
def test_workflows_have_least_privilege_and_concurrency() -> None:
    raw = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    perm_match = re.search(r"(?m)^permissions:\n((?:  .+\n)+)", raw)
    assert perm_match is not None
    perm_lines = [ln.strip() for ln in perm_match.group(1).splitlines() if ln.strip()]
    assert perm_lines == ["contents: read"]
    conc_match = re.search(r"(?m)^concurrency:\n((?:  .+\n)+)", raw)
    assert conc_match is not None
    assert "cancel-in-progress: true" in conc_match.group(1)
    job_has_timeout, checkout_persists_false = _parse_workflow_jobs_and_checkout(raw)
    assert job_has_timeout, "No jobs found in ci.yml"
    for job_name, has_timeout in job_has_timeout.items():
        assert has_timeout is True, f"Job {job_name} missing timeout-minutes"
    assert checkout_persists_false, "Expected at least one actions/checkout step"
    assert all(checkout_persists_false), (
        "Every actions/checkout must set persist-credentials: false"
    )


@pytest.mark.tier2
def test_repo_uses_sha256_git_object_format() -> None:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-object-format"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=10.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "sha256"
