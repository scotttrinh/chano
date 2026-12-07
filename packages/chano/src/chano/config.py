"""Project configuration: ``[tool.chano]`` and ``[[tool.vercel.workflows]]``
in ``pyproject.toml``.

The file is parsed with ``tomllib`` and never imports user code, so the
build can read it before loading any route module.
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

import msgspec

from chano._errors import ProjectError

PYPROJECT = "pyproject.toml"

BASE_PATH_SEGMENT = re.compile(r"[A-Za-z0-9\-._~!+,;=@]+")
"""Allowed characters in one ``base_path`` segment: RFC 3986 unreserved
characters plus the sub-delimiters that are inert in HTML, JS, regexes,
Vercel route destinations and file names."""


def normalize_base_path(base_path: str) -> str:
    """``"api"``, ``"/api/"`` -> ``"/api"``; ``""`` and ``"/"`` -> ``""``.

    Every segment must match ``BASE_PATH_SEGMENT``, not be ``.`` or
    ``..`` and not end in ``.func``, so the prefix is a literal, unencoded
    URL path, a safe ``static/`` subdirectory and never a function
    directory name under ``functions/``.
    """
    stripped = base_path.strip("/")
    if not stripped:
        return ""
    for segment in stripped.split("/"):
        if (
            segment in (".", "..")
            or segment.endswith(".func")
            or not BASE_PATH_SEGMENT.fullmatch(segment)
        ):
            raise ProjectError(f"invalid base_path {base_path!r}")
    return f"/{stripped}"


def _is_dotted_identifier(value: str) -> bool:
    parts = value.split(".")
    return bool(parts) and all(part.isidentifier() for part in parts)


class WorkflowConfig(msgspec.Struct, frozen=True):
    """One ``[[tool.vercel.workflows]]`` entry pointing to a ``module:object``."""

    entrypoint: str

    def __post_init__(self) -> None:
        module_path, sep, obj_path = self.entrypoint.partition(":")
        if (
            not sep
            or ":" in obj_path
            or not _is_dotted_identifier(module_path)
            or not _is_dotted_identifier(obj_path)
        ):
            raise ProjectError(
                f"invalid workflow entrypoint {self.entrypoint!r}: "
                "expected 'module:object' with valid Python identifiers"
            )

    @property
    def module_name(self) -> str:
        return self.entrypoint.split(":", 1)[0]

    @property
    def object_name(self) -> str:
        return self.entrypoint.split(":", 1)[1]


class AssetConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """One ``[[tool.chano.assets]]`` build/watch hook."""

    build: str
    dev: str | None = None

    def __post_init__(self) -> None:
        if not self.build or not self.build.strip():
            raise ProjectError("asset `build` command must be a non-empty string")


class _ChanoTable(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """Strict schema for ``[tool.chano]``; unknown keys are an error."""

    base_path: str = ""
    multipart: bool = False
    tree_shake: bool = True
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    assets: tuple[AssetConfig, ...] = ()


class ChanoConfig(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    """Project-level settings. Unknown keys are an error."""

    base_path: str = ""
    """URL prefix for every route, doc and static file, normalized."""
    tree_shake: bool = True
    """Bundle only the distributions each function imports."""
    include: tuple[str, ...] = ()
    """Distribution names bundled into every function."""
    exclude: tuple[str, ...] = ()
    """Ordered gitignore-style patterns for project files in functions."""
    assets: tuple[AssetConfig, ...] = ()
    """Entries declared under ``[[tool.chano.assets]]``."""
    workflows: tuple[WorkflowConfig, ...] = ()
    """Entries declared under ``[[tool.vercel.workflows]]``."""
    multipart: bool = False
    """Register buffered multipart decoding for the file-based app."""

    def __post_init__(self) -> None:
        normalized = normalize_base_path(self.base_path)
        msgspec.structs.force_setattr(self, "base_path", normalized)


def read_pyproject(pyproject: str | Path) -> dict[str, object]:
    """Parse ``pyproject`` as TOML without importing user code."""
    with Path(pyproject).open("rb") as file:
        try:
            return tomllib.load(file)
        except tomllib.TOMLDecodeError as exc:
            raise ProjectError(f"invalid TOML in {pyproject}: {exc}") from exc


def _load_workflows(
    tool: Mapping[str, object], pyproject: Path
) -> tuple[WorkflowConfig, ...]:
    vercel = tool.get("vercel", {})
    if not isinstance(vercel, Mapping):
        raise ProjectError(
            f"invalid [tool.vercel] in {pyproject}: `tool.vercel` must be a table"
        )
    raw = vercel.get("workflows", ())
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ProjectError(
            f"invalid [[tool.vercel.workflows]] in {pyproject}: "
            "expected an array of tables"
        )
    workflows: list[WorkflowConfig] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            raise ProjectError(
                f"invalid [[tool.vercel.workflows]][{index}] in {pyproject}: "
                "expected a table"
            )
        try:
            wf = msgspec.convert(item, WorkflowConfig)
        except (msgspec.ValidationError, ValueError) as exc:
            raise ProjectError(
                f"invalid [[tool.vercel.workflows]][{index}] in {pyproject}: {exc}"
            ) from exc
        if wf.entrypoint in seen:
            raise ProjectError(
                f"duplicate [[tool.vercel.workflows]] entrypoint {wf.entrypoint!r} "
                f"in {pyproject}"
            )
        seen.add(wf.entrypoint)
        workflows.append(wf)
    return tuple(workflows)


def load_config(pyproject: str | Path) -> ChanoConfig:
    """Read ``[tool.chano]`` and ``[[tool.vercel.workflows]]`` from ``pyproject``;
    defaults if the tables are absent.

    Raises ``ValueError`` for unknown keys or invalid values.
    """
    pyproject = Path(pyproject)
    tool = read_pyproject(pyproject).get("tool", {})
    error = f"invalid [tool.chano] in {pyproject}"
    if not isinstance(tool, Mapping):
        raise ProjectError(f"{error}: `tool` must be a table")
    table = tool.get("chano", {})
    if not isinstance(table, Mapping):
        raise ProjectError(f"{error}: `tool.chano` must be a table")
    try:
        parsed = msgspec.convert(table, _ChanoTable)
    except (msgspec.ValidationError, ValueError) as exc:
        raise ProjectError(f"invalid [tool.chano] in {pyproject}: {exc}") from exc
    if any(not pattern.strip() for pattern in parsed.exclude):
        raise ProjectError(f"{error}: `exclude` patterns must be non-empty strings")
    workflows = _load_workflows(tool, pyproject)
    return ChanoConfig(
        base_path=parsed.base_path,
        multipart=parsed.multipart,
        tree_shake=parsed.tree_shake,
        include=parsed.include,
        exclude=parsed.exclude,
        assets=parsed.assets,
        workflows=workflows,
    )


def project_config(app_dir: str | Path) -> ChanoConfig:
    """The configuration beside ``app_dir``, or defaults if the project has no
    ``pyproject.toml``.

    Symlinks in ``app_dir`` are not resolved first, so ``app -> src/app``
    reads the project root's ``pyproject.toml``, as ``plan_build`` does.
    """
    pyproject = Path(os.path.abspath(app_dir)).parent / PYPROJECT
    return load_config(pyproject) if pyproject.is_file() else ChanoConfig()


def project_info(app_dir: str | Path) -> tuple[str | None, str | None]:
    """``[project].name`` and ``[project].version`` from the ``pyproject.toml``
    beside ``app_dir``; ``None`` for each one that is absent, empty, or not a
    string (such as a dynamic version)."""
    pyproject = Path(os.path.abspath(app_dir)).parent / PYPROJECT
    if not pyproject.is_file():
        return None, None
    project = read_pyproject(pyproject).get("project")
    if not isinstance(project, Mapping):
        return None, None
    name, version = project.get("name"), project.get("version")
    return (
        name if isinstance(name, str) and name.strip() else None,
        version if isinstance(version, str) and version.strip() else None,
    )


def project_base_path(app_dir: str | Path) -> str:
    """The ``base_path`` configured beside ``app_dir``, or ``""`` if the
    project has no ``pyproject.toml``."""
    return project_config(app_dir).base_path
