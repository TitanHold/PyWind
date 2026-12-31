# PyWind (`pywind-css`)

[![PyPI](https://img.shields.io/pypi/v/pywind-css.svg)](https://pypi.org/project/pywind-css/)
[![CI](https://github.com/TitanHold/PyWind/actions/workflows/ci.yml/badge.svg)](https://github.com/TitanHold/PyWind/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
[![Runtime Dependencies: Zero](https://img.shields.io/badge/runtime%20deps-0%20(stdlib%20only)-2ea44f.svg)](pyproject.toml)
[![Status: Alpha](https://img.shields.io/badge/status-3%20--%20Alpha-orange.svg)](#status--roadmap)

A pure-Python rewrite of Tailwind CSS v4 with zero runtime dependencies (Python 3.11+ standard library only).

> [!NOTE]
> **Status: `Development Status :: 3 - Alpha` — published on PyPI as [`pywind-css` `0.1.0`](https://pypi.org/project/pywind-css/0.1.0/).**  
> The three-pass CSS compiler (`pywind.scanner`, `pywind.cache`, `pywind.css_parser`, `pywind.tokens`, `pywind.preflight`, `pywind.theme`, `pywind.properties`, `pywind.variants`, `pywind.utilities`, `pywind.resolver`, `pywind.emitter`, `pywind.compiler`), `tw_merge()` / `tw()` (`pywind.merge`), CLI/watcher/doctor (`pywind.cli`, `pywind.watcher`, `pywind.doctor` with registered `pywind` and `flask.commands` entry points), and all five framework integrations (`pywind.asgi`, `pywind.wsgi`, `pywind.django`, `pywind.flask`, `pywind.fasthtml`) are implemented and verified against live `tailwindcss@4.3.5` and `tailwind-merge@3.7.3` differential tests.

> [!IMPORTANT]
> **PyPI Package Name Notice (`pywind-css` vs `pywind`):**  
> The distribution name **`pywind`** on PyPI has been occupied since October 2017 by an unrelated UK renewable energy library (`1.2.0`, [zathras777/pywind](https://github.com/zathras777/pywind)). Do **not** run `pip install pywind` expecting this project.  
> Always install **`pywind-css`** (`pip install pywind-css`). Once installed, both the Python import name (`import pywind`) and the CLI command (`pywind`) remain unchanged.

For full guides, see the **[PyWind Wiki](https://github.com/TitanHold/PyWind/wiki)**. For an interactive UI preview, see the companion landing page repository at **[TitanHold/pywind-site](https://github.com/TitanHold/pywind-site)** (its in-browser playground simulates a subset of utility rules client-side in JavaScript).

---

## Overview

| Property | Value |
|---|---|
| Distribution name | [`pywind-css`](https://pypi.org/project/pywind-css/0.1.0/) (`0.1.0` on PyPI, PEP 740 provenance attested) |
| Import package / CLI | `pywind` |
| Python support | `>=3.11` *(CI target: 3.11, 3.12, 3.13)* |
| Wheel format | Universal pure-Python `py3-none-any` |
| Runtime dependencies | **Zero** (`dependencies = []`, stdlib only) |
| License | **MIT** (`Copyright (c) 2026 TitanHold`) |
| Git repository format | **SHA-256** *(requires Git >= 2.41)* |

**Trade-off honesty:** PyWind removes Node.js and native binary downloads for Python web apps and supports incremental `mtime + size + blake2b` caching. For very large 10,000+ file monorepos or cold CI builds with no cache, Tailwind's native Rust Oxide engine will generally remain faster on raw cold throughput.

## Installation

Install **`pywind-css`** from PyPI (do **not** install `pywind`):

```bash
pip install pywind-css
# or:
uv add pywind-css
# or:
poetry add pywind-css
```

### Development / Source Install

From a fresh Git SHA-256 clone (Git >= 2.41):

```bash
git clone https://github.com/TitanHold/PyWind.git
cd PyWind

uv venv --python 3.12 .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
uv pip install -e ".[dev]"
```

*(Standard `python3.12 -m venv .venv` and `pip install -e .` also work; the runtime core requires zero third-party packages.)*

### Optional Dependency Extras

Optional integrations are lazy-imported inside their respective modules so importing `pywind`, `pywind.asgi`, `pywind.wsgi`, `pywind.django`, `pywind.flask`, or `pywind.fasthtml` succeeds with zero third-party packages installed:

| Extra | Package | Purpose |
|---|---|---|
| `pywind-css[watch]` | `watchfiles>=1.0` | Native file watcher backend (pure-Python polling fallback included) |
| `pywind-css[asgi]` | `starlette>=0.40` | ASGI helper / testing (`pywind.asgi.PyWindMiddleware` uses raw ASGI 3.0 only) |
| `pywind-css[django]` | `django>=4.2` | Django integration (floor kept at `4.2` for Python 3.11 compatibility; tested against Django `6.1`) |
| `pywind-css[flask]` | `flask>=3.0` | Flask extension and `pywind_cli` Click command group |
| `pywind-css[fasthtml]` | `python-fasthtml>=0.15` | FastHTML `pywind_headers()` integration (duck-typed fallback when absent) |
| `pywind-css[dev]` | `build`, `httpx`, `jinja2`, `mypy`, `pytest`, `pytest-cov`, `ruff` | Local development, linting, type checking, and testing |
| `pywind-css[all]` | All runtime extras above | Convenience meta-extra |

---

## CSS-First Grammar

PyWind implements Tailwind CSS v4 CSS-first directives and default design tokens (`@import "pywind";`, `@theme`, `@layer theme, base, components, utilities;`, `@utility`, `@custom-variant`, `@source`, `@source inline("...")`, `@apply`, `@reference`), plus build-time CSS functions (`--spacing()`, `--alpha()`, `--theme()`, `theme()`).

```css
@import "pywind";

@theme {
  --color-brand: #0b6680;
  --radius-card: 0.875rem;
}

@source "templates/**/*.html";
@source "app/**/*.py";
@source inline("bg-brand text-white");

@utility card-surface {
  border-radius: var(--radius-card);
  padding: --spacing(6);
}
```

### Clarifications vs. the `pywind-site` JS Concept Demo

The browser demo in `TitanHold/pywind-site` simulates only a small subset of utilities in JavaScript. The real Python compiler in `0.1.0` follows Tailwind v4.3.5 conventions:

- `--color-black` resolves to `#000` (not an off-black shade).
- `focus:` emits `:focus`; `focus-visible:` emits `:focus-visible`.
- `space-y-*` emits child-margin selectors (`:where(.space-y-* > :not(:last-child))`), not `gap`.
- Arbitrary values accept balanced parentheses, e.g. `w-[calc(100%-2rem)]`.
- Stacked variants (e.g. `md:hover:bg-teal-700/80`) and duplicate `@media` / `@layer` blocks are canonically sorted and merged.
- **Source Map v3** (`sourcemap=True`, `sourcemap="inline"`, `sourcemap=Path(...)`) **is implemented in `0.1.0`**.

---

## Python API

All public symbols are exported from `pywind`:

```python
from pathlib import Path

from pywind import (
    CompileResult,
    CompileStats,
    ConfigError,
    PyWindConfig,
    compile,
    compile_file,
    compile_project,
    detect_framework,
    load_config,
    resolve_safe_path,
    tw,
    tw_merge,
)

# Compile CSS directly from a string, Path, or default '@import "pywind";'
result: CompileResult = compile(
    '@import "pywind";',
    sources=["templates/**/*.html", "app/**/*.py"],
    classes="flex items-center p-4 bg-brand",
    theme={"--color-brand": "#0b6680"},
    root=Path("."),
    minify=False,
    sourcemap="inline",  # False | True | "inline" | Path("static/pywind.css.map")
    preflight=True,
)
stats: CompileStats = result.stats
print(stats.raw_bytes, stats.gzip_bytes, stats.utilities_emitted)

# Compile an entrypoint file (honors @import "pywind" source(none);)
file_result = compile_file("styles/input.css", "static/pywind.css", root=".")

# Load [tool.pywind] from pyproject.toml and compile/write outputs
cfg: PyWindConfig = load_config(root=".")
project_result = compile_project(cfg, write=True)

# Modifier-aware class conflict resolution (targeting tailwind-merge@3.7.3 parity)
merged = tw_merge("p-2 hover:p-4 p-6", "bg-slate-50 bg-teal-700")  # "hover:p-4 p-6 bg-teal-700"
joined = tw("inline-flex", "gap-2", None)  # "inline-flex gap-2"

# Framework detection and path-traversal guard
framework = detect_framework(".")  # "fastapi" | "django" | "flask" | "fasthtml" | "generic"
safe_path = resolve_safe_path(Path(".").resolve(), "styles/input.css")
```

### Exact Signatures

- `compile(css=None, *, sources=None, classes=None, theme=None, root=None, minify=False, sourcemap=False, preflight=True, cache=None) -> CompileResult`
- `compile_file(input_path, output_path=None, *, sources=None, classes=None, theme=None, root=None, minify=False, sourcemap=False, preflight=True, cache=None) -> CompileResult`
- `compile_project(config=None, *, root=None, cache=None, write=True) -> CompileResult`
- `tw_merge(*class_lists: str | None) -> str`
- `tw(*class_lists: str | None) -> str`

`CompileResult` exposes `css`, `source_map`, `stats`, `diagnostics`, `candidates`, and `unknown_candidates` (and `__str__()` returns `css`). `CompileStats` exposes `files_scanned`, `files_cached`, `candidates_found`, `utilities_emitted`, `raw_bytes`, `gzip_bytes`, `elapsed_ms`, and `top_utilities`.

`pywind.errors` defines `PyWindError`, `ConfigError`, `CSSParseError`, `CompileError`, and `IntegrationError`.

---

## Configuration (`[tool.pywind]`)

```toml
# pyproject.toml
[tool.pywind]
input = "styles/input.css"
output = "static/pywind.css"
sources = ["templates/**/*.html", "app/**/*.py"]
minify = false
sourcemap = false
cache_dir = ".pywind_cache"
```

All configured paths (`input`, `output`, `cache_dir`, `sourcemap` paths, and `@source` prefixes) are confined within the project root via `resolve_safe_path()`.

---

## Framework Integrations

The HTTP serving integrations (`asgi`, `wsgi`, `flask`) share thread-safe incremental caching (`threading.Lock` around `CandidateCache`), strong quoted ETags, RFC 9110 `If-None-Match` (`304 Not Modified` for exact, weak `W/`, comma-separated lists with quoted commas, and exact `*`), and `HEAD` handling. All five integrations support dynamic `ENV=prod|production` auto-minification when `minify=None` (explicit `minify=False` always stays unminified even when `ENV=prod`); Django also shares a locked `CandidateCache` and delegates HTTP serving to `staticfiles`/WhiteNoise, while FastHTML accepts a caller-owned `cache` and returns `<style>`/`<link>` tags.

### 1. FastAPI / Starlette / Pure ASGI (`pywind.asgi.PyWindMiddleware`)

`PyWindMiddleware` implements raw ASGI 3.0 with zero dependency on Starlette or FastAPI. Non-HTTP scopes (`lifespan`, `websocket`), non-matching paths, and non-`GET`/`HEAD` methods pass straight through untouched.

```python
from pathlib import Path
from fastapi import FastAPI
from pywind.asgi import PyWindMiddleware

app = FastAPI()
app.add_middleware(
    PyWindMiddleware,
    sources=["templates/**/*.html", "app/**/*.py"],
    route="/static/pywind.css",
    input_css="styles/input.css",
    minify=None,  # None -> auto-minify if ENV=prod|production; False -> always unminified
    root=Path("."),
    dev=True,     # True -> incremental rebuild per request; False -> compile once and cache
    theme={"--color-accent": "#d97706"},
)
```

### 2. Generic WSGI (`pywind.wsgi.PyWindWSGIMiddleware`)

Pure PEP 3333 WSGI middleware with exact `PATH_INFO` matching (ignoring query strings) and direct passthrough returning the downstream iterable untouched so streaming chunks and `.close()` propagate:

```python
from pywind.wsgi import PyWindWSGIMiddleware

application = PyWindWSGIMiddleware(
    application,
    sources=["templates/**/*.html"],
    route="/static/pywind.css",
    input_css="styles/input.css",
    minify=None,
    root=".",
    dev=True,
)
```

### 3. Django (`pywind.django`)

Supports Django 4.2 through Django 6.1 `STORAGES` (`StaticFilesStorage`, `ManifestStaticFilesStorage`, and WhiteNoise):

```python
# settings.py
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

INSTALLED_APPS = [
    "django.contrib.staticfiles",
    "pywind.django",
    # ...your apps...
]

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
}

PYWIND = {
    "ROOT": BASE_DIR,                      # optional; defaults to settings.BASE_DIR or cwd
    "INPUT": BASE_DIR / "styles/app.css",  # str or Path
    "OUTPUT": "css/pywind.css",            # safe relative POSIX path under static root
    "SOURCES": ["*/templates/**/*.html", "*/forms.py"],
    "MINIFY": False,                       # bool or None (ENV=prod auto-detect)
    "SOURCEMAP": False,                    # False | True | "inline" | relative Path
}
```

```django
{% load pywind %}
{% pywind_css %}
{# or breakout-safe inline style tag: {% pywind_css inline=True %} #}
```

`PyWindConfig.ready()` idempotently appends `"pywind.django.storage.PyWindFinder"` to `settings.STATICFILES_FINDERS` as a new tuple (never mutating a shared list). The finder compiles CSS into a private `0700` staging directory on demand so `finders.find()`, `finder.list()`, and `collectstatic` all work consistently.

### 4. Flask (`pywind.flask.PyWind` & `pywind_cli`)

Supports direct initialization and the `init_app()` factory pattern, registers `tw_merge` as a Jinja global, evaluates `app.debug` dynamically on every request when `dev=None`, and enforces strict filename validation against path traversal:

```python
from flask import Flask
from pywind.flask import PyWind

app = Flask(__name__)
pywind = PyWind(app, sources=["templates/**/*.html"])
# Factory pattern:
# pywind = PyWind(sources=["templates/**/*.html"])
# pywind.init_app(app)
```

In templates:

```jinja2
<link rel="stylesheet" href="{{ url_for('pywind', filename='app.css') }}">
<button class="{{ tw_merge('p-2 p-4', extra) }}">Save</button>
```

The Click command group `pywind.flask.pywind_cli` is registered via `[project.entry-points."flask.commands"]` and provides `flask pywind build` (with optional `-i/--input`, `-o/--output`, `--minify/--no-minify`, `--sourcemap`).

### 5. FastHTML (`pywind.fasthtml.pywind_headers`)

```python
from fasthtml.common import fast_app
from pywind.fasthtml import pywind_headers

app, rt = fast_app(hdrs=pywind_headers("main.py"))
```

- Works with `python-fasthtml` installed or standalone (returns duck-typed tags implementing `__html__()` and `__ft__()` when `fasthtml` is absent).
- Supports `inline=True` (default, defense-in-depth neutralization of `</style`, `<script`, and `</script` inside `<style>` bodies) and `inline=False` (`<link rel="stylesheet" href="...">` with scheme validation).
- Scans `cls=`, `tw()`, and `tw_merge()` calls across all provided source files and globs confined to `root`.

---

## CLI

Installing `pywind-css` registers the `pywind` console script (`pywind.cli:main`) and `flask pywind` Click group (`pywind.flask:pywind_cli`).

Global options: `-V`, `--version` (prints `pywind 0.1.0`).

- `pywind init` — scaffold starter CSS and `[tool.pywind]` config (auto-detecting FastAPI, Django, Flask, FastHTML, or generic layout)
- `pywind build` (`-i/--input PATH`, `-o/--output PATH`, `--minify/--no-minify`, `--check`, `--report`, `--sourcemap [MODE_OR_PATH]`)
- `pywind watch` (`-i/--input PATH`, `-o/--output PATH`, `--minify/--no-minify`, `--poll-interval SECONDS`, `--backend {auto,watchfiles,poll}`)
- `pywind doctor` (`-i/--input PATH`, `-o/--output PATH`, `--strict` — flags unknown classes, typos, removed v3 utilities, same-element conflicts, dynamic f-strings, and stale/missing CSS)

```bash
pywind --version
pywind init
pywind build -i styles/input.css -o static/app.css --minify --report
pywind build --check
pywind watch --backend auto --poll-interval 0.25
pywind doctor --strict
```

---

## Differential Parity & Intentional Safety Allowlist

A dev-only test suite in `tests/differential/` compares PyWind live against `tailwind-merge@3.7.3` and `tailwindcss@4.3.5` inside an ephemeral, self-cleaning `chmod 0700` scratch directory (zero Node.js files or `node_modules/` live in the repository; skipped automatically when `node`/`npm` are unavailable unless `PYWIND_REQUIRE_DIFF=1`):

- **`tw_merge()` vs `tailwind-merge@3.7.3`:** covers core §6 directional/modifier/important/prefix conflicts, all 18 `mask-image-*-from-pos`/`to-pos` groups, `text-decoration-thickness`, `ring-offset-w`, `shouldMatchNoLabel`, `isNamedContainerQuery`, and empty arbitrary property conflict IDs (`[color:]`, `[foo:]`).
- **`pywind.compile()` vs `tailwindcss@4.3.5`:** compares normalized rule maps across theme tokens, Preflight base selectors, static/functional utilities, escaping, arbitrary values, CSS Values Level 4 math spacing (`calc()`/`min()`/`max()`/`clamp()`/`round()`/`mod()`/`e`/`pi` and nested unary `-calc()`), stacked variants, `@utility`, `@custom-variant`, `@theme`, `@source inline(...)`, `--alpha()` (`0%`/`100%` simplification), and `has-[...]` / `in-[...]` selectors.
- **Documented intentional divergences:**
  - Literal quoted `&` inside attribute selectors (e.g. `has-[&[data-x="&"]]:flex`) is preserved literally rather than expanded.
  - Invalid bare `&`, invalid `*` adjacency (`has-[div&]`), nested compound `&` (`has-[&:is(&p)]`, `in-[&:is(&p)]`), and trailing combinators (`has-[&>]`, `in-[&>]`, `not-[&.a>]`, `not-[.a>]`, `group-[.a>]`, `peer-[.a>]`) are rejected as unknown rather than emitting malformed CSS (live `tailwindcss@4.3.5` emits `.a >` for the trailing-combinator cases).
  - `@theme inline` recursively resolves `var()` references to static computed values (e.g. `oklch(...)`) so no `inline`-only variables leak into `@layer theme`, whereas `tailwindcss@4.3.5` expands one level to `var(--color-slate-900)` (preserving runtime overrides; locked by `tests/unit/test_theme.py:1282-1324`).

---

## Benchmarks & Package Sizes

Measured with the reproducible stdlib-only script `benchmarks/bench_incremental.py` on **Intel Xeon Platinum 8581C @ 2.10GHz** (4 vCPU, `x86_64`), **Linux `6.18.65` (`glibc 2.39`)**, **Python `3.12.16`**:

| Templates | Edits | Cold Build | Zero-Change Warm | Single-Edit Warm (median / min / p95 / max) | Output (raw / gzip) |
|---:|---:|---:|---:|---:|---:|
| 50 | 5 | `24.3 ms` | `16.9 ms` | `18.0 ms` (`12.7` / `18.7` / `18.8 ms`) | `10,942 B` / `3,444 B` |
| 200 | 5 | `61.4 ms` | `29.2 ms` | `34.7 ms` (`27.3` / `36.0` / `36.3 ms`) | `10,942 B` / `3,444 B` |

*Measurement scope:* Single-edit warm rebuilds measure in-memory `CandidateCache` reuse, single-file rescanning, CSS resolution, and emission (excluding disk cache load/save and atomic output file writes): `~18 ms` at 50 templates, `~35 ms` at 200 templates.

To reproduce on your own hardware:

```bash
python benchmarks/bench_incremental.py --templates 50 --edits 5 --json
python benchmarks/bench_incremental.py --templates 200 --edits 5 --json
```

Built `0.1.0` artifact sizes (universal pure-Python wheel, zero runtime dependencies):
- Wheel (`pywind_css-0.1.0-py3-none-any.whl`): `~287 KiB`
- Sdist (`pywind_css-0.1.0.tar.gz`, includes `src/`, `tests/`, `benchmarks/`, docs, `.mailmap`): `~567 KiB`

---

## Status & Roadmap

Target scope for `0.1.0` aims for Tailwind CSS v4.3.5 + `tailwind-merge` v3.7.3 parity.

| Milestone | Scope | Status |
|---|---|---|
| **M1** | Foundation: packaging (`pyproject.toml`, `py.typed`), `pywind.errors`, `pywind.config`, community docs, SHA-256 CI & CodeQL | **Implemented** |
| **M2** | Pass 01: incremental HTML/Jinja/MD/Python scanner & `mtime + size + blake2b` cache | **Implemented** |
| **M3** | CSS-first directive parser (`@import`, `@theme`, `@layer`, `@utility`, `@custom-variant`, `@source`, `@apply`), v4.3.5 tokens & Preflight | **Implemented** |
| **M4** | Pass 02: utility registry, variant engine, `@property` declarations & resolver | **Implemented** |
| **M5a** | `tw_merge()` & `tw()` (`tailwind-merge@3.7.3` parity) | **Implemented** |
| **M5b** | Pass 03: deterministic layered emitter, optional Source Map v3, `compile()`, `compile_file()`, `compile_project()` | **Implemented** |
| **M6** | CLI (`init`, `build`, `watch`, `doctor`) & file watcher | **Implemented** |
| **M7** | Framework integrations (`asgi`, `wsgi`, `django`, `flask`, `fasthtml`), integration test suite, benchmark harness & Alpha docs | **Implemented** |
| **M8a** | Entry-point wiring, E2E/hardening fixes, differential parity suite vs `tailwindcss@4.3.5` & `tailwind-merge@3.7.3`, measured benchmarks & wheel/sdist smoke | **Implemented** |
| **M8c / M8d** | Python 3.11/3.13 CI compatibility, lock-free `SIGINT`/`SIGTERM` watcher shutdown, push to `TitanHold/PyWind` (`main`, SHA-256), `release.yml` Trusted Publishing, and live GitHub Actions **CI** (`52807535597`) + **CodeQL** (`52807535491`) green | **Verified (`bf311a5`)** |
| **PyPI Publish** | Initial PyPI release of [`pywind-css` `0.1.0`](https://pypi.org/project/pywind-css/0.1.0/) (`release.yml` `52809265202`, PEP 740 attestations) & GitHub Release [`v0.1.0`](https://github.com/TitanHold/PyWind/releases/tag/v0.1.0) | **Published (`v0.1.0`)** |

Planned **post-`0.1.0` (v1.0)** extensions: incremental CSS variable pruning and HTMX transition-state plugin hooks.

---

## Python & CI Quality Standards

`PyWind` serves as the TitanHold organization's reference Python quality baseline (configured in [`pyproject.toml`](pyproject.toml) and enforced in [`.github/workflows/ci.yml`](.github/workflows/ci.yml)):

- **Linting & formatting (`ruff`):** `ruff check src tests benchmarks` and `ruff format --check src tests benchmarks` with rule sets `E`, `F`, `I`, `UP`, `B`, `SIM`, `RUF`, `S` (Bandit security rules), `PT`, and `PERF` targeting `py311`.
- **Strict static typing (`mypy --strict`):** `mypy src/pywind` with `strict = true` and shipped PEP 561 `py.typed` marker.
- **Strict testing & coverage (`pytest`):** `pytest --strict-markers --strict-config --import-mode=importlib` (`xfail_strict = true`) across Python 3.11, 3.12, and 3.13 with branch coverage (`branch = true`) gated at `>= 90%` (`--cov-fail-under=90`), plus live differential parity suites against Tailwind CSS v4 and `tailwind-merge`.
- **Packaging & zero-dependency smoke checks:** Build universal `py3-none-any` wheel and sdist artifacts (`python -m build`), verify zero unconditional `Requires-Dist` entries, inspect sdist hygiene (no cache/build leakage), and smoke-test the wheel inside an isolated `--no-deps` venv (`python -I`).
- **Supply-chain, property testing & workflow hardening standards:** Maintain deterministic lockfiles (`uv.lock` with `uv sync --frozen` / `uv run --offline`) and `pip-audit` checks for optional/dev dependency trees, expand `hypothesis` property-based tests for CSS parser and class-merge invariants, and audit `.github/workflows/*.yml` with `zizmor` alongside full SHA-pinned actions and CodeQL (`python` + `actions`).

## Contributing, Security & License

- **Contributing:** See [CONTRIBUTING.md](CONTRIBUTING.md) (note: Git >= 2.41 required for SHA-256 clones).
- **Security:** See [SECURITY.md](SECURITY.md) for local-only guarantees and private vulnerability reporting channels.
- **Changelog:** See [CHANGELOG.md](CHANGELOG.md).
- **License:** [MIT License](LICENSE) — `Copyright (c) 2026 TitanHold`.
