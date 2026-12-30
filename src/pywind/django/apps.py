"""Django ``AppConfig`` registering PyWind's staticfiles finder."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pywind.errors import IntegrationError

if TYPE_CHECKING:

    class _AppConfigBase:
        name: str
        verbose_name: str

    settings: Any
else:
    try:
        from django.apps import AppConfig as _AppConfigBase
        from django.conf import settings
    except ImportError as exc:
        raise IntegrationError(
            "Django is required for pywind.django.apps. Install 'pywind-css[django]'."
        ) from exc

_FINDER_PATH = "pywind.django.storage.PyWindFinder"


class PyWindConfig(_AppConfigBase):
    """Register ``PyWindFinder`` idempotently without mutating shared finder lists."""

    name = "pywind.django"
    label = "pywind_django"
    verbose_name = "PyWind"

    def ready(self) -> None:
        """Append ``PyWindFinder`` to ``settings.STATICFILES_FINDERS`` as a new tuple."""
        current = tuple(getattr(settings, "STATICFILES_FINDERS", ()))
        if _FINDER_PATH not in current:
            settings.STATICFILES_FINDERS = (*current, _FINDER_PATH)


__all__ = ("PyWindConfig",)
