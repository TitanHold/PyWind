"""Pure-WSGI (PEP 3333) middleware serving compiled PyWind CSS with ETag caching.

This module uses only the Python standard library and internal ``pywind`` modules.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from pywind.asgi import (
    _CSS_CONTENT_TYPE,
    _AssetStore,
    _etag_matches,
    _validate_root,
    _validate_route,
)

StartResponse = Callable[..., Any]
WSGIApp = Callable[[dict[str, Any], StartResponse], Iterable[bytes]]


class PyWindWSGIMiddleware:
    """Pure PEP 3333 WSGI middleware that compiles and serves PyWind CSS on a route.

    Non-matching paths and non-``GET``/``HEAD`` methods return the downstream
    application's iterable directly so streaming chunks and ``.close()`` are
    preserved intact.
    """

    def __init__(
        self,
        app: WSGIApp,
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

    def __call__(
        self,
        environ: dict[str, Any],
        start_response: StartResponse,
    ) -> Iterable[bytes]:
        """Serve compiled CSS on exact ``PATH_INFO`` match; pass everything else through."""
        if environ.get("PATH_INFO") != self.route:
            return self._app(environ, start_response)
        method = environ.get("REQUEST_METHOD")
        if method not in ("GET", "HEAD"):
            return self._app(environ, start_response)

        asset = self._store.get_asset()
        raw_if_none_match = environ.get("HTTP_IF_NONE_MATCH")
        if (
            isinstance(raw_if_none_match, str)
            and raw_if_none_match
            and _etag_matches(asset.etag, [raw_if_none_match])
        ):
            start_response(
                "304 Not Modified",
                [
                    ("ETag", asset.etag),
                    ("Cache-Control", "no-cache"),
                ],
            )
            return [b""]

        headers = [
            ("Content-Type", _CSS_CONTENT_TYPE),
            ("Content-Length", str(len(asset.body))),
            ("ETag", asset.etag),
            ("Cache-Control", "no-cache"),
        ]
        start_response("200 OK", headers)
        return [b""] if method == "HEAD" else [asset.body]


__all__ = ("PyWindWSGIMiddleware",)
