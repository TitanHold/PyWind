"""Shared pytest fixtures for PyWind test suites."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

import pytest


class ProjectFactory(Protocol):
    """Callable fixture protocol for creating temporary project trees."""

    def __call__(
        self,
        *,
        pyproject_toml: str | None = None,
        files: Mapping[str, str | bytes] | None = None,
        root: Path | None = None,
    ) -> Path: ...


@pytest.fixture
def make_project(tmp_path: Path) -> ProjectFactory:
    """Create a temporary project directory with optional ``pyproject.toml`` and files."""

    def _create(
        *,
        pyproject_toml: str | None = None,
        files: Mapping[str, str | bytes] | None = None,
        root: Path | None = None,
    ) -> Path:
        project_root = tmp_path if root is None else root
        project_root.mkdir(parents=True, exist_ok=True)
        if pyproject_toml is not None:
            (project_root / "pyproject.toml").write_text(pyproject_toml, encoding="utf-8")
        if files is not None:
            for rel_path, content in files.items():
                dest = project_root / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(content, bytes):
                    dest.write_bytes(content)
                else:
                    dest.write_text(content, encoding="utf-8")
        return project_root

    return _create
