"""PyWind: pure-Python Tailwind CSS v4 compiler with zero runtime dependencies."""

from pywind.compiler import CompileResult, CompileStats, compile, compile_file, compile_project
from pywind.config import PyWindConfig, detect_framework, load_config, resolve_safe_path
from pywind.errors import (
    CompileError,
    ConfigError,
    CSSParseError,
    IntegrationError,
    PyWindError,
)
from pywind.merge import tw, tw_merge

__version__ = "0.1.0"

__all__ = [
    "CSSParseError",
    "CompileError",
    "CompileResult",
    "CompileStats",
    "ConfigError",
    "IntegrationError",
    "PyWindConfig",
    "PyWindError",
    "__version__",
    "compile",
    "compile_file",
    "compile_project",
    "detect_framework",
    "load_config",
    "resolve_safe_path",
    "tw",
    "tw_merge",
]
