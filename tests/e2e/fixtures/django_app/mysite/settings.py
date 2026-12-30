"""Django 6.1-compatible settings for PyWind opaque-box E2E tests."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_TEST_KEY", "".join(["pywind-", "e2e-", "fixture-", "key"]))
MODE = os.environ.get("PYWIND_TEST_MODE", "path")
DEBUG = MODE not in ("manifest", "whitenoise")
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.staticfiles",
    "pywind.django",
    "storefront",
    "billing",
]

MIDDLEWARE = [
    "django.middleware.common.CommonMiddleware",
]

if MODE == "whitenoise":
    MIDDLEWARE.insert(0, "whitenoise.middleware.WhiteNoiseMiddleware")

ROOT_URLCONF = "mysite.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    }
]

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

if MODE == "manifest":
    STORAGES: dict[str, dict[str, str]] = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
    }
else:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }

PYWIND: Any
if MODE == "missing":
    pass
elif MODE == "str":
    PYWIND = {
        "INPUT": str(BASE_DIR / "styles/app.css"),
        "OUTPUT": "css/pywind.css",
        "SOURCES": ["*/templates/**/*.html", "*/forms.py"],
    }
elif MODE == "minify_true":
    PYWIND = {
        "INPUT": BASE_DIR / "styles/app.css",
        "OUTPUT": "css/pywind.css",
        "SOURCES": ["*/templates/**/*.html", "*/forms.py"],
        "MINIFY": True,
    }
elif MODE == "minify_false":
    PYWIND = {
        "INPUT": BASE_DIR / "styles/app.css",
        "OUTPUT": "css/pywind.css",
        "SOURCES": ["*/templates/**/*.html", "*/forms.py"],
        "MINIFY": False,
    }
elif MODE == "missing_input":
    PYWIND = {
        "INPUT": BASE_DIR / "styles/does_not_exist.css",
        "OUTPUT": "css/pywind.css",
        "SOURCES": ["*/templates/**/*.html"],
    }
elif MODE == "bad_output":
    PYWIND = {
        "INPUT": BASE_DIR / "styles/app.css",
        "OUTPUT": "../outside.css",
        "SOURCES": ["*/templates/**/*.html"],
    }
elif MODE == "invalid_type":
    PYWIND = "not-a-dict"
elif MODE == "invalid_input_type":
    PYWIND = {
        "INPUT": 12345,
        "OUTPUT": "css/pywind.css",
        "SOURCES": ["*/templates/**/*.html"],
    }
elif MODE == "empty_sources":
    PYWIND = {
        "INPUT": BASE_DIR / "styles/app.css",
        "OUTPUT": "css/pywind.css",
        "SOURCES": [],
    }
else:
    PYWIND = {
        "INPUT": BASE_DIR / "styles/app.css",
        "OUTPUT": "css/pywind.css",
        "SOURCES": ["*/templates/**/*.html", "*/forms.py"],
    }
