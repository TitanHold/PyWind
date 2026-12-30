"""Starlette + Jinja2 + HTMX E2E fixture app."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates


def create_app(
    root: Path | None = None,
    *,
    minify: bool | None = None,
    dev: bool | None = True,
    input_css: str | None = "styles/input.css",
    route: str = "/static/pywind.css",
    theme: dict[str, str] | None = None,
) -> Any:
    """Create a Starlette app wrapped with ``PyWindMiddleware``."""
    from pywind.asgi import PyWindMiddleware

    base = Path.cwd() if root is None else root
    templates = Jinja2Templates(directory=str(base / "templates"))

    async def home(request: Request) -> Response:
        return templates.TemplateResponse(request, "index.html", {"title": "PyWind"})

    async def partial_row(request: Request) -> Response:
        resp = templates.TemplateResponse(request, "partial_row.html", {"label": "Healthy"})
        resp.headers["HX-Trigger"] = "row-loaded"
        return resp

    async def submit(request: Request) -> Response:
        return Response(f"method={request.method}", media_type="text/plain")

    starlette_app = Starlette(
        routes=[
            Route("/", home, methods=["GET"]),
            Route("/partials/row", partial_row, methods=["GET"]),
            Route("/submit", submit, methods=["POST"]),
            Route(route, submit, methods=["POST", "PUT", "DELETE", "OPTIONS"]),
        ]
    )
    return PyWindMiddleware(
        starlette_app,
        sources=["templates/**/*.html", "app/**/*.py"],
        route=route,
        input_css=input_css,
        minify=minify,
        root=base,
        dev=dev,
        theme=theme,
    )
