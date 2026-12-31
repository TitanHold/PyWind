# Contributing to PyWind

Thank you for your interest in contributing to **PyWind** (`pywind-css`).

## Prerequisites: Git SHA-256 Repositories

All repositories under `TitanHold` use Git's **SHA-256 object format** (64-character commit/object hashes).

- **Required Git version:** Git **2.41 or newer** (`git --version`).
- Git detects the SHA-256 object format automatically on `git clone`.
- **Never** attempt to push commits from an existing SHA-1 clone into `TitanHold/PyWind`; always clone fresh from `https://github.com/TitanHold/PyWind.git`.

You will also need **Python 3.11+** (3.11, 3.12, and 3.13 are targeted in CI) and [`uv`](https://docs.astral.sh/uv/) (recommended) or standard `python -m venv`.

## Development Setup

```bash
git clone https://github.com/TitanHold/PyWind.git
cd PyWind

uv venv --python 3.12 .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1

# Editable install with lint, typecheck, test, and build tools:
uv pip install -e ".[dev]"

# Optional: include framework/watcher extras when working on integrations:
uv pip install -e ".[all,dev]"
```

If you prefer standard `venv`/`pip`, substitute `python3.12 -m venv .venv` and `pip install -e ".[dev]"`.

## Quality Checks & Tests

`PyWind` enforces the TitanHold Python quality baseline (`ruff`, `mypy --strict`, `pytest --strict-markers --strict-config` with `>= 90%` branch coverage, and wheel/sdist `--no-deps` smoke checks; see `Python & CI Quality Standards` in [`README.md`](README.md)). Run all checks locally from the repository root before opening a pull request:

```bash
ruff check src tests benchmarks
ruff format --check src tests benchmarks
mypy src/pywind
pytest --cov=pywind --cov-report=term-missing --cov-fail-under=90
```

When changing packaging, parsers, or GitHub Actions workflows, also verify deterministic locking/auditing (`uv.lock`, `pip-audit` for dev/optional extras), `hypothesis` property tests for parser/merge edge cases, and `zizmor` workflow checks.

To apply formatting automatically:

```bash
ruff format src tests benchmarks
```

## Pull Request Guidelines

1. **Fork & branch:** Fork [`TitanHold/PyWind`](https://github.com/TitanHold/PyWind) and create a focused topic branch from `main`.
2. **Keep core zero-dependency:** Core modules must use the Python 3.11+ standard library only (`dependencies = []` in `pyproject.toml`). Optional third-party integrations belong under `[project.optional-dependencies]` with lazy imports and clear `ImportError` messages.
3. **Pin GitHub Actions securely:** Any new or updated GitHub Actions reference must be pinned to a full **40-character commit SHA** (or a 64-character SHA-256 for reusable `TitanHold/.github` workflows). Note that `actions/checkout` must be **v6.0.3 or newer** (e.g., `v7.0.1` pinned SHA); `@v4` and `@v5` fail on SHA-256 repositories.
4. **Tests & honest docs:** Add or update tests in `tests/` for behavioral changes and keep `README.md` and `CHANGELOG.md` accurate about what is implemented versus planned.
5. **Security & hygiene:** Do not commit secrets, credentials, proprietary corpora, or unverified binary blobs. Keep `resolve_safe_path` boundaries intact when handling filesystem paths.
6. **PR description:** Reference any related issue and note which verification commands you ran locally.

## Licensing

Contributions are accepted under the **MIT License** specified in [`LICENSE`](LICENSE).
