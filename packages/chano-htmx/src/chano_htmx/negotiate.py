"""Content negotiation and HTML error recovery for Chano HTMX."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from typing import Any

from chano.app import Negotiate, Recover
from chano.exceptions import RequestValidationError
from chano.requests import Request
from chano.responses import (
    ErrorDetail,
    Failure,
    HTMLResponse,
    JSONResponse,
    Outcome,
    Response,
)
from chano.status import NotAcceptable
from chano_htmx.renderer import HtmxRenderer
from chano_htmx.responses import HTMLOutcome


def _accept_score(accept: str, media_type: str) -> tuple[int, float]:
    """Return ``(specificity, q)`` for ``media_type`` against ``accept``."""
    resp_type, resp_subtype = media_type.split("/", 1)
    best_specificity = 0
    best_q = 0.0
    for item in accept.split(","):
        parts = item.split(";")
        media_range = parts[0].strip().lower()
        if "/" not in media_range:
            continue
        req_type, req_subtype = media_range.split("/", 1)
        if media_range == "*/*":
            specificity = 1
        elif req_type == resp_type and req_subtype == "*":
            specificity = 2
        elif req_type == resp_type and req_subtype == resp_subtype:
            specificity = 3
        else:
            continue
        q = 1.0
        for param in parts[1:]:
            if "=" in param:
                key, value = param.split("=", 1)
                if key.strip().lower() == "q":
                    try:
                        q = float(value.strip())
                    except ValueError:
                        q = 0.0
                    break
        if specificity > best_specificity or (
            specificity == best_specificity and q > best_q
        ):
            best_specificity = specificity
            best_q = q
    return best_specificity, best_q


_BASE_VARY_HEADERS = ("HX-Request", "Accept")
_LAYOUT_NEGOTIATE_VARY_HEADERS = (
    "HX-Request",
    "HX-Request-Type",
    "HX-Boosted",
    "HX-History-Restore-Request",
    "Accept",
)


def _prefers_html(accept: str | None) -> bool:
    if not accept or not accept.strip():
        return False
    html_spec, html_q = _accept_score(accept, "text/html")
    if html_spec < 2 or html_q <= 0.0:
        return False
    _json_spec, json_q = _accept_score(accept, "application/json")
    return html_q >= json_q


def _merge_vary(
    headers: dict[str, str],
    required: tuple[str, ...] = _BASE_VARY_HEADERS,
) -> dict[str, str]:
    existing = headers.get("vary")
    if not existing:
        headers["vary"] = ", ".join(required)
        return headers
    tokens = [t.strip() for t in existing.split(",") if t.strip()]
    lower_tokens = {t.lower() for t in tokens}
    for header in required:
        if header.lower() not in lower_tokens:
            tokens.append(header)
            lower_tokens.add(header.lower())
    headers["vary"] = ", ".join(tokens)
    return headers


def _is_bodyless_outcome(outcome: Outcome[Any]) -> bool:
    status = outcome.status_code
    return 100 <= status < 200 or status in (204, 303, 304)


def negotiate(
    renderer: HtmxRenderer,
    *,
    layout: Callable[[str, Request], str | Awaitable[str]] | None = None,
) -> Negotiate:
    """Create a Chano ``Negotiate`` hook for HTMX, HTML, and JSON responses.

    Adds ``Vary`` headers for the request headers inspected during negotiation.
    Note: avoid combining ``Boundary.negotiate`` with URL-keyed Vercel ISR
    (``revalidate``) unless ``allowHeader`` is configured, as ISR caches by URL
    by default.
    """
    vary_headers = (
        _LAYOUT_NEGOTIATE_VARY_HEADERS if layout is not None else _BASE_VARY_HEADERS
    )

    async def _negotiate(request: Request, result: Any) -> Response | None:
        if isinstance(result, HTMLOutcome):
            return None
        if isinstance(result, Outcome):
            if _is_bodyless_outcome(result) or result.content is None:
                return None
            value = result.content
            status_code = result.status_code
            headers = dict(result.headers)
            headers.pop("content-type", None)
            headers.pop("content-length", None)
            appended_headers = list(result._appended_headers)
        elif isinstance(result, Response):
            return None
        else:
            value = result
            status_code = 200
            headers = {}
            appended_headers = []

        _merge_vary(headers, vary_headers)
        req_headers = request.headers
        hx_request = req_headers.get("hx-request") == "true"
        hx_request_type = req_headers.get("hx-request-type")
        hx_boosted = req_headers.get("hx-boosted") == "true"
        hx_history_restore = req_headers.get("hx-history-restore-request") == "true"

        if hx_request:
            use_layout = hx_request_type == "full" or (
                hx_request_type is None and (hx_boosted or hx_history_restore)
            )
            return await _render_html_response(
                renderer,
                value,
                request,
                status_code=status_code,
                headers=headers,
                appended_headers=appended_headers,
                layout=layout if use_layout else None,
            )

        accept = req_headers.get("accept")
        if not accept or not accept.strip():
            response = JSONResponse(value, status_code=status_code, headers=headers)
            response._appended_headers = appended_headers
            return response

        html_spec, html_q = _accept_score(accept, "text/html")
        _json_spec, json_q = _accept_score(accept, "application/json")

        if html_spec >= 2 and html_q > 0.0 and html_q >= json_q:
            return await _render_html_response(
                renderer,
                value,
                request,
                status_code=status_code,
                headers=headers,
                appended_headers=appended_headers,
                layout=layout,
            )

        if json_q > 0.0:
            response = JSONResponse(value, status_code=status_code, headers=headers)
            response._appended_headers = appended_headers
            return response

        raise NotAcceptable(f"Cannot satisfy Accept header {accept!r}")

    return _negotiate


async def _render_html_response(
    renderer: HtmxRenderer,
    value: Any,
    request: Request,
    *,
    status_code: int,
    headers: dict[str, str],
    appended_headers: list[tuple[str, str]],
    layout: Callable[[str, Request], str | Awaitable[str]] | None,
) -> HTMLResponse:
    body = await renderer.render(value)
    if layout is not None:
        wrapped = layout(body, request)
        if inspect.isawaitable(wrapped):
            wrapped = await wrapped
        body = wrapped
    response = HTMLResponse(body, status_code=status_code, headers=headers)
    response._appended_headers = appended_headers
    return response


def html_error_recover(
    renderer: HtmxRenderer,
    *,
    validation_status: int = 422,
) -> Recover:
    """Create a Chano ``Recover`` hook that renders errors as HTML for HTMX/HTML."""

    async def _recover(request: Request, exc: Failure[Any]) -> Response:
        req_headers = request.headers
        hx_request = req_headers.get("hx-request") == "true"
        if not hx_request and not _prefers_html(req_headers.get("accept")):
            raise exc

        status_code = (
            validation_status
            if isinstance(exc, RequestValidationError)
            else exc.status_code
        )
        if renderer.has_renderer(exc):
            target_value: Any = exc
        elif isinstance(exc, RequestValidationError):
            target_value = exc.content
        elif isinstance(exc.content, ErrorDetail) and not renderer.has_renderer(
            exc.content
        ):
            target_value = exc.content.detail
        else:
            target_value = exc.content

        headers = dict(exc.headers)
        headers.pop("content-type", None)
        headers.pop("content-length", None)
        _merge_vary(headers)

        response = await renderer.render_response(
            target_value,
            status_code=status_code,
            headers=headers,
        )
        response._appended_headers = list(exc._appended_headers)
        return response

    return _recover
