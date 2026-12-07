from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from chano._discovery import AppDiscoveryCache
from chano._durations import _whole_units
from chano._store import normalize_dist_name
from chano._trace import FunctionSpec
from chano.build.entrypoints import (
    QUEUE_ENTRYPOINT_SOURCE,
    SCHEDULE_ENTRYPOINT_SOURCE,
    WORKFLOW_ENTRYPOINT_SOURCE,
    app_path_literal,
    base_vc_config,
    function_settings,
    package_init_files,
)
from chano.build.layout import ProjectLayout
from chano.config import WorkflowConfig
from chano.queues import LoadedQueue, load_all_queues
from chano.schedules import SCHEDULE_TRIGGER_TYPE, LoadedSchedule, load_all_schedules
from chano.workflows import (
    WORKFLOW_FLOW_FUNCTION,
    WORKFLOW_FLOW_MAX_DURATION,
    WORKFLOW_STEP_FUNCTION,
    WORKFLOW_STEP_MAX_DURATION,
    introspect_workflow_triggers,
    resolve_workflow_trace_roots,
)


def _plan_trigger_function(
    loaded: LoadedQueue | LoadedSchedule, python: str, app_path: Path
) -> FunctionSpec:
    spec = loaded.spec
    assert spec.app_dir is not None
    rel_file = spec.file.relative_to(spec.app_dir).as_posix()
    app_path_source = app_path_literal(app_path)
    include = loaded.config.include
    if isinstance(loaded, LoadedQueue):
        entrypoint = QUEUE_ENTRYPOINT_SOURCE.format(
            function=spec.function, file=rel_file, app_path=app_path_source
        )
        trigger = loaded.to_vc_trigger()
        required = (normalize_dist_name("vercel-queue"),)
        include = tuple(dict.fromkeys((*include, *required)))
    else:
        entrypoint = SCHEDULE_ENTRYPOINT_SOURCE.format(
            function=spec.function,
            file=rel_file,
            app_path=app_path_source,
            name=loaded.spec.name,
        )
        trigger = {"type": SCHEDULE_TRIGGER_TYPE}
        required = ()

    config = base_vc_config(python) | function_settings(loaded.config)
    config["experimentalTriggers"] = [trigger]
    return FunctionSpec(
        name=spec.function,
        route=None,
        entrypoint=entrypoint,
        vc_config=config,
        trace_roots=tuple(
            dict.fromkeys((spec.file, *package_init_files(spec.file, spec.app_dir)))
        ),
        include=include,
        required_distributions=required,
        source_file=spec.file,
    )


def _plan_workflow_functions(
    workflows: tuple[WorkflowConfig, ...],
    project_dir: Path,
    python: str,
) -> tuple[FunctionSpec, ...]:
    if not workflows:
        return ()
    trace_roots = resolve_workflow_trace_roots(workflows, project_dir)
    flow_triggers, step_triggers = introspect_workflow_triggers(workflows, project_dir)
    entrypoints = tuple(wf.entrypoint for wf in workflows)
    imports = "\n".join(f"import {wf.module_name}  # noqa: F401" for wf in workflows)
    primary_source = trace_roots[0] if trace_roots else None
    required = (
        normalize_dist_name("vercel-workflow"),
        normalize_dist_name("vercel-queue"),
    )

    entrypoint = WORKFLOW_ENTRYPOINT_SOURCE.format(
        imports=imports, entrypoints=entrypoints
    )
    specs: list[FunctionSpec] = []
    for name, max_duration, triggers in (
        (WORKFLOW_FLOW_FUNCTION, WORKFLOW_FLOW_MAX_DURATION, flow_triggers),
        (WORKFLOW_STEP_FUNCTION, WORKFLOW_STEP_MAX_DURATION, step_triggers),
    ):
        if not triggers:
            continue
        config = base_vc_config(python)
        config["maxDuration"] = (
            max_duration
            if isinstance(max_duration, str)
            else _whole_units(max_duration, "max_duration")
        )
        config["experimentalTriggers"] = triggers
        specs.append(
            FunctionSpec(
                name=name,
                route=None,
                entrypoint=entrypoint,
                vc_config=config,
                trace_roots=trace_roots,
                include=required,
                required_distributions=required,
                source_file=primary_source,
            )
        )

    return tuple(specs)


@dataclass(frozen=True)
class TriggerPlan:
    queues: tuple[LoadedQueue, ...]
    schedules: tuple[LoadedSchedule, ...]
    functions: tuple[FunctionSpec, ...]
    schedules_config: tuple[tuple[str, dict[str, str]], ...]


def plan_triggers(
    layout: ProjectLayout,
    workflows: tuple[WorkflowConfig, ...],
    python: str,
    discovery_cache: AppDiscoveryCache,
) -> TriggerPlan:
    queues = tuple(load_all_queues(layout.app_dir, _cache=discovery_cache))
    schedules = tuple(load_all_schedules(layout.app_dir, _cache=discovery_cache))
    functions = (
        *(
            _plan_trigger_function(trigger, python, layout.app_path)
            for trigger in (*queues, *schedules)
        ),
        *_plan_workflow_functions(workflows, layout.project_dir, python),
    )
    schedules_config = tuple(
        sorted(
            ((job.schedule_name, job.to_config_schedule()) for job in schedules),
            key=lambda item: item[0],
        )
    )
    return TriggerPlan(queues, schedules, functions, schedules_config)
