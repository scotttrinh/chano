"""Core nested layouts, ``LayoutMatch``, ``on_slot``, and load-time metadata checks."""

from __future__ import annotations

import asyncio
import enum
import inspect
import types
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Union, get_args, get_origin

from chano.exceptions import RequestValidationError
from chano.params import (
    _DEFAULT_BODY_DECODERS,
    _MISSING,
    BodyDecoder,
    DependsInfo,
    Endpoint,
    _depend,
    _is_async,
    _ShortCircuit,
)
from chano.representations import (
    Rendered,
    SupportsHtml,
    View,
    _format_type,
    _normalize_media_type,
    _strip_annotated,
    _union_members,
    declared_representations,
    merge_vary,
    render_view_result,
)
from chano.requests import Request
from chano.responses import (
    Failure,
    Response,
    StreamingResponse,
    _is_bodyless_status,
    _unwrap_type,
)

if TYPE_CHECKING:
    from chano.app import Boundary

_ERROR_VIEW_ATTR = "__chano_error_view__"
_ERROR_MEDIA_TYPE_ATTR = "__chano_error_media_type__"


def recover_view(
    media_type: str, view: View[Failure[Any]], *, validation_status: int = 422
) -> Callable[[Request, Failure[Any]], Awaitable[Response]]:
    """Build a boundary recovery hook for one negotiated representation.

    The view receives the failure and shares the handler's request dependencies.
    Its rendered response retains the failure's status, headers and cookies;
    validation failures use ``validation_status``. Other media types fall
    through to the next recovery hook.
    """
    media_type = _normalize_media_type(media_type)
    endpoint = Endpoint(view, set(), leading_params=1)

    async def recover(request: Request, exc: Failure[Any]) -> Response:
        selected = request.representation
        if selected is None or selected.media_type != media_type:
            raise exc
        result = await endpoint.call_with(exc, request=request)
        headers = dict(exc.headers)
        headers.pop("content-type", None)
        headers.pop("content-length", None)
        return render_view_result(
            result,
            status_code=validation_status
            if isinstance(exc, RequestValidationError)
            else exc.status_code,
            headers=headers,
            appended_headers=list(exc._appended_headers),
            media_type=media_type,
            view_name=_fn_name(view),
        )

    setattr(recover, _ERROR_VIEW_ATTR, view)
    setattr(recover, _ERROR_MEDIA_TYPE_ATTR, media_type)
    return recover


class LayoutMatch(enum.Enum):
    """How a layout participates in rendering a response."""

    FULL = "full"
    SLOT = "slot"
    PARTIAL = "partial"


type LayoutOutput = str | SupportsHtml
type LayoutFn = Callable[..., LayoutOutput | Awaitable[LayoutOutput]]
type OnSlotFn = Callable[..., LayoutOutput | Awaitable[LayoutOutput]]
type LayoutMatcher = Callable[[Request], LayoutMatch]


def _default_match(request: Request) -> LayoutMatch:
    return LayoutMatch.FULL


@dataclass(frozen=True)
class Layout:
    """Wrap a rendered representation in an outer document.

    ``fn(content, ...)`` renders the wrapped document. ``on_slot(...)`` is an
    optional second callable run only for the innermost layout whose ``match``
    returns ``LayoutMatch.SLOT``; its output is appended after the content.
    """

    fn: LayoutFn
    media_type: str = field(default="text/html", kw_only=True)
    match: LayoutMatcher = field(default=_default_match, kw_only=True)
    on_slot: OnSlotFn | None = field(default=None, kw_only=True)
    vary: Sequence[str] = field(default=(), kw_only=True)

    def __post_init__(self) -> None:
        object.__setattr__(self, "media_type", _normalize_media_type(self.media_type))
        object.__setattr__(self, "vary", tuple(self.vary))

    @property
    def has_custom_match(self) -> bool:
        """Whether this layout was given a non-default ``match`` function."""
        return self.match is not _default_match


def _fn_name(fn: Any) -> str:
    module = getattr(fn, "__module__", type(fn).__module__)
    qualname = getattr(fn, "__qualname__", getattr(fn, "__name__", repr(fn)))
    return f"{module}.{qualname}"


def _render_markup(result: Any, fn_name: str) -> str:
    if isinstance(result, str):
        return result
    html_fn = getattr(result, "__html__", None)
    if callable(html_fn):
        html_result = html_fn()
        if not isinstance(html_result, str):
            raise TypeError(
                f"layout {fn_name} returned object whose __html__() returned "
                f"{html_result!r}, not str"
            )
        return html_result
    raise TypeError(
        f"layout {fn_name} returned {result!r}, expected str or SupportsHtml"
    )


def _matches_meta(meta: Any, annotation: Any) -> bool:
    """Return whether runtime metadata object ``meta`` matches ``annotation``."""
    annotation = _strip_annotated(annotation)
    if (
        annotation is Any
        or annotation is object
        or annotation is inspect.Parameter.empty
    ):
        return True
    annotation = _unwrap_type(annotation)
    if annotation is Any or annotation is object:
        return True
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        return any(
            _matches_meta(meta, arg)
            for arg in get_args(annotation)
            if _unwrap_type(arg) not in (None, type(None))
        )
    target = origin or annotation
    if isinstance(target, type):
        if getattr(target, "_is_protocol", False):
            if getattr(target, "_is_runtime_protocol", False):
                return isinstance(meta, target)
            return True
        return isinstance(meta, target)
    return True


def _remaining_parameters(
    func: Callable[..., Any],
    *,
    leading_params: int,
) -> list[inspect.Parameter]:
    parameters = list(inspect.signature(func, eval_str=True).parameters.values())
    remaining: list[inspect.Parameter] = []
    skipped = 0
    for parameter in parameters:
        if skipped < leading_params and parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            skipped += 1
            continue
        if parameter.kind in (
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
        ):
            if parameter.kind is inspect.Parameter.VAR_POSITIONAL:
                skipped = leading_params
            continue
        remaining.append(parameter)
    return remaining


@dataclass(frozen=True, slots=True)
class _LayoutParam:
    name: str
    kind: str  # "request" | "depends" | "meta"
    param_kind: inspect._ParameterKind
    annotation: Any = inspect.Parameter.empty
    default: Any = _MISSING
    dependency: Endpoint | None = None


class _CompiledLayoutFn:
    """A layout ``fn`` or ``on_slot`` callable compiled with its parameter plan."""

    __slots__ = ("func", "leading_params", "params")

    def __init__(
        self,
        func: Callable[..., Any],
        path_params: set[str],
        *,
        leading_params: int,
    ) -> None:
        self.func = func
        self.leading_params = leading_params
        compiled: list[_LayoutParam] = []
        for parameter in _remaining_parameters(func, leading_params=leading_params):
            if isinstance(parameter.default, DependsInfo):
                compiled.append(
                    _LayoutParam(
                        name=parameter.name,
                        kind="depends",
                        param_kind=parameter.kind,
                        annotation=parameter.annotation,
                        dependency=Endpoint(parameter.default.dependency, path_params),
                    )
                )
            elif (
                parameter.annotation is not inspect.Parameter.empty
                and _strip_annotated(parameter.annotation) is Request
            ):
                compiled.append(
                    _LayoutParam(
                        name=parameter.name,
                        kind="request",
                        param_kind=parameter.kind,
                        annotation=parameter.annotation,
                    )
                )
            else:
                default = (
                    _MISSING
                    if parameter.default is inspect.Parameter.empty
                    else parameter.default
                )
                compiled.append(
                    _LayoutParam(
                        name=parameter.name,
                        kind="meta",
                        param_kind=parameter.kind,
                        annotation=parameter.annotation,
                        default=default,
                    )
                )
        self.params = tuple(compiled)

    async def call(
        self,
        *leading: Any,
        meta: Any,
        request: Request,
        cache: dict[Any, Any],
        body_decoders: Mapping[str, BodyDecoder],
    ) -> str:
        errors: list[dict[str, Any]] = []
        pos_args: list[Any] = list(leading)
        kwargs: dict[str, Any] = {}
        fn_name = _fn_name(self.func)

        for param in self.params:
            if param.kind == "request":
                value: Any = request
            elif param.kind == "depends":
                assert param.dependency is not None
                value = await _depend(
                    param.dependency, request, cache, errors, body_decoders
                )
                if errors:
                    raise RequestValidationError(errors)
                if isinstance(value, Response):
                    raise _ShortCircuit(value)
            else:
                value = self._resolve_meta(param, meta, fn_name)

            if param.param_kind is inspect.Parameter.POSITIONAL_ONLY:
                pos_args.append(value)
            else:
                kwargs[param.name] = value

        if errors:
            raise RequestValidationError(errors)

        if _is_async(self.func):
            result = self.func(*pos_args, **kwargs)
        else:
            result = await asyncio.to_thread(self.func, *pos_args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return _render_markup(result, fn_name)

    @staticmethod
    def _resolve_meta(param: _LayoutParam, meta: Any, fn_name: str) -> Any:
        if meta is not None and _matches_meta(meta, param.annotation):
            return meta
        if param.default is not _MISSING:
            return param.default
        expected = (
            "metadata"
            if param.annotation is inspect.Parameter.empty
            else _format_type(param.annotation)
        )
        raise TypeError(
            f"layout {fn_name} parameter {param.name!r} requires {expected}, "
            f"got {meta!r}"
        )


@dataclass(frozen=True, slots=True)
class BoundLayout:
    """A ``Layout`` compiled for a route's path parameters."""

    layout: Layout
    fn_endpoint: _CompiledLayoutFn
    on_slot_endpoint: _CompiledLayoutFn | None


def bind_layout(layout: Layout, path_params: set[str]) -> BoundLayout:
    """Compile a ``Layout``'s ``fn`` and optional ``on_slot`` callables."""
    return BoundLayout(
        layout=layout,
        fn_endpoint=_CompiledLayoutFn(layout.fn, path_params, leading_params=1),
        on_slot_endpoint=(
            _CompiledLayoutFn(layout.on_slot, path_params, leading_params=0)
            if layout.on_slot is not None
            else None
        ),
    )


async def apply_layouts(
    content: str,
    *,
    meta: Any,
    media_type: str,
    layouts: Sequence[BoundLayout],
    request: Request,
    cache: dict[Any, Any],
    body_decoders: Mapping[str, BodyDecoder] | None = None,
    force_full: bool = False,
) -> tuple[str, tuple[str, ...]]:
    """Apply matching layouts to ``content`` and return ``(body, vary_headers)``.

    Evaluates ``match(request)`` on every matching layout root to leaf:
    - All ``FULL``: apply every matching layout, innermost first.
    - Any ``SLOT``: apply only layouts strictly inside the innermost ``SLOT``
      layout (innermost first), then append that ``SLOT`` layout's ``on_slot``
      output if present.
    - Otherwise: apply none.

    When ``force_full=True`` (cached routes), ``match`` is not called and every
    matching layout renders as ``LayoutMatch.FULL`` with no layout ``Vary``
    headers.
    """
    matching = [bl for bl in layouts if bl.layout.media_type == media_type]
    if not matching:
        return content, ()

    decoders = _DEFAULT_BODY_DECODERS if body_decoders is None else body_decoders

    vary_headers: tuple[str, ...] = ()
    to_apply: Sequence[BoundLayout]
    slot_layout: BoundLayout | None = None

    if force_full:
        to_apply = matching
    else:
        decisions: list[LayoutMatch] = []
        for bl in matching:
            decision = bl.layout.match(request)
            if not isinstance(decision, LayoutMatch):
                raise TypeError(
                    f"layout match {_fn_name(bl.layout.match)} returned "
                    f"{decision!r}, expected a LayoutMatch"
                )
            decisions.append(decision)

        if any(bl.layout.has_custom_match for bl in matching):
            vary_headers = tuple(h for bl in matching for h in bl.layout.vary if h)

        if all(d is LayoutMatch.FULL for d in decisions):
            to_apply = matching
        elif LayoutMatch.SLOT in decisions:
            slot_index = max(
                i for i, d in enumerate(decisions) if d is LayoutMatch.SLOT
            )
            slot_layout = matching[slot_index]
            to_apply = matching[slot_index + 1 :]
        else:
            to_apply = ()

    body = content
    for bl in reversed(to_apply):
        body = await bl.fn_endpoint.call(
            body,
            meta=meta,
            request=request,
            cache=cache,
            body_decoders=decoders,
        )

    if slot_layout is not None and slot_layout.on_slot_endpoint is not None:
        slot_output = await slot_layout.on_slot_endpoint.call(
            meta=meta,
            request=request,
            cache=cache,
            body_decoders=decoders,
        )
        body = f"{body}{slot_output}"

    return body, vary_headers


async def apply_layouts_to_response(
    response: Response,
    layouts: Sequence[BoundLayout],
    *,
    request: Request,
    cache: dict[Any, Any],
    body_decoders: Mapping[str, BodyDecoder] | None = None,
    force_full: bool = False,
) -> Response:
    """Apply matching layouts to a ``Response`` produced by ``Boundary.recover``."""
    if not layouts:
        return response
    if isinstance(response, StreamingResponse):
        return response
    if _is_bodyless_status(response.status_code):
        return response
    content_type = response.headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if not media_type or media_type == "application/json":
        return response
    if not any(bl.layout.media_type == media_type for bl in layouts):
        return response

    body_text = response._rendered_body
    if body_text is None:
        return response
    meta = response._rendered_meta

    try:
        wrapped_text, vary_headers = await apply_layouts(
            body_text,
            meta=meta,
            media_type=media_type,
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

    if wrapped_text == body_text:
        if vary_headers:
            merge_vary(response, *vary_headers)
        return response

    headers = {
        k: v for k, v in response.headers.items() if k.lower() != "content-length"
    }
    new_response = Response(
        wrapped_text,
        status_code=response.status_code,
        headers=headers,
    )
    new_response._appended_headers = list(response._appended_headers)
    if vary_headers:
        merge_vary(new_response, *vary_headers)
    return new_response


# --- Load-time metadata check ------------------------------------------------


def view_meta_types(view: Callable[..., Any]) -> set[Any] | None:
    """Metadata types ``view`` can return; ``None`` when return is unannotated.

    Returns an empty set when every union member is a raw ``Response`` subclass
    (which opts out of layouts).
    """
    try:
        sig = inspect.signature(view, eval_str=True)
    except (NameError, TypeError, ValueError):
        return None
    ann = sig.return_annotation
    if ann is inspect.Parameter.empty:
        return None

    origin = get_origin(ann)
    if origin is Coroutine and len(get_args(ann)) == 3:
        ann = get_args(ann)[2]
    elif origin is Awaitable and len(get_args(ann)) == 1:
        ann = get_args(ann)[0]

    found: set[Any] = set()
    for member in _union_members(ann):
        member = _strip_annotated(member)
        member_origin = get_origin(member)
        cls = member_origin or member
        if isinstance(cls, type) and issubclass(cls, Response):
            continue
        if member_origin is Rendered:
            args = get_args(member)
            if args:
                arg = _strip_annotated(args[0])
                found.add(type(None) if arg is None else arg)
            else:
                found.add(type(None))
        elif member is Rendered:
            found.add(type(None))
        else:
            found.add(type(None))
    return found


def required_meta(
    fn: Callable[..., Any], *, leading_params: int
) -> list[tuple[str, Any]]:
    """Metadata parameters ``fn`` requires: non-Request, non-Depends without default."""
    try:
        remaining = _remaining_parameters(fn, leading_params=leading_params)
    except (NameError, TypeError, ValueError):
        return []
    required: list[tuple[str, Any]] = []
    for param in remaining:
        if isinstance(param.default, DependsInfo):
            continue
        if (
            param.annotation is not inspect.Parameter.empty
            and _strip_annotated(param.annotation) is Request
        ):
            continue
        if param.default is inspect.Parameter.empty:
            required.append((param.name, param.annotation))
    return required


def _normalize_meta_type(tp: Any) -> Any:
    """Normalize a metadata annotation for order-independent exact equality."""
    tp = _unwrap_type(tp)
    if tp is None:
        return type(None)
    origin = get_origin(tp)
    if origin in (Union, types.UnionType):
        members = frozenset(_normalize_meta_type(arg) for arg in _union_members(tp))
        if len(members) == 1:
            return next(iter(members))
        return (Union, members)
    return tp


def _is_meta_satisfied(provided: set[Any] | None, needed: Any) -> bool:
    if provided is None:
        return False
    if not provided:
        # View returns only raw Response subclasses -> layouts never run.
        return True
    if needed is inspect.Parameter.empty:
        return type(None) not in provided
    norm_provided = {_normalize_meta_type(t) for t in provided}
    return norm_provided == {_normalize_meta_type(needed)}


def _check_view_layouts(
    route_desc: str,
    view: Callable[..., Any],
    layouts: Sequence[Layout],
) -> list[str]:
    problems: list[str] = []
    provided = view_meta_types(view)
    view_name = _fn_name(view)
    for layout in layouts:
        checks: list[tuple[Callable[..., Any], int]] = [(layout.fn, 1)]
        if layout.on_slot is not None:
            checks.append((layout.on_slot, 0))
        for fn, leading in checks:
            for _param_name, needed in required_meta(fn, leading_params=leading):
                if _is_meta_satisfied(provided, needed):
                    continue
                needed_desc = (
                    "metadata"
                    if needed is inspect.Parameter.empty
                    else _format_type(needed)
                )
                layout_name = _fn_name(fn)
                if provided is None:
                    problems.append(
                        f"route {route_desc}: view {view_name!r} has no return "
                        f"annotation, but layout {layout_name!r} requires {needed_desc}"
                    )
                else:
                    names = sorted(_format_type(t) for t in provided)
                    problems.append(
                        f"route {route_desc}: layout {layout_name!r} requires "
                        f"{needed_desc}, but view {view_name!r} can return metadata "
                        f"{names}"
                    )
    return problems


def check_route_layouts(
    fn: Callable[..., Any],
    *,
    boundaries: Sequence[Boundary],
    route_path: str,
    route_file: Path | str,
    method: str,
) -> None:
    """Verify matching representation views supply metadata required by layouts."""
    layouts = tuple(layout for b in boundaries for layout in b.layouts)
    if not layouts:
        return
    problems: list[str] = []
    route_desc = f"{route_path} ({method}, {route_file})"
    for rep in declared_representations(fn):
        if rep.view is None:
            continue
        matching = [layout for layout in layouts if layout.media_type == rep.media_type]
        if matching:
            problems.extend(_check_view_layouts(route_desc, rep.view, matching))
    if problems:
        raise TypeError("\n".join(problems))


def check_boundary_error_views(
    *,
    boundaries: Sequence[Boundary],
    route_path: str,
    route_file: Path | str,
) -> None:
    """Verify error views attached to ``Boundary.recover`` hooks satisfy layouts."""
    layouts = tuple(layout for b in boundaries for layout in b.layouts)
    if not layouts:
        return
    problems: list[str] = []
    route_desc = f"{route_path} ({route_file})"
    for b in boundaries:
        for recover_fn in b.recover:
            error_view = getattr(recover_fn, _ERROR_VIEW_ATTR, None)
            if not callable(error_view):
                continue
            raw_mt = getattr(recover_fn, _ERROR_MEDIA_TYPE_ATTR, "text/html")
            media_type = _normalize_media_type(raw_mt)
            matching = [layout for layout in layouts if layout.media_type == media_type]
            if matching:
                problems.extend(_check_view_layouts(route_desc, error_view, matching))
    if problems:
        raise TypeError("\n".join(problems))
