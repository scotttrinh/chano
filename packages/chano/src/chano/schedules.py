"""Vercel Schedules support via ``app/**/schedule.py`` private jobs.

Each ``schedule.py`` exports ``schedule = ScheduleConfig(cron=...)`` beside a
sync or async ``RUN`` handler. The declaration can also set an IANA timezone,
an explicit schedule name, and function settings. Scheduled jobs have no public HTTP
route or OpenAPI operation. At build time they emit a
``{"type": "schedule/v1beta"}`` trigger marker in ``.vc-config.json`` and a
top-level ``schedules`` entry in ``config.json``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from chano._asgi import synthetic_post_request
from chano._discovery import AppDiscoveryCache
from chano._durations import _SettingError
from chano._errors import ProjectError, UserError
from chano._loader import load_module
from chano._triggers import (
    EndpointASGIApp,
    TriggerKind,
    create_trigger_app,
    discover_triggers,
    invoke_trigger,
    load_all_triggers,
    load_trigger,
)
from chano.app import AfterBackend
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
    return discover_triggers(_SCHEDULE_KIND, app_dir, cache=_cache)


# @lat: [[platform#Scheduled jobs]]
def load_schedule(job: ScheduleJob) -> LoadedSchedule:
    """Import ``job`` and validate its ``RUN`` handler and schedule config."""
    return load_trigger(_SCHEDULE_KIND, job)


def load_all_schedules(
    app_dir: str | Path, *, _cache: AppDiscoveryCache | None = None
) -> list[LoadedSchedule]:
    """Discover and load every ``schedule.py`` job under ``app_dir``, rejecting
    duplicate paths or colliding schedule names."""
    return load_all_triggers(_SCHEDULE_KIND, app_dir, cache=_cache)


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
    return await invoke_trigger(loaded.endpoint, request)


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


class _ScheduleKind:
    label = "schedule"
    file_name = SCHEDULE_FILE
    function_prefix = SCHEDULE_FUNCTION_PREFIX
    handler_name = "RUN"
    handler_group = "schedule handlers"
    target = "schedule job"
    not_found = ScheduleNotFoundError
    config_type = ScheduleConfig
    unique_paths = True

    def make_spec(
        self, name: str, file: Path, function: str, app_dir: Path
    ) -> ScheduleJob:
        return ScheduleJob(name=name, file=file, function=function, app_dir=app_dir)

    def load(
        self, spec: ScheduleJob, config: ScheduleConfig, handler: Callable[..., Any]
    ) -> LoadedSchedule:
        schedule_name = config.name
        if schedule_name is None:
            try:
                schedule_name = _validate_schedule_name(spec.name.replace("/", "-"))
            except _SettingError as exc:
                raise ProjectError(f"{spec.file}: {exc}") from exc
        return LoadedSchedule(
            spec=spec,
            schedule_name=schedule_name,
            config=config,
            endpoint=CallPlan.compile(handler),
        )

    def validation_group(self, loaded: LoadedSchedule) -> str:
        return loaded.schedule_name

    def validate_all(
        self, loaded: LoadedSchedule, previous: Sequence[LoadedSchedule]
    ) -> None:
        if previous:
            raise ProjectError(
                f"duplicate schedule name {loaded.schedule_name!r}: "
                f"{previous[0].spec.file} and {loaded.spec.file}"
            )

    def asgi_app(
        self, loaded: LoadedSchedule, after_backend: AfterBackend
    ) -> EndpointASGIApp:
        return EndpointASGIApp(
            loaded.endpoint,
            methods=("POST", "GET"),
            after_backend=after_backend,
        )


_SCHEDULE_KIND: TriggerKind[
    ScheduleJob, ScheduleConfig, LoadedSchedule, EndpointASGIApp
] = _ScheduleKind()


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
    return create_trigger_app(
        _SCHEDULE_KIND,
        app_dir,
        function,
        file=file,
        name=name,
        after_backend=after_backend,
    )
