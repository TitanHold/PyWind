"""FastHTML header integration for PyWind.

``fasthtml`` is imported lazily only when ``pywind_headers()`` runs. When
``fasthtml`` is not installed, pure-stdlib duck-typed tag objects implementing
``__html__()`` and ``__ft__()`` are returned.
"""

from __future__ import annotations

import html
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pywind.asgi import (
    _neutralize_css_comments,
    _neutralize_inline_style_css,
    _read_css_file_safe,
    _resolve_minify,
    _validate_control_free,
    _validate_input_css,
    _validate_root,
    _validate_theme,
)
from pywind.cache import CandidateCache
from pywind.compiler import _compile_impl, _validate_sourcemap_mode
from pywind.compiler import compile as compile_css
from pywind.config import SourceMapMode, _validate_source_pattern, resolve_safe_path
from pywind.errors import ConfigError, IntegrationError

_GLOB_META_CHARS = frozenset("*?[{")
_DANGEROUS_HREF_SCHEMES = ("javascript:", "vbscript:", "data:")


class _StyleTag:
    """Minimal duck-typed ``<style>`` tag used when FastHTML is not installed."""

    __slots__ = ("_css",)

    def __init__(self, css: str) -> None:
        self._css = css

    def __html__(self) -> str:
        return f"<style>{self._css}</style>"

    def __ft__(self) -> str:
        return self.__html__()

    def __str__(self) -> str:
        return self.__html__()

    def __repr__(self) -> str:
        return f"_StyleTag({self._css!r})"


class _LinkTag:
    """Minimal duck-typed ``<link rel="stylesheet">`` tag when FastHTML is absent."""

    __slots__ = ("_href",)

    def __init__(self, href: str) -> None:
        self._href = href

    def __html__(self) -> str:
        return f'<link rel="stylesheet" href="{html.escape(self._href, quote=True)}">'

    def __ft__(self) -> str:
        return self.__html__()

    def __str__(self) -> str:
        return self.__html__()

    def __repr__(self) -> str:
        return f"_LinkTag(href={self._href!r})"


def _validate_href(href: str) -> str:
    if not isinstance(href, str) or not href.strip():
        raise IntegrationError("href must be a non-empty string.")
    _validate_control_free(href, "href")
    if href != href.strip():
        raise IntegrationError(f"href must not have leading or trailing whitespace: {href!r}")
    normalized = href.lower()
    if normalized.startswith(_DANGEROUS_HREF_SCHEMES):
        raise IntegrationError(f"Disallowed stylesheet href scheme: {href!r}")
    return href


def _normalize_source_arg(
    source: str | os.PathLike[str],
    root: Path,
) -> str:
    if isinstance(source, (bool, int, bytes, bytearray)) or not isinstance(
        source, (str, os.PathLike)
    ):
        raise IntegrationError("Each source must be a str or os.PathLike[str].")
    raw = os.fspath(source)
    if isinstance(raw, (bytes, bytearray)):
        raise IntegrationError("Each source must be a text path, not bytes.")
    if "\x00" in raw or not raw.strip():
        raise IntegrationError("Source paths must be non-empty and free of null bytes.")
    _validate_control_free(raw, "source")

    has_glob = any(ch in _GLOB_META_CHARS for ch in raw)
    if has_glob:
        return _validate_source_pattern(raw, root)

    resolved = resolve_safe_path(root, source)
    try:
        is_file = resolved.is_file()
    except OSError as exc:
        raise IntegrationError(f"Source file could not be accessed: {raw}") from exc
    if not is_file:
        raise IntegrationError(f"Source file not found: {raw}")
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise ConfigError(f"Source path escapes project root: {raw!r}") from exc


def _load_fasthtml_tags() -> tuple[Any, Any] | None:
    try:
        from fasthtml.common import Link, Style
    except ImportError:
        return None
    return Style, Link


def pywind_headers(
    *sources: str | os.PathLike[str],
    input_css: str | os.PathLike[str] | None = None,
    theme: Mapping[str, str] | None = None,
    minify: bool | None = None,
    inline: bool = True,
    root: str | os.PathLike[str] | None = None,
    href: str = "/static/pywind.css",
    preflight: bool = True,
    sourcemap: SourceMapMode = False,
    cache: CandidateCache | None = None,
) -> tuple[Any, ...]:
    """Compile PyWind CSS for FastHTML and return ``hdrs`` elements.

    Args:
        *sources: One or more Python/template files or glob patterns inside ``root``.
        input_css: Optional CSS entrypoint path confined within ``root``.
        theme: Optional mapping of CSS custom properties merged into ``@theme``.
        minify: Explicit minification flag; ``None`` auto-enables when ``ENV`` is
            ``"prod"`` or ``"production"``.
        inline: When ``True``, emit an HTML-breakout-safe ``<style>`` tag; when
            ``False``, emit a ``<link rel="stylesheet">`` tag pointing to ``href``.
        root: Project root directory (defaults to ``Path.cwd()``).
        href: Stylesheet URL used when ``inline=False``.
        preflight: Whether to include Tailwind Preflight rules.
        sourcemap: Source map mode forwarded to the compiler. When ``inline=True``,
            external modes (``True`` or a ``Path``) are suppressed to ``False``
            because no ``.map`` file is written; use ``"inline"`` for a data URI.
        cache: Optional caller-owned ``CandidateCache``.
    """
    if not isinstance(inline, bool):
        raise IntegrationError("inline must be a bool.")
    if not isinstance(preflight, bool):
        raise IntegrationError("preflight must be a bool.")
    if not sources and input_css is None:
        raise IntegrationError("pywind_headers() requires at least one source or input_css.")

    resolved_root = _validate_root(root)
    raw_input, resolved_input = _validate_input_css(input_css, resolved_root)
    validated_theme = _validate_theme(theme)
    effective_minify = _resolve_minify(minify)
    normalized_sources = tuple(_normalize_source_arg(src, resolved_root) for src in sources)

    tags = _load_fasthtml_tags()

    if not inline:
        safe_href = _validate_href(href)
        if tags is not None:
            _, link_cls = tags
            return (link_cls(rel="stylesheet", href=safe_href),)
        return (_LinkTag(safe_href),)

    validated_sm = _validate_sourcemap_mode(sourcemap)
    if isinstance(validated_sm, Path):
        resolve_safe_path(resolved_root, validated_sm)
    compile_sm: SourceMapMode = (
        False if (validated_sm is True or isinstance(validated_sm, Path)) else validated_sm
    )
    if resolved_input is not None:
        raw_css = _read_css_file_safe(resolved_input, raw_input, error_prefix="Input CSS")
        sanitized_css, _comments_changed = _neutralize_css_comments(raw_css)
        result = _compile_impl(
            sanitized_css,
            parse_source=str(resolved_input),
            logical_source=resolved_input.name,
            input_path=resolved_input,
            sources=normalized_sources,
            classes=None,
            theme=validated_theme,
            explicit_root=resolved_root,
            minify=effective_minify,
            sourcemap=compile_sm,
            output_path=None,
            preflight=preflight,
            cache=cache,
            disable_sources_on_source_none=True,
        )
    else:
        result = compile_css(
            None,
            sources=normalized_sources,
            theme=validated_theme,
            root=resolved_root,
            minify=effective_minify,
            sourcemap=compile_sm,
            preflight=preflight,
            cache=cache,
        )

    safe_css = _neutralize_inline_style_css(result.css)
    if tags is not None:
        style_cls, _ = tags
        return (style_cls(safe_css),)
    return (_StyleTag(safe_css),)


__all__ = ("pywind_headers",)
