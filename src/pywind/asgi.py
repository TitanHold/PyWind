"""Pure-ASGI middleware serving compiled PyWind CSS with ETag and dev rebuilds.

This module uses only the Python standard library and internal ``pywind`` modules.
It targets the ASGI 3.0 protocol directly with no dependency on Starlette or
FastAPI.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pywind.cache import CandidateCache
from pywind.compiler import _compile_impl
from pywind.compiler import compile as compile_css
from pywind.config import _validate_source_pattern, resolve_safe_path
from pywind.css_parser import _preprocess_css, _tokenize, _TokenKind
from pywind.errors import CSSParseError, IntegrationError

Scope = MutableScope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[dict[str, Any], Receive, Send], Awaitable[None]]

_CSS_CONTENT_TYPE = "text/css; charset=utf-8"
_CSS_CONTENT_TYPE_BYTES = b"text/css; charset=utf-8"
_CACHE_CONTROL_BYTES = b"no-cache"
_HTML_BREAKOUT_RE = re.compile(r"</(?=style|script)|<(?=script)", re.IGNORECASE)
_PROD_ENV_VALUES = frozenset({"prod", "production"})
_ROUTE_QUOTE_CHARS = frozenset("\"'")
_ROUTE_ANGLE_CHARS = frozenset("<>")
_OWS_CHARS = " \t"


@dataclass(frozen=True, slots=True)
class _CompiledAsset:
    """Immutable snapshot of a compiled stylesheet response."""

    body: bytes
    etag: str
    minify: bool


def _validate_control_free(value: str, label: str) -> str:
    if "\x00" in value or "\r" in value or "\n" in value:
        raise IntegrationError(f"{label} must not contain null bytes or line breaks.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise IntegrationError(f"{label} must not contain control characters.")
    return value


def _validate_route(route: str, *, allow_angle_brackets: bool = False) -> str:
    if not isinstance(route, str) or not route:
        raise IntegrationError("route must be a non-empty string starting with '/'.")
    _validate_control_free(route, "route")
    if not route.startswith("/"):
        raise IntegrationError(f"route must start with '/': {route!r}")
    if route.startswith("//"):
        raise IntegrationError(f"route must not be protocol-relative ('//...'): {route!r}")
    if any(ch.isspace() for ch in route):
        raise IntegrationError(f"route must not contain whitespace: {route!r}")
    if any(ch in _ROUTE_QUOTE_CHARS for ch in route):
        raise IntegrationError(f"route must not contain quote characters: {route!r}")
    if not allow_angle_brackets and any(ch in _ROUTE_ANGLE_CHARS for ch in route):
        raise IntegrationError(f"route must not contain '<' or '>' characters: {route!r}")
    if "?" in route or "#" in route:
        raise IntegrationError(f"route must not contain query or fragment characters: {route!r}")
    if "\\" in route:
        raise IntegrationError(f"route must not contain backslashes: {route!r}")
    if ".." in route.split("/"):
        raise IntegrationError(f"route must not contain '..' path segments: {route!r}")
    return route


def _validate_root(root: str | os.PathLike[str] | None) -> Path:
    if root is None:
        return Path.cwd().resolve(strict=False)
    if isinstance(root, (bytes, bytearray)) or not isinstance(root, (str, os.PathLike)):
        raise IntegrationError("root must be a str, os.PathLike[str], or None.")
    raw = os.fspath(root)
    if isinstance(raw, (bytes, bytearray)):
        raise IntegrationError("root must be a text path, not bytes.")
    if "\x00" in raw or not raw.strip():
        raise IntegrationError("root must be a non-empty path without null bytes.")
    return Path(raw).resolve(strict=False)


def _validate_sources(
    sources: Sequence[str] | None,
    root: Path | None = None,
) -> tuple[str, ...]:
    if sources is None:
        return ()
    if isinstance(sources, (str, bytes, bytearray)) or not isinstance(sources, Sequence):
        raise IntegrationError("sources must be a sequence of glob strings, not a bare string.")
    validated: list[str] = []
    for entry in sources:
        if not isinstance(entry, str) or not entry.strip() or "\x00" in entry:
            raise IntegrationError("Each entry in sources must be a non-empty string.")
        _validate_control_free(entry, "source")
        if root is not None:
            _validate_source_pattern(entry, root)
        validated.append(entry)
    return tuple(validated)


def _validate_input_css(
    input_css: str | os.PathLike[str] | None,
    root: Path,
) -> tuple[str | os.PathLike[str] | None, Path | None]:
    if input_css is None:
        return None, None
    if isinstance(input_css, (bool, int, bytes, bytearray)) or not isinstance(
        input_css, (str, os.PathLike)
    ):
        raise IntegrationError("input_css must be a str, os.PathLike[str], or None.")
    raw = os.fspath(input_css)
    if isinstance(raw, (bytes, bytearray)):
        raise IntegrationError("input_css must be a text path, not bytes.")
    if "\x00" in raw or not raw.strip():
        raise IntegrationError("input_css must be a non-empty path without null bytes.")
    return input_css, resolve_safe_path(root, input_css)


def _validate_theme(theme: Mapping[str, str] | None) -> dict[str, str] | None:
    if theme is None:
        return None
    if not isinstance(theme, Mapping):
        raise IntegrationError("theme must be a mapping of custom property names to values.")
    copied: dict[str, str] = {}
    for key, value in theme.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise IntegrationError("theme keys and values must be strings.")
        copied[key] = value
    return copied


def _resolve_minify(minify: bool | None) -> bool:
    if minify is not None:
        if not isinstance(minify, bool):
            raise IntegrationError("minify must be a bool or None.")
        return minify
    return os.environ.get("ENV", "").strip().lower() in _PROD_ENV_VALUES


def _compute_etag(body: bytes) -> str:
    digest = hashlib.blake2b(body, digest_size=16).hexdigest()
    return f'"{digest}"'


def _strip_weak_prefix(tag: str) -> str:
    return tag[2:] if tag.startswith("W/") else tag


def _parse_if_none_match(header_values: Sequence[str]) -> tuple[str, ...]:
    """Split RFC 9110 ``If-None-Match`` header values honoring quoted commas."""
    tokens: list[str] = []
    for raw in header_values:
        current: list[str] = []
        in_quotes = False
        escaped = False
        for ch in raw:
            if escaped:
                current.append(ch)
                escaped = False
                continue
            if ch == "\\" and in_quotes:
                current.append(ch)
                escaped = True
                continue
            if ch == '"':
                in_quotes = not in_quotes
                current.append(ch)
                continue
            if ch == "," and not in_quotes:
                token = "".join(current).strip(_OWS_CHARS)
                if token:
                    tokens.append(token)
                current = []
                continue
            current.append(ch)
        token = "".join(current).strip(_OWS_CHARS)
        if token:
            tokens.append(token)
    return tuple(tokens)


def _etag_matches(etag: str, header_values: Sequence[str]) -> bool:
    """Return ``True`` when ``etag`` matches RFC 9110 §13.1.2 / weak comparison."""
    if len(header_values) == 1 and header_values[0].strip(_OWS_CHARS) == "*":
        return True
    candidates = _parse_if_none_match(header_values)
    if "*" in candidates:
        return False
    target = _strip_weak_prefix(etag.strip(_OWS_CHARS))
    return any(_strip_weak_prefix(candidate) == target for candidate in candidates)


def _asset_query_url(route: str, etag: str) -> str:
    opaque = _strip_weak_prefix(etag.strip()).strip('"')
    return f"{route}?v={opaque[:12]}"


def _neutralize_inline_style_css(css: str) -> str:
    """Neutralize ``</style``, ``<script``, and ``</script`` inside inline ``<style>`` bodies."""
    if "\x00" in css:
        raise IntegrationError("Inline CSS must not contain null bytes.")
    return _HTML_BREAKOUT_RE.sub(r"<\\/", css)


def _neutralize_css_comments(css: str) -> tuple[str, bool]:
    """Neutralize HTML breakout sequences inside real CSS ``/* ... */`` comments only.

    Tokenizes using ``css_parser._tokenize`` so unquoted/escaped ``url(...)``,
    quoted strings, selectors, and declarations are left untouched and continue
    to fail closed in the resolver and emitter.
    """
    if "\x00" in css:
        raise IntegrationError("Inline CSS must not contain null bytes.")
    preprocessed = _preprocess_css(css)
    try:
        tokens = _tokenize(preprocessed, source="<inline>")
    except CSSParseError:
        return css, False

    parts: list[str] = []
    pos = 0
    changed = False
    for tok in tokens:
        if tok.kind == _TokenKind.COMMENT:
            safe_comment = _neutralize_inline_style_css(tok.value)
            if safe_comment != tok.value:
                changed = True
                parts.append(preprocessed[pos : tok.start])
                parts.append(safe_comment)
                pos = tok.end
    if not changed:
        return css, False
    parts.append(preprocessed[pos:])
    return "".join(parts), True


def _read_css_file_safe(resolved_path: Path, raw_label: object, *, error_prefix: str) -> str:
    """Read a regular UTF-8-SIG CSS file safely using ``O_NOFOLLOW`` and ``fstat``."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(resolved_path, flags)
    except FileNotFoundError as exc:
        raise IntegrationError(f"{error_prefix} file not found: {raw_label}") from exc
    except OSError as exc:
        raise IntegrationError(f"{error_prefix} file could not be read: {raw_label}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise IntegrationError(f"{error_prefix} path is not a regular file: {raw_label}")
        with os.fdopen(fd, "r", encoding="utf-8-sig", newline=None) as handle:
            fd = -1
            return handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise IntegrationError(f"{error_prefix} file could not be read: {raw_label}") from exc
    finally:
        if fd != -1:
            os.close(fd)


class _AssetStore:
    """Thread-safe stylesheet compiler and in-memory response cache."""

    def __init__(
        self,
        *,
        sources: Sequence[str] | None,
        input_css: str | os.PathLike[str] | None,
        minify: bool | None,
        root: Path,
        dev: bool | None,
        theme: Mapping[str, str] | None,
    ) -> None:
        if dev is not None and not isinstance(dev, bool):
            raise IntegrationError("dev must be a bool or None.")
        if minify is not None and not isinstance(minify, bool):
            raise IntegrationError("minify must be a bool or None.")
        self._root = root
        self._sources = _validate_sources(sources, root=root)
        self._input_raw, self._input_path = _validate_input_css(input_css, root)
        self._minify = minify
        self._dev = dev
        self._theme = _validate_theme(theme)
        self._cache = CandidateCache()
        self._lock = threading.Lock()
        self._cached: _CompiledAsset | None = None

    def ensure_input_file(self) -> None:
        """Fail fast when an explicit ``input_css`` path does not refer to a file."""
        if self._input_path is None:
            return
        try:
            is_file = self._input_path.is_file()
        except OSError as exc:
            raise IntegrationError(
                f"Input CSS file could not be accessed: {self._input_raw}"
            ) from exc
        if not is_file:
            raise IntegrationError(f"Input CSS file not found: {self._input_raw}")

    def _compile_locked(self, effective_minify: bool) -> _CompiledAsset:
        if self._input_path is not None:
            self.ensure_input_file()
            resolved_input = resolve_safe_path(self._root, self._input_path)
            raw_css = _read_css_file_safe(
                resolved_input,
                self._input_raw,
                error_prefix="Input CSS",
            )
            result = _compile_impl(
                raw_css,
                parse_source=str(resolved_input),
                logical_source=resolved_input.name,
                input_path=resolved_input,
                sources=self._sources,
                classes=None,
                theme=self._theme,
                explicit_root=self._root,
                minify=effective_minify,
                sourcemap=False,
                output_path=None,
                preflight=True,
                cache=self._cache,
                disable_sources_on_source_none=True,
            )
        else:
            result = compile_css(
                None,
                sources=self._sources,
                theme=self._theme,
                root=self._root,
                minify=effective_minify,
                cache=self._cache,
            )
        body = result.css.encode("utf-8")
        return _CompiledAsset(body=body, etag=_compute_etag(body), minify=effective_minify)

    def get_asset(self, *, dev: bool | None = None) -> _CompiledAsset:
        if dev is not None:
            use_dev = dev
        elif self._dev is not None:
            use_dev = self._dev
        else:
            use_dev = True
        with self._lock:
            if not use_dev and self._cached is not None:
                return self._cached
            effective_minify = _resolve_minify(self._minify)
            asset = self._compile_locked(effective_minify)
            self._cached = asset
            return asset

    def asset_url(self, route: str, *, dev: bool | None = None) -> str:
        asset = self.get_asset(dev=dev)
        return _asset_query_url(route, asset.etag)


class PyWindMiddleware:
    """Pure ASGI 3.0 middleware that compiles and serves PyWind CSS on a route.

    Args:
        app: Wrapped ASGI 3.0 callable.
        sources: Sequence of source glob patterns relative to ``root``.
        route: Exact HTTP path served by this middleware (default ``"/static/pywind.css"``).
        input_css: Optional CSS entrypoint path confined within ``root``.
        minify: Explicit minification flag; ``None`` auto-enables when ``ENV`` is
            ``"prod"`` or ``"production"``.
        root: Project root directory (defaults to ``Path.cwd()``).
        dev: When ``True`` (default when ``None``), rebuild incrementally on requests;
            when ``False``, compile once and cache in memory.
        theme: Optional mapping of CSS custom properties merged into ``@theme``.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        sources: Sequence[str] | None = None,
        route: str = "/static/pywind.css",
        input_css: str | os.PathLike[str] | None = None,
        minify: bool | None = None,
        root: str | os.PathLike[str] | None = None,
        dev: bool | None = None,
        theme: Mapping[str, str] | None = None,
    ) -> None:
        self._app = app
        self.route = _validate_route(route)
        resolved_root = _validate_root(root)
        self._store = _AssetStore(
            sources=sources,
            input_css=input_css,
            minify=minify,
            root=resolved_root,
            dev=dev,
            theme=theme,
        )

    def asset_url(self) -> str:
        """Return ``<route>?v=<etag-prefix>`` for cache-busted template links."""
        return self._store.asset_url(self.route)

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Receive,
        send: Send,
    ) -> None:
        """Handle matching ``GET``/``HEAD`` stylesheet requests and pass all others through."""
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return
        if scope.get("path") != self.route:
            await self._app(scope, receive, send)
            return
        method = scope.get("method")
        if method not in ("GET", "HEAD"):
            await self._app(scope, receive, send)
            return

        asset = self._store.get_asset()
        raw_headers = scope.get("headers") or ()
        if_none_match = [
            value.decode("latin-1") for key, value in raw_headers if key.lower() == b"if-none-match"
        ]
        etag_bytes = asset.etag.encode("ascii")

        if if_none_match and _etag_matches(asset.etag, if_none_match):
            await send(
                {
                    "type": "http.response.start",
                    "status": 304,
                    "headers": [
                        (b"etag", etag_bytes),
                        (b"cache-control", _CACHE_CONTROL_BYTES),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return

        response_headers = [
            (b"content-type", _CSS_CONTENT_TYPE_BYTES),
            (b"content-length", str(len(asset.body)).encode("ascii")),
            (b"etag", etag_bytes),
            (b"cache-control", _CACHE_CONTROL_BYTES),
        ]
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": response_headers,
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": b"" if method == "HEAD" else asset.body,
                "more_body": False,
            }
        )


__all__ = ("PyWindMiddleware",)
