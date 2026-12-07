# Private platform integrations

Queue consumers and scheduled jobs live in the app tree but are not public HTTP routes. Workflows come from configured SDK registries instead. [[packages/chano/src/chano/routing.py#_assemble_app|Local app assembly]] wires these integrations without adding them to the public schema.

## Queue delivery

A `queue.py` exports `CONSUME` and [[packages/chano/src/chano/module_config.py#QueueConfig|`queue = QueueConfig(topic=...)`]]. [[packages/chano/src/chano/queues.py#load_all_queues|Consumer registration]] rejects overlapping exact or wildcard topics within one consumer group; distinct groups can receive the same message.

[[packages/chano/src/chano/routing.py#_wire_dev_queues|Local dispatch]] matches the topic and optional group, then invokes consumers with the message as the request body.

[[packages/chano/src/chano/build/triggers.py#_plan_trigger_function|The build]] emits a private function with its queue trigger. [[packages/chano/src/chano/queues.py#create_queue_app|The deployed queue adapter]] registers the consumer with the SDK: the SDK owns leases and acknowledgement. Both the build trigger and SDK subscriber use the same escaped consumer name and whole-second durations. [[packages/chano/src/chano/queues.py#_make_queue_subscriber|The subscriber]] raises on a failure or error response so the SDK can retry it. A local invocation calls the handler without simulating that protocol.

## Scheduled jobs

A `schedule.py` exports `RUN` and [[packages/chano/src/chano/module_config.py#ScheduleConfig|`schedule = ScheduleConfig(cron=...)`]], with optional IANA timezone and name. The path supplies a name only when it is omitted. [[packages/chano/src/chano/schedules.py#load_schedule|The schedule loader]] validates the declaration and binds the handler as an endpoint.

[[packages/chano/src/chano/schedules.py#resolve_schedule|Local invocation]] selects a job by schedule name, logical path, or function path; it does not start a cron scheduler.

[[packages/chano/src/chano/build/triggers.py#_plan_trigger_function|The function’s schedule trigger]] and [[packages/chano/src/chano/build/emit.py#emit_build|the top-level schedule entry]] tell Vercel which function to invoke and when. Unlike an HTTP route, the job does not inherit public ancestor guards or layouts.

## Workflows

`[[tool.vercel.workflows]]` entries in `pyproject.toml` name [[packages/chano/src/chano/workflows.py#load_workflow_entrypoint|registries by `module:object`]]. With the SDK available, [[packages/chano/src/chano/workflows.py#mount_workflows|local workflow mounting]] attaches the SDK flow and manifest handlers at well-known paths outside route discovery and manages the local workflow runtime through ASGI lifespan.

[[packages/chano/src/chano/workflows.py#introspect_workflow_triggers|Build-time introspection]] reads the subscriptions actually owned by each registry; declaring a registry is not enough to invent a trigger. [[packages/chano/src/chano/build/triggers.py#_plan_workflow_functions|Flow and step function generation]] emits the corresponding function only when that kind has triggers. [[packages/chano/src/chano/workflows.py#create_workflow_app|The runtime adapter]] serves deliveries through the queue service or the registry’s HTTP handler; the SDK owns workflow execution and replay.
