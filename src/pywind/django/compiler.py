"""Django settings validation and stylesheet compilation helpers for PyWind.

Django is imported lazily inside functions so importing
``pywind.django.compiler`` never requires Django to be installed.
"""

from __future__ import annotations

import gzip
import json
import os
import posixpath
import re
import stat
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from pywind.asgi import (
    _neutralize_css_comments,
    _read_css_file_safe,
    _resolve_minify,
    _validate_control_free,
    _validate_root,
)
from pywind.cache import CandidateCache
from pywind.compiler import (
    CompileResult,
    _compile_impl,
    _ensure_distinct_output_paths,
    _validate_sourcemap_mode,
    _write_outputs,
)
from pywind.config import (
    SourceMapMode,
    _resolve_path_strict_loops,
    _validate_source_pattern,
    resolve_safe_path,
)
from pywind.errors import CompileError, ConfigError, IntegrationError

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_COMPILE_LOCK = threading.Lock()
_DEFAULT_CACHE = CandidateCache()


@dataclass(frozen=True, slots=True)
class DjangoPyWindSettings:
    """Validated representation of ``django.conf.settings.PYWIND``."""

    input_path: Path
    output: str
    sources: tuple[str, ...]
    minify: bool
    sourcemap: SourceMapMode
    root: Path


def _import_django_settings() -> Any:
    try:
        from django.conf import settings
    except ImportError as exc:
        raise IntegrationError(
            "Django is required for pywind.django. Install 'pywind-css[django]'."
        ) from exc
    return settings


def _validate_relative_static_path(raw_value: object, *, label: str, root: Path) -> str:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise IntegrationError(f"{label} must be a non-empty relative str path.")
    _validate_control_free(raw_value, label)
    if raw_value != raw_value.strip():
        raise IntegrationError(
            f"{label} must not have leading or trailing whitespace: {raw_value!r}"
        )
    if _WINDOWS_DRIVE_RE.match(raw_value) or raw_value.startswith("\\\\"):
        raise IntegrationError(
            f"{label} must be a safe relative path (drive/UNC traversal outside root rejected): "
            f"{raw_value!r}"
        )
    if "\\" in raw_value:
        raise IntegrationError(
            f"{label} must use POSIX '/' separators (traversal rejected): {raw_value!r}"
        )
    if raw_value.startswith("/"):
        raise IntegrationError(
            f"{label} must be a relative path, not absolute (outside static root): {raw_value!r}"
        )
    if raw_value.endswith("/"):
        raise IntegrationError(
            f"{label} must be a relative file path, not a directory with trailing '/': "
            f"{raw_value!r}"
        )
    parts = raw_value.split("/")
    if any(part == ".." for part in parts):
        raise IntegrationError(
            f"{label} must not contain '..' path traversal outside static root: {raw_value!r}"
        )
    if parts[-1] == ".":
        raise IntegrationError(
            f"{label} must be a relative file path, not ending in '.': {raw_value!r}"
        )
    # Confirm against root via resolve_safe_path for cross-platform safety.
    resolve_safe_path(root, raw_value)
    normalized = PurePosixPath(raw_value).as_posix()
    if normalized in ("", ".") or normalized.startswith("/") or ".." in normalized.split("/"):
        raise IntegrationError(
            f"{label} must resolve to a safe relative file path outside root is disallowed: "
            f"{raw_value!r}"
        )
    return normalized


def _validate_django_sourcemap(raw_value: object, root: Path) -> SourceMapMode:
    if isinstance(raw_value, bool):
        return raw_value
    if raw_value == "inline":
        return "inline"
    if isinstance(raw_value, str) and raw_value.strip().lower() in {"true", "false", "inline"}:
        raise IntegrationError(
            "Django settings.PYWIND['SOURCEMAP'] must be a bool, exact 'inline', "
            f"or a safe relative path, not string {raw_value!r}."
        )
    if isinstance(raw_value, (str, os.PathLike)) and not isinstance(raw_value, (bytes, bytearray)):
        raw_str = os.fspath(raw_value)
        if isinstance(raw_str, (bytes, bytearray)):
            raise IntegrationError(
                "Django settings.PYWIND['SOURCEMAP'] must be a text path, not bytes."
            )
        rel = _validate_relative_static_path(
            raw_str,
            label="Django settings.PYWIND['SOURCEMAP']",
            root=root,
        )
        return Path(rel)
    raise IntegrationError(
        "Django settings.PYWIND['SOURCEMAP'] must be a bool, 'inline', or a safe relative Path."
    )


def get_pywind_settings() -> DjangoPyWindSettings:
    """Read and strictly validate ``settings.PYWIND`` without raising ``AttributeError``."""
    settings = _import_django_settings()
    raw_config = getattr(settings, "PYWIND", None)
    if raw_config is None:
        raise IntegrationError(
            "Django settings.PYWIND is not configured. Define a PYWIND dict in settings.py."
        )
    if not isinstance(raw_config, Mapping):
        raise IntegrationError(
            "Django settings.PYWIND must be a dict mapping configuration keys "
            "such as 'INPUT', 'OUTPUT', and 'SOURCES'."
        )

    raw_root = raw_config.get("ROOT")
    if raw_root is None:
        raw_root = getattr(settings, "BASE_DIR", None)
    root = _validate_root(raw_root)

    if "INPUT" not in raw_config:
        raise IntegrationError(
            "Django settings.PYWIND['INPUT'] is required and must be a str or pathlib.Path."
        )
    raw_input = raw_config["INPUT"]
    if isinstance(raw_input, (bool, int, bytes, bytearray)) or not isinstance(
        raw_input, (str, os.PathLike)
    ):
        raise IntegrationError("Django settings.PYWIND['INPUT'] must be a str or pathlib.Path.")
    input_str = os.fspath(raw_input)
    if isinstance(input_str, (bytes, bytearray)):
        raise IntegrationError(
            "Django settings.PYWIND['INPUT'] must be a str or pathlib.Path, not bytes."
        )
    input_path = resolve_safe_path(root, input_str)
    try:
        is_file = input_path.is_file()
    except OSError as exc:
        raise IntegrationError(
            f"Django settings.PYWIND['INPUT'] could not be accessed: {raw_input}"
        ) from exc
    if not is_file:
        raise IntegrationError(f"Django settings.PYWIND['INPUT'] file not found: {raw_input}")

    raw_output = raw_config.get("OUTPUT", "css/pywind.css")
    output = _validate_relative_static_path(
        raw_output,
        label="Django settings.PYWIND['OUTPUT']",
        root=root,
    )

    raw_sources = raw_config.get("SOURCES", ())
    if isinstance(raw_sources, (str, bytes, bytearray)) or not isinstance(raw_sources, Sequence):
        raise IntegrationError(
            "Django settings.PYWIND['SOURCES'] must be a list or tuple of glob strings."
        )
    sources_list: list[str] = []
    for entry in raw_sources:
        if not isinstance(entry, str) or not entry.strip() or "\x00" in entry:
            raise IntegrationError(
                "Each entry in Django settings.PYWIND['SOURCES'] must be a non-empty string."
            )
        _validate_control_free(entry, "Django settings.PYWIND['SOURCES']")
        _validate_source_pattern(entry, root)
        sources_list.append(entry)

    raw_minify = raw_config.get("MINIFY", False)
    if raw_minify is None:
        minify = _resolve_minify(None)
    elif isinstance(raw_minify, bool):
        minify = raw_minify
    else:
        raise IntegrationError("Django settings.PYWIND['MINIFY'] must be a bool or None.")

    raw_sourcemap = raw_config.get("SOURCEMAP", False)
    sourcemap = _validate_django_sourcemap(raw_sourcemap, root)
    if isinstance(sourcemap, Path):
        out_path = PurePosixPath(output)
        map_path = PurePosixPath(sourcemap.as_posix())
        map_posix = map_path.as_posix()
        if map_path == out_path:
            raise IntegrationError(
                f"Django settings.PYWIND['SOURCEMAP'] must differ from OUTPUT: {map_posix!r}"
            )
        if out_path in map_path.parents or map_path in out_path.parents:
            raise IntegrationError(
                "Django settings.PYWIND OUTPUT and SOURCEMAP must not overlap "
                "as parent/child paths."
            )
        _ensure_non_overlapping_targets(
            resolve_safe_path(root, output),
            resolve_safe_path(root, map_posix),
        )

    return DjangoPyWindSettings(
        input_path=input_path,
        output=output,
        sources=tuple(sources_list),
        minify=minify,
        sourcemap=sourcemap,
        root=root,
    )


def _external_map_relative_path(cfg: DjangoPyWindSettings) -> str | None:
    if cfg.sourcemap is True:
        return f"{cfg.output}.map"
    if isinstance(cfg.sourcemap, Path):
        return cfg.sourcemap.as_posix()
    return None


def _ensure_non_overlapping_targets(css_target: Path, map_target: Path | None) -> None:
    if map_target is not None:
        try:
            resolved_out = _resolve_path_strict_loops(css_target)
            resolved_map = _resolve_path_strict_loops(map_target)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"Failed to resolve output path: {exc}") from exc
        if resolved_out in resolved_map.parents or resolved_map in resolved_out.parents:
            raise IntegrationError(
                "Django settings.PYWIND OUTPUT and SOURCEMAP must not overlap "
                "as parent/child paths."
            )
    _ensure_distinct_output_paths(css_target, map_target)


def _validate_output_target(target: Path, output_root: Path, *, label: str) -> None:
    try:
        if target.is_dir():
            raise IntegrationError(f"Django {label} output path is an existing directory: {target}")
        for parent in target.parents:
            if parent == output_root:
                break
            if parent.exists() and not parent.is_dir():
                raise IntegrationError(
                    f"Django {label} output parent path is not a directory: {parent}"
                )
    except OSError as exc:
        raise IntegrationError(
            f"Django {label} output path could not be accessed: {target}"
        ) from exc


def _compute_django_source_mapping_url(output_rel: str, map_rel: str) -> str:
    output_parent = posixpath.dirname(output_rel) or "."
    raw_url = posixpath.relpath(map_rel, start=output_parent)
    if "\x00" in raw_url or "\r" in raw_url or "\n" in raw_url:
        raise CompileError("Unsafe control character in sourceMappingURL.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_url):
        raise CompileError("Unsafe control character in sourceMappingURL.")
    lower = raw_url.lower()
    if "*/" in raw_url or "</style" in lower or "<script" in lower or "</script" in lower:
        raise CompileError("Unsafe sequence in sourceMappingURL.")
    return quote(raw_url, safe="/:@!$&'()+,;=-._~")


def _apply_django_sourcemap_metadata(
    result: CompileResult,
    *,
    output_rel: str,
    map_rel: str,
) -> CompileResult:
    if result.source_map is None:
        return result
    quoted_url = _compute_django_source_mapping_url(output_rel, map_rel)
    marker = "/*# sourceMappingURL="
    if result.css.startswith(marker):
        updated_css = f"{marker}{quoted_url} */"
    else:
        idx = result.css.rfind(f"\n{marker}")
        if idx == -1:
            raise IntegrationError("Expected trailing sourceMappingURL comment in compiled CSS.")
        updated_css = f"{result.css[: idx + 1]}{marker}{quoted_url} */"

    raw_map = json.loads(result.source_map)
    ordered_map: dict[str, Any] = {
        "version": raw_map["version"],
        "file": PurePosixPath(output_rel).name,
        **{key: value for key, value in raw_map.items() if key not in ("version", "file")},
    }
    updated_map = (
        json.dumps(ordered_map, separators=(",", ":"), ensure_ascii=True)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )
    css_bytes = updated_css.encode("utf-8")
    updated_stats = replace(
        result.stats,
        raw_bytes=len(css_bytes),
        gzip_bytes=len(gzip.compress(css_bytes, mtime=0)),
    )
    return replace(result, css=updated_css, source_map=updated_map, stats=updated_stats)


def compile_django_css(
    *,
    output_dir: Path | None = None,
    cache: CandidateCache | None = None,
    inline: bool = False,
) -> CompileResult:
    """Compile CSS configured by ``settings.PYWIND`` and optionally write it atomically."""
    if not isinstance(inline, bool):
        raise IntegrationError("inline must be a bool.")
    cfg = get_pywind_settings()
    compile_sourcemap: SourceMapMode
    if inline and (cfg.sourcemap is True or isinstance(cfg.sourcemap, Path)):
        compile_sourcemap = False
    elif cfg.sourcemap is True:
        compile_sourcemap = Path(f"{PurePosixPath(cfg.output).name}.map")
    else:
        compile_sourcemap = cfg.sourcemap

    with _COMPILE_LOCK:
        active_cache = _DEFAULT_CACHE if cache is None else cache
        resolved_input = resolve_safe_path(cfg.root, cfg.input_path)
        raw_css = _read_css_file_safe(
            resolved_input,
            cfg.input_path,
            error_prefix="Django settings.PYWIND['INPUT']",
        )
        css_text = _neutralize_css_comments(raw_css)[0] if inline else raw_css
        validated_sm = _validate_sourcemap_mode(compile_sourcemap)
        result = _compile_impl(
            css_text,
            parse_source=str(resolved_input),
            logical_source=resolved_input.name,
            input_path=resolved_input,
            sources=cfg.sources,
            classes=None,
            theme=None,
            explicit_root=cfg.root,
            minify=cfg.minify,
            sourcemap=validated_sm,
            output_path=None,
            preflight=True,
            cache=active_cache,
            disable_sources_on_source_none=True,
        )

        map_rel = None if inline else _external_map_relative_path(cfg)
        if map_rel is not None and result.source_map is not None:
            result = _apply_django_sourcemap_metadata(
                result,
                output_rel=cfg.output,
                map_rel=map_rel,
            )

        if output_dir is not None:
            output_root = resolve_safe_path(output_dir, ".")
            try:
                root_stat = output_root.stat()
            except FileNotFoundError:
                root_stat = None
            except OSError as exc:
                raise IntegrationError(
                    f"Django output directory path could not be accessed: {output_root}"
                ) from exc
            if root_stat is not None and not stat.S_ISDIR(root_stat.st_mode):
                raise IntegrationError(
                    f"Django output directory path is not a directory: {output_root}"
                )
            css_target = resolve_safe_path(output_root, cfg.output)
            map_target = (
                resolve_safe_path(output_root, map_rel)
                if map_rel is not None and result.source_map is not None
                else None
            )
            _ensure_non_overlapping_targets(css_target, map_target)
            _validate_output_target(css_target, output_root, label="CSS")
            if map_target is not None:
                _validate_output_target(map_target, output_root, label="sourcemap")
            try:
                _write_outputs(
                    result,
                    output_path=css_target,
                    sourcemap=map_target if map_target is not None else False,
                    map_output_path=map_target,
                )
            except OSError as exc:
                raise IntegrationError(f"Failed to write Django PyWind output: {exc}") from exc

    return result


__all__ = (
    "DjangoPyWindSettings",
    "compile_django_css",
    "get_pywind_settings",
)
