"""Type-based HTML renderer registry for Chano HTMX responses."""

from __future__ import annotations

import html
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, get_origin

from chano.responses import HTMLResponse
from chano_htmx.responses import (
    OOB,
    Fragment,
    Partial,
    _render_html,
    _wrap_oob,
    _wrap_partial,
)

type RenderFn[T] = Callable[[T], str | Awaitable[str]]


class HtmxRenderer:
    """Registry-backed HTML renderer supporting sync/async handlers and generics."""

    def __init__(self) -> None:
        self._registry: dict[Any, Callable[[Any], str | Awaitable[str]]] = {}
        self._origin_registry: dict[Any, Callable[[Any], str | Awaitable[str]]] = {}

    def register[T](self, type_or_origin: Any) -> Callable[[RenderFn[T]], RenderFn[T]]:
        """Register a sync or async renderer for an exact type or generic origin."""

        def decorator(fn: RenderFn[T]) -> RenderFn[T]:
            self._registry[type_or_origin] = fn
            origin = get_origin(type_or_origin)
            if origin is not None:
                self._origin_registry[origin] = fn
            return fn

        return decorator

    def _lookup(self, value: Any) -> Callable[[Any], str | Awaitable[str]] | None:
        orig_class = getattr(value, "__orig_class__", None)
        if orig_class is not None:
            fn = self._registry.get(orig_class)
            if fn is not None:
                return fn
        for cls in type(value).__mro__:
            if (fn := self._registry.get(cls)) is not None:
                return fn
            if (fn := self._origin_registry.get(cls)) is not None:
                return fn
        return None

    def has_renderer(self, value: Any) -> bool:
        """Return whether a custom renderer is registered for ``value``."""
        return self._lookup(value) is not None

    async def render(self, value: Any) -> str:
        """Render ``value`` to an HTML string."""
        if (fn := self._lookup(value)) is not None:
            rendered = fn(value)
            if inspect.isawaitable(rendered):
                rendered = await rendered
            if isinstance(rendered, str):
                return rendered
            if isinstance(rendered, (Fragment, OOB, Partial)):
                return await self.render(rendered)
            return _render_html(rendered)

        if isinstance(value, Fragment):
            parts = [await self.render(part) for part in value.parts]
            return "".join(parts)

        if isinstance(value, Partial):
            rendered = await self.render(value.content)
            return _wrap_partial(
                rendered,
                target=value.target,
                id=value.id,
                swap=value.swap,
            )

        if isinstance(value, OOB):
            rendered = await self.render(value.content)
            return _wrap_oob(rendered, value.swap, value.target)

        if value is None:
            return ""

        html_method = getattr(value, "__html__", None)
        if callable(html_method):
            result = html_method()
            if inspect.isawaitable(result):
                result = await result
            return str(result)

        return html.escape(str(value), quote=True)

    async def render_response(
        self,
        value: Any,
        *,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> HTMLResponse:
        """Render ``value`` and wrap it in an ``HTMLResponse``."""
        body = await self.render(value)
        return HTMLResponse(
            body,
            status_code=status_code,
            headers=dict(headers) if headers is not None else None,
        )
