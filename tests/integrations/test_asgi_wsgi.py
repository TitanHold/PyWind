"""Integration tests for pure-ASGI and pure-WSGI middlewares."""

from __future__ import annotations

import asyncio
import concurrent.futures
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pywind.asgi import (
    PyWindMiddleware,
    _etag_matches,
    _neutralize_css_comments,
    _neutralize_inline_style_css,
    _parse_if_none_match,
    _read_css_file_safe,
)
from pywind.errors import ConfigError, IntegrationError
from pywind.wsgi import PyWindWSGIMiddleware


def _bump_mtime(path: Path) -> None:
    import os
    import time

    prev = path.stat().st_mtime_ns
    target_ns = max(prev + 50_000_000, time.time_ns() + 50_000_000)
    os.utime(path, ns=(target_ns, target_ns))


def _make_site(
    tmp_path: Path, html: str = '<div class="bg-slate-50 bg-brand text-accent p-4">hi</div>'
) -> Path:
    (tmp_path / "templates").mkdir(parents=True, exist_ok=True)
    (tmp_path / "styles").mkdir(parents=True, exist_ok=True)
    (tmp_path / "templates" / "index.html").write_text(html, encoding="utf-8")
    (tmp_path / "styles" / "input.css").write_text(
        '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
        encoding="utf-8",
    )
    return tmp_path


def _asgi_call(
    app: Any,
    method: str,
    path: str,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    messages: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": headers or [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg: dict[str, Any]) -> None:
        messages.append(msg)

    asyncio.run(app(scope, receive, send))
    start = messages[0]
    hdr_map = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in start["headers"]}
    body = b"".join(msg.get("body", b"") for msg in messages[1:])
    return int(start["status"]), hdr_map, body


def _wsgi_call(
    app: Any,
    method: str,
    path: str,
    *,
    query_string: str = "",
    headers: dict[str, str] | None = None,
) -> tuple[str, dict[str, str], bytes, list[bytes]]:
    captured_status = ""
    captured_headers: list[tuple[str, str]] = []

    def start_response(status: str, resp_headers: list[tuple[str, str]], _exc: Any = None) -> None:
        nonlocal captured_status, captured_headers
        captured_status = status
        captured_headers = list(resp_headers)

    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query_string,
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.multithread": True,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
    }
    for key, value in (headers or {}).items():
        environ[f"HTTP_{key.upper().replace('-', '_')}"] = value

    iterable = app(environ, start_response)
    try:
        chunks = list(iterable)
    finally:
        close = getattr(iterable, "close", None)
        if callable(close):
            close()
    hdr_map = {k.lower(): v for k, v in captured_headers}
    return captured_status, hdr_map, b"".join(chunks), chunks


async def _downstream_asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
    if scope["type"] != "http":
        return
    await send(
        {
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/plain")],
        }
    )
    await send(
        {
            "type": "http.response.body",
            "body": f"{scope['method']}:{scope['path']}".encode(),
            "more_body": False,
        }
    )


def test_lazy_import_isolation_asgi_wsgi() -> None:
    code = (
        "import sys; "
        "import pywind.asgi, pywind.wsgi; "
        "blocked = {'starlette', 'fastapi', 'django', 'flask', 'click', 'fasthtml'}; "
        "loaded = blocked.intersection(sys.modules); "
        "assert not loaded, loaded; "
        "print('ISO_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ISO_OK" in proc.stdout


def test_rfc9110_etag_helpers_and_quoted_commas() -> None:
    tokens = _parse_if_none_match([r'"a,b\"c", W/"xyz",   "plain"  ', ""])
    assert tokens == (r'"a,b\"c"', 'W/"xyz"', '"plain"')
    assert _etag_matches('"a,b"', ['"other", "a,b"'])
    assert _etag_matches('"abc"', ['W/"abc"'])
    assert _etag_matches('W/"abc"', ['"abc"'])
    assert _etag_matches('"abc"', ["*"])
    assert _etag_matches('"abc"', [" * \t "])
    assert not _etag_matches('"abc"', ['"def"', 'w/"abc"'])
    etag = '"abc"'
    for bad_inm in (
        ['*, "other"'],
        ['"other", *'],
        ["*", '"other"'],
        ["*,"],
        [f"{etag}, *"],
        ["*", ""],
        [f"{etag}\r\n"],
        [f"\v{etag}\f"],
        [f"\xa0{etag}\xa0"],
        ["\v*\f"],
        ['"*"'],
    ):
        assert not _etag_matches(etag, bad_inm), bad_inm
    assert _neutralize_inline_style_css("/* </STYLE><ScRiPt>1</script> */") == (
        r"/* <\/STYLE><\/ScRiPt>1<\/script> */"
    )
    with pytest.raises(IntegrationError, match="null"):
        _neutralize_inline_style_css("a\x00b")


def test_neutralize_css_comments_and_safe_reader(tmp_path: Path) -> None:
    untouched_samples = (
        ".a { background: url(https://ex.com/a/*</style>*/b); }",
        ".a { background: URL(https://ex.com/a/*</style>*/b); }",
        r".a { background: \75rl(https://ex.com/a/*</style>*/b); }",
        r".a { background: u\72 l(https://ex.com/a/*</style>*/b); }",
        r".a { background: url(a\)b/*</style>*/c); }",
        r".a \/* </style> */ .b { color: red; }",
        "/* \\*/ </style> */",
        '.a { content: "unclosed\n; } /* </style> */',
    )
    for sample in untouched_samples:
        out, changed = _neutralize_css_comments(sample)
        assert not changed, sample
        assert out == sample

    neutralized_samples = (
        ".a { background: 1url(https://ex.com/a/*</style>*/b); }",
        ".a { background: foo-url(a /*</style>*/); }",
        '.a { background: url( "https://ex.com" ) /* </style> */; }',
        r".a\' { color: red; } /* </style> */",
        r".a\" { color: red; } /* </style> */",
        '.a { content: "x\\\\\\""; } /* </style> */',
        "/* </STYLE\r\n> */",
    )
    for sample in neutralized_samples:
        out, changed = _neutralize_css_comments(sample)
        assert changed, sample
        assert "</style" not in out.lower()
    crlf_out, crlf_changed = _neutralize_css_comments("/* </STYLE\r\n> */")
    assert crlf_changed
    assert crlf_out == r"/* <\/STYLE" + "\n> */"

    with pytest.raises(IntegrationError, match="null"):
        _neutralize_css_comments("/* \x00 </style> */")

    good = tmp_path / "good.css"
    good.write_bytes(b"\xef\xbb\xbfa {\r\n  color: red;\r\n}\r\n")
    assert (
        _read_css_file_safe(good, "good.css", error_prefix="Input CSS") == "a {\n  color: red;\n}\n"
    )

    bad_utf8 = tmp_path / "bad.css"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(IntegrationError, match="could not be read"):
        _read_css_file_safe(bad_utf8, "bad.css", error_prefix="Input CSS")

    with pytest.raises(IntegrationError, match="not found"):
        _read_css_file_safe(tmp_path / "missing.css", "missing.css", error_prefix="Input CSS")
    with pytest.raises(IntegrationError, match="not a regular file"):
        _read_css_file_safe(tmp_path, str(tmp_path), error_prefix="Input CSS")


def test_asgi_validation_errors(tmp_path: Path) -> None:
    _make_site(tmp_path)
    for bad_route in (
        "",
        "static/a.css",
        "//evil.com/a.css",
        '/a"b.css',
        "/a'b.css",
        "/a<b>.css",
        "/a b.css",
        "/a\tb.css",
        "/a\xa0b.css",
        "/a?b=1",
        "/a#b",
        "/a\\b",
        "/a/../b",
        "/a\r\nb",
        "/a\x07b",
    ):
        with pytest.raises(IntegrationError):
            PyWindMiddleware(_downstream_asgi, route=bad_route, root=tmp_path)

    bad_roots: list[Any] = [b"/tmp", 123, "", "bad\x00path"]
    for bad_root in bad_roots:
        with pytest.raises(IntegrationError):
            PyWindMiddleware(_downstream_asgi, root=bad_root)

    bad_sources_list: list[Any] = [
        "templates/**/*.html",
        b"x",
        [""],
        ["ok", "a\x00b"],
        ["templates/\n*.html"],
        42,
    ]
    for bad_sources in bad_sources_list:
        with pytest.raises(IntegrationError):
            PyWindMiddleware(_downstream_asgi, sources=bad_sources, root=tmp_path)

    for traversal_sources in (["../*.html"], ["{..}/outside/*.html"], ["[.][.]/outside/*.html"]):
        with pytest.raises(ConfigError):
            PyWindMiddleware(_downstream_asgi, sources=traversal_sources, root=tmp_path)

    bad_inputs: list[Any] = [123, True, b"a.css", "", "a\x00b"]
    for bad_input in bad_inputs:
        with pytest.raises(IntegrationError):
            PyWindMiddleware(_downstream_asgi, input_css=bad_input, root=tmp_path)

    with pytest.raises(ConfigError):
        PyWindMiddleware(_downstream_asgi, input_css="../escape.css", root=tmp_path)

    bad_theme: Any = "not-a-map"
    with pytest.raises(IntegrationError):
        PyWindMiddleware(_downstream_asgi, theme=bad_theme, root=tmp_path)

    bad_theme_val: Any = {"--k": 1}
    with pytest.raises(IntegrationError):
        PyWindMiddleware(_downstream_asgi, theme=bad_theme_val, root=tmp_path)

    bad_flag: Any = "yes"
    with pytest.raises(IntegrationError):
        PyWindMiddleware(_downstream_asgi, minify=bad_flag, root=tmp_path)

    with pytest.raises(IntegrationError):
        PyWindMiddleware(_downstream_asgi, dev=bad_flag, root=tmp_path)


def test_asgi_protocol_etag_head_methods_dev_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _make_site(tmp_path)
    seen_scopes: list[str] = []

    async def spy(scope: dict[str, Any], receive: Any, send: Any) -> None:
        seen_scopes.append(scope["type"])
        await _downstream_asgi(scope, receive, send)

    mw = PyWindMiddleware(
        spy,
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=root,
        dev=True,
        theme={"--color-accent": "#d97706"},
    )

    async def run_minimal(scope_type: str) -> None:
        async def recv() -> dict[str, Any]:
            return {"type": f"{scope_type}.connect"}

        async def snd(_msg: dict[str, Any]) -> None:
            return None

        await mw({"type": scope_type}, recv, snd)

    asyncio.run(run_minimal("lifespan"))
    asyncio.run(run_minimal("websocket"))
    assert seen_scopes == ["lifespan", "websocket"]

    status, headers, body = _asgi_call(mw, "GET", "/static/pywind.css")
    assert status == 200
    assert headers["content-type"] == "text/css; charset=utf-8"
    assert int(headers["content-length"]) == len(body)
    assert headers["cache-control"] == "no-cache"
    etag = headers["etag"]
    assert b"--color-brand: #0b6680" in body
    assert b"--color-accent: #d97706" in body
    assert mw.asset_url().startswith("/static/pywind.css?v=")

    # Exact, weak, multi-header, quoted-list, and wildcard If-None-Match
    for inm in (
        [(b"if-none-match", etag.encode("ascii"))],
        [(b"if-none-match", f"W/{etag}".encode("ascii"))],
        [(b"if-none-match", b'"other"'), (b"if-none-match", etag.encode("ascii"))],
        [(b"if-none-match", b'"a,b", ' + etag.encode("ascii"))],
        [(b"if-none-match", b"*")],
    ):
        st304, h304, b304 = _asgi_call(mw, "GET", "/static/pywind.css", headers=inm)
        assert st304 == 304
        assert b304 == b""
        assert h304["etag"] == etag

    st_miss, _, _ = _asgi_call(
        mw, "GET", "/static/pywind.css", headers=[(b"if-none-match", b'"deadbeef"')]
    )
    assert st_miss == 200

    st_head, h_head, b_head = _asgi_call(mw, "HEAD", "/static/pywind.css")
    assert st_head == 200
    assert b_head == b""
    assert int(h_head["content-length"]) == len(body)
    assert h_head["etag"] == etag

    for method in ("POST", "PUT", "DELETE", "OPTIONS"):
        st_m, _, b_m = _asgi_call(mw, method, "/static/pywind.css")
        assert st_m == 200
        assert b_m == f"{method}:/static/pywind.css".encode()

    st_other, _, b_other = _asgi_call(mw, "GET", "/page")
    assert st_other == 200
    assert b_other == b"GET:/page"

    # Dev rebuild invalidates old ETag immediately
    tpl = root / "templates" / "index.html"
    tpl.write_text('<div class="bg-emerald-700">updated</div>', encoding="utf-8")
    _bump_mtime(tpl)
    st_new, h_new, b_new = _asgi_call(
        mw, "GET", "/static/pywind.css", headers=[(b"if-none-match", etag.encode("ascii"))]
    )
    assert st_new == 200
    assert h_new["etag"] != etag
    assert b".bg-emerald-700" in b_new

    # ENV=prod auto-minify when minify=None; explicit False stays pretty
    monkeypatch.setenv("ENV", "production")
    mw_auto = PyWindMiddleware(_downstream_asgi, sources=["templates/**/*.html"], root=root)
    mw_pretty = PyWindMiddleware(
        _downstream_asgi, sources=["templates/**/*.html"], root=root, minify=False
    )
    _, _, auto_body = _asgi_call(mw_auto, "GET", "/static/pywind.css")
    _, _, pretty_body = _asgi_call(mw_pretty, "GET", "/static/pywind.css")
    assert len(auto_body) < len(pretty_body)
    assert b"\n" in pretty_body


def test_asgi_dev_false_missing_input_and_concurrency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _make_site(tmp_path)
    monkeypatch.chdir(root)
    mw = PyWindMiddleware(_downstream_asgi, sources=["templates/**/*.html"], dev=False)
    _, h1, b1 = _asgi_call(mw, "GET", "/static/pywind.css")

    tpl = root / "templates" / "index.html"
    tpl.write_text('<div class="bg-pink-500">later</div>', encoding="utf-8")
    _bump_mtime(tpl)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: _asgi_call(mw, "GET", "/static/pywind.css"), range(12)))
    for status, headers, body in results:
        assert status == 200
        assert headers["etag"] == h1["etag"]
        assert body == b1
        assert b"bg-pink-500" not in body

    missing = PyWindMiddleware(_downstream_asgi, input_css="styles/missing.css", root=root)
    with pytest.raises(IntegrationError, match=r"missing\.css"):
        _asgi_call(missing, "GET", "/static/pywind.css")

    bad_utf8 = root / "styles" / "bad_utf8.css"
    bad_utf8.write_bytes(b"\xff\xfe")
    utf8_mw = PyWindMiddleware(_downstream_asgi, input_css="styles/bad_utf8.css", root=root)
    with pytest.raises(IntegrationError, match=r"bad_utf8\.css"):
        _asgi_call(utf8_mw, "GET", "/static/pywind.css")

    import os

    if os.geteuid() != 0:
        unreadable = root / "styles" / "unreadable.css"
        unreadable.write_text('@import "pywind";\n', encoding="utf-8")
        unreadable.chmod(0o000)
        try:
            unreadable_mw = PyWindMiddleware(
                _downstream_asgi, input_css="styles/unreadable.css", root=root
            )
            with pytest.raises(IntegrationError, match=r"unreadable\.css"):
                _asgi_call(unreadable_mw, "GET", "/static/pywind.css")
        finally:
            unreadable.chmod(0o600)


def test_asgi_with_starlette_httpx(tmp_path: Path) -> None:
    httpx = pytest.importorskip("httpx")
    starlette_apps = pytest.importorskip("starlette.applications")
    starlette_resp = pytest.importorskip("starlette.responses")
    starlette_route = pytest.importorskip("starlette.routing")

    root = _make_site(tmp_path, html='<div class="bg-teal-700 text-brand">star</div>')

    async def home(_request: Any) -> Any:
        return starlette_resp.PlainTextResponse("ok", headers={"HX-Trigger": "loaded"})

    app = starlette_apps.Starlette(routes=[starlette_route.Route("/", home)])
    app.add_middleware(
        PyWindMiddleware,
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        root=root,
    )

    async def fetch() -> tuple[Any, Any, Any]:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r_home = await client.get("/")
            r_css = await client.get("/static/pywind.css")
            r_304 = await client.get(
                "/static/pywind.css",
                headers={"If-None-Match": r_css.headers["etag"]},
            )
            return r_home, r_css, r_304

    r_home, r_css, r_304 = asyncio.run(fetch())
    assert r_home.headers["hx-trigger"] == "loaded"
    assert r_css.status_code == 200
    assert ".bg-teal-700" in r_css.text
    assert r_304.status_code == 304


def test_wsgi_protocol_passthrough_close_and_concurrency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _make_site(tmp_path)
    closed = 0

    class _Stream:
        def __init__(self) -> None:
            self._chunks = [b"part1-", b"part2"]

        def __iter__(self) -> Any:
            return iter(self._chunks)

        def close(self) -> None:
            nonlocal closed
            closed += 1

    def downstream(environ: dict[str, Any], start_response: Any) -> Any:
        start_response(
            "200 OK", [("Content-Type", "text/plain"), ("X-Method", environ["REQUEST_METHOD"])]
        )
        if environ["PATH_INFO"] == "/stream":
            return _Stream()
        return [b"down"]

    mw = PyWindWSGIMiddleware(
        downstream,
        sources=["templates/**/*.html"],
        input_css="styles/input.css",
        route="/assets/app.css",
        root=root,
        dev=True,
    )

    st, h, b, _ = _wsgi_call(mw, "GET", "/assets/app.css", query_string="v=9")
    assert st == "200 OK"
    assert h["content-type"] == "text/css; charset=utf-8"
    assert int(h["content-length"]) == len(b)
    assert mw.asset_url().startswith("/assets/app.css?v=")

    st304, h304, b304, _ = _wsgi_call(
        mw, "GET", "/assets/app.css", headers={"If-None-Match": f"W/{h['etag']}"}
    )
    assert st304 == "304 Not Modified"
    assert h304["etag"] == h["etag"]
    assert b304 == b""

    st_head, h_head, b_head, _ = _wsgi_call(mw, "HEAD", "/assets/app.css")
    assert st_head == "200 OK"
    assert b_head == b""
    assert int(h_head["content-length"]) == len(b)

    for method in ("POST", "DELETE"):
        _, hm, bm, _ = _wsgi_call(mw, method, "/assets/app.css")
        assert hm["x-method"] == method
        assert bm == b"down"

    _, _, sub_b, _ = _wsgi_call(mw, "GET", "/assets/app.css/extra")
    assert sub_b == b"down"

    _, _, stream_b, chunks = _wsgi_call(mw, "GET", "/stream")
    assert chunks == [b"part1-", b"part2"]
    assert stream_b == b"part1-part2"
    assert closed == 1

    # Concurrent dev calls remain consistent
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: _wsgi_call(mw, "GET", "/assets/app.css"), range(8)))
    assert all(row[0] == "200 OK" and row[1]["etag"] == h["etag"] for row in outcomes)

    monkeypatch.setenv("ENV", "prod")
    auto_mw = PyWindWSGIMiddleware(downstream, sources=["templates/**/*.html"], root=root)
    pretty_mw = PyWindWSGIMiddleware(
        downstream, sources=["templates/**/*.html"], root=root, minify=False
    )
    _, _, auto_b, _ = _wsgi_call(auto_mw, "GET", "/static/pywind.css")
    _, _, pretty_b, _ = _wsgi_call(pretty_mw, "GET", "/static/pywind.css")
    assert len(auto_b) < len(pretty_b)


def test_asgi_wsgi_permission_fifo_and_passthrough(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import signal

    from pywind.asgi import _AssetStore
    from pywind.errors import CompileError, CSSParseError

    proj = _make_site(tmp_path / "proj")
    outside = tmp_path / "outside.css"
    outside.write_text('@import "pywind";\n', encoding="utf-8")

    def wsgi_downstream(_environ: dict[str, Any], start_response: Any) -> list[bytes]:
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [b"ok"]

    # chmod 0o000 parent directory must map cleanly to IntegrationError everywhere
    if os.geteuid() != 0:
        locked = proj / "locked"
        locked.mkdir()
        locked_css = locked / "app.css"
        locked_css.write_text('@import "pywind";\n', encoding="utf-8")
        locked.chmod(0o000)
        try:
            with pytest.raises(IntegrationError, match="could not be read"):
                _read_css_file_safe(locked_css, "locked/app.css", error_prefix="Input CSS")
            mw_locked = PyWindMiddleware(_downstream_asgi, input_css="locked/app.css", root=proj)
            with pytest.raises(IntegrationError, match="could not be accessed"):
                _asgi_call(mw_locked, "GET", "/static/pywind.css")
            wsgi_locked = PyWindWSGIMiddleware(
                wsgi_downstream, input_css="locked/app.css", root=proj
            )
            with pytest.raises(IntegrationError, match="could not be accessed"):
                _wsgi_call(wsgi_locked, "GET", "/static/pywind.css")
        finally:
            locked.chmod(0o700)

    # Direct FIFO and TOCTOU FIFO swap via _AssetStore._compile_locked() must fail fast (no hang)
    if hasattr(os, "mkfifo") and hasattr(signal, "SIGALRM"):

        def _on_alarm(_signum: int, _frame: Any) -> None:
            raise TimeoutError("SIGALRM timeout reading FIFO")

        prev_handler = signal.signal(signal.SIGALRM, _on_alarm)
        try:
            direct_fifo = proj / "styles" / "direct.fifo"
            os.mkfifo(direct_fifo)
            signal.alarm(2)
            with pytest.raises(IntegrationError, match="not a regular file"):
                _read_css_file_safe(direct_fifo, "direct.fifo", error_prefix="Input CSS")
            signal.alarm(0)

            race_css = proj / "styles" / "race.css"
            race_css.write_text('@import "pywind";\n', encoding="utf-8")
            mw_race = PyWindMiddleware(_downstream_asgi, input_css="styles/race.css", root=proj)
            orig_ensure = _AssetStore.ensure_input_file

            def _swap_to_fifo(self_store: _AssetStore) -> None:
                orig_ensure(self_store)
                race_css.unlink()
                os.mkfifo(race_css)

            monkeypatch.setattr(_AssetStore, "ensure_input_file", _swap_to_fifo)
            signal.alarm(2)
            with pytest.raises(IntegrationError, match="not a regular file"):
                mw_race._store._compile_locked(False)
            signal.alarm(0)
            monkeypatch.undo()
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, prev_handler)

    # Symlink escape after init, CSSParseError, and CompileError pass through unmasked
    swap_css = proj / "styles" / "swap.css"
    swap_css.write_text('@import "pywind";\n', encoding="utf-8")
    mw_sym = PyWindMiddleware(_downstream_asgi, input_css="styles/swap.css", root=proj)
    swap_css.unlink()
    swap_css.symlink_to(outside)
    with pytest.raises(ConfigError):
        _asgi_call(mw_sym, "GET", "/static/pywind.css")

    bad_syn = proj / "styles" / "bad_syn.css"
    bad_syn.write_text(".a { color: ;;;", encoding="utf-8")
    mw_syn = PyWindMiddleware(_downstream_asgi, input_css="styles/bad_syn.css", root=proj)
    with pytest.raises(CSSParseError):
        _asgi_call(mw_syn, "GET", "/static/pywind.css")

    unsafe_url = proj / "styles" / "unsafe_url.css"
    unsafe_url.write_text(
        '@import "pywind";\n.a { background: url("javascript:alert(1)"); }\n',
        encoding="utf-8",
    )
    mw_unsafe = PyWindMiddleware(_downstream_asgi, input_css="styles/unsafe_url.css", root=proj)
    with pytest.raises(CompileError):
        _asgi_call(mw_unsafe, "GET", "/static/pywind.css")


def test_flask_locked_parent_dir_raises_integration_error(tmp_path: Path) -> None:
    import os

    if os.geteuid() == 0:
        pytest.skip("chmod 0o000 is bypassed when running as root")
    flask = pytest.importorskip("flask")
    from pywind.flask import PyWind

    proj = _make_site(tmp_path / "flask_locked_proj")
    locked = proj / "locked"
    locked.mkdir()
    (locked / "app.css").write_text('@import "pywind";\n', encoding="utf-8")
    locked.chmod(0o000)
    try:
        with pytest.raises(IntegrationError, match="could not be accessed"):
            PyWind(input_css="locked/app.css", root=proj).init_app(flask.Flask(__name__))
    finally:
        locked.chmod(0o700)
