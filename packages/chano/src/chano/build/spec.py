from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from chano._manifest import Manifest
from chano.routing import Route


@dataclass(frozen=True)
class FunctionSpec:
    """One Vercel function and everything emitted beside its payload."""

    name: str
    """Function path under ``functions/``, without ``.func``."""
    manifest: Manifest
    """Typed startup data emitted beside the fixed ASGI entrypoint."""
    vc_config: dict[str, object]
    """Content of the function's ``.vc-config.json``."""
    extra_files: tuple[tuple[str, bytes], ...] = ()
    """Extra files relative to the function root, with their exact bytes."""
    routes: tuple[Route, ...] = ()
    """Routes served by this function (one for a route, several for a bundle)."""
    trace_roots: tuple[Path, ...] = ()
    """Project source files traced for this function."""
    include: tuple[str, ...] = ()
    """Normalized distribution names from the typed declaration's ``include``."""
    required_distributions: tuple[str, ...] = ()
    """Distributions that MUST exist in the build store for this function."""
    source_file: Path | None = None
    """Primary source file for display in ``--explain``."""
    prerender_config: dict[str, object] | None = None
    """ISR configuration written as ``<name>.prerender-config.json``."""
