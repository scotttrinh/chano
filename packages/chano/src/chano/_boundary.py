"""Folder-scoped route configuration and hooks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from chano._paths import parse_boundary_segment
from chano.layouts import Layout
from chano.module_config import _FunctionSettings
from chano.requests import Request
from chano.responses import Response
from chano.security import CrossOrigin

type CallNext = Callable[[Request], Awaitable[Response]]
type Guard = Callable[..., object]
type Recover = Callable[[Request, Any], Response | Awaitable[Response]]
type Wrap = Callable[[Request, CallNext], Awaitable[Response]]


@dataclass(frozen=True, init=False)
class Bundle(_FunctionSettings):
    """Shared resources for bundled routes; duration takes seconds or a timedelta."""


@dataclass(frozen=True)
class Boundary:
    """Folder-scoped guards, recover, wrap, layouts, cross-origin, bundling,
    and optional URL segment override."""

    guards: Sequence[Guard] = ()
    recover: Sequence[Recover] = ()
    wrap: Sequence[Wrap] = ()
    layouts: Sequence[Layout] = ()
    cross_origin: CrossOrigin | None = None
    bundle: bool | Bundle | None = None
    segment: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "guards", tuple(self.guards))
        object.__setattr__(self, "recover", tuple(self.recover))
        object.__setattr__(self, "wrap", tuple(self.wrap))
        object.__setattr__(self, "layouts", tuple(self.layouts))
        if self.bundle is not None and not isinstance(self.bundle, (bool, Bundle)):
            raise TypeError(
                "invalid `bundle` in Boundary: expected bool, Bundle, or None, "
                f"got {self.bundle!r}"
            )
        if self.segment is not None:
            parse_boundary_segment(self.segment)
