"""Django template tags emitting linked or inline PyWind stylesheets."""

from __future__ import annotations

from typing import Any

from pywind.asgi import _neutralize_inline_style_css
from pywind.django.compiler import compile_django_css, get_pywind_settings
from pywind.errors import IntegrationError

try:
    from django import template
    from django.contrib.staticfiles.storage import staticfiles_storage
    from django.utils.html import format_html
    from django.utils.safestring import SafeString
except ImportError as exc:
    raise IntegrationError(
        "Django is required for pywind.django.templatetags.pywind. Install 'pywind-css[django]'."
    ) from exc

register = template.Library()


def pywind_css(*, inline: bool = False) -> Any:
    """Render a ``<link rel="stylesheet">`` or safe inline ``<style>`` for PyWind CSS."""
    if not isinstance(inline, bool):
        raise IntegrationError("pywind_css inline argument must be a bool.")
    cfg = get_pywind_settings()
    if inline:
        result = compile_django_css(inline=True)
        safe_css = _neutralize_inline_style_css(result.css)
        return format_html("<style>{}</style>", SafeString(safe_css))
    url = staticfiles_storage.url(cfg.output)
    return format_html('<link rel="stylesheet" href="{}">', url)


register.simple_tag(pywind_css)


__all__ = (
    "pywind_css",
    "register",
)
