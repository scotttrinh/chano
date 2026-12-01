from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import keyword
import re
import sys
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any, Literal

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
        raise TypeError(
            f"invalid `segment` in Boundary: expected str or None, got {segment!r}"
        )
    if "{" in segment or "}" in segment:
        if (
            not segment.startswith("{")
            or not segment.endswith("}")
            or "{" in segment[1:-1]
            or "}" in segment[1:-1]
        ):
            raise ValueError(
                f"invalid `segment` {segment!r}: partial-segment templates are "
                "not supported; use '{param}', '{param:path}', or a literal segment"
            )
        inner = segment[1:-1]
        if inner.endswith(":path"):
            param = inner[:-5]
            if not _is_valid_module_part(param):
                raise ValueError(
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
            raise ValueError(
                f"invalid `segment` {segment!r}: unsupported converter; "
                "only '{param}' and '{param:path}' are supported"
            )
        param = inner
        if not _is_valid_module_part(param):
            raise ValueError(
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
        raise ValueError(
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
        raise ValueError(
            f"invalid app directory name {app_dir.name!r} ({app_dir}): "
            "app directory name must be a valid non-keyword Python identifier"
        )


def is_ignored_app_path(rel_parent_parts: tuple[str, ...]) -> bool:
    """Return True if any directory component is ``.``-prefixed or ``__pycache__``."""
    return any(
        part.startswith(".") or part == "__pycache__" for part in rel_parent_parts
    )


def check_module_dir_collisions(app_dir: Path, file: Path) -> None:
    """Reject a discovered path when any ancestor directory ``x/`` has a
    sibling ``x.py``, or when ``file`` is shadowed by a sibling regular package."""
    rel = file.relative_to(app_dir)
    current = app_dir
    for part in rel.parent.parts:
        current = current / part
        sibling_py = current.with_suffix(".py")
        if sibling_py.is_file():
            raise ValueError(
                f"module/directory collision: both {sibling_py} and {current} "
                f"exist on discovered path {file}"
            )
    sibling_pkg_init = file.with_suffix("") / "__init__.py"
    if sibling_pkg_init.is_file():
        raise ValueError(
            f"module/directory collision: both {file} and {file.with_suffix('')} "
            f"exist on discovered path {file}"
        )


def classify_directory_name(
    dir_name: str, *, context: Path | None = None
) -> SegmentSpec:
    """Classify one directory under ``app/`` per the valid Python module rules."""
    where = f" in {context}" if context is not None else ""
    if not dir_name.isidentifier():
        raise ValueError(
            f"invalid directory name {dir_name!r}{where}: every directory under "
            "app/ must be a valid Python identifier. Use '_name' for route "
            "groups, 'name_' for dynamic segments, 'name__' for catch-all "
            "segments, or Boundary(segment=...) for literals like hyphens and dots."
        )
    if keyword.iskeyword(dir_name):
        raise ValueError(
            f"invalid directory name {dir_name!r}{where}: Python keywords cannot "
            "be directory names; rename the folder and declare "
            f"Boundary(segment={dir_name!r}) or Boundary(segment='{{{dir_name}_id}}')"
        )
    if dir_name == "_" or dir_name.startswith("__"):
        raise ValueError(
            f"invalid directory name {dir_name!r}{where}: '_' and '__'-prefixed "
            "directories are not allowed"
        )
    if dir_name.startswith("_") and dir_name.endswith("_"):
        raise ValueError(
            f"invalid directory name {dir_name!r}{where}: directory cannot "
            "combine leading and trailing underscore markers"
        )
    if dir_name.endswith("___"):
        raise ValueError(
            f"invalid directory name {dir_name!r}{where}: three or more trailing "
            "underscores are not allowed"
        )
    if dir_name.startswith("_"):
        inner = dir_name[1:]
        if keyword.iskeyword(inner):
            raise ValueError(
                f"invalid directory name {dir_name!r}{where}: route group name "
                f"{inner!r} is a Python keyword; rename the folder"
            )
        if not inner.isidentifier() or inner.startswith("_") or inner.endswith("_"):
            raise ValueError(
                f"invalid directory name {dir_name!r}{where}: route group name "
                f"{inner!r} must be a valid Python identifier without leading "
                "or trailing underscores"
            )
        return SegmentSpec("group", None, None, None, None)
    if dir_name.endswith("__"):
        inner = dir_name[:-2]
        norm_inner = unicodedata.normalize("NFKC", inner)
        if keyword.iskeyword(inner) or keyword.iskeyword(norm_inner):
            raise ValueError(
                f"invalid directory name {dir_name!r}{where}: catch-all parameter "
                f"{inner!r} is a Python keyword; rename the folder and declare "
                f"Boundary(segment='{{{norm_inner}_id:path}}') or "
                f"Boundary(segment={norm_inner!r})"
            )
        if not inner.isidentifier() or inner.startswith("_") or inner.endswith("_"):
            raise ValueError(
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
            raise ValueError(
                f"invalid directory name {dir_name!r}{where}: parameter name "
                f"{inner!r} is a Python keyword; rename the folder and declare "
                f"Boundary(segment={norm_inner!r}) or "
                f"Boundary(segment='{{{norm_inner}_id}}')"
            )
        if not inner.isidentifier() or inner.startswith("_") or inner.endswith("_"):
            raise ValueError(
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
) -> str | None:
    """Import ``directory / 'boundary.py'`` (if present) and return its
    declared ``Boundary.segment``."""
    if cache is not None and directory in cache:
        return cache[directory]
    boundary_file = directory / _BOUNDARY_FILE
    if not boundary_file.is_file():
        if cache is not None:
            cache[directory] = None
        return None
    check_module_dir_collisions(app_dir, boundary_file)
    module = load_module(boundary_file, app_dir=app_dir)
    from chano.app import Boundary

    boundary = getattr(module, "boundary", None)
    if not isinstance(boundary, Boundary):
        raise TypeError(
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
        raise ValueError(
            f"invalid `segment` in {boundary_file}: route group directory "
            f"{directory.name!r} has no URL segment, but boundary declared "
            f"{boundary_segment!r}"
        )
    if classified.url_segment != declared.url_segment:
        raise ValueError(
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
        raise ValueError(
            f"invalid `segment` {boundary_segment!r} in {app_dir / _BOUNDARY_FILE}: "
            f"root app directory {app_dir.name!r} cannot declare a segment "
            "(use `base_path` in [tool.chano])"
        )


def validate_boundary_files(
    app_dir: Path,
    boundary_cache: dict[Path, str | None],
) -> None:
    """Validate every ``boundary.py`` under ``app_dir`` (ignoring ``.``-prefixed
    directories and ``__pycache__``): directory names, module/directory
    collisions, and ``Boundary(segment=...)`` grammar and agreement."""
    for boundary_file in sorted(app_dir.rglob(_BOUNDARY_FILE)):
        parts = boundary_file.parent.relative_to(app_dir).parts
        if is_ignored_app_path(parts):
            continue
        check_module_dir_collisions(app_dir, boundary_file)
        current = app_dir
        for part in parts:
            current = current / part
            classify_directory_name(part, context=current)
        validate_root_boundary_segment(
            app_dir,
            boundary_segment=read_boundary_segment(app_dir, app_dir, boundary_cache),
        )
        current = app_dir
        for part in parts:
            current = current / part
            resolve_directory_segment(
                app_dir,
                current,
                boundary_segment=read_boundary_segment(
                    app_dir, current, boundary_cache
                ),
            )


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
        raise ValueError(
            f"resolved path {rel!r} must be a relative POSIX path under {app_dir}"
        )
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(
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


def _root_matches_app_dir(module: ModuleType | None, app_dir: Path) -> bool:
    if module is None:
        return False
    raw_path = getattr(module, "__path__", None)
    if raw_path is None:
        return False
    try:
        entries = list(raw_path)
    except TypeError:
        return False
    return len(entries) == 1 and Path(entries[0]).resolve() == app_dir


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
    if _root_matches_app_dir(sys.modules.get(pkg_name), app_dir):
        return
    _evict_package(pkg_name)
    importlib.invalidate_caches()
    _register_package_module(pkg_name, app_dir)


def _ensure_subpackage_chain(
    root_pkg: str, app_dir: Path, raw_parent_parts: tuple[str, ...]
) -> tuple[str, ...]:
    """Ensure any non-NFKC intermediate directories are bound in ``sys.modules``
    under their NFKC-normalized package names so Python ``import`` statements
    and ``importlib.import_module`` share the same module objects."""
    parent_name = root_pkg
    current_dir = app_dir
    norm_parts: list[str] = []
    for raw_part in raw_parent_parts:
        current_dir = current_dir / raw_part
        norm_part = unicodedata.normalize("NFKC", raw_part)
        sub_name = f"{parent_name}.{norm_part}"
        if raw_part != norm_part and sub_name not in sys.modules:
            importlib.invalidate_caches()
            parent_mod = importlib.import_module(parent_name)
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
        raise ValueError(
            f"cannot import non-Python file {resolved} from {resolved_app}"
        )
    rel = resolved.relative_to(resolved_app)
    rel_parts = (*rel.parent.parts, rel.stem)
    for part in rel_parts:
        if not _is_valid_module_part(part):
            raise ValueError(
                f"invalid module path component {part!r} in {resolved}: "
                "must be a valid non-keyword Python identifier"
            )

    norm_parent_parts = _ensure_subpackage_chain(
        pkg_name, resolved_app, rel.parent.parts
    )
    norm_stem = unicodedata.normalize("NFKC", rel.stem)
    full_name = ".".join((pkg_name, *norm_parent_parts, norm_stem))
    if full_name in sys.modules:
        return sys.modules[full_name]
    importlib.invalidate_caches()
    if rel.stem == norm_stem:
        try:
            return importlib.import_module(full_name)
        except BaseException:
            sys.modules.pop(full_name, None)
            raise
    parent_name = ".".join((pkg_name, *norm_parent_parts))
    parent_mod = importlib.import_module(parent_name)
    spec = importlib.util.spec_from_file_location(full_name, resolved)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = module
    try:
        spec.loader.exec_module(module)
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
) -> list[tuple[str, Path]]:
    app_path = Path(app_dir).resolve()
    if not app_path.is_dir():
        raise FileNotFoundError(f"app directory not found: {app_path}")
    validate_app_dir_name(app_path)
    ensure_project_root_on_path(app_path)

    boundary_cache: dict[Path, str | None] = {}
    validate_boundary_files(app_path, boundary_cache)
    root_checked = False
    discovered: list[tuple[str, Path]] = []
    for file in sorted(app_path.rglob(filename)):
        parts = file.parent.relative_to(app_path).parts
        if is_ignored_app_path(parts):
            continue
        check_module_dir_collisions(app_path, file)
        current = app_path
        for part in parts:
            current = current / part
            classify_directory_name(part, context=current)
        if not root_checked:
            validate_root_boundary_segment(
                app_path,
                boundary_segment=read_boundary_segment(
                    app_path, app_path, boundary_cache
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
                    app_path, current, boundary_cache
                ),
            )
            if spec.kind == "group":
                continue
            if spec.kind in ("dynamic", "catchall"):
                kind_label = "catch-all" if spec.kind == "catchall" else "dynamic"
                raise ValueError(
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
        raise TypeError(
            f"invalid `{attr}` in {file}: expected a callable handler, got {handler!r}"
        )
    if is_generator_callable(handler):
        raise TypeError(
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
