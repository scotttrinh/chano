from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import keyword
import sys
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from types import ModuleType
from typing import Any

from chano.params import is_generator_callable
from chano.requests import Message, Receive, Request, Scope, Send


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
    return part.isidentifier() and not keyword.iskeyword(part)


def _has_module_dir_collision(app_dir: Path, rel_parent_parts: tuple[str, ...]) -> bool:
    current = app_dir
    for part in rel_parent_parts:
        current = current / part
        if current.with_suffix(".py").is_file():
            return True
    return False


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


def _ensure_app_package(pkg_name: str, app_dir: Path) -> None:
    if _root_matches_app_dir(sys.modules.get(pkg_name), app_dir):
        return
    _evict_package(pkg_name)
    importlib.invalidate_caches()
    init_file = app_dir / "__init__.py"
    if init_file.is_file():
        spec = importlib.util.spec_from_file_location(
            pkg_name,
            init_file,
            submodule_search_locations=[str(app_dir)],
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
        spec.submodule_search_locations = [str(app_dir)]
        module = importlib.util.module_from_spec(spec)
        sys.modules[pkg_name] = module


def load_module(path: Path, *, app_dir: Path | None = None) -> ModuleType:
    """Import a route, boundary, queue, or schedule file under its real
    package name (``<app_dir.name>.<dotted relative path>``) so relative
    imports resolve and tests share module identity with the running app.

    Falls back to flat hashed loading when ``app_dir`` is ``None``, when any
    path component is not a valid non-keyword Python identifier, or when a
    module path collides with a sibling directory or ``.py`` file. Whenever
    ``app_dir`` is provided with a valid package name, ``sys.modules[<name>]``
    is bound to ``app_dir`` (evicting any stale entries from another app
    directory) even when falling back to flat hashed loading. A failed import
    leaves no partial module behind, so a retry runs the file again."""
    resolved = path.resolve()
    if app_dir is None:
        return _load_flat_module(resolved)

    resolved_app = app_dir.resolve()
    pkg_name = resolved_app.name
    valid_pkg_name = _is_valid_module_part(pkg_name)
    if valid_pkg_name:
        _ensure_app_package(pkg_name, resolved_app)

    if resolved.suffix != ".py" or not valid_pkg_name:
        return _load_flat_module(resolved)

    try:
        rel = resolved.relative_to(resolved_app)
    except ValueError:
        return _load_flat_module(resolved)

    rel_parts = (*rel.parent.parts, rel.stem)
    if (
        not all(_is_valid_module_part(part) for part in rel_parts)
        or _has_module_dir_collision(resolved_app, rel.parent.parts)
        or (resolved.with_suffix("") / "__init__.py").is_file()
    ):
        return _load_flat_module(resolved)

    full_name = ".".join((pkg_name, *rel_parts))
    if full_name in sys.modules:
        return sys.modules[full_name]
    importlib.invalidate_caches()
    try:
        return importlib.import_module(full_name)
    except BaseException:
        sys.modules.pop(full_name, None)
        raise


def discover_app_files(
    app_dir: str | Path,
    filename: str,
    *,
    label: str,
) -> list[tuple[str, Path]]:
    app_path = Path(app_dir).resolve()
    if not app_path.is_dir():
        raise FileNotFoundError(f"app directory not found: {app_path}")

    ensure_project_root_on_path(app_path)

    discovered: list[tuple[str, Path]] = []
    for file in app_path.rglob(filename):
        parts = file.parent.relative_to(app_path).parts
        name_parts: list[str] = []
        for part in parts:
            if part.startswith("(") and part.endswith(")"):
                continue
            if part.startswith("[") and part.endswith("]"):
                raise ValueError(
                    f"invalid {label} path {file}: {filename} cannot live inside "
                    f"dynamic segment {part!r}"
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
