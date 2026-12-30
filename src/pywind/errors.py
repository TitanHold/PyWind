"""Exception hierarchy for PyWind."""

from __future__ import annotations


class PyWindError(Exception):
    """Base exception for all PyWind errors."""


class ConfigError(PyWindError):
    """Raised for invalid configuration, TOML syntax errors, or unsafe paths."""


class CSSParseError(PyWindError):
    """Raised when CSS input or a PyWind directive cannot be parsed."""

    def __init__(
        self,
        message: str,
        line: int | None = None,
        column: int | None = None,
        source: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.line = line
        self.column = column
        self.source = source

    def __str__(self) -> str:
        src = self.source if self.source else None
        if src is not None and self.line is not None and self.column is not None:
            return f"{src}:{self.line}:{self.column}: {self.message}"
        if src is not None and self.line is not None:
            return f"{src}:{self.line}: {self.message}"
        if src is not None and self.column is not None:
            return f"{src} (column {self.column}): {self.message}"
        if src is not None:
            return f"{src}: {self.message}"
        if self.line is not None and self.column is not None:
            return f"line {self.line}:{self.column}: {self.message}"
        if self.line is not None:
            return f"line {self.line}: {self.message}"
        if self.column is not None:
            return f"column {self.column}: {self.message}"
        return self.message


class CompileError(PyWindError):
    """Raised when utility resolution or CSS emission fails."""


class IntegrationError(PyWindError):
    """Raised for misconfigured framework integrations."""


__all__ = [
    "CSSParseError",
    "CompileError",
    "ConfigError",
    "IntegrationError",
    "PyWindError",
]
