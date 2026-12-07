from __future__ import annotations

import asyncio
import contextlib
import functools
import importlib
import inspect
import mimetypes
import re
import sys
import traceback
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol

from chano._asgi import handle_noop_lifespan
from chano._boundary import (
    Boundary as Boundary,
)
from chano._boundary import (
    Bundle as Bundle,
)
from chano._boundary import (
    CallNext as CallNext,
)
from chano._boundary import (
    Guard as Guard,
)
from chano._boundary import (
    Recover as Recover,
)
from chano._boundary import (
    Wrap as Wrap,
)
from chano._paths import _compile_path, _iter_path_params
from chano._recovery import (
    ErrorContext,
    _recover_rules,
    _RecoverRule,
    render_not_found,
    to_response,
)
from chano.config import WorkflowConfig, normalize_base_path
from chano.layouts import (
    BoundLayout,
    apply_layouts,
    bind_layout,
)
from chano.openapi import openapi_info, openapi_schema, swagger_html
from chano.params import (
    _DEFAULT_BODY_DECODERS,
    BodyDecoder,
    Endpoint,
    _is_async,
    _ShortCircuit,
    build_body_decoders,
)
from chano.representations import (
    BoundRepresentation,
    check_route_representations,
    declared_representations,
    extract_view_result,
    may_return_raw,
    merge_vary,
    select_representation,
)
from chano.requests import Receive, Request, Scope, Send
from chano.responses import (
    Failure,
    HTMLResponse,
    JSONResponse,
    Outcome,
    Response,
    _asset_manifest_scope,
    _is_bodyless_status,
)
from chano.security import CrossOrigin
from chano.status import MethodNotAllowed, NotAcceptable

if TYPE_CHECKING:
    from chano.queues import LoadedQueue
    from chano.schedules import LoadedSchedule

ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]
AfterBackend = Literal["local", "wait_until"]

_AFTER_BACKENDS = ("local", "wait_until")


class _AfterState:
    """Per-request ``after()`` state; closing it blocks detached or nested calls."""

    __slots__ = ("backend", "closed", "tasks")

    def __init__(self, backend: AfterBackend) -> None:
        self.backend = backend
        self.closed = False
        self.tasks: list[Callable[[], Awaitable[None]]] = []

    def schedule(self, task: Callable[[], Awaitable[None]]) -> None:
        if self.closed:
            raise RuntimeError("after() can only be called while handling a request")
        if self.backend == "wait_until":
            functions = importlib.import_module("vercel.functions")
            functions.wait_until(task())
        else:
            self.tasks.append(task)

    def close_and_take(self) -> list[Callable[[], Awaitable[None]]]:
        self.closed = True
        tasks = self.tasks
        self.tasks = []
        return tasks


_after_state: ContextVar[_AfterState | None] = ContextVar(
    "chano_after_state", default=None
)


def _validate_after_backend(after_backend: AfterBackend) -> AfterBackend:
    if after_backend not in _AFTER_BACKENDS:
        raise ValueError(
            f"unknown after_backend {after_backend!r}: "
            f"expected one of {_AFTER_BACKENDS}"
        )
    return after_backend


@contextlib.asynccontextmanager
async def _after_scope(backend: AfterBackend) -> AsyncGenerator[None]:
    after_state = _AfterState(backend)
    token = _after_state.set(after_state)
    cancelled = False
    try:
        yield
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        tasks = after_state.close_and_take()
        _after_state.reset(token)
        if not cancelled:
            for task in tasks:
                await task()


def after(fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> None:
    """Schedule ``fn(*args, **kwargs)`` to run after the response is sent.

    ``fn`` may be sync or async; sync callables run in a worker thread via
    ``asyncio.to_thread``. Must be called while handling a request, otherwise
    raises ``RuntimeError``. Exceptions are logged to ``stderr`` and never
    reach the client.
    """
    state = _after_state.get()
    if state is None or state.closed:
        raise RuntimeError("after() can only be called while handling a request")
    if not callable(fn):
        raise TypeError(f"after() requires a callable, got {fn!r}")
    state.schedule(_make_after_task(fn, args, kwargs))


def _make_after_task(
    fn: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Callable[[], Awaitable[None]]:
    """Bind ``fn(*args, **kwargs)`` into an isolated coroutine factory."""
    call = functools.partial(fn, *args, **kwargs) if (args or kwargs) else fn
    is_async = _is_async(fn)

    async def run() -> None:
        outer_cancelled = False

        async def invoke() -> None:
            try:
                if is_async:
                    await call()
                else:
                    result = await asyncio.to_thread(call)
                    if inspect.isawaitable(result):
                        await result
            except asyncio.CancelledError as exc:
                if not outer_cancelled:
                    traceback.print_exception(exc, file=sys.stderr)
            except Exception as exc:
                traceback.print_exception(exc, file=sys.stderr)

        token = _after_state.set(None)
        try:
            child = asyncio.create_task(invoke())
            try:
                await asyncio.shield(child)
            except asyncio.CancelledError:
                outer_cancelled = True
                child.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await child
                raise
        finally:
            _after_state.reset(token)

    return run


def _effective_cross_origin(
    boundaries: Sequence[Boundary], default: CrossOrigin
) -> CrossOrigin:
    for boundary in reversed(boundaries):
        if boundary.cross_origin is not None:
            return boundary.cross_origin
    return default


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


def _wrap(
    wrapper: Wrap,
    call_next: CallNext,
    errors: _ErrorScope,
    body_decoders: Mapping[str, BodyDecoder],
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
            return response
        except Exception as exc:
            return await to_response(
                exc, errors.context(request, body_decoders, force_full=force_full)
            )

    return call


class _QueueDispatcher(Protocol):
    def __call__(
        self,
        topic: str,
        payload: Any,
        /,
        *,
        consumer: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Awaitable[Any]: ...


class _ScheduleRunner(Protocol):
    def __call__(
        self,
        target: str,
        /,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Awaitable[Any]: ...


class Chano:
    """A small ASGI application: routes, request validation and OpenAPI.

    ``docs`` and ``public_dir`` exist for local development. In a deployment
    the docs are pre-rendered and static files are served by the platform.
    ``base_path`` prefixes the docs and static URLs; route paths passed to
    ``add_route`` already include it.
    """

    def __init__(
        self,
        *,
        title: str = "Chano",
        version: str = "0.1.0",
        docs: bool = True,
        public_dir: str | Path | None = None,
        base_path: str = "",
        after_backend: AfterBackend = "local",
        body_decoders: Sequence[BodyDecoder] = (),
        cross_origin: CrossOrigin | None = None,
    ) -> None:
        self.after_backend: AfterBackend = _validate_after_backend(after_backend)
        self.body_decoders: dict[str, BodyDecoder] = build_body_decoders(body_decoders)
        self.cross_origin: CrossOrigin = (
            CrossOrigin() if cross_origin is None else cross_origin
        )
        self.title = title
        self.base_path = normalize_base_path(base_path)
        self.version = version
        self.docs = docs
        self.public_dir = Path(public_dir).resolve() if public_dir else None
        self.routes: list[tuple[str, re.Pattern[str], dict[str, Endpoint]]] = []
        self.hidden_operations: set[tuple[str, str]] = set()
        """``(path, method)`` pairs served but left out of the OpenAPI schema."""
        self.boundaries: dict[str, tuple[Boundary, ...]] = {}
        """Each path's ancestor boundaries, root to leaf."""
        self._route_errors: dict[str, _ErrorScope] = {}
        self._wrappers: dict[str, tuple[tuple[Wrap, _ErrorScope], ...]] = {}
        self._root_errors: _ErrorScope | None = None
        self._mounted_apps: dict[str, ASGIApp] = {}
        """Internal ASGI sub-apps mounted by exact path (excluded from OpenAPI)."""
        self.queues: tuple[LoadedQueue, ...] = ()
        """Discovered queue consumers attached by ``create_app``."""
        self.schedules: tuple[LoadedSchedule, ...] = ()
        """Discovered schedule jobs attached by ``create_app``."""
        self.workflows: tuple[WorkflowConfig, ...] = ()
        """Configured workflow entrypoints from ``[[tool.vercel.workflows]]``."""
        self._queue_dispatcher: _QueueDispatcher | None = None
        self._schedule_runner: _ScheduleRunner | None = None
        self._startup_hooks: list[Callable[[], Awaitable[None]]] = []
        self._shutdown_hooks: list[Callable[[], Awaitable[None]]] = []
        self._asset_manifest: Mapping[str, str] | None = None

    def attach_queues(
        self, queues: Sequence[LoadedQueue], dispatcher: _QueueDispatcher
    ) -> None:
        """Attach discovered queue consumers and their local dispatcher."""
        self.queues = tuple(queues)
        self._queue_dispatcher = dispatcher

    def attach_schedules(
        self, schedules: Sequence[LoadedSchedule], runner: _ScheduleRunner
    ) -> None:
        """Attach discovered schedule jobs and their local runner."""
        self.schedules = tuple(schedules)
        self._schedule_runner = runner

    def attach_asset_manifest(self, manifest: Mapping[str, str]) -> None:
        """Set the deployed asset manifest used when serving requests."""
        self._asset_manifest = manifest

    def on_startup(self, hook: Callable[[], Awaitable[None]]) -> None:
        """Register an async hook invoked on ASGI ``lifespan.startup``."""
        self._startup_hooks.append(hook)

    def on_shutdown(self, hook: Callable[[], Awaitable[None]]) -> None:
        """Register an async hook invoked on ASGI ``lifespan.shutdown``."""
        self._shutdown_hooks.append(hook)

    def mount_asgi(self, path: str, asgi_app: ASGIApp) -> None:
        """Mount a raw ASGI callable at exact ``path``, outside OpenAPI."""
        if not path.startswith("/"):
            raise ValueError(f"mount path must start with '/': {path!r}")
        self._mounted_apps[path] = asgi_app

    async def dispatch_queue(
        self,
        topic: str,
        payload: Any,
        *,
        consumer: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Dispatch ``payload`` to local queue consumer(s) subscribed to ``topic``."""
        if self._queue_dispatcher is None:
            raise LookupError(f"no queue consumer registered for topic {topic!r}")
        return await self._queue_dispatcher(
            topic, payload, consumer=consumer, headers=headers
        )

    async def run_schedule(
        self,
        target: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Run a local schedule job matching ``target``."""
        if self._schedule_runner is None:
            raise LookupError(f"no schedule registered matching {target!r}")
        return await self._schedule_runner(target, headers=headers)

    def add_route(
        self,
        path: str,
        handler: Callable[..., Any],
        methods: list[str],
        *,
        include_in_schema: bool | None = None,
        boundaries: Sequence[Boundary] = (),
        cached: bool = False,
        skip_accept: bool = False,
        _route_file: Path | None = None,
    ) -> None:
        """Register ``handler`` for ``path``; ``include_in_schema=False``
        (or ``@openapi(include_in_schema=False)`` on ``handler``) serves it
        without documenting it in OpenAPI.

        ``boundaries`` (root to leaf) supply guards, recover functions, and
        wrappers for ``path``. Each call for one path must pass the same chain.

        ``cached`` marks a response that is stored and replayed (a
        ``RouteConfig(cache=...)`` route), so layouts always render the full
        document instead of asking ``Layout.match``. ``skip_accept`` serves a
        handler's only representation without reading ``Accept``, for
        deployed cached routes whose stored response cannot vary by it.

        Raises ``ValueError`` for a repeated path parameter name and
        ``TypeError`` for a guard or recover function that could never work
        as declared."""
        if include_in_schema is None:
            info = openapi_info(handler)
            include_in_schema = (
                True
                if info is None or info.include_in_schema is None
                else info.include_in_schema
            )
        names = [name for _, name, _ in _iter_path_params(path)]
        path_params = set(names)
        if len(path_params) != len(names):
            repeated = sorted({name for name in names if names.count(name) > 1})
            raise ValueError(
                f"route path {path!r} repeats path parameter "
                f"{', '.join(map(repr, repeated))}: each name can appear once"
            )
        check_route_representations(
            handler, route_file=_route_file or path, method=", ".join(methods)
        )
        chain = tuple(boundaries)
        endpoint = Endpoint(handler, path_params, [b.guards for b in chain])
        endpoint.require_body_decoders(self.body_decoders)
        endpoint.cached = cached
        endpoint.skip_accept = skip_accept
        endpoint.may_return_raw = may_return_raw(handler)
        endpoint.representations = tuple(
            BoundRepresentation(
                rep,
                view_endpoint=Endpoint(rep.view, path_params, leading_params=1)
                if rep.view is not None
                else None,
                shape_endpoint=Endpoint(rep.shape, path_params, leading_params=1)
                if rep.shape is not None
                else None,
            )
            for rep in declared_representations(handler)
        )
        for representation in endpoint.representations:
            if (renderer := representation.renderer) is not None:
                renderer.require_body_decoders(self.body_decoders)
        endpoints = next((e for p, _, e in self.routes if p == path), None)
        if endpoints is None:
            endpoints = {}
            self.routes.append((path, _compile_path(path), endpoints))
            self.boundaries[path] = chain
            errors = _ErrorScope()
            wrappers: list[tuple[Wrap, _ErrorScope]] = []
            for boundary in chain:
                errors = errors.extend(boundary, path_params)
                wrappers.extend((wrapper, errors) for wrapper in boundary.wrap)
            self._route_errors[path] = errors
            self._wrappers[path] = tuple(wrappers)
            if self._root_errors is None and path == (self.base_path or "/"):
                self._set_root_boundary(chain[0] if chain else None)
        elif self.boundaries[path] != chain:
            raise ValueError(f"conflicting boundaries for route {path!r}")
        for method in map(str.upper, methods):
            endpoints[method] = endpoint
            if include_in_schema:
                self.hidden_operations.discard((path, method))
            else:
                self.hidden_operations.add((path, method))

    def _set_root_boundary(self, boundary: Boundary | None) -> None:
        self._root_errors = _ErrorScope()
        if boundary is not None:
            self._root_errors = self._root_errors.extend(boundary, set())

    def openapi(self) -> dict[str, Any]:
        """The OpenAPI 3.1 document for every registered route not hidden with
        ``include_in_schema=False``, as a JSON-serializable ``dict``."""
        return openapi_schema(self)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    hooks = self._startup_hooks
                else:
                    hooks = list(reversed(self._shutdown_hooks))
                try:
                    for hook in hooks:
                        await hook()
                except Exception as exc:
                    traceback.print_exception(exc, file=sys.stderr)
                    failure = f"{type(exc).__name__}: {exc}"
                    await send(
                        {"type": f"{message['type']}.failed", "message": failure}
                    )
                    return
                await send({"type": f"{message['type']}.complete"})
                if message["type"] == "lifespan.shutdown":
                    return
        if scope["type"] != "http":
            return

        if mounted := self._mounted_apps.get(scope["path"]):
            await mounted(scope, receive, send)
            return

        request = Request(scope, receive)
        request.base_path = self.base_path.rstrip("/") or (
            scope.get("root_path") or ""
        ).rstrip("/")
        manifest_ctx = (
            _asset_manifest_scope(self._asset_manifest)
            if self._asset_manifest is not None
            else contextlib.nullcontext()
        )
        with manifest_ctx:
            async with _after_scope(self.after_backend):
                try:
                    response = await self._handle(request)
                except Exception as exc:
                    errors = self._root_errors or _ErrorScope()
                    response = await to_response(
                        exc, errors.context(request, self.body_decoders)
                    )
                await response(
                    request._response_receive,
                    send,
                    include_body=request.method != "HEAD",
                )

    async def _render_not_found(self, request: Request) -> tuple[Response, bool]:
        errors = self._root_errors or _ErrorScope()
        return await render_not_found(
            errors.context(request, self.body_decoders, force_full=True)
        )

    async def _handle(self, request: Request) -> Response:
        """Match in Build Output order: literal routes, then docs and
        ``public_dir``, then dynamic routes."""
        literal = [route for route in self.routes if not route[1].groups]
        if response := await self._dispatch(request, literal):
            return response
        if response := self._dev_file(request):
            return response
        dynamic = [route for route in self.routes if route[1].groups]
        if response := await self._dispatch(request, dynamic):
            return response
        response, _ = await self._render_not_found(request)
        return response

    async def _dispatch(
        self,
        request: Request,
        routes: list[tuple[str, re.Pattern[str], dict[str, Endpoint]]],
    ) -> Response | None:
        """Serve the request with the first of ``routes`` whose regex matches
        the path, as the platform sends it to that route's function, or
        return None if none matches.

        The route's middleware wraps its endpoint, or the ``405`` when no
        endpoint supports the method. Inside the innermost middleware, the
        route's error boundary has already turned endpoint errors into a
        ``Response``."""
        for path, pattern, endpoints in routes:
            if match := pattern.fullmatch(request.path):
                request.path_params = match.groupdict()
                boundaries = self.boundaries.get(path, ())
                method = "GET" if request.method == "HEAD" else request.method
                endpoint = endpoints.get(request.method) or endpoints.get(method)
                request._plain_json_route = (
                    endpoint is not None and not endpoint.representations
                )
                call = self._endpoint_call(
                    endpoints,
                    self._route_errors[path],
                    self.body_decoders,
                    _effective_cross_origin(boundaries, self.cross_origin),
                )
                for wrapper, errors in reversed(self._wrappers[path]):
                    call = _wrap(
                        wrapper,
                        call,
                        errors,
                        self.body_decoders,
                        force_full=endpoint is not None and endpoint.cached,
                    )
                response = await call(request)
                varies_by_accept = (
                    bool(endpoint.representations)
                    and not (
                        endpoint.skip_accept and len(endpoint.representations) == 1
                    )
                    if endpoint is not None
                    else request.method != "OPTIONS"
                    and any(ep.representations for ep in endpoints.values())
                )
                if varies_by_accept:
                    merge_vary(response, "Accept")
                return response
        return None

    @staticmethod
    async def _render_representation(
        payload: Any,
        *,
        selected: BoundRepresentation,
        layouts: Sequence[BoundLayout],
        status_code: int,
        headers: dict[str, str],
        appended_headers: list[tuple[str, str]],
        request: Request,
        cache: dict[Any, Any],
        body_decoders: Mapping[str, BodyDecoder],
        force_full: bool = False,
    ) -> Response:
        renderer = selected.renderer
        assert renderer is not None
        rendered = await renderer.call_with(
            payload,
            request=request,
            cache=cache,
            body_decoders=body_decoders,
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
        body_text, meta, merged_headers = extract_view_result(
            rendered, headers=headers, view_name=view_name
        )
        # 8. Layouts for that media type
        vary_headers: tuple[str, ...] = ()
        if layouts:
            try:
                body_text, vary_headers = await apply_layouts(
                    body_text,
                    meta=meta,
                    media_type=selected.media_type,
                    layouts=layouts,
                    request=request,
                    cache=cache,
                    body_decoders=body_decoders,
                    force_full=force_full,
                )
            except _ShortCircuit as stop:
                if isinstance(stop.response, Failure):
                    raise stop.response from None
                return stop.response
        response = Response(
            body_text,
            status_code=status_code,
            headers=merged_headers,
            media_type=selected.media_type,
        )
        response._appended_headers = appended_headers
        if vary_headers:
            merge_vary(response, *vary_headers)
        return response

    @staticmethod
    def _endpoint_call(
        endpoints: dict[str, Endpoint],
        errors: _ErrorScope,
        body_decoders: Mapping[str, BodyDecoder],
        cross_origin: CrossOrigin,
    ) -> CallNext:
        async def call(request: Request) -> Response:
            method = "GET" if request.method == "HEAD" else request.method
            endpoint = endpoints.get(request.method) or endpoints.get(method)
            selected: BoundRepresentation | None = None
            rejection: NotAcceptable | None = None
            varies_by_accept = False
            force_full = endpoint is not None and endpoint.cached
            cache = request._dependency_cache
            try:
                if endpoint is None:
                    allowed = {*endpoints, "OPTIONS"}
                    if "GET" in endpoints:
                        allowed.add("HEAD")
                    headers = {"allow": ", ".join(sorted(allowed))}
                    if request.method == "OPTIONS":
                        return Response(status_code=204, headers=headers)
                    candidates: dict[str, BoundRepresentation] = {}
                    for method in sorted(endpoints, key=lambda method: method != "GET"):
                        for rep in endpoints[method].representations:
                            candidates.setdefault(rep.media_type, rep)
                    varies_by_accept = bool(candidates)
                    selected = select_representation(
                        ", ".join(request.header_values("accept")),
                        tuple(candidates.values()),
                    )
                    request.representation = selected.selected if selected else None
                    raise MethodNotAllowed("Method Not Allowed", headers=headers)

                if endpoint.representations:
                    varies_by_accept = len(endpoint.representations) > 1
                    if endpoint.skip_accept and len(endpoint.representations) == 1:
                        selected = endpoint.representations[0]
                    else:
                        accept = ", ".join(request.header_values("accept"))
                        selected = select_representation(
                            accept, endpoint.representations
                        )
                        if selected is None:
                            rejection = NotAcceptable(
                                f"Cannot satisfy Accept header {accept!r}"
                            )
                request.representation = selected.selected if selected else None
                if (failure := cross_origin.check(request)) is not None:
                    raise failure
                if rejection is not None and not endpoint.may_return_raw:
                    raise rejection
                # 4-6. Guards, decoding, and handler (shared Depends cache)
                result = await endpoint.call(
                    request, cache=cache, body_decoders=body_decoders
                )
                if isinstance(result, Failure):
                    raise result
                if rejection is not None and (
                    not isinstance(result, Response) or isinstance(result, Outcome)
                ):
                    raise rejection
                # 7-8. Render the selected representation; layouts wrap views only.
                if isinstance(result, Outcome):
                    bodyless = (
                        _is_bodyless_status(result.status_code)
                        or result.content is None
                    )
                    if bodyless or selected is None or selected.renderer is None:
                        response: Response = result
                    else:
                        headers = dict(result.headers)
                        headers.pop("content-type", None)
                        headers.pop("content-length", None)
                        response = await Chano._render_representation(
                            result.content,
                            selected=selected,
                            layouts=errors.layouts,
                            status_code=result.status_code,
                            headers=headers,
                            appended_headers=list(result._appended_headers),
                            request=request,
                            cache=cache,
                            body_decoders=body_decoders,
                            force_full=endpoint.cached,
                        )
                elif isinstance(result, Response):
                    response = result
                elif selected is not None and selected.renderer is not None:
                    response = await Chano._render_representation(
                        result,
                        selected=selected,
                        layouts=errors.layouts,
                        status_code=200,
                        headers={},
                        appended_headers=[],
                        request=request,
                        cache=cache,
                        body_decoders=body_decoders,
                        force_full=endpoint.cached,
                    )
                else:
                    response = JSONResponse(result)
            except Exception as exc:
                response = await to_response(
                    exc, errors.context(request, body_decoders, force_full=force_full)
                )
            if varies_by_accept:
                merge_vary(response, "Accept")
            return response

        return call

    def _dev_file(self, request: Request) -> Response | None:
        """The docs, ``openapi.json`` or a ``public_dir`` file at the path,
        with Build Output precedence; ``405`` for methods other than
        ``GET``/``HEAD``.

        The build writes ``openapi.json`` and ``docs.html`` over ``public/``,
        but ``public/docs`` wins over the ``docs`` -> ``docs.html`` rewrite.
        """
        path, openapi_url = request.path, f"{self.base_path}/openapi.json"
        docs_html = f"{self.base_path}/docs.html"
        if self.docs and path == openapi_url:
            self._require_get(request)
            return JSONResponse(self.openapi())
        if self.docs and path == docs_html:
            self._require_get(request)
            return HTMLResponse(swagger_html(self.title, openapi_url))
        if response := self._static_file(path, request.method):
            return response
        if self.docs and path == f"{self.base_path}/docs":
            self._require_get(request)
            return HTMLResponse(swagger_html(self.title, openapi_url))
        return None

    @staticmethod
    def _require_get(request: Request) -> None:
        if request.method not in ("GET", "HEAD"):
            raise MethodNotAllowed("Method Not Allowed", headers={"allow": "GET, HEAD"})

    def _static_file(self, path: str, method: str = "GET") -> Response | None:
        if self.public_dir is None or path.endswith("/"):
            return None
        if self.base_path:
            # Only paths strictly under the prefix: not /apiary or /api itself.
            if not path.startswith(f"{self.base_path}/"):
                return None
            path = path[len(self.base_path) :]
        try:
            file = (self.public_dir / path.lstrip("/")).resolve()
            if not file.is_relative_to(self.public_dir) or not file.is_file():
                return None
        except (OSError, RuntimeError, ValueError):  # symlink loops, NUL bytes
            return None
        if method not in ("GET", "HEAD"):
            raise MethodNotAllowed("Method Not Allowed", headers={"allow": "GET, HEAD"})
        media_type = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        return Response(file.read_bytes(), media_type=media_type)


class EndpointASGIApp:
    """Single-endpoint ASGI app for private Vercel functions (queues, schedules).

    Accepts any path on ``methods``, runs the ``Endpoint`` with Chano's
    ``after()`` context, maps raised exceptions with ``to_response()``, and
    serializes non-``Response`` return values as JSON (or empty 200 for
    ``None``).
    """

    def __init__(
        self,
        endpoint: Endpoint,
        *,
        methods: Sequence[str] = ("POST",),
        after_backend: AfterBackend = "local",
    ) -> None:
        self.after_backend: AfterBackend = _validate_after_backend(after_backend)
        self.endpoint = endpoint
        self.methods = tuple(dict.fromkeys(m.upper() for m in methods))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await handle_noop_lifespan(receive, send)
            return
        if scope["type"] != "http":
            return

        request = Request(scope, receive)
        async with _after_scope(self.after_backend):
            try:
                if request.method not in self.methods:
                    headers = {"allow": ", ".join(sorted(self.methods))}
                    raise MethodNotAllowed("Method Not Allowed", headers=headers)
                result = await self.endpoint.call(request)
                if isinstance(result, Failure):
                    raise result
                if isinstance(result, Response):
                    response = result
                elif result is None:
                    response = Response(status_code=200)
                else:
                    response = JSONResponse(result)
            except Exception as exc:
                response = await to_response(
                    exc,
                    ErrorContext(
                        request=request,
                        recover=(),
                        layouts=(),
                        body_decoders=_DEFAULT_BODY_DECODERS,
                    ),
                )
            await response(
                request._response_receive, send, include_body=request.method != "HEAD"
            )
