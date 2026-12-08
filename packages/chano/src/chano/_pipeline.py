"""The request pipeline shared by development and deployed routes."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from chano._boundary import Boundary, CallNext, Wrap
from chano._multipart import MULTIPART
from chano._recovery import ErrorContext, _recover_rules, _RecoverRule, to_response
from chano.layouts import BoundLayout, apply_layouts_to_response, bind_layout
from chano.params import BodyDecoder, CallPlan, _parse_media_type
from chano.representations import (
    BoundRepresentation,
    merge_vary,
    render_view_result,
    select_representation,
)
from chano.requests import Request
from chano.responses import (
    Failure,
    JSONResponse,
    Outcome,
    Response,
    is_bodyless_status,
)
from chano.security import CrossOrigin
from chano.status import MethodNotAllowed, NotAcceptable, UnsupportedMediaType


@dataclass(frozen=True)
class _ErrorScope:
    recover: tuple[_RecoverRule, ...] = ()
    layouts: tuple[BoundLayout, ...] = ()

    def extend(self, boundary: Boundary, path_params: set[str]) -> _ErrorScope:
        return _ErrorScope(
            _recover_rules(boundary) + self.recover,
            self.layouts
            + tuple(bind_layout(layout, path_params) for layout in boundary.layouts),
        )

    def context(
        self,
        request: Request,
        body_decoders: Mapping[str, BodyDecoder],
        *,
        force_full: bool = False,
    ) -> ErrorContext:
        return ErrorContext(
            request, self.recover, self.layouts, body_decoders, force_full
        )


@dataclass(frozen=True)
class RouteEndpoint:
    plan: CallPlan
    decoders: Mapping[str, BodyDecoder]
    representations: tuple[BoundRepresentation, ...] = ()
    cached: bool = False
    skip_accept: bool = False
    may_return_raw: bool = False


@dataclass(frozen=True)
class CompiledRoute:
    path: str
    pattern: re.Pattern[str]
    endpoints: dict[str, RouteEndpoint]
    boundaries: tuple[Boundary, ...]
    cross_origin: CrossOrigin
    errors: _ErrorScope
    wrappers: tuple[tuple[Wrap, _ErrorScope], ...]


@dataclass(frozen=True)
class Negotiation:
    selected: BoundRepresentation | None = None
    rejection: NotAcceptable | None = None
    accept_consulted: bool = False


def negotiate_endpoint(endpoint: RouteEndpoint, request: Request) -> Negotiation:
    candidates = endpoint.representations
    if not candidates:
        return Negotiation()
    if endpoint.skip_accept and len(candidates) == 1:
        return Negotiation(selected=candidates[0])
    accept = ", ".join(request.header_values("accept"))
    selected = select_representation(accept, candidates)
    return Negotiation(
        selected=selected,
        rejection=NotAcceptable(f"Cannot satisfy Accept header {accept!r}")
        if selected is None
        else None,
        accept_consulted=True,
    )


def negotiate_method_mismatch(
    endpoints: Mapping[str, RouteEndpoint], request: Request
) -> Negotiation:
    if request.method == "OPTIONS":
        return Negotiation()
    candidates: dict[str, BoundRepresentation] = {}
    for method in sorted(endpoints, key=lambda method: method != "GET"):
        for representation in endpoints[method].representations:
            candidates.setdefault(representation.media_type, representation)
    if not candidates:
        return Negotiation()
    return Negotiation(
        selected=select_representation(
            ", ".join(request.header_values("accept")), tuple(candidates.values())
        ),
        accept_consulted=True,
    )


async def render(
    result: Any,
    selected: BoundRepresentation | None,
    *,
    layouts: tuple[BoundLayout, ...],
    request: Request,
    body_decoders: Mapping[str, BodyDecoder],
    force_full: bool,
) -> Response:
    renderer = selected.renderer if selected is not None else None
    if selected is None or renderer is None:
        return result if isinstance(result, Response) else JSONResponse(result)

    if isinstance(result, Outcome):
        if is_bodyless_status(result.status_code) or result.content is None:
            return result
        payload = result.content
        status_code = result.status_code
        headers = dict(result.headers)
        headers.pop("content-type", None)
        headers.pop("content-length", None)
        appended_headers = list(result._appended_headers)
    elif isinstance(result, Response):
        return result
    else:
        payload = result
        status_code = 200
        headers = {}
        appended_headers = []

    cache = request._dependency_cache
    rendered = await renderer.call(
        payload, request=request, cache=cache, body_decoders=body_decoders
    )
    if isinstance(rendered, Failure):
        raise rendered
    if isinstance(rendered, Response):
        return rendered
    if selected.shape_endpoint is not None:
        response = JSONResponse(
            rendered,
            status_code=status_code,
            headers=headers,
            media_type=selected.media_type,
        )
        response._appended_headers = appended_headers
        return response

    view_fn = renderer.func
    view_name = (
        f"{view_fn.__module__}.{getattr(view_fn, '__qualname__', repr(view_fn))}"
    )
    response = render_view_result(
        rendered,
        status_code=status_code,
        headers=headers,
        appended_headers=appended_headers,
        media_type=selected.media_type,
        view_name=view_name,
    )
    if not layouts:
        return response
    return await apply_layouts_to_response(
        response,
        layouts,
        request=request,
        cache=cache,
        body_decoders=body_decoders,
        force_full=force_full,
    )


def _endpoint_for(
    endpoints: Mapping[str, RouteEndpoint], method: str
) -> RouteEndpoint | None:
    if method == "HEAD" and "HEAD" not in endpoints:
        method = "GET"
    return endpoints.get(method)


async def _endpoint_call(
    route: CompiledRoute,
    endpoint: RouteEndpoint | None,
    negotiation: Negotiation,
    request: Request,
    body_decoders: Mapping[str, BodyDecoder],
) -> Response:
    selected = negotiation.selected
    rejection = negotiation.rejection
    request.representation = selected.selected if selected is not None else None
    try:
        if endpoint is None:
            allowed = {*route.endpoints, "OPTIONS"}
            if "GET" in route.endpoints:
                allowed.add("HEAD")
            headers = {"allow": ", ".join(sorted(allowed))}
            if request.method == "OPTIONS":
                return Response(status_code=204, headers=headers)
            raise MethodNotAllowed("Method Not Allowed", headers=headers)

        if (failure := route.cross_origin.check(request)) is not None:
            raise failure
        if rejection is not None and not endpoint.may_return_raw:
            raise rejection
        if (
            MULTIPART not in body_decoders
            and _parse_media_type(request.headers.get("content-type")) == MULTIPART
        ):
            raise UnsupportedMediaType(f"Unsupported media type: {MULTIPART}")
        result = await endpoint.plan.call(
            request=request,
            cache=request._dependency_cache,
            body_decoders=body_decoders,
        )
        if isinstance(result, Failure):
            raise result
        if rejection is not None and (
            not isinstance(result, Response) or isinstance(result, Outcome)
        ):
            raise rejection
        return await render(
            result,
            selected,
            layouts=route.errors.layouts,
            request=request,
            body_decoders=body_decoders,
            force_full=endpoint.cached,
        )
    except Exception as exc:
        return await to_response(
            exc,
            route.errors.context(
                request,
                body_decoders,
                force_full=endpoint is not None and endpoint.cached,
            ),
        )


def _wrap(
    wrapper: Wrap,
    call_next: CallNext,
    errors: _ErrorScope,
    body_decoders: Mapping[str, BodyDecoder],
    finalize: Callable[[Response], Response],
    *,
    force_full: bool,
) -> CallNext:
    async def call(request: Request) -> Response:
        try:
            response = await wrapper(request, call_next)
            if not isinstance(response, Response):
                raise TypeError(
                    f"wrap {wrapper.__module__}.{wrapper.__qualname__} "
                    f"returned {response!r}, not a Response"
                )
        except Exception as exc:
            response = await to_response(
                exc, errors.context(request, body_decoders, force_full=force_full)
            )
        return finalize(response)

    return call


async def serve(
    route: CompiledRoute, request: Request, body_decoders: Mapping[str, BodyDecoder]
) -> Response:
    initial_endpoint = _endpoint_for(route.endpoints, request.method)
    request._plain_json_route = (
        initial_endpoint is not None and not initial_endpoint.representations
    )
    accept_consulted = False

    def finalize(response: Response) -> Response:
        if accept_consulted:
            merge_vary(response, "Accept")
        return response

    async def call_endpoint(incoming: Request) -> Response:
        nonlocal accept_consulted
        endpoint = _endpoint_for(route.endpoints, incoming.method)
        negotiation = (
            negotiate_method_mismatch(route.endpoints, incoming)
            if endpoint is None
            else negotiate_endpoint(endpoint, incoming)
        )
        accept_consulted |= negotiation.accept_consulted
        response = await _endpoint_call(
            route,
            endpoint,
            negotiation,
            incoming,
            endpoint.decoders if endpoint is not None else body_decoders,
        )
        return finalize(response)

    call: CallNext = call_endpoint
    for wrapper, errors in reversed(route.wrappers):
        call = _wrap(
            wrapper,
            call,
            errors,
            initial_endpoint.decoders
            if initial_endpoint is not None
            else body_decoders,
            finalize,
            force_full=initial_endpoint is not None and initial_endpoint.cached,
        )
    return await call(request)
