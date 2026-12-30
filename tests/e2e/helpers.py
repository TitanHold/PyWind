"""Shared opaque-box subprocess, fixture, packaging, and ASGI/WSGI helpers for E2E tests."""

from __future__ import annotations

import asyncio
import contextlib
import email.parser
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import wsgiref.util
import zipfile
from collections.abc import Callable, Mapping, Sequence
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import css_inspect

E2E_DIR = Path(__file__).resolve().parent
REPO_ROOT = E2E_DIR.parent.parent
FIXTURES_DIR = E2E_DIR / "fixtures"

_EXTRA_MARKER_RE = re.compile(r"""(?:^|;\s*|\band\s+)extra\s*==\s*['"]([^'"]+)['"]""")
_SOURCEMAP_COMMENT_RE = re.compile(r"/\*#\s*sourceMappingURL=[^\s*]+\s*\*/")
_TRAILING_SOURCEMAP_RE = re.compile(r"/\*#\s*sourceMappingURL=[^\s*]+\s*\*/\Z")
_TRAILING_SEMI_RE = re.compile(r";\s*\}")
_EMPTY_CUSTOM_PROP_RE = re.compile(r"(?<=[;{])--[A-Za-z0-9_-]+:\s(?=[;}])")
_UNMINIFIED_WS_RE = re.compile(r"\{\s|\s\{|\s\}|\}\s|;\s|\s;|:\s")
_DECL_SPACE_BEFORE_COLON_RE = re.compile(r"(?<=[;{])[A-Za-z0-9_-]+\s+:(?=[^{};]*[;}])")
_SELECTOR_COMMA_WS_RE = re.compile(r",\s|\s,")


def copy_fixture(name: str, dest: Path) -> Path:
    """Copy ``tests/e2e/fixtures/<name>`` into ``dest`` without mutating the repository."""
    src = FIXTURES_DIR / name
    if not src.is_dir():
        raise FileNotFoundError(f"E2E fixture directory not found: {src}")
    target = dest / name
    shutil.copytree(
        src,
        target,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pywind_cache", ".sesskey"),
    )
    return target


def find_pywind_cli() -> Path:
    """Locate the installed ``pywind`` console script; fail honestly if absent."""
    venv_candidate = Path(sys.executable).parent / "pywind"
    if venv_candidate.is_file():
        return venv_candidate
    found = shutil.which("pywind")
    if found is not None:
        return Path(found)
    raise AssertionError(
        "Installed `pywind` CLI executable not found next to sys.executable or on PATH"
    )


def run_cli(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    """Run the ``pywind`` CLI executable in a fresh subprocess."""
    exe = find_pywind_cli()
    merged_env = os.environ.copy() if env is None else dict(env)
    return subprocess.run(
        [str(exe), *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def run_python_subprocess(
    code: str,
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    executable: str | Path | None = None,
    extra_args: Sequence[str] = (),
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    """Execute Python code in an isolated subprocess."""
    python_exe = str(sys.executable if executable is None else executable)
    merged_env = os.environ.copy() if env is None else dict(env)
    return subprocess.run(
        [python_exe, *extra_args, "-c", code],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def bump_mtime(path: Path, seconds: float = 2.0) -> None:
    """Advance ``path`` timestamps so coarse filesystems reliably trigger cache invalidation."""
    stat = path.stat()
    target = max(time.time(), stat.st_mtime) + seconds
    os.utime(path, (target, target))


def wait_for_text(path: Path, needle: str, *, timeout: float = 8.0) -> str:
    """Poll ``path`` until it exists and contains ``needle`` or fail with a clear timeout."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if needle in text:
                return text
        time.sleep(0.05)
    if path.is_file():
        existing = path.read_text(encoding="utf-8")
        detail = f"got {len(existing)} bytes"
    else:
        detail = "file is <missing>"
    raise AssertionError(f"Timed out waiting for {needle!r} in {path}; {detail}")


def stop_watcher(proc: subprocess.Popen[str], *, timeout: float = 5.0) -> tuple[int, str, str]:
    """Terminate a watcher subprocess cleanly on SIGINT, killing and reaping if it hangs."""
    if proc.poll() is None:
        with contextlib.suppress(ProcessLookupError):
            proc.send_signal(signal.SIGINT)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate(timeout=timeout)
        raise AssertionError("Watcher did not terminate promptly on SIGINT") from None
    return proc.returncode, stdout, stderr


def _strip_minified_comment_newlines(css: str) -> str:
    """Strip leading non-empty banners, one trailing sourcemap, and their single newlines."""
    pos = 0
    n = len(css)
    while css.startswith("/*!", pos):
        end = css.find("*/", pos + 3)
        if end == -1:
            break
        inner = css[pos + 3 : end]
        pos = end + 2
        if inner.strip():
            if css[pos : pos + 2] == "\r\n":
                pos += 2
            elif pos < n and css[pos] == "\n":
                pos += 1
    body = css[pos:]
    if body.endswith("\r\n"):
        body = body[:-2]
    elif body.endswith("\n"):
        body = body[:-1]
    match = _TRAILING_SOURCEMAP_RE.search(body)
    if match is not None:
        prefix = body[: match.start()]
        if css_inspect.check_brace_balance(prefix)[0]:
            body = prefix
            if body.endswith("\r\n"):
                body = body[:-2]
            elif body.endswith("\n"):
                body = body[:-1]
    return body


def assert_minified_css(css: str, *, unminified_css: str | None = None) -> None:
    """Verify CSS is genuinely minified rather than merely lacking blank lines."""
    ok, err = css_inspect.check_brace_balance(css)
    assert ok is True, err
    assert css.strip(), "Expected non-empty minified CSS"
    comments = css_inspect.extract_comments(css)
    unexpected_comments = [
        c for c in comments if not (c.startswith("/*!") or _SOURCEMAP_COMMENT_RE.fullmatch(c))
    ]
    assert unexpected_comments == [], (
        f"Minified CSS retained non-important comments: {unexpected_comments[:3]}"
    )
    body = _strip_minified_comment_newlines(css)
    masked = css_inspect.mask_comments_and_strings(body, consume_comment_newline=False)
    assert masked.strip(), "Expected non-empty CSS declarations after stripping comments"
    assert masked == masked.strip(), "Minified CSS retained leading or trailing whitespace"
    assert "{" in masked, "Expected at least one CSS rule block in minified CSS"
    assert "}" in masked, "Expected at least one CSS rule block in minified CSS"
    rules = css_inspect.find_rules(css)
    assert rules, "Expected at least one CSS style rule block in minified CSS"
    for _wrappers, block in rules:
        masked_header = css_inspect.mask_comments_and_strings(block.header)
        assert _SELECTOR_COMMA_WS_RE.search(masked_header) is None, (
            f"Minified CSS selector retained unminified comma whitespace in {block.header!r}"
        )
    assert _TRAILING_SEMI_RE.search(masked) is None, (
        "Minified CSS retained trailing semicolon before '}'"
    )
    assert "\r" not in masked, (
        f"Expected single-line minified CSS, got {len(masked.splitlines())} lines"
    )
    assert "\n" not in masked, (
        f"Expected single-line minified CSS, got {len(masked.splitlines())} lines"
    )
    ws_text = _EMPTY_CUSTOM_PROP_RE.sub(lambda m: m.group(0)[:-1], masked)
    ws_match = _UNMINIFIED_WS_RE.search(ws_text)
    assert ws_match is None, f"Minified CSS retained unminified whitespace {ws_match.group(0)!r}"
    decl_colon_match = _DECL_SPACE_BEFORE_COLON_RE.search(ws_text)
    assert decl_colon_match is None, (
        f"Minified CSS retained whitespace before ':' in {decl_colon_match.group(0)!r}"
    )
    if unminified_css is not None:
        assert len(css) < len(unminified_css), (
            f"Expected minified CSS ({len(css)} B) < unminified ({len(unminified_css)} B)"
        )


def asgi_raw_request(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    query_string: bytes = b"",
) -> tuple[int, dict[str, str], bytes]:
    """Send a single HTTP request through an ASGI 3.0 callable using pure stdlib."""
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()
    ]
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": query_string,
        "root_path": "",
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    sent_request = False
    status_code = 0
    resp_headers: dict[str, str] = {}
    body = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status_code
        msg_type = message["type"]
        if msg_type == "http.response.start":
            status_code = int(message["status"])
            for name, val in message.get("headers", ()):
                resp_headers[name.decode("latin-1").lower()] = val.decode("latin-1")
        elif msg_type == "http.response.body":
            body.extend(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    return status_code, resp_headers, bytes(body)


def wsgi_raw_request(
    app: Any,
    method: str,
    path: str,
    *,
    headers: Mapping[str, str] | None = None,
    query_string: str = "",
) -> tuple[str, dict[str, str], bytes, list[bytes]]:
    """Send a PEP 3333 WSGI request and call ``close()`` on the returned iterable."""
    environ: dict[str, Any] = {}
    wsgiref.util.setup_testing_defaults(environ)
    environ["REQUEST_METHOD"] = method.upper()
    environ["PATH_INFO"] = path
    environ["QUERY_STRING"] = query_string
    environ["wsgi.input"] = io.BytesIO(b"")
    for key, value in (headers or {}).items():
        norm = key.upper().replace("-", "_")
        if norm in ("CONTENT_TYPE", "CONTENT_LENGTH"):
            environ[norm] = value
        else:
            environ[f"HTTP_{norm}"] = value

    captured_status = ""
    captured_headers: dict[str, str] = {}

    def start_response(
        status: str,
        response_headers: list[tuple[str, str]],
        exc_info: Any = None,
    ) -> Callable[[bytes], Any]:
        nonlocal captured_status
        captured_status = status
        captured_headers.clear()
        for name, val in response_headers:
            captured_headers[name.lower()] = val
        return lambda _data: None

    result = app(environ, start_response)
    try:
        chunks = list(result)
    finally:
        close = getattr(result, "close", None)
        if callable(close):
            close()
    return captured_status, captured_headers, b"".join(chunks), chunks


def build_wheel_and_sdist(dist_dir: Path) -> tuple[Path, Path]:
    """Build wheel and sdist for ``REPO_ROOT`` into ``dist_dir`` without mutating the repo."""
    dist_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "build", "--outdir", str(dist_dir)]
    import importlib.util

    if importlib.util.find_spec("hatchling") is not None:
        cmd.append("--no-isolation")
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=120.0,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"python -m build failed (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise AssertionError(f"Expected 1 wheel and 1 sdist in {dist_dir}, got {wheels=} {sdists=}")
    return wheels[0], sdists[0]


def parse_wheel_metadata(wheel_path: Path) -> email.message.Message:
    """Read and parse ``*.dist-info/METADATA`` from a built wheel ZIP archive."""
    with zipfile.ZipFile(wheel_path, "r") as zf:
        meta_names = [n for n in zf.namelist() if n.endswith(".dist-info/METADATA")]
        if len(meta_names) != 1:
            raise AssertionError(f"Expected 1 METADATA in wheel, found {meta_names}")
        raw = zf.read(meta_names[0]).decode("utf-8")
    return email.parser.Parser().parsestr(raw)


def parse_extra_from_req(req: str) -> str | None:
    """Return the PEP 508 extra name for simple or compound ``extra == ...`` markers."""
    if ";" not in req:
        return None
    marker = req.split(";", 1)[1].strip()
    match = _EXTRA_MARKER_RE.search(marker)
    return match.group(1) if match else None


class _LinkHrefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "link":
            attr_map = {k.lower(): v for k, v in attrs}
            rel_tokens = (attr_map.get("rel") or "").lower().split()
            if "stylesheet" in rel_tokens and attr_map.get("href"):
                self.hrefs.append(attr_map["href"] or "")


class _StyleContentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._in_style = False
        self._chunks: list[str] = []
        self.styles: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "style":
            self._in_style = True
            self._chunks = []

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style" and self._in_style:
            self.styles.append("".join(self._chunks))
            self._in_style = False
            self._chunks = []


def extract_link_hrefs(html: str) -> list[str]:
    """Return ``href`` values for ``<link rel='stylesheet'>`` tags in ``html``."""
    parser = _LinkHrefParser()
    parser.feed(html)
    return parser.hrefs


def extract_style_contents(html: str) -> list[str]:
    """Return raw text contents of all ``<style ...>...</style>`` tags in ``html``."""
    parser = _StyleContentParser()
    parser.feed(html)
    return parser.styles
