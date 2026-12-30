"""Subprocess-isolated integration tests for ``pywind.django``."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run_py(
    code: str, *, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=cwd,
        env=merged,
        capture_output=True,
        text=True,
        timeout=45.0,
        check=False,
    )


def _create_django_project(root: Path, settings_body: str) -> Path:
    (root / "proj").mkdir(parents=True, exist_ok=True)
    (root / "proj" / "__init__.py").write_text("", encoding="utf-8")
    (root / "proj" / "settings.py").write_text(settings_body, encoding="utf-8")
    (root / "app" / "templates" / "app").mkdir(parents=True, exist_ok=True)
    (root / "app" / "__init__.py").write_text("", encoding="utf-8")
    (root / "app" / "forms.py").write_text(
        'ATTRS = {"class": "rounded-lg border-slate-300 focus:border-teal-600"}\n',
        encoding="utf-8",
    )
    (root / "app" / "templates" / "app" / "home.html").write_text(
        "{% load pywind %}<!doctype html><html><head>{% pywind_css %}</head>"
        '<body class="bg-brand text-white">Hello</body></html>\n',
        encoding="utf-8",
    )
    (root / "styles").mkdir(parents=True, exist_ok=True)
    (root / "styles" / "app.css").write_text(
        '@import "pywind";\n@theme { --color-brand: #0b6680; }\n',
        encoding="utf-8",
    )
    (root / "proj" / "urls.py").write_text(
        "from django.http import HttpResponse\n"
        "from django.template import loader\n"
        "from django.urls import path\n"
        "def home(request):\n"
        "    return HttpResponse(loader.get_template('app/home.html').render({}, request))\n"
        "urlpatterns = [path('', home)]\n",
        encoding="utf-8",
    )
    return root


def _base_settings(extra: str) -> str:
    return (
        "from pathlib import Path\n"
        "BASE_DIR = Path(__file__).resolve().parent.parent\n"
        "SECRET_KEY = 'integration-test-only'\n"
        "DEBUG = False\n"
        "ALLOWED_HOSTS = ['*']\n"
        "INSTALLED_APPS = ['django.contrib.staticfiles', 'pywind.django', 'app']\n"
        "ROOT_URLCONF = 'proj.urls'\n"
        "TEMPLATES = [{'BACKEND': 'django.template.backends.django.DjangoTemplates',"
        " 'DIRS': [], 'APP_DIRS': True, 'OPTIONS': {'context_processors': []}}]\n"
        "STATIC_URL = '/static/'\n"
        "STATIC_ROOT = BASE_DIR / 'staticfiles'\n"
        "STATICFILES_FINDERS = [\n"
        "    'django.contrib.staticfiles.finders.FileSystemFinder',\n"
        "    'django.contrib.staticfiles.finders.AppDirectoriesFinder',\n"
        "]\n" + extra
    )


def test_django_lazy_import_without_django() -> None:
    code = (
        "import sys\n"
        "sys.modules['django'] = None\n"
        "sys.modules['django.conf'] = None\n"
        "sys.modules['django.apps'] = None\n"
        "sys.modules['django.contrib'] = None\n"
        "sys.modules['django.contrib.staticfiles'] = None\n"
        "sys.modules['django.contrib.staticfiles.finders'] = None\n"
        "sys.modules['django.template'] = None\n"
        "import pywind.django, pywind.django.compiler\n"
        "from pywind.errors import IntegrationError\n"
        "try:\n"
        "    import pywind.django.apps\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError for apps')\n"
        "try:\n"
        "    import pywind.django.storage\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError for storage')\n"
        "try:\n"
        "    import pywind.django.templatetags.pywind\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError for templatetags')\n"
        "try:\n"
        "    pywind.django.compiler.get_pywind_settings()\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError for get_pywind_settings')\n"
        "print('DJANGO_LAZY_OK')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "DJANGO_LAZY_OK" in proc.stdout


def test_django_static_manifest_finder_and_sourcemap(tmp_path: Path) -> None:
    pytest.importorskip("django")
    root = _create_django_project(
        tmp_path,
        _base_settings(
            "STORAGES = {\n"
            "  'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},\n"
            "  'staticfiles': {\n"
            "    'BACKEND': 'django.contrib.staticfiles.storage.ManifestStaticFilesStorage'\n"
            "  },\n"
            "}\n"
            "PYWIND = {\n"
            "  'INPUT': BASE_DIR / 'styles/app.css',\n"
            "  'OUTPUT': 'css/pywind.css',\n"
            "  'SOURCES': ['*/templates/**/*.html', '*/forms.py'],\n"
            "  'MINIFY': None,\n"
            "  'SOURCEMAP': True,\n"
            "}\n"
        ),
    )
    code = (
        "import json, django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.apps import apps\n"
        "from django.conf import settings\n"
        "from django.contrib.staticfiles import finders\n"
        "from django.core.management import call_command\n"
        "from django.test import Client\n"
        "from django.template import Template, Context\n"
        "apps.get_app_config('pywind_django').ready()\n"
        "assert isinstance(settings.STATICFILES_FINDERS, tuple)\n"
        "assert settings.STATICFILES_FINDERS.count('pywind.django.storage.PyWindFinder') == 1\n"
        "found = finders.find('css/pywind.css')\n"
        "assert found and Path(found).is_file()\n"
        "assert finders.find('css/pywind.css', find_all=True)\n"
        "assert finders.find('does-not-exist.css') is None\n"
        "entries = []\n"
        "for f in finders.get_finders():\n"
        "    entries.extend(f.list(['*.map']))\n"
        "names = [name for name, _ in entries]\n"
        "assert 'css/pywind.css' in names\n"
        "assert 'css/pywind.css.map' not in names\n"
        "call_command('collectstatic', interactive=False, verbosity=0)\n"
        "manifest = json.loads(Path('staticfiles/staticfiles.json').read_text(encoding='utf-8'))\n"
        "hashed = manifest['paths']['css/pywind.css']\n"
        "assert hashed != 'css/pywind.css'\n"
        "assert Path('staticfiles/css/pywind.css.map').is_file()\n"
        "css_text = Path('staticfiles', hashed).read_text(encoding='utf-8')\n"
        "assert '.bg-brand' in css_text and 'border-teal-600' in css_text\n"
        "html = Client().get('/').content.decode('utf-8')\n"
        "assert hashed in html\n"
        "tpl = Template('{% load pywind %}{% pywind_css inline=True %}')\n"
        "inline_html = tpl.render(Context())\n"
        "assert '<style>' in inline_html and '.bg-brand' in inline_html\n"
        "print('DJANGO_MANIFEST_OK')\n"
    )
    proc = _run_py(
        code,
        cwd=root,
        env={"DJANGO_SETTINGS_MODULE": "proj.settings", "ENV": "prod"},
    )
    assert proc.returncode == 0, proc.stderr
    assert "DJANGO_MANIFEST_OK" in proc.stdout


def test_django_str_vs_path_and_custom_sourcemap(tmp_path: Path) -> None:
    pytest.importorskip("django")
    p_dir = _create_django_project(
        tmp_path / "p",
        _base_settings(
            "STORAGES = {\n"
            "  'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},\n"
            "  'staticfiles': {\n"
            "    'BACKEND': 'django.contrib.staticfiles.storage.ManifestStaticFilesStorage'\n"
            "  },\n"
            "}\n"
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/out.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': Path('maps/out.css.map')}\n"
        ),
    )
    s_dir = _create_django_project(
        tmp_path / "s",
        _base_settings(
            "PYWIND = {'INPUT': str(BASE_DIR / 'styles/app.css'), 'OUTPUT': 'css/out.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': 'maps/out.css.map'}\n"
        ),
    )
    manifest_code = (
        "import json, django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.core.management import call_command\n"
        "call_command('collectstatic', interactive=False, verbosity=0)\n"
        "manifest = json.loads(Path('staticfiles/staticfiles.json').read_text(encoding='utf-8'))\n"
        "hashed_css = manifest['paths']['css/out.css']\n"
        "hashed_map = manifest['paths']['maps/out.css.map']\n"
        "assert Path('staticfiles', hashed_map).is_file()\n"
        "css_text = Path('staticfiles', hashed_css).read_text(encoding='utf-8')\n"
        "expected_map_name = Path(hashed_map).name\n"
        "assert f'/*# sourceMappingURL=../maps/{expected_map_name} */' in css_text or "
        "'/*# sourceMappingURL=../maps/out.css.map */' in css_text, css_text[-200:]\n"
        "map_data = json.loads(Path('staticfiles/maps/out.css.map').read_text(encoding='utf-8'))\n"
        "assert map_data['file'] == 'out.css'\n"
        "assert Path('staticfiles/css/out.css').read_text(encoding='utf-8').rstrip().endswith("
        "'/*# sourceMappingURL=../maps/out.css.map */')\n"
        "print('MANIFEST_MAP_OK')\n"
    )
    plain_code = (
        "import hashlib, json, django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.core.management import call_command\n"
        "call_command('collectstatic', interactive=False, verbosity=0)\n"
        "assert Path('staticfiles/maps/out.css.map').is_file()\n"
        "css_text = Path('staticfiles/css/out.css').read_text(encoding='utf-8')\n"
        "assert '/*# sourceMappingURL=../maps/out.css.map */' in css_text, css_text[-200:]\n"
        "map_data = json.loads(Path('staticfiles/maps/out.css.map').read_text(encoding='utf-8'))\n"
        "assert map_data['file'] == 'out.css'\n"
        "print(hashlib.sha256(Path('staticfiles/css/out.css').read_bytes()).hexdigest())\n"
    )
    r1 = _run_py(manifest_code, cwd=p_dir, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    r2 = _run_py(plain_code, cwd=s_dir, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    assert r1.returncode == 0, r1.stderr
    assert r2.returncode == 0, r2.stderr
    assert "MANIFEST_MAP_OK" in r1.stdout

    # Same digest between Path and str SOURCEMAP under plain storage
    p_plain_dir = _create_django_project(
        tmp_path / "pp",
        _base_settings(
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/out.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': Path('maps/out.css.map')}\n"
        ),
    )
    r1_plain = _run_py(plain_code, cwd=p_plain_dir, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    assert r1_plain.returncode == 0, r1_plain.stderr
    assert r1_plain.stdout.strip() == r2.stdout.strip()

    # Subdirectory map, root-level CSS output, and symlinked root/maps -> root/real/deep
    sub_dir = _create_django_project(
        tmp_path / "sub",
        _base_settings(
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/out.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': 'css/sub/custom.map'}\n"
        ),
    )
    r_sub = _run_py(
        "import json, django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from pywind.django.compiler import compile_django_css\n"
        "res = compile_django_css(output_dir=Path('staticfiles'))\n"
        "assert '/*# sourceMappingURL=sub/custom.map */' in res.css\n"
        "assert json.loads(res.source_map)['file'] == 'out.css'\n"
        "assert res.stats.raw_bytes == len(res.css.encode('utf-8'))\n"
        "print('SUB_OK')\n",
        cwd=sub_dir,
        env={"DJANGO_SETTINGS_MODULE": "proj.settings"},
    )
    assert r_sub.returncode == 0, r_sub.stderr
    assert "SUB_OK" in r_sub.stdout

    root_out_dir = _create_django_project(
        tmp_path / "rootout",
        _base_settings(
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'out.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': 'maps/out.css.map'}\n"
        ),
    )
    (root_out_dir / "real" / "deep").mkdir(parents=True)
    (root_out_dir / "maps").symlink_to(root_out_dir / "real" / "deep")
    r_sym = _run_py(
        "import django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.core.management import call_command\n"
        "call_command('collectstatic', interactive=False, verbosity=0)\n"
        "css_text = Path('staticfiles/out.css').read_text(encoding='utf-8')\n"
        "assert '/*# sourceMappingURL=maps/out.css.map */' in css_text, css_text[-200:]\n"
        "assert 'real/deep' not in css_text\n"
        "assert Path('staticfiles/maps/out.css.map').is_file()\n"
        "print('SYM_OK')\n",
        cwd=root_out_dir,
        env={"DJANGO_SETTINGS_MODULE": "proj.settings"},
    )
    assert r_sym.returncode == 0, r_sym.stderr
    assert "SYM_OK" in r_sym.stdout


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ("", "PYWIND"),
        ("PYWIND = 'bad'\n", "dict"),
        ("PYWIND = {}\n", "INPUT"),
        ("PYWIND = {'INPUT': 12345}\n", "Path"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/missing.css'}\n", "missing.css"),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': '../escape.css'}\n",
            "traversal",
        ),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': '/abs.css'}\n", "outside"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'a\\\\b.css'}\n", "traversal"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/'}\n", "trailing '/'"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/.'}\n", "ending in '.'"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': '.'}\n", "ending in '.'"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/a.css '}\n", "whitespace"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': ' css/a.css'}\n", "whitespace"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCES': 'not-a-list'}\n", "SOURCES"),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCES': ['{..}/outside/*.html']}\n",
            "traversal",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css',"
            " 'SOURCES': ['[.][.]/outside/*.html']}\n",
            "traversal",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css',"
            " 'SOURCES': ['styles/{,/abs}/*.html']}\n",
            "ConfigError",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCES': ['C:*.html']}\n",
            "ConfigError",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css',"
            " 'SOURCES': ['styles/{a,..}/*.html']}\n",
            "traversal",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCES': ['templates/\\n*.html']}\n",
            "line breaks",
        ),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'MINIFY': 'yes'}\n", "MINIFY"),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': '../bad.map'}\n",
            "traversal",
        ),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 'maps/'}\n", "trailing '/'"),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 'maps/.'}\n",
            "ending in '.'",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/pywind.css',"
            " 'SOURCEMAP': 'css/pywind.css'}\n",
            "must differ",
        ),
        (
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/a.css',"
            " 'SOURCEMAP': 'css/./a.css'}\n",
            "must differ",
        ),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 'false'}\n", "not string"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 'true'}\n", "not string"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 'INLINE'}\n", "not string"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': ' false '}\n", "not string"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 'True'}\n", "not string"),
        ("PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'SOURCEMAP': 123}\n", "SOURCEMAP"),
    ],
)
def test_django_invalid_configs_raise_clear_integration_error(
    tmp_path: Path,
    extra: str,
    needle: str,
) -> None:
    pytest.importorskip("django")
    root = _create_django_project(tmp_path, _base_settings(extra))
    code = (
        "import django\n"
        "django.setup()\n"
        "from django.core.management import call_command\n"
        "call_command('collectstatic', interactive=False, verbosity=0)\n"
    )
    proc = _run_py(code, cwd=root, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    assert proc.returncode != 0
    assert needle in proc.stderr
    assert "AttributeError" not in proc.stderr
    assert not (root / "staticfiles" / "false").exists()
    assert not (root / "staticfiles" / "true").exists()
    assert not (root / "staticfiles" / "INLINE").exists()


def test_django_storage_traversal_and_inline_breakout(tmp_path: Path) -> None:
    pytest.importorskip("django")
    root = _create_django_project(
        tmp_path,
        _base_settings(
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/pywind.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': True}\n"
        ),
    )
    (root / "styles" / "comment_evil.css").write_text(
        '@import "pywind";\n/* </style><script>alert(1)</script> */\n',
        encoding="utf-8",
    )
    (root / "styles" / "decl_evil.css").write_text(
        '@import "pywind";\n.x::after { content: "</style><script>1</script>"; }\n',
        encoding="utf-8",
    )
    (root / "styles" / "source_none.css").write_text(
        '@import "pywind" source(none);\n/* </style> */\n',
        encoding="utf-8",
    )
    (root / "styles" / "empty.css").write_text("", encoding="utf-8")
    code = (
        "import django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.core.exceptions import SuspiciousFileOperation\n"
        "from django.test import override_settings\n"
        "from pywind.django.compiler import compile_django_css\n"
        "from pywind.django.storage import PyWindFinder, PyWindStaticStorage\n"
        "from pywind.django.templatetags.pywind import pywind_css\n"
        "from pywind.errors import CompileError, ConfigError\n"
        "st = PyWindStaticStorage()\n"
        "outside = Path('outside_secret.txt')\n"
        "outside.write_text('no', encoding='utf-8')\n"
        "escape_link = Path(st.location) / 'sym_escape.css'\n"
        "escape_link.symlink_to(outside.resolve())\n"
        "bad_names = ('../x.css', 'a\\x00b', '', '   ', '/etc/passwd', 'css\\\\..\\\\evil',"
        " 'sym_escape.css')\n"
        "for bad in bad_names:\n"
        "    for fn in (st.path, st.exists, st.open):\n"
        "        try:\n"
        "            fn(bad)\n"
        "        except SuspiciousFileOperation:\n"
        "            pass\n"
        "        else:\n"
        "            raise AssertionError(f'{fn.__name__} accepted {bad!r}')\n"
        "finder = PyWindFinder()\n"
        "assert finder.find('css/pywind.css', all=True)\n"
        "assert finder.find('css/pywind.css.map')\n"
        "assert finder.find('') == []\n"
        "assert finder.find('a\\x00b') == []\n"
        "assert finder.find('css/missing.css') == []\n"
        "assert 'css/pywind.css' in [name for name, _ in finder.list(None)]\n"
        "assert Path(st.path('css/pywind.css')).is_file()\n"
        "base = {'INPUT': Path('styles/comment_evil.css'), 'OUTPUT': 'css/pywind.css',"
        " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': True}\n"
        "with override_settings(PYWIND=base):\n"
        "    rendered = str(pywind_css(inline=True))\n"
        "    assert '<style>' in rendered and rendered.lower().count('</style>') == 1\n"
        "    assert '</style><script' not in rendered.lower()\n"
        "    assert 'sourceMappingURL' not in rendered\n"
        "with override_settings(PYWIND={**base, 'SOURCEMAP': Path('maps/out.css.map')}):\n"
        "    rendered_p = str(pywind_css(inline=True))\n"
        "    assert rendered_p.lower().count('</style>') == 1\n"
        "    assert 'sourceMappingURL' not in rendered_p\n"
        "with override_settings(PYWIND={**base, 'SOURCEMAP': 'inline'}):\n"
        "    rendered_in = str(pywind_css(inline=True))\n"
        "    assert 'data:application/json' in rendered_in\n"
        "with override_settings(PYWIND={**base, 'INPUT': Path('styles/source_none.css')}):\n"
        "    assert '.bg-brand' not in str(pywind_css(inline=True))\n"
        "with override_settings(PYWIND={**base, 'INPUT': Path('styles/decl_evil.css')}):\n"
        "    try:\n"
        "        pywind_css(inline=True)\n"
        "    except CompileError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected CompileError on decl_evil.css')\n"
        "empty_cfg = {**base, 'INPUT': Path('styles/empty.css'),"
        " 'SOURCEMAP': Path('maps/empty.map')}\n"
        "with override_settings(PYWIND=empty_cfg):\n"
        "    empty_res = compile_django_css()\n"
        "    assert empty_res.css.endswith('\\n/*# sourceMappingURL=../maps/empty.map */')\n"
        "from pywind.django.compiler import _apply_django_sourcemap_metadata\n"
        "bare_res = _apply_django_sourcemap_metadata(\n"
        "    empty_res.__class__(\n"
        "        css='/*# sourceMappingURL=old.map */',\n"
        "        source_map=empty_res.source_map,\n"
        "        stats=empty_res.stats,\n"
        "        diagnostics=empty_res.diagnostics,\n"
        "        candidates=empty_res.candidates,\n"
        "        unknown_candidates=empty_res.unknown_candidates,\n"
        "    ),\n"
        "    output_rel='css/a.css',\n"
        "    map_rel='maps/a.map',\n"
        ")\n"
        "assert bare_res.css == '/*# sourceMappingURL=../maps/a.map */'\n"
        "alias_cfg = {**base, 'INPUT': Path('styles/app.css'), 'OUTPUT': 'css/a.css',"
        " 'SOURCEMAP': Path('css/alias.map')}\n"
        "with override_settings(PYWIND=alias_cfg):\n"
        "    out_dir = Path('alias_out')\n"
        "    (out_dir / 'css').mkdir(parents=True)\n"
        "    (out_dir / 'css' / 'alias.map').symlink_to('a.css')\n"
        "    try:\n"
        "        compile_django_css(output_dir=out_dir)\n"
        "    except ConfigError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected ConfigError on symlink alias')\n"
        "unsafe_map_cfg = {**base, 'INPUT': Path('styles/app.css'),"
        " 'SOURCEMAP': Path('maps/a*/b.map')}\n"
        "with override_settings(PYWIND=unsafe_map_cfg):\n"
        "    try:\n"
        "        compile_django_css()\n"
        "    except CompileError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected CompileError on unsafe sourceMappingURL')\n"
        "from pywind.errors import IntegrationError\n"
        "try:\n"
        "    compile_django_css(inline='yes')\n"
        "except IntegrationError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('expected IntegrationError for non-bool inline')\n"
        "dir_map_cfg = {**base, 'INPUT': Path('styles/app.css'), 'OUTPUT': 'css/dir_test.css',"
        " 'SOURCEMAP': Path('maps/dir.map')}\n"
        "with override_settings(PYWIND=dir_map_cfg):\n"
        "    dir_out = Path('dir_map_out')\n"
        "    (dir_out / 'maps' / 'dir.map').mkdir(parents=True)\n"
        "    try:\n"
        "        compile_django_css(output_dir=dir_out)\n"
        "    except IntegrationError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on map_target dir')\n"
        "    assert not (dir_out / 'css' / 'dir_test.css').exists()\n"
        "dir_css_cfg = {**base, 'INPUT': Path('styles/app.css'), 'OUTPUT': 'css/is_dir.css',"
        " 'SOURCEMAP': False}\n"
        "with override_settings(PYWIND=dir_css_cfg):\n"
        "    css_dir_out = Path('dir_css_out')\n"
        "    (css_dir_out / 'css' / 'is_dir.css').mkdir(parents=True)\n"
        "    try:\n"
        "        compile_django_css(output_dir=css_dir_out)\n"
        "    except IntegrationError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on css_target dir')\n"
        "file_parent_cfg = {**base, 'INPUT': Path('styles/app.css'), 'OUTPUT': 'css/out.css',"
        " 'SOURCEMAP': Path('maps/out.css.map')}\n"
        "with override_settings(PYWIND=file_parent_cfg):\n"
        "    fp_out = Path('file_parent_out')\n"
        "    fp_out.mkdir(parents=True)\n"
        "    (fp_out / 'maps').write_text('not a dir', encoding='utf-8')\n"
        "    try:\n"
        "        compile_django_css(output_dir=fp_out)\n"
        "    except IntegrationError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on file at maps parent')\n"
        "    assert not (fp_out / 'css' / 'out.css').exists()\n"
        "    out_as_file = Path('output_root_file')\n"
        "    out_as_file.write_text('not a dir', encoding='utf-8')\n"
        "    try:\n"
        "        compile_django_css(output_dir=out_as_file)\n"
        "    except IntegrationError:\n"
        "        pass\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on file output_dir')\n"
        "print('STORAGE_OK')\n"
    )
    proc = _run_py(code, cwd=root, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    assert proc.returncode == 0, proc.stderr
    assert "STORAGE_OK" in proc.stdout


def test_django_input_and_output_error_hardening(tmp_path: Path) -> None:
    pytest.importorskip("django")
    root = _create_django_project(
        tmp_path,
        _base_settings(
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/pywind.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': False}\n"
        ),
    )
    code = (
        "import os, signal, django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.test import override_settings\n"
        "from pywind.django import compiler as dj_compiler\n"
        "from pywind.django.compiler import compile_django_css, get_pywind_settings\n"
        "from pywind.errors import IntegrationError\n"
        "base = {'OUTPUT': 'css/pywind.css', 'SOURCES': ['*/templates/**/*.html'],"
        " 'SOURCEMAP': False}\n"
        "bad_utf8 = Path('styles/bad_utf8.css')\n"
        "bad_utf8.write_bytes(b'\\xff\\xfe\\x80invalid')\n"
        "for flag in (False, True):\n"
        "    with override_settings(PYWIND={**base, 'INPUT': bad_utf8}):\n"
        "        try:\n"
        "            compile_django_css(inline=flag)\n"
        "        except IntegrationError as exc:\n"
        "            assert 'could not be read' in str(exc), str(exc)\n"
        "        else:\n"
        "            raise AssertionError(f'expected IntegrationError UTF-8 inline={flag}')\n"
        "if os.geteuid() != 0:\n"
        "    perm_file = Path('styles/perm.css')\n"
        "    perm_file.write_text('@import \"pywind\";\\n', encoding='utf-8')\n"
        "    os.chmod(perm_file, 0o000)\n"
        "    try:\n"
        "        for flag in (False, True):\n"
        "            with override_settings(PYWIND={**base, 'INPUT': perm_file}):\n"
        "                try:\n"
        "                    compile_django_css(inline=flag)\n"
        "                except IntegrationError as exc:\n"
        "                    assert 'could not be read' in str(exc), str(exc)\n"
        "                else:\n"
        "                    raise AssertionError(f'expected error file inline={flag}')\n"
        "    finally:\n"
        "        os.chmod(perm_file, 0o644)\n"
        "    locked_in = Path('locked_in')\n"
        "    locked_in.mkdir()\n"
        "    (locked_in / 'app.css').write_text('@import \"pywind\";\\n', encoding='utf-8')\n"
        "    os.chmod(locked_in, 0o000)\n"
        "    try:\n"
        "        with override_settings(PYWIND={**base, 'INPUT': 'locked_in/app.css'}):\n"
        "            try:\n"
        "                get_pywind_settings()\n"
        "            except IntegrationError as exc:\n"
        "                assert 'could not be accessed' in str(exc), str(exc)\n"
        "            else:\n"
        "                raise AssertionError('expected IntegrationError on locked INPUT parent')\n"
        "    finally:\n"
        "        os.chmod(locked_in, 0o700)\n"
        "    locked_out = Path('locked_out')\n"
        "    locked_out.mkdir()\n"
        "    os.chmod(locked_out, 0o000)\n"
        "    try:\n"
        "        with override_settings(PYWIND={**base, 'INPUT': Path('styles/app.css')}):\n"
        "            try:\n"
        "                compile_django_css(output_dir=locked_out)\n"
        "            except IntegrationError as exc:\n"
        "                assert 'could not be accessed' in str(exc), str(exc)\n"
        "            else:\n"
        "                raise AssertionError('expected IntegrationError on locked output_dir')\n"
        "    finally:\n"
        "        os.chmod(locked_out, 0o700)\n"
        "blocker = Path('out_blocker')\n"
        "blocker.write_text('file', encoding='utf-8')\n"
        "with override_settings(PYWIND={**base, 'INPUT': Path('styles/app.css')}):\n"
        "    try:\n"
        "        compile_django_css(output_dir=blocker / 'sub')\n"
        "    except IntegrationError as exc:\n"
        "        assert 'could not be accessed' in str(exc), str(exc)\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on output_dir under file')\n"
        "if hasattr(os, 'mkfifo') and hasattr(signal, 'SIGALRM'):\n"
        "    def _on_alarm(_signum, _frame):\n"
        "        raise TimeoutError('SIGALRM timeout reading FIFO')\n"
        "    prev_handler = signal.signal(signal.SIGALRM, _on_alarm)\n"
        "    orig_get = dj_compiler.get_pywind_settings\n"
        "    try:\n"
        "        for flag in (False, True):\n"
        "            race_css = Path(f'styles/race_{int(flag)}.css')\n"
        "            race_css.write_text('@import \"pywind\";\\n', encoding='utf-8')\n"
        "            def _swap_and_get(target=race_css):\n"
        "                cfg = orig_get()\n"
        "                target.unlink()\n"
        "                os.mkfifo(target)\n"
        "                return cfg\n"
        "            dj_compiler.get_pywind_settings = _swap_and_get\n"
        "            with override_settings(PYWIND={**base, 'INPUT': race_css}):\n"
        "                signal.alarm(2)\n"
        "                try:\n"
        "                    compile_django_css(inline=flag)\n"
        "                except IntegrationError as exc:\n"
        "                    assert 'not a regular file' in str(exc), str(exc)\n"
        "                else:\n"
        "                    raise AssertionError(f'expected error FIFO inline={flag}')\n"
        "                finally:\n"
        "                    signal.alarm(0)\n"
        "    finally:\n"
        "        dj_compiler.get_pywind_settings = orig_get\n"
        "        signal.alarm(0)\n"
        "        signal.signal(signal.SIGALRM, prev_handler)\n"
        "print('HARDENING_OK')\n"
    )
    proc = _run_py(code, cwd=root, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    assert proc.returncode == 0, proc.stderr
    assert "HARDENING_OK" in proc.stdout


def test_django_overlap_and_atomic_write_errors(tmp_path: Path) -> None:
    pytest.importorskip("django")
    root = _create_django_project(
        tmp_path,
        _base_settings(
            "PYWIND = {'INPUT': BASE_DIR / 'styles/app.css', 'OUTPUT': 'css/pywind.css',"
            " 'SOURCES': ['*/templates/**/*.html'], 'SOURCEMAP': False}\n"
        ),
    )
    code = (
        "import os, django\n"
        "from pathlib import Path\n"
        "django.setup()\n"
        "from django.core.management import call_command\n"
        "from django.test import override_settings\n"
        "from pywind.django.compiler import compile_django_css\n"
        "from pywind.errors import IntegrationError\n"
        "base = {'INPUT': Path('styles/app.css'), 'SOURCES': ['*/templates/**/*.html']}\n"
        "overlap_cases = [\n"
        "    ('out1', 'static/out.css', 'static'),\n"
        "    ('out2', 'static', 'static/out.css.map'),\n"
        "]\n"
        "for dirname, out_rel, map_rel in overlap_cases:\n"
        "    target = Path(dirname)\n"
        "    with override_settings(PYWIND={**base, 'OUTPUT': out_rel, 'SOURCEMAP': map_rel}):\n"
        "        try:\n"
        "            compile_django_css(output_dir=target)\n"
        "        except IntegrationError as exc:\n"
        "            assert 'parent/child' in str(exc), str(exc)\n"
        "        else:\n"
        "            raise AssertionError(f'expected overlap error for {out_rel} / {map_rel}')\n"
        "        try:\n"
        "            call_command('collectstatic', interactive=False, verbosity=0)\n"
        "        except IntegrationError as exc:\n"
        "            assert 'parent/child' in str(exc), str(exc)\n"
        "        else:\n"
        "            raise AssertionError(f'expected collectstatic error: {out_rel}/{map_rel}')\n"
        "    assert not (target / 'static').exists()\n"
        "    assert not (target / 'static' / 'out.css').exists()\n"
        "    assert not (Path('staticfiles') / 'static').exists()\n"
        "out4 = Path('out4')\n"
        "out4.mkdir()\n"
        "(out4 / 'linkdir').symlink_to('real')\n"
        "link_cfg = {**base, 'OUTPUT': 'real/out.css', 'SOURCEMAP': 'linkdir'}\n"
        "with override_settings(PYWIND=link_cfg):\n"
        "    try:\n"
        "        compile_django_css(output_dir=out4)\n"
        "    except IntegrationError as exc:\n"
        "        assert 'parent/child' in str(exc), str(exc)\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on symlink overlap')\n"
        "assert not (out4 / 'real' / 'out.css').exists()\n"
        "assert not (out4 / 'real').exists()\n"
        "out5 = Path('out5')\n"
        "out5.mkdir()\n"
        "(out5 / 'linkcss').symlink_to('real')\n"
        "sym_cfg = {**base, 'OUTPUT': 'linkcss', 'SOURCEMAP': 'real/out.css.map'}\n"
        "with override_settings(PYWIND=sym_cfg):\n"
        "    try:\n"
        "        compile_django_css(output_dir=out5)\n"
        "    except IntegrationError as exc:\n"
        "        assert 'parent/child' in str(exc), str(exc)\n"
        "    else:\n"
        "        raise AssertionError('expected IntegrationError on reverse symlink overlap')\n"
        "assert not (out5 / 'real').exists()\n"
        "if os.geteuid() != 0:\n"
        "    out3 = Path('out3')\n"
        "    (out3 / 'maps').mkdir(parents=True)\n"
        "    os.chmod(out3 / 'maps', 0o500)\n"
        "    try:\n"
        "        cfg3 = {**base, 'OUTPUT': 'css/a.css', 'SOURCEMAP': 'maps/a.map'}\n"
        "        with override_settings(PYWIND=cfg3):\n"
        "            try:\n"
        "                compile_django_css(output_dir=out3)\n"
        "            except IntegrationError as exc:\n"
        "                assert 'Failed to write' in str(exc), str(exc)\n"
        "            else:\n"
        "                raise AssertionError('expected IntegrationError on 0o500 maps dir')\n"
        "    finally:\n"
        "        os.chmod(out3 / 'maps', 0o700)\n"
        "    assert not (out3 / 'css' / 'a.css').exists()\n"
        "    assert not (out3 / 'maps' / 'a.map').exists()\n"
        "    assert list(out3.rglob('*.tmp')) == []\n"
        "    with override_settings(PYWIND=cfg3):\n"
        "        compile_django_css(output_dir=out3)\n"
        "    assert (out3 / 'css' / 'a.css').is_file()\n"
        "    assert (out3 / 'maps' / 'a.map').is_file()\n"
        "print('OVERLAP_ATOMIC_OK')\n"
    )
    proc = _run_py(code, cwd=root, env={"DJANGO_SETTINGS_MODULE": "proj.settings"})
    assert proc.returncode == 0, proc.stderr
    assert "OVERLAP_ATOMIC_OK" in proc.stdout


def test_django_ensure_non_overlapping_targets_symlink_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    from pywind.django.compiler import _ensure_non_overlapping_targets
    from pywind.errors import ConfigError, IntegrationError

    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    with pytest.raises(ConfigError, match="Failed to resolve output path"):
        _ensure_non_overlapping_targets(loop_a, loop_a / "app.css.map")
    with pytest.raises(ConfigError, match="Failed to resolve output path"):
        _ensure_non_overlapping_targets(loop_a / "app.css.map", loop_a)

    # Non-loop parent/child overlap still raises IntegrationError.
    real_out = tmp_path / "static"
    with pytest.raises(IntegrationError, match="parent/child"):
        _ensure_non_overlapping_targets(real_out, real_out / "app.css.map")

    # Simulate CPython 3.13 where resolve(strict=False) returns unresolved loop paths.
    fake_loop = tmp_path / "fake_loop"
    fake_child = fake_loop / "app.css.map"
    orig_resolve = Path.resolve

    def _fake_resolve(self: Path, strict: bool = False) -> Path:
        if self in (fake_loop, fake_child):
            if strict:
                raise OSError(errno.ELOOP, "Too many levels of symbolic links", str(self))
            return self
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    with pytest.raises(ConfigError, match="Failed to resolve output path"):
        _ensure_non_overlapping_targets(fake_loop, fake_child)
