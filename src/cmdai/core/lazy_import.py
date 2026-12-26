"""Load heavy third-party packages on first use instead of at startup."""

from __future__ import annotations

import importlib
import importlib.util
from typing import Any, Callable, Optional


def _installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


class LazyModule:
    """Stand-in that imports the real module when an attribute is first used."""

    def __init__(self, name: str):
        self.__dict__["_lazy_name"] = name

    def __getattr__(self, attr: str) -> Any:
        # import_module takes the import lock, so concurrent first use is safe.
        return getattr(importlib.import_module(self.__dict__["_lazy_name"]), attr)


def lazy_module(name: str) -> Any:
    """Return a lazy stand-in for the module, or None when it is not installed."""
    return LazyModule(name) if _installed(name) else None


def lazy_callable(module: str, attr: str) -> Optional[Callable[..., Any]]:
    """Return a function that forwards to `module.attr`, or None when not installed."""
    if not _installed(module):
        return None

    def call(*args: Any, **kwargs: Any) -> Any:
        return getattr(importlib.import_module(module), attr)(*args, **kwargs)

    return call
