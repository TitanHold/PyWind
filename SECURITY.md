# Security Policy

## Local-Only, Zero-Network Build Guarantee

`PyWind` (`pywind-css`) is designed to scan source files, resolve utility rules, maintain incremental caches, and emit CSS **100% locally** on your machine:

- Core modules make zero network requests, emit no telemetry, and download no Node.js runtimes or external binaries.
- `pyproject.toml` declares `dependencies = []` (Python 3.11+ standard library only at runtime), minimizing supply-chain attack surface.
- Optional third-party integrations (`watch`, `asgi`, `django`, `flask`, `fasthtml`) are declared strictly under `[project.optional-dependencies]` and are lazy-imported only when explicitly used.

## Built-In Defensive Protections

1. **Path-Traversal & Symlink Protection:**
   - [`resolve_safe_path`](src/pywind/config.py) resolves configured filesystem paths against an allowed base directory and raises `ConfigError` on path traversal or escaping file symlinks.
   - Scanner, compiler, `@source` directive, and framework loaders read files via `O_NOFOLLOW | O_NONBLOCK` file descriptors, reject non-regular files (such as FIFOs or devices), skip escaping directory symlinks, validate `cache_dir` and parent/child output overlaps, and bound glob expansion length/depth.
2. **CSS-Injection & HTML Breakout Guards:**
   - Arbitrary CSS values (`[...]`), custom property names, variant selectors, and declarations reject injection characters (`;`, `{`, `}`, `\`, invalid trailing combinators, and invalid `&` selector forms) and escape identifiers safely during emission, keeping raw stylesheet passthrough explicit.
   - Inline `<style>` output in framework integrations neutralizes `</style`, `<script`, and `</script` breakout sequences.
3. **Safe Incremental Caching:**
   - `.pywind_cache/` stores JSON metadata (`mtime_ns + size + blake2b`) using atomic temporary-file replacement and corrupt-cache recovery rather than unsafe serialization formats such as `pickle`.
4. **CI & Supply-Chain Hygiene:**
   - GitHub Actions workflows in `.github/workflows/` pin external actions to full 40-character commit SHAs, enforce sdist leak checks (`.sesskey`, `.coverage*`, `dist/`, `build/`, `node_modules/`, `.agents/`), verify wheel `entry_points.txt`, and run with least-privilege `contents: read` permissions.

## Pre-Release Status

`PyWind` (`pywind-css` `0.1.0`) is currently in **Alpha** (`Development Status :: 3 - Alpha`, under active development); security fixes land on `main`.

## Reporting a Vulnerability

Please **do not** report security vulnerabilities through public GitHub issues, discussions, or pull requests.

1. **Primary Channel — GitHub Private Vulnerability Reporting:**  
   Open the **Security** tab on [`TitanHold/PyWind`](https://github.com/TitanHold/PyWind/security/advisories/new) and select **Report a vulnerability** to submit a private advisory directly to maintainers.
2. **Secondary Channel — Email:**  
   If Private Vulnerability Reporting is unavailable on a repository, email **security@titanhold.ca** with:
   - Affected repository name, commit SHA (64-character SHA-256) or release tag
   - Clear description of the issue and potential impact
   - Minimal steps or proof-of-concept to reproduce
   - Any suggested remediation or patches
3. **Direct Messaging:**  
   Message **+1 (437) 332-1211** via **Telegram ([TitanHoldCA](https://t.me/TitanHoldCA))** or **Signal**.

## Scope & Response Expectations

- We aim to acknowledge vulnerability reports within **72 hours** and provide an initial assessment once reproduced.
- Please allow reasonable time for investigation and remediation before public disclosure.
- Security fixes are shipped alongside automated verification checks and SHA-256 provenance metadata.
