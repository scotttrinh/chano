"""Emit a Vercel Build Output API (v3) directory for a Chano project.

    .vercel/output/
    ├── config.json              rewrites for dynamic routes and /docs
    ├── static/                  public/, plus openapi.json and docs.html
    └── functions/
        ├── index.func/                   one function per route.py
        ├── api/hello.func/
        └── api/items/[item_id].func/
            ├── .vc-config.json
            ├── vc__handler__python.py    trampoline into vercel-runtime
            ├── _chano_entrypoint.py      exposes this route's ASGI ``app``
            ├── app/ ...                  project source
            └── _vendor/                  dependencies for the target platform

With ``base_path = "/api"`` in ``[tool.chano]``, function paths, ``static/``
files and rewrites are all prefixed: ``functions/api.func``,
``static/api/docs.html``, ``^/api/docs$``.

Every function carries the project source and its own tree-shaken subset of
dependencies (hard-linked on disk from a shared store), differing in its
entrypoint, ``.vc-config.json`` and ``_vendor/``. The function layout mirrors
what Vercel's own Python builder produces.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from chano._discovery import AppDiscoveryCache
from chano._durations import _whole_units
from chano._errors import (
    BuildFailedError,
    ProjectError,
    ProjectNotFoundError,
)
from chano._importcheck import ImportCheckError, _check_function_imports
from chano._loader import load_module
from chano._recovery import _NOT_FOUND_JSON_FIRST
from chano._report import (
    FunctionExplanation,
    FunctionReport,
    _dir_size,
    _report_functions,
)
from chano._store import StoreIndex, index_store, normalize_dist_name
from chano._trace import (
    FunctionSpec,
    explain_function,
    resolve_distributions,
    traced_project_files,
)
from chano._vendor import (
    _VENDOR_SETUP_SOURCE,
    DEFAULT_PLATFORM,
    DEFAULT_PYTHON,
    ENTRYPOINT,
    ENTRYPOINT_MODULE,
    VENDOR_DIR,
    _find_workspace_root,
    _install_dependencies,
    _project_name,
)
from chano.app import ASGIApp, Bundle, Chano
from chano.config import (
    PYPROJECT,
    ChanoConfig,
    WorkflowConfig,
    load_config,
)
from chano.module_config import Prerender, Revalidate, RouteConfig, _FunctionSettings
from chano.openapi import swagger_html
from chano.queues import LoadedQueue, load_all_queues
from chano.representations import DeclaredRepresentation, declared_representations
from chano.requests import Message, Receive, Request, Scope, Send
from chano.responses import (
    ASSET_MANIFEST_FILE,
    _asset_manifest_scope,
    _hash_bytes,
)
from chano.routing import (
    BOUNDARY_FILE,
    HTTP_METHODS,
    Route,
    _assemble_app,
    _read_route_config,
    discover_routes,
    load_segment_boundaries,
    route_to_resolved,
)
from chano.schedules import SCHEDULE_TRIGGER_TYPE, LoadedSchedule, load_all_schedules
from chano.workflows import (
    WORKFLOW_FLOW_FUNCTION,
    WORKFLOW_FLOW_MAX_DURATION,
    WORKFLOW_STEP_FUNCTION,
    WORKFLOW_STEP_MAX_DURATION,
    introspect_workflow_triggers,
    resolve_workflow_trace_roots,
)

OUTPUT_DIR = Path(".vercel") / "output"
HANDLER_MODULE = "vc__handler__python"
BUNDLE_FUNCTION_PREFIX = "_bundles"

IGNORE = shutil.ignore_patterns(
    ".*",
    "__pycache__",
    "*.pyc",
    "node_modules",
    "uv.lock",
    "*.sqlite*",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "*.db-journal",
)
ROOT_IGNORE = frozenset({"dist", "public", "tests"})
"""Project-root directories left out of functions: build artifacts, static
files and the test suite. One is kept when a function's traced imports reach
a file inside it, because then it is an application package."""

_PYTHON_VERSION = re.compile(r"\d+\.\d+(\.\d+)?")

ENTRYPOINT_SOURCE = """\
import os

from chano.routing import create_resolved_app
{decoder_import}
app = create_resolved_app(
    os.path.join(os.path.dirname(__file__), "app"),
    routes={routes},
    base_path={base_path!r},
    after_backend="wait_until",
{decoder_argument})
"""

QUEUE_ENTRYPOINT_SOURCE = """\
import os

from chano.queues import create_queue_app

app = create_queue_app(
    os.path.join(os.path.dirname(__file__), "app"),
    {function!r},
    file={file!r},
    after_backend="wait_until",
)
"""

SCHEDULE_ENTRYPOINT_SOURCE = """\
import os

from chano.schedules import create_schedule_app

app = create_schedule_app(
    os.path.join(os.path.dirname(__file__), "app"),
    {function!r},
    file={file!r},
    name={name!r},
    after_backend="wait_until",
)
"""

WORKFLOW_ENTRYPOINT_SOURCE = """\
{imports}
from chano.workflows import create_workflow_app

app = create_workflow_app({entrypoints!r})
"""

# Same contract as the trampoline generated by @vercel/python: point
# vercel-runtime at our entrypoint, put vendored deps on sys.path, hand over.
TRAMPOLINE_SOURCE = f"""\
import importlib
import os
import site
import sys
import time

_here = os.path.dirname(__file__)

os.environ.update({{
    "__VC_PY_BOOT_START_MS": str(int(time.monotonic() * 1000)),
    "__VC_HANDLER_MODULE_NAME": "{ENTRYPOINT_MODULE}",
    "__VC_HANDLER_ENTRYPOINT": "{ENTRYPOINT}",
    "__VC_HANDLER_ENTRYPOINT_ABS": os.path.join(_here, "{ENTRYPOINT}"),
    "__VC_HANDLER_VENDOR_DIR": "{VENDOR_DIR}",
    "__VC_HANDLER_VARIABLE_NAME": "app",
}})

{_VENDOR_SETUP_SOURCE}
from vercel_runtime.vc_init import vc_handler  # noqa: E402,F401
"""


@dataclass(frozen=True)
class StaticFile:
    """One file generated under ``static/`` at build time."""

    path: str
    """Destination path relative to ``static/``, in POSIX form."""
    content: str | bytes
    """File content. Text is written as UTF-8; bytes are written unchanged."""

    @property
    def data(self) -> bytes:
        """The exact bytes written to disk."""
        if isinstance(self.content, bytes):
            return self.content
        return self.content.encode("utf-8")


@dataclass(frozen=True)
class BuildPlan:
    """Everything ``build`` will write, decided before touching the output."""

    project_dir: Path
    workspace_root: Path
    package: str | None
    """Workspace package name for ``uv export --package``, or None outside a
    workspace."""
    app_dir: Path
    public_dir: Path | None
    """The project's ``public/`` directory, or None if it has none."""
    output_dir: Path
    config: ChanoConfig
    """The project's ``[tool.chano]`` and ``[[tool.vercel.workflows]]`` settings."""
    python: str
    platform: str | None
    functions: tuple[FunctionSpec, ...]
    static_files: tuple[StaticFile, ...]
    """Generated files written into ``static/`` over ``public/``."""
    routes: tuple[dict[str, object], ...]
    """The ``routes`` array of ``config.json``."""
    schedules: tuple[tuple[str, dict[str, str]], ...] = ()
    """Sorted ``(name, config)`` pairs for ``config.json["schedules"]``."""
    asset_manifest: tuple[tuple[str, str], ...] = ()
    """Sorted ``(path, hash)`` pairs for ``public/`` written into function bundles."""
    route_map: tuple[tuple[str, str], ...] = ()
    """Ordered ``(url_path, target)`` route-to-function mapping."""
    dependency_store: Path | None = None
    """Directory of installed distributions to vendor from, or None to install
    the project's locked dependencies with uv."""
    check_imports: bool = True
    """Whether emission runs the build-time import check on each function."""


def _function_settings(source: _FunctionSettings) -> dict[str, object]:
    settings: dict[str, object] = {}
    if source.max_duration is not None:
        settings["maxDuration"] = _whole_units(source.max_duration, "max_duration")
    if source.memory is not None:
        settings["memory"] = source.memory
    if source.regions is not None:
        settings["regions"] = list(source.regions)
    return settings


def _sort_keys(value: object) -> object:
    """Recursively sort dict keys, keeping mixed key types like ``1`` and ``"1"``
    distinct."""
    if isinstance(value, dict):
        items = [(key, _sort_keys(item)) for key, item in value.items()]
        try:
            items.sort(key=lambda pair: pair[0])
        except TypeError:
            items.sort(key=lambda pair: (str(pair[0]), type(pair[0]).__qualname__))
        return dict(items)
    if isinstance(value, list):
        return [_sort_keys(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sort_keys(item) for item in value)
    return value


def _dump_json(value: object, *, indent: int | None = None) -> str:
    """Serialize ``value`` with deterministic key ordering."""
    try:
        return json.dumps(value, indent=indent, sort_keys=True)
    except TypeError:
        return json.dumps(_sort_keys(value), indent=indent)


# @lat: [[build#Emit and route the artifacts]]
def _base_vc_config(python: str) -> dict[str, object]:
    runtime_version = ".".join(python.split(".")[:2])
    config: dict[str, object] = {
        "runtime": f"python{runtime_version}",
        "handler": f"{HANDLER_MODULE}.vc_handler",
        "supportsResponseStreaming": True,
        "environment": {"PYTHONDONTWRITEBYTECODE": "1"},
    }
    return config


def _revalidate_config(cache: Revalidate) -> dict[str, object]:
    config: dict[str, object] = {"expiration": cache.after.total_seconds()}
    if cache.bypass_token is not None:
        config["bypassToken"] = cache.bypass_token
    return config


def _is_get_only_route(module: ModuleType) -> bool:
    """Return True when a route module defines no HTTP handlers beyond GET/HEAD."""
    return not any(
        method not in ("GET", "HEAD") and callable(getattr(module, method, None))
        for method in HTTP_METHODS
    )


def _check_cached_representations(
    module: ModuleType,
    route: Route,
    *,
    kind: str,
) -> DeclaredRepresentation | None:
    """Ensure a cached route declares at most one representation on GET/HEAD.

    When both ``GET`` and ``HEAD`` are defined, they must agree on the same
    representation. Returns the single ``DeclaredRepresentation`` for ``GET``,
    or ``None`` when ``GET`` returns raw ``Response`` subclasses (opting out
    of selection).
    """
    method_reps: dict[str, tuple[DeclaredRepresentation, ...]] = {}
    for method in ("GET", "HEAD"):
        handler = getattr(module, method, None)
        if not callable(handler):
            continue
        reps = declared_representations(handler)
        if len(reps) > 1:
            names = ", ".join(rep.media_type for rep in reps)
            raise ProjectError(
                f"{kind} in {route.file} allows only one representation, "
                f"but {method} declares {len(reps)}: {names}"
            )
        method_reps[method] = reps

    if "GET" in method_reps and "HEAD" in method_reps:
        get_media = method_reps["GET"][0].media_type if method_reps["GET"] else None
        head_media = method_reps["HEAD"][0].media_type if method_reps["HEAD"] else None
        if get_media != head_media:
            get_desc = get_media or "raw Response"
            head_desc = head_media or "raw Response"
            raise ProjectError(
                f"{kind} in {route.file} allows only one representation, "
                f"but GET ({get_desc}) and HEAD ({head_desc}) declare different "
                "representations"
            )

    get_reps = method_reps.get("GET", ())
    return get_reps[0] if get_reps else None


def _resolve_route_bundle(route: Route) -> tuple[Path, Bundle] | None:
    """Return the nearest enclosing ``(bundle_dir, Bundle)`` for ``route``, or None."""
    active: tuple[Path, Bundle] | None = None
    app_dir = route.segments[0]
    for segment in route.segments:
        boundary_file = segment / BOUNDARY_FILE
        if not boundary_file.is_file():
            continue
        boundary = load_segment_boundaries(
            (load_module(boundary_file, app_dir=app_dir),)
        )[0]
        if boundary.bundle is None:
            continue
        if boundary.bundle is False:
            active = None
        elif boundary.bundle is True:
            active = (segment, Bundle())
        else:
            active = (segment, boundary.bundle)
    return active


def _func_parent_stems(func_name: str) -> Iterator[str]:
    """Yield stems of ``<func_name>.func`` parent directories ending in ``.func``."""
    parts = func_name.split("/")
    for i in range(1, len(parts)):
        if parts[i - 1].endswith(".func"):
            yield "/".join((*parts[: i - 1], parts[i - 1].removesuffix(".func")))


def _bundle_function_name(
    app_dir: Path,
    bundle_dir: Path,
    base_path: str,
    reserved: set[str],
) -> str:
    """Compute a collision-free function path under ``_bundles`` for a boundary dir."""
    rel_parts = bundle_dir.relative_to(app_dir).parts
    base_parts = base_path.split("/")[1:]
    candidate = "/".join([*base_parts, BUNDLE_FUNCTION_PREFIX, *rel_parts])
    if any(stem in reserved for stem in _func_parent_stems(candidate)):
        safe_rel = tuple(
            f"{part}_" if idx < len(rel_parts) - 1 and part.endswith(".func") else part
            for idx, part in enumerate(rel_parts)
        )
        candidate = "/".join([*base_parts, BUNDLE_FUNCTION_PREFIX, *safe_rel])
    return _unused_name(candidate, reserved)


def _unused_name(candidate: str, reserved: set[str]) -> str:
    if candidate not in reserved:
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in reserved:
        suffix += 1
    return f"{candidate}-{suffix}"


INIT_FILE = "__init__.py"


def _package_init_files(file: Path, app_dir: Path | None) -> tuple[Path, ...]:
    """Return existing ``__init__.py`` files from ``app_dir`` down to
    ``file.parent``, root to leaf."""
    if app_dir is None:
        return ()
    resolved_app = app_dir.resolve()
    resolved_file = file.resolve()
    try:
        rel = resolved_file.relative_to(resolved_app)
    except ValueError:
        return ()
    inits: list[Path] = []
    current = resolved_app
    if (current / INIT_FILE).is_file():
        inits.append(current / INIT_FILE)
    for part in rel.parent.parts:
        current = current / part
        if (current / INIT_FILE).is_file():
            inits.append(current / INIT_FILE)
    return tuple(inits)


def _format_resolved_routes(routes: Sequence[Route]) -> str:
    entries = [route_to_resolved(route) for route in routes]
    lines = ["["]
    for entry in entries:
        lines.append("        {")
        lines.append(f'            "url_path": {entry["url_path"]!r},')
        lines.append(f'            "function": {entry["function"]!r},')
        lines.append(f'            "file": {entry["file"]!r},')
        if entry["boundaries"]:
            lines.append('            "boundaries": [')
            for boundary in entry["boundaries"]:
                lines.append(f"                {boundary!r},")
            lines.append("            ],")
        else:
            lines.append('            "boundaries": [],')
        lines.append("        },")
    lines.append("    ]")
    return "\n".join(lines)


def _route_entrypoint(
    routes: Sequence[Route], base_path: str, *, multipart: bool
) -> str:
    return ENTRYPOINT_SOURCE.format(
        routes=_format_resolved_routes(routes),
        base_path=base_path,
        decoder_import="from chano import MultipartBodyDecoder\n" if multipart else "",
        decoder_argument="    body_decoders=[MultipartBodyDecoder()],\n"
        if multipart
        else "",
    )


def _plan_function(
    route: Route,
    python: str,
    base_path: str,
    route_config: RouteConfig,
    *,
    prerender_config: dict[str, object] | None = None,
    multipart: bool = False,
) -> FunctionSpec:
    config = _base_vc_config(python) | _function_settings(route_config)
    return FunctionSpec(
        name=route.function,
        route=route,
        routes=(route,),
        entrypoint=_route_entrypoint((route,), base_path, multipart=multipart),
        vc_config=config,
        trace_roots=tuple(
            dict.fromkeys(
                (
                    route.file,
                    *route.segment_files(BOUNDARY_FILE),
                    *_package_init_files(route.file, route.segments[0]),
                )
            )
        ),
        include=route_config.include,
        source_file=route.file,
        prerender_config=prerender_config,
    )


def _plan_bundle_function(
    name: str,
    bundle_dir: Path,
    bundle: Bundle,
    member_routes: Sequence[Route],
    member_includes: Sequence[str],
    python: str,
    base_path: str,
    *,
    multipart: bool = False,
) -> FunctionSpec:
    routes_tuple = tuple(member_routes)
    trace_roots = tuple(
        dict.fromkeys(
            path
            for route in routes_tuple
            for path in (
                route.file,
                *route.segment_files(BOUNDARY_FILE),
                *_package_init_files(route.file, route.segments[0]),
            )
        )
    )
    return FunctionSpec(
        name=name,
        route=None,
        routes=routes_tuple,
        entrypoint=_route_entrypoint(routes_tuple, base_path, multipart=multipart),
        vc_config=_base_vc_config(python) | _function_settings(bundle),
        trace_roots=trace_roots,
        include=tuple(dict.fromkeys(member_includes)),
        source_file=bundle_dir / BOUNDARY_FILE,
    )


def _plan_queue_function(loaded: LoadedQueue, python: str) -> FunctionSpec:
    config = _base_vc_config(python) | _function_settings(loaded.config)
    config["experimentalTriggers"] = [loaded.to_vc_trigger()]
    user_include = loaded.config.include
    vercel_queue = normalize_dist_name("vercel-queue")
    include = tuple(dict.fromkeys((*user_include, vercel_queue)))
    assert loaded.spec.app_dir is not None
    rel_file = loaded.spec.file.relative_to(loaded.spec.app_dir).as_posix()
    return FunctionSpec(
        name=loaded.spec.function,
        route=None,
        entrypoint=QUEUE_ENTRYPOINT_SOURCE.format(
            function=loaded.spec.function,
            file=rel_file,
        ),
        vc_config=config,
        trace_roots=tuple(
            dict.fromkeys(
                (
                    loaded.spec.file,
                    *_package_init_files(loaded.spec.file, loaded.spec.app_dir),
                )
            )
        ),
        include=include,
        required_distributions=(vercel_queue,),
        source_file=loaded.spec.file,
    )


def _plan_schedule_function(loaded: LoadedSchedule, python: str) -> FunctionSpec:
    config = _base_vc_config(python) | _function_settings(loaded.config)
    config["experimentalTriggers"] = [{"type": SCHEDULE_TRIGGER_TYPE}]
    assert loaded.spec.app_dir is not None
    rel_file = loaded.spec.file.relative_to(loaded.spec.app_dir).as_posix()
    return FunctionSpec(
        name=loaded.spec.function,
        route=None,
        entrypoint=SCHEDULE_ENTRYPOINT_SOURCE.format(
            function=loaded.spec.function,
            file=rel_file,
            name=loaded.spec.name,
        ),
        vc_config=config,
        trace_roots=tuple(
            dict.fromkeys(
                (
                    loaded.spec.file,
                    *_package_init_files(loaded.spec.file, loaded.spec.app_dir),
                )
            )
        ),
        include=loaded.config.include,
        source_file=loaded.spec.file,
    )


def _plan_workflow_functions(
    workflows: tuple[WorkflowConfig, ...],
    project_dir: Path,
    python: str,
) -> tuple[FunctionSpec, ...]:
    if not workflows:
        return ()
    trace_roots = resolve_workflow_trace_roots(workflows, project_dir)
    flow_triggers, step_triggers = introspect_workflow_triggers(workflows, project_dir)
    entrypoints = tuple(wf.entrypoint for wf in workflows)
    imports = "\n".join(f"import {wf.module_name}  # noqa: F401" for wf in workflows)
    primary_source = trace_roots[0] if trace_roots else None
    required = (
        normalize_dist_name("vercel-workflow"),
        normalize_dist_name("vercel-queue"),
    )

    specs: list[FunctionSpec] = []
    if flow_triggers:
        flow_config = _base_vc_config(python)
        flow_config["maxDuration"] = _whole_units(
            WORKFLOW_FLOW_MAX_DURATION, "max_duration"
        )
        flow_config["experimentalTriggers"] = flow_triggers
        specs.append(
            FunctionSpec(
                name=WORKFLOW_FLOW_FUNCTION,
                route=None,
                entrypoint=WORKFLOW_ENTRYPOINT_SOURCE.format(
                    imports=imports,
                    entrypoints=entrypoints,
                ),
                vc_config=flow_config,
                trace_roots=trace_roots,
                include=required,
                required_distributions=required,
                source_file=primary_source,
            )
        )

    if step_triggers:
        step_config = _base_vc_config(python)
        step_config["maxDuration"] = WORKFLOW_STEP_MAX_DURATION
        step_config["experimentalTriggers"] = step_triggers
        specs.append(
            FunctionSpec(
                name=WORKFLOW_STEP_FUNCTION,
                route=None,
                entrypoint=WORKFLOW_ENTRYPOINT_SOURCE.format(
                    imports=imports,
                    entrypoints=entrypoints,
                ),
                vc_config=step_config,
                trace_roots=trace_roots,
                include=required,
                required_distributions=required,
                source_file=primary_source,
            )
        )

    return tuple(specs)


def _static_prefix(base_path: str) -> str:
    """Directory under ``static/`` for ``base_path``: ``""`` or ``"api/"``."""
    return f"{base_path.lstrip('/')}/" if base_path else ""


def _invoke_asgi_get(
    app: ASGIApp, path: str, *, accept: str | None = None
) -> tuple[int, dict[str, str], bytes]:
    """Invoke an ASGI app with a synthetic ``GET`` request at build time."""

    async def _call() -> tuple[int, dict[str, str], bytes]:
        request_headers: list[tuple[bytes, bytes]] = []
        if accept is not None:
            request_headers.append((b"accept", accept.encode("latin-1")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": b"",
            "root_path": "",
            "headers": request_headers,
            "server": ("localhost", 80),
        }
        status = 500
        headers: dict[str, str] = {}
        body_parts: list[bytes] = []

        received_request = False

        async def receive() -> Message:
            nonlocal received_request
            if received_request:
                await asyncio.Future()  # the synthetic client stays connected
            received_request = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: MutableMapping[str, Any]) -> None:
            nonlocal status
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                raw_status = message.get("status", 500)
                if isinstance(raw_status, int):
                    status = raw_status
                raw_headers = message.get("headers", ())
                if isinstance(raw_headers, Sequence):
                    for pair in raw_headers:
                        if isinstance(pair, (tuple, list)) and len(pair) == 2:
                            k, v = pair
                            if isinstance(k, bytes) and isinstance(v, bytes):
                                headers[k.decode("latin-1").lower()] = v.decode(
                                    "latin-1"
                                )
            elif msg_type == "http.response.body":
                chunk = message.get("body", b"")
                if isinstance(chunk, (bytes, bytearray)) and chunk:
                    body_parts.append(bytes(chunk))

        await app(scope, receive, send)
        return status, headers, b"".join(body_parts)

    def _run() -> tuple[int, dict[str, str], bytes]:
        return asyncio.run(_call())

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _run()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_run).result()


_PRERENDER_EXTENSIONS: dict[str, str] = {
    "text/html": ".html",
    "application/json": ".json",
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/csv": ".csv",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/pdf": ".pdf",
    "application/wasm": ".wasm",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/svg+xml": ".svg",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
}


def _prerender_extension(content_type: str) -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    return _PRERENDER_EXTENSIONS.get(media_type, "")


def _prerender_static_path(url_path: str, base_path: str, ext: str) -> str:
    if url_path == "/":
        rel = "index"
    elif base_path and url_path == base_path:
        rel = f"{_static_prefix(base_path)}index"
    else:
        rel = url_path.lstrip("/")
    if ext and rel.lower().endswith(ext):
        return rel
    return f"{rel}{ext}"


def _prerender_route(
    app: Chano,
    route: Route,
    base_path: str,
    *,
    has_function: bool = False,
    media_type: str | None = None,
) -> tuple[StaticFile, dict[str, object] | None, str]:
    status, headers, body = _invoke_asgi_get(app, route.url_path, accept=media_type)
    if status != 200:
        raise BuildFailedError(
            f"prerender of {route.url_path} ({route.file}) returned status {status}"
        )
    ext = _prerender_extension(headers.get("content-type", ""))
    static_path = _prerender_static_path(route.url_path, base_path, ext)
    static_file = StaticFile(static_path, body)
    needs_rewrite = f"/{static_path}" != route.url_path and (
        has_function or not (route.url_path == "/" and static_path == "index.html")
    )
    if needs_rewrite:
        rewrite: dict[str, object] | None = {
            "src": f"^{re.escape(route.url_path)}$",
            "dest": f"/{static_path}",
            "methods": ["GET", "HEAD"],
        }
    else:
        rewrite = None
    return static_file, rewrite, headers.get("content-type", "")


def _negotiated_prerender_rules(
    path: str, static_path: str, media_type: str, fallback: str
) -> tuple[dict[str, object], ...]:
    match = {"src": f"^{re.escape(path)}$", "methods": ["GET", "HEAD"]}
    static = {**match, "dest": f"/{static_path}", "headers": {"Vary": "Accept"}}
    accept = {"type": "header", "key": "accept"}
    # Only whole, unambiguous values take the edge fast path. In particular
    # a wildcard in a list cannot override a more specific q=0 exclusion.
    simple = {"inc": ["*/*", media_type]}
    return (
        {**static, "missing": [accept]},
        {**static, "has": [{**accept, "value": simple}]},
        {**match, "dest": f"/{fallback}"},
    )


def _probe_not_found(app: Chano, accept: str) -> tuple[str, bytes, bool]:
    from_recover = False

    async def render(scope: Scope, receive: Receive, send: Send) -> None:
        nonlocal from_recover
        request = Request(scope, receive)
        request.base_path = app.base_path
        response, from_recover = await app._render_not_found(request)
        await response(request._response_receive, send)

    label = f"root not-found rendering (Accept: {accept})"
    try:
        status, headers, body = _invoke_asgi_get(
            render, f"{app.base_path}/404", accept=accept
        )
    except Exception as exc:
        raise BuildFailedError(f"{label} failed: {exc}") from exc
    if status != 404:
        raise BuildFailedError(f"{label} returned status {status}; expected 404")
    media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
    return media_type, body, from_recover


# @lat: [[build#Not-found pages]]
def _plan_not_found(app: Chano, base_path: str) -> tuple[StaticFile, ...]:
    html_media, html_body, html_recovered = _probe_not_found(app, "text/html")
    json_media, json_body, json_recovered = _probe_not_found(app, "application/json")
    if not (html_recovered or json_recovered):
        return ()
    prefix = _static_prefix(base_path)
    files: list[StaticFile] = []
    if json_media == "application/json" or json_media.endswith("+json"):
        files.append(StaticFile(f"{prefix}404.json", json_body))
    if html_recovered and html_media == "text/html":
        files.append(StaticFile(f"{prefix}404.html", html_body))
    return tuple(files)


def _not_found_routes(
    files: Sequence[StaticFile], base_path: str
) -> tuple[dict[str, object], ...]:
    if not files:
        return ()
    scope = f"^{re.escape(base_path)}(?:/.*)?$" if base_path else "/.*"
    rules: list[dict[str, object]] = [{"handle": "error"}]
    for file in files:
        rule: dict[str, object] = {"src": scope, "status": 404, "dest": f"/{file.path}"}
        if len(files) == 2:
            rule["headers"] = {"Vary": "Accept"}
            if file.path.endswith(".json"):
                rule["has"] = [
                    {
                        "type": "header",
                        "key": "accept",
                        "value": {"re": _NOT_FOUND_JSON_FIRST},
                    }
                ]
        rules.append(rule)
    return tuple(rules)


def _iter_public_files(public_dir: Path) -> Iterator[tuple[str, Path]]:
    """Yield ``(rel_posix, path)`` for non-directory entries under ``public_dir``,
    following symlinks while guarding against directory cycles."""
    ancestors: set[tuple[int, int]] = set()

    def walk(directory: Path) -> Iterator[tuple[str, Path]]:
        try:
            st = os.stat(directory)
        except OSError:
            return
        dir_key = (st.st_dev, st.st_ino)
        if dir_key in ancestors:
            return
        ancestors.add(dir_key)
        try:
            try:
                with os.scandir(directory) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                entry_path = directory / entry.name
                try:
                    is_dir = entry.is_dir(follow_symlinks=True)
                except OSError:
                    continue
                if is_dir:
                    yield from walk(entry_path)
                else:
                    yield entry_path.relative_to(public_dir).as_posix(), entry_path
        finally:
            ancestors.remove(dir_key)

    yield from walk(public_dir)


def _build_asset_manifest(public_dir: Path | None) -> tuple[tuple[str, str], ...]:
    """Compute sorted ``(rel_posix, hash)`` pairs for all files under ``public_dir``."""
    if public_dir is None or not public_dir.is_dir():
        return ()
    entries: list[tuple[str, str]] = []
    for rel, entry_path in _iter_public_files(public_dir):
        try:
            if not entry_path.is_file():
                continue
            digest = _hash_bytes(entry_path.read_bytes())
        except OSError:
            continue
        entries.append((rel, digest))
    entries.sort(key=lambda item: item[0])
    return tuple(entries)


def _check_output_collisions(
    functions: Sequence[FunctionSpec],
    prerendered: Sequence[tuple[StaticFile, Route, bool]],
    base_path: str,
    public_dir: Path | None = None,
    *,
    not_found_files: Sequence[StaticFile] = (),
) -> None:
    """Fail if two build outputs claim the same public output path."""
    claimed: dict[str, str] = {}

    def claim(path: str, source: str) -> None:
        previous = claimed.get(path)
        if previous is not None:
            raise ProjectError(
                f"build output path {path!r} is claimed by both {previous} and {source}"
            )
        claimed[path] = source

    prefix = _static_prefix(base_path)
    claim(f"/{prefix}openapi.json", "generated OpenAPI schema")
    claim(f"/{prefix}docs.html", "generated API docs")
    if not_found_files:
        claim(f"/{prefix}404", "generated not-found page")
        for file in not_found_files:
            claim(f"/{file.path}", "generated not-found page")

    if public_dir is not None and public_dir.is_dir():
        for rel, entry_path in _iter_public_files(public_dir):
            claim(f"/{prefix}{rel}", str(entry_path))

    for spec in functions:
        source = (
            str(spec.source_file)
            if spec.source_file is not None
            else f"function {spec.name!r}"
        )
        claim(f"/{spec.name}", source)
        if spec.route is None and spec.routes:
            for member in spec.routes:
                claim(f"/{member.function}", str(member.file))

    for static_file, route, has_function in prerendered:
        static_url_path = f"/{static_file.path}"
        source = f"{route.file} (prerendered)"
        claim(static_url_path, source)
        if not has_function and route.url_path != static_url_path:
            claim(route.url_path, source)


def _plan_static(
    app: Chano,
    base_path: str,
    rendered_files: Sequence[StaticFile] = (),
) -> tuple[StaticFile, ...]:
    """Plan API docs and files rendered at build time."""
    prefix = _static_prefix(base_path)
    openapi_url = f"{base_path}/openapi.json"
    return (
        StaticFile(f"{prefix}openapi.json", _dump_json(app.openapi())),
        StaticFile(f"{prefix}docs.html", swagger_html(app.title, openapi_url)),
        *rendered_files,
    )


def _plan_routes(
    routes: list[Route],
    base_path: str,
    *,
    prerender_rewrites: Sequence[dict[str, object]] = (),
    bundled_functions: Mapping[Route, str] | None = None,
    not_found_files: Sequence[StaticFile] = (),
) -> tuple[dict[str, object], ...]:
    # Prerender rewrites run before the filesystem check with GET/HEAD
    # method restrictions so a retained function (e.g. for POST on the same
    # path) does not shadow the prerendered static file. Static files and
    # static-path functions are then matched by the filesystem check; /docs,
    # dynamic routes, and every bundled member route need a post-filesystem
    # rewrite, ordered by the existing route rank rules.
    docs = re.escape(f"{base_path}/docs")
    rewrites: list[dict[str, object]] = [
        {"src": f"^{docs}$", "dest": f"{base_path}/docs.html"}
    ]
    bundled = bundled_functions or {}
    for route in routes:
        bundle_fn = bundled.get(route)
        if bundle_fn is not None:
            src = (
                route.pattern
                if route.pattern is not None
                else f"^{re.escape(route.url_path)}$"
            )
            rewrites.append({"src": src, "dest": f"/{bundle_fn}"})
        elif route.pattern:
            rewrites.append({"src": route.pattern, "dest": f"/{route.function}"})
    return (
        *prerender_rewrites,
        {"handle": "filesystem"},
        *rewrites,
        *_not_found_routes(not_found_files, base_path),
    )


def _validate_output_dir(
    output_dir: Path, project_dir: Path, app_dir: Path, public_dir: Path | None
) -> None:
    resolved_output = output_dir.resolve()
    if project_dir.resolve().is_relative_to(resolved_output):
        raise ProjectError(
            f"output directory cannot contain {project_dir}: {resolved_output}"
        )
    for protected in (app_dir, project_dir / "public", public_dir):
        if protected is None:
            continue
        resolved_protected = protected.resolve()
        if resolved_protected.is_relative_to(
            resolved_output
        ) or resolved_output.is_relative_to(resolved_protected):
            raise ProjectError(
                f"output directory cannot overlap {protected}: {resolved_output}"
            )


def _ignore_path(target: Path) -> Callable[[str, list[str]], set[str]]:
    def ignore(src: str, names: list[str]) -> set[str]:
        if Path(src).resolve() == target.parent and target.name in names:
            return {target.name}
        return set()

    return ignore


def _imported_root_dirs(plan: BuildPlan) -> frozenset[str]:
    """Names in ``ROOT_IGNORE`` that hold a file some function imports."""
    root = plan.project_dir.resolve()
    candidates = {name for name in ROOT_IGNORE if (root / name).is_dir()}
    imported: set[str] = set()
    for spec in plan.functions:
        if imported == candidates:
            break
        for file in traced_project_files(spec, root):
            if file.is_relative_to(root):
                imported.add(file.relative_to(root).parts[0])
        imported &= candidates
    return frozenset(imported)


def _project_ignore(
    project_dir: Path, *excluded: Path, keep: frozenset[str] = frozenset()
) -> Callable[[str, list[str]], set[str]]:
    root = project_dir.resolve()

    def ignore(src: str, names: list[str]) -> set[str]:
        src_resolved = Path(src).resolve()
        ignored = set(IGNORE(src, names))
        if src_resolved == root:
            ignored.update((ROOT_IGNORE - keep).intersection(names))
        ignored.update(path.name for path in excluded if src_resolved == path.parent)
        return ignored

    return ignore


def plan_build(
    project_dir: str | Path = ".",
    *,
    python: str = DEFAULT_PYTHON,
    platform: str | None = DEFAULT_PLATFORM,
    output: str | Path | None = None,
    dependency_store: str | Path | None = None,
    check_imports: bool = True,
) -> BuildPlan:
    """Discover ``project_dir``'s routes and plan its build, leaving the output
    directory untouched.

    ``dependency_store`` and ``check_imports`` are described on ``build``.

    Imports every route module, so route code runs now, during planning,
    rather than during emission. Routes are assumed not to modify the
    project's source files at import time: ``emit_build`` copies the project
    and ``public/`` trees as they are when it runs.
    """
    # Discover, before importing any route module.
    project_dir = Path(project_dir).resolve()
    pyproject = project_dir / PYPROJECT
    if not pyproject.is_file():
        raise ProjectNotFoundError(
            f"no pyproject.toml in {project_dir}",
            hint="run `chano build` from the project root, beside pyproject.toml",
        )
    if not _PYTHON_VERSION.fullmatch(python):
        raise ProjectError(
            f"invalid Python version {python!r}",
            hint="pass --python as MAJOR.MINOR or MAJOR.MINOR.PATCH, such as 3.14",
        )
    config = load_config(pyproject)
    discovered_workspace = _find_workspace_root(project_dir)
    if discovered_workspace is not None:
        workspace_root = discovered_workspace
        package = _project_name(pyproject)
        if package is None:
            raise ProjectError(f"missing [project].name in {pyproject}")
    else:
        workspace_root = project_dir
        package = None
    base_path = config.base_path
    app_dir = project_dir / "app"
    if not app_dir.is_dir():
        raise ProjectNotFoundError(
            f"app directory not found: {app_dir}",
            hint="routes live under app/, starting with app/route.py",
        )
    output_dir = (
        Path(output).resolve() if output is not None else project_dir / OUTPUT_DIR
    )
    _validate_output_dir(output_dir, project_dir, app_dir, None)
    _run_asset_builds(config, project_dir)
    public: Path | None = project_dir / "public"
    if not public.is_dir():
        public = None
    asset_manifest = _build_asset_manifest(public)
    with _asset_manifest_scope(dict(asset_manifest)):
        discovery_cache = AppDiscoveryCache(app_dir.resolve())
        routes = discover_routes(app_dir, base_path, _cache=discovery_cache)

        planned_slots: list[FunctionSpec | Path] = []
        bundle_groups: dict[Path, tuple[Bundle, list[Route], list[str]]] = {}
        bundled_functions: dict[Route, str] = {}
        prerender_routes: list[tuple[Route, bool, str | None]] = []
        for route in routes:
            module = route.load()
            route_config = _read_route_config(module, route.file)
            cache = route_config.cache
            prerender_config = None
            if isinstance(cache, Prerender):
                if route.pattern is not None or not callable(
                    getattr(module, "GET", None)
                ):
                    raise ProjectError(
                        f"Prerender in {route.file} requires a static route "
                        "with a GET handler"
                    )
                rep = _check_cached_representations(module, route, kind="Prerender")
                has_function = not _is_get_only_route(module)
                prerender_routes.append(
                    (route, has_function, rep.media_type if rep is not None else None)
                )
                if not has_function:
                    continue
            elif isinstance(cache, Revalidate):
                _check_cached_representations(module, route, kind="Revalidate")
                prerender_config = _revalidate_config(cache)

            resolved_bundle = (
                None
                if (route_config.isolate or isinstance(cache, Revalidate))
                else _resolve_route_bundle(route)
            )
            if resolved_bundle is not None:
                route_configs = [
                    name
                    for name, value in (
                        ("max_duration", route_config.max_duration),
                        ("memory", route_config.memory),
                        ("regions", route_config.regions),
                    )
                    if value is not None
                ]
                if route_configs:
                    settings = ", ".join(f"`{name}`" for name in route_configs)
                    raise ProjectError(
                        f"bundled route {route.file} cannot set {settings} at "
                        "the route level; move the setting to `Bundle(...)` on the "
                        "enclosing boundary or use `RouteConfig(isolate=True)`"
                    )
                bundle_dir, bundle_cfg = resolved_bundle
                if bundle_dir not in bundle_groups:
                    bundle_groups[bundle_dir] = (bundle_cfg, [], [])
                    planned_slots.append(bundle_dir)
                _, members, includes = bundle_groups[bundle_dir]
                members.append(route)
                includes.extend(route_config.include)
            else:
                planned_slots.append(
                    _plan_function(
                        route,
                        python,
                        base_path,
                        route_config,
                        prerender_config=prerender_config,
                        multipart=config.multipart,
                    )
                )

        queues = load_all_queues(app_dir, _cache=discovery_cache)
        schedules = load_all_schedules(app_dir, _cache=discovery_cache)
        queue_functions = tuple(_plan_queue_function(q, python) for q in queues)
        schedule_functions = tuple(
            _plan_schedule_function(s, python) for s in schedules
        )
        schedule_entries = tuple(
            sorted(
                ((s.schedule_name, s.to_config_schedule()) for s in schedules),
                key=lambda item: item[0],
            )
        )
        workflow_functions = _plan_workflow_functions(
            config.workflows, project_dir, python
        )

        app = _assemble_app(
            app_dir,
            config=config,
            routes=routes,
            queues=queues,
            schedules=schedules,
            base_path=base_path,
        )
        not_found_files = _plan_not_found(app, base_path)
        prerender_static_files: list[StaticFile] = []
        prerendered_pairs: list[tuple[StaticFile, Route, bool]] = []
        prerender_rewrites: list[dict[str, object]] = []
        prerender_static_by_route: dict[Route, str] = {}
        snapshots: dict[str, tuple[str, str, StaticFile]] = {}
        for route, has_function, media_type in prerender_routes:
            static_file, rewrite, content_type = _prerender_route(
                app,
                route,
                base_path,
                has_function=has_function,
                media_type=media_type,
            )
            prerender_static_files.append(static_file)
            prerendered_pairs.append((static_file, route, has_function))
            if not has_function:
                prerender_static_by_route[route] = f"static/{static_file.path}"
            if media_type is not None:
                snapshots[route.url_path] = (media_type, content_type, static_file)
            elif rewrite is not None:
                prerender_rewrites.append(rewrite)

        prefix = _static_prefix(base_path)
        reserved_paths: set[str] = {
            f"{prefix}openapi.json",
            f"{prefix}docs.html",
            *(route.function for route in routes),
            *(spec.name for spec in queue_functions),
            *(spec.name for spec in schedule_functions),
            *(spec.name for spec in workflow_functions),
            *(static_file.path for static_file, _, _ in prerendered_pairs),
        }
        if public is not None:
            for rel, _ in _iter_public_files(public):
                reserved_paths.add(f"{prefix}{rel}")
        for name in tuple(reserved_paths):
            reserved_paths.update(_func_parent_stems(name))

        route_functions_list: list[FunctionSpec] = []
        for slot in planned_slots:
            if isinstance(slot, Path):
                bundle_cfg, members, includes = bundle_groups[slot]
                bundle_name = _bundle_function_name(
                    app_dir, slot, base_path, reserved_paths
                )
                reserved_paths.add(bundle_name)
                reserved_paths.update(_func_parent_stems(bundle_name))
                for member in members:
                    bundled_functions[member] = bundle_name
                route_functions_list.append(
                    _plan_bundle_function(
                        bundle_name,
                        slot,
                        bundle_cfg,
                        members,
                        includes,
                        python,
                        base_path,
                        multipart=config.multipart,
                    )
                )
            else:
                route_functions_list.append(slot)
        if snapshots:
            fallback = _unused_name(f"{prefix}_prerender", reserved_paths)
            payloads = {
                path: (media, mime, file.data)
                for path, (media, mime, file) in snapshots.items()
            }
            route_functions_list.append(
                FunctionSpec(
                    name=fallback,
                    route=None,
                    entrypoint=(
                        "from chano._prerender import snapshot_app\n\n"
                        f"app = snapshot_app({payloads!r})\n"
                    ),
                    vc_config=_base_vc_config(python),
                )
            )
            for path, (media_type, _, file) in snapshots.items():
                prerender_rewrites.extend(
                    _negotiated_prerender_rules(
                        path,
                        file.path,
                        media_type,
                        fallback,
                    )
                )
        route_functions = tuple(route_functions_list)

        all_functions = (
            *route_functions,
            *queue_functions,
            *schedule_functions,
            *workflow_functions,
        )
        seen_functions: set[str] = set()
        for spec in all_functions:
            if spec.name in seen_functions:
                raise ProjectError(
                    f"duplicate function path {spec.name!r} in build plan"
                )
            seen_functions.add(spec.name)

    _check_output_collisions(
        all_functions,
        prerendered_pairs,
        base_path,
        public,
        not_found_files=not_found_files,
    )

    route_map = tuple(
        (
            route.url_path,
            prerender_static_by_route.get(
                route, bundled_functions.get(route, route.function)
            ),
        )
        for route in routes
    )

    # Plan.
    return BuildPlan(
        project_dir=project_dir,
        workspace_root=workspace_root,
        package=package,
        app_dir=app_dir,
        public_dir=public,
        output_dir=output_dir,
        config=config,
        python=python,
        platform=platform,
        functions=all_functions,
        static_files=_plan_static(
            app, base_path, (*prerender_static_files, *not_found_files)
        ),
        routes=_plan_routes(
            routes,
            base_path,
            prerender_rewrites=prerender_rewrites,
            bundled_functions=bundled_functions,
            not_found_files=not_found_files,
        ),
        schedules=schedule_entries,
        asset_manifest=asset_manifest,
        route_map=route_map,
        dependency_store=(
            Path(dependency_store).resolve() if dependency_store is not None else None
        ),
        check_imports=check_imports,
    )


def _link_distributions(
    store_dir: Path,
    vendor_dest: Path,
    distributions: tuple[str, ...],
    store: StoreIndex,
) -> None:
    """Hard-link every ``RECORD`` file and ``.dist-info`` directory for
    ``distributions`` from ``store_dir`` into ``vendor_dest``."""
    if not store_dir.is_dir():
        return
    vendor_dest.mkdir(parents=True, exist_ok=True)
    linked: set[str] = set()

    def link_file(rel: str) -> None:
        if rel in linked:
            return
        src = store_dir / rel
        if src.is_symlink():
            dest = vendor_dest / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.readlink(src), dest)
            linked.add(rel)
        elif src.is_file():
            dest = vendor_dest / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.link(src, dest)
            linked.add(rel)

    for name in distributions:
        dist = store.distributions.get(name)
        if dist is None:
            continue
        for rel in dist.files:
            link_file(rel)
        dist_info_dir = store_dir / dist.dist_info
        if dist_info_dir.is_dir():
            for root, _dirs, filenames in os.walk(dist_info_dir, followlinks=False):
                root_path = Path(root)
                for filename in filenames:
                    rel = (root_path / filename).relative_to(store_dir).as_posix()
                    link_file(rel)


def _project_module_hint(module: str | None, project_dir: Path) -> str | None:
    """Explain a failed import of a module the project itself provides, which
    no ``include`` setting can fix because it is not a distribution."""
    if not module:
        return None
    top = module.split(".", 1)[0]
    if (project_dir / f"{top}.py").is_file():
        source = f"{top}.py"
    elif (project_dir / top).is_dir():
        source = f"{top}/"
    else:
        return None
    return (
        f"`{top}` is this project's own {source}, which was not copied into "
        "the function. Functions leave out dotfiles, database files and the "
        f"root {', '.join(sorted(ROOT_IGNORE))} directories unless a route "
        "imports them with an ordinary `import` statement."
    )


def _write_function(spec: FunctionSpec, shared: Path, functions_dir: Path) -> Path:
    func_dir = functions_dir / f"{spec.name}.func"
    func_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(shared, func_dir, copy_function=os.link)
    (func_dir / ENTRYPOINT).write_text(spec.entrypoint, encoding="utf-8")
    (func_dir / ".vc-config.json").write_text(
        _dump_json(spec.vc_config, indent=2), encoding="utf-8"
    )
    if spec.prerender_config is not None:
        prerender_path = functions_dir / f"{spec.name}.prerender-config.json"
        prerender_path.write_text(
            _dump_json(spec.prerender_config, indent=2), encoding="utf-8"
        )
    return func_dir


def _run_asset_builds(config: ChanoConfig, project_dir: Path) -> None:
    """Run ``[[tool.chano.assets]]`` build hooks before prerendering and static copy."""
    for asset in config.assets:
        subprocess.run(asset.build, shell=True, cwd=project_dir, check=True)


def _write_static(plan: BuildPlan, static_dir: Path) -> None:
    """Copy ``public/`` to ``static/<base_path>/``, then write the generated
    files (whose paths already carry the prefix) over it."""
    public_dest = static_dir / _static_prefix(plan.config.base_path)
    if plan.public_dir is not None:
        shutil.copytree(
            plan.public_dir,
            public_dest,
            ignore=_ignore_path(plan.output_dir.resolve()),
        )
    else:
        public_dest.mkdir(parents=True)
    for file in plan.static_files:
        dest = static_dir / file.path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(file.data)


def _resolve_explain_target(plan: BuildPlan, explain: str) -> str:
    """Prefer an emitted function name, then match a route directory under app/."""
    names = tuple(spec.name for spec in plan.functions)
    if explain in names:
        return explain
    normalized = explain.strip().removesuffix(".func")
    if normalized in names:
        return normalized
    for spec in plan.functions:
        for route in spec.routes:
            if (
                explain.strip()
                == route.file.parent.relative_to(plan.app_dir).as_posix()
            ):
                return spec.name
    available = ", ".join(names) if names else "(none)"
    raise ProjectError(
        f"unknown function {explain!r} for --explain; available functions: {available}"
    )


def emit_build(plan: BuildPlan, *, explain: str | None = None) -> Path:
    """Write ``plan`` to its output directory and return that path."""
    explain_target = (
        _resolve_explain_target(plan, explain) if explain is not None else None
    )
    output = plan.output_dir.resolve()
    _validate_output_dir(output, plan.project_dir, plan.app_dir, plan.public_dir)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not output.is_dir():
        raise ProjectError(f"output path exists and is not a directory: {output}")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".chano-build-") as tmp:
        work = Path(tmp)
        staged = work / "output"
        staged.mkdir()
        _emit_staged(plan, staged, work, explain_target)
        previous = work / "previous"
        try:
            if output.exists():
                output.rename(previous)
            staged.rename(output)
        except BaseException:
            if previous.exists() and not output.exists():
                previous.rename(output)
            raise
    return output


def _emit_staged(
    plan: BuildPlan, output: Path, work: Path, explain_target: str | None
) -> None:
    func_dirs: list[tuple[str, Path]] = []
    explanation: FunctionExplanation | None = None
    shared = work / "shared"
    shutil.copytree(
        plan.project_dir,
        shared,
        ignore=_project_ignore(
            plan.project_dir, plan.output_dir, work, keep=_imported_root_dirs(plan)
        ),
        ignore_dangling_symlinks=True,
    )
    for module in (ENTRYPOINT_MODULE, HANDLER_MODULE):
        for name in (f"{module}.py", module):
            if (shared / name).exists():
                raise ProjectError(
                    f"project path {name!r} is reserved for a generated handler"
                )
    (shared / f"{HANDLER_MODULE}.py").write_text(TRAMPOLINE_SOURCE, encoding="utf-8")
    (shared / ASSET_MANIFEST_FILE).write_text(
        _dump_json(dict(plan.asset_manifest), indent=2), encoding="utf-8"
    )
    store_dir = work / "store"
    if plan.dependency_store is not None:
        # Copied, not used in place: functions hard-link out of the store.
        shutil.copytree(plan.dependency_store, store_dir)
    else:
        _install_dependencies(
            plan.workspace_root,
            store_dir,
            plan.python,
            plan.platform,
            plan.package,
        )
    store = index_store(store_dir)
    all_distributions = tuple(store.distributions)
    reports: list[FunctionReport] = []
    for spec in plan.functions:
        missing_required = [
            dist
            for dist in spec.required_distributions
            if dist not in store.distributions
        ]
        if missing_required:
            names = ", ".join(repr(dist) for dist in missing_required)
            raise BuildFailedError(
                f"Function {spec.name!r} requires {names} in the build "
                "dependency store.",
                hint=(
                    "Add the missing package(s) to your project dependencies "
                    "(for example `vercel-queue`, `vercel-workflow`, or "
                    "`vercel>=0.10.0`)."
                ),
            )
        func_dir = _write_function(spec, shared, output / "functions")
        vendor_dest = func_dir / VENDOR_DIR
        if plan.config.tree_shake:
            distributions = resolve_distributions(
                spec, plan.project_dir, plan.config, store
            )
            _link_distributions(store_dir, vendor_dest, distributions, store)
        else:
            distributions = all_distributions
            if store_dir.is_dir():
                shutil.copytree(
                    store_dir,
                    vendor_dest,
                    copy_function=os.link,
                    dirs_exist_ok=True,
                )
        if spec.name == explain_target:
            explanation = explain_function(spec, plan.project_dir, plan.config, store)
        func_dirs.append((spec.name, func_dir))
        reports.append(
            FunctionReport(
                name=spec.name,
                size=_dir_size(func_dir),
                distributions=distributions,
            )
        )

    _report_functions(reports, store, route_map=plan.route_map, explanation=explanation)
    if plan.check_imports:
        try:
            _check_function_imports(
                plan.platform, plan.python, plan.workspace_root, func_dirs
            )
        except ImportCheckError as exc:
            hint = _project_module_hint(exc.module, plan.project_dir)
            if hint is None:
                raise
            raise ImportCheckError(str(exc), module=exc.module, hint=hint) from exc

    _write_static(plan, output / "static")
    config_json: dict[str, object] = {"version": 3, "routes": list(plan.routes)}
    if plan.schedules:
        config_json["schedules"] = dict(plan.schedules)
    (output / "config.json").write_text(
        _dump_json(config_json, indent=2), encoding="utf-8"
    )


def build(
    project_dir: str | Path = ".",
    *,
    python: str = DEFAULT_PYTHON,
    platform: str | None = DEFAULT_PLATFORM,
    output: str | Path | None = None,
    explain: str | None = None,
    dependency_store: str | Path | None = None,
    check_imports: bool = True,
) -> Path:
    """Build ``project_dir`` into ``output`` (default ``.vercel/output``) and
    return that path.

    Pass ``platform=None`` to vendor dependencies for the current machine,
    which makes the output runnable locally (used by the tests).

    Pass ``dependency_store`` to vendor from a directory of already-installed
    distributions (the layout ``uv pip install --target`` produces) instead of
    resolving and installing the project's locked dependencies. The build then
    runs without uv, a lockfile, or network access, and vendors exactly what
    the directory holds: nothing checks it against the project's dependencies.

    Pass ``check_imports=False`` to skip the build-time import check, for
    example when the store is not meant to be importable on this machine.
    """
    return emit_build(
        plan_build(
            project_dir,
            python=python,
            platform=platform,
            output=output,
            dependency_store=dependency_store,
            check_imports=check_imports,
        ),
        explain=explain,
    )
