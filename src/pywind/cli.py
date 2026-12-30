"""Command-line interface for PyWind (``init``, ``build``, ``watch``, ``doctor``)."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import stat
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from pywind import __version__
from pywind.compiler import (
    CompileResult,
    _extract_source_directives,
    _normalize_framework_imports,
    _read_bytes_safe,
    _read_css_file_safe,
    compile_project,
)
from pywind.config import (
    Framework,
    PyWindConfig,
    SourceMapMode,
    detect_framework,
    load_config,
    resolve_safe_path,
)
from pywind.css_parser import parse_css
from pywind.errors import ConfigError, CSSParseError, PyWindError

_DEFAULT_INPUT_REL = "styles/input.css"
_DEFAULT_OUTPUT_REL = "static/app.css"
_DEFAULT_INPUT_CSS = '@import "pywind";\n'
_DEFAULT_CLI_SOURCES: tuple[str, ...] = (".",)
_DEFAULT_POLL_INTERVAL = 0.25
_MAX_POLL_INTERVAL = 86_400.0

_FRAMEWORK_SOURCES: dict[Framework, tuple[str, ...]] = {
    "fastapi": ("templates/**/*.html", "app/**/*.py", "src/**/*.py"),
    "django": ("*/templates/**/*.html", "templates/**/*.html", "*/forms.py"),
    "flask": ("templates/**/*.html", "*.py", "app/**/*.py", "src/**/*.py"),
    "fasthtml": ("*.py", "app/**/*.py", "src/**/*.py"),
    "generic": ("templates/**/*.html", "src/**/*.py"),
}


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o644
    with contextlib.suppress(OSError):
        st = os.lstat(path)
        if stat.S_ISREG(st.st_mode):
            mode = stat.S_IMODE(st.st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        if hasattr(os, "fchmod"):
            with contextlib.suppress(OSError):
                os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
        if not hasattr(os, "fchmod"):
            with contextlib.suppress(OSError):
                os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _display_path(path: Path, root: Path) -> str:
    if path.is_relative_to(root):
        return path.relative_to(root).as_posix()
    return path.as_posix()


def _parse_poll_interval(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("poll interval must be a positive finite number") from exc
    if not math.isfinite(val) or val <= 0.0 or val > _MAX_POLL_INTERVAL:
        raise argparse.ArgumentTypeError(
            f"poll interval must be a positive finite number <= {_MAX_POLL_INTERVAL:g}"
        )
    return val


def _reject_dir_like_path(raw: str, *, label: str) -> None:
    if raw.endswith(("/", "\\", "/.", "\\.", "/..", "\\..")) or raw in (".", ".."):
        raise ConfigError(
            f"{label} must not end with a path separator or directory marker: {raw!r}"
        )


def _parse_cli_sourcemap(raw: bool | str, root: Path) -> SourceMapMode:
    if isinstance(raw, bool):
        return raw
    if not raw or not raw.strip():
        raise ConfigError("--sourcemap value must not be empty.")
    norm = raw.strip().lower()
    if norm == "inline":
        return "inline"
    if norm == "true":
        return True
    if norm == "false":
        return False
    _reject_dir_like_path(raw, label="Source map path")
    return resolve_safe_path(root, raw)


def _has_explicit_css_sources(input_path: Path | None) -> bool:
    if input_path is None:
        return False
    try:
        css_text = _read_css_file_safe(input_path, raw_label=input_path)
        stylesheet = _normalize_framework_imports(parse_css(css_text, source=str(input_path)))
    except (CSSParseError, ConfigError, OSError, UnicodeDecodeError):
        return False
    source_none, dir_entries = _extract_source_directives(stylesheet)
    return source_none or any(not negated for _target, negated in dir_entries)


def _read_pyproject_pywind_table(root: Path) -> dict[str, object] | None:
    try:
        pyproject_path = resolve_safe_path(root, "pyproject.toml")
        if not pyproject_path.is_file():
            return None
        with pyproject_path.open("rb") as fh:
            parsed = tomllib.load(fh)
    except (ConfigError, tomllib.TOMLDecodeError, UnicodeDecodeError, OSError, ValueError):
        return None
    tool = parsed.get("tool")
    if not isinstance(tool, dict):
        return None
    pywind_table = tool.get("pywind")
    return pywind_table if isinstance(pywind_table, dict) else None


def _has_explicit_pyproject_sources(root: Path) -> bool:
    pywind_table = _read_pyproject_pywind_table(root)
    return pywind_table is not None and "sources" in pywind_table


def _apply_config_overrides(
    cfg: PyWindConfig,
    *,
    input_arg: str | None = None,
    output_arg: str | None = None,
    minify_arg: bool | None = None,
    sourcemap_arg: bool | str | None = None,
) -> PyWindConfig:
    pywind_table: dict[str, object] | None = None
    if output_arg is not None:
        _reject_dir_like_path(output_arg, label="Output CSS path")
    elif cfg.output is not None:
        pywind_table = _read_pyproject_pywind_table(cfg.root)
        raw_toml_out = pywind_table.get("output") if pywind_table is not None else None
        if isinstance(raw_toml_out, str):
            _reject_dir_like_path(raw_toml_out, label="Output CSS path")
    if sourcemap_arg is None and not isinstance(cfg.sourcemap, bool) and cfg.sourcemap != "inline":
        if pywind_table is None:
            pywind_table = _read_pyproject_pywind_table(cfg.root)
        raw_toml_sm = pywind_table.get("sourcemap") if pywind_table is not None else None
        if isinstance(raw_toml_sm, str) and raw_toml_sm.strip().lower() not in (
            "inline",
            "true",
            "false",
        ):
            _reject_dir_like_path(raw_toml_sm, label="Source map path")
    input_path = resolve_safe_path(cfg.root, input_arg) if input_arg is not None else cfg.input
    output_path = resolve_safe_path(cfg.root, output_arg) if output_arg is not None else cfg.output
    minify = minify_arg if minify_arg is not None else cfg.minify
    sourcemap = (
        _parse_cli_sourcemap(sourcemap_arg, cfg.root)
        if sourcemap_arg is not None
        else cfg.sourcemap
    )
    if cfg.sources:
        sources = cfg.sources
    elif _has_explicit_pyproject_sources(cfg.root) or _has_explicit_css_sources(input_path):
        sources = ()
    else:
        sources = _DEFAULT_CLI_SOURCES
    return replace(
        cfg,
        input=input_path,
        output=output_path,
        minify=minify,
        sourcemap=sourcemap,
        sources=sources,
    )


def _expected_external_map_path(cfg: PyWindConfig, *, has_source_map: bool) -> Path | None:
    if not has_source_map or cfg.sourcemap is False or cfg.sourcemap == "inline":
        return None
    if cfg.sourcemap is True:
        if cfg.output is None:
            return None
        return resolve_safe_path(cfg.root, cfg.output.with_name(f"{cfg.output.name}.map"))
    return resolve_safe_path(cfg.root, cfg.sourcemap)


def _render_pyproject_table(framework: Framework) -> str:
    sources_toml = ", ".join(json.dumps(src) for src in _FRAMEWORK_SOURCES[framework])
    return (
        "[tool.pywind]\n"
        f'input = "{_DEFAULT_INPUT_REL}"\n'
        f'output = "{_DEFAULT_OUTPUT_REL}"\n'
        f"sources = [{sources_toml}]\n"
        "minify = true\n"
    )


def _format_build_report(result: CompileResult, output_display: str) -> str:
    stats = result.stats
    raw_kb = stats.raw_bytes / 1024.0
    gzip_kb = stats.gzip_bytes / 1024.0
    lines = [
        f"Output: {output_display}",
        (
            f"Size: {stats.raw_bytes} bytes ({raw_kb:.2f} KB), "
            f"gzip: {stats.gzip_bytes} bytes ({gzip_kb:.2f} KB)"
        ),
        f"Files: {stats.files_scanned} scanned, {stats.files_cached} cached",
        (f"Utilities: {stats.utilities_emitted} emitted ({stats.candidates_found} candidates)"),
        f"Elapsed: {stats.elapsed_ms:.1f} ms",
    ]
    if stats.top_utilities:
        lines.append("Top utilities:")
        for name, count in stats.top_utilities:
            lines.append(f"  {name} ({count})")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pywind",
        description="Pure-Python Tailwind CSS v4 compiler.",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init", help="Initialize PyWind configuration and input CSS.")

    build_parser = subparsers.add_parser("build", help="Compile CSS from project sources.")
    build_parser.add_argument("-i", "--input", dest="input", type=str, default=None, metavar="PATH")
    build_parser.add_argument(
        "-o", "--output", dest="output", type=str, default=None, metavar="PATH"
    )
    build_parser.add_argument("--minify", action=argparse.BooleanOptionalAction, default=None)
    build_parser.add_argument("--check", action="store_true", default=False)
    build_parser.add_argument("--report", action="store_true", default=False)
    build_parser.add_argument(
        "--sourcemap",
        nargs="?",
        const=True,
        default=None,
        metavar="MODE_OR_PATH",
    )

    watch_parser = subparsers.add_parser("watch", help="Watch sources and rebuild incrementally.")
    watch_parser.add_argument("-i", "--input", dest="input", type=str, default=None, metavar="PATH")
    watch_parser.add_argument(
        "-o", "--output", dest="output", type=str, default=None, metavar="PATH"
    )
    watch_parser.add_argument("--minify", action=argparse.BooleanOptionalAction, default=None)
    watch_parser.add_argument(
        "--poll-interval",
        dest="poll_interval",
        type=_parse_poll_interval,
        default=_DEFAULT_POLL_INTERVAL,
        metavar="SECONDS",
    )
    watch_parser.add_argument(
        "--backend",
        choices=("auto", "watchfiles", "poll"),
        default="auto",
    )

    doctor_parser = subparsers.add_parser("doctor", help="Audit templates and CSS for issues.")
    doctor_parser.add_argument(
        "-i", "--input", dest="input", type=str, default=None, metavar="PATH"
    )
    doctor_parser.add_argument(
        "-o", "--output", dest="output", type=str, default=None, metavar="PATH"
    )
    doctor_parser.add_argument("--strict", action="store_true", default=False)

    return parser


def _check_in_root_dangling_symlinks(root: Path, candidate: Path, *, label: str) -> None:
    if candidate.is_absolute():
        if not candidate.is_relative_to(root):
            return
        rel_parts = candidate.relative_to(root).parts
    else:
        rel_parts = candidate.parts
    current = root
    depth = 0
    for part in rel_parts:
        if part in ("", "."):
            continue
        if part == "..":
            if depth == 0:
                return
            current = current.parent
            depth -= 1
            continue
        current = current / part
        depth += 1
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            return
        except NotADirectoryError as exc:
            raise ConfigError(f"{label} path parent is not a directory: {current.parent}") from exc
        except OSError as exc:
            raise ConfigError(f"{label} symlink is broken or unreadable: {current}") from exc
        if stat.S_ISLNK(st.st_mode):
            resolved = resolve_safe_path(root, current)
            if not resolved.exists():
                raise ConfigError(f"{label} symlink is broken or unreadable: {current}")
            current = resolved
            depth = len(resolved.relative_to(root).parts)


def _cmd_init() -> int:
    root = Path.cwd().resolve(strict=False)
    pyproject_link = root / "pyproject.toml"
    if pyproject_link.is_symlink() and not pyproject_link.exists():
        raise ConfigError(f"Config symlink is broken or unreadable: {pyproject_link}")
    pyproject_path = resolve_safe_path(root, "pyproject.toml")
    if pyproject_path.exists() and not pyproject_path.is_file():
        raise ConfigError(f"Config path is not a file: {pyproject_path}")

    framework = detect_framework(root)
    existing: str | None = None
    has_pywind_table = False
    pywind_table: dict[str, object] | None = None
    if pyproject_path.exists():
        existing = pyproject_path.read_bytes().decode("utf-8")
        try:
            parsed = tomllib.loads(existing)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"Invalid TOML in {pyproject_path}: {exc}") from exc
        tool = parsed.get("tool")
        if tool is not None and not isinstance(tool, dict):
            raise ConfigError("[tool] in pyproject.toml must be a table.")
        if isinstance(tool, dict) and "pywind" in tool:
            has_pywind_table = True
            raw_table = tool["pywind"]
            if isinstance(raw_table, dict):
                pywind_table = raw_table

    raw_input_candidate: Path | None = None
    if has_pywind_table and pywind_table is not None:
        if "input" not in pywind_table:
            raw_input_candidate = Path(_DEFAULT_INPUT_REL)
        else:
            raw_in_val = pywind_table["input"]
            if isinstance(raw_in_val, str) and raw_in_val and "\x00" not in raw_in_val:
                raw_input_candidate = Path(raw_in_val)
    elif not has_pywind_table:
        raw_input_candidate = Path(_DEFAULT_INPUT_REL)

    if raw_input_candidate is not None:
        _check_in_root_dangling_symlinks(root, raw_input_candidate, label="Input CSS")

    if has_pywind_table:
        existing_cfg = load_config(root=root)
        target_input = (
            existing_cfg.input
            if existing_cfg.input is not None
            else resolve_safe_path(root, _DEFAULT_INPUT_REL)
        )
    else:
        target_input = resolve_safe_path(root, _DEFAULT_INPUT_REL)

    if target_input.exists() and not target_input.is_file():
        raise ConfigError(f"Input CSS path is not a file: {target_input}")

    created_input = False
    if not target_input.exists():
        _atomic_write_text(target_input, _DEFAULT_INPUT_CSS)
        created_input = True

    updated_pyproject = False
    if not has_pywind_table:
        newline = "\r\n" if (existing is not None and "\r\n" in existing) else "\n"
        block = _render_pyproject_table(framework).replace("\n", newline)
        if existing is None or not existing.strip():
            new_text = block
        elif existing.endswith(("\r\n\r\n", "\n\n")):
            new_text = f"{existing}{block}"
        elif existing.endswith(("\r\n", "\n")):
            new_text = f"{existing}{newline}{block}"
        else:
            new_text = f"{existing}{newline}{newline}{block}"
        tomllib.loads(new_text)
        _atomic_write_text(pyproject_path, new_text)
        updated_pyproject = True

    rel_in = _display_path(target_input, root)
    rel_toml = _display_path(pyproject_path, root)
    sys.stdout.write(f"Detected framework: {framework}\n")
    sys.stdout.write(f"Created {rel_in}\n" if created_input else f"Preserved existing {rel_in}\n")
    sys.stdout.write(
        f"Updated {rel_toml}\n"
        if updated_pyproject
        else f"Preserved existing [tool.pywind] in {rel_toml}\n"
    )
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    cfg = _apply_config_overrides(
        load_config(),
        input_arg=args.input,
        output_arg=args.output,
        minify_arg=args.minify,
        sourcemap_arg=args.sourcemap,
    )
    if cfg.input is not None and cfg.input.is_dir():
        sys.stderr.write(
            f"error: Input CSS path is a directory: {_display_path(cfg.input, cfg.root)}\n"
        )
        return 1
    if args.check:
        if cfg.output is None:
            sys.stderr.write(
                "error: --check requires an output path (-o/--output or [tool.pywind].output).\n"
            )
            return 1
        result = compile_project(cfg, root=cfg.root, write=False)
        rel_out = _display_path(cfg.output, cfg.root)
        try:
            existing_css = _read_bytes_safe(cfg.output, label="Output CSS")
        except IsADirectoryError:
            sys.stderr.write(f"error: Output CSS path is a directory: {rel_out}\n")
            return 1
        except FileNotFoundError:
            sys.stderr.write(f"error: Output CSS is missing: {rel_out}\n")
            return 1
        except (ConfigError, OSError) as exc:
            sys.stderr.write(f"error: {str(exc).replace(str(cfg.output), rel_out)}\n")
            return 1
        if existing_css != result.css.encode("utf-8"):
            sys.stderr.write(f"error: Output CSS is stale: {rel_out}\n")
            return 1

        target_map = _expected_external_map_path(cfg, has_source_map=result.source_map is not None)
        if target_map is not None and result.source_map is not None:
            rel_map = _display_path(target_map, cfg.root)
            try:
                existing_map = _read_bytes_safe(target_map, label="Source map output")
            except IsADirectoryError:
                sys.stderr.write(f"error: Source map output path is a directory: {rel_map}\n")
                return 1
            except FileNotFoundError:
                sys.stderr.write(f"error: Source map is missing: {rel_map}\n")
                return 1
            except (ConfigError, OSError) as exc:
                sys.stderr.write(f"error: {str(exc).replace(str(target_map), rel_map)}\n")
                return 1
            if existing_map != result.source_map.encode("utf-8"):
                sys.stderr.write(f"error: Source map is stale: {rel_map}\n")
                return 1

        if args.report:
            sys.stdout.write(_format_build_report(result, rel_out))
        return 0

    if cfg.output is None:
        if cfg.sourcemap is True or isinstance(cfg.sourcemap, Path):
            sys.stderr.write(
                "error: External sourcemap requires an output path "
                "(-o/--output or [tool.pywind].output).\n"
            )
            return 1
        result = compile_project(cfg, root=cfg.root, write=False)
        sys.stdout.write(result.css)
        if args.report:
            sys.stderr.write(_format_build_report(result, "<stdout>"))
        return 0

    result = compile_project(cfg, root=cfg.root, write=True)
    if args.report:
        sys.stdout.write(_format_build_report(result, _display_path(cfg.output, cfg.root)))
    return 0


def _cmd_watch(args: argparse.Namespace) -> int:
    cfg = _apply_config_overrides(
        load_config(),
        input_arg=args.input,
        output_arg=args.output,
        minify_arg=args.minify,
    )
    if cfg.input is not None:
        rel_in = _display_path(cfg.input, cfg.root)
        resolved_in = resolve_safe_path(cfg.root, cfg.input)
        try:
            st = os.lstat(resolved_in)
        except FileNotFoundError:
            sys.stderr.write(f"error: Input CSS file not found: {rel_in}\n")
            return 1
        except OSError as exc:
            safe_msg = str(exc).replace(str(resolved_in), rel_in).replace(str(cfg.input), rel_in)
            sys.stderr.write(f"error: Unable to inspect input CSS '{rel_in}': {safe_msg}\n")
            return 1
        if stat.S_ISDIR(st.st_mode):
            sys.stderr.write(f"error: Input CSS path is a directory: {rel_in}\n")
            return 1
        if not stat.S_ISREG(st.st_mode):
            sys.stderr.write(f"error: Input CSS path is not a regular file: {rel_in}\n")
            return 1
    output_path = cfg.output
    if output_path is None:
        sys.stderr.write(
            "error: watch requires an output path (-o/--output or [tool.pywind].output).\n"
        )
        return 1
    if output_path.is_dir():
        sys.stderr.write(
            f"error: Output CSS path is a directory: {_display_path(output_path, cfg.root)}\n"
        )
        return 1

    rel_out = _display_path(output_path, cfg.root)

    def _on_build(result: CompileResult) -> None:
        sys.stdout.write(
            f"Built {rel_out} ({result.stats.raw_bytes} bytes, {result.stats.elapsed_ms:.1f} ms)\n"
        )
        sys.stdout.flush()

    from pywind.watcher import watch_project

    try:
        watch_project(
            cfg,
            poll_interval=args.poll_interval,
            on_build=_on_build,
            backend=args.backend,
        )
    except KeyboardInterrupt:
        return 0
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _apply_config_overrides(
        load_config(),
        input_arg=args.input,
        output_arg=args.output,
    )
    from pywind.doctor import diagnose_project, format_report

    report = diagnose_project(cfg, strict=args.strict)
    sys.stdout.write(format_report(report, root=cfg.root) + "\n")
    return report.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    """Run the PyWind CLI and return a process exit code."""
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1

    handlers = {
        "init": lambda: _cmd_init(),
        "build": lambda: _cmd_build(args),
        "watch": lambda: _cmd_watch(args),
        "doctor": lambda: _cmd_doctor(args),
    }
    try:
        return handlers[args.command]()
    except KeyboardInterrupt:
        return 130
    except (PyWindError, OSError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = [
    "main",
]
