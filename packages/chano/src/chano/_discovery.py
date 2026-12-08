from __future__ import annotations

import keyword
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from chano._boundary import Boundary
from chano._errors import ProjectError, ProjectNotFoundError, ProjectTypeError
from chano._loader import (
    ensure_project_root_on_path,
    load_module,
    validate_app_dir_name,
)
from chano._paths import SegmentSpec, parse_boundary_segment

_BOUNDARY_FILE = "boundary.py"


def is_ignored_app_path(rel_parent_parts: tuple[str, ...]) -> bool:
    """Return True if any directory component is ``.``-prefixed or ``__pycache__``."""
    return any(
        part.startswith(".") or part == "__pycache__" for part in rel_parent_parts
    )


@dataclass
class AppDiscoveryCache:
    """Per-operation cache of directory listings, discovered files, and
    validated boundaries for one resolved ``app_dir``.

    Created fresh per discovery, ``create_app``, or ``plan_build`` call —
    never shared globally across calls.
    """

    app_dir: Path
    dir_entries: dict[Path, tuple[tuple[str, bool, bool], ...]] = field(
        default_factory=dict
    )
    boundary_segments: dict[Path, str | None] = field(default_factory=dict)
    files_by_name: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    boundaries_validated: bool = False
    scanned_tree: bool = False

    def scan_tree(self) -> None:
        if self.scanned_tree:
            return
        by_name: dict[str, list[Path]] = {}
        stack: list[Path] = [self.app_dir]
        while stack:
            current = stack.pop()
            entries: list[tuple[str, bool, bool]] = []
            subdirs: list[Path] = []
            try:
                with os.scandir(current) as it:
                    raw_entries = sorted(it, key=lambda e: e.name)
            except OSError:
                raw_entries = []
            for entry in raw_entries:
                name = entry.name
                if name.startswith(".") or name == "__pycache__":
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=True)
                    is_file = False if is_dir else entry.is_file(follow_symlinks=True)
                except OSError:
                    continue
                entries.append((name, is_dir, is_file))
                if is_dir:
                    try:
                        recurse = not entry.is_symlink()
                    except OSError:
                        recurse = False
                    if recurse:
                        subdirs.append(current / name)
                elif is_file and name.endswith(".py"):
                    by_name.setdefault(name, []).append(current / name)
            self.dir_entries[current] = tuple(entries)
            stack.extend(reversed(subdirs))
        for name, paths in by_name.items():
            paths.sort()
            self.files_by_name[name] = tuple(paths)
        self.scanned_tree = True

    def find_files(self, filename: str) -> tuple[Path, ...]:
        self.scan_tree()
        if filename.endswith(".py"):
            return self.files_by_name.get(filename, ())
        return tuple(sorted(self.app_dir.rglob(filename)))

    def list_dir(self, directory: Path) -> tuple[tuple[str, bool, bool], ...]:
        cached = self.dir_entries.get(directory)
        if cached is not None:
            return cached
        entries: list[tuple[str, bool, bool]] = []
        try:
            with os.scandir(directory) as it:
                raw_entries = sorted(it, key=lambda e: e.name)
        except OSError:
            raw_entries = []
        for entry in raw_entries:
            name = entry.name
            if name.startswith(".") or name == "__pycache__":
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=True)
                is_file = False if is_dir else entry.is_file(follow_symlinks=True)
            except OSError:
                continue
            entries.append((name, is_dir, is_file))
        result = tuple(entries)
        self.dir_entries[directory] = result
        return result


def _list_dir_entries(
    directory: Path,
    cache: AppDiscoveryCache | None = None,
) -> tuple[tuple[str, bool, bool], ...]:
    if cache is not None:
        return cache.list_dir(directory)
    return AppDiscoveryCache(directory).list_dir(directory)


def check_module_dir_collisions(
    app_dir: Path,
    file: Path,
    *,
    cache: AppDiscoveryCache | None = None,
) -> None:
    """Reject a discovered path when any ancestor directory ``x/`` has an
    exact or NFKC-equivalent sibling directory or ``.py`` module, or when
    ``file`` collides with an exact or NFKC-equivalent sibling regular package
    or ``.py`` module."""
    rel = file.relative_to(app_dir)
    current = app_dir
    for part in rel.parent.parts:
        parent = current
        current = parent / part
        norm_part = unicodedata.normalize("NFKC", part)
        for name, is_dir, is_file in _list_dir_entries(parent, cache):
            if is_dir:
                if name != part and unicodedata.normalize("NFKC", name) == norm_part:
                    raise ProjectError(
                        f"NFKC-colliding sibling directories: both {current} and "
                        f"{parent / name} normalize to Python module name "
                        f"{norm_part!r} on discovered path {file}"
                    )
            elif is_file and name.endswith(".py"):
                stem = name[:-3]
                if unicodedata.normalize("NFKC", stem) == norm_part:
                    raise ProjectError(
                        f"module/directory collision: both {parent / name} and "
                        f"{current} exist on discovered path {file}"
                    )

    file_norm_stem = unicodedata.normalize("NFKC", file.stem)
    for name, is_dir, is_file in _list_dir_entries(file.parent, cache):
        if is_dir and unicodedata.normalize("NFKC", name) == file_norm_stem:
            sibling_dir = file.parent / name
            if (sibling_dir / "__init__.py").is_file():
                raise ProjectError(
                    f"module/directory collision: both {file} and {sibling_dir} "
                    f"exist on discovered path {file}"
                )
        elif (
            is_file
            and name.endswith(".py")
            and name != file.name
            and unicodedata.normalize("NFKC", name[:-3]) == file_norm_stem
        ):
            raise ProjectError(
                f"NFKC-colliding sibling modules: both {file} and "
                f"{file.parent / name} normalize to Python module name "
                f"{file_norm_stem!r}"
            )


def classify_directory_name(
    dir_name: str, *, context: Path | None = None
) -> SegmentSpec:
    """Classify one directory under ``app/`` per the valid Python module rules."""
    where = f" in {context}" if context is not None else ""
    if not dir_name.isidentifier():
        raise ProjectError(
            f"invalid directory name {dir_name!r}{where}: every directory under "
            "app/ must be a valid Python identifier. Use '_name' for route "
            "groups, 'name_' for dynamic segments, 'name__' for catch-all "
            "segments, or Boundary(segment=...) for literals like hyphens and dots."
        )
    if keyword.iskeyword(dir_name):
        raise ProjectError(
            f"invalid directory name {dir_name!r}{where}: Python keywords cannot "
            "be directory names; rename the folder and declare "
            f"Boundary(segment={dir_name!r}) or Boundary(segment='{{{dir_name}_id}}')"
        )
    if dir_name == "_" or dir_name.startswith("__"):
        raise ProjectError(
            f"invalid directory name {dir_name!r}{where}: '_' and '__'-prefixed "
            "directories are not allowed"
        )
    if dir_name.startswith("_") and dir_name.endswith("_"):
        raise ProjectError(
            f"invalid directory name {dir_name!r}{where}: directory cannot "
            "combine leading and trailing underscore markers"
        )
    if dir_name.endswith("___"):
        raise ProjectError(
            f"invalid directory name {dir_name!r}{where}: three or more trailing "
            "underscores are not allowed"
        )
    if dir_name.startswith("_"):
        inner = dir_name[1:]
        if keyword.iskeyword(inner):
            raise ProjectError(
                f"invalid directory name {dir_name!r}{where}: route group name "
                f"{inner!r} is a Python keyword; rename the folder"
            )
        if not inner.isidentifier() or inner.startswith("_") or inner.endswith("_"):
            raise ProjectError(
                f"invalid directory name {dir_name!r}{where}: route group name "
                f"{inner!r} must be a valid Python identifier without leading "
                "or trailing underscores"
            )
        return SegmentSpec("group", None, None, None, None)
    if dir_name.endswith("__"):
        inner = dir_name[:-2]
        norm_inner = unicodedata.normalize("NFKC", inner)
        if keyword.iskeyword(inner) or keyword.iskeyword(norm_inner):
            raise ProjectError(
                f"invalid directory name {dir_name!r}{where}: catch-all parameter "
                f"{inner!r} is a Python keyword; rename the folder and declare "
                f"Boundary(segment='{{{norm_inner}_id:path}}') or "
                f"Boundary(segment={norm_inner!r})"
            )
        if not inner.isidentifier() or inner.startswith("_") or inner.endswith("_"):
            raise ProjectError(
                f"invalid directory name {dir_name!r}{where}: catch-all name "
                f"{inner!r} must be a valid Python identifier without leading "
                "or trailing underscores"
            )
        return SegmentSpec(
            kind="catchall",
            url_segment=f"{{{norm_inner}:path}}",
            regex="(.+)",
            rank=2,
            function_segment=f"[...{norm_inner}]",
            param_name=norm_inner,
        )
    if dir_name.endswith("_"):
        inner = dir_name[:-1]
        norm_inner = unicodedata.normalize("NFKC", inner)
        if keyword.iskeyword(inner) or keyword.iskeyword(norm_inner):
            raise ProjectError(
                f"invalid directory name {dir_name!r}{where}: parameter name "
                f"{inner!r} is a Python keyword; rename the folder and declare "
                f"Boundary(segment={norm_inner!r}) or "
                f"Boundary(segment='{{{norm_inner}_id}}')"
            )
        if not inner.isidentifier() or inner.startswith("_") or inner.endswith("_"):
            raise ProjectError(
                f"invalid directory name {dir_name!r}{where}: parameter name "
                f"{inner!r} must be a valid Python identifier without leading "
                "or trailing underscores"
            )
        return SegmentSpec(
            kind="dynamic",
            url_segment=f"{{{norm_inner}}}",
            regex="([^/]+)",
            rank=1,
            function_segment=f"[{norm_inner}]",
            param_name=norm_inner,
        )
    return SegmentSpec(
        kind="literal",
        url_segment=dir_name,
        regex=re.escape(dir_name),
        rank=0,
        function_segment=dir_name,
    )


def read_boundary_segment(
    app_dir: Path,
    directory: Path,
    cache: dict[Path, str | None] | None = None,
    *,
    discovery_cache: AppDiscoveryCache | None = None,
) -> str | None:
    """Import ``directory / 'boundary.py'`` (if present) and return its
    declared ``Boundary.segment``."""
    if cache is None and discovery_cache is not None:
        cache = discovery_cache.boundary_segments
    if cache is not None and directory in cache:
        return cache[directory]
    boundary_file = directory / _BOUNDARY_FILE
    if not boundary_file.is_file():
        if cache is not None:
            cache[directory] = None
        return None
    check_module_dir_collisions(app_dir, boundary_file, cache=discovery_cache)
    module = load_module(boundary_file, app_dir=app_dir)

    boundary = getattr(module, "boundary", None)
    if not isinstance(boundary, Boundary):
        raise ProjectTypeError(
            f"invalid `boundary` in {module.__file__}: expected a Boundary, "
            f"got {boundary!r}"
        )
    segment = boundary.segment
    if cache is not None:
        cache[directory] = segment
    return segment


def resolve_directory_segment(
    app_dir: Path,
    directory: Path,
    *,
    boundary_segment: str | None,
) -> SegmentSpec:
    """Resolve one non-root directory under ``app_dir``, checking agreement
    with any ``Boundary(segment=...)`` declared in that directory."""
    classified = classify_directory_name(directory.name, context=directory)
    if boundary_segment is None:
        return classified
    declared = parse_boundary_segment(boundary_segment)
    if classified.kind == "literal":
        return declared
    boundary_file = directory / _BOUNDARY_FILE
    if classified.kind == "group":
        raise ProjectError(
            f"invalid `segment` in {boundary_file}: route group directory "
            f"{directory.name!r} has no URL segment, but boundary declared "
            f"{boundary_segment!r}"
        )
    if classified.url_segment != declared.url_segment:
        raise ProjectError(
            f"conflicting `segment` in {boundary_file}: directory "
            f"{directory.name!r} implies segment {classified.url_segment!r}, "
            f"but boundary declared {boundary_segment!r}"
        )
    return declared


def validate_root_boundary_segment(
    app_dir: Path, *, boundary_segment: str | None
) -> None:
    """Reject ``Boundary(segment=...)`` on the root ``app/`` directory."""
    if boundary_segment is not None:
        raise ProjectError(
            f"invalid `segment` {boundary_segment!r} in {app_dir / _BOUNDARY_FILE}: "
            f"root app directory {app_dir.name!r} cannot declare a segment "
            "(use `base_path` in [tool.chano])"
        )


def validate_boundary_files(
    app_dir: Path,
    boundary_cache: dict[Path, str | None],
    *,
    discovery_cache: AppDiscoveryCache | None = None,
) -> None:
    """Validate every ``boundary.py`` under ``app_dir`` (ignoring ``.``-prefixed
    directories and ``__pycache__``): directory names, module/directory
    collisions, and ``Boundary(segment=...)`` grammar and agreement."""
    if discovery_cache is not None and discovery_cache.boundaries_validated:
        return
    boundary_files = (
        discovery_cache.find_files(_BOUNDARY_FILE)
        if discovery_cache is not None
        else tuple(sorted(app_dir.rglob(_BOUNDARY_FILE)))
    )
    for boundary_file in boundary_files:
        parts = boundary_file.parent.relative_to(app_dir).parts
        if is_ignored_app_path(parts):
            continue
        check_module_dir_collisions(app_dir, boundary_file, cache=discovery_cache)
        current = app_dir
        for part in parts:
            current = current / part
            classify_directory_name(part, context=current)
        validate_root_boundary_segment(
            app_dir,
            boundary_segment=read_boundary_segment(
                app_dir, app_dir, boundary_cache, discovery_cache=discovery_cache
            ),
        )
        current = app_dir
        for part in parts:
            current = current / part
            resolve_directory_segment(
                app_dir,
                current,
                boundary_segment=read_boundary_segment(
                    app_dir, current, boundary_cache, discovery_cache=discovery_cache
                ),
            )
    if discovery_cache is not None:
        discovery_cache.boundaries_validated = True


def resolve_app_relpath(app_dir: Path, rel: str) -> tuple[Path, PurePosixPath]:
    """Resolve a POSIX path relative to ``app_dir``, rejecting absolute or
    escaping paths."""
    if not rel:
        raise ProjectError(
            f"resolved path {rel!r} must be a relative POSIX path under {app_dir}"
        )
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ProjectError(
            f"resolved path {rel!r} must be a relative POSIX path under {app_dir}"
        )
    return app_dir.joinpath(*pure.parts), pure


def discover_app_files(
    app_dir: str | Path,
    filename: str,
    *,
    label: str,
    _cache: AppDiscoveryCache | None = None,
) -> list[tuple[str, Path]]:
    app_path = Path(app_dir).resolve()
    if not app_path.is_dir():
        raise ProjectNotFoundError(f"app directory not found: {app_path}")
    validate_app_dir_name(app_path)
    ensure_project_root_on_path(app_path)

    cache = _cache if _cache is not None else AppDiscoveryCache(app_path)
    boundary_cache = cache.boundary_segments
    validate_boundary_files(app_path, boundary_cache, discovery_cache=cache)
    root_checked = False
    discovered: list[tuple[str, Path]] = []
    for file in cache.find_files(filename):
        parts = file.parent.relative_to(app_path).parts
        if is_ignored_app_path(parts):
            continue
        check_module_dir_collisions(app_path, file, cache=cache)
        current = app_path
        for part in parts:
            current = current / part
            classify_directory_name(part, context=current)
        if not root_checked:
            validate_root_boundary_segment(
                app_path,
                boundary_segment=read_boundary_segment(
                    app_path, app_path, boundary_cache, discovery_cache=cache
                ),
            )
            root_checked = True
        name_parts: list[str] = []
        current = app_path
        for part in parts:
            current = current / part
            spec = resolve_directory_segment(
                app_path,
                current,
                boundary_segment=read_boundary_segment(
                    app_path, current, boundary_cache, discovery_cache=cache
                ),
            )
            if spec.kind == "group":
                continue
            if spec.kind in ("dynamic", "catchall"):
                kind_label = "catch-all" if spec.kind == "catchall" else "dynamic"
                raise ProjectError(
                    f"invalid {label} path {file}: {filename} cannot live inside "
                    f"{kind_label} segment {part!r}"
                )
            name_parts.append(part)
        name = "/".join(name_parts) or "index"
        discovered.append((name, file))
    return sorted(discovered, key=lambda item: (item[0], item[1]))
