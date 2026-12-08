"""Generate an OpenAPI 3.1 document, and a Swagger UI page to browse it."""

from __future__ import annotations

import copy
import functools
import html
import inspect
import json
import operator
import re
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    Union,
    get_args,
    get_origin,
)

import msgspec

from chano._paths import _iter_path_params
from chano._pydantic import json_schema as pydantic_json_schema
from chano._pydantic import pydantic_adapter, pydantic_module
from chano._recovery import _StructuredRecover
from chano._typing import (
    recover_matches,
    split_annotated,
    union_members,
    unwrap,
    wrap_annotated,
)
from chano.exceptions import RequestValidationError
from chano.params import (
    BodyDecoder,
    FormBodyDecoder,
    MultipartBodyDecoder,
    RequestInput,
    Upload,
    _contains_upload,
    _is_named_upload,
)
from chano.responses import (
    Failure,
    Outcome,
    Response,
    is_bodyless_status,
    resolve_outcome_content,
)

if TYPE_CHECKING:
    from chano._pipeline import RouteEndpoint
    from chano._recovery import _RecoverRule
    from chano.app import Chano
    from chano.representations import BoundRepresentation

_REF = "#/components/schemas/{name}"
_PYDANTIC_REF = "#/components/schemas/{model}"
_OPENAPI = "__chano_openapi__"


@dataclass(frozen=True, slots=True)
class OpenAPIInfo:
    """OpenAPI operation metadata attached to a route handler via ``@openapi``."""

    include_in_schema: bool | None = None
    summary: str | None = None
    description: str | None = None
    operation_id: str | None = None
    tags: tuple[str, ...] | None = None
    deprecated: bool | None = None
    response_description: str | None = None
    openapi_extra: dict[str, Any] | None = None


def _deep_merge(base: Mapping[str, Any], updates: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {k: copy.deepcopy(v) for k, v in base.items()}
    for key, value in updates.items():
        if isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _check_optional_bool(name: str, value: Any) -> None:
    if value is not None and not isinstance(value, bool):
        raise TypeError(f"openapi() `{name}` must be a bool, got {value!r}")


def _check_optional_str(name: str, value: Any) -> None:
    if value is not None and not isinstance(value, str):
        raise TypeError(f"openapi() `{name}` must be a str, got {value!r}")


def openapi[F: Callable[..., Any]](
    *,
    include_in_schema: bool | None = None,
    summary: str | None = None,
    description: str | None = None,
    operation_id: str | None = None,
    tags: Sequence[str] | None = None,
    deprecated: bool | None = None,
    response_description: str | None = None,
    openapi_extra: Mapping[str, Any] | None = None,
) -> Callable[[F], F]:
    """Attach OpenAPI operation metadata to a route handler.

    ``@openapi`` only affects the generated OpenAPI document and ``/docs``;
    it never changes request dispatch or response behavior. When stacked,
    the outermost decorator wins for each specified field, and
    ``openapi_extra`` mappings are deep-merged with outer keys winning.
    """
    _check_optional_bool("include_in_schema", include_in_schema)
    _check_optional_bool("deprecated", deprecated)
    _check_optional_str("summary", summary)
    _check_optional_str("description", description)
    _check_optional_str("operation_id", operation_id)
    _check_optional_str("response_description", response_description)

    normalized_tags: tuple[str, ...] | None = None
    if tags is not None:
        if (
            not isinstance(tags, Sequence)
            or isinstance(tags, str | bytes)
            or not all(isinstance(tag, str) for tag in tags)
        ):
            raise TypeError(f"openapi() `tags` must be a sequence of str, got {tags!r}")
        normalized_tags = tuple(tags)

    normalized_extra: dict[str, Any] | None = None
    if openapi_extra is not None:
        if not isinstance(openapi_extra, Mapping) or not all(
            isinstance(key, str) for key in openapi_extra
        ):
            raise TypeError(
                "openapi() `openapi_extra` must be a mapping with str keys, "
                f"got {openapi_extra!r}"
            )
        normalized_extra = _deep_merge({}, openapi_extra)

    def decorate(func: F) -> F:
        existing = openapi_info(func)
        if existing is None:
            merged = OpenAPIInfo(
                include_in_schema=include_in_schema,
                summary=summary,
                description=description,
                operation_id=operation_id,
                tags=normalized_tags,
                deprecated=deprecated,
                response_description=response_description,
                openapi_extra=normalized_extra,
            )
        else:
            if existing.openapi_extra is not None and normalized_extra is not None:
                merged_extra: dict[str, Any] | None = _deep_merge(
                    existing.openapi_extra, normalized_extra
                )
            elif normalized_extra is not None:
                merged_extra = normalized_extra
            else:
                merged_extra = existing.openapi_extra
            merged = OpenAPIInfo(
                include_in_schema=(
                    include_in_schema
                    if include_in_schema is not None
                    else existing.include_in_schema
                ),
                summary=summary if summary is not None else existing.summary,
                description=(
                    description if description is not None else existing.description
                ),
                operation_id=(
                    operation_id if operation_id is not None else existing.operation_id
                ),
                tags=normalized_tags if normalized_tags is not None else existing.tags,
                deprecated=(
                    deprecated if deprecated is not None else existing.deprecated
                ),
                response_description=(
                    response_description
                    if response_description is not None
                    else existing.response_description
                ),
                openapi_extra=merged_extra,
            )
        setattr(func, _OPENAPI, merged)
        return func

    return decorate


def openapi_info(func: Callable[..., Any]) -> OpenAPIInfo | None:
    """Return ``@openapi`` metadata attached to ``func``, if any."""
    info = getattr(func, _OPENAPI, None)
    return info if isinstance(info, OpenAPIInfo) else None


def _group_annotated_responses(
    members: tuple[Any, ...], meta: tuple[Any, ...]
) -> tuple[Any, ...]:
    # Union-level metadata applies to the combined plain body schema, not
    # Outcome payloads or raw Response branches.
    plain = []
    responses = []
    for member in members:
        if _is_response_type(member):
            responses.append(member)
        else:
            plain.append(member)
    if plain:
        return (wrap_annotated(functools.reduce(operator.or_, plain), meta), *responses)
    return tuple(responses)


def _outcome_class(annotation: Any) -> type[Outcome[Any]] | None:
    inner, _ = split_annotated(annotation)
    cls = get_origin(inner) or inner
    return cls if isinstance(cls, type) and issubclass(cls, Outcome) else None


def _is_response_type(annotation: Any) -> bool:
    inner, _ = split_annotated(annotation)
    cls = get_origin(inner) or inner
    return isinstance(cls, type) and issubclass(cls, Response)


def _outcome_description(cls: type[Outcome[Any]]) -> str:
    own_doc = cls.__dict__.get("__doc__")
    if isinstance(own_doc, str) and own_doc.strip():
        return inspect.cleandoc(own_doc)
    try:
        return HTTPStatus(cls.status).phrase
    except ValueError:
        return f"HTTP {cls.status}"


def _add_schema(entry: dict[str, Any], media_type: str, schema: dict[str, Any]) -> None:
    content = entry.setdefault("content", {})
    if media_type not in content:
        content[media_type] = {"schema": schema}
        return
    existing = content[media_type]["schema"]
    if existing == schema:
        return
    variants = list(existing["anyOf"]) if list(existing) == ["anyOf"] else [existing]
    if schema not in variants:
        variants.append(schema)
    content[media_type]["schema"] = {"anyOf": variants}


def _is_json_media_type(media_type: str) -> bool:
    normalized = media_type.split(";", 1)[0].strip().lower()
    return normalized == "application/json" or normalized.endswith("+json")


def _add_outcome(
    responses: dict[int, dict[str, Any]],
    annotation: Any,
    components: dict[str, Any],
    representations: Sequence[BoundRepresentation] = (),
) -> None:
    cls = _outcome_class(annotation)
    status = getattr(cls, "status", None) if cls is not None else None
    if cls is None or not isinstance(status, int) or isinstance(status, bool):
        return
    entry = responses.setdefault(status, {"description": _outcome_description(cls)})
    content_type = resolve_outcome_content(annotation)
    if (
        100 <= status < 200
        or status in (204, 304)
        or content_type in (None, type(None))
    ):
        return
    fixed_media_type = cls.media_type
    if representations and not issubclass(cls, Failure):
        fallback = False
        for rep in representations:
            if (
                fixed_media_type not in (None, "application/json")
                and rep.shape_endpoint is None
            ):
                fallback = True
                continue
            _add_schema(
                entry,
                rep.media_type,
                _schema(
                    rep.serialized_type(content_type), components, mode="serialization"
                ),
            )
        if not fallback:
            return
    media_type = fixed_media_type or "application/json"
    schema = (
        _schema(content_type, components, mode="serialization")
        if _is_json_media_type(media_type)
        else {"type": "string"}
    )
    _add_schema(entry, media_type, schema)


def _rewrite_refs(node: Any, renames: dict[str, str]) -> Any:
    if isinstance(node, dict):
        result: dict[str, Any] = {}
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str) and value in renames:
                result[key] = renames[value]
            elif key == "discriminator" and isinstance(value, dict):
                disc = _rewrite_refs(value, renames)
                if isinstance(mapping := disc.get("mapping"), dict):
                    disc["mapping"] = {
                        k: renames.get(v, v) if isinstance(v, str) else v
                        for k, v in mapping.items()
                    }
                result[key] = disc
            else:
                result[key] = _rewrite_refs(value, renames)
        return result
    if isinstance(node, list):
        return [_rewrite_refs(item, renames) for item in node]
    return node


def _merge_components(
    schema: dict[str, Any],
    definitions: dict[str, Any],
    components: dict[str, Any],
) -> dict[str, Any]:
    """Merge ``definitions`` into ``components`` without overwriting distinct
    same-named schemas, rewriting ``$ref`` targets when a suffix is allocated."""
    if not definitions:
        return schema

    name_map = {name: name for name in definitions}
    reserved = set(components) | set(definitions)
    while True:
        renames = {
            f"#/components/schemas/{old}": f"#/components/schemas/{new}"
            for old, new in name_map.items()
            if old != new
        }
        rewritten = {
            name_map[old]: _rewrite_refs(def_schema, renames)
            for old, def_schema in definitions.items()
        }
        changed = False
        for old, current in list(name_map.items()):
            if current in components and components[current] != rewritten[current]:
                n = 2
                while f"{old}_{n}" in reserved:
                    n += 1
                fresh = f"{old}_{n}"
                reserved.add(fresh)
                name_map[old] = fresh
                changed = True
        if not changed:
            components.update(rewritten)
            return _rewrite_refs(schema, renames)


def _schema(
    annotation: Any,
    components: dict[str, Any],
    *,
    mode: Literal["validation", "serialization"] = "validation",
) -> dict[str, Any]:
    if (adapter := pydantic_adapter(annotation)) is not None:
        schema = pydantic_json_schema(adapter, ref_template=_PYDANTIC_REF, mode=mode)
        defs = schema.pop("$defs", None) or {}
        return _merge_components(schema, defs, components)
    try:
        (schema,), definitions = msgspec.json.schema_components(
            [annotation], ref_template=_REF
        )
        return _merge_components(schema, definitions, components)
    except TypeError:
        inner, meta = split_annotated(annotation)
        if get_origin(inner) not in (types.UnionType, Union):
            raise
        variants: list[dict[str, Any]] = []
        for branch in get_args(inner):
            branch_schema = _schema(branch, components, mode=mode)
            if branch_schema not in variants:
                variants.append(branch_schema)
        result: dict[str, Any] = (
            variants[0] if len(variants) == 1 else {"anyOf": variants}
        )
        if meta:
            result = {**result, **msgspec.json.schema(wrap_annotated(Any, meta))}
        return result


def _multipart_schema(annotation: Any, components: dict[str, Any]) -> dict[str, Any]:
    if not _contains_upload(annotation):
        return _schema(annotation, components)

    definitions: dict[str, Any] = {}
    schema = _schema(annotation, definitions)
    upload_definitions: dict[str, Any] = {}
    _schema(Upload, upload_definitions)
    upload_shapes = list(upload_definitions.values())
    if pydantic_adapter(annotation) is not None and (module := pydantic_module()):
        upload_shapes.append(module.TypeAdapter(Upload).json_schema())
    upload_refs = {
        _REF.format(name=name)
        for name, definition in definitions.items()
        if definition in upload_shapes
    }

    def replace(node: Any) -> Any:
        if isinstance(node, dict):
            if node.get("$ref") in upload_refs:
                return {
                    "type": "string",
                    "format": "binary",
                    **{
                        key: replace(value)
                        for key, value in node.items()
                        if key != "$ref"
                    },
                }
            return {key: replace(value) for key, value in node.items()}
        if isinstance(node, list):
            return [replace(item) for item in node]
        return node

    return _merge_components(
        replace(schema),
        {
            name: replace(definition)
            for name, definition in definitions.items()
            if _REF.format(name=name) not in upload_refs
        },
        components,
    )


def _input_schema(
    request_input: RequestInput,
    components: dict[str, Any],
    *,
    multipart: bool = False,
) -> dict[str, Any]:
    """The schema every consumer of ``request_input`` accepts: its one
    distinct schema, or the ``allOf`` of them, since each one validates."""
    schemas: list[dict[str, Any]] = []
    schema_for = _multipart_schema if multipart else _schema
    for annotation in request_input.annotations:
        if (schema := schema_for(annotation, components)) not in schemas:
            schemas.append(schema)
    return schemas[0] if len(schemas) == 1 else {"allOf": schemas}


def _has_fixed_status(cls: type[Outcome[Any]] | None) -> bool:
    status = getattr(cls, "status", None) if cls is not None else None
    return isinstance(status, int) and not isinstance(status, bool)


@dataclass(frozen=True)
class _DocumentedRecover:
    error: Any
    returns: Any
    structured: _StructuredRecover | None


def _recover_rules(recover: Sequence[_RecoverRule]) -> list[_DocumentedRecover]:
    rules: list[_DocumentedRecover] = []
    for fn, param in recover:
        structured = fn if isinstance(fn, _StructuredRecover) else None
        source = structured.fn if structured is not None else fn
        returns = inspect.signature(source, eval_str=True).return_annotation
        rules.append(_DocumentedRecover(param, returns, structured))
    return rules


def _add_structured_error(
    responses: dict[int, dict[str, Any]],
    error: Any,
    cls: type[Outcome[Any]],
    recover: _StructuredRecover,
    returns: Any,
    components: dict[str, Any],
) -> None:
    status = cls.status
    if recover.validation_status is not None and issubclass(
        cls, RequestValidationError
    ):
        status = recover.validation_status
    if recover.markup:
        entry = responses.setdefault(status, {"description": _outcome_description(cls)})
        if not is_bodyless_status(status):
            _add_schema(entry, recover.media_type, {"type": "string"})
        return
    if returns is inspect.Signature.empty:
        returns = Any
    elif returns is None:
        returns = type(None)
    for member in union_members(returns, group_annotated=_group_annotated_responses):
        if _is_response_type(member):
            if _has_fixed_status(_outcome_class(unwrap(member))):
                _add_outcome(responses, member, components)
            else:
                _add_outcome(responses, error, components)
        else:
            entry = responses.setdefault(
                status, {"description": _outcome_description(cls)}
            )
            if not is_bodyless_status(status):
                _add_schema(
                    entry,
                    recover.media_type,
                    _schema(member, components, mode="serialization"),
                )


def _add_route_outcome(
    responses: dict[int, dict[str, Any]],
    annotation: Any,
    rules: Sequence[_DocumentedRecover],
    components: dict[str, Any],
    representations: Sequence[BoundRepresentation],
    *,
    render_success: bool = False,
) -> None:
    cls = _outcome_class(annotation)
    if cls is None or not _has_fixed_status(cls):
        return
    if not issubclass(cls, Failure):
        _add_outcome(
            responses, annotation, components, representations if render_success else ()
        )
        return
    for selected in tuple(rep.media_type for rep in representations) or (
        "application/json",
    ):
        for rule in rules:
            if not recover_matches(annotation, rule.error):
                continue
            if rule.structured is not None:
                if not rule.structured.applies(annotation, selected):
                    continue
                _add_structured_error(
                    responses,
                    annotation,
                    cls,
                    rule.structured,
                    rule.returns,
                    components,
                )
            else:
                replacement = unwrap(rule.returns)
                fixed = [
                    member
                    for member in map(unwrap, union_members(rule.error))
                    if _has_fixed_status(_outcome_class(member))
                ]
                if (
                    _has_fixed_status(_outcome_class(replacement))
                    and fixed
                    and recover_matches(
                        annotation, functools.reduce(operator.or_, fixed)
                    )
                ):
                    _add_outcome(responses, replacement, components)
                else:
                    _add_outcome(responses, annotation, components)
            break
        else:
            _add_outcome(responses, annotation, components)


def _operation_metadata(
    method: str,
    path: str,
    info: OpenAPIInfo | None,
    doc: str,
) -> dict[str, Any]:
    operation: dict[str, Any] = {
        "summary": (
            info.summary
            if info is not None and info.summary is not None
            else doc.split("\n")[0] or f"{method} {path}"
        ),
    }
    if info is not None and info.operation_id is not None:
        operation["operationId"] = info.operation_id
    if info is not None and info.description is not None:
        operation["description"] = info.description
    elif "\n" in doc:
        operation["description"] = doc
    if info is not None and info.tags:
        operation["tags"] = list(info.tags)
    if info is not None and info.deprecated:
        operation["deprecated"] = True
    return operation


def _operation_parameters(
    fields: Sequence[RequestInput],
    components: dict[str, Any],
    path_names: Sequence[str],
) -> list[dict[str, Any]]:
    parameters = []
    missing = dict.fromkeys(path_names)
    for field in fields:
        if field.source == "body":
            continue
        is_path = field.source == "path"
        if is_path:
            if field.alias not in missing:
                continue
            del missing[field.alias]
        parameters.append(
            {
                "name": field.alias,
                "in": field.source,
                "required": is_path or field.required,
                "schema": _input_schema(field, components),
            }
        )
    parameters.extend(
        {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
        for name in missing
    )
    return parameters


def _allows_object(
    schema: dict[str, Any],
    components: dict[str, Any],
    seen: frozenset[str] = frozenset(),
) -> bool:
    """The built-in whole-form decoder passes a mapping to validation."""
    if ref := schema.get("$ref"):
        component = components.get(ref.removeprefix("#/components/schemas/"))
        if (
            component is not None
            and ref not in seen
            and not _allows_object(component, components, seen | {ref})
        ):
            return False
    if types := schema.get("type"):
        return types == "object" or (isinstance(types, list) and "object" in types)
    if "enum" in schema:
        return any(isinstance(value, dict) for value in schema["enum"])
    if "const" in schema:
        return isinstance(schema["const"], dict)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return any(
                _allows_object(option, components, seen) for option in schema[key]
            )
    return all(
        _allows_object(part, components, seen) for part in schema.get("allOf", ())
    )


def _request_body_schema(
    body: Sequence[RequestInput],
    components: dict[str, Any],
    *,
    multipart: bool = False,
) -> dict[str, Any]:
    # Each whole-body field decodes the entire body; embedded ones are keys
    # of one JSON object. A request must satisfy all of them at once.
    parts: list[dict[str, Any]] = []
    embedded: dict[str, RequestInput] = {}
    for field in body:
        if field.embed or (multipart and all(map(_is_named_upload, field.annotations))):
            embedded.setdefault(field.alias, RequestInput([])).fields.extend(
                field.fields
            )
        elif (
            part := _input_schema(field, components, multipart=multipart)
        ) not in parts:
            parts.append(part)
    if embedded:
        parts.append(
            {
                "type": "object",
                "properties": {
                    f.alias: _input_schema(f, components, multipart=multipart)
                    for f in embedded.values()
                },
                "required": [f.alias for f in embedded.values() if f.required],
            }
        )
    return parts[0] if len(parts) == 1 else {"allOf": parts}


def _operation_request_body(
    fields: Sequence[RequestInput],
    components: dict[str, Any],
    decoders: Mapping[str, BodyDecoder],
) -> dict[str, Any] | None:
    body = [field for field in fields if field.source == "body"]
    if not body:
        return None
    body_schema = _request_body_schema(body, components)
    content: dict[str, Any] = {}
    for media_type, decoder in decoders.items():
        if any(
            field.media_types is not None and media_type not in field.media_types
            for request_input in body
            for field in request_input.fields
        ):
            continue
        multipart = isinstance(decoder, MultipartBodyDecoder)
        schema = (
            _request_body_schema(body, components, multipart=True)
            if multipart
            else body_schema
        )
        if (multipart or type(decoder) is FormBodyDecoder) and not _allows_object(
            schema, components
        ):
            continue
        content[media_type] = {"schema": copy.deepcopy(schema)}
    return {"required": any(field.required for field in body), "content": content}


def _add_handler_returns(
    responses: dict[int, dict[str, Any]],
    returns: Any,
    default_200_desc: str,
    rules: Sequence[_DocumentedRecover],
    components: dict[str, Any],
    representations: Sequence[BoundRepresentation] = (),
) -> None:
    if returns in (inspect.Signature.empty, None):
        responses[200] = {"description": default_200_desc}
        return
    plain: list[Any] = []
    has_other_response = False
    for member in union_members(returns, group_annotated=_group_annotated_responses):
        if _outcome_class(member) is not None:
            _add_route_outcome(
                responses,
                member,
                rules,
                components,
                representations,
                render_success=True,
            )
        elif _is_response_type(member):
            has_other_response = True
        else:
            plain.append(member)
    if plain:
        entry = responses.setdefault(200, {"description": default_200_desc})
        if not (len(plain) == 1 and plain[0] is type(None)):
            if representations:
                for rep in representations:
                    for member in plain:
                        _add_schema(
                            entry,
                            rep.media_type,
                            _schema(
                                rep.serialized_type(member),
                                components,
                                mode="serialization",
                            ),
                        )
            else:
                for member in plain:
                    _add_schema(
                        entry,
                        "application/json",
                        _schema(member, components, mode="serialization"),
                    )
    elif has_other_response and 200 not in responses:
        responses[200] = {"description": default_200_desc}


def _operation_responses(
    endpoint: RouteEndpoint,
    fields: Sequence[RequestInput],
    info: OpenAPIInfo | None,
    components: dict[str, Any],
    recover: Sequence[_RecoverRule],
) -> dict[str, Any]:
    rules = _recover_rules(recover)
    responses: dict[int, dict[str, Any]] = {}
    default_200_desc = (
        info.response_description
        if info is not None and info.response_description is not None
        else "Successful Response"
    )
    returns = endpoint.plan.return_annotation
    _add_handler_returns(
        responses,
        returns,
        default_200_desc,
        rules,
        components,
        representations=endpoint.representations,
    )
    if not responses:
        responses[200] = {"description": default_200_desc}

    for dep in endpoint.plan.response_plans():
        if dep is endpoint.plan:
            continue
        dep_returns = dep.return_annotation
        if dep_returns in (inspect.Signature.empty, None):
            continue
        for member in union_members(dep_returns):
            _add_route_outcome(
                responses, member, rules, components, endpoint.representations
            )

    if info is not None and info.response_description is not None and 200 in responses:
        responses[200]["description"] = info.response_description
    if fields:
        _add_route_outcome(
            responses,
            RequestValidationError,
            rules,
            components,
            endpoint.representations,
        )
    return {str(k): v for k, v in sorted(responses.items())}


def _operation(
    method: str,
    path: str,
    endpoint: RouteEndpoint,
    components: dict[str, Any],
    security_schemes: dict[str, Any],
    recover: Sequence[_RecoverRule],
    path_names: Sequence[str],
) -> dict[str, Any]:
    info = openapi_info(endpoint.plan.func)
    doc = inspect.getdoc(endpoint.plan.func) or ""
    operation = _operation_metadata(method, path, info, doc)

    fields = endpoint.plan.request_inputs()
    for rep in endpoint.representations:
        renderer = rep.renderer
        if renderer is None:
            continue
        include_paths = rep.shape_endpoint is not None and bool(path_names)
        include_body = renderer.needs_multipart
        if include_paths or include_body:
            fields.extend(
                field
                for field in renderer.request_inputs()
                if (include_paths and field.source == "path")
                or (include_body and field.source == "body")
            )
    if parameters := _operation_parameters(fields, components, path_names):
        operation["parameters"] = parameters
    if (
        request_body := _operation_request_body(fields, components, endpoint.decoders)
    ) is not None:
        operation["requestBody"] = request_body

    operation["responses"] = _operation_responses(
        endpoint, fields, info, components, recover
    )

    # All dependencies run, so every scheme is required together: one
    # requirement object naming each of them.
    schemes = {scheme.name: scheme for scheme in endpoint.plan.security_schemes()}
    if schemes:
        operation["security"] = [{name: [] for name in schemes}]
        for name, scheme in schemes.items():
            security_schemes[name] = scheme.openapi()
    if info is not None and info.openapi_extra is not None:
        operation = _deep_merge(operation, info.openapi_extra)
    return operation


def _path_template(path: str) -> tuple[str, tuple[str, ...]]:
    names, tokens = [], []
    end = 0
    for match, name, _ in _iter_path_params(path):
        names.append(name)
        tokens.extend((path[end : match.start()], "{" + name + "}"))
        end = match.end()
    tokens.append(path[end:])
    return "".join(tokens), tuple(names)


def _assign_operation_ids(operations: list[tuple[str, str, dict[str, Any]]]) -> None:
    used: set[str] = set()
    defaults = []
    for path, method, operation in sorted(operations, key=lambda entry: entry[:2]):
        if "operationId" in operation:
            explicit = operation["operationId"]
            if explicit in used:
                raise ValueError(
                    f"duplicate OpenAPI operationId {explicit!r} at {method} {path}"
                )
            used.add(explicit)
        else:
            base = re.sub(r"\W+", "_", f"{method}_{path}".lower()).strip("_")
            defaults.append((base, operation))
    reserved = used | {base for base, _ in defaults}
    for base, operation in defaults:
        candidate = base
        if candidate in used:
            n = 2
            while f"{base}_{n}" in reserved:
                n += 1
            candidate = f"{base}_{n}"
            reserved.add(candidate)
        operation["operationId"] = candidate
        used.add(candidate)


def openapi_schema(app: Chano) -> dict[str, Any]:
    components: dict[str, Any] = {}
    security_schemes: dict[str, Any] = {}
    paths: dict[str, Any] = {}
    operations = []
    for path, _, endpoints in app.routes:
        template, names = _path_template(path)
        for method, endpoint in endpoints.items():
            if (path, method) in app.hidden_operations:
                continue
            path_item = paths.setdefault(template, {})
            if method.lower() in path_item:
                raise ValueError(
                    f"multiple routes document {method} {template} in OpenAPI"
                )
            operation = _operation(
                method,
                path,
                endpoint,
                components,
                security_schemes,
                app._route_errors[path].recover,
                names,
            )
            path_item[method.lower()] = operation
            operations.append((path, method, operation))
    _assign_operation_ids(operations)
    schema: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {"title": app.title, "version": app.version},
        "paths": paths,
    }
    if components:
        schema["components"] = {"schemas": components}
    if security_schemes:
        schema.setdefault("components", {})["securitySchemes"] = security_schemes
    return schema


def swagger_html(title: str, openapi_url: str = "/openapi.json") -> str:
    cdn = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5"
    # A JS string literal that cannot close the inline <script> early.
    url = json.dumps(openapi_url).replace("<", "\\u003c")
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<link rel="stylesheet" href="{cdn}/swagger-ui.css">
</head>
<body>
<div id="swagger-ui"></div>
<script src="{cdn}/swagger-ui-bundle.js"></script>
<script>
SwaggerUIBundle({{ url: {url}, dom_id: "#swagger-ui" }});
</script>
</body>
</html>
"""
