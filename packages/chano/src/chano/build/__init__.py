"""Plan and emit a Vercel Build Output API (v3) directory for a Chano project."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from chano._discovery import AppDiscoveryCache
from chano._multipart import MULTIPART
from chano._vendor import (
    DEFAULT_PLATFORM,
    DEFAULT_PYTHON,
    RuntimePin,
    resolve_runtime_pins,
)
from chano.app import Chano
from chano.build.artifacts import StaticFile
from chano.build.emit import emit_build
from chano.build.entrypoints import HANDLER_MODULE, plan_bundle_function, plan_function
from chano.build.layout import OUTPUT_DIR, ProjectLayout, resolve_layout
from chano.build.names import (
    BUNDLE_FUNCTION_PREFIX,
    NameTable,
    check_output_collisions,
    reserve_names,
)
from chano.build.payload import PayloadFile, plan_payload
from chano.build.prerender import PrerenderResult, plan_snapshot, run_prerenders
from chano.build.routes import RoutePlan, classify, plan_routes
from chano.build.spec import FunctionSpec
from chano.build.static import AssetPlan, plan_assets, plan_not_found, plan_static
from chano.build.triggers import TriggerPlan, plan_triggers
from chano.config import ChanoConfig
from chano.responses import _asset_manifest_scope
from chano.routing import _assemble_app

__all__ = [
    "BUNDLE_FUNCTION_PREFIX",
    "DEFAULT_PLATFORM",
    "DEFAULT_PYTHON",
    "HANDLER_MODULE",
    "OUTPUT_DIR",
    "BuildPlan",
    "FunctionSpec",
    "ProjectLayout",
    "StaticFile",
    "PayloadFile",
    "build",
    "emit_build",
    "plan_build",
]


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
    payload: tuple[PayloadFile, ...]
    """The file decisions shared by all functions, ordered by project-relative path."""
    runtime_pins: tuple[RuntimePin, ...]
    """Exact Vercel runtime pins to install, empty when using a supplied store."""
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


@dataclass(frozen=True)
class _BuildTarget:
    python: str
    platform: str | None
    dependency_store: Path | None
    check_imports: bool


def plan_build(
    project_dir: str | Path = ".",
    *,
    app_dir: str | Path | None = None,
    public_dir: str | Path | None = None,
    python: str = DEFAULT_PYTHON,
    platform: str | None = DEFAULT_PLATFORM,
    output: str | Path | None = None,
    dependency_store: str | Path | None = None,
    check_imports: bool = True,
    asset_stdout: int | None = None,
) -> BuildPlan:
    """Discover routes and plan the build without touching its output directory.

    Directory overrides, the dependency store, and the import check are
    described on ``build``. Route imports and asset hooks run during planning;
    ``payload`` lists the file decisions that ``emit_build`` will use.
    """
    layout, config = resolve_layout(
        project_dir,
        python=python,
        app_dir=app_dir,
        public_dir=public_dir,
        output=output,
    )
    assets = plan_assets(
        layout, config, require_public=public_dir is not None, stdout=asset_stdout
    )
    discovery = AppDiscoveryCache(layout.app_dir)
    base_path = config.base_path
    with _asset_manifest_scope(dict(assets.manifest)):
        routes = classify(layout.app_dir, base_path, discovery)
        triggers = plan_triggers(layout, config.workflows, python, discovery)
        app = _assemble_app(
            layout.app_dir,
            config=config,
            routes=routes.routes,
            queues=triggers.queues,
            schedules=triggers.schedules,
            base_path=base_path,
        )
        not_found = plan_not_found(app, base_path)
        prerender = run_prerenders(app, routes.prerenders, base_path)

    names = reserve_names(
        routes,
        triggers.functions,
        prerender,
        app_dir=layout.app_dir,
        base_path=base_path,
        public_dir=assets.public_dir,
    )
    target = _BuildTarget(
        python,
        platform,
        Path(dependency_store).resolve() if dependency_store is not None else None,
        check_imports,
    )
    plan = _assemble_plan(
        layout,
        config,
        target,
        assets,
        routes,
        triggers,
        app,
        prerender,
        not_found,
        names,
    )
    check_output_collisions(
        plan.functions, prerender, base_path, assets.public_dir, not_found
    )
    return plan


def _assemble_plan(
    layout: ProjectLayout,
    config: ChanoConfig,
    target: _BuildTarget,
    assets: AssetPlan,
    routes: RoutePlan,
    triggers: TriggerPlan,
    app: Chano,
    prerender: PrerenderResult,
    not_found: tuple[StaticFile, ...],
    names: NameTable,
) -> BuildPlan:
    functions = _assemble_functions(layout, config, routes, names, target.python)
    multipart_paths = {
        path
        for path, _, endpoints in app.routes
        if any(MULTIPART in endpoint.decoders for endpoint in endpoints.values())
    }
    functions = tuple(
        replace(
            spec,
            required_distributions=(*spec.required_distributions, "python-multipart"),
        )
        if any(route.url_path in multipart_paths for route in spec.routes)
        else spec
        for spec in functions
    )
    if names.snapshot is not None:
        functions = (
            *functions,
            plan_snapshot(names.snapshot, prerender, target.python),
        )
    static_by_route = {
        page.target.route: f"static/{page.file.path}"
        for page in prerender.rendered
        if not page.target.has_function
    }
    functions = (*functions, *triggers.functions)
    return BuildPlan(
        project_dir=layout.project_dir,
        workspace_root=layout.workspace_root,
        package=layout.package,
        app_dir=layout.app_dir,
        public_dir=assets.public_dir,
        output_dir=layout.output_dir,
        config=config,
        python=target.python,
        platform=target.platform,
        functions=functions,
        payload=plan_payload(
            layout.project_dir,
            layout.app_dir,
            assets.public_dir,
            layout.output_dir,
            functions,
            config.exclude,
        ),
        runtime_pins=(
            resolve_runtime_pins(layout.workspace_root)
            if target.dependency_store is None
            else ()
        ),
        static_files=plan_static(
            app, config.base_path, (*prerender.static_files, *not_found)
        ),
        routes=plan_routes(
            routes.routes,
            config.base_path,
            prerender_rewrites=prerender.rewrites(names.snapshot),
            bundled_functions=names.bundled_routes,
            not_found_files=not_found,
        ),
        schedules=triggers.schedules_config,
        asset_manifest=assets.manifest,
        route_map=tuple(
            (
                route.url_path,
                static_by_route.get(
                    route, names.bundled_routes.get(route, route.function)
                ),
            )
            for route in routes.routes
        ),
        dependency_store=target.dependency_store,
        check_imports=target.check_imports,
    )


def _assemble_functions(
    layout: ProjectLayout,
    config: ChanoConfig,
    routes: RoutePlan,
    names: NameTable,
    python: str,
) -> tuple[FunctionSpec, ...]:
    standalone = {function.route: function for function in routes.functions}
    bundles = {bundle.members[0]: bundle for bundle in routes.bundles}
    functions: list[FunctionSpec] = []
    for route in routes.routes:
        if (function := standalone.get(route)) is not None:
            functions.append(
                plan_function(
                    route,
                    python,
                    config.base_path,
                    function.config,
                    layout.app_path,
                )
            )
        elif (bundle := bundles.get(route)) is not None:
            functions.append(
                plan_bundle_function(
                    names.bundles[bundle.directory],
                    bundle.directory,
                    bundle.config,
                    bundle.members,
                    bundle.include,
                    python,
                    config.base_path,
                    layout.app_path,
                )
            )
    return tuple(functions)


def build(
    project_dir: str | Path = ".",
    *,
    app_dir: str | Path | None = None,
    public_dir: str | Path | None = None,
    python: str = DEFAULT_PYTHON,
    platform: str | None = DEFAULT_PLATFORM,
    output: str | Path | None = None,
    explain: str | None = None,
    dependency_store: str | Path | None = None,
    check_imports: bool = True,
) -> Path:
    """Build ``project_dir`` into ``output`` (default ``.vercel/output``) and
    return that path.

    ``app_dir`` and ``public_dir`` are relative to ``project_dir`` unless
    absolute. The app must be inside the project (default ``app/``). An
    explicit public directory must exist after any asset hooks; an absent
    default ``public/`` directory is allowed.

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
            app_dir=app_dir,
            public_dir=public_dir,
            python=python,
            platform=platform,
            output=output,
            dependency_store=dependency_store,
            check_imports=check_imports,
        ),
        explain=explain,
    )
