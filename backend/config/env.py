import os
from pathlib import Path
from django.core.exceptions import ImproperlyConfigured


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise ImproperlyConfigured(f"Missing required setting: {name}")
    return value


def boolean(name, default=False):
    value = os.environ.get(name, str(default)).strip().lower()
    if value not in {"true", "false", "1", "0"}:
        raise ImproperlyConfigured(f"Invalid boolean setting: {name}")
    return value in {"true", "1"}


def absolute_path(name, default):
    path = Path(os.environ.get(name, str(default))).expanduser()
    if not path.is_absolute():
        raise ImproperlyConfigured(f"Setting must be an absolute path: {name}")
    return path
