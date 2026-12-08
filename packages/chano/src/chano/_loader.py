from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import importlib.util
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

from chano._durations import _SettingError
from chano._errors import ProjectError, ProjectTypeError
from chano._paths import _is_valid_module_part
from chano.params import is_generator_callable


def validate_app_dir_name(app_dir: Path) -> None:
    """Require ``app_dir.name`` to be a valid non-keyword Python identifier."""
    if not _is_valid_module_part(app_dir.name):
        raise ProjectError(
            f"invalid app directory name {app_dir.name!r} ({app_dir}): "
            "app directory name must be a valid non-keyword Python identifier"
        )


def ensure_project_root_on_path(app_dir: Path) -> None:
    """Ensure ``app_dir.parent`` is on ``sys.path`` so app modules can import
    sibling project packages."""
    project_root = str(app_dir.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)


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
