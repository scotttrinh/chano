from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from chano._loader import load_module
from chano.app import Bundle
from chano.routing import BOUNDARY_FILE, Route, load_segment_boundaries


@dataclass(frozen=True)
class BundleMember:
    route: Route
    directory: Path
    config: Bundle
    include: tuple[str, ...]


@dataclass(frozen=True)
class BundleGroup:
    directory: Path
    config: Bundle
    members: tuple[Route, ...]
    include: tuple[str, ...]


def group_bundles(members: Iterable[BundleMember]) -> tuple[BundleGroup, ...]:
    groups: dict[Path, list[BundleMember]] = {}
    for member in members:
        groups.setdefault(member.directory, []).append(member)
    return tuple(
        BundleGroup(
            directory,
            entries[0].config,
            tuple(entry.route for entry in entries),
            tuple(dist for entry in entries for dist in entry.include),
        )
        for directory, entries in groups.items()
    )


def resolve_route_bundle(route: Route) -> tuple[Path, Bundle] | None:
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
