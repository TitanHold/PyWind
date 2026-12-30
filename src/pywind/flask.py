"""Flask extension and lazy Click CLI integration for PyWind.

Neither ``flask`` nor ``click`` is imported at module import time; importing
``pywind.flask`` succeeds in zero-dependency environments and raises
``IntegrationError`` only when an optional dependency is actually needed.
"""

from __future__ import annotations

import os
import re
import stat
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from pywind.asgi import (
    _CSS_CONTENT_TYPE,
    _AssetStore,
    _etag_matches,
    _read_css_file_safe,
    _validate_control_free,
    _validate_root,
    _validate_route,
    _validate_sources,
    _validate_theme,
)
from pywind.cache import CandidateCache
from pywind.compiler import (
    _DEFAULT_STYLESHEET,
    _compile_impl,
    _ensure_distinct_output_paths,
    _resolve_map_output_path,
    _target_map_path,
    _validate_cache_dir,
    _validate_sourcemap_mode,
    _write_outputs,
)
from pywind.config import SourceMapMode, load_config, resolve_safe_path
from pywind.errors import ConfigError, IntegrationError, PyWindError
from pywind.merge import tw_merge

if TYPE_CHECKING:
    from click import Group

    pywind_cli: Group

_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_FILENAME_PLACEHOLDER_RE = re.compile(r"<(?:string:)?filename>")
_FILENAME_FORBIDDEN_CHARS = frozenset("?#\"'<>")
_CACHED_CLI: Any = None


@dataclass(frozen=True, slots=True)
class _BoundApp:
    """Snapshot of the most recently bound Flask app's effective settings."""

    store: _AssetStore
    app: Any
    route: str
    filename: str
    dev: bool | None


def _import_flask() -> Any:
    try:
        import flask
    except ImportError as exc:
        raise IntegrationError(
            "Flask is required for pywind.flask.PyWind. Install 'pywind-css[flask]'."
        ) from exc
    return flask


def _import_click() -> Any:
    try:
        import click
    except ImportError as exc:
        raise IntegrationError(
            "Click is required for pywind.flask.pywind_cli. Install 'pywind-css[flask]'."
        ) from exc
    return click


def _validate_filename(filename: str) -> str:
    if not isinstance(filename, str) or not filename:
        raise IntegrationError("filename must be a non-empty string.")
    _validate_control_free(filename, "filename")
    if any(ch.isspace() for ch in filename):
        raise IntegrationError(f"filename must not contain whitespace: {filename!r}")
    if any(ch in _FILENAME_FORBIDDEN_CHARS for ch in filename):
        raise IntegrationError(
            f"filename must not contain URL or HTML metacharacters: {filename!r}"
        )
    if filename in (".", "..") or "/" in filename or "\\" in filename:
        raise IntegrationError(f"filename must be a single safe basename: {filename!r}")
    if _WINDOWS_DRIVE_RE.match(filename):
        raise IntegrationError(f"filename must not include a drive prefix: {filename!r}")
    return filename


def _validate_flask_route(route: str) -> str:
    validated = _validate_route(route, allow_angle_brackets=True)
    if "<path:" in validated:
        raise IntegrationError(f"Flask route must not use a <path:...> converter: {route!r}")
    matches = _FILENAME_PLACEHOLDER_RE.findall(validated)
    if len(matches) != 1:
        raise IntegrationError(
            f"Flask route must include exactly one <filename> placeholder: {route!r}"
        )
    remainder = _FILENAME_PLACEHOLDER_RE.sub("", validated, count=1)
    if "<" in remainder or ">" in remainder:
        raise IntegrationError(
            f"Flask route must only contain a single <filename> placeholder: {route!r}"
        )
    return validated


def _validate_endpoint(endpoint: str) -> str:
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise IntegrationError("endpoint must be a non-empty string.")
    return _validate_control_free(endpoint, "endpoint")


def _reject_dir_like_path(raw: str, *, label: str) -> None:
    if raw.endswith(("/", "\\", "/.", "\\.", "/..", "\\..")) or raw in (".", ".."):
        raise ConfigError(
            f"{label} must not end with a path separator or directory marker: {raw!r}"
        )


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


def _parse_cli_sourcemap(raw: str | None, root: Path) -> SourceMapMode | None:
    if raw is None:
        return None
    _validate_control_free(raw, "--sourcemap")
    if not raw.strip():
        raise ConfigError("--sourcemap must not be empty.")
    if raw != raw.strip():
        raise ConfigError(f"--sourcemap must not have leading or trailing whitespace: {raw!r}")
    lowered = raw.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if raw == "inline":
        return "inline"
    if lowered == "inline":
        raise ConfigError(f"--sourcemap inline mode must be exact lowercase 'inline', not {raw!r}.")
    _reject_dir_like_path(raw, label="Source map path")
    return resolve_safe_path(root, raw)


def _check_output_target(path: Path, *, label: str) -> None:
    try:
        st = path.stat()
    except FileNotFoundError:
        st = None
    except OSError as exc:
        raise IntegrationError(f"{label} path could not be accessed: {path}") from exc
    if st is not None:
        if stat.S_ISDIR(st.st_mode):
            raise IntegrationError(f"{label} path is a directory: {path}")
        return
    for parent in path.parents:
        try:
            pst = parent.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise IntegrationError(
                f"{label} parent directory could not be accessed: {parent}"
            ) from exc
        if not stat.S_ISDIR(pst.st_mode):
            raise IntegrationError(f"{label} parent path is not a directory: {parent}")
        break


def _validate_output_targets(output_path: Path, target_map: Path | None) -> None:
    _ensure_distinct_output_paths(output_path, target_map)
    if target_map is not None:
        try:
            resolved_out = output_path.resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"Failed to resolve path '{output_path}': {exc}") from exc
        try:
            resolved_map = target_map.resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise ConfigError(f"Failed to resolve path '{target_map}': {exc}") from exc
        if resolved_out in resolved_map.parents or resolved_map in resolved_out.parents:
            raise ConfigError(
                f"Output CSS path {output_path} and source map output path {target_map} "
                "must not be parent/child paths."
            )
    _check_output_target(output_path, label="Output CSS")
    if target_map is not None:
        _check_output_target(target_map, label="Source map output")


def _build_pywind_cli() -> Any:
    click = _import_click()

    def build_command(
        input_path: str | None,
        output_path: str | None,
        minify: bool | None,
        sourcemap: str | None,
    ) -> None:
        """Compile project CSS using ``[tool.pywind]`` in ``pyproject.toml``."""
        try:
            cfg = load_config()
            effective_root = resolve_safe_path(cfg.root, ".")
            pywind_table: dict[str, object] | None = None
            if output_path is not None:
                _reject_dir_like_path(output_path, label="Output CSS path")
            elif cfg.output is not None:
                pywind_table = _read_pyproject_pywind_table(effective_root)
                raw_toml_out = pywind_table.get("output") if pywind_table is not None else None
                if isinstance(raw_toml_out, str):
                    _reject_dir_like_path(raw_toml_out, label="Output CSS path")
            if sourcemap is None and isinstance(cfg.sourcemap, Path):
                if pywind_table is None:
                    pywind_table = _read_pyproject_pywind_table(effective_root)
                raw_toml_sm = pywind_table.get("sourcemap") if pywind_table is not None else None
                if isinstance(raw_toml_sm, str):
                    _reject_dir_like_path(raw_toml_sm, label="Source map path")
            if input_path is not None:
                cfg = replace(cfg, input=resolve_safe_path(effective_root, input_path))
            if output_path is not None:
                cfg = replace(cfg, output=resolve_safe_path(effective_root, output_path))
            if minify is not None:
                cfg = replace(cfg, minify=minify)
            parsed_map = _parse_cli_sourcemap(sourcemap, effective_root)
            if parsed_map is not None:
                cfg = replace(cfg, sourcemap=parsed_map)

            resolved_input: Path | None = (
                resolve_safe_path(effective_root, cfg.input) if cfg.input is not None else None
            )
            resolved_output: Path | None = (
                resolve_safe_path(effective_root, cfg.output) if cfg.output is not None else None
            )
            validated_cache_dir: Path | None = (
                resolve_safe_path(effective_root, cfg.cache_dir)
                if cfg.cache_dir is not None
                else None
            )
            if validated_cache_dir is not None:
                _validate_cache_dir(validated_cache_dir)
            validated_sm = _validate_sourcemap_mode(cfg.sourcemap)
            if resolved_output is None and (validated_sm is True or isinstance(validated_sm, Path)):
                raise ConfigError(
                    "External sourcemap requires an output path "
                    "(-o/--output or [tool.pywind].output)."
                )
            effective_sm, map_output_path = _resolve_map_output_path(
                validated_sm,
                resolved_output,
                effective_root,
            )

            if resolved_output is not None:
                target_map = _target_map_path(
                    output_path=resolved_output,
                    sourcemap=effective_sm,
                    map_output_path=map_output_path,
                    has_source_map=True,
                )
                _validate_output_targets(resolved_output, target_map)

            if resolved_input is not None:
                input_label: object = input_path if input_path is not None else cfg.input
                css_text = _read_css_file_safe(
                    resolved_input,
                    input_label,
                    error_prefix="Input CSS",
                )
                parse_source = str(resolved_input)
                logical_source = resolved_input.relative_to(effective_root).as_posix()
            else:
                css_text = _DEFAULT_STYLESHEET
                parse_source = "<default>"
                logical_source = "<default>"

            owned_cache: CandidateCache | None = None
            if validated_cache_dir is not None:
                owned_cache = CandidateCache(validated_cache_dir, root=effective_root)
                owned_cache.load()

            result = _compile_impl(
                css_text,
                parse_source=parse_source,
                logical_source=logical_source,
                input_path=resolved_input,
                sources=cfg.sources,
                classes=None,
                theme=None,
                explicit_root=effective_root,
                minify=cfg.minify,
                sourcemap=effective_sm,
                output_path=resolved_output,
                preflight=True,
                cache=owned_cache,
                disable_sources_on_source_none=True,
            )

            if resolved_output is not None:
                _write_outputs(
                    result,
                    output_path=resolved_output,
                    sourcemap=effective_sm,
                    map_output_path=map_output_path,
                )

            if owned_cache is not None:
                owned_cache.save()
        except (PyWindError, OSError, UnicodeDecodeError) as exc:
            raise click.ClickException(str(exc)) from exc
        destination = str(resolved_output) if resolved_output is not None else "<memory>"
        click.echo(
            f"Built {destination} ({result.stats.raw_bytes} bytes, "
            f"{result.stats.gzip_bytes} bytes gzip)"
        )

    group = click.Group(name="pywind", help="PyWind CSS build commands.")
    build_cmd = click.Command(
        name="build",
        callback=build_command,
        help="Compile project CSS using [tool.pywind] in pyproject.toml.",
        params=[
            click.Option(
                ["-i", "--input", "input_path"],
                default=None,
                help="Input CSS file path.",
            ),
            click.Option(
                ["-o", "--output", "output_path"],
                default=None,
                help="Output CSS file path.",
            ),
            click.Option(
                ["--minify/--no-minify"],
                default=None,
                help="Override minification setting from pyproject.toml.",
            ),
            click.Option(
                ["--sourcemap"],
                default=None,
                help="Override source map mode (true, false, inline, or relative path).",
            ),
        ],
    )
    group.add_command(build_cmd)
    return group


class PyWind:
    """Flask extension serving compiled PyWind CSS and exposing ``tw_merge`` in Jinja."""

    def __init__(
        self,
        app: Any = None,
        *,
        sources: Sequence[str] | None = None,
        input_css: str | os.PathLike[str] | None = None,
        route: str = "/_pywind/<filename>",
        endpoint: str = "pywind",
        filename: str = "app.css",
        minify: bool | None = None,
        root: str | os.PathLike[str] | None = None,
        dev: bool | None = None,
        theme: Mapping[str, str] | None = None,
    ) -> None:
        if minify is not None and not isinstance(minify, bool):
            raise IntegrationError("minify must be a bool or None.")
        if dev is not None and not isinstance(dev, bool):
            raise IntegrationError("dev must be a bool or None.")
        self._root = _validate_root(root) if root is not None else None
        self._sources = _validate_sources(sources, root=self._root) if sources is not None else None
        self._input_css = input_css
        self.route = _validate_flask_route(route)
        self.endpoint = _validate_endpoint(endpoint)
        self.filename = _validate_filename(filename)
        self._minify = minify
        self._dev = dev
        self._theme = _validate_theme(theme)
        self._last_binding: _BoundApp | None = None
        if app is not None:
            self.init_app(app)

    def init_app(
        self,
        app: Any,
        *,
        sources: Sequence[str] | None = None,
        input_css: str | os.PathLike[str] | None = None,
        route: str | None = None,
        endpoint: str | None = None,
        filename: str | None = None,
        minify: bool | None = None,
        root: str | os.PathLike[str] | None = None,
        dev: bool | None = None,
        theme: Mapping[str, str] | None = None,
    ) -> None:
        """Bind PyWind CSS serving and the ``tw_merge`` Jinja global to ``app``."""
        flask = _import_flask()

        eff_route = _validate_flask_route(route) if route is not None else self.route
        eff_endpoint = _validate_endpoint(endpoint) if endpoint is not None else self.endpoint
        eff_filename = _validate_filename(filename) if filename is not None else self.filename
        eff_root = (
            _validate_root(root)
            if root is not None
            else (self._root if self._root is not None else Path.cwd().resolve(strict=False))
        )
        eff_minify = self._minify if minify is None else minify
        if eff_minify is not None and not isinstance(eff_minify, bool):
            raise IntegrationError("minify must be a bool or None.")
        eff_dev = self._dev if dev is None else dev
        if eff_dev is not None and not isinstance(eff_dev, bool):
            raise IntegrationError("dev must be a bool or None.")
        eff_theme = _validate_theme(theme) if theme is not None else self._theme

        eff_input: str | os.PathLike[str] | None = (
            input_css if input_css is not None else self._input_css
        )
        eff_sources: Sequence[str] | None = (
            _validate_sources(sources, root=eff_root) if sources is not None else self._sources
        )

        # Read pyproject.toml defaults only when input_css/sources were omitted;
        # never override minify=None so ENV=prod auto-minification still applies.
        if eff_input is None or eff_sources is None:
            cfg = load_config(root=eff_root)
            if eff_input is None and cfg.input is not None:
                eff_input = cfg.input
            if eff_sources is None and cfg.sources:
                eff_sources = cfg.sources

        store = _AssetStore(
            sources=eff_sources,
            input_css=eff_input,
            minify=eff_minify,
            root=eff_root,
            dev=eff_dev,
            theme=eff_theme,
        )
        store.ensure_input_file()

        def serve_pywind_css(filename: str) -> Any:
            if (
                "/" in filename
                or "\\" in filename
                or filename in (".", "..")
                or "\x00" in filename
                or filename != eff_filename
            ):
                flask.abort(404)

            use_dev = bool(app.debug) if eff_dev is None else eff_dev
            asset = store.get_asset(dev=use_dev)

            raw_inm = flask.request.headers.getlist("If-None-Match")
            if raw_inm and _etag_matches(asset.etag, raw_inm):
                return flask.Response(
                    b"",
                    status=304,
                    headers=[
                        ("ETag", asset.etag),
                        ("Cache-Control", "no-cache"),
                    ],
                )

            body = b"" if flask.request.method == "HEAD" else asset.body
            response = flask.Response(
                body,
                status=200,
                mimetype="text/css",
                content_type=_CSS_CONTENT_TYPE,
            )
            response.headers["ETag"] = asset.etag
            response.headers["Cache-Control"] = "no-cache"
            response.headers["Content-Length"] = str(len(asset.body))
            return response

        app.add_url_rule(
            eff_route,
            endpoint=eff_endpoint,
            view_func=serve_pywind_css,
            methods=["GET", "HEAD"],
        )
        app.jinja_env.globals["tw_merge"] = tw_merge
        app.extensions["pywind"] = self
        self._last_binding = _BoundApp(
            store=store,
            app=app,
            route=eff_route,
            filename=eff_filename,
            dev=eff_dev,
        )

    def asset_url(self) -> str:
        """Return a cache-busted stylesheet URL for the most recently bound app."""
        binding = self._last_binding
        if binding is None:
            raise IntegrationError("PyWind extension has not been initialized with a Flask app.")
        use_dev = bool(binding.app.debug) if binding.dev is None else binding.dev
        encoded_filename = quote(binding.filename, safe="")
        rendered_route = _FILENAME_PLACEHOLDER_RE.sub(lambda _m: encoded_filename, binding.route)
        return binding.store.asset_url(rendered_route, dev=use_dev)


def __getattr__(name: str) -> Any:
    global _CACHED_CLI
    if name == "pywind_cli":
        if _CACHED_CLI is None:
            _CACHED_CLI = _build_pywind_cli()
        return _CACHED_CLI
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = (
    "PyWind",
    "pywind_cli",
)
