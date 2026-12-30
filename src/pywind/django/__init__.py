"""Django integration package for PyWind.

This package intentionally avoids importing Django at package import time so
``import pywind.django`` works in zero-dependency environments.
"""

from __future__ import annotations

__all__: tuple[str, ...] = ()
