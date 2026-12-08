"""Work out a handler's inputs from its signature.

- a parameter named like a path segment (``[item_id]``) comes from the path
- a model (msgspec ``Struct``, dataclass, attrs class, or pydantic
  ``BaseModel``) comes from the JSON body
- a ``Request`` annotation receives the request
- ``Depends(fn)`` is the result of calling ``fn``, resolved the same way
- anything else is a query parameter

``Annotated[T, Query()]``, ``Annotated[T, Header()]``, ``Annotated[T, Cookie()]``,
and ``Annotated[T, Body()]`` override the inferred source.
``lazy(factory)`` makes a process-wide value usable as ``x: T = Depends(...)``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import dataclasses
import functools
import inspect
import re
import threading
import types
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import (
    Any,
    Literal,
    Protocol,
    Union,
    get_args,
    get_origin,
    get_type_hints,
    overload,
    runtime_checkable,
)
from urllib.parse import parse_qs

import msgspec

from chano._multipart import MULTIPART, parse_multipart
from chano._multipart import Upload as Upload
from chano._pydantic import (
    is_pydantic_model,
    pydantic_adapter,
    validate_json,
    validate_python,
)
from chano._typing import split_annotated, type_key, union_members, unwrap
from chano.exceptions import RequestValidationError
from chano.requests import Request
from chano.responses import Response
from chano.security import HTTPBearer
from chano.status import UnsupportedMediaType

_MISSING: Any = object()


class DependsInfo:
    def __init__(self, dependency: Callable[..., Any]) -> None:
        self.dependency = dependency


class ParamInfo:
    def __init__(
        self,
        source: str,
        alias: str | None,
        *,
        media_types: Sequence[str] | None = None,
    ) -> None:
        self.source = source
        self.alias = alias
        self.media_types = (
            tuple(mt.split(";", 1)[0].strip().lower() for mt in media_types)
            if media_types is not None
            else None
        )


@overload
def Depends[T](dependency: Callable[..., Awaitable[T | Response]]) -> T: ...
@overload
def Depends[T](dependency: Callable[..., T | Response]) -> T: ...
def Depends(dependency: Callable[..., Any]) -> Any:
    """Declare a parameter as the result of calling ``dependency``.

    Use it as a default value: ``user: User = Depends(current_user)``. The
    dependency's own parameters are request inputs resolved like a handler's,
    it runs at most once per request (guards, handler, views and layouts share
    the result), and returning a ``Response`` from it ends the request with
    that response. Generator functions are not supported.
    """
    return DependsInfo(dependency)


def Query(*, alias: str | None = None) -> ParamInfo:
    """Read a parameter from the query string: ``q: Annotated[str, Query()]``.

    Needed only to override the inferred source, such as for a model that
    would otherwise be the body, or to read a name the parameter cannot have
    with ``alias``. A list annotation collects every value given for the name.
    """
    return ParamInfo("query", alias)


def Header(*, alias: str | None = None) -> ParamInfo:
    """Read a parameter from a request header: ``Annotated[str, Header()]``.

    The header name is the parameter name with ``_`` as ``-``
    (``user_agent`` reads ``user-agent``) unless ``alias`` names it. Names
    match case-insensitively, and a list annotation collects repeated headers.
    """
    return ParamInfo("header", alias)


def Cookie(*, alias: str | None = None) -> ParamInfo:
    """Read a parameter from a request cookie: ``Annotated[str, Cookie()]``.

    The cookie name is the parameter name unless ``alias`` names it.
    """
    return ParamInfo("cookie", alias)


def Body(
    *,
    alias: str | None = None,
    media_types: Sequence[str] | None = None,
) -> ParamInfo:
    """Read a parameter from the request body: ``Annotated[T, Body()]``.

    Models are body parameters already; use this for other types, to accept
    only some ``media_types`` (others get ``415``), or to rename a key with
    ``alias``. One body parameter decodes the whole body; several are each one
    key of a JSON object or one field of a form.
    """
    return ParamInfo("body", alias, media_types=media_types)


@overload
def lazy[T](
    factory: Callable[[], Coroutine[Any, Any, T]],
) -> Callable[[], Coroutine[Any, Any, T]]: ...
@overload
def lazy[T](factory: Callable[[], T]) -> Callable[[], T]: ...
def lazy(factory: Callable[[], Any]) -> Callable[[], Any]:
    """A zero-argument callable that creates its value with ``factory()`` on
    first call and returns that value for the life of the process.

    Creation runs under a lock, so concurrent first calls run ``factory``
    once. For an async ``factory`` (a coroutine function or an instance with
    ``async def __call__``) the first call's task is shared: callers await
    it, even from other threads' event loops, and cancelling one caller does
    not cancel the creation. If ``factory`` raises, nothing is cached and
    the next call tries again.

    The callable takes no parameters, so ``Depends(lazy(factory))`` adds no
    request inputs even when ``factory`` has defaulted parameters.
    """
    lock = threading.Lock()
    value: Any = _MISSING

    if not _is_async(factory):

        def get():
            nonlocal value
            if value is _MISSING:
                with lock:
                    if value is _MISSING:
                        value = factory()
            return value

        return _named(get, factory)

    # A concurrent.futures.Future, unlike an asyncio one, can be awaited from
    # any thread's event loop, so overlapping loops share one creation. The
    # task is held here too: the event loop keeps only weak references to
    # tasks, and the caller that started it may be cancelled and dropped.
    pending: tuple[concurrent.futures.Future[Any], asyncio.Task[Any]] | None = None

    async def create() -> Any:
        # Calling factory() in the task body makes a synchronous raise fail
        # this attempt like any other error.
        return await factory()

    def settle(future: concurrent.futures.Future[Any], task: asyncio.Task[Any]):
        nonlocal pending, value
        with lock:
            pending = None
            if not task.cancelled() and task.exception() is None:
                value = task.result()
        if task.cancelled():
            future.cancel()
        elif (error := task.exception()) is not None:
            future.set_exception(error)
        else:
            future.set_result(task.result())

    async def aget():
        nonlocal pending
        if value is not _MISSING:
            return value
        with lock:
            if value is not _MISSING:
                return value
            if pending is None:
                task = asyncio.ensure_future(create())
                future = concurrent.futures.Future()
                task.add_done_callback(functools.partial(settle, future))
                pending = (future, task)
            future, _ = pending
        return await _await_shared(future)

    return _named(aget, factory)


async def _await_shared(future: concurrent.futures.Future[Any]) -> Any:
    """Await a shared ``concurrent.futures.Future`` without cancelling it if
    this caller is cancelled, and without logging when an abandoned waiter's
    source later fails."""
    loop = asyncio.get_running_loop()
    waiter: asyncio.Future[Any] = loop.create_future()

    def resolve(done: concurrent.futures.Future[Any]) -> None:
        if waiter.done():
            return
        if done.cancelled():
            waiter.cancel()
        elif (error := done.exception()) is not None:
            waiter.set_exception(error)
        else:
            waiter.set_result(done.result())

    def forward(done: concurrent.futures.Future[Any]) -> None:
        if not waiter.done():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(resolve, done)

    future.add_done_callback(forward)
    return await waiter


def _is_async(factory: Callable[..., Any]) -> bool:
    """A coroutine function, or an instance whose ``__call__`` is one."""
    return inspect.iscoroutinefunction(factory) or inspect.iscoroutinefunction(
        type(factory).__call__
    )


def is_generator_callable(func: Callable[..., Any]) -> bool:
    """A sync or async generator function, or an instance whose ``__call__``
    is one. Calling it only creates a generator, so as a guard it would
    never run. Wrappers can hide one, so ``CallPlan.call`` also refuses a
    guard whose result is a generator."""
    return any(
        inspect.isgeneratorfunction(target) or inspect.isasyncgenfunction(target)
        for target in (func, type(func).__call__)
    )


def _returns_bool(func: Callable[..., Any]) -> bool:
    """Whether ``func``'s return annotation is ``bool`` or a union including it."""
    try:
        annotation = inspect.signature(func, eval_str=True).return_annotation
    except (NameError, TypeError, ValueError):
        return False
    return any(member is bool for member in map(unwrap, union_members(annotation)))


def _named(func: Callable[[], Any], factory: Callable[..., Any]) -> Callable[[], Any]:
    """Copy ``factory``'s name and docs without ``__wrapped__``, which would
    make ``inspect.signature`` report the factory's parameters."""
    for attr in ("__module__", "__name__", "__qualname__", "__doc__"):
        if hasattr(factory, attr):
            setattr(func, attr, getattr(factory, attr))
    return func


@dataclass(frozen=True)
class Field:
    name: str
    source: str  # path | query | header | cookie | body | request | depends
    alias: str
    annotation: Any  # as written, including any Annotated[..., Meta(...)]
    default: Any = _MISSING
    dependency: CallPlan | None = None
    embed: bool = False
    """Bind one named field of a body object instead of the whole body."""
    marker: ParamInfo | None = None
    adapter: Any = None
    """Cached ``pydantic.TypeAdapter`` for Pydantic-backed annotations."""
    media_types: tuple[str, ...] | None = None
    """Allowed media types for ``Body(...)`` parameters."""

    @property
    def required(self) -> bool:
        return self.default is _MISSING

    @property
    def is_list(self) -> bool:
        return _is_list_type(self.annotation)


type Resolver = Callable[[inspect.Parameter, Mapping[Any, Any]], Any]


@dataclass(frozen=True)
class _ExtraField:
    parameter: inspect.Parameter
    resolve: Resolver


def _is_list_type(annotation: Any) -> bool:
    annotation = unwrap(annotation)
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        non_none = [
            arg for arg in get_args(annotation) if unwrap(arg) not in (None, type(None))
        ]
        return bool(non_none) and all(_is_list_type(arg) for arg in non_none)
    return origin in (list, set, tuple, Sequence) or annotation in (
        list,
        set,
        tuple,
        Sequence,
    )


def _key(func: Callable[..., Any]) -> Any:
    """``func``'s identity for the per-request cache and schema traversal.

    Distinct callables never share a key, even when they compare equal. A
    bound method is keyed by its instance and function, since each
    ``obj.method`` access makes a new method object. The ``CallPlan`` tree
    holds every callable, so the ids stay valid."""
    if isinstance(func, types.MethodType):
        return (id(func.__self__), id(func.__func__))
    return id(func)


@dataclass
class RequestInput:
    """One documented request input and every field that reads it."""

    fields: list[Field]
    """Its consumers, first use first; all share ``source`` and ``alias``."""

    @property
    def source(self) -> str:
        return self.fields[0].source

    @property
    def alias(self) -> str:
        return self.fields[0].alias

    @property
    def embed(self) -> bool:
        return self.fields[0].embed

    @property
    def required(self) -> bool:
        """Required if any consumer requires it, since each one validates."""
        return any(field.required for field in self.fields)

    @property
    def annotations(self) -> list[Any]:
        return [field.annotation for field in self.fields]


def remaining_parameters(
    signature: inspect.Signature, *, leading: int
) -> Iterator[inspect.Parameter]:
    """Yield named parameters not supplied by the caller's leading arguments."""
    for parameter in signature.parameters.values():
        if leading > 0 and parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            leading -= 1
        elif parameter.kind not in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            yield parameter


@dataclass(frozen=True)
class CallPlan:
    """A callable and its compiled argument bindings and inherited guards."""

    func: Callable[..., Any]
    return_annotation: Any
    _fields: tuple[Field | _ExtraField, ...]
    _positional_only: tuple[str, ...]
    _guard_groups: tuple[tuple[CallPlan, ...], ...]

    @classmethod
    def compile(
        cls,
        func: Callable[..., Any],
        *,
        path_params: set[str] | None = None,
        leading: int = 0,
        guards: Sequence[Sequence[Callable[..., Any]]] = (),
        default_source: str = "query",
        extra_kinds: Mapping[Any, Resolver] | None = None,
    ) -> CallPlan:
        """Bind parameters by annotation or source, with optional custom resolvers.

        Custom kinds apply to the callable itself, not its dependencies. They
        are keyed by the parameter annotation or by the default source, after
        recognizing Depends and Request.
        """
        path_params = set() if path_params is None else path_params
        signature = inspect.signature(func, eval_str=True)
        parameters = (
            remaining_parameters(signature, leading=leading)
            if leading or extra_kinds
            else signature.parameters.values()
        )
        fields: list[Field | _ExtraField] = []
        positional_only: list[str] = []
        for parameter in parameters:
            if (leading or extra_kinds) and (
                parameter.kind is inspect.Parameter.POSITIONAL_ONLY
            ):
                positional_only.append(parameter.name)
            fields.append(
                _field(
                    parameter,
                    path_params,
                    default_source=default_source,
                    extra_kinds=extra_kinds,
                    allow_positional_only=bool(leading or extra_kinds),
                )
            )
        has_named_upload = any(
            field.source == "body" and _is_named_upload(field.annotation)
            for field in fields
            if isinstance(field, Field)
        )
        if has_named_upload:
            fields = [
                dataclasses.replace(field, source="body")
                if isinstance(field, Field)
                and field.source == "query"
                and field.marker is None
                else field
                for field in fields
            ]
        body_count = sum(
            isinstance(field, Field) and field.source == "body" for field in fields
        )
        for index, field in enumerate(fields):
            if (
                isinstance(field, Field)
                and field.source == "body"
                and (
                    body_count > 1
                    or (
                        _is_named_upload(field.annotation)
                        and (field.marker is None or field.marker.alias is not None)
                    )
                )
            ):
                fields[index] = dataclasses.replace(field, embed=True)
        for guard in (guard for group in guards for guard in group):
            if is_generator_callable(guard):
                raise TypeError(
                    f"inherited guard {guard!r} is a generator function: it "
                    "would never run; use a plain or async function"
                )
            if _returns_bool(guard):
                raise TypeError(
                    f"guard {guard!r} is annotated to return bool, but a "
                    "returned value never blocks a request: return or raise a "
                    "Response such as Forbidden(...) to block, and return None "
                    "(or a value for Depends to share) to continue"
                )
        return cls(
            func,
            signature.return_annotation,
            tuple(fields),
            tuple(positional_only),
            tuple(
                tuple(cls.compile(guard, path_params=path_params) for guard in group)
                for group in guards
            ),
        )

    def _guards(self) -> Iterator[CallPlan]:
        for group in self._guard_groups:
            yield from group

    def _walk(self) -> Iterator[CallPlan | Field]:
        """Inherited guards root to leaf, then this endpoint: each callable
        once, as it runs once per request, followed by its own fields in
        parameter order with each ``Depends`` walked in place. Never calls
        anything."""
        seen: set[Any] = set()

        def visit(endpoint: CallPlan) -> Iterator[CallPlan | Field]:
            seen.add(_key(endpoint.func))
            yield endpoint
            for field in endpoint._fields:
                if isinstance(field, _ExtraField):
                    continue
                if not field.dependency:
                    yield field
                elif _key(field.dependency.func) not in seen:
                    yield from visit(field.dependency)

        for guard in self._guards():
            if _key(guard.func) not in seen:
                yield from visit(guard)
        yield from visit(self)

    def request_inputs(self) -> list[RequestInput]:
        """Every input read from the request, including via dependencies and
        inherited guards, in first-use order.

        A path, query, header, cookie or embedded body input repeated across
        callables (same source and alias, header names case-insensitively)
        is one input holding every consumer. Each whole-body field is its own
        input, since each decodes the entire body. A query or header input read
        as a list by one consumer and as a single value by another has no schema
        both accept, so it raises ``ValueError``."""
        inputs: dict[Any, RequestInput] = {}
        for field in self._walk():
            if not isinstance(field, Field) or field.source == "request":
                continue
            whole = field.source == "body" and not field.embed
            alias = field.alias.lower() if field.source == "header" else field.alias
            key = object() if whole else (field.source, alias)
            request_input = inputs.setdefault(key, RequestInput([]))
            first = request_input.fields[0] if request_input.fields else None
            if (
                field.source in ("query", "header")
                and first
                and first.is_list != field.is_list
            ):
                raise ValueError(
                    f"{field.source} input {field.alias!r} is read as a list by "
                    "one dependency and as a single value by another"
                )
            request_input.fields.append(field)
        return list(inputs.values())

    @property
    def needs_multipart(self) -> bool:
        """Whether this callable, its dependencies, or its guards use multipart."""
        return any(
            isinstance(field, Field)
            and (
                _contains_upload(field.annotation)
                or (field.source == "body" and MULTIPART in (field.media_types or ()))
            )
            for field in self._walk()
        )

    def security_schemes(self) -> Iterator[HTTPBearer]:
        """Every credential scheme used here, by a dependency or a guard."""
        for endpoint in self._walk():
            if isinstance(endpoint, CallPlan) and isinstance(endpoint.func, HTTPBearer):
                yield endpoint.func

    def response_plans(self) -> Iterator[CallPlan]:
        """Yield this endpoint, then its direct dependencies, then its inherited
        guards (nearest segment first), then their dependencies level by level."""
        seen: set[Any] = set()
        level: list[CallPlan] = [self]
        guards = [guard for group in reversed(self._guard_groups) for guard in group]
        while level:
            next_level: list[CallPlan] = []
            for current in level:
                key = _key(current.func)
                if key in seen:
                    continue
                seen.add(key)
                yield current
                next_level.extend(
                    f.dependency
                    for f in current._fields
                    if isinstance(f, Field) and f.dependency is not None
                )
            level, guards = [*next_level, *guards], []

    async def call(
        self,
        *leading: Any,
        request: Request,
        cache: dict[Any, Any] | None = None,
        body_decoders: Mapping[str, BodyDecoder] | None = None,
        extra: Mapping[Any, Any] | None = None,
    ) -> Any:
        """Resolve and invoke the callable, sharing dependencies per request."""
        errors: list[dict[str, Any]] = []
        shared_cache = request._dependency_cache if cache is None else cache
        decoders = _DEFAULT_BODY_DECODERS if body_decoders is None else body_decoders
        try:
            for guard in self._guards():  # root to leaf, before any argument
                result = await _depend(guard, request, shared_cache, errors, decoders)
                if errors:
                    raise RequestValidationError(errors)
                if inspect.isgenerator(result) or inspect.isasyncgen(result):
                    # A wrapper hid a generator from is_generator_callable: its
                    # body never ran, so the guard never ran.
                    raise TypeError(
                        f"inherited guard {guard.func!r} returned a generator "
                        "instead of running"
                    )
                if isinstance(result, Response):
                    return result
            result = await self._call(
                request, shared_cache, errors, decoders, leading=leading, extra=extra
            )
        except _ShortCircuit as stop:
            return stop.response
        if errors:
            raise RequestValidationError(errors)
        return result

    async def _call(
        self,
        request: Request,
        cache: dict[Any, Any],
        errors: list[dict[str, Any]],
        body_decoders: Mapping[str, BodyDecoder],
        *,
        leading: tuple[Any, ...] = (),
        extra: Mapping[Any, Any] | None = None,
    ) -> Any:
        """Call ``func`` with resolved arguments: async callables (including
        instances with ``async def __call__``) on the loop, others in a
        worker thread. An awaitable result, such as a sync wrapper's
        coroutine, is awaited, so a guard can never be skipped unawaited."""
        kwargs = await self._resolve(request, cache, errors, body_decoders, extra)
        if errors:
            return None
        args = (*leading, *(kwargs.pop(name) for name in self._positional_only))
        if _is_async(self.func):
            result = self.func(*args, **kwargs)
        else:
            result = await asyncio.to_thread(self.func, *args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def _resolve(
        self,
        request: Request,
        cache: dict[Any, Any],
        errors: list[dict[str, Any]],
        body_decoders: Mapping[str, BodyDecoder],
        extra: Mapping[Any, Any] | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        body = _MISSING
        strict_body = True
        embedded_fields = [
            field for field in self._fields if isinstance(field, Field) and field.embed
        ]
        if embedded_fields:  # keys of an object
            allowed: list[str] | None = None
            for field in embedded_fields:
                if field.media_types is None:
                    continue
                if allowed is None:
                    allowed = list(dict.fromkeys(field.media_types))
                else:
                    accepted = set(field.media_types)
                    allowed = [mt for mt in allowed if mt in accepted]
            decoder = await _select_body_decoder(
                request,
                body_decoders,
                tuple(allowed) if allowed is not None else None,
            )
            if decoder is not None:
                if isinstance(decoder, FieldsBodyDecoder):
                    strict_body = False
                    body = await _run_decoder(
                        decoder.decode_fields(
                            request,
                            {
                                field.alias: field.annotation
                                for field in embedded_fields
                            },
                        ),
                        errors,
                    )
                else:
                    body = await _run_decoder(
                        decoder.decode(request, dict[str, Any]),
                        errors,
                    )

        for field in self._fields:
            if isinstance(field, _ExtraField):
                if errors:
                    break
                kwargs[field.parameter.name] = field.resolve(
                    field.parameter, {} if extra is None else extra
                )
            elif field.source == "request":
                kwargs[field.name] = request
            elif field.dependency:
                value = await _depend(
                    field.dependency, request, cache, errors, body_decoders
                )
                if isinstance(value, Response):
                    raise _ShortCircuit(value)
                kwargs[field.name] = value
            elif field.source == "body" and not field.embed:
                decoder = await _select_body_decoder(
                    request, body_decoders, field.media_types
                )
                if decoder is None:
                    value = _MISSING
                else:
                    value = await _run_decoder(
                        decoder.decode(request, field.annotation),
                        errors,
                    )
                kwargs[field.name] = _or_default(field, value, ["body"], errors)
            elif field.source == "body":
                if body is None:
                    continue
                raw = (
                    body.get(field.alias, _MISSING)
                    if isinstance(body, Mapping)
                    else body
                )
                if (
                    not strict_body
                    and isinstance(raw, str)
                    and not raw
                    and _is_optional_non_string(field.annotation)
                ):
                    raw = None
                kwargs[field.name] = _convert(
                    field, raw, strict=strict_body, errors=errors
                )
            else:
                # Path, query, header and cookie values are strings: convert
                # leniently.
                if field.source == "path":
                    raw = request.path_params.get(field.alias, _MISSING)
                elif field.source == "cookie":
                    raw = request.cookies.get(field.alias, _MISSING)
                else:
                    values = (
                        request.header_values(field.alias)
                        if field.source == "header"
                        else request.query_params.get(field.alias)
                    )
                    raw = values or _MISSING
                    if values and not field.is_list:
                        raw = values[-1]
                kwargs[field.name] = _convert(field, raw, strict=False, errors=errors)
        return kwargs


class _ShortCircuit(Exception):
    def __init__(self, response: Response) -> None:
        self.response = response


async def _depend(
    dependency: CallPlan,
    request: Request,
    cache: dict[Any, Any],
    errors: list[dict[str, Any]],
    body_decoders: Mapping[str, BodyDecoder],
) -> Any:
    """``dependency``'s result, running it only on its first use in this
    request: inherited guards and ``Depends`` share ``cache``."""
    key = _key(dependency.func)
    if key in cache:
        return cache[key]
    value = await dependency._call(request, cache, errors, body_decoders)
    if not errors:
        cache[key] = value
    return value


_ERROR_PATH = re.compile(r" - at `\$(.*)`$")
_PATH_PART = re.compile(r"\.([^.\[]+)|\[(\d+|\.\.\.)\]")


def _error(loc: list[Any], exc: msgspec.MsgspecError) -> dict[str, Any]:
    """Turn a msgspec error into ``{"loc": [...], "msg": "..."}``.

    msgspec reports the first problem it finds, with a path suffix like
    ``- at `$.items[0].price```; fold that path into ``loc``.
    """
    msg = str(exc)
    if match := _ERROR_PATH.search(msg):
        msg = msg[: match.start()]
        for key, index in _PATH_PART.findall(match[1]):
            loc = [*loc, key or (int(index) if index.isdigit() else index)]
    return {"loc": loc, "msg": msg}


class BodyDecoder(Protocol):
    """Protocol for decoding a request body for a specific media type."""

    @property
    def media_type(self) -> str: ...

    async def decode(self, request: Request, annotation: Any) -> Any: ...


@runtime_checkable
class FieldsBodyDecoder(BodyDecoder, Protocol):
    """Optional text decoder for a body shared by multiple parameters.

    ``fields`` maps each field's alias to its annotation. Chano converts the
    returned field values leniently against those annotations.
    """

    async def decode_fields(
        self, request: Request, fields: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


def _parse_media_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type or None


def _accepts_none(annotation: Any) -> bool:
    return any(m in (None, type(None)) for m in map(unwrap, union_members(annotation)))


def _accepts_str(annotation: Any) -> bool:
    for m in map(unwrap, union_members(annotation)):
        if m in (str, Any, object):
            return True
        if get_origin(m) is Literal and "" in get_args(m):
            return True
    return False


def _is_optional_non_string(annotation: Any) -> bool:
    return _accepts_none(annotation) and not _accepts_str(annotation)


def _is_bool_type(annotation: Any) -> bool:
    non_none = [
        m for m in map(unwrap, union_members(annotation)) if m not in (None, type(None))
    ]
    return bool(non_none) and all(m is bool for m in non_none)


def _is_plain_bool_type(annotation: Any) -> bool:
    return _is_bool_type(annotation) and not _accepts_none(annotation)


def _coerce_form_bool(value: Any) -> Any:
    if isinstance(value, str):
        lower = value.lower()
        if lower in ("on", "true", "1"):
            return True
        if lower in ("off", "false", "0"):
            return False
    return value


def _resolved_type_hints(cls: type) -> dict[str, Any]:
    try:
        return get_type_hints(cls, include_extras=True)
    except Exception:
        return {}


def _iter_model_fields(annotation: Any) -> Iterator[tuple[str, Any]]:
    target = unwrap(annotation)
    origin = get_origin(target)
    if origin in (Union, types.UnionType):
        for arg in get_args(target):
            if unwrap(arg) not in (None, type(None)):
                yield from _iter_model_fields(arg)
        return
    if isinstance(target, type) and issubclass(target, msgspec.Struct):
        hints = _resolved_type_hints(target)
        for f in msgspec.structs.fields(target):
            yield f.encode_name, hints.get(f.name, f.type)
    elif is_pydantic_model(target):
        for name, info in getattr(target, "model_fields", {}).items():
            alias = info.validation_alias
            key = alias if isinstance(alias, str) else info.alias or name
            yield key, info.annotation
    elif dataclasses.is_dataclass(target) and isinstance(target, type):
        hints = _resolved_type_hints(target)
        for f in dataclasses.fields(target):
            yield f.name, hints.get(f.name, f.type)
    elif isinstance(target, type) and hasattr(target, "__attrs_attrs__"):
        hints = _resolved_type_hints(target)
        for attr in target.__attrs_attrs__:
            yield attr.name, hints.get(attr.name, attr.type)


def _coerce_form_data(
    parsed: Mapping[str, Sequence[str | Upload]],
    field_types: Sequence[tuple[str, Any]],
) -> dict[str, Any]:
    list_fields = {name for name, ft in field_types if _is_list_type(ft)}
    bool_fields = {name for name, ft in field_types if _is_bool_type(ft)}
    plain_bool_fields = {name for name, ft in field_types if _is_plain_bool_type(ft)}
    optional_non_string_fields = {
        name for name, ft in field_types if _is_optional_non_string(ft)
    }
    data: dict[str, Any] = {}
    for key, values in parsed.items():
        if key in list_fields:
            if values == [""] and key in optional_non_string_fields:
                data[key] = None
            else:
                data[key] = values
            continue
        val = values[-1]
        if val == "" and key in optional_non_string_fields:
            data[key] = None
        elif key in bool_fields:
            data[key] = _coerce_form_bool(val)
        else:
            data[key] = val
    for key in plain_bool_fields:
        if key not in data:
            data[key] = False
    return data


class JSONBodyDecoder:
    """Default ``application/json`` body decoder."""

    media_type: str = "application/json"

    async def decode(self, request: Request, annotation: Any) -> Any:
        raw = await request.body()
        if not raw:
            return _MISSING
        adapter = pydantic_adapter(annotation)
        if adapter is not None:
            errors: list[dict[str, Any]] = []
            value = validate_json(adapter, raw, ["body"], errors)
            if errors:
                raise RequestValidationError(errors)
            return value
        try:
            return msgspec.json.decode(raw, type=annotation)
        except UnicodeDecodeError as exc:
            raise RequestValidationError([{"loc": ["body"], "msg": str(exc)}]) from None


def _convert_form(data: Any, annotation: Any) -> Any:
    adapter = pydantic_adapter(annotation)
    if adapter is None:
        return msgspec.convert(data, annotation, strict=False)
    errors: list[dict[str, Any]] = []
    value = validate_python(adapter, data, ["body"], strict=False, errors=errors)
    if errors:
        raise RequestValidationError(errors)
    return value


class FormBodyDecoder:
    """Default ``application/x-www-form-urlencoded`` body decoder."""

    media_type: str = "application/x-www-form-urlencoded"

    async def _parse_form(self, request: Request) -> dict[str, list[str]]:
        raw = await request.body()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RequestValidationError([{"loc": ["body"], "msg": str(exc)}]) from None
        return parse_qs(text, keep_blank_values=True)

    async def decode(self, request: Request, annotation: Any) -> Any:
        parsed = await self._parse_form(request)
        data = _coerce_form_data(parsed, list(_iter_model_fields(annotation)))
        return _convert_form(data, annotation)

    async def decode_fields(
        self, request: Request, fields: Mapping[str, Any]
    ) -> dict[str, Any]:
        parsed = await self._parse_form(request)
        return _coerce_form_data(parsed, list(fields.items()))


class MultipartBodyDecoder:
    """Buffered decoder for ``multipart/form-data``; requires ``chano[multipart]``.

    Upload inputs and explicit multipart body media types enable it per endpoint.
    Register an instance on the app to override the limits and enable it globally.
    """

    media_type = MULTIPART

    def __init__(
        self,
        *,
        max_body_bytes: int = 20 * 1024 * 1024,
        max_parts: int = 128,
        max_header_bytes: int = 16 * 1024,
    ) -> None:
        if min(max_body_bytes, max_parts, max_header_bytes) <= 0:
            raise ValueError("Multipart limits must be positive")
        self.max_body_bytes = max_body_bytes
        self.max_parts = max_parts
        self.max_header_bytes = max_header_bytes

    async def _parse(self, request: Request) -> dict[str, list[str | Upload]]:
        return await parse_multipart(
            request,
            max_body_bytes=self.max_body_bytes,
            max_parts=self.max_parts,
            max_header_bytes=self.max_header_bytes,
        )

    async def decode(self, request: Request, annotation: Any) -> Any:
        parsed = await self._parse(request)
        if _is_named_upload(annotation):
            if not parsed:
                return _MISSING
            if len(parsed) != 1:
                raise RequestValidationError(
                    [{"loc": ["body"], "msg": "Expected one multipart field"}]
                )
            name = next(iter(parsed))
            data = _coerce_form_data(parsed, [(name, annotation)])
            return _convert_form(data[name], annotation)
        data = _coerce_form_data(parsed, list(_iter_model_fields(annotation)))
        return _convert_form(data, annotation)

    async def decode_fields(
        self, request: Request, fields: Mapping[str, Any]
    ) -> dict[str, Any]:
        return _coerce_form_data(await self._parse(request), list(fields.items()))


def default_body_decoders() -> tuple[BodyDecoder, ...]:
    """The built-in body decoders: JSON and URL-encoded forms."""
    return (JSONBodyDecoder(), FormBodyDecoder())


def build_body_decoders(
    extra: Sequence[BodyDecoder] = (),
) -> dict[str, BodyDecoder]:
    """Build a media-type -> decoder registry with core defaults plus ``extra``."""
    registry: dict[str, BodyDecoder] = {}
    for decoder in (*default_body_decoders(), *extra):
        media_type = _parse_media_type(decoder.media_type)
        if media_type is None:
            raise ValueError(f"body decoder has empty media_type: {decoder!r}")
        registry[media_type] = decoder
    return registry


_DEFAULT_BODY_DECODERS: dict[str, BodyDecoder] = build_body_decoders()


async def _select_body_decoder(
    request: Request,
    decoders: Mapping[str, BodyDecoder],
    allowed_media_types: tuple[str, ...] | None,
) -> BodyDecoder | None:
    """Resolve the decoder for ``request``, or ``None`` for a missing empty body."""
    media_type = _parse_media_type(request.headers.get("content-type"))
    if media_type is None:
        if await request.body():
            raise UnsupportedMediaType("Missing Content-Type header")
        return None
    if allowed_media_types is not None and media_type not in allowed_media_types:
        raise UnsupportedMediaType(f"Unsupported media type: {media_type}")
    decoder = decoders.get(media_type)
    if decoder is None:
        raise UnsupportedMediaType(f"Unsupported media type: {media_type}")
    return decoder


async def _run_decoder(
    coro: Awaitable[Any],
    errors: list[dict[str, Any]],
) -> Any:
    try:
        return await coro
    except RequestValidationError as exc:
        errors.extend(exc.content.detail)
        return None
    except msgspec.MsgspecError as exc:
        errors.append(_error(["body"], exc))
        return None


def _or_default(
    field: Field, value: Any, loc: list[Any], errors: list[dict[str, Any]]
) -> Any:
    if value is not _MISSING:
        return value
    if field.required:
        errors.append({"loc": loc, "msg": "Field required"})
    return field.default


def _convert(
    field: Field, raw: Any, *, strict: bool, errors: list[dict[str, Any]]
) -> Any:
    loc = [field.source, field.alias]
    if raw is _MISSING:
        return _or_default(field, raw, loc, errors)
    if field.adapter is not None:
        return validate_python(field.adapter, raw, loc, strict=strict, errors=errors)
    try:
        return msgspec.convert(raw, field.annotation, strict=strict)
    except msgspec.MsgspecError as exc:
        errors.append(_error(loc, exc))
        return None


def _is_model(annotation: Any) -> bool:
    members = [t for t in map(unwrap, union_members(annotation)) if t is not type(None)]
    return bool(members) and all(
        isinstance(t, type)
        and (
            issubclass(t, msgspec.Struct)
            or dataclasses.is_dataclass(t)
            or hasattr(t, "__attrs_attrs__")
            or is_pydantic_model(t)
        )
        for t in members
    )


def _is_named_upload(annotation: Any) -> bool:
    members = [
        unwrap(m) for m in union_members(annotation) if unwrap(m) is not type(None)
    ]
    return bool(members) and all(
        member is Upload
        or (get_origin(member) is list and unwrap(get_args(member)[0]) is Upload)
        for member in members
    )


def _contains_upload(annotation: Any) -> bool:
    seen: set[int] = set()

    def visit(ann: Any) -> bool:
        ann = unwrap(ann)
        if ann is Upload:
            return True
        if id(ann) in seen:
            return False
        seen.add(id(ann))
        return any(map(visit, get_args(ann))) or any(
            visit(field) for _, field in _iter_model_fields(ann)
        )

    return visit(annotation)


def _field(
    parameter: inspect.Parameter,
    path_params: set[str],
    *,
    default_source: str,
    extra_kinds: Mapping[Any, Resolver] | None,
    allow_positional_only: bool,
) -> Field | _ExtraField:
    name = parameter.name
    if parameter.kind in (
        inspect.Parameter.VAR_POSITIONAL,
        inspect.Parameter.VAR_KEYWORD,
    ) or (
        parameter.kind is inspect.Parameter.POSITIONAL_ONLY
        and not allow_positional_only
    ):
        raise TypeError(
            f"parameter {name!r} is {parameter.kind.description}; "
            "request inputs must be named parameters that can be passed by keyword"
        )
    annotation = parameter.annotation
    default = parameter.default
    if annotation is inspect.Parameter.empty:
        annotation = Any
    if default is inspect.Parameter.empty:
        default = _MISSING

    # Depends() is a default value: `user: User = Depends(current_user)`.
    # Source markers live in Annotated metadata: `q: Annotated[str, Query()]`.
    if isinstance(default, DependsInfo):
        if is_generator_callable(default.dependency):
            raise TypeError(
                f"parameter {name!r}: Depends({default.dependency!r}) is a generator "
                "dependency; return a value from a plain or async function instead"
            )
        dependency = CallPlan.compile(default.dependency, path_params=path_params)
        return Field(name, "depends", name, annotation, dependency=dependency)
    declared = annotation
    annotation, metadata = split_annotated(annotation)
    if extra_kinds:
        if annotation is Request:
            return Field(name, "request", name, declared)
        resolver = extra_kinds.get(
            type_key(annotation), extra_kinds.get(default_source)
        )
        if resolver is not None:
            return _ExtraField(parameter, resolver)
    if isinstance(default, ParamInfo):
        marker_name = f"{default.source.capitalize()}()"
        raise TypeError(
            f"parameter {name!r}: {marker_name} must be placed inside Annotated[...]"
        )
    marker = next((m for m in metadata if isinstance(m, ParamInfo)), None)
    if annotation is Request:
        return Field(name, "request", name, declared)

    if isinstance(marker, ParamInfo):
        source = marker.source
    elif name in path_params:
        source = "path"
    elif _is_named_upload(annotation) or _is_model(annotation):
        source = "body"
    else:
        source = default_source

    alias = name.replace("_", "-") if source == "header" else name
    if isinstance(marker, ParamInfo) and marker.alias is not None:
        alias = marker.alias
    media_types = marker.media_types if isinstance(marker, ParamInfo) else None
    adapter = pydantic_adapter(declared)
    if source == "body" and adapter is None:
        try:
            msgspec.json.Decoder(declared)
        except TypeError as exc:
            raise TypeError(f"body parameter {name!r}: {exc}") from exc
    return Field(
        name,
        source,
        alias,
        declared,
        default,
        adapter=adapter,
        marker=marker,
        media_types=media_types,
    )
