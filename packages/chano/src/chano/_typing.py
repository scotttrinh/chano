"""Type annotation reflection shared by request handling and OpenAPI."""

from __future__ import annotations

import functools
import inspect
import operator
import types
from collections.abc import Callable
from typing import (
    Annotated,
    Any,
    Literal,
    NewType,
    TypeAliasType,
    TypeVar,
    Union,
    get_args,
    get_origin,
)

_UNION_ORIGINS = (types.UnionType, Union)


def type_key(tp: Any) -> Any:
    try:
        hash(tp)
    except TypeError:
        return id(tp)
    return tp


def type_param_mapping(obj: Any, args: tuple[Any, ...]) -> dict[Any, Any]:
    params = getattr(obj, "__type_params__", ()) or getattr(obj, "__parameters__", ())
    mapping: dict[Any, Any] = {}
    for i, param in enumerate(params):
        if i < len(args):
            mapping[param] = substitute_typevars(args[i], mapping)
        elif hasattr(param, "has_default") and param.has_default():
            mapping[param] = substitute_typevars(param.__default__, mapping)
        else:
            mapping[param] = Any
    return mapping


def substitute_typevars(tp: Any, mapping: dict[Any, Any]) -> Any:
    def substitute(tp: Any, seen: frozenset[TypeAliasType]) -> Any:
        if isinstance(tp, TypeVar):
            return mapping.get(tp, tp)
        if isinstance(tp, TypeAliasType):
            if tp in seen:
                return tp
            return substitute(tp.__value__, seen | {tp})
        origin = get_origin(tp)
        args = get_args(tp)
        if not args:
            return tp
        if origin is Annotated:
            base, *meta = args
            return Annotated[substitute(base, seen), *meta]
        new_args = tuple(substitute(arg, seen) for arg in args)
        if new_args == args:
            return tp
        if origin in _UNION_ORIGINS:
            return functools.reduce(operator.or_, new_args)
        return origin[new_args] if len(new_args) > 1 else origin[new_args[0]]

    return substitute(tp, frozenset()) if mapping else tp


def split_annotated(tp: Any) -> tuple[Any, tuple[Any, ...]]:
    if get_origin(tp) is Annotated:
        base, *meta = get_args(tp)
        return base, tuple(meta)
    return tp, ()


def strip_annotated(tp: Any) -> Any:
    while get_origin(tp) is Annotated:
        tp = get_args(tp)[0]
    return tp


def format_type(tp: Any, _seen: frozenset[Any] = frozenset()) -> str:
    tp = strip_annotated(tp)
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
            "..." if arg is Ellipsis else format_type(arg, next_seen) for arg in args
        )
        return f"{origin.__name__}[{formatted_args}]"
    if origin in (Union, types.UnionType):
        return " | ".join(format_type(arg, next_seen) for arg in get_args(tp))
    if origin is not None:
        args = get_args(tp)
        origin_name = format_type(origin, next_seen)
        if not args:
            return origin_name
        formatted_args = ", ".join(
            "..." if arg is Ellipsis else format_type(arg, next_seen) for arg in args
        )
        return f"{origin_name}[{formatted_args}]"
    if isinstance(tp, type):
        return tp.__qualname__
    return str(tp)


def wrap_annotated(tp: Any, meta: tuple[Any, ...]) -> Any:
    return Annotated[tp, *meta] if meta else tp


def _alias(tp: Any) -> TypeAliasType | None:
    if isinstance(tp, TypeAliasType):
        return tp
    origin = get_origin(tp)
    return origin if isinstance(origin, TypeAliasType) else None


def _expand_alias(alias: TypeAliasType, tp: Any) -> Any:
    return substitute_typevars(alias.__value__, type_param_mapping(alias, get_args(tp)))


def unwrap(tp: Any) -> Any:
    """Peel off annotation metadata, aliases, and NewType wrappers."""
    seen: set[TypeAliasType] = set()
    while True:
        tp, _ = split_annotated(tp)
        if isinstance(tp, NewType):
            tp = tp.__supertype__
        elif (alias := _alias(tp)) is not None and alias not in seen:
            seen.add(alias)
            tp = _expand_alias(alias, tp)
        else:
            return tp


type _AnnotatedGroup = Callable[[tuple[Any, ...], tuple[Any, ...]], tuple[Any, ...]]


def union_members(
    tp: Any, *, group_annotated: _AnnotatedGroup | None = None
) -> tuple[Any, ...]:
    """Flatten aliases and unions without dropping member metadata.

    ``group_annotated`` lets a schema consumer keep metadata that applies to an
    entire union on the combined schema, rather than copying it to each member.
    Recursive alias references are left as leaves.
    """

    def flatten(tp: Any, seen: frozenset[TypeAliasType]) -> tuple[Any, ...]:
        inner, meta = split_annotated(tp)
        if (alias := _alias(inner)) is not None and alias not in seen:
            return flatten(
                wrap_annotated(_expand_alias(alias, inner), meta), seen | {alias}
            )
        if get_origin(inner) in _UNION_ORIGINS:
            members = tuple(
                member for arg in get_args(inner) for member in flatten(arg, seen)
            )
            if not meta:
                return members
            if group_annotated is not None:
                return group_annotated(members, meta)
            return tuple(wrap_annotated(member, meta) for member in members)
        return (tp,)

    return flatten(tp, frozenset())


def recover_name(fn: Callable[..., Any]) -> str:
    module = getattr(fn, "__module__", type(fn).__module__)
    return f"{module}.{getattr(fn, '__qualname__', repr(fn))}"


def recover_param(fn: Callable[..., Any], *, error_index: int = 1) -> Any:
    """Read and validate the error annotation on a recover hook."""
    try:
        params = list(inspect.signature(fn, eval_str=True).parameters.values())
    except (NameError, TypeError, ValueError) as exc:
        raise TypeError(
            f"recover {recover_name(fn)}: cannot resolve its signature: {exc}"
        ) from exc
    if (
        len(params) <= error_index
        or params[error_index].annotation is inspect.Parameter.empty
    ):
        return Exception
    param = params[error_index]
    annotation = param.annotation
    for member in union_members(annotation):
        member = unwrap(member)
        origin = get_origin(member)
        if member is Any or (
            origin not in _UNION_ORIGINS and isinstance(origin or member, type)
        ):
            continue
        raise TypeError(
            f"recover {recover_name(fn)}: parameter {param.name!r} must be "
            "annotated with the error type it handles (an exception class, a "
            f"union of them, or Any), got {annotation!r}"
        )
    return annotation


def _payload_type_matches(actual: Any, expected: tuple[type, ...]) -> bool:
    if object in expected:
        return True
    for member in union_members(actual):
        member = unwrap(member)
        origin = get_origin(member)
        if origin is Literal:
            if not all(isinstance(value, expected) for value in get_args(member)):
                return False
        else:
            cls = origin or (type(None) if member is None else member)
            if (
                member is Any
                or not isinstance(cls, type)
                or not issubclass(cls, expected)
            ):
                return False
    return True


def recover_matches(error_or_type: Any, annotation: Any) -> bool:
    """Match a runtime exception or its OpenAPI type against a recover annotation.

    Given a type, a payload check must hold for all values of its declared type.
    """
    from chano.responses import Outcome, resolve_outcome_content

    is_error = isinstance(error_or_type, Exception)
    if not is_error:
        error_or_type = unwrap(error_or_type)
        actual_cls = get_origin(error_or_type) or error_or_type
        if not isinstance(actual_cls, type):
            return False
    expected_payloads: list[type] = []
    for member in union_members(annotation):
        member = unwrap(member)
        if member is Any or member is object:
            return True
        origin = get_origin(member)
        cls = origin if isinstance(origin, type) else member
        if not isinstance(cls, type):
            continue
        if is_error:
            if not isinstance(error_or_type, cls):
                continue
        elif not issubclass(actual_cls, cls):
            continue
        args = get_args(member)
        if origin is None or not issubclass(cls, Outcome) or len(args) != 1:
            return True
        expected = unwrap(args[0])
        if expected is Any or not isinstance(expected, type):
            return True
        if is_error:
            if isinstance(error_or_type.content, expected):
                return True
        else:
            expected_payloads.append(expected)
    return bool(expected_payloads) and _payload_type_matches(
        resolve_outcome_content(error_or_type), tuple(expected_payloads)
    )
