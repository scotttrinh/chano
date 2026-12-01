"""Typed page metadata passed from HTML views to layouts via ``Rendered[PageMeta]``."""

from __future__ import annotations

from typing import Literal

from msgspec import Struct


class PageMeta(Struct, frozen=True):
    title: str
    active_nav: Literal["incidents", "services", ""] = ""
