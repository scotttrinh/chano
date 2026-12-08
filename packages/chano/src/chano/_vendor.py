from __future__ import annotations

import subprocess
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from chano._errors import BuildFailedError
from chano.config import PYPROJECT, read_pyproject

UV_LOCK = "uv.lock"
VENDOR_DIR = "_vendor"
ENTRYPOINT_MODULE = "_chano_entrypoint"
ENTRYPOINT = f"{ENTRYPOINT_MODULE}.py"

# Vercel's Python functions run on Amazon Linux 2023 (glibc 2.34).
DEFAULT_PLATFORM = "x86_64-manylinux_2_28"
DEFAULT_PYTHON = "3.14.10"
DEFAULT_VERCEL_RUNTIME = "0.26.0"
DEFAULT_VERCEL = "0.13.3"

# Shared `_vendor/` sys.path setup used by both the deployed trampoline and
# the build-time import check so their import resolution cannot drift.
_VENDOR_SETUP_SOURCE = f"""\
_vendor = os.path.join(_here, "{VENDOR_DIR}")
site.addsitedir(_vendor)
while _vendor in sys.path:
    sys.path.remove(_vendor)
sys.path.insert(1 if sys.path and sys.path[0] in ("", _here) else 0, _vendor)
importlib.invalidate_caches()
"""


def _is_uv_workspace(directory: Path) -> bool:
    pyproject = directory / PYPROJECT
    if not (directory / UV_LOCK).is_file() or not pyproject.is_file():
        return False
    tool = read_pyproject(pyproject).get("tool")
    if not isinstance(tool, Mapping):
        return False
    uv = tool.get("uv")
    return isinstance(uv, Mapping) and isinstance(uv.get("workspace"), Mapping)


def _find_workspace_root(project_dir: Path) -> Path | None:
    """Nearest directory from ``project_dir`` upward declaring
    ``[tool.uv.workspace]`` alongside ``uv.lock``, or ``None``.

    Stops walking up at any directory with its own ``uv.lock`` that does not
    declare ``[tool.uv.workspace]``.
    """
    for directory in (project_dir, *project_dir.parents):
        if (directory / UV_LOCK).is_file():
            return directory if _is_uv_workspace(directory) else None
    return None


def _project_name(pyproject: Path) -> str | None:
    project = read_pyproject(pyproject).get("project")
    if not isinstance(project, Mapping):
        return None
    name = project.get("name")
    return name if isinstance(name, str) and name.strip() else None


def _run(cmd: list[str], cwd: Path) -> None:
    try:
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise BuildFailedError(
            f"`{cmd[0]}` was not found on PATH",
            hint="chano build needs uv: https://docs.astral.sh/uv/",
        ) from exc
    if result.returncode != 0:
        raise BuildFailedError(f"`{' '.join(cmd)}` failed:\n{result.stderr.rstrip()}")


@dataclass(frozen=True)
class RuntimePin:
    name: str
    version: str
    source: Literal["uv.lock", "chano release pin"]


def resolve_runtime_pins(workspace_root: Path) -> tuple[RuntimePin, ...]:
    lock_path = workspace_root / UV_LOCK
    locked: dict[str, str] = {}
    if lock_path.is_file():
        with lock_path.open("rb") as file:
            try:
                packages = tomllib.load(file).get("package", [])
            except tomllib.TOMLDecodeError as exc:
                raise BuildFailedError(f"invalid TOML in {lock_path}: {exc}") from exc
        if isinstance(packages, list):
            for package in packages:
                if isinstance(package, dict):
                    name, version = package.get("name"), package.get("version")
                    if isinstance(name, str) and isinstance(version, str):
                        locked.setdefault(name, version)
    return tuple(
        RuntimePin(name, locked[name], "uv.lock")
        if name in locked
        else RuntimePin(name, version, "chano release pin")
        for name, version in (
            ("vercel-runtime", DEFAULT_VERCEL_RUNTIME),
            ("vercel", DEFAULT_VERCEL),
        )
    )


def _install_dependencies(
    workspace_root: Path,
    vendor_dir: Path,
    python: str,
    platform: str | None,
    runtime_pins: tuple[RuntimePin, ...],
    package: str | None = None,
) -> None:
    """Vendor the project's locked dependencies plus Vercel's Python runtime."""
    with tempfile.TemporaryDirectory() as tmp:
        requirements = Path(tmp) / "requirements.txt"
        export = ["uv", "export"]
        if package is not None:
            export += ["--package", package]
        export += [
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--no-editable",
            "--no-hashes",
            "--quiet",
            "-o",
            str(requirements),
        ]
        _run(export, cwd=workspace_root)
        cmd = [
            "uv",
            "pip",
            "install",
            "--no-sources",
            "--quiet",
            "--target",
            str(vendor_dir),
            "--python-version",
            python,
            "-r",
            str(requirements),
            *(f"{pin.name}=={pin.version}" for pin in runtime_pins),
        ]
        if platform:
            cmd += ["--python-platform", platform]
        _run(cmd, cwd=workspace_root)
