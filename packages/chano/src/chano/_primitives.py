from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import keyword
import os
import re
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any, Literal

from chano._durations import _SettingError
from chano._errors import ProjectError, ProjectNotFoundError, ProjectTypeError
from chano.params import is_generator_callable
from chano.requests import Message, Receive, Request, Scope, Send

SegmentKind = Literal["group", "literal", "dynamic", "catchall"]

_LITERAL_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_BOUNDARY_FILE = "boundary.py"


@dataclass(frozen=True)
class SegmentSpec:
    """Resolved routing meaning of one directory or ``Boundary(segment=...)``."""

    kind: SegmentKind
    url_segment: str | None
    regex: str | None
    rank: int | None
    function_segment: str | None
    param_name: str | None = None


def parse_boundary_segment(segment: object) -> SegmentSpec:
    """Validate and parse ``Boundary(segment=...)``."""
    if not isinstance(segment, str):
        raise ProjectTypeError(
            f"invalid `segment` in Boundary: expected str or None, got {segment!r}"
        )
    if "{" in segment or "}" in segment:
        if (
            not segment.startswith("{")
            or not segment.endswith("}")
            or "{" in segment[1:-1]
            or "}" in segment[1:-1]
        ):
            raise ProjectError(
                f"invalid `segment` {segment!r}: partial-segment templates are "
                "not supported; use '{param}', '{param:path}', or a literal segment"
            )
        inner = segment[1:-1]
        if inner.endswith(":path"):
            param = inner[:-5]
            if not _is_valid_module_part(param):
                raise ProjectError(
                    f"invalid `segment` {segment!r}: parameter name {param!r} "
                    "must be a valid non-keyword Python identifier"
                )
            norm_param = unicodedata.normalize("NFKC", param)
            return SegmentSpec(
                kind="catchall",
                url_segment=f"{{{norm_param}:path}}",
                regex="(.+)",
                rank=2,
                function_segment=f"[...{norm_param}]",
                param_name=norm_param,
            )
        if ":" in inner:
            raise ProjectError(
                f"invalid `segment` {segment!r}: unsupported converter; "
                "only '{param}' and '{param:path}' are supported"
            )
        param = inner
        if not _is_valid_module_part(param):
            raise ProjectError(
                f"invalid `segment` {segment!r}: parameter name {param!r} "
                "must be a valid non-keyword Python identifier"
            )
        norm_param = unicodedata.normalize("NFKC", param)
        return SegmentSpec(
            kind="dynamic",
            url_segment=f"{{{norm_param}}}",
            regex="([^/]+)",
            rank=1,
            function_segment=f"[{norm_param}]",
            param_name=norm_param,
        )

    if segment in (".", "..") or not _LITERAL_SEGMENT_RE.fullmatch(segment):
        raise ProjectError(
            f"invalid `segment` {segment!r}: literal segments must match "
            "[A-Za-z0-9._~-]+ and must not be '.' or '..'"
        )
    return SegmentSpec(
        kind="literal",
        url_segment=segment,
        regex=re.escape(segment),
        rank=0,
        function_segment=segment,
    )


def validate_app_dir_name(app_dir: Path) -> None:
    """Require ``app_dir.name`` to be a valid non-keyword Python identifier."""
    if not _is_valid_module_part(app_dir.name):
        raise ProjectError(
            f"invalid app directory name {app_dir.name!r} ({app_dir}): "
            "app directory name must be a valid non-keyword Python identifier"
        )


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
    from chano.app import Boundary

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


def ensure_project_root_on_path(app_dir: Path) -> None:
    """Ensure ``app_dir.parent`` is on ``sys.path`` so app modules can import
    sibling project packages."""
    project_root = str(app_dir.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)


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


def _is_valid_module_part(part: str) -> bool:
    return (
        part.isidentifier()
        and not keyword.iskeyword(part)
        and not keyword.iskeyword(unicodedata.normalize("NFKC", part))
    )


def _load_flat_module(path: Path) -> ModuleType:
    digest = hashlib.sha1(str(path).encode()).hexdigest()[:12]
    name = f"chano_routes._{digest}"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _package_matches_dir(module: ModuleType | None, directory: Path) -> bool:
    if module is None:
        return False
    raw_path = getattr(module, "__path__", None)
    if raw_path is None:
        return False
    try:
        entries = list(raw_path)
    except TypeError:
        return False
    return len(entries) == 1 and Path(entries[0]).resolve() == directory.resolve()


def _module_matches_file(module: ModuleType | None, file: Path) -> bool:
    if module is None:
        return False
    raw_file = getattr(module, "__file__", None)
    if not isinstance(raw_file, str):
        return False
    return Path(raw_file).resolve() == file.resolve()


def _module_location(module: ModuleType) -> object:
    raw_file = getattr(module, "__file__", None)
    if raw_file is not None:
        return raw_file
    raw_path = getattr(module, "__path__", None)
    if raw_path is not None:
        try:
            return list(raw_path)
        except TypeError:
            pass
    return module


def _evict_package(pkg_name: str) -> None:
    prefix = f"{pkg_name}."
    for key in [k for k in sys.modules if k == pkg_name or k.startswith(prefix)]:
        sys.modules.pop(key, None)


def _register_package_module(pkg_name: str, directory: Path) -> ModuleType:
    init_file = directory / "__init__.py"
    if init_file.is_file():
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            init_file,
            submodule_search_locations=[str(directory)],
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            _evict_package(pkg_name)
            raise
    else:
        spec = importlib.machinery.ModuleSpec(pkg_name, None, is_package=True)
        spec.submodule_search_locations = [str(directory)]
        module = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = module
    return module


def _ensure_app_package(pkg_name: str, app_dir: Path) -> None:
    if _package_matches_dir(sys.modules.get(pkg_name), app_dir):
        return
    _evict_package(pkg_name)
    importlib.invalidate_caches()
    _register_package_module(pkg_name, app_dir)


def _ensure_subpackage_chain(
    root_pkg: str, app_dir: Path, raw_parent_parts: tuple[str, ...]
) -> tuple[str, ...]:
    """Ensure intermediate packages under ``root_pkg`` match their expected
    directories and bind any non-NFKC intermediate directories in
    ``sys.modules`` under their NFKC-normalized package names so Python
    ``import`` statements and ``importlib.import_module`` share the same
    module objects."""
    parent_name = root_pkg
    current_dir = app_dir
    norm_parts: list[str] = []
    for raw_part in raw_parent_parts:
        parent_dir = current_dir
        current_dir = current_dir / raw_part
        norm_part = unicodedata.normalize("NFKC", raw_part)
        sub_name = f"{parent_name}.{norm_part}"
        existing = sys.modules.get(sub_name)
        if existing is not None:
            if not _package_matches_dir(existing, current_dir):
                raise ProjectError(
                    f"module/directory collision for package {sub_name!r}: "
                    f"already loaded from {_module_location(existing)!r}, "
                    f"cannot also load from {current_dir}"
                )
        elif raw_part != norm_part:
            importlib.invalidate_caches()
            parent_mod = importlib.import_module(parent_name)
            if not _package_matches_dir(parent_mod, parent_dir):
                raise ProjectError(
                    f"module/directory collision for package {parent_name!r}: "
                    f"loaded from {_module_location(parent_mod)!r}, "
                    f"expected {parent_dir}"
                )
            sub_mod = _register_package_module(sub_name, current_dir)
            setattr(parent_mod, norm_part, sub_mod)
        parent_name = sub_name
        norm_parts.append(norm_part)
    return tuple(norm_parts)


def load_module(path: Path, *, app_dir: Path | None = None) -> ModuleType:
    """Import a route, boundary, queue, or schedule file under its real
    package name (``<app_dir.name>.<dotted relative path>``) so relative
    imports resolve and tests share module identity with the running app.

    When ``app_dir`` is ``None``, falls back to flat hashed loading
    (``chano_routes._<sha1>``) with no relative imports. A failed import
    leaves no partial module behind, so a retry runs the file again."""
    resolved = path.resolve()
    if app_dir is None:
        return _load_flat_module(resolved)

    resolved_app = app_dir.resolve()
    validate_app_dir_name(resolved_app)
    pkg_name = unicodedata.normalize("NFKC", resolved_app.name)
    _ensure_app_package(pkg_name, resolved_app)

    if resolved.suffix != ".py":
        raise ProjectError(
            f"cannot import non-Python file {resolved} from {resolved_app}"
        )
    rel = resolved.relative_to(resolved_app)
    rel_parts = (*rel.parent.parts, rel.stem)
    for part in rel_parts:
        if not _is_valid_module_part(part):
            raise ProjectError(
                f"invalid module path component {part!r} in {resolved}: "
                "must be a valid non-keyword Python identifier"
            )

    norm_parent_parts = _ensure_subpackage_chain(
        pkg_name, resolved_app, rel.parent.parts
    )
    norm_stem = unicodedata.normalize("NFKC", rel.stem)
    full_name = ".".join((pkg_name, *norm_parent_parts, norm_stem))
    existing = sys.modules.get(full_name)
    if existing is not None:
        if not _module_matches_file(existing, resolved):
            raise ProjectError(
                f"module collision for {full_name!r}: already loaded from "
                f"{_module_location(existing)!r}, cannot also load {resolved}"
            )
        return existing
    importlib.invalidate_caches()
    if rel.stem == norm_stem:
        try:
            module = importlib.import_module(full_name)
        except _SettingError as exc:
            sys.modules.pop(full_name, None)
            raise _SettingError(f"{resolved}: {exc}") from exc
        except BaseException:
            sys.modules.pop(full_name, None)
            raise
        if not _module_matches_file(module, resolved):
            sys.modules.pop(full_name, None)
            raise ProjectError(
                f"module collision for {full_name!r}: imported "
                f"{_module_location(module)!r}, expected {resolved}"
            )
        return module
    parent_name = ".".join((pkg_name, *norm_parent_parts))
    parent_mod = importlib.import_module(parent_name)
    if not _package_matches_dir(parent_mod, resolved.parent):
        raise ProjectError(
            f"module/directory collision for package {parent_name!r}: "
            f"loaded from {_module_location(parent_mod)!r}, "
            f"expected {resolved.parent}"
        )
    spec = importlib.util.spec_from_file_location(full_name, resolved)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    try:
        spec.loader.exec_module(module)
    except _SettingError as exc:
        sys.modules.pop(full_name, None)
        raise _SettingError(f"{resolved}: {exc}") from exc
    except BaseException:
        sys.modules.pop(full_name, None)
        raise
    setattr(parent_mod, norm_stem, module)
    return module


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


def validate_handler(
    module: ModuleType,
    attr: str,
    file: Path,
    *,
    kind_plural: str,
) -> Callable[..., Any]:
    handler = getattr(module, attr, None)
    if not callable(handler):
        raise ProjectTypeError(
            f"invalid `{attr}` in {file}: expected a callable handler, got {handler!r}"
        )
    if is_generator_callable(handler):
        raise ProjectTypeError(
            f"invalid `{attr}` in {file}: generator functions are not "
            f"supported as {kind_plural}"
        )
    return handler


def synthetic_post_request(
    path: str,
    *,
    body: bytes = b"",
    default_headers: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> Request:
    merged: dict[str, str] = dict(default_headers) if default_headers else {}
    if headers:
        for key, value in headers.items():
            merged[key.lower()] = value
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (k.encode("latin-1"), v.encode("latin-1")) for k, v in merged.items()
        ],
    }
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return Request(scope, receive)


async def handle_noop_lifespan(receive: Receive, send: Send) -> None:
    while True:
        message = await receive()
        await send({"type": f"{message['type']}.complete"})
        if message["type"] == "lifespan.shutdown":
            return


def headers_from_scope(scope: Scope) -> dict[str, str]:
    return {
        raw_k.decode("latin-1").lower(): raw_v.decode("latin-1")
        for raw_k, raw_v in scope.get("headers", ())
    }


def is_missing_module(exc: ModuleNotFoundError, *roots: str) -> bool:
    name = exc.name or ""
    return any(name == root or name.startswith(f"{root}.") for root in roots)


def try_import_optional(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if is_missing_module(exc, name.split(".", 1)[0]):
            return None
        raise
