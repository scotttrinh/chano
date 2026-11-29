"""Nested HTMX-aware layout middleware for Chano boundaries."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable

from chano.app import CallNext, Wrap
from chano.requests import Request
from chano.responses import HTMLResponse, Response, StreamingResponse

_LAYOUT_STOP_KEY = "_chano_htmx_layout_stop"


def _is_html_response(response: Response) -> bool:
    if isinstance(response, StreamingResponse):
        return False
    if response.status_code in (204, 304) or 100 <= response.status_code < 200:
        return False
    if "hx-redirect" in response.headers or "hx-location" in response.headers:
        return False
    content_type = response.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "text/html"


def _targets_match(hx_target: str, target: str) -> bool:
    if hx_target == target:
        return True
    if target.startswith("#") and "#" in hx_target:
        return hx_target.split("#", 1)[1] == target[1:]
    return False


def layout(
    fn: Callable[[str, Request], str | Awaitable[str]],
    *,
    target: str | None = None,
) -> Wrap:
    """Create a ``Wrap`` hook that wraps HTML responses in ``fn(body, request)``."""

    async def _layout_wrap(request: Request, call_next: CallNext) -> Response:
        response = await call_next(request)
        if not _is_html_response(response):
            return response

        if request.scope.get(_LAYOUT_STOP_KEY):
            return response

        req_headers = request.headers
        hx_request = req_headers.get("hx-request") == "true"
        hx_request_type = req_headers.get("hx-request-type")
        hx_boosted = req_headers.get("hx-boosted") == "true"
        hx_history_restore = req_headers.get("hx-history-restore-request") == "true"
        hx_target = req_headers.get("hx-target")

        is_full = hx_request_type == "full" or (
            hx_request_type is None and (hx_boosted or hx_history_restore)
        )
        if hx_request and not is_full:
            if (
                target is not None
                and hx_target is not None
                and _targets_match(hx_target, target)
            ):
                request.scope[_LAYOUT_STOP_KEY] = True
            else:
                return response

        body_str = response.body.decode("utf-8")
        wrapped = fn(body_str, request)
        if inspect.isawaitable(wrapped):
            wrapped = await wrapped

        headers = dict(response.headers)
        headers.pop("content-length", None)
        new_response = HTMLResponse(
            wrapped,
            status_code=response.status_code,
            headers=headers,
        )
        new_response._appended_headers = list(response._appended_headers)
        return new_response

    return _layout_wrap
