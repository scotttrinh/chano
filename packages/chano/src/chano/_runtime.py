from __future__ import annotations

import importlib
from pathlib import Path
from typing import assert_never

import msgspec

from chano._discovery import resolve_app_relpath
from chano._manifest import (
    Manifest,
    QueueFunction,
    RoutesFunction,
    ScheduleFunction,
    SnapshotFunction,
    WorkflowFunction,
)
from chano._prerender import snapshot_app
from chano.app import AfterBackend, ASGIApp
from chano.params import MultipartBodyDecoder
from chano.queues import create_queue_app
from chano.routing import create_resolved_app
from chano.schedules import create_schedule_app
from chano.workflows import create_workflow_app

_DEPLOYED_AFTER_BACKEND: AfterBackend = "wait_until"


def _app_dir(root: Path, app_path: str) -> Path:
    return root if app_path == "." else resolve_app_relpath(root, app_path)[0]


def load(manifest_path: str | Path) -> ASGIApp:
    """Load the deployed ASGI app described by the function's build manifest."""
    path = Path(manifest_path)
    manifest: Manifest = msgspec.json.decode(path.read_bytes(), type=Manifest)
    root = path.parent
    match manifest:
        case RoutesFunction():
            return create_resolved_app(
                _app_dir(root, manifest.app_path),
                manifest.routes,
                base_path=manifest.base_path,
                after_backend=_DEPLOYED_AFTER_BACKEND,
                body_decoders=(MultipartBodyDecoder(),) if manifest.multipart else (),
            )
        case QueueFunction():
            return create_queue_app(
                _app_dir(root, manifest.app_path),
                manifest.function,
                file=manifest.file,
                after_backend=_DEPLOYED_AFTER_BACKEND,
            )
        case ScheduleFunction():
            return create_schedule_app(
                _app_dir(root, manifest.app_path),
                manifest.function,
                file=manifest.file,
                name=manifest.name,
                after_backend=_DEPLOYED_AFTER_BACKEND,
            )
        case WorkflowFunction():
            for module in manifest.modules:
                importlib.import_module(module)
            return create_workflow_app(manifest.entrypoints)
        case SnapshotFunction():
            return snapshot_app(
                {
                    url: (
                        page.media_type,
                        page.content_type,
                        resolve_app_relpath(root, page.body_file)[0].read_bytes(),
                    )
                    for url, page in manifest.pages.items()
                }
            )
    assert_never(manifest)
