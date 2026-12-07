from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from chano._errors import ProjectError, ProjectNotFoundError
from chano._vendor import _find_workspace_root, _project_name
from chano.config import PYPROJECT, ChanoConfig, load_config

OUTPUT_DIR = Path(".vercel") / "output"
_PYTHON_VERSION = re.compile(r"\d+\.\d+(\.\d+)?")


@dataclass(frozen=True)
class ProjectLayout:
    """Source and output paths, before asset hooks can create the public directory."""

    project_dir: Path
    app_dir: Path
    public_dir: Path
    output_dir: Path
    workspace_root: Path
    package: str | None

    @property
    def app_path(self) -> Path:
        return self.app_dir.relative_to(self.project_dir)


def resolve_layout(
    project_dir: str | Path,
    *,
    python: str,
    app_dir: str | Path | None,
    public_dir: str | Path | None,
    output: str | Path | None,
) -> tuple[ProjectLayout, ChanoConfig]:
    project = Path(project_dir).resolve()
    pyproject = project / PYPROJECT
    if not pyproject.is_file():
        raise ProjectNotFoundError(
            f"no pyproject.toml in {project}",
            hint="run `chano build` from the project root, beside pyproject.toml",
        )
    if not _PYTHON_VERSION.fullmatch(python):
        raise ProjectError(
            f"invalid Python version {python!r}",
            hint="pass --python as MAJOR.MINOR or MAJOR.MINOR.PATCH, such as 3.14",
        )
    config = load_config(pyproject)
    workspace = _find_workspace_root(project)
    package = None
    if workspace is not None:
        package = _project_name(pyproject)
        if package is None:
            raise ProjectError(f"missing [project].name in {pyproject}")
    app = (project / (app_dir if app_dir is not None else "app")).resolve()
    if not app.is_dir():
        raise ProjectNotFoundError(
            f"app directory not found: {app}",
            hint="routes live under app/, starting with app/route.py",
        )
    if not app.is_relative_to(project):
        raise ProjectError(f"app directory must be inside the project: {app}")
    # Keep the configured spelling for symlinked public directories, which
    # can point to a package also used by the application.
    public = Path(
        os.path.abspath(project / (public_dir if public_dir is not None else "public"))
    )
    output_dir = Path(output).resolve() if output is not None else project / OUTPUT_DIR
    validate_output_dir(output_dir, project, app, public)
    return ProjectLayout(
        project, app, public, output_dir, workspace or project, package
    ), config


def validate_output_dir(
    output_dir: Path, project_dir: Path, app_dir: Path, public_dir: Path | None
) -> None:
    resolved_output = output_dir.resolve()
    if project_dir.resolve().is_relative_to(resolved_output):
        raise ProjectError(
            f"output directory cannot contain {project_dir}: {resolved_output}"
        )
    for protected in (app_dir, public_dir):
        if protected is None:
            continue
        resolved_protected = protected.resolve()
        if resolved_protected.is_relative_to(
            resolved_output
        ) or resolved_output.is_relative_to(resolved_protected):
            raise ProjectError(
                f"output directory cannot overlap {protected}: {resolved_output}"
            )
