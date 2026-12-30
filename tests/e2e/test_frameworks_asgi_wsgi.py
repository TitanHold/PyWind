"""Opaque-box E2E tests for ASGI and WSGI middlewares (Features #24-#25)."""

from __future__ import annotations

import asyncio
import textwrap
from pathlib import Path
from typing import Any

import css_inspect
import pytest
from helpers import (
    asgi_raw_request,
    assert_minified_css,
    bump_mtime,
    run_python_subprocess,
    wsgi_raw_request,
)


def _load_fastapi_fixture_module(app_dir: Path) -> Any:
    import importlib.util

    main_path = app_dir / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("e2e_fastapi_fixture", main_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _starlette_get(app: Any, path: str, *, headers: dict[str, str] | None = None) -> Any:
    import httpx

    async def _fetch() -> Any:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.get(path, headers=headers)

    return asyncio.run(_fetch())


# ---------------------------------------------------------------------------
# Feature #24: Pure ASGI PyWindMiddleware
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_raw_protocol_serves_css(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    code = textwrap.dedent(
        """\
        import asyncio, sys
        from pathlib import Path
        from pywind.asgi import PyWindMiddleware

        assert "starlette" not in sys.modules
        assert "fastapi" not in sys.modules

        async def base(scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"down"})

        mw = PyWindMiddleware(
            base,
            sources=["templates/**/*.html", "app/**/*.py"],
            root=Path.cwd(),
            input_css="styles/input.css",
        )
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/static/pywind.css",
            "raw_path": b"/static/pywind.css",
            "query_string": b"",
            "root_path": "",
            "headers": [],
            "client": ("127.0.0.1", 1),
            "server": ("t", 80),
        }
        out = []

        async def recv():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def snd(m):
            out.append(m)

        asyncio.run(mw(scope, recv, snd))
        hdrs = {k.decode().lower(): v.decode() for k, v in out[0]["headers"]}
        body = b"".join(m.get("body", b"") for m in out[1:]).decode()
        assert out[0]["status"] == 200
        assert hdrs["content-type"].startswith("text/css")
        assert hdrs.get("etag")
        assert "@layer" in body and (".bg-brand" in body or ".text-brand" in body)
        print("RAW_ASGI_OK")
        """
    )
    proc = run_python_subprocess(code, cwd=app_dir)
    assert proc.returncode == 0, proc.stderr
    assert "RAW_ASGI_OK" in proc.stdout


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_starlette_jinja2_route_and_css(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    mod = _load_fastapi_fixture_module(app_dir)
    app = mod.create_app(app_dir)

    page = _starlette_get(app, "/")
    assert page.status_code == 200
    assert "/static/pywind.css" in page.text

    css_resp = _starlette_get(app, "/static/pywind.css")
    assert css_resp.status_code == 200
    assert css_resp.headers["content-type"].startswith("text/css")
    assert css_inspect.find_rules(css_resp.text, selector_exact=".bg-slate-50", layer="utilities")
    assert css_inspect.find_rules(
        css_resp.text, selector_exact=".justify-between", layer="utilities"
    )


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_etag_304_not_modified(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir)
    first = _starlette_get(app, "/static/pywind.css")
    etag = first.headers["etag"]
    assert etag
    second = _starlette_get(app, "/static/pywind.css", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert second.content == b""
    assert second.headers["etag"] == etag


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_passthrough_and_htmx_partial(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir)
    partial = _starlette_get(app, "/partials/row", headers={"HX-Request": "true"})
    assert partial.status_code == 200
    assert partial.headers.get("hx-trigger") == "row-loaded"
    assert "Healthy" in partial.text
    css_resp = _starlette_get(app, "/static/pywind.css")
    assert css_inspect.find_rules(css_resp.text, selector_exact=".bg-teal-700", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_dev_auto_rebuild_updates_css_and_etag(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir, dev=True)
    first = _starlette_get(app, "/static/pywind.css")
    etag1 = first.headers["etag"]
    assert not css_inspect.find_rules(
        first.text, selector_exact=".bg-emerald-700", layer="utilities"
    )

    tpl = app_dir / "templates" / "index.html"
    tpl.write_text(
        tpl.read_text(encoding="utf-8").replace("p-8", "p-8 bg-emerald-700"), encoding="utf-8"
    )
    bump_mtime(tpl)

    second = _starlette_get(app, "/static/pywind.css", headers={"If-None-Match": etag1})
    assert second.status_code == 200
    assert second.headers["etag"] != etag1
    assert css_inspect.find_rules(second.text, selector_exact=".bg-emerald-700", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_custom_input_css_and_theme_dict(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    tpl = app_dir / "templates" / "index.html"
    tpl.write_text('<div class="bg-brand text-accent">themed</div>', encoding="utf-8")
    app = _load_fastapi_fixture_module(app_dir).create_app(
        app_dir,
        input_css="styles/input.css",
        theme={"--color-accent": "#d97706"},
    )
    css = _starlette_get(app, "/static/pywind.css").text
    vars_map = css_inspect.get_theme_vars(css)
    assert vars_map.get("--color-brand") == "#0b6680"
    assert vars_map.get("--color-accent") == "#d97706"
    assert css_inspect.find_rules(css, selector_exact=".bg-brand", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".text-accent", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier1
def test_asgi_fastapi_verbatim_snippet(copy_fixture_to_tmp) -> None:
    fastapi = pytest.importorskip("fastapi")
    from fastapi.templating import Jinja2Templates
    from starlette.testclient import TestClient

    from pywind.asgi import PyWindMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = fastapi.FastAPI()
    app.add_middleware(
        PyWindMiddleware,
        sources=["templates/**/*.html", "app/**/*.py"],
        route="/static/pywind.css",
        input_css="styles/input.css",
        minify=False,
        root=app_dir,
    )
    templates = Jinja2Templates(directory=str(app_dir / "templates"))

    @app.get("/")
    async def home(request: fastapi.Request):
        return templates.TemplateResponse(request, "index.html", {"title": "PyWind"})

    client = TestClient(app)
    assert client.get("/").status_code == 200
    assert client.get("/static/pywind.css").status_code == 200


@pytest.mark.framework
@pytest.mark.tier2
@pytest.mark.parametrize("env_val", ["prod", "production"])
def test_asgi_env_prod_auto_minify_when_minify_none(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
    env_val: str,
) -> None:
    monkeypatch.setenv("ENV", env_val)
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir, minify=None)
    css = _starlette_get(app, "/static/pywind.css").text
    assert_minified_css(css)
    assert css_inspect.find_rules(css, selector_exact=".bg-slate-50", layer="utilities")
    assert css_inspect.find_rules(css, selector_exact=".text-brand", layer="utilities")


@pytest.mark.framework
@pytest.mark.tier2
def test_asgi_explicit_minify_false_honored_even_in_env_prod(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PROJECT.md:199: explicit minify=False stays unminified even when ENV=prod."""
    monkeypatch.setenv("ENV", "prod")
    app_dir = copy_fixture_to_tmp("fastapi_app")
    mod = _load_fastapi_fixture_module(app_dir)
    pretty = _starlette_get(mod.create_app(app_dir, minify=False), "/static/pywind.css").text
    mini = _starlette_get(mod.create_app(app_dir, minify=True), "/static/pywind.css").text
    assert len(pretty) > len(mini)
    assert "\n" in pretty


@pytest.mark.framework
@pytest.mark.tier2
def test_asgi_head_request_empty_body_with_etag(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir)
    status, headers, body = asgi_raw_request(app, "HEAD", "/static/pywind.css")
    assert status == 200
    assert headers["content-type"].startswith("text/css")
    assert headers.get("etag")
    assert body == b""
    status304, _, body304 = asgi_raw_request(
        app, "HEAD", "/static/pywind.css", headers={"If-None-Match": headers["etag"]}
    )
    assert status304 == 304
    assert body304 == b""


@pytest.mark.framework
@pytest.mark.tier2
@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "OPTIONS"])
def test_asgi_non_get_head_methods_passthrough(copy_fixture_to_tmp, method: str) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir)
    status, _, body = asgi_raw_request(app, method, "/static/pywind.css")
    assert status == 200
    assert body == f"method={method}".encode()


@pytest.mark.framework
@pytest.mark.tier2
def test_asgi_if_none_match_variants(copy_fixture_to_tmp) -> None:
    app_dir = copy_fixture_to_tmp("fastapi_app")
    app = _load_fastapi_fixture_module(app_dir).create_app(app_dir)
    _, headers, _ = asgi_raw_request(app, "GET", "/static/pywind.css")
    etag = headers["etag"]
    assert (
        asgi_raw_request(app, "GET", "/static/pywind.css", headers={"If-None-Match": '"deadbeef"'})[
            0
        ]
        == 200
    )
    assert (
        asgi_raw_request(app, "GET", "/static/pywind.css", headers={"If-None-Match": "*"})[0] == 304
    )
    weak = etag if etag.startswith("W/") else f"W/{etag}"
    assert (
        asgi_raw_request(app, "GET", "/static/pywind.css", headers={"If-None-Match": weak})[0]
        == 304
    )
    listed = f'"old", {etag}'
    assert (
        asgi_raw_request(app, "GET", "/static/pywind.css", headers={"If-None-Match": listed})[0]
        == 304
    )


@pytest.mark.framework
@pytest.mark.tier2
def test_asgi_missing_input_css_raises_error(copy_fixture_to_tmp) -> None:
    from pywind.errors import ConfigError, IntegrationError

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mod = _load_fastapi_fixture_module(app_dir)

    def _build_and_request() -> None:
        app = mod.create_app(app_dir, input_css="styles/missing.css")
        asgi_raw_request(app, "GET", "/static/pywind.css")

    with pytest.raises((IntegrationError, ConfigError, FileNotFoundError)):
        _build_and_request()


@pytest.mark.framework
@pytest.mark.tier2
def test_asgi_lifespan_websocket_passthrough_and_dev_false(copy_fixture_to_tmp) -> None:
    from pywind.asgi import PyWindMiddleware

    seen: list[str] = []

    async def downstream(scope: dict[str, Any], receive: Any, send: Any) -> None:
        seen.append(scope["type"])
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindMiddleware(
        downstream,
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
        dev=False,
    )

    async def _send_scope(scope_type: str) -> None:
        async def recv() -> dict[str, Any]:
            return {"type": f"{scope_type}.connect"}

        async def snd(_msg: dict[str, Any]) -> None:
            return None

        await mw({"type": scope_type}, recv, snd)

    asyncio.run(_send_scope("lifespan"))
    asyncio.run(_send_scope("websocket"))
    assert seen == ["lifespan", "websocket"]

    _, h1, b1 = asgi_raw_request(mw, "GET", "/static/pywind.css")
    tpl = app_dir / "templates" / "index.html"
    tpl.write_text('<div class="bg-pink-500">new</div>', encoding="utf-8")
    bump_mtime(tpl)
    _, h2, b2 = asgi_raw_request(mw, "GET", "/static/pywind.css")
    assert h1["etag"] == h2["etag"]
    assert b1 == b2
    assert b"bg-pink-500" not in b2


# ---------------------------------------------------------------------------
# Feature #25: Generic WSGI PyWindWSGIMiddleware
# ---------------------------------------------------------------------------


@pytest.mark.framework
@pytest.mark.tier1
def test_wsgi_raw_pep3333_serves_css(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")

    def base_app(_environ: dict[str, Any], start_response: Any) -> list[bytes]:
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"downstream"]

    mw = PyWindWSGIMiddleware(
        base_app,
        sources=["templates/**/*.html", "app/**/*.py"],
        input_css="styles/input.css",
        root=app_dir,
    )
    status, headers, body, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css")
    assert status == "200 OK"
    assert headers["content-type"].startswith("text/css")
    assert headers.get("etag")
    assert int(headers["content-length"]) == len(body)
    assert css_inspect.find_rules(
        body.decode("utf-8"), selector_exact=".bg-slate-50", layer="utilities"
    )


@pytest.mark.framework
@pytest.mark.tier1
def test_wsgi_etag_304_not_modified(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda _e, sr: (sr("200 OK", []), [b"ok"])[1],
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
    )
    _, h1, _, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css")
    status, h2, body, _ = wsgi_raw_request(
        mw, "GET", "/static/pywind.css", headers={"If-None-Match": h1["etag"]}
    )
    assert status.startswith("304")
    assert body == b""
    assert h2["etag"] == h1["etag"]


@pytest.mark.framework
@pytest.mark.tier1
def test_wsgi_passthrough_preserves_chunks_headers_and_close(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    closed = 0

    class _ClosableChunks:
        def __init__(self) -> None:
            self._items = [b"chunk1-", b"chunk2"]

        def __iter__(self):
            return iter(self._items)

        def close(self) -> None:
            nonlocal closed
            closed += 1

    def base_app(_environ: dict[str, Any], start_response: Any) -> _ClosableChunks:
        start_response("200 OK", [("Content-Type", "text/plain"), ("X-App", "ok")])
        return _ClosableChunks()

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        base_app, sources=["templates/**/*.html"], input_css="styles/input.css", root=app_dir
    )
    status, headers, body, chunks = wsgi_raw_request(mw, "GET", "/hello")
    assert status == "200 OK"
    assert headers.get("x-app") == "ok"
    assert chunks == [b"chunk1-", b"chunk2"]
    assert body == b"chunk1-chunk2"
    assert closed == 1


@pytest.mark.framework
@pytest.mark.tier1
def test_wsgi_dev_auto_rebuild(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda _e, sr: (sr("200 OK", []), [b"ok"])[1],
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
        dev=True,
    )
    _, h1, b1, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css")
    assert b"bg-rose-700" not in b1
    tpl = app_dir / "templates" / "index.html"
    tpl.write_text('<div class="bg-rose-700">updated</div>', encoding="utf-8")
    bump_mtime(tpl)
    status, h2, b2, _ = wsgi_raw_request(
        mw, "GET", "/static/pywind.css", headers={"If-None-Match": h1["etag"]}
    )
    assert status == "200 OK"
    assert h2["etag"] != h1["etag"]
    assert b"bg-rose-700" in b2


@pytest.mark.framework
@pytest.mark.tier1
def test_wsgi_custom_route_and_minify_true(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda _e, sr: (sr("200 OK", [("Content-Type", "text/plain")]), [b"down"])[1],
        sources=["templates/**/*.html"],
        route="/assets/styles.css",
        input_css="styles/input.css",
        minify=True,
        root=app_dir,
    )
    status, headers, body, _ = wsgi_raw_request(mw, "GET", "/assets/styles.css")
    assert status == "200 OK"
    assert headers["content-type"].startswith("text/css")
    decoded_css = body.decode("utf-8")
    assert_minified_css(decoded_css)
    assert css_inspect.find_rules(decoded_css, selector_exact=".bg-slate-50", layer="utilities")
    assert css_inspect.find_rules(decoded_css, selector_exact=".text-brand", layer="utilities")
    _, _, pass_body, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css")
    assert pass_body == b"down"


@pytest.mark.framework
@pytest.mark.tier2
def test_wsgi_head_returns_headers_empty_body(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda _e, sr: (sr("200 OK", []), [b"down"])[1],
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
    )
    status, headers, body, _ = wsgi_raw_request(mw, "HEAD", "/static/pywind.css")
    assert status == "200 OK"
    assert headers["content-type"].startswith("text/css")
    assert headers.get("etag")
    assert body == b""


@pytest.mark.framework
@pytest.mark.tier2
@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_wsgi_non_get_head_passthrough(copy_fixture_to_tmp, method: str) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda e, sr: (sr("200 OK", []), [e["REQUEST_METHOD"].encode()])[1],
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
    )
    _, _, body, _ = wsgi_raw_request(mw, method, "/static/pywind.css")
    assert body == method.encode()


@pytest.mark.framework
@pytest.mark.tier2
def test_wsgi_env_prod_auto_minify_and_explicit_false(
    copy_fixture_to_tmp,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    monkeypatch.setenv("ENV", "prod")
    app_dir = copy_fixture_to_tmp("fastapi_app")

    def base(_e: dict[str, Any], sr: Any) -> list[bytes]:
        sr("200 OK", [])
        return [b"down"]

    auto_mw = PyWindWSGIMiddleware(
        base,
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        minify=None,
        root=app_dir,
    )
    exp_mw = PyWindWSGIMiddleware(
        base,
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        minify=False,
        root=app_dir,
    )
    _, _, auto_body, _ = wsgi_raw_request(auto_mw, "GET", "/static/pywind.css")
    _, _, exp_body, _ = wsgi_raw_request(exp_mw, "GET", "/static/pywind.css")
    assert len(auto_body) < len(exp_body)


@pytest.mark.framework
@pytest.mark.tier2
def test_wsgi_query_string_and_unmatched_subpath(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda _e, sr: (sr("200 OK", []), [b"down"])[1],
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
    )
    status, headers, _, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css", query_string="v=123")
    assert status == "200 OK"
    assert headers["content-type"].startswith("text/css")
    _, _, sub_body, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css/extra")
    assert sub_body == b"down"


@pytest.mark.framework
@pytest.mark.tier2
def test_wsgi_dev_false_caches_without_rebuild(copy_fixture_to_tmp) -> None:
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")
    mw = PyWindWSGIMiddleware(
        lambda _e, sr: (sr("200 OK", []), [b"down"])[1],
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=app_dir,
        dev=False,
    )
    _, h1, b1, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css")
    tpl = app_dir / "templates" / "index.html"
    tpl.write_text('<div class="bg-pink-500">edited</div>', encoding="utf-8")
    bump_mtime(tpl)
    _, h2, b2, _ = wsgi_raw_request(mw, "GET", "/static/pywind.css")
    assert h1["etag"] == h2["etag"]
    assert b1 == b2
    assert b"bg-pink-500" not in b2


@pytest.mark.framework
@pytest.mark.tier2
def test_wsgi_missing_input_css_raises_error(copy_fixture_to_tmp) -> None:
    from pywind import ConfigError, IntegrationError
    from pywind.wsgi import PyWindWSGIMiddleware

    app_dir = copy_fixture_to_tmp("fastapi_app")

    def _trigger() -> None:
        mw = PyWindWSGIMiddleware(
            lambda _e, sr: (sr("200 OK", []), [b"down"])[1],
            input_css="styles/nope.css",
            root=app_dir,
        )
        wsgi_raw_request(mw, "GET", "/static/pywind.css")

    with pytest.raises((IntegrationError, ConfigError, FileNotFoundError)):
        _trigger()
