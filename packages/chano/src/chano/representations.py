"""Declared route representations, views, ``Rendered[M]``, and RFC 9110 selection."""

from __future__ import annotations

import functools
import inspect
import operator
import re
import types
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    Protocol,
    TypeAliasType,
    TypeVar,
    Union,
    get_args,
    get_origin,
    overload,
)

from chano._typing import substitute_typevars, type_key, union_members, unwrap
from chano.responses import (
    Failure,
    Outcome,
    Response,
    _is_bodyless_status,
    resolve_outcome_content,
)
from chano.status import Accepted, NoContent, NotModified, SeeOther

if TYPE_CHECKING:
    from chano.params import Endpoint

_REPRESENTATIONS = "__chano_representations__"


class SupportsHtml(Protocol):
    """Structural protocol satisfied by HTML-safe objects (e.g. htpy, Markup)."""

    def __html__(self) -> str: ...


class Rendered[M = None]:
    """View return wrapper carrying response headers and optional layout metadata."""

    @overload
    def __init__(
        self: Rendered[None],
        content: str | SupportsHtml,
        *,
        meta: None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        content: str | SupportsHtml,
        *,
        meta: M,
        headers: Mapping[str, str] | None = None,
    ) -> None: ...

    def __init__(
        self,
        content: str | SupportsHtml,
        *,
        meta: Any = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.content = content
        self.meta: M = meta
        self.headers: dict[str, str] = dict(headers) if headers else {}


type Renderable = str | SupportsHtml | Rendered[Any]


class View[T](Protocol):
    """A sync or async view rendering a handler's success payload ``T``."""

    def __call__(
        self,
        payload: T,
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Renderable | Awaitable[Renderable]: ...


class Shape[T, U](Protocol):
    """A sync or async transform of a handler's success payload into JSON data."""

    def __call__(
        self, payload: T, /, *args: Any, **kwargs: Any
    ) -> U | Awaitable[U]: ...


type _SuccessOrFailure[T] = (
    Outcome[T] | Accepted[None] | NoContent | NotModified | SeeOther | Failure[Any]
)


@dataclass(frozen=True, slots=True)
class SelectedRepresentation:
    """The representation selected for a request before the handler runs."""

    media_type: str
    name: str


class Representation[T]:
    """A declared route representation that attaches itself as a decorator."""

    media_type: str
    name: str
    view: View[T] | None
    shape: Shape[T, Any] | None

    @overload
    def __init__(
        self,
        media_type: str,
        view: View[T],
        *,
        name: str | None = None,
    ) -> None: ...

    @overload
    def __init__[U](
        self,
        media_type: str,
        *,
        shape: Shape[T, U],
        name: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        media_type: str,
        view: View[T] | None = None,
        *,
        shape: Shape[T, Any] | None = None,
        name: str | None = None,
    ) -> None:
        if (view is None) == (shape is None):
            raise TypeError("Representation requires exactly one of view and shape")
        self.media_type = _normalize_media_type(media_type)
        self.view = view
        self.shape = shape
        self.name = name if name is not None else _default_name(self.media_type)

    @overload
    def __call__[**P](
        self,
        fn: Callable[P, Coroutine[Any, Any, _SuccessOrFailure[T]]],
    ) -> Callable[P, Coroutine[Any, Any, _SuccessOrFailure[T]]]: ...

    @overload
    def __call__[**P](
        self,
        fn: Callable[P, _SuccessOrFailure[T]],
    ) -> Callable[P, _SuccessOrFailure[T]]: ...

    def __call__(self, fn: Any) -> Any:
        return _attach(fn, (self,))

    @property
    def selected(self) -> SelectedRepresentation:
        return SelectedRepresentation(media_type=self.media_type, name=self.name)


class GenericRepresentation(Representation[Any]):
    """Base for reusable polymorphic representations, such as generic envelopes.

    The callable must accept every payload type the decorator is used with. The
    handler binds the payload type at decoration, not at construction.
    """

    @overload
    def __call__[**P, T](
        self,
        fn: Callable[P, Coroutine[Any, Any, _SuccessOrFailure[T]]],
    ) -> Callable[P, Coroutine[Any, Any, _SuccessOrFailure[T]]]: ...

    @overload
    def __call__[**P, T](
        self,
        fn: Callable[P, _SuccessOrFailure[T]],
    ) -> Callable[P, _SuccessOrFailure[T]]: ...

    def __call__(self, fn: Any) -> Any:
        return super().__call__(fn)


@dataclass(frozen=True, slots=True)
class BoundRepresentation:
    """A declared representation with its compiled renderer (if any)."""

    declared: Representation[Any]
    view_endpoint: Endpoint | None = None
    shape_endpoint: Endpoint | None = None

    @property
    def renderer(self) -> Endpoint | None:
        return self.view_endpoint or self.shape_endpoint

    def serialized_type(self, payload_type: Any) -> Any:
        """Return the wire type for this payload, including generic envelopes."""
        if self.view_endpoint is not None:
            return str
        if self.shape_endpoint is None:
            return payload_type
        sig = inspect.signature(self.shape_endpoint.func, eval_str=True)
        parameters = iter(sig.parameters.values())
        mapping: dict[Any, Any] = {}
        if (first := next(parameters, None)) is not None:
            _bind_shape_typevars(first.annotation, payload_type, mapping)
        options = tuple(
            member
            for member in _shape_return_members(
                substitute_typevars(sig.return_annotation, mapping)
            )
            if not _is_failure_type(member)
        )
        return functools.reduce(operator.or_, options) if options else Any

    @property
    def media_type(self) -> str:
        return self.declared.media_type

    @property
    def name(self) -> str:
        return self.declared.name

    @property
    def selected(self) -> SelectedRepresentation:
        return self.declared.selected


def _normalize_media_type(media_type: str) -> str:
    if not isinstance(media_type, str):
        raise TypeError(f"media_type must be a str, got {media_type!r}")
    essence = media_type.split(";", 1)[0].strip().lower()
    if "/" not in essence:
        raise ValueError(f"invalid media type {media_type!r}: expected 'type/subtype'")
    main, sub = essence.split("/", 1)
    if not main or not sub or any(ch.isspace() for ch in essence):
        raise ValueError(f"invalid media type {media_type!r}: expected 'type/subtype'")
    return essence


def _default_name(media_type: str) -> str:
    return media_type.split("/", 1)[1]


def _check_unique(
    items: Sequence[Representation[Any]],
    *,
    owner: Callable[..., Any],
) -> tuple[Representation[Any], ...]:
    seen: set[str] = set()
    for item in items:
        if item.media_type in seen:
            target = getattr(owner, "__qualname__", repr(owner))
            raise ValueError(
                f"duplicate representation for media type {item.media_type!r} "
                f"on {target}"
            )
        seen.add(item.media_type)
    return tuple(items)


def _attach(fn: Any, items: Sequence[Representation[Any]]) -> Any:
    existing: tuple[Representation[Any], ...] = tuple(getattr(fn, _REPRESENTATIONS, ()))
    # Prepend so top-to-bottom decorator stack order is preference order.
    combined = _check_unique((*items, *existing), owner=fn)
    setattr(fn, _REPRESENTATIONS, combined)
    return fn


class RepresentationFactory(Protocol):
    """Factory returned by ``representation(media_type)``."""

    def __call__[T](self, view: View[T], /) -> Representation[T]: ...


def representation(
    media_type: str,
    *,
    name: str | None = None,
) -> RepresentationFactory:
    """Create a typed representation factory for ``media_type``."""
    normalized = _normalize_media_type(media_type)

    def factory[T](view: View[T], /) -> Representation[T]:
        return Representation(normalized, view, name=name)

    return factory


class _ViewlessRepresentation(Representation[Any]):
    """Internal candidate for built-in JSON or a pre-rendered snapshot."""

    def __init__(self, media_type: str, name: str) -> None:
        self.media_type = media_type
        self.name = name
        self.view = None
        self.shape = None


represent_html = representation("text/html")
represent_markdown = representation("text/markdown")

_JSON_REPRESENTATION = _ViewlessRepresentation("application/json", "json")


@overload
def represent_json[**P, T](
    fn: Callable[P, Coroutine[Any, Any, _SuccessOrFailure[T]]],
) -> Callable[P, Coroutine[Any, Any, _SuccessOrFailure[T]]]: ...


@overload
def represent_json[**P, T](
    fn: Callable[P, _SuccessOrFailure[T]],
) -> Callable[P, _SuccessOrFailure[T]]: ...


def represent_json(fn: Any) -> Any:
    """Attach the built-in ``application/json`` representation to a route handler."""
    return _attach(fn, (_JSON_REPRESENTATION,))


def _success_types(fn: Callable[..., Any]) -> tuple[Any, ...]:
    try:
        ann = inspect.signature(fn, eval_str=True).return_annotation
    except (NameError, TypeError, ValueError):
        return (Any,)
    return tuple(
        origin
        for member in map(unwrap, union_members(ann))
        if not (
            isinstance(origin := get_origin(member) or member, type)
            and issubclass(origin, Failure)
        )
    )


def _is_raw_type(origin: Any) -> bool:
    return (
        isinstance(origin, type)
        and issubclass(origin, Response)
        and not issubclass(origin, Outcome)
    )


def may_return_raw(fn: Callable[..., Any]) -> bool:
    return any(_is_raw_type(t) for t in _success_types(fn))


def declared_representations(
    fn: Callable[..., Any],
) -> tuple[Representation[Any], ...]:
    """Return the route's representations in preference order (top decorator first).

    Undecorated handlers default to ``application/json`` unless annotated to
    return only raw ``Response`` subclasses (such as ``StreamingResponse`` or
    ``SSEResponse``), which opt out of representation selection.
    """
    attached = getattr(fn, _REPRESENTATIONS, None)
    if attached is not None:
        return _check_unique(tuple(attached), owner=fn)
    success_types = _success_types(fn)
    if success_types and all(_is_raw_type(t) for t in success_types):
        return ()
    return (_JSON_REPRESENTATION,)


def _split_quoted(header: str, separator: str) -> Iterator[str]:
    """Split a field list or parameter list outside HTTP quoted strings."""
    start = 0
    quoted = escaped = False
    for i, char in enumerate(header):
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char == separator:
            yield header[start:i].strip()
            start = i + 1
    if not quoted:
        yield header[start:].strip()


@dataclass(frozen=True, slots=True)
class _MediaRange:
    main: str
    sub: str
    params: dict[str, str]
    quality: float

    def score(
        self, main: str, sub: str, params: Mapping[str, str]
    ) -> tuple[int, int, float]:
        if self.main not in ("*", main) or self.sub not in ("*", sub):
            return (0, 0, 0.0)
        for name, value in self.params.items():
            if name == "charset" and name not in params:
                continue
            if params.get(name) != value:
                return (0, 0, 0.0)
        return (
            1 + (self.main != "*") + (self.sub != "*"),
            len(self.params),
            self.quality,
        )


def _accept_ranges(accept: str) -> Iterator[_MediaRange]:
    for item in _split_quoted(accept, ","):
        parts = _split_quoted(item, ";")
        main, sep, sub = next(parts, "").lower().partition("/")
        if not sep or not main or not sub or (main == "*" and sub != "*"):
            continue
        params = {}
        quality = 1.0
        for part in parts:
            key, sep, value = part.partition("=")
            key, value = key.strip().lower(), value.strip()
            if key == "q":
                quality = (
                    float(value)
                    if re.fullmatch(r"0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?", value)
                    else 0.0
                )
                break  # parameters after the weight are accept extensions
            if not sep or not key or not value or key in params:
                quality = 0.0
                break
            if value.startswith('"') and value.endswith('"'):
                value = re.sub(r"\\(.)", r"\1", value[1:-1])
            params[key] = value.lower() if key == "charset" else value
        yield _MediaRange(main, sub, params, quality)


def select_representation[R: (Representation[Any], BoundRepresentation)](
    accept: str | None,
    candidates: Sequence[R],
) -> R | None:
    """Select the best candidate for ``accept`` by highest q-value, then order."""
    if not candidates:
        return None
    if not accept or not accept.strip():
        return candidates[0]
    best: R | None = None
    best_q = 0.0
    ranges = tuple(_accept_ranges(accept))
    for candidate in candidates:
        main, sub = candidate.media_type.split("/", 1)
        # Text responses are sent with this charset by Response.
        params = {"charset": "utf-8"} if main == "text" else {}
        _, _, q = max((r.score(main, sub, params) for r in ranges), default=(0, 0, 0.0))
        if q <= 0.0:
            continue
        if best is None or q > best_q:
            best = candidate
            best_q = q
    return best


def merge_vary(response: Response, *header_names: str) -> None:
    """Merge ``header_names`` into ``response``'s ``Vary`` header without duplicates."""
    existing = response.headers.get("vary")
    tokens = [t.strip() for t in existing.split(",") if t.strip()] if existing else []
    seen = {t.lower() for t in tokens}
    if "*" in seen:
        return
    for name in header_names:
        if name.lower() not in seen:
            tokens.append(name)
            seen.add(name.lower())
    if tokens:
        response.headers["vary"] = ", ".join(tokens)


def extract_view_result(
    result: Any,
    *,
    headers: dict[str, str],
    view_name: str,
) -> tuple[str, Any, dict[str, str]]:
    """Extract ``(body_text, meta, merged_headers)`` from a view result."""
    merged = {
        key.lower(): value
        for key, value in headers.items()
        if key.lower() not in ("content-type", "content-length")
    }
    meta: Any = None
    if isinstance(result, Rendered):
        content = result.content
        meta = result.meta
        for key, value in result.headers.items():
            lower_key = key.lower()
            if lower_key in ("content-type", "content-length"):
                continue
            if lower_key == "vary" and "vary" in merged:
                existing = [t.strip() for t in merged["vary"].split(",") if t.strip()]
                seen = {t.lower() for t in existing}
                if "*" not in seen:
                    for token in value.split(","):
                        tok = token.strip()
                        if tok and tok.lower() not in seen:
                            existing.append(tok)
                            seen.add(tok.lower())
                    merged["vary"] = ", ".join(existing)
            else:
                merged[lower_key] = value
    else:
        content = result

    if isinstance(content, str):
        body = content
    else:
        html_fn = getattr(content, "__html__", None)
        if callable(html_fn):
            html_result = html_fn()
            if not isinstance(html_result, str):
                raise TypeError(
                    f"view {view_name} returned object whose __html__() returned "
                    f"{html_result!r}, not str"
                )
            body = html_result
        else:
            raise TypeError(
                f"view {view_name} returned {result!r}, expected str, "
                "SupportsHtml, or Rendered"
            )

    return body, meta, merged


def render_view_result(
    result: Any,
    *,
    status_code: int,
    headers: dict[str, str],
    appended_headers: list[tuple[str, str]],
    media_type: str,
    view_name: str,
) -> Response:
    """Convert a view result (``str | SupportsHtml | Rendered``) to ``Response``."""
    body, meta, merged = extract_view_result(
        result, headers=headers, view_name=view_name
    )
    response = Response(
        body,
        status_code=status_code,
        headers=merged,
        media_type=media_type,
    )
    response._appended_headers = appended_headers
    response._rendered_body = body
    response._rendered_meta = meta
    return response


def _strip_annotated(tp: Any) -> Any:
    while get_origin(tp) is Annotated:
        tp = get_args(tp)[0]
    return tp


def _format_type(tp: Any, _seen: frozenset[Any] = frozenset()) -> str:
    tp = _strip_annotated(tp)
    if tp is Any:
        return "Any"
    if tp is type(None):
        return "None"
    if isinstance(tp, TypeAliasType):
        return tp.__name__
    key = type_key(tp)
    if key in _seen:
        return "..."
    next_seen = _seen | {key}
    origin = get_origin(tp)
    if isinstance(origin, TypeAliasType):
        args = get_args(tp)
        if not args:
            return origin.__name__
        formatted_args = ", ".join(
            "..." if arg is Ellipsis else _format_type(arg, next_seen) for arg in args
        )
        return f"{origin.__name__}[{formatted_args}]"
    if origin in (Union, types.UnionType):
        return " | ".join(_format_type(arg, next_seen) for arg in get_args(tp))
    if origin is not None:
        args = get_args(tp)
        origin_name = _format_type(origin, next_seen)
        if not args:
            return origin_name
        formatted_args = ", ".join(
            "..." if arg is Ellipsis else _format_type(arg, next_seen) for arg in args
        )
        return f"{origin_name}[{formatted_args}]"
    if isinstance(tp, type):
        return tp.__qualname__
    return str(tp)


def _is_assignable(
    actual: Any,
    expected: Any,
    _seen: frozenset[tuple[Any, Any]] = frozenset(),
) -> bool:
    """Return whether values of type ``actual`` are accepted by ``expected``."""
    actual = _strip_annotated(actual)
    expected = _strip_annotated(expected)
    if actual is Any or expected is Any or expected is object:
        return True
    if actual == expected:
        return True

    pair = (type_key(actual), type_key(expected))
    if pair in _seen:
        return True
    next_seen = _seen | {pair}

    actual = unwrap(actual)
    expected = unwrap(expected)
    if actual is Any or expected is Any or expected is object:
        return True
    if actual == expected:
        return True

    actual_origin = get_origin(actual)
    if actual_origin in (Union, types.UnionType):
        return all(_is_assignable(arg, expected, next_seen) for arg in get_args(actual))

    expected_origin = get_origin(expected)
    if expected_origin in (Union, types.UnionType):
        return any(_is_assignable(actual, arg, next_seen) for arg in get_args(expected))

    if isinstance(expected, TypeVar):
        if expected.__constraints__:
            return any(
                _is_assignable(actual, c, next_seen) for c in expected.__constraints__
            )
        if expected.__bound__ is not None:
            return _is_assignable(actual, expected.__bound__, next_seen)
        return True

    if isinstance(actual, TypeVar):
        if actual.__constraints__:
            return all(
                _is_assignable(c, expected, next_seen) for c in actual.__constraints__
            )
        if actual.__bound__ is not None:
            return _is_assignable(actual.__bound__, expected, next_seen)
        return True

    if actual_origin is Literal:
        if expected_origin is Literal:
            expected_vals = get_args(expected)
            return all(val in expected_vals for val in get_args(actual))
        return all(
            _is_assignable(type(val), expected, next_seen) for val in get_args(actual)
        )
    if expected_origin is Literal:
        return False

    actual_cls = actual_origin or actual
    expected_cls = expected_origin or expected

    if isinstance(expected_cls, type) and getattr(expected_cls, "_is_protocol", False):
        if getattr(expected_cls, "_is_runtime_protocol", False) and isinstance(
            actual_cls, type
        ):
            try:
                return issubclass(actual_cls, expected_cls)
            except TypeError:
                return True
        return True

    if isinstance(actual_cls, type) and isinstance(expected_cls, type):
        numeric_ok = (expected_cls is float and issubclass(actual_cls, int)) or (
            expected_cls is complex and issubclass(actual_cls, (int, float))
        )
        if not numeric_ok and not issubclass(actual_cls, expected_cls):
            return False

        expected_args = get_args(expected)
        if not expected_args:
            return True
        actual_args = get_args(actual)
        if not actual_args:
            return True

        if expected_cls is tuple:
            if len(expected_args) == 2 and expected_args[1] is Ellipsis:
                elem = expected_args[0]
                if len(actual_args) == 2 and actual_args[1] is Ellipsis:
                    return _is_assignable(actual_args[0], elem, next_seen)
                return all(_is_assignable(arg, elem, next_seen) for arg in actual_args)
            if len(actual_args) == 2 and actual_args[1] is Ellipsis:
                return False
            if len(actual_args) != len(expected_args):
                return False
            return all(
                _is_assignable(a, e, next_seen)
                for a, e in zip(actual_args, expected_args, strict=True)
            )

        if (
            actual_cls is tuple
            and expected_cls in (Sequence, Collection, Iterable)
            and len(expected_args) == 1
        ):
            elem = expected_args[0]
            if len(actual_args) == 2 and actual_args[1] is Ellipsis:
                return _is_assignable(actual_args[0], elem, next_seen)
            return all(_is_assignable(arg, elem, next_seen) for arg in actual_args)

        if len(actual_args) == len(expected_args):
            return all(
                _is_assignable(a, e, next_seen)
                for a, e in zip(actual_args, expected_args, strict=True)
            )
        return True

    return True


def _handler_payload_types(fn: Callable[..., Any]) -> tuple[Any, ...]:
    """Return the handler's annotated success payload types, excluding failures,
    bodyless outcomes, and raw ``Response`` subclasses."""
    try:
        ann = inspect.signature(fn, eval_str=True).return_annotation
    except (NameError, TypeError, ValueError):
        return ()
    if ann is inspect.Parameter.empty or ann is None:
        return ()
    payloads: list[Any] = []
    for member in map(unwrap, union_members(ann)):
        origin = get_origin(member) or member
        if isinstance(origin, type):
            if issubclass(origin, Failure):
                continue
            if issubclass(origin, Outcome):
                status = getattr(origin, "status", None)
                if (
                    isinstance(status, int)
                    and not isinstance(status, bool)
                    and _is_bodyless_status(status)
                ):
                    continue
                raw_content = _strip_annotated(resolve_outcome_content(member))
                if raw_content is None or raw_content is type(None):
                    continue
                if isinstance(raw_content, TypeAliasType) or isinstance(
                    get_origin(raw_content), TypeAliasType
                ):
                    expanded_members = map(unwrap, union_members(raw_content))
                    if type(None) not in expanded_members:
                        if raw_content not in payloads:
                            payloads.append(raw_content)
                        continue
                for sub in map(unwrap, union_members(raw_content)):
                    if (
                        sub is not None
                        and sub is not type(None)
                        and sub not in payloads
                    ):
                        payloads.append(sub)
                continue
            if issubclass(origin, Response):
                continue
            if member is type(None):
                continue
            if member not in payloads:
                payloads.append(member)
        elif member is not None and member is not type(None) and member not in payloads:
            payloads.append(member)
    return tuple(payloads)


def _bind_shape_typevars(
    pattern: Any,
    actual: Any,
    mapping: dict[Any, Any],
    seen: frozenset[tuple[Any, Any]] = frozenset(),
) -> None:
    """Bind variables in a shape's input against the actual payload type."""
    pattern = unwrap(pattern)
    if isinstance(pattern, TypeVar):
        # Keep the payload's metadata when it fills a generic slot.
        previous = mapping.get(pattern)
        mapping[pattern] = previous | actual if previous is not None else actual
        return
    actual = unwrap(actual)
    if not get_args(pattern):
        return
    key = (type_key(pattern), type_key(actual))
    if key in seen:
        return
    seen = seen | {key}
    pattern_origin, actual_origin = get_origin(pattern), get_origin(actual)
    if actual_origin in (Union, types.UnionType):
        for member in get_args(actual):
            _bind_shape_typevars(pattern, member, mapping, seen)
    elif pattern_origin in (Union, types.UnionType):
        candidates = get_args(pattern)
        # Prefer the matching structure over a bare type variable or broader type.
        match = next(
            (
                p
                for p in candidates
                if (get_origin(p) or p) == (actual_origin or actual)
            ),
            None,
        )
        if match is None:
            match = next((p for p in candidates if _is_assignable(actual, p)), None)
        if match is not None:
            _bind_shape_typevars(match, actual, mapping, seen)
    elif _is_assignable(actual, pattern):
        actual_args = get_args(actual)
        pattern_args = get_args(pattern)
        if len(actual_args) == len(pattern_args):
            for p, a in zip(pattern_args, actual_args, strict=True):
                _bind_shape_typevars(p, a, mapping, seen)


def _shape_return_members(annotation: Any) -> Iterator[Any]:
    if annotation is inspect.Signature.empty:
        yield Any
        return
    for member in union_members(annotation):
        # A synchronous shape can return an awaitable, too.
        inner = unwrap(member)
        if get_origin(inner) in (Awaitable, Coroutine):
            yield from _shape_return_members(get_args(inner)[-1])
        else:
            yield type(None) if member is None else member


def _is_failure_type(annotation: Any) -> bool:
    inner = unwrap(annotation)
    cls = get_origin(inner) or inner
    return isinstance(cls, type) and issubclass(cls, Failure)


def _is_markup_type(annotation: Any) -> bool:
    inner = unwrap(annotation)
    cls = get_origin(inner) or inner
    return (
        isinstance(cls, type)
        and cls is not Any
        and not _is_failure_type(cls)
        and (issubclass(cls, (Rendered, Response)) or hasattr(cls, "__html__"))
    )


def check_route_representations(
    fn: Callable[..., Any],
    *,
    route_file: Path | str,
    method: str,
) -> None:
    """Validate representations against their renderer and handler annotations."""
    reps = declared_representations(fn)
    if not any(rep.view is not None or rep.shape is not None for rep in reps):
        return
    payload_types = _handler_payload_types(fn)
    for rep in reps:
        renderer = rep.shape if rep.shape is not None else rep.view
        if renderer is None:
            continue
        try:
            sig = inspect.signature(renderer, eval_str=True)
        except (NameError, TypeError, ValueError):
            continue
        label = "shape" if rep.shape is not None else "view"
        module = getattr(renderer, "__module__", type(renderer).__module__)
        qualname = getattr(renderer, "__qualname__", repr(renderer))
        context = (
            f"route {route_file} ({method}): representation {rep.media_type!r} "
            f"{label} {f'{module}.{qualname}'!r}"
        )
        if rep.shape is not None and any(
            _is_markup_type(member)
            for member in _shape_return_members(sig.return_annotation)
        ):
            raise TypeError(
                f"{context} must return JSON data, not markup or a Response; "
                "use view= for markup"
            )
        first = next(iter(sig.parameters.values()), None)
        if (
            first is None
            or first.kind
            not in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.VAR_POSITIONAL,
            )
            or first.annotation is inspect.Parameter.empty
        ):
            continue
        expected = _strip_annotated(first.annotation)
        if any(not _is_assignable(actual, expected) for actual in payload_types):
            payload_desc = " | ".join(_format_type(tp) for tp in payload_types)
            raise TypeError(
                f"{context} expects {_format_type(expected)}, "
                f"but handler returns {payload_desc}"
            )
