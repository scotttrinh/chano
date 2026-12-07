"""Translate request errors into responses using their boundary's hooks and layouts."""

from __future__ import annotations

import asyncio
import inspect
import sys
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from chano._boundary import Boundary, Recover
from chano._typing import recover_matches, recover_name, recover_param
from chano.layouts import BoundLayout, apply_layouts_to_response
from chano.params import BodyDecoder, _is_async
from chano.requests import Request
from chano.responses import Failure, PlainTextResponse, Response


def _default_response(exc: Exception) -> Response:
    """The default mapping: ``Failure`` is sent as-is, anything else is logged
    and becomes a plain-text 500."""
    if isinstance(exc, Failure):
        return exc
    traceback.print_exception(exc, file=sys.stderr)
    return PlainTextResponse("Internal Server Error", 500)


def _call_sync_handler(handler: Recover, request: Request, exc: Exception) -> Any:
    """Run a sync recover function with ``exc`` active so a bare ``raise`` works."""
    tb = exc.__traceback__
    try:
        raise exc
    except Exception:
        exc.__traceback__ = tb
        return handler(request, exc)


type _RecoverRule = tuple[Recover, Any]
"""A recover function and the error annotation it was registered with."""


def _recover_rules(boundary: Boundary) -> tuple[_RecoverRule, ...]:
    """Resolve recover annotations at registration so bad ones fail at startup."""
    return tuple((fn, recover_param(fn)) for fn in boundary.recover)


async def _run_recover(
    candidates: Sequence[_RecoverRule], request: Request, exc: Exception
) -> tuple[Response, bool]:
    """Run matching recover functions (nearest folder first, list order).

    Returns ``(response, from_recover)`` where ``from_recover`` is ``True``
    when a recover hook produced the response and ``False`` when it fell back
    to ``_default_response``.
    """
    for fn, annotation in candidates:
        if not recover_matches(exc, annotation):
            continue
        tb = exc.__traceback__
        try:
            try:
                raise exc
            except Exception:
                exc.__traceback__ = tb
                if _is_async(fn):
                    response = fn(request, exc)
                else:
                    response = await asyncio.to_thread(
                        _call_sync_handler, fn, request, exc
                    )
                if inspect.isawaitable(response):
                    response = await response
                if not isinstance(response, Response):
                    raise TypeError(
                        f"recover {recover_name(fn)} "
                        f"returned {response!r}, not a Response"
                    ) from None
                return response, True
        except Exception as raised:
            exc = raised
    return _default_response(exc), False


@dataclass(frozen=True)
class ErrorContext:
    request: Request
    recover: tuple[_RecoverRule, ...]
    layouts: tuple[BoundLayout, ...]
    body_decoders: Mapping[str, BodyDecoder]
    force_full: bool = False


async def to_response(exc: Exception, ctx: ErrorContext) -> Response:
    response, from_recover = await _run_recover(ctx.recover, ctx.request, exc)
    if not from_recover or not ctx.layouts:
        return response
    try:
        return await apply_layouts_to_response(
            response,
            ctx.layouts,
            request=ctx.request,
            cache=ctx.request._dependency_cache,
            body_decoders=ctx.body_decoders,
            force_full=ctx.force_full,
        )
    except Exception as layout_error:
        fallback, _ = await _run_recover(ctx.recover, ctx.request, layout_error)
        return fallback
