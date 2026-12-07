from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from chano._errors import ProjectError
from chano._manifest import MANIFEST_FILE, SNAPSHOT_DIR, SnapshotFunction
from chano.build.artifacts import StaticFile, static_prefix
from chano.build.prerender import PrerenderResult
from chano.build.routes import RoutePlan
from chano.build.spec import FunctionSpec
from chano.build.static import iter_public_files
from chano.routing import Route

BUNDLE_FUNCTION_PREFIX = "_bundles"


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


@dataclass(frozen=True)
class NameTable:
    bundles: Mapping[Path, str]
    bundled_routes: Mapping[Route, str]
    snapshot: str | None


def reserve_names(
    routes: RoutePlan,
    triggers: Sequence[FunctionSpec],
    prerender: PrerenderResult,
    *,
    app_dir: Path,
    base_path: str,
    public_dir: Path | None,
) -> NameTable:
    prefix = static_prefix(base_path)
    reserved = {
        f"{prefix}openapi.json",
        f"{prefix}docs.html",
        *(route.function for route in routes.routes),
        *(spec.name for spec in triggers),
        *(file.path for file in prerender.static_files),
    }
    if public_dir is not None:
        reserved.update(f"{prefix}{rel}" for rel, _ in iter_public_files(public_dir))
    for name in tuple(reserved):
        reserved.update(_func_parent_stems(name))

    bundles: dict[Path, str] = {}
    bundled_routes: dict[Route, str] = {}
    for bundle in routes.bundles:
        name = _bundle_function_name(app_dir, bundle.directory, base_path, reserved)
        reserved.add(name)
        reserved.update(_func_parent_stems(name))
        bundles[bundle.directory] = name
        bundled_routes.update(dict.fromkeys(bundle.members, name))
    snapshot = (
        _unused_name(f"{prefix}_prerender", reserved)
        if prerender.needs_snapshot
        else None
    )
    return NameTable(
        MappingProxyType(bundles), MappingProxyType(bundled_routes), snapshot
    )


def check_output_collisions(
    functions: Sequence[FunctionSpec],
    prerender: PrerenderResult,
    base_path: str,
    public_dir: Path | None,
    not_found_files: Sequence[StaticFile],
) -> None:
    seen: set[str] = set()
    for spec in functions:
        if spec.name in seen:
            raise ProjectError(f"duplicate function path {spec.name!r} in build plan")
        seen.add(spec.name)

    claimed: dict[str, str] = {}

    def claim(path: str, source: str) -> None:
        previous = claimed.get(path)
        if previous is not None:
            raise ProjectError(
                f"build output path {path!r} is claimed by both {previous} and {source}"
            )
        claimed[path] = source

    prefix = static_prefix(base_path)
    claim(f"/{prefix}openapi.json", "generated OpenAPI schema")
    claim(f"/{prefix}docs.html", "generated API docs")
    if not_found_files:
        claim(f"/{prefix}404", "generated not-found page")
        for file in not_found_files:
            claim(f"/{file.path}", "generated not-found page")

    if public_dir is not None and public_dir.is_dir():
        for rel, entry_path in iter_public_files(public_dir):
            claim(f"/{prefix}{rel}", str(entry_path))

    for spec in functions:
        source = (
            str(spec.source_file)
            if spec.source_file is not None
            else f"function {spec.name!r}"
        )
        claim(f"/{spec.name}", source)
        for member in spec.routes:
            if member.function != spec.name:
                claim(f"/{member.function}", str(member.file))

    for page in prerender.rendered:
        static_file, route, has_function = (
            page.file,
            page.target.route,
            page.target.has_function,
        )
        static_url_path = f"/{static_file.path}"
        source = f"{route.file} (prerendered)"
        claim(static_url_path, source)
        if not has_function and route.url_path != static_url_path:
            claim(route.url_path, source)


def check_function_file_collisions(
    project_dir: Path, functions: Sequence[FunctionSpec]
) -> None:
    reserved = [MANIFEST_FILE] if functions else []
    if any(isinstance(spec.manifest, SnapshotFunction) for spec in functions):
        reserved.append(SNAPSHOT_DIR)
    for name in reserved:
        if (project_dir / name).exists(follow_symlinks=False):
            raise ProjectError(
                f"project path {name!r} is reserved for function build data"
            )
