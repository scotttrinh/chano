from __future__ import annotations

import msgspec

MANIFEST_FILE = "_chano_function.json"
SNAPSHOT_DIR = "_chano_snapshots"


class ResolvedBoundary(msgspec.Struct):
    file: str


class ResolvedRoute(msgspec.Struct):
    url_path: str
    function: str
    file: str
    boundaries: list[ResolvedBoundary]


class FunctionManifest(msgspec.Struct, tag_field="kind"):
    pass


class RoutesFunction(FunctionManifest, tag="routes"):
    routes: list[ResolvedRoute]
    app_path: str
    base_path: str
    multipart: bool = False


class QueueFunction(FunctionManifest, tag="queue"):
    function: str
    file: str
    app_path: str


class ScheduleFunction(FunctionManifest, tag="schedule"):
    function: str
    file: str
    app_path: str
    name: str


class WorkflowFunction(FunctionManifest, tag="workflow"):
    modules: list[str]
    entrypoints: list[str]


class SnapshotPage(msgspec.Struct):
    media_type: str
    content_type: str
    body_file: str


class SnapshotFunction(FunctionManifest, tag="snapshot"):
    pages: dict[str, SnapshotPage]


# msgspec dispatches tags through unions, not through the base class.
type Manifest = (
    RoutesFunction
    | QueueFunction
    | ScheduleFunction
    | WorkflowFunction
    | SnapshotFunction
)
