from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class StaticFile:
    """One file generated under ``static/`` at build time."""

    path: str
    """Destination path relative to ``static/``, in POSIX form."""
    content: str | bytes
    """File content. Text is written as UTF-8; bytes are written unchanged."""

    @property
    def data(self) -> bytes:
        """The exact bytes written to disk."""
        if isinstance(self.content, bytes):
            return self.content
        return self.content.encode("utf-8")


def _sort_keys(value: object) -> object:
    """Recursively sort dict keys, keeping mixed key types like ``1`` and ``"1"``
    distinct."""
    if isinstance(value, dict):
        items = [(key, _sort_keys(item)) for key, item in value.items()]
        try:
            items.sort(key=lambda pair: pair[0])
        except TypeError:
            items.sort(key=lambda pair: (str(pair[0]), type(pair[0]).__qualname__))
        return dict(items)
    if isinstance(value, list):
        return [_sort_keys(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sort_keys(item) for item in value)
    return value


def dump_json(value: object, *, indent: int | None = None) -> str:
    """Serialize ``value`` with deterministic key ordering."""
    try:
        return json.dumps(value, indent=indent, sort_keys=True)
    except TypeError:
        return json.dumps(_sort_keys(value), indent=indent)


def static_prefix(base_path: str) -> str:
    """Directory under ``static/`` for ``base_path``: ``""`` or ``"api/"``."""
    return f"{base_path.lstrip('/')}/" if base_path else ""
