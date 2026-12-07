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


def _plan_queue_function(
    loaded: LoadedQueue, python: str, app_path: Path
) -> FunctionSpec:
    config = base_vc_config(python) | function_settings(loaded.config)
    config["experimentalTriggers"] = [loaded.to_vc_trigger()]
    user_include = loaded.config.include
    vercel_queue = normalize_dist_name("vercel-queue")
    include = tuple(dict.fromkeys((*user_include, vercel_queue)))
    assert loaded.spec.app_dir is not None
    rel_file = loaded.spec.file.relative_to(loaded.spec.app_dir).as_posix()
    return FunctionSpec(
        name=loaded.spec.function,
        route=None,
        entrypoint=QUEUE_ENTRYPOINT_SOURCE.format(
            function=loaded.spec.function,
            file=rel_file,
            app_path=app_path_literal(app_path),
        ),
        vc_config=config,
        trace_roots=tuple(
            dict.fromkeys(
                (
                    loaded.spec.file,
                    *package_init_files(loaded.spec.file, loaded.spec.app_dir),
                )
            )
        ),
        include=include,
        required_distributions=(vercel_queue,),
        source_file=loaded.spec.file,
    )


def _plan_schedule_function(
    loaded: LoadedSchedule, python: str, app_path: Path
) -> FunctionSpec:
    config = base_vc_config(python) | function_settings(loaded.config)
    config["experimentalTriggers"] = [{"type": SCHEDULE_TRIGGER_TYPE}]
    assert loaded.spec.app_dir is not None
    rel_file = loaded.spec.file.relative_to(loaded.spec.app_dir).as_posix()
    return FunctionSpec(
        name=loaded.spec.function,
        route=None,
        entrypoint=SCHEDULE_ENTRYPOINT_SOURCE.format(
            function=loaded.spec.function,
            file=rel_file,
            app_path=app_path_literal(app_path),
            name=loaded.spec.name,
        ),
        vc_config=config,
        trace_roots=tuple(
            dict.fromkeys(
                (
                    loaded.spec.file,
                    *package_init_files(loaded.spec.file, loaded.spec.app_dir),
                )
            )
        ),
        include=loaded.config.include,
        source_file=loaded.spec.file,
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

    specs: list[FunctionSpec] = []
    if flow_triggers:
        flow_config = base_vc_config(python)
        flow_config["maxDuration"] = _whole_units(
            WORKFLOW_FLOW_MAX_DURATION, "max_duration"
        )
        flow_config["experimentalTriggers"] = flow_triggers
        specs.append(
            FunctionSpec(
                name=WORKFLOW_FLOW_FUNCTION,
                route=None,
                entrypoint=WORKFLOW_ENTRYPOINT_SOURCE.format(
                    imports=imports,
                    entrypoints=entrypoints,
                ),
                vc_config=flow_config,
                trace_roots=trace_roots,
                include=required,
                required_distributions=required,
                source_file=primary_source,
            )
        )

    if step_triggers:
        step_config = base_vc_config(python)
        step_config["maxDuration"] = WORKFLOW_STEP_MAX_DURATION
        step_config["experimentalTriggers"] = step_triggers
        specs.append(
            FunctionSpec(
                name=WORKFLOW_STEP_FUNCTION,
                route=None,
                entrypoint=WORKFLOW_ENTRYPOINT_SOURCE.format(
                    imports=imports,
                    entrypoints=entrypoints,
                ),
                vc_config=step_config,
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
        *(_plan_queue_function(queue, python, layout.app_path) for queue in queues),
        *(_plan_schedule_function(job, python, layout.app_path) for job in schedules),
        *_plan_workflow_functions(workflows, layout.project_dir, python),
    )
    schedules_config = tuple(
        sorted(
            ((job.schedule_name, job.to_config_schedule()) for job in schedules),
            key=lambda item: item[0],
        )
    )
    return TriggerPlan(queues, schedules, functions, schedules_config)
