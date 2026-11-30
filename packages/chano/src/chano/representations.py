"""Declared route representations, views, ``Rendered[M]``, and RFC 9110 selection."""

from __future__ import annotations

import inspect
import math
import types
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, Union, get_args, get_origin, overload

from chano.responses import Failure, Outcome, Response, _unwrap_type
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


type _SuccessOrFailure[T] = (
    Outcome[T] | Accepted[None] | NoContent | NotModified | SeeOther | Failure[Any]
)


class RepresentDecorator[T](Protocol):
    """Decorator attaching a representation to a sync or async route handler."""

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

    def __call__(self, fn: Any) -> Any: ...


class RepresentationFactory(Protocol):
    """Factory returned by ``representation(media_type)``."""

    def __call__[T](self, view: View[T], /) -> RepresentDecorator[T]: ...


@dataclass(frozen=True, slots=True)
class SelectedRepresentation:
    """The representation selected for a request before the handler runs."""

    media_type: str
    name: str


@dataclass(frozen=True, slots=True)
class DeclaredRepresentation:
    """A representation entry attached to a route handler."""

    media_type: str
    name: str
    view: Callable[..., Any] | None = None

    @property
    def selected(self) -> SelectedRepresentation:
        return SelectedRepresentation(media_type=self.media_type, name=self.name)


@dataclass(frozen=True, slots=True)
class BoundRepresentation:
    """A declared representation with its compiled view ``Endpoint`` (if any)."""

    declared: DeclaredRepresentation
    view_endpoint: Endpoint | None = None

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
    items: Sequence[DeclaredRepresentation],
    *,
    owner: Any = None,
) -> tuple[DeclaredRepresentation, ...]:
    seen: set[str] = set()
    for item in items:
        if item.media_type in seen:
            target = (
                f" on {getattr(owner, '__qualname__', repr(owner))}"
                if owner is not None
                else ""
            )
            raise ValueError(
                f"duplicate representation for media type {item.media_type!r}{target}"
            )
        seen.add(item.media_type)
    return tuple(items)


def _attach(fn: Any, items: Sequence[DeclaredRepresentation]) -> Any:
    existing: tuple[DeclaredRepresentation, ...] = tuple(
        getattr(fn, _REPRESENTATIONS, ())
    )
    # Prepend so top-to-bottom decorator stack order is preference order.
    combined = _check_unique((*items, *existing), owner=fn)
    setattr(fn, _REPRESENTATIONS, combined)
    return fn


def representation(
    media_type: str,
    *,
    name: str | None = None,
) -> RepresentationFactory:
    """Create a typed representation decorator factory for ``media_type``."""
    normalized = _normalize_media_type(media_type)
    rep_name = name if name is not None else _default_name(normalized)

    def factory[T](view: View[T], /) -> RepresentDecorator[T]:
        entry = DeclaredRepresentation(normalized, rep_name, view)

        def decorator(fn: Any) -> Any:
            return _attach(fn, (entry,))

        return decorator

    return factory


class Representation[T]:
    """Object form of a representation pairing a ``media_type`` with a ``view``."""

    def __init__(
        self,
        media_type: str,
        view: View[T],
        *,
        name: str | None = None,
    ) -> None:
        self.media_type = _normalize_media_type(media_type)
        self.view = view
        self.name = name if name is not None else _default_name(self.media_type)


def represent[T](*representations: Representation[T]) -> RepresentDecorator[T]:
    """Attach one or more ``Representation`` objects to a route handler."""
    if not representations:
        raise ValueError("represent() requires at least one Representation")
    entries = _check_unique(
        tuple(
            DeclaredRepresentation(rep.media_type, rep.name, rep.view)
            for rep in representations
        )
    )

    def decorator(fn: Any) -> Any:
        return _attach(fn, entries)

    return decorator


represent_html = representation("text/html")
represent_markdown = representation("text/markdown")

_JSON_REPRESENTATION = DeclaredRepresentation("application/json", "json", None)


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


def _union_members(annotation: Any) -> tuple[Any, ...]:
    unwrapped = _unwrap_type(annotation)
    if get_origin(unwrapped) in (Union, types.UnionType):
        members: list[Any] = []
        for arg in get_args(unwrapped):
            members.extend(_union_members(arg))
        return tuple(members)
    return (unwrapped,)


def _is_raw_response_only(fn: Callable[..., Any]) -> bool:
    """Return whether ``fn`` is annotated to return only raw ``Response`` types
    (excluding ``Outcome``) alongside optional ``Failure``s."""
    try:
        ann = inspect.signature(fn, eval_str=True).return_annotation
    except Exception:
        return False
    if ann is inspect.Parameter.empty or ann is None:
        return False
    non_failure: list[Any] = []
    for member in _union_members(ann):
        origin = get_origin(member) or member
        if isinstance(origin, type) and issubclass(origin, Failure):
            continue
        non_failure.append(origin)
    return bool(non_failure) and all(
        isinstance(t, type) and issubclass(t, Response) and not issubclass(t, Outcome)
        for t in non_failure
    )


def declared_representations(
    fn: Callable[..., Any],
) -> tuple[DeclaredRepresentation, ...]:
    """Return the route's representations in preference order (top decorator first).

    Undecorated handlers default to ``application/json`` unless annotated to
    return only raw ``Response`` subclasses (such as ``StreamingResponse`` or
    ``SSEResponse``), which opt out of representation selection.
    """
    attached = getattr(fn, _REPRESENTATIONS, None)
    if attached is not None:
        return _check_unique(tuple(attached), owner=fn)
    if _is_raw_response_only(fn):
        return ()
    return (_JSON_REPRESENTATION,)


def _accept_score(accept: str, media_type: str) -> tuple[int, float]:
    """Return ``(specificity, q)`` for ``media_type`` against an ``Accept`` header."""
    if "/" not in media_type:
        return (0, 0.0)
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
                        parsed = float(value.strip())
                    except ValueError:
                        q = 0.0
                    else:
                        q = (
                            parsed
                            if not math.isnan(parsed) and 0.0 <= parsed <= 1.0
                            else 0.0
                        )
                    break
        if specificity > best_specificity or (
            specificity == best_specificity and q > best_q
        ):
            best_specificity = specificity
            best_q = q
    return best_specificity, best_q


def select_representation[R: (DeclaredRepresentation, BoundRepresentation)](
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
    for candidate in candidates:
        specificity, q = _accept_score(accept, candidate.media_type)
        if specificity == 0 or q <= 0.0:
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
    merged = {
        key.lower(): value
        for key, value in headers.items()
        if key.lower() not in ("content-type", "content-length")
    }
    if isinstance(result, Rendered):
        content = result.content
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

    response = Response(
        body,
        status_code=status_code,
        headers=merged,
        media_type=media_type,
    )
    response._appended_headers = appended_headers
    return response
