"""Pytest configuration, marker registration, and shared fixtures for E2E tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

E2E_DIR = Path(__file__).resolve().parent
if str(E2E_DIR) not in sys.path:
    sys.path.insert(0, str(E2E_DIR))

from helpers import (  # noqa: E402
    FIXTURES_DIR,
    REPO_ROOT,
    build_wheel_and_sdist,
    copy_fixture,
)


def pytest_configure(config: pytest.Config) -> None:
    """Register custom E2E markers so ``--strict-markers`` passes without editing pyproject."""
    markers = (
        "e2e: opaque-box end-to-end test",
        "tier1: Tier 1 happy-path feature test",
        "tier2: Tier 2 boundary, negative, and corner-case test",
        "tier3: Tier 3 cross-feature pairwise combination test",
        "tier4: Tier 4 real-world application and lifecycle scenario",
        "packaging: wheel/sdist build and clean-venv packaging test",
        "framework: web framework integration test",
        "slow: slower subprocess or benchmark scenario",
        "perf: incremental rebuild latency measurement",
    )
    for marker in markers:
        config.addinivalue_line("markers", marker)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Automatically tag every test under ``tests/e2e/`` with the ``e2e`` marker."""
    for item in items:
        if E2E_DIR in Path(str(item.path)).resolve().parents:
            item.add_marker(pytest.mark.e2e)


@pytest.fixture(scope="session")
def built_artifacts(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Build wheel and sdist once per test session inside a temporary directory."""
    dist_dir = tmp_path_factory.mktemp("pywind_dist")
    return build_wheel_and_sdist(dist_dir)


@pytest.fixture
def repo_root() -> Path:
    """Return the PyWind repository root path."""
    return REPO_ROOT


@pytest.fixture
def fixtures_dir() -> Path:
    """Return the E2E fixtures directory path."""
    return FIXTURES_DIR


@pytest.fixture
def copy_fixture_to_tmp(tmp_path: Path):
    """Return a callable that copies a named fixture into ``tmp_path``."""

    def _copy(name: str, dest: Path | None = None) -> Path:
        return copy_fixture(name, tmp_path if dest is None else dest)

    return _copy


@pytest.fixture
def clean_env() -> dict[str, str]:
    """Return a copy of the process environment without ``ENV`` or Django overrides."""
    env = os.environ.copy()
    for key in ("ENV", "DJANGO_SETTINGS_MODULE", "PYWIND_TEST_MODE"):
        env.pop(key, None)
    return env
