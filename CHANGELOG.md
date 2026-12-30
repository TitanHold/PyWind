# Changelog

All notable changes to **PyWind** (`pywind-css`) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project intends to adhere to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

Planned post-`0.1.0` changes (no unreleased changes yet).

---

## [0.1.0] - 2026-12-30

Pre-release **Alpha** (`Development Status :: 3 - Alpha`) implementing Milestones M1–M8d, published on PyPI as **[`pywind-css` `0.1.0`](https://pypi.org/project/pywind-css/0.1.0/)** via OIDC Trusted Publishing (PEP 740 provenance attestations) and tagged **[`v0.1.0`](https://github.com/TitanHold/PyWind/releases/tag/v0.1.0)**.

### Fixed
- **M8c/M8d CI compatibility & watcher shutdown (`1b9e2be`, `fbcea70`):**
  - Fixed `.[dev,all]` extra syntax in `.github/workflows/ci.yml` while preserving the `--no-deps` zero-dependency smoke test.
  - Added a PEP 701 Python 3.12+ guard in `tests/unit/test_scanner.py`.
  - Added `_resolve_path_strict_loops` across `pywind.config`, `pywind.compiler`, and `pywind.django.compiler` for consistent CPython 3.13 `ELOOP` handling.
  - Fixed a reproducible `SIGINT`/`SIGTERM` deadlock in `pywind.watcher` using a lock-free `_SignalStopFlag`.
  - Updated `test_readme_discloses_pywind_site_js_playground` after syncing `TitanHold/pywind-site` to measured metrics (`fbcea70`).
  - Added SHA-pinned `.github/workflows/release.yml` for TestPyPI/PyPI Trusted Publishing and GitHub Releases (`bf311a5`).

### Added
- **Packaging, entry points & metadata (`pyproject.toml`, `src/pywind/py.typed`):** Hatchling `src/` layout for `pywind-css` (import package `pywind`), universal `py3-none-any` wheel, `requires-python = ">=3.11"`, zero runtime dependencies (`dependencies = []`), optional extras (`watch`, `asgi`, `django>=4.2`, `flask`, `fasthtml`, `dev`, `all`), `console_scripts` (`pywind = pywind.cli:main`), `flask.commands` (`pywind = pywind.flask:pywind_cli`), and `benchmarks/` included in sdist.
- **Error hierarchy & config (`pywind.errors`, `pywind.config`):** `PyWindError`, `ConfigError`, `CSSParseError`, `CompileError`, `IntegrationError`; `PyWindConfig`, `load_config()` for `[tool.pywind]`, `detect_framework()`, and `resolve_safe_path()`.
- **Pass 01 scanner & incremental cache (`pywind.scanner`, `pywind.cache`):** Pure-Python brace-aware globbing and `O_NOFOLLOW` scanning across HTML, Jinja, Markdown/MDX, SVG/XML, and Python (`cls=`, `class=`, `tw()`, `tw_merge()`), dynamic f-string finding tracking, linear-time unclosed bracket handling, empty leading brace slash normalization, and atomic `CandidateCache` (`mtime_ns + size + blake2b`).
- **CSS-first grammar, theme & Preflight (`pywind.css_parser`, `pywind.tokens`, `pywind.theme`, `pywind.preflight`):** `@import`, `@theme`, `@layer`, `@utility`, `@custom-variant`, `@source`, `@source inline(...)`, `@apply`, `@reference`; `--spacing()`, `--alpha()` (including `100%` identity simplification), `--theme()`, `theme()`; case-insensitive `calc()` in `format_opacity()`; unterminated hex-escape comment separator preservation; Tailwind v4.3.5 default tokens, keyframes, and verbatim Preflight base CSS.
- **Pass 02 resolver & utilities (`pywind.properties`, `pywind.variants`, `pywind.utilities`, `pywind.resolver`):** Static and functional utility registry (including `object-top-left`, `object-top-right`, `object-bottom-left`, `object-bottom-right` matching TW4.3.5 ordering), stacked variants, arbitrary values/type hints/CSS variables/opacity modifiers/important flag, `@property` emission, trailing combinator rejection across `not-`/`group-`/`peer-`, `in-[...]` branch rewriting aligned with `has-[...]`, and dead-class elimination.
- **Class merging (`pywind.merge`):** `tw_merge()` targeting `tailwind-merge@3.7.3` modifier-aware conflict resolution (including all 18 `mask-image-*-from-pos`/`to-pos` groups and empty arbitrary property conflict IDs like `[color:]`), `tw()`, `create_tw_merge()`, `classify_class()`, and `find_conflicts()`.
- **Pass 03 emitter & compiler API (`pywind.emitter`, `pywind.compiler`, `pywind/__init__.py`):** Deterministic layered CSS output with canonical sorting, CSS identifier escaping, duplicate wrapper merging, binary `+`/`-` whitespace normalization across all 21 CSS Values Level 4 math functions (`calc()`, `min()`, `max()`, `clamp()`, `round()`, `mod()`, `rem()`, `abs()`, `sign()`, `pow()`, `sqrt()`, `hypot()`, `log()`, `exp()`, `sin()`, `cos()`, `tan()`, `asin()`, `acos()`, `atan()`, `atan2()`), math constants (`e`, `pi`, `infinity`, `nan`), and nested `-(...)` / `-calc()` expressions (while preserving vendor-prefixed `-webkit-calc()` and dashed `--calc()` functions), token-aware minifier, optional Source Map v3 (`True`, `"inline"`, or `Path`), HTML breakout neutralization, safe `O_NOFOLLOW | O_NONBLOCK` CSS reads, output/sourcemap parent-child & ancestor directory checks, `cache_dir` validation, `@source` pattern length cap, and `compile()`, `compile_file()`, `compile_project()`, `CompileResult`, `CompileStats`.
- **CLI, watcher & doctor (`pywind.cli`, `pywind.watcher`, `pywind.doctor`):** `pywind init`, `pywind build` (`-i/--input`, `-o/--output`, `--minify`, `--check`, `--report`, `--sourcemap`), `pywind watch` (`--poll-interval`, `--backend {auto,watchfiles,poll}` with pure-Python polling fallback), `pywind doctor` (`--strict`, unknown/typo/removed-v3/conflict/dynamic f-string diagnostics), and `-V/--version`.
- **Framework integrations (`pywind.asgi`, `pywind.wsgi`, `pywind.django`, `pywind.flask`, `pywind.fasthtml`):**
  - Pure ASGI 3.0 `PyWindMiddleware` with strong quoted ETags, RFC 9110 `If-None-Match` (`304`), `HEAD`, dev auto-rebuild, `ENV=prod|production` auto-minification (honoring explicit `minify=False`), `asset_url()`, and thread-safe caching.
  - Pure PEP 3333 `PyWindWSGIMiddleware` preserving downstream streaming iterables and `.close()`.
  - Django `pywind.django` (`PyWindConfig`, `PyWindFinder`, private-staging `PyWindStaticStorage`, `{% load pywind %}` / `{% pywind_css %}` supporting `STORAGES` / `ManifestStaticFilesStorage`, WhiteNoise compatibility, and inline `<style>` breakout safety).
  - Flask `PyWind` extension (direct & `init_app()` factory, dynamic `app.debug` rebuilds, `tw_merge` Jinja global, strict filename traversal validation) and Click `pywind_cli` group registered via `flask.commands` entry point.
  - FastHTML `pywind_headers()` with lazy import, zero-dependency duck-typed tag fallback, `inline=True`/`False`, and `<style>`/`<script>` breakout neutralization.
- **Verification & benchmark harness:** `tests/unit/`, `tests/integrations/`, `tests/e2e/`, dev-only `tests/differential/` (hermetic scratch-dir oracle suite against live `tailwind-merge@3.7.3` and `tailwindcss@4.3.5` with zero Node artifacts in repo), and reproducible stdlib-only `benchmarks/bench_incremental.py`.
- **Community health & CI workflows:** `LICENSE` (MIT, `Copyright (c) 2026 TitanHold`), `README.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`, `.gitignore`, `.gitattributes`, `.mailmap`, and SHA-pinned `.github/workflows/ci.yml` (including wheel `entry_points.txt`, hardened sdist leak guards, and CLI smoke test) and `codeql.yml`.
