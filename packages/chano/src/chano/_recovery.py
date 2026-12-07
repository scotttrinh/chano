"""Translate request errors into responses using their boundary's hooks and layouts."""

from __future__ import annotations

import asyncio
import inspect
import re
import sys
import traceback
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Any

from chano._typing import recover_matches, recover_name, recover_param
from chano.exceptions import RequestValidationError
from chano.params import BodyDecoder, Endpoint, _is_async
from chano.representations import (
    SelectedRepresentation,
    View,
    _normalize_media_type,
    merge_vary,
    render_view_result,
)
from chano.requests import Request
from chano.responses import Failure, JSONResponse, PlainTextResponse, Response
from chano.status import NotAcceptable, NotFound

if TYPE_CHECKING:
    from chano._boundary import Boundary
    from chano.layouts import BoundLayout


type Recover = Callable[[Request, Any], Response | Awaitable[Response]]

_NOT_FOUND_JSON_FIRST = r"^application/json(?:\s*;\s*q=1(?:\.0+)?)?(?:\s*,|$)"


@dataclass(frozen=True)
class _StructuredRecover:
    fn: Callable[..., Any]
    media_type: str
    when: frozenset[str] | None
    validation_status: int | None
    markup: bool = False

    @cached_property
    def endpoint(self) -> Endpoint:
        return Endpoint(self.fn, set(), leading_params=1)

    def applies(self, exc: Any, selected: str | None) -> bool:
        if self.when is None:
            return True
        return selected in self.when and not recover_matches(exc, NotAcceptable)

    async def __call__(
        self,
        request: Request,
        exc: Exception,
        *,
        body_decoders: Mapping[str, BodyDecoder] | None = None,
    ) -> Response:
        selected = request.representation
        media_type = (
            selected.media_type
            if selected is not None
            else ("application/json" if request._plain_json_route else None)
        )
        if not self.applies(exc, media_type):
            raise exc
        result = await self.endpoint.call_with(
            exc, request=request, body_decoders=body_decoders
        )
        if isinstance(result, Response) and not self.markup:
            return result

        headers: dict[str, str] = {}
        appended_headers: list[tuple[str, str]] = []
        status = 500
        if isinstance(exc, Failure):
            status = exc.status_code
            headers = dict(exc.headers)
            headers.pop("content-type", None)
            headers.pop("content-length", None)
            appended_headers = list(exc._appended_headers)
        if (
            isinstance(exc, RequestValidationError)
            and self.validation_status is not None
        ):
            status = self.validation_status
        if self.markup:
            return render_view_result(
                result,
                status_code=status,
                headers=headers,
                appended_headers=appended_headers,
                media_type=self.media_type,
                view_name=recover_name(self.fn),
            )
        response = JSONResponse(
            result, status_code=status, headers=headers, media_type=self.media_type
        )
        response._appended_headers = appended_headers
        return response


def recover_as(
    fn: Callable[..., Any],
    *,
    media_type: str = "application/json",
    when: Sequence[str] | str | None = None,
    validation_status: int | None = None,
) -> Recover:
    """Encode a recovery function's result as JSON using the original error status.

    The first parameter matches the error; remaining parameters are resolved like
    handler dependencies. An optional ``when`` matches the selected media type.
    If the function returns a ``Response``, it is used directly.
    """
    if isinstance(when, str):
        when = (when,)
    return _StructuredRecover(
        fn,
        _normalize_media_type(media_type),
        None if when is None else frozenset(map(_normalize_media_type, when)),
        validation_status,
    )


def recover_view(
    media_type: str, view: View[Failure[Any]], *, validation_status: int = 422
) -> Recover:
    """Render failures for one negotiated media type, retaining headers and status."""
    media_type = _normalize_media_type(media_type)
    return _StructuredRecover(
        view, media_type, frozenset((media_type,)), validation_status, markup=True
    )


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
    rules: list[_RecoverRule] = []
    for fn in boundary.recover:
        if isinstance(fn, _StructuredRecover):
            annotation = (
                Failure[Any] if fn.markup else recover_param(fn.fn, error_index=0)
            )
            _ = fn.endpoint
        else:
            annotation = recover_param(fn)
        rules.append((fn, annotation))
    return tuple(rules)


async def _run_recover(
    candidates: Sequence[_RecoverRule],
    request: Request,
    exc: Exception,
    body_decoders: Mapping[str, BodyDecoder],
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
                if isinstance(fn, _StructuredRecover):
                    response = fn(request, exc, body_decoders=body_decoders)
                elif _is_async(fn):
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
    response, _ = await _recover_response(exc, ctx)
    return response


async def _recover_response(exc: Exception, ctx: ErrorContext) -> tuple[Response, bool]:
    from chano.layouts import apply_layouts_to_response

    response, from_recover = await _run_recover(
        ctx.recover, ctx.request, exc, ctx.body_decoders
    )
    if not from_recover or not ctx.layouts:
        return response, from_recover
    try:
        response = await apply_layouts_to_response(
            response,
            ctx.layouts,
            request=ctx.request,
            cache=ctx.request._dependency_cache,
            body_decoders=ctx.body_decoders,
            force_full=ctx.force_full,
        )
    except Exception as layout_error:
        return await _run_recover(
            ctx.recover, ctx.request, layout_error, ctx.body_decoders
        )
    return response, True


# @lat: [[routing#Unmatched paths]]
async def render_not_found(ctx: ErrorContext) -> tuple[Response, bool]:
    exc = NotFound("Not Found")
    hooks = tuple(
        hook
        for hook, annotation in ctx.recover
        if isinstance(hook, _StructuredRecover) and recover_matches(exc, annotation)
    )
    html = "text/html"
    json = "application/json"
    has_html = any(
        hook.applies(exc, html)
        and (hook.media_type == html or html in (hook.when or ()))
        for hook in hooks
    )
    json_first = re.match(_NOT_FOUND_JSON_FIRST, ctx.request.headers.get("accept", ""))
    media_type = html if has_html and not json_first else json
    ctx.request.representation = SelectedRepresentation(
        media_type=media_type, name=media_type.split("/", 1)[1]
    )
    response, from_recover = await _recover_response(exc, ctx)
    if has_html and any(
        hook.applies(exc, html) != hook.applies(exc, json) for hook in hooks
    ):
        merge_vary(response, "Accept")
    return response, from_recover
