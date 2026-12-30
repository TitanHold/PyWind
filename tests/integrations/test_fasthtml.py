"""Integration tests for ``pywind.fasthtml.pywind_headers``."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pywind.errors import ConfigError, IntegrationError
from pywind.fasthtml import _LinkTag, _StyleTag, pywind_headers


def _make_fh_site(tmp_path: Path) -> Path:
    (tmp_path / "styles").mkdir(parents=True, exist_ok=True)
    (tmp_path / "styles" / "input.css").write_text(
        '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
        encoding="utf-8",
    )
    (tmp_path / "main.py").write_text(
        "from pywind import tw, tw_merge\n"
        'CLS = tw_merge("p-2 p-4", "bg-teal-700 text-white bg-brand text-accent")\n'
        'EXTRA = tw("flex items-center")\n'
        'def badge(): return ("span", {"cls": "rounded-full px-3"})\n',
        encoding="utf-8",
    )
    return tmp_path


def test_fasthtml_lazy_import_and_duck_typed_tags(tmp_path: Path) -> None:
    root = _make_fh_site(tmp_path)
    code = (
        "import sys; "
        "sys.modules['fasthtml'] = None; "
        "sys.modules['fasthtml.common'] = None; "
        "from pywind.fasthtml import pywind_headers; "
        "hdrs = pywind_headers('main.py', input_css='styles/input.css'); "
        "assert isinstance(hdrs, tuple) and len(hdrs) == 1; "
        "html = hdrs[0].__html__(); "
        "assert html == hdrs[0].__ft__() == str(hdrs[0]); "
        "assert '<style>' in html and '.bg-teal-700' in html and '--color-brand' in html; "
        "links = pywind_headers('main.py', inline=False, href='/a\"b.css'); "
        "link_html = links[0].__html__(); "
        "assert link_html == links[0].__ft__() == str(links[0]); "
        "assert 'rel=\"stylesheet\"' in link_html and '&quot;' in link_html; "
        "print('FH_DUCK_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "FH_DUCK_OK" in proc.stdout

    assert "StyleTag" in repr(_StyleTag("a{}"))
    assert "LinkTag" in repr(_LinkTag("/a.css"))


def test_fasthtml_installed_app_and_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fh = pytest.importorskip("fasthtml.common")
    root = _make_fh_site(tmp_path)
    monkeypatch.setenv("ENV", "prod")

    hdrs = pywind_headers(
        "main.py",
        input_css="styles/input.css",
        theme={"--color-accent": "#d97706"},
        root=root,
        minify=None,
    )
    pretty = pywind_headers(
        root / "main.py",
        input_css="styles/input.css",
        root=root,
        minify=False,
    )
    mini_html = str(hdrs[0].__html__())
    pretty_html = str(pretty[0].__html__())
    assert len(mini_html) < len(pretty_html)
    assert "--color-accent" in mini_html
    assert ".bg-teal-700" in mini_html
    assert ".rounded-full" in mini_html

    glob_hdrs = pywind_headers("*.py", root=root, inline=True, minify=False)
    assert ".bg-teal-700" in str(glob_hdrs[0].__html__())

    links = pywind_headers("main.py", root=root, inline=False, href="/assets/app.css")
    assert "/assets/app.css" in str(fh.to_xml(links[0]))

    app, rt = fh.fast_app(hdrs=hdrs, key_fname=str(root / ".sesskey"))

    @rt("/")
    def get() -> object:
        return fh.Main("ok", cls="bg-teal-700")

    httpx = pytest.importorskip("httpx")
    import asyncio

    async def fetch() -> str:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return (await client.get("/")).text

    page = asyncio.run(fetch())
    assert "<style>" in page
    assert ".bg-teal-700" in page


def test_fasthtml_breakout_defense_and_validation(tmp_path: Path) -> None:
    root = _make_fh_site(tmp_path)
    evil_css = (
        '@import "pywind";\n'
        "/* </style><script>alert(1)</script> */\n"
        "/*! </STYLE><SCRIPT>x</SCRIPT> */\n"
    )
    (root / "styles" / "evil.css").write_text(evil_css, encoding="utf-8")
    (root / "evil.py").write_text(
        "CLS = \"content-['</style><script>x</script>'] flex\"\n", encoding="utf-8"
    )
    hdrs = pywind_headers("evil.py", input_css="styles/evil.css", root=root, inline=True)
    rendered = str(hdrs[0].__html__()).lower()
    assert "</style><script" not in rendered
    assert rendered.count("</style>") == 1

    bad_bool: Any = "yes"
    bad_src_int: Any = 123
    bad_src_bytes: Any = b"main.py"
    with pytest.raises(IntegrationError):
        pywind_headers(root=root)
    with pytest.raises(IntegrationError):
        pywind_headers("main.py", root=root, inline=bad_bool)
    with pytest.raises(IntegrationError):
        pywind_headers("main.py", root=root, preflight=bad_bool)
    with pytest.raises(IntegrationError):
        pywind_headers(bad_src_int, root=root)
    with pytest.raises(IntegrationError):
        pywind_headers(bad_src_bytes, root=root)
    with pytest.raises(IntegrationError):
        pywind_headers("nonexistent.py", root=root)
    with pytest.raises(IntegrationError, match=r"missing\.css"):
        pywind_headers("main.py", input_css="styles/missing.css", root=root)
    with pytest.raises(ConfigError):
        pywind_headers("../escape.py", root=root)
    with pytest.raises(ConfigError):
        pywind_headers("../templates/*.html", root=root)
    with pytest.raises(IntegrationError):
        pywind_headers("main.py", root=root, inline=False, href="javascript:alert(1)")
    with pytest.raises(IntegrationError):
        pywind_headers("main.py", root=root, inline=False, href="")
    with pytest.raises(IntegrationError):
        pywind_headers("main.py", root=root, inline=False, href="data:text/css,body{}")
    for bad_href in (" /static/a.css", "/static/a.css ", " //evil.com/x.css"):
        with pytest.raises(IntegrationError, match="whitespace"):
            pywind_headers("main.py", root=root, inline=False, href=bad_href)
    with pytest.raises(IntegrationError):
        pywind_headers("bad\x00.py", root=root)
    with pytest.raises(ConfigError):
        pywind_headers("/etc/passwd", root=root)

    # Non-comment breakout payload in CSS declaration must still fail closed.
    (root / "styles" / "decl_evil.css").write_text(
        '@import "pywind";\n.x::after { content: "</style><script>1</script>"; }\n',
        encoding="utf-8",
    )
    from pywind.errors import CompileError

    with pytest.raises(CompileError):
        pywind_headers("main.py", input_css="styles/decl_evil.css", root=root, inline=True)

    # Duck-typed fallback helpers behave consistently in-process as well.
    style_tag = _StyleTag(".a{}")
    assert style_tag.__html__() == style_tag.__ft__() == str(style_tag) == "<style>.a{}</style>"
    link_tag = _LinkTag('/a"b.css')
    assert link_tag.__html__() == link_tag.__ft__() == str(link_tag)
    assert "&quot;" in link_tag.__html__()


def test_fasthtml_compiler_contract_globs_and_coverage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64
    import json

    from pywind.errors import CompileError, CSSParseError

    root = _make_fh_site(tmp_path)
    (root / "templates").mkdir(exist_ok=True)
    (root / "templates" / "page.html").write_text(
        '<div class="text-purple-600">rel</div>', encoding="utf-8"
    )
    (root / "styles" / "rel.css").write_text(
        '@import "pywind";\n@source "../templates/**/*.html";\n/* </style> */\n',
        encoding="utf-8",
    )
    rel_html = str(pywind_headers(input_css="styles/rel.css", root=root, inline=True)[0].__html__())
    assert ".text-purple-600" in rel_html
    assert rel_html.lower().count("</style>") == 1

    # @import "pywind" source(none) + breakout comment must still suppress caller *sources.
    (root / "styles" / "none.css").write_text(
        '@import "pywind" source(none);\n/* </style><script>alert(1)</script> */\n',
        encoding="utf-8",
    )
    none_html = str(
        pywind_headers("main.py", input_css="styles/none.css", root=root, inline=True)[0].__html__()
    )
    assert ".bg-teal-700" not in none_html

    # Inline sourcemap keeps real relative file path in Source Map v3 sources.
    (root / "styles" / "sm.css").write_text('@import "pywind";\n/* </style> */\n', encoding="utf-8")
    sm_html = str(
        pywind_headers(
            "main.py", input_css="styles/sm.css", root=root, inline=True, sourcemap="inline"
        )[0].__html__()
    )
    b64 = sm_html.split("data:application/json;charset=utf-8;base64,", 1)[1].split(" ", 1)[0]
    smap = json.loads(base64.b64decode(b64).decode("utf-8"))
    assert smap["sources"] == ["styles/sm.css"]

    # CSS syntax errors (including unclosed string) preserve real input file path.
    (root / "styles" / "bad.css").write_text(
        '@import "pywind";\n/* </style> */\n.a { color: ;;;\n', encoding="utf-8"
    )
    with pytest.raises(CSSParseError, match=r"styles/bad\.css"):
        pywind_headers("main.py", input_css="styles/bad.css", root=root, inline=True)

    (root / "styles" / "unclosed.css").write_text(
        '.a { content: "unclosed\n; } /* </style> */', encoding="utf-8"
    )
    with pytest.raises(CSSParseError, match=r"styles/unclosed\.css"):
        pywind_headers("main.py", input_css="styles/unclosed.css", root=root, inline=True)

    # Unquoted/escaped url() and escaped /* must fail closed via CompileError.
    for idx, css_body in enumerate(
        (
            '@import "pywind";\n.a { background: url(https://ex.com/a/*</style>*/b); }\n',
            '@import "pywind";\n.a { background: url(a\\)b/*</style>*/c); }\n',
            '@import "pywind";\n.a { background: \\75rl(https://ex.com/a/*</style>*/b); }\n',
            '@import "pywind";\n.a \\/* </style> */ .b { color: red; }\n',
        )
    ):
        css_file = root / "styles" / f"fail_{idx}.css"
        css_file.write_text(css_body, encoding="utf-8")
        with pytest.raises(CompileError):
            pywind_headers("main.py", input_css=f"styles/fail_{idx}.css", root=root, inline=True)

    # Escaped quotes outside strings must not confuse comment neutralization.
    for idx, css_body in enumerate(
        (
            '@import "pywind";\n.a\\\' { color: red; } /* </style> */\n',
            '@import "pywind";\n.a\\" { color: red; } /* </style> */\n',
        )
    ):
        css_file = root / "styles" / f"esc_{idx}.css"
        css_file.write_text(css_body, encoding="utf-8")
        rendered_esc = str(
            pywind_headers("main.py", input_css=f"styles/esc_{idx}.css", root=root, inline=True)[
                0
            ].__html__()
        ).lower()
        assert rendered_esc.count("</style>") == 1

    # Null byte in CSS comment raises IntegrationError.
    (root / "styles" / "nul.css").write_text(
        '@import "pywind";\n/* \x00 </style> */\n', encoding="utf-8"
    )
    with pytest.raises(IntegrationError, match="null"):
        pywind_headers("main.py", input_css="styles/nul.css", root=root, inline=True)

    # External sourcemap modes are suppressed when inline=True (no dangling sourceMappingURL).
    for ext_sm in (True, Path("maps/out.css.map")):
        with_input = str(
            pywind_headers(
                "main.py", input_css="styles/input.css", root=root, inline=True, sourcemap=ext_sm
            )[0].__html__()
        )
        without_input = str(
            pywind_headers("main.py", root=root, inline=True, sourcemap=ext_sm)[0].__html__()
        )
        assert "sourceMappingURL" not in with_input
        assert "sourceMappingURL" not in without_input

    # Unsafe Path sourcemaps must still raise ConfigError even when inline=True suppresses emission.
    sym_root = _make_fh_site(tmp_path / "sym_proj")
    outside_dir = tmp_path / "outside_sm"
    outside_dir.mkdir(exist_ok=True)
    (sym_root / "evil_sym").symlink_to(outside_dir)
    for bad_sm_path in (
        Path("../evil.map"),
        Path("/etc/evil.map"),
        Path("evil_sym/out.map"),
        Path("maps/a\x00b.map"),
    ):
        with pytest.raises(ConfigError):
            pywind_headers(
                "main.py",
                input_css="styles/input.css",
                root=sym_root,
                inline=True,
                sourcemap=bad_sm_path,
            )
        with pytest.raises(ConfigError):
            pywind_headers(
                "main.py",
                root=sym_root,
                inline=True,
                sourcemap=bad_sm_path,
            )

    # Invalid sourcemap mode fails fast like compile_file().
    bad_sm: Any = "bogus"
    with pytest.raises(CompileError, match="sourcemap"):
        pywind_headers("main.py", input_css="styles/input.css", root=root, sourcemap=bad_sm)

    # Unreadable/invalid UTF-8 and directory input_css raise IntegrationError.
    bad_utf8 = root / "styles" / "utf8.css"
    bad_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(IntegrationError, match="could not be read"):
        pywind_headers("main.py", input_css="styles/utf8.css", root=root)
    with pytest.raises(IntegrationError, match="not a regular file"):
        pywind_headers("main.py", input_css="styles", root=root)

    # Glob traversal parity for inline=True and inline=False, plus control chars.
    for bad_glob in (
        "{..}/outside/*.py",
        "[.][.]/outside/*.py",
        "styles/{,/abs}/*.py",
        "C:*.py",
        "styles/{a,..}/*.py",
        "{../outside,templates}/*.py",
    ):
        for inline_flag in (True, False):
            with pytest.raises(ConfigError):
                pywind_headers(bad_glob, root=root, inline=inline_flag)

    with pytest.raises(IntegrationError):
        pywind_headers("templates/\n*.py", root=root)

    class _BytesPath:
        def __fspath__(self) -> bytes:
            return b"main.py"

    bytes_path_arg: Any = _BytesPath()
    with pytest.raises(IntegrationError, match="bytes"):
        pywind_headers(bytes_path_arg, root=root)

    # In-process fallback tags when fasthtml.common cannot be imported.
    monkeypatch.setitem(sys.modules, "fasthtml.common", None)
    style_fb = pywind_headers("main.py", root=root, inline=True)
    link_fb = pywind_headers("main.py", root=root, inline=False, href="/app.css")
    assert isinstance(style_fb[0], _StyleTag)
    assert isinstance(link_fb[0], _LinkTag)


def test_fasthtml_locked_source_parent_dir_raises_integration_error(tmp_path: Path) -> None:
    import os

    if os.geteuid() == 0:
        pytest.skip("chmod 0o000 is bypassed when running as root")
    root = _make_fh_site(tmp_path)
    locked = root / "locked"
    locked.mkdir()
    (locked / "view.py").write_text('CLS = "flex"\n', encoding="utf-8")
    locked.chmod(0o000)
    try:
        for inline_flag in (True, False):
            with pytest.raises(IntegrationError, match="could not be accessed"):
                pywind_headers("locked/view.py", root=root, inline=inline_flag)
    finally:
        locked.chmod(0o700)
