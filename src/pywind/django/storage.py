"""Django staticfiles finder and private staging storage for PyWind."""

from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pywind.config import resolve_safe_path
from pywind.django.compiler import (
    DjangoPyWindSettings,
    _external_map_relative_path,
    compile_django_css,
    get_pywind_settings,
)
from pywind.errors import ConfigError, IntegrationError

if TYPE_CHECKING:

    class _FileSystemStorageBase:
        location: str

        def __init__(
            self,
            location: str | None = None,
            base_url: str | None = None,
            **kwargs: Any,
        ) -> None: ...

        def path(self, name: str) -> str: ...

    class _BaseFinderBase:
        def __init__(self, *args: Any, **kwargs: Any) -> None: ...

    class SuspiciousFileOperation(Exception): ...

    def matches_patterns(path: str, patterns: Iterable[str]) -> bool: ...
else:
    try:
        from django.contrib.staticfiles.finders import BaseFinder as _BaseFinderBase
        from django.contrib.staticfiles.utils import matches_patterns
        from django.core.exceptions import SuspiciousFileOperation
        from django.core.files.storage import FileSystemStorage as _FileSystemStorageBase
    except ImportError as exc:
        raise IntegrationError(
            "Django is required for pywind.django.storage. Install 'pywind-css[django]'."
        ) from exc

_STAGING_LOCK = threading.Lock()
_STAGING_DIR: Path | None = None


def _get_staging_dir() -> Path:
    global _STAGING_DIR
    with _STAGING_LOCK:
        if _STAGING_DIR is None or not _STAGING_DIR.is_dir():
            staging = Path(tempfile.mkdtemp(prefix="pywind-django-"))
            os.chmod(staging, 0o700)
            atexit.register(shutil.rmtree, staging, True)
            _STAGING_DIR = staging
        return _STAGING_DIR


class PyWindStaticStorage(_FileSystemStorageBase):
    """``FileSystemStorage`` rooted at a private per-process staging directory."""

    def __init__(
        self,
        location: str | os.PathLike[str] | None = None,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> None:
        resolved_location = _get_staging_dir() if location is None else Path(location)
        super().__init__(location=str(resolved_location), base_url=base_url, **kwargs)

    def path(self, name: str) -> str:
        """Return a path strictly confined inside this storage's staging directory."""
        if not isinstance(name, str) or "\x00" in name:
            raise SuspiciousFileOperation(f"Unsafe static file name: {name!r}")
        base_path = Path(self.location).resolve(strict=False)
        try:
            safe = resolve_safe_path(base_path, name)
        except ConfigError as exc:
            raise SuspiciousFileOperation(str(exc)) from exc
        super_path = str(super().path(name))
        if Path(super_path).resolve(strict=False) != safe:
            raise SuspiciousFileOperation(f"Static file path escaped storage root: {name!r}")
        return super_path


class PyWindFinder(_BaseFinderBase):
    """Django staticfiles finder compiling PyWind CSS on demand before ``collectstatic``."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._storage = PyWindStaticStorage()

    def _compile_entries(self, cfg: DjangoPyWindSettings) -> tuple[Path, tuple[str, ...]]:
        staging = Path(self._storage.location)
        result = compile_django_css(output_dir=staging)
        rel_paths: list[str] = [cfg.output]
        map_rel = _external_map_relative_path(cfg)
        if map_rel is not None and result.source_map is not None:
            rel_paths.append(map_rel)
        return staging, tuple(rel_paths)

    def find(self, path: str, find_all: bool = False, **kwargs: Any) -> str | list[str]:
        """Locate the compiled PyWind CSS (or external map) path on demand."""
        if kwargs.get("all"):
            find_all = True
        if not isinstance(path, str) or not path or "\x00" in path:
            return []

        cfg = get_pywind_settings()
        map_rel = _external_map_relative_path(cfg)
        expected = {cfg.output}
        if map_rel is not None:
            expected.add(map_rel)
        if path not in expected:
            return []

        staging, rel_paths = self._compile_entries(cfg)
        if path not in rel_paths:
            return []
        matched = str(resolve_safe_path(staging, path))
        return [matched] if find_all else matched

    def list(
        self,
        ignore_patterns: Iterable[str] | None,
    ) -> Iterator[tuple[str, PyWindStaticStorage]]:
        """Yield compiled stylesheet entries respecting ``ignore_patterns``."""
        cfg = get_pywind_settings()
        _, rel_paths = self._compile_entries(cfg)
        patterns = list(ignore_patterns) if ignore_patterns is not None else []
        for rel_path in rel_paths:
            if not matches_patterns(rel_path, patterns):
                yield rel_path, self._storage


__all__ = (
    "PyWindFinder",
    "PyWindStaticStorage",
)
