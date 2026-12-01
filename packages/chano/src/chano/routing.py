"""File-system routing: ``app/**/route.py`` files become routes.

Directory conventions (every directory under ``app/`` is a valid Python
identifier):

- ``app/route.py``                      -> ``/``
- ``app/api/hello/route.py``            -> ``/api/hello``
- ``app/api/items/item_id_/route.py``   -> ``/api/items/{item_id}``
- ``app/files/path__/route.py``         -> ``/files/{path:path}``
- ``app/_group/about/route.py``         -> ``/about``
- ``Boundary(segment="status.json")``   -> ``/status.json`` (in ``boundary.py``)

With ``base_path = "/v1"`` in ``[tool.chano]``, every URL and function path
gains the prefix: ``app/route.py`` -> ``/v1`` (function ``v1``).

A route module exports functions named after HTTP methods (``GET``, ``POST``,
...). Its signature declares its inputs: path and query parameters, a
model for the JSON body, and ``Depends`` (see ``chano.params``).

Locally, every route is served by one app (``create_app``). When
deployed, each route or bundle function runs ``create_resolved_app`` with its
build-resolved routes.
"""

from __future__ import annotations

import ast
import contextlib
import re
import unicodedata
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, TypedDict

from chano._primitives import (
    SegmentSpec,
    check_module_dir_collisions,
    classify_directory_name,
    ensure_project_root_on_path,
    is_ignored_app_path,
    load_module,
    read_boundary_segment,
    resolve_app_relpath,
    resolve_directory_segment,
    validate_app_dir_name,
    validate_boundary_files,
    validate_root_boundary_segment,
)
from chano.app import AfterBackend, Boundary, Chano
from chano.config import normalize_base_path, project_base_path, project_config
from chano.layouts import check_boundary_error_views, check_route_layouts
from chano.params import BodyDecoder
from chano.queues import (
    QueueNotFoundError,
    dispatch_loaded_queues,
    invoke_resolved_queues,
    load_all_queues,
    resolve_queues,
)
from chano.representations import check_route_representations
from chano.requests import Request
from chano.responses import (
    ASSET_MANIFEST_FILE,
    Response,
    _asset_manifest_scope,
    _load_manifest_file,
)
from chano.schedules import (
    ScheduleNotFoundError,
    invoke_loaded_schedule,
    load_all_schedules,
    resolve_schedule,
    run_loaded_schedule,
)
from chano.security import CrossOrigin
from chano.status import NotFound
from chano.workflows import mount_workflows

HTTP_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
ROUTE_FILE = "route.py"
BOUNDARY_FILE = "boundary.py"


@dataclass(frozen=True)
class Route:
    url_path: str
    """URL path template, e.g. ``/api/items/{item_id}``."""
    file: Path
    function: str
    """Function path in the build output, e.g. ``api/items/[item_id]``."""
    pattern: str | None
    """Regex matching this route's URLs, or None if the path is static."""
    rank: tuple[int, ...]
    segments: tuple[Path, ...]
    """Directories from ``app/`` down to the route's own, root to leaf.
    Route groups and dynamic directories count."""

    def load(self) -> ModuleType:
        """Import the route module via ``load_module``."""
        return load_module(self.file, app_dir=self.segments[0])

    def segment_files(self, *filenames: str) -> list[Path]:
        """Existing ``filenames`` in this route's segments, root to leaf and in
        the given order within each segment. Sibling directories are never
        touched."""
        return [
            segment / filename
            for segment in self.segments
            for filename in filenames
            if (segment / filename).is_file()
        ]

    def load_segments(self, filename: str) -> list[ModuleType]:
        """Load ``filename`` from each of this route's segments that has one,
        root to leaf, via ``load_module``."""
        app_dir = self.segments[0]
        return [
            load_module(path, app_dir=app_dir) for path in self.segment_files(filename)
        ]


_NON_PATH_MARKERS = frozenset({"Body", "Cookie", "Depends", "Header", "Query"})


def _call_name(node: ast.expr | None) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_non_path_annotation(ann: ast.expr | None) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.Name) and ann.id == "Request":
        return True
    if isinstance(ann, ast.Attribute) and ann.attr == "Request":
        return True
    if (
        isinstance(ann, ast.Subscript)
        and (
            (isinstance(ann.value, ast.Name) and ann.value.id == "Annotated")
            or (isinstance(ann.value, ast.Attribute) and ann.value.attr == "Annotated")
        )
        and isinstance(ann.slice, ast.Tuple)
    ):
        return any(_call_name(elt) in _NON_PATH_MARKERS for elt in ann.slice.elts[1:])
    return False


def _handler_param_names(route_file: Path) -> set[str]:
    """Statically collect candidate path-parameter names of top-level HTTP
    handler functions (including ``METHOD = func`` aliases) in ``route_file``
    without importing the module."""
    try:
        tree = ast.parse(route_file.read_bytes(), filename=str(route_file))
    except (OSError, SyntaxError):
        return set()
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    aliases: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs[node.name] = node
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    aliases[target.id] = node.value.id
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and isinstance(node.value, ast.Name)
        ):
            aliases[node.target.id] = node.value.id

    handlers: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for method in HTTP_METHODS:
        name: str | None = method
        seen: set[str] = set()
        while name is not None and name not in funcs and name not in seen:
            seen.add(name)
            name = aliases.get(name)
        if name is not None and name in funcs:
            handlers.append(funcs[name])

    names: set[str] = set()
    for node in handlers:
        positional = (*node.args.posonlyargs, *node.args.args)
        pos_defaults: list[ast.expr | None] = [None] * (
            len(positional) - len(node.args.defaults)
        ) + list(node.args.defaults)
        for arg, default in zip(positional, pos_defaults, strict=True):
            if _call_name(default) == "Depends" or _is_non_path_annotation(
                arg.annotation
            ):
                continue
            names.add(arg.arg)
        for arg, default in zip(
            node.args.kwonlyargs, node.args.kw_defaults, strict=True
        ):
            if _call_name(default) == "Depends" or _is_non_path_annotation(
                arg.annotation
            ):
                continue
            names.add(arg.arg)
    return names


def _route(
    app_dir: Path,
    route_file: Path,
    base_path: str = "",
    *,
    boundary_cache: dict[Path, str | None] | None = None,
) -> tuple[Route, tuple[SegmentSpec, ...], list[tuple[Path, str]]]:
    """``base_path`` must already be normalized."""
    url: list[str] = []
    function: list[str] = []
    regex: list[str] = []
    rank: list[int] = []
    parts = route_file.parent.relative_to(app_dir).parts
    segments = [app_dir]
    for part in parts:
        segments.append(segments[-1] / part)
        classify_directory_name(part, context=segments[-1])

    validate_root_boundary_segment(
        app_dir,
        boundary_segment=read_boundary_segment(app_dir, app_dir, boundary_cache),
    )

    resolved_specs: list[SegmentSpec] = []
    unmarked_literals: list[tuple[Path, str]] = []
    for segment_dir in segments[1:]:
        boundary_seg = read_boundary_segment(app_dir, segment_dir, boundary_cache)
        spec = resolve_directory_segment(
            app_dir, segment_dir, boundary_segment=boundary_seg
        )
        resolved_specs.append(spec)
        if spec.kind == "group":
            continue
        assert (
            spec.url_segment is not None
            and spec.function_segment is not None
            and spec.regex is not None
            and spec.rank is not None
        )
        url.append(spec.url_segment)
        function.append(spec.function_segment)
        regex.append(spec.regex)
        rank.append(spec.rank)
        if spec.kind == "literal" and boundary_seg is None:
            unmarked_literals.append((segment_dir, segment_dir.name))

    url_path = "/".join([base_path, *url]) if url else base_path
    function = [*base_path.split("/")[1:], *function]
    route = Route(
        url_path=url_path or "/",
        file=route_file,
        function="/".join(function) or "index",
        pattern=f"^{re.escape(base_path)}/{'/'.join(regex)}$" if any(rank) else None,
        rank=tuple(rank),
        segments=tuple(segments),
    )
    return route, tuple(resolved_specs), unmarked_literals


def discover_routes(app_dir: str | Path, base_path: str = "") -> list[Route]:
    """Find all routes, most specific first, with URLs and function paths
    under ``base_path``.

    Static segments sort ahead of dynamic ones, and catch-alls go last, so
    ``/items/new`` wins over ``/items/{item_id}``.
    """
    base_path = normalize_base_path(base_path)
    app_dir = Path(app_dir).resolve()
    if not app_dir.is_dir():
        raise FileNotFoundError(f"app directory not found: {app_dir}")
    validate_app_dir_name(app_dir)

    # Let route modules import sibling packages from the project root.
    ensure_project_root_on_path(app_dir)

    boundary_cache: dict[Path, str | None] = {}
    validate_boundary_files(app_dir, boundary_cache)
    routes: list[Route] = []
    seen_urls: dict[tuple[tuple[str, str], ...], Route] = {}
    for file in sorted(app_dir.rglob(ROUTE_FILE)):
        parts = file.parent.relative_to(app_dir).parts
        if is_ignored_app_path(parts):
            continue
        check_module_dir_collisions(app_dir, file)
        route, specs, unmarked_literals = _route(
            app_dir, file, base_path, boundary_cache=boundary_cache
        )
        canonical = tuple(
            (spec.kind, spec.url_segment or "" if spec.kind == "literal" else "")
            for spec in specs
            if spec.kind != "group"
        )
        if canonical in seen_urls:
            other = seen_urls[canonical]
            raise ValueError(
                f"duplicate route URL: {other.url_path!r} ({other.file}) and "
                f"{route.url_path!r} ({route.file})"
            )
        seen_urls[canonical] = route

        if unmarked_literals:
            url_params = {
                unicodedata.normalize("NFKC", spec.param_name)
                for spec in specs
                if spec.param_name is not None
            }
            handler_params = _handler_param_names(file)
            for literal_dir, dir_name in unmarked_literals:
                norm_dir = unicodedata.normalize("NFKC", dir_name)
                if norm_dir in handler_params and norm_dir not in url_params:
                    warnings.warn(
                        f"literal directory {dir_name!r} ({literal_dir}) matches "
                        f"handler parameter {dir_name!r} in {file} with no "
                        f"{{{dir_name}}} in URL {route.url_path!r}; "
                        f"did you mean {dir_name + '_'!r}?",
                        UserWarning,
                        stacklevel=2,
                    )
        routes.append(route)
    return sorted(routes, key=lambda route: (route.rank, route.url_path, route.file))


class ResolvedRoute(TypedDict):
    """Build-resolved route entry passed to ``create_resolved_app``."""

    url_path: str
    function: str
    file: str
    boundaries: Sequence[str]


def _pattern_and_rank(
    url_path: str, base_path: str = ""
) -> tuple[str | None, tuple[int, ...]]:
    """Recompute ``Route.pattern`` and ``Route.rank`` from a resolved
    ``url_path`` and normalized ``base_path``."""
    if not url_path.startswith("/"):
        raise ValueError(f"resolved route url_path must start with '/': {url_path!r}")
    if base_path:
        if url_path == base_path:
            rel_path = ""
        elif url_path.startswith(f"{base_path}/"):
            rel_path = url_path[len(base_path) + 1 :]
        else:
            raise ValueError(
                f"resolved route url_path {url_path!r} does not match "
                f"base_path {base_path!r}"
            )
    else:
        rel_path = url_path.lstrip("/")
    parts = rel_path.split("/") if rel_path else []
    regex: list[str] = []
    rank: list[int] = []
    for part in parts:
        if part.startswith("{") and part.endswith(":path}"):
            regex.append("(.+)")
            rank.append(2)
        elif part.startswith("{") and part.endswith("}"):
            regex.append("([^/]+)")
            rank.append(1)
        else:
            regex.append(re.escape(part))
            rank.append(0)
    pattern = f"^{re.escape(base_path)}/{'/'.join(regex)}$" if any(rank) else None
    return pattern, tuple(rank)


def route_to_resolved(route: Route) -> ResolvedRoute:
    """Serialize a discovered ``Route`` into a build-resolved entry with
    app-relative POSIX paths."""
    app_dir = route.segments[0]
    return {
        "url_path": route.url_path,
        "function": route.function,
        "file": route.file.relative_to(app_dir).as_posix(),
        "boundaries": [
            path.relative_to(app_dir).as_posix()
            for path in route.segment_files(BOUNDARY_FILE)
        ],
    }


def _rebuild_resolved_route(
    app_dir: Path, entry: ResolvedRoute, base_path: str
) -> tuple[Route, tuple[Path, ...]]:
    route_file, pure_file = resolve_app_relpath(app_dir, entry["file"])
    segments = [app_dir]
    for part in pure_file.parent.parts:
        segments.append(segments[-1] / part)
    pattern, rank = _pattern_and_rank(entry["url_path"], base_path)
    boundary_files = tuple(
        resolve_app_relpath(app_dir, boundary)[0] for boundary in entry["boundaries"]
    )
    route = Route(
        url_path=entry["url_path"],
        file=route_file,
        function=entry["function"],
        pattern=pattern,
        rank=rank,
        segments=tuple(segments),
    )
    return route, boundary_files


def load_segment_boundaries(modules: Sequence[ModuleType]) -> tuple[Boundary, ...]:
    """Validate and return ``boundary`` from each ``boundary.py`` module."""
    boundaries: list[Boundary] = []
    for module in modules:
        boundary = getattr(module, "boundary", None)
        if not isinstance(boundary, Boundary):
            raise TypeError(
                f"invalid `boundary` in {module.__file__}: expected a Boundary, "
                f"got {boundary!r}"
            )
        boundaries.append(boundary)
    return tuple(boundaries)


def _is_cached_module(module: ModuleType) -> bool:
    """Return True when a route module configures static prerendering or ISR."""
    return bool(getattr(module, "prerender", False)) or (
        getattr(module, "revalidate", None) is not None
    )


def _add_route(
    app: Chano,
    route: Route,
    *,
    production: bool = False,
    boundary_files: Sequence[Path] | None = None,
) -> None:
    if boundary_files is None:
        boundary_modules = route.load_segments(BOUNDARY_FILE)
    else:
        app_dir = route.segments[0]
        boundary_modules = [
            load_module(path, app_dir=app_dir) for path in boundary_files
        ]
    boundaries = load_segment_boundaries(boundary_modules)
    check_boundary_error_views(
        boundaries=boundaries,
        route_path=route.url_path,
        route_file=route.file,
    )
    module = route.load()
    cached_route = _is_cached_module(module)
    for method in HTTP_METHODS:
        handler = getattr(module, method, None)
        if callable(handler):
            check_route_representations(handler, route_file=route.file, method=method)
            check_route_layouts(
                handler,
                boundaries=boundaries,
                route_path=route.url_path,
                route_file=route.file,
                method=method,
            )
            is_cached = cached_route and method in ("GET", "HEAD")
            app.add_route(
                route.url_path,
                handler,
                methods=[method],
                boundaries=boundaries,
                cached=is_cached,
                skip_accept=production and is_cached,
            )


def _normalize_dev_trigger_result(result: Any) -> Any:
    if isinstance(result, Response):
        return result
    if result is None:
        return Response(status_code=200)
    return result


def _wire_dev_queues(app: Chano, app_dir: str | Path) -> None:
    queues = tuple(load_all_queues(app_dir))
    app.queues = queues

    async def _dispatch_queue(
        topic: str,
        payload: Any,
        *,
        consumer: str | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return await dispatch_loaded_queues(
            queues, topic, payload, consumer=consumer, headers=headers
        )

    app._queue_dispatcher = _dispatch_queue

    if not queues:
        return

    async def _dev_queue_trigger(
        topic: str, request: Request, consumer: str | None = None
    ) -> Any:
        try:
            matches = resolve_queues(queues, topic, consumer=consumer)
        except QueueNotFoundError as exc:
            raise NotFound(str(exc)) from None
        body = await request.body()
        result = await invoke_resolved_queues(
            matches,
            body,
            topic=topic,
            headers=request.headers,
        )
        return _normalize_dev_trigger_result(result)

    app.add_route(
        f"{app.base_path}/_chano/queues/{{topic}}",
        _dev_queue_trigger,
        methods=["POST"],
        include_in_schema=False,
    )


def _wire_dev_schedules(app: Chano, app_dir: str | Path) -> None:
    schedules = tuple(load_all_schedules(app_dir))
    app.schedules = schedules

    async def _run_schedule(
        target: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return await run_loaded_schedule(
            schedules,
            target,
            headers=headers,
        )

    app._schedule_runner = _run_schedule

    if not schedules:
        return

    async def _dev_schedule_trigger(target: str, request: Request) -> Any:
        try:
            resolved = resolve_schedule(schedules, target)
        except ScheduleNotFoundError as exc:
            raise NotFound(str(exc)) from None
        result = await invoke_loaded_schedule(resolved, headers=request.headers)
        return _normalize_dev_trigger_result(result)

    app.add_route(
        f"{app.base_path}/_chano/schedules/{{target:path}}",
        _dev_schedule_trigger,
        methods=["POST"],
        include_in_schema=False,
    )


def create_app(
    app_dir: str | Path = "app",
    *,
    public_dir: str | Path | None = None,
    title: str = "Chano",
    base_path: str | None = None,
    body_decoders: Sequence[BodyDecoder] = (),
    cross_origin: CrossOrigin | None = None,
) -> Chano:
    """Build one app serving every route. Used for local development and for
    generating the OpenAPI schema at build time.

    ``public_dir`` is only for local development: in a deployment, static
    files are served by the platform. ``base_path=None`` reads it from
    ``[tool.chano]`` in the ``pyproject.toml`` beside ``app_dir``.

    Queue consumers (``queue.py``), private schedules (``schedule.py``) and
    configured ``[[tool.vercel.workflows]]`` endpoints are wired for local
    invocation without exposing them in OpenAPI.
    """
    config = project_config(app_dir)
    if base_path is None:
        base_path = config.base_path
    app = Chano(
        title=title,
        public_dir=public_dir,
        base_path=base_path,
        body_decoders=body_decoders,
        cross_origin=cross_origin,
    )
    for route in discover_routes(app_dir, app.base_path):
        _add_route(app, route)

    _wire_dev_queues(app, app_dir)
    _wire_dev_schedules(app, app_dir)

    app.workflows = config.workflows
    if config.workflows:
        mount_workflows(
            app,
            config.workflows,
            project_root=Path(app_dir).resolve().parent,
        )

    return app


def create_resolved_app(
    app_dir: str | Path,
    routes: Sequence[ResolvedRoute],
    *,
    base_path: str | None = None,
    after_backend: AfterBackend = "local",
    body_decoders: Sequence[BodyDecoder] = (),
    cross_origin: CrossOrigin | None = None,
) -> Chano:
    """Build the ASGI app for a deployed route or bundle function from
    build-resolved route entries without walking ``app_dir``.

    Each entry provides ``url_path``, ``function``, ``file``, and
    ``boundaries`` (all POSIX paths relative to ``app_dir``). ``pattern`` and
    ``rank`` are recomputed from ``url_path`` and only the listed files are
    imported.
    """
    if isinstance(routes, (str, bytes, bytearray)):
        raise TypeError(
            "create_resolved_app expects a sequence of resolved route entries"
        )
    entries = tuple(routes)
    if not entries:
        raise ValueError("create_resolved_app requires at least one route")

    resolved_app = Path(app_dir).resolve()
    if not resolved_app.is_dir():
        raise FileNotFoundError(f"app directory not found: {resolved_app}")
    ensure_project_root_on_path(resolved_app)

    if base_path is None:
        base_path = project_base_path(app_dir)
    app = Chano(
        docs=False,
        base_path=base_path,
        after_backend=after_backend,
        body_decoders=body_decoders,
        cross_origin=cross_origin,
    )
    manifest_path = Path(app_dir).parent / ASSET_MANIFEST_FILE
    if manifest_path.is_file():
        app._asset_manifest = _load_manifest_file(manifest_path)
    manifest_ctx = (
        _asset_manifest_scope(app._asset_manifest)
        if app._asset_manifest is not None
        else contextlib.nullcontext()
    )
    with manifest_ctx:
        for entry in entries:
            route, boundary_files = _rebuild_resolved_route(
                resolved_app, entry, app.base_path
            )
            _add_route(app, route, production=True, boundary_files=boundary_files)
    return app


def create_bundle_app(
    app_dir: str | Path,
    functions: Sequence[str],
    *,
    base_path: str | None = None,
    after_backend: AfterBackend = "local",
    body_decoders: Sequence[BodyDecoder] = (),
    cross_origin: CrossOrigin | None = None,
) -> Chano:
    """Build the multi-route app that runs inside one deployed bundle function.

    Member routes are registered in specificity order (matching ``discover_routes``),
    and paths outside ``functions`` return ``404``. The docs endpoints are off:
    the build emits them as static files instead. ``base_path=None`` reads it
    from ``[tool.chano]`` as in ``create_app``.
    """
    if isinstance(functions, (str, bytes, bytearray)):
        raise TypeError(
            "create_bundle_app expects a sequence of function names, not a string"
        )
    wanted = tuple(dict.fromkeys(functions))
    if not wanted:
        raise ValueError("create_bundle_app requires at least one route function")

    if base_path is None:
        base_path = project_base_path(app_dir)
    normalized_base = normalize_base_path(base_path)

    wanted_set = set(wanted)
    matched: list[ResolvedRoute] = []
    found: set[str] = set()
    for route in discover_routes(app_dir, normalized_base):
        if route.function in wanted_set:
            matched.append(route_to_resolved(route))
            found.add(route.function)
    missing = [name for name in wanted if name not in found]
    if missing:
        if len(missing) == 1:
            raise LookupError(f"no route for function {missing[0]!r} in {app_dir}")
        joined = ", ".join(repr(name) for name in missing)
        raise LookupError(f"no routes for functions {joined} in {app_dir}")
    return create_resolved_app(
        app_dir,
        matched,
        base_path=normalized_base,
        after_backend=after_backend,
        body_decoders=body_decoders,
        cross_origin=cross_origin,
    )


def create_route_app(
    app_dir: str | Path,
    function: str,
    *,
    base_path: str | None = None,
    after_backend: AfterBackend = "local",
    body_decoders: Sequence[BodyDecoder] = (),
    cross_origin: CrossOrigin | None = None,
) -> Chano:
    """Build the single-route app that runs inside one deployed function.

    The docs endpoints are off: the build emits them as static files instead.
    ``base_path=None`` reads it from ``[tool.chano]`` as in ``create_app``.
    """
    return create_bundle_app(
        app_dir,
        (function,),
        base_path=base_path,
        after_backend=after_backend,
        body_decoders=body_decoders,
        cross_origin=cross_origin,
    )
