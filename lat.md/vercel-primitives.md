# Vercel Primitives

Chano integrates Vercel Queues, Vercel Schedules, and Vercel Workflows alongside HTTP routes as isolated private functions with local dev and CLI support.

## Vercel Queues

Any `app/**/queue.py` module compiles into a private Vercel Queue consumer function under `_queues/`, excluded from public HTTP routing and OpenAPI.

### Queue Discovery and Validation

[[packages/chano/src/chano/queues.py#discover_queues]] scans `app/` for [[packages/chano/src/chano/queues.py#QUEUE_FILE]] (`queue.py`) via [[packages/chano/src/chano/_primitives.py#discover_app_files]] and builds [[packages/chano/src/chano/queues.py#QueueConsumer]] specs.

- **Paths and isolation**: `_group` directories are stripped from the function name (`_queues/<suffix>` using [[packages/chano/src/chano/queues.py#QUEUE_FUNCTION_PREFIX]], or `_queues/index` at `app/queue.py`), literal `Boundary(segment=...)` overrides do not change the queue name, and dynamic or catch-all segments (by name marker `name_`/`name__` or `Boundary(segment=...)`) raise `ValueError`. Queue consumers do not inherit ancestor `boundary.py` hooks (`guards`, `recover`, and `wrap` apply to HTTP routes only).
- **Handler and trigger config**: [[packages/chano/src/chano/queues.py#load_queue]] requires a non-generator callable `CONSUME` and wraps it in [[packages/chano/src/chano/params.py#Endpoint]] with `default_source="body"` so typed parameters bind from the JSON message payload alongside `Depends()`. [[packages/chano/src/chano/queues.py#read_queue_trigger]] validates module-level `topic` via [[packages/chano/src/chano/queues.py#validate_queue_topic]] (ASCII letters, digits, `_`, `-`, optionally ending with `*`, or `*` alone), `consumer` (default `"default"`, reversibly normalized via [[packages/chano/src/chano/queues.py#sanitize_queue_name]]), `retry_after` (`1..86400`), `initial_delay` (`0..86400`), and `max_concurrency` (`>= 1`) into a [[packages/chano/src/chano/queues.py#QueueTrigger]].
- **Collision checks**: [[packages/chano/src/chano/queues.py#load_all_queues]] rejects duplicate or overlapping wildcard topics (checked via [[packages/chano/src/chano/queues.py#_topics_overlap]]) registered under the same consumer group.

### Queue Runtime and Local Invocation

Deployed queue functions delegate delivery lifecycle handling to `vercel-queue`, while local dev and CLI commands invoke consumers directly in-process.

- **Deployed ASGI app**: [[packages/chano/src/chano/queues.py#create_queue_app]] accepts an optional app-relative POSIX `file` (emitted by [[packages/chano/src/chano/build.py#QUEUE_ENTRYPOINT_SOURCE]] so deployed functions skip [[packages/chano/src/chano/queues.py#discover_queues]], falling back to discovery when omitted in tests), registers the consumer via [[packages/chano/src/chano/queues.py#_register_vercel_queue_subscriber]] (`vercel.queue.subscribe` with `ByteBufferTransport` and `Message[bytes]` metadata mapped to synthetic `Request` headers via [[packages/chano/src/chano/queues.py#_headers_from_message_metadata]]), retains a strong subscriber reference in [[packages/chano/src/chano/queues.py#_BoundQueueASGIApp]], and serves callbacks via `vercel_runtime.workers.create_queue_service_app()` or [[packages/chano/src/chano/queues.py#_VercelQueueCallbackASGIApp]] (`accept_and_handle`). Returning normally acknowledges the message; raising any exception, returning a [[packages/chano/src/chano/responses.py#Failure]], or returning a `>= 400` [[packages/chano/src/chano/responses.py#Response]] triggers retries.
- **Local fallback**: When `vercel-queue` is not installed locally, [[packages/chano/src/chano/queues.py#_LocalQueueASGIApp]] rejects platform CloudEvent deliveries (`ce-type` containing `vercel.queue`, `ce-vqsmessageid`, or `ce-vqsreceipthandle`) with `500` rather than faking acknowledgement, while serving plain local JSON `POST`s via [[packages/chano/src/chano/app.py#EndpointASGIApp]].
- **Dev and CLI**: [[packages/chano/src/chano/routing.py#create_app]] attaches `app.queues`, wires [[packages/chano/src/chano/app.py#Chano#dispatch_queue]], and mounts a hidden `POST {base_path}/_chano/queues/{topic}` endpoint (`include_in_schema=False`). [[packages/chano/src/chano/queues.py#resolve_queues]] matches exact and wildcard topics plus sanitized consumer names, backing [[packages/chano/src/chano/queues.py#invoke_queue]] and `chano queue list` / `chano queue send` in [[packages/chano/src/chano/cli.py#main]].

### Queue Build Output

[[packages/chano/src/chano/build.py#_plan_queue_function]] plans one `.func` directory per `queue.py` with a `queue/v2beta` trigger and mandatory `vercel-queue` bundling.

Each spec uses [[packages/chano/src/chano/build.py#QUEUE_ENTRYPOINT_SOURCE]] (`after_backend="wait_until"`), reads standard module-level function options (`max_duration`, `memory`, `regions`, `include`), sets `experimentalTriggers` from [[packages/chano/src/chano/queues.py#QueueTrigger#to_vc_trigger]] (`type: "queue/v2beta"`, `topic`, `consumer`, and optional `retryAfterSeconds`, `initialDelaySeconds`, `maxConcurrency`), traces only `queue.py`, and lists `vercel-queue` in `required_distributions` so [[packages/chano/src/chano/build.py#emit_build]] fails fast if it is absent from the store.

## Vercel Schedules

Any `app/**/schedule.py` module compiles into a private Vercel Schedule function under `_schedules/` with a `config.json["schedules"]` entry, excluded from public HTTP routing and OpenAPI.

### Schedule Discovery and Validation

[[packages/chano/src/chano/schedules.py#discover_schedules]] scans `app/` for [[packages/chano/src/chano/schedules.py#SCHEDULE_FILE]] (`schedule.py`) and builds [[packages/chano/src/chano/schedules.py#ScheduleJob]] specs under `_schedules/`.

- **Paths and naming**: [[packages/chano/src/chano/_primitives.py#discover_app_files]] strips `_group` directories, keeps literal directory names regardless of literal `Boundary(segment=...)`, and rejects dynamic and catch-all segments (by name marker `name_`/`name__` or `Boundary(segment=...)`), and [[packages/chano/src/chano/schedules.py#discover_schedules]] sets `function` to `_schedules/<name>` ([[packages/chano/src/chano/schedules.py#SCHEDULE_FUNCTION_PREFIX]], with `index` at `app/schedule.py`). Each job's Vercel schedule identifier defaults to `job.name.replace("/", "-")` or an explicit module-level `name`, validated by [[packages/chano/src/chano/schedules.py#validate_schedule_name]] (`1..256` chars, `[A-Za-z0-9._-]`, alnum start).
- **Handler and cron validation**: [[packages/chano/src/chano/schedules.py#load_schedule]] requires a non-generator callable `RUN` and does not inherit ancestor `boundary.py` files (`guards`, `recover`, and `wrap` apply to HTTP routes only). [[packages/chano/src/chano/schedules.py#read_schedule_trigger]] validates the 5-field cron `schedule` via [[packages/chano/src/chano/schedules.py#validate_cron]] (enforcing field bounds, valid ranges/steps, and rejecting expressions that constrain both day-of-month and day-of-week) and optional IANA `timezone` via [[packages/chano/src/chano/schedules.py#validate_timezone]]. [[packages/chano/src/chano/schedules.py#load_all_schedules]] rejects duplicate logical paths and colliding schedule names.

### Schedule Runtime, Local Invocation, and Build Output

Schedules deploy as single-endpoint ASGI functions with `schedule/v1beta` triggers, while local dev and CLI invoke `schedule.py` jobs directly in-process.

- **Deployed ASGI app**: [[packages/chano/src/chano/schedules.py#create_schedule_app]] accepts optional app-relative POSIX `file` and `name` (emitted by [[packages/chano/src/chano/build.py#SCHEDULE_ENTRYPOINT_SOURCE]] so deployed functions skip [[packages/chano/src/chano/schedules.py#discover_schedules]], falling back to discovery when `file` is omitted in tests) and returns an [[packages/chano/src/chano/app.py#EndpointASGIApp]] accepting `POST` and `GET`, with `after_backend="wait_until"`, mapping raised exceptions via [[packages/chano/src/chano/app.py#error_response]] without `boundary.py`.
- **Local dev and CLI**: [[packages/chano/src/chano/routing.py#create_app]] attaches `app.schedules`, wires [[packages/chano/src/chano/app.py#Chano#run_schedule]], and mounts a hidden `POST {base_path}/_chano/schedules/{target:path}` endpoint (`include_in_schema=False`). [[packages/chano/src/chano/schedules.py#resolve_schedule]] matches by schedule name, logical path, or function path, backing [[packages/chano/src/chano/schedules.py#invoke_schedule]] and `chano schedule list` / `chano schedule run` in [[packages/chano/src/chano/cli.py#main]].
- **Build output**: [[packages/chano/src/chano/build.py#_plan_schedule_function]] emits `_schedules/<name>.func` with `experimentalTriggers: [{"type": "schedule/v1beta"}]` ([[packages/chano/src/chano/schedules.py#ScheduleTrigger#to_vc_trigger]]) and standard function options (`max_duration`, `memory`, `regions`, `include`), tracing only `schedule.py`. [[packages/chano/src/chano/build.py#emit_build]] writes top-level `schedules` (from [[packages/chano/src/chano/schedules.py#LoadedSchedule#to_config_schedule]]) to `config.json` when non-empty.

## Vercel Workflows

Projects can declare optional `vercel-workflow` registries under `[[tool.vercel.workflows]]` in `pyproject.toml` without making `vercel-workflow` a required Chano dependency.

### Workflow Configuration and Optional SDK

[[packages/chano/src/chano/config.py#_load_workflows]] parses `[[tool.vercel.workflows]]` into [[packages/chano/src/chano/config.py#WorkflowConfig]] structs stored on [[packages/chano/src/chano/config.py#ChanoConfig]].

Each entry requires `entrypoint = "module:object"` with valid dotted Python identifiers; duplicate entrypoints or malformed tables raise `ValueError`. `vercel-workflow` is never required to install or import Chano, and local `create_app` skips mounting gracefully when it is absent.

### Workflow Introspection and Build Output

[[packages/chano/src/chano/build.py#_plan_workflow_functions]] introspects live `vercel-workflow` registries and their registered `vercel.queue` subscriptions to emit workflow functions.

- **Subscription verification**: [[packages/chano/src/chano/workflows.py#introspect_workflow_triggers]] imports each entrypoint via [[packages/chano/src/chano/workflows.py#load_workflow_entrypoint]], validates its optional queue namespace via [[packages/chano/src/chano/workflows.py#validate_workflow_namespace]], verifies `http_handler` is available, and matches `vercel.queue.get_subscriptions()` entries owned by that registry ([[packages/chano/src/chano/workflows.py#_subscriptions_for_registry]]) for its flow and step topic prefixes ([[packages/chano/src/chano/workflows.py#get_workflow_topic_prefix]], [[packages/chano/src/chano/workflows.py#get_step_topic_prefix]]). Missing `vercel-workflow`/`vercel-queue` or registries without subscriptions raise `RuntimeError`.
- **Emitted functions**: Emits `.well-known/workflow/v1/flow.func` ([[packages/chano/src/chano/workflows.py#WORKFLOW_FLOW_FUNCTION]], `maxDuration: 60`) and `.well-known/workflow/v1/step.func` ([[packages/chano/src/chano/workflows.py#WORKFLOW_STEP_FUNCTION]], `maxDuration: "max"`, only when step subscriptions are registered), using [[packages/chano/src/chano/build.py#WORKFLOW_ENTRYPOINT_SOURCE]], trace roots from [[packages/chano/src/chano/workflows.py#resolve_workflow_trace_roots]], and `required_distributions = ("vercel-workflow", "vercel-queue")`. Setting `WORKFLOW_SEQUENTIAL_REPLAYS=1` ([[packages/chano/src/chano/workflows.py#is_sequential_replays_enabled]]) adds `maxConcurrency: 1` to flow triggers in [[packages/chano/src/chano/workflows.py#workflow_flow_trigger]].

### Workflow Runtime and Local Dev

Deployed workflow functions serve queue deliveries through `vercel-runtime` or `Workflows.http_handler`, and local dev mounts the workflow HTTP and manifest endpoints automatically.

- **Deployed functions**: [[packages/chano/src/chano/workflows.py#create_workflow_app]] prefers `vercel_runtime.workers.create_queue_service_app()` ([[packages/chano/src/chano/workflows.py#_try_create_queue_service_app]]) and falls back to wrapping `Workflows.http_handler` via [[packages/chano/src/chano/workflows.py#_registries_flow_asgi]] (routing multi-namespace registries by `x-vqs-queue-name` across both flow and step topic prefixes).
- **Local dev**: [[packages/chano/src/chano/workflows.py#mount_workflows]] loads configured registries and, when `vercel-workflow` is installed, mounts `/.well-known/workflow/v1/flow` and `/.well-known/workflow/v1/manifest.json` on the app via [[packages/chano/src/chano/app.py#Chano#mount_asgi]] (outside OpenAPI), registering [[packages/chano/src/chano/workflows.py#_start_workflow_world]] and [[packages/chano/src/chano/workflows.py#_close_workflow_world]] on [[packages/chano/src/chano/app.py#Chano#on_startup]] / [[packages/chano/src/chano/app.py#Chano#on_shutdown]] so `LocalWorld`'s embedded queue starts and closes cleanly in the ASGI lifespan task.
