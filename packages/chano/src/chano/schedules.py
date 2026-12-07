"""Vercel Schedules support via ``app/**/schedule.py`` private jobs.

Each ``schedule.py`` exports ``schedule = ScheduleConfig(cron=...)`` beside a
sync or async ``RUN`` handler. The declaration can also set an IANA timezone,
an explicit schedule name, and function settings. Scheduled jobs have no public HTTP
route or OpenAPI operation. At build time they emit a
``{"type": "schedule/v1beta"}`` trigger marker in ``.vc-config.json`` and a
top-level ``schedules`` entry in ``config.json``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from chano._asgi import synthetic_post_request
from chano._discovery import (
    AppDiscoveryCache,
    discover_app_files,
    resolve_app_relpath,
)
from chano._durations import _SettingError
from chano._errors import (
    ProjectError,
    ProjectNotFoundError,
    ProjectTypeError,
    UserError,
)
from chano._loader import (
    ensure_project_root_on_path,
    load_module,
    validate_handler,
)
from chano.app import (
    AfterBackend,
    EndpointASGIApp,
    _after_scope,
)
from chano.module_config import ScheduleConfig, _validate_schedule_name
from chano.params import CallPlan

SCHEDULE_FILE = "schedule.py"
SCHEDULE_FUNCTION_PREFIX = "_schedules"
SCHEDULE_TRIGGER_TYPE = "schedule/v1beta"


class ScheduleNotFoundError(UserError, LookupError):
    """No schedule job matched the requested target."""


@dataclass(frozen=True)
class ScheduleJob:
    """One discovered ``schedule.py`` module under ``app/``."""

    name: str
    """Logical schedule path under ``app/``, e.g. ``cleanup`` or ``reports/daily``."""
    file: Path
    function: str
    """Function path in the build output, e.g. ``_schedules/cleanup``."""
    app_dir: Path | None = None

    def load(self) -> ModuleType:
        return load_module(self.file, app_dir=self.app_dir)


@dataclass(frozen=True)
class LoadedSchedule:
    """A discovered ``schedule.py`` job with validated config and ``CallPlan``."""

    spec: ScheduleJob
    schedule_name: str
    """Stable Vercel schedule key in ``config.json["schedules"]``."""
    config: ScheduleConfig
    endpoint: CallPlan

    def to_config_schedule(self) -> dict[str, str]:
        """Return the ``config.json["schedules"][name]`` entry."""
        entry: dict[str, str] = {
            "schedule": self.config.cron,
            "function": self.spec.function,
        }
        if self.config.timezone is not None:
            entry["timezone"] = self.config.timezone
        return entry


def discover_schedules(
    app_dir: str | Path, *, _cache: AppDiscoveryCache | None = None
) -> list[ScheduleJob]:
    """Find all ``schedule.py`` jobs under ``app_dir``, sorted deterministically."""
    resolved_app = Path(app_dir).resolve()
    return [
        ScheduleJob(
            name=name,
            file=file,
            function=f"{SCHEDULE_FUNCTION_PREFIX}/{name}",
            app_dir=resolved_app,
        )
        for name, file in discover_app_files(
            resolved_app, SCHEDULE_FILE, label="schedule", _cache=_cache
        )
    ]


# @lat: [[platform#Scheduled jobs]]
def _read_schedule_config(module: ModuleType, file: Path) -> ScheduleConfig:
    config = vars(module).get("schedule")
    if not isinstance(config, ScheduleConfig):
        raise ProjectTypeError(
            f"invalid `schedule` in {file}: expected ScheduleConfig, got {config!r}"
        )
    return config


def load_schedule(job: ScheduleJob) -> LoadedSchedule:
    """Import ``job`` and validate its ``RUN`` handler and schedule config."""
    module = job.load()
    handler = validate_handler(module, "RUN", job.file, kind_plural="schedule handlers")
    config = _read_schedule_config(module, job.file)
    schedule_name = config.name
    if schedule_name is None:
        try:
            schedule_name = _validate_schedule_name(job.name.replace("/", "-"))
        except _SettingError as exc:
            raise ProjectError(f"{job.file}: {exc}") from exc
    endpoint = CallPlan.compile(handler)
    return LoadedSchedule(
        spec=job,
        schedule_name=schedule_name,
        config=config,
        endpoint=endpoint,
    )


def load_all_schedules(
    app_dir: str | Path, *, _cache: AppDiscoveryCache | None = None
) -> list[LoadedSchedule]:
    """Discover and load every ``schedule.py`` job under ``app_dir``, rejecting
    duplicate paths or colliding schedule names."""
    loaded: list[LoadedSchedule] = []
    seen_paths: dict[str, Path] = {}
    seen_names: dict[str, Path] = {}
    for job in discover_schedules(app_dir, _cache=_cache):
        if job.name in seen_paths:
            raise ProjectError(
                f"duplicate schedule {job.name!r}: {seen_paths[job.name]} and "
                f"{job.file}"
            )
        seen_paths[job.name] = job.file
        item = load_schedule(job)
        if item.schedule_name in seen_names:
            raise ProjectError(
                f"duplicate schedule name {item.schedule_name!r}: "
                f"{seen_names[item.schedule_name]} and {job.file}"
            )
        seen_names[item.schedule_name] = job.file
        loaded.append(item)
    return loaded


def resolve_schedule(
    schedules: Sequence[LoadedSchedule],
    target: str,
) -> LoadedSchedule:
    """Resolve ``target`` to a ``LoadedSchedule`` without invoking any handler.

    ``target`` may be a ``schedule.py`` schedule name (e.g. ``"reports-daily"``),
    logical path (``"reports/daily"``), or function path (``"_schedules/cleanup"``).
    """
    normalized = target.strip("/")
    for job in schedules:
        if target in (
            job.schedule_name,
            job.spec.name,
            job.spec.function,
            f"/{job.spec.function}",
        ) or normalized in (job.schedule_name, job.spec.name):
            return job

    names = sorted(job.schedule_name for job in schedules)
    raise ScheduleNotFoundError(
        f"no schedule registered matching {target!r}",
        hint=(
            f"available schedules: {', '.join(names)}"
            if names
            else "no schedule.py jobs were found under the app directory"
        ),
    )


async def invoke_loaded_schedule(
    loaded: LoadedSchedule,
    *,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Invoke a single ``LoadedSchedule`` locally with ``after()`` support."""
    request = synthetic_post_request(f"/{loaded.spec.function}", headers=headers)
    async with _after_scope("local"):
        return await loaded.endpoint.call(request=request)


async def run_loaded_schedule(
    schedules: Sequence[LoadedSchedule],
    target: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Resolve and run a ``schedule.py`` job matching ``target``."""
    resolved = resolve_schedule(schedules, target)
    return await invoke_loaded_schedule(resolved, headers=headers)


async def invoke_schedule(
    app_dir: str | Path,
    target: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Discover schedules under ``app_dir`` and locally invoke ``target``."""
    return await run_loaded_schedule(
        load_all_schedules(app_dir),
        target,
        headers=headers,
    )


def _build_schedule_asgi_app(
    job: ScheduleJob, after_backend: AfterBackend
) -> EndpointASGIApp:
    loaded = load_schedule(job)
    return EndpointASGIApp(
        loaded.endpoint,
        methods=("POST", "GET"),
        after_backend=after_backend,
    )


def create_schedule_app(
    app_dir: str | Path,
    function: str,
    *,
    file: str | None = None,
    name: str | None = None,
    after_backend: AfterBackend = "local",
) -> EndpointASGIApp:
    """Build the single-job ASGI app that runs inside a deployed schedule function.

    When ``file`` is provided (a POSIX path relative to ``app_dir``, emitted by
    ``chano build``), loads that job directly without walking ``app_dir``.
    Otherwise falls back to ``discover_schedules(app_dir)`` for dev and tests.
    """
    if file is not None:
        resolved_app = Path(app_dir).resolve()
        if not resolved_app.is_dir():
            raise ProjectNotFoundError(f"app directory not found: {resolved_app}")
        ensure_project_root_on_path(resolved_app)
        schedule_file, _ = resolve_app_relpath(resolved_app, file)
        job_name = (
            name
            if name is not None
            else function.removeprefix(f"{SCHEDULE_FUNCTION_PREFIX}/")
        )
        return _build_schedule_asgi_app(
            ScheduleJob(
                name=job_name,
                file=schedule_file,
                function=function,
                app_dir=resolved_app,
            ),
            after_backend,
        )

    for job in discover_schedules(app_dir):
        if job.function == function:
            return _build_schedule_asgi_app(job, after_backend)
    raise ScheduleNotFoundError(
        f"no schedule job for function {function!r} in {app_dir}"
    )
