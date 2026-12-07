from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from chano._discovery import AppDiscoveryCache
from chano._errors import ProjectError
from chano.build.artifacts import StaticFile
from chano.build.bundles import (
    BundleGroup,
    BundleMember,
    group_bundles,
    resolve_route_bundle,
)
from chano.build.prerender import PrerenderTarget
from chano.build.static import not_found_routes
from chano.module_config import Prerender, Revalidate, RouteConfig
from chano.representations import Representation, declared_representations
from chano.routing import HTTP_METHODS, Route, _read_route_config, discover_routes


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
) -> Representation[Any] | None:
    """Ensure a cached route declares at most one representation on GET/HEAD.

    When both ``GET`` and ``HEAD`` are defined, they must agree on the same
    representation. Returns the single ``Representation`` for ``GET``,
    or ``None`` when ``GET`` returns raw ``Response`` subclasses (opting out
    of selection).
    """
    method_reps: dict[str, tuple[Representation[Any], ...]] = {}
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


@dataclass(frozen=True)
class RouteFunction:
    route: Route
    config: RouteConfig


@dataclass(frozen=True)
class RoutePlan:
    routes: tuple[Route, ...]
    functions: tuple[RouteFunction, ...]
    bundles: tuple[BundleGroup, ...]
    prerenders: tuple[PrerenderTarget, ...]


def classify(
    app_dir: Path, base_path: str, discovery_cache: AppDiscoveryCache
) -> RoutePlan:
    routes = tuple(discover_routes(app_dir, base_path, _cache=discovery_cache))
    functions: list[RouteFunction] = []
    bundle_members: list[BundleMember] = []
    prerenders: list[PrerenderTarget] = []
    for route in routes:
        module = route.load()
        config = _read_route_config(module, route.file)
        cache = config.cache
        if isinstance(cache, Prerender):
            if route.pattern is not None or not callable(getattr(module, "GET", None)):
                raise ProjectError(
                    f"Prerender in {route.file} requires a static route "
                    "with a GET handler"
                )
            rep = _check_cached_representations(module, route, kind="Prerender")
            has_function = not _is_get_only_route(module)
            prerenders.append(
                PrerenderTarget(route, has_function, rep.media_type if rep else None)
            )
            if not has_function:
                continue
        elif isinstance(cache, Revalidate):
            _check_cached_representations(module, route, kind="Revalidate")

        bundle = (
            None
            if config.isolate or isinstance(cache, Revalidate)
            else resolve_route_bundle(route)
        )
        if bundle is None:
            functions.append(RouteFunction(route, config))
            continue
        settings = ", ".join(
            f"`{name}`"
            for name in ("max_duration", "memory", "regions")
            if getattr(config, name) is not None
        )
        if settings:
            raise ProjectError(
                f"bundled route {route.file} cannot set {settings} at "
                "the route level; move the setting to `Bundle(...)` on the "
                "enclosing boundary or use `RouteConfig(isolate=True)`"
            )
        directory, bundle_config = bundle
        bundle_members.append(
            BundleMember(route, directory, bundle_config, config.include)
        )
    return RoutePlan(
        routes, tuple(functions), group_bundles(bundle_members), tuple(prerenders)
    )


def plan_routes(
    routes: Sequence[Route],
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
        *not_found_routes(not_found_files, base_path),
    )
