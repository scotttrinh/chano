from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol

from chano._asgi import handle_noop_lifespan
from chano._discovery import AppDiscoveryCache, discover_app_files, resolve_app_relpath
from chano._errors import (
    ProjectError,
    ProjectNotFoundError,
    ProjectTypeError,
    UserError,
)
from chano._loader import ensure_project_root_on_path, validate_handler
from chano._recovery import ErrorContext, to_response
from chano.app import AfterBackend, ASGIApp, _after_scope, _validate_after_backend
from chano.params import _DEFAULT_BODY_DECODERS, CallPlan
from chano.requests import Receive, Request, Scope, Send
from chano.responses import Failure, JSONResponse, Response
from chano.status import MethodNotAllowed


class TriggerSpec(Protocol):
    @property
    def file(self) -> Path: ...

    @property
    def function(self) -> str: ...

    def load(self) -> ModuleType: ...


class TriggerKind[S: TriggerSpec, C, L, A: ASGIApp](Protocol):
    label: str
    file_name: str
    function_prefix: str
    handler_name: str
    handler_group: str
    target: str
    unique_paths: bool

    @property
    def not_found(self) -> type[UserError]: ...

    @property
    def config_type(self) -> type[C]: ...

    def make_spec(self, name: str, file: Path, function: str, app_dir: Path) -> S: ...

    def load(self, spec: S, config: C, handler: Callable[..., Any]) -> L: ...

    def validation_group(self, loaded: L) -> str: ...

    def validate_all(self, loaded: L, previous: Sequence[L]) -> None:
        """Check a registration against earlier registrations in its group."""
        ...

    def asgi_app(self, loaded: L, after_backend: AfterBackend) -> A: ...


def discover_triggers[S: TriggerSpec, C, L, A: ASGIApp](
    kind: TriggerKind[S, C, L, A],
    app_dir: str | Path,
    *,
    cache: AppDiscoveryCache | None = None,
) -> list[S]:
    resolved_app = Path(app_dir).resolve()
    return [
        kind.make_spec(name, file, f"{kind.function_prefix}/{name}", resolved_app)
        for name, file in discover_app_files(
            resolved_app, kind.file_name, label=kind.label, _cache=cache
        )
    ]


def load_trigger[S: TriggerSpec, C, L, A: ASGIApp](
    kind: TriggerKind[S, C, L, A], spec: S
) -> L:
    module = spec.load()
    handler = validate_handler(
        module, kind.handler_name, spec.file, kind_plural=kind.handler_group
    )
    config = vars(module).get(kind.label)
    if not isinstance(config, kind.config_type):
        raise ProjectTypeError(
            f"invalid `{kind.label}` in {spec.file}: "
            f"expected {kind.config_type.__name__}, got {config!r}"
        )
    return kind.load(spec, config, handler)


def load_all_triggers[S: TriggerSpec, C, L, A: ASGIApp](
    kind: TriggerKind[S, C, L, A],
    app_dir: str | Path,
    *,
    cache: AppDiscoveryCache | None = None,
) -> list[L]:
    loaded: list[L] = []
    by_group: dict[str, list[L]] = {}
    seen_paths: dict[str, Path] = {}
    for spec in discover_triggers(kind, app_dir, cache=cache):
        if kind.unique_paths:
            name = spec.function.removeprefix(f"{kind.function_prefix}/")
            if name in seen_paths:
                raise ProjectError(
                    f"duplicate {kind.label} {name!r}: "
                    f"{seen_paths[name]} and {spec.file}"
                )
            seen_paths[name] = spec.file
        item = load_trigger(kind, spec)
        previous = by_group.setdefault(kind.validation_group(item), [])
        kind.validate_all(item, previous)
        previous.append(item)
        loaded.append(item)
    return loaded


def create_trigger_app[S: TriggerSpec, C, L, A: ASGIApp](
    kind: TriggerKind[S, C, L, A],
    app_dir: str | Path,
    function: str,
    *,
    file: str | None = None,
    name: str | None = None,
    after_backend: AfterBackend,
) -> A:
    if file is not None:
        resolved_app = Path(app_dir).resolve()
        if not resolved_app.is_dir():
            raise ProjectNotFoundError(f"app directory not found: {resolved_app}")
        ensure_project_root_on_path(resolved_app)
        trigger_file, _ = resolve_app_relpath(resolved_app, file)
        logical_name = (
            name
            if name is not None
            else function.removeprefix(f"{kind.function_prefix}/")
        )
        spec = kind.make_spec(logical_name, trigger_file, function, resolved_app)
    else:
        for spec in discover_triggers(kind, app_dir):
            if spec.function == function:
                break
        else:
            raise kind.not_found(
                f"no {kind.target} for function {function!r} in {app_dir}"
            )
    return kind.asgi_app(load_trigger(kind, spec), after_backend)


async def invoke_trigger(endpoint: CallPlan, request: Request) -> Any:
    async with _after_scope("local"):
        return await endpoint.call(request=request)


class EndpointASGIApp:
    """Single-endpoint ASGI app for private Vercel functions (queues, schedules).

    Accepts any path on ``methods``, runs the ``CallPlan`` with Chano's
    ``after()`` context, maps raised exceptions with ``to_response()``, and
    serializes non-``Response`` return values as JSON (or empty 200 for
    ``None``).
    """

    def __init__(
        self,
        endpoint: CallPlan,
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
                result = await self.endpoint.call(request=request)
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
