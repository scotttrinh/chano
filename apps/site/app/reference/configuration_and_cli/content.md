---
title: Configuration and CLI
description: Reference for [tool.chano] configuration in pyproject.toml, CLI commands, and programmatic ASGI factories.
lede: Project-level configuration keys, CLI commands and flags for local development and Vercel builds, and programmatic ASGI entrypoints.
section: reference
order: 4
nav_title: Configuration and CLI
---

## `[tool.chano]` in `pyproject.toml`

Project-level settings live under `[tool.chano]` in `pyproject.toml` and are parsed with `tomllib` without importing route modules:

```toml
[tool.chano]
base_path = "/api"
tree_shake = true
include = ["some-dynamic-pkg"]
exclude = ["scratch/", "!.env.example"]
```

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `base_path` | `str` | `""` | URL prefix for all routes, `/docs`, `/openapi.json`, and `public/` files |
| `tree_shake` | `bool` | `True` | Bundle only traced distributions per function (`False` bundles all dependencies) |
| `include` | `list[str]` | `[]` | Python distribution names (and their dependencies) bundled into every function |
| `exclude` | `list[str]` | `[]` | Ordered gitignore-style patterns for project files in function payloads |
| `multipart` | `bool` | `False` | Enable buffered `multipart/form-data` decoding; requires the `chano[multipart]` extra |

`include` and `exclude` are not opposites: `include` names Python distributions, while `exclude` matches files relative to the project root.

Unknown keys or wrong types (strict validation) raise `ValueError`; the CLI reports them as an [error](#errors).

### `base_path` rules

- Normalized to start with `/` and never end with `/` (`"api"` and `"/api/"` both become `"/api"`; `""` and `"/"` mean no prefix).
- Segments may contain ASCII letters, digits, and `-._~!+,;=@`. Empty segments, `.`, `..`, and segments ending in `.func` are rejected.

## `[[tool.vercel.workflows]]` in `pyproject.toml`

Optional Vercel Workflows registries are configured as an array of tables in `pyproject.toml`:

```toml
[[tool.vercel.workflows]]
entrypoint = "workflows.orders:wf"
```

| Key | Type | Required | Description |
| --- | --- | --- | --- |
| `entrypoint` | `str` | Yes | Dotted `module:object` path to a `vercel.workflow.Workflows` registry |

- `vercel-workflow` is strictly optional for Chano; projects that declare `[[tool.vercel.workflows]]` must install `vercel-workflow` (and `vercel-queue`) in the build environment.
- Duplicate or malformed entrypoints raise `ValueError`.
- `chano build` inspects the registered queue subscriptions. It emits `.well-known/workflow/v1/flow.func` (`maxDuration: 60`) only for matching flow triggers, and `.well-known/workflow/v1/step.func` (`maxDuration: "max"`) only for matching step triggers. Set `WORKFLOW_SEQUENTIAL_REPLAYS=1` to emit `maxConcurrency: 1` on flow triggers.
- `chano dev` / `create_app()` mounts `/.well-known/workflow/v1/flow` and `/.well-known/workflow/v1/manifest.json` outside OpenAPI when `vercel-workflow` is installed, and skips mounting gracefully otherwise.

## CLI commands

Run `chano` from the project root, beside `pyproject.toml`. `chano --version` prints the installed version, and `chano --help` or `chano COMMAND --help` describes every flag.

### Errors

A problem you can fix in the project or its environment prints one `chano: error:` line to standard error, followed by a `hint:` line when Chano can suggest the fix, and exits with status 1:

```text
$ chano schedule run weekly
chano: error: no schedule registered matching 'weekly'
hint: available schedules: nightly
```

This covers a missing `pyproject.toml` or `app/` directory, invalid `[tool.chano]` settings and typed declarations, an unknown queue topic or schedule, an invalid `--python`, and failed build steps such as `uv` or the import check. Errors raised while discovering HTTP routes, a failing asset command, and anything else, including an exception raised by your own handler, keep their traceback. Set `CHANO_DEBUG=1` to see the traceback for every error.

In Python, these errors derive from `chano.exceptions.UserError` and carry the suggestion as `hint`.

### `chano dev`

Runs all routes, interactive Swagger UI, OpenAPI schema, and `public/` static files in a single local ASGI server with reload:

```sh
uv run chano dev [--host 127.0.0.1] [--port 8000]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind address |
| `--port` | `8000` | Bind port; `0` picks a free port |

The `chano[dev]` extra includes Uvicorn and `watchfiles`. Creating or editing a Python route or changing `pyproject.toml` reloads the app.

### `chano build`

Compiles the project into a deterministic Vercel Build Output API v3 directory:

```sh
uv run chano build [--app app] [--public public] [--python 3.14.10] [--platform x86_64-manylinux_2_28] [--output .vercel/output] [--explain FUNCTION] [--files] [--json]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--app`, `--app-dir` | `app` | Application directory |
| `--public`, `--public-dir` | `public` | Static asset directory |
| `--python` | `3.14.10` | Target Python version for vendored wheels, as `MAJOR.MINOR` or `MAJOR.MINOR.PATCH`. Vercel selects the runtime by major and minor (`python3.14` by default). |
| `--platform` | `x86_64-manylinux_2_28` | Target platform for `uv pip install`; pass `native` for the local host |
| `--output` | `.vercel/output` | Destination Build Output directory |
| `--explain` | `None` | Explain dependency decisions by function name or route directory relative to the application directory, and show exact Vercel runtime pins and their sources |
| `--files` | Off | List included and excluded project files, with their size and deciding rule |
| `--json` | Off | Emit the build output path, project payload summary, and file listing as JSON on stdout; sends human-readable diagnostics to stderr. `--files` is optional. |

The build uses `app/` for routes and `public/` for static assets by default. Relative paths are resolved from the project root, and the application directory must be inside the project. The default `public/` may be absent, but an explicitly selected public directory must exist after any configured asset build commands run.

`chano build` exports locked dependencies with `uv export --locked --no-dev` (supporting `uv` workspaces automatically), hard-links shared payloads and tree-shaken `_vendor/` trees into each `.func` directory, pre-renders static `openapi.json` and `docs.html`, and reports uncompressed function sizes against Vercel's limits.

Chano installs exact versions of `vercel-runtime` and `vercel` from the project or workspace `uv.lock`, even when the packages are locked only as dev dependencies. For each package missing from the lock, Chano uses an exact pin set by the Chano release. `--explain` identifies the version and its source.

Every function receives a copy of the project directory, including data files, SQLite databases, and `uv.lock`. The defaults skip dotfiles and dot-directories, Python bytecode and cache directories, `node_modules`, the root `dist/`, `public/`, and `tests/` directories, and any custom public asset directory inside the project. A traced import into one of those asset or root directories, or placing the app directory inside it, keeps it as application code. For dynamic imports the build cannot trace, use a negated `exclude` pattern to keep the needed files.

Chano applies `[tool.chano] exclude` after the defaults, with the last matching pattern winning. For example, `scratch/` excludes any directory with that name, `/scratch/` limits the match to the root, and `!tests/fixtures/**` restores files under those fixtures. Chano does not read `.gitignore`. Build output and temporary staging are never copied, and empty directories are not emitted.

The summary reports project file count and size per function and the number of files excluded by each rule. Chano warns about included files larger than 10 MiB because each counts against every function's 500 MB uncompressed limit.

A prerendered route's response is written byte for byte, so `Prerender` works for binary responses such as `image/png` as well as text.

### `chano routes`

Prints one tab-separated line per discovered HTTP route (`<url>\t<function>\t<file>`) in match order, applying any `base_path` configured in `[tool.chano]`. The `<function>` column is the discovery-time `Route.function` name (before build-time bundling or static prerendering):

```sh
uv run chano routes [--app app]
```

| Flag | Default | Description |
| --- | --- | --- |
| `--app`, `--app-dir` | `"app"` | Path to the `app/` directory |

### `chano queue`

Inspect or deliver messages to local `app/**/queue.py` consumers that export a `QueueConfig` as `queue`:

```sh
uv run chano queue list [--app app]
uv run chano queue send TOPIC [PAYLOAD] [--consumer GROUP] [--app app]
```

| Subcommand / Flag | Default | Description |
| --- | --- | --- |
| `list` | — | Print discovered topics, consumer groups, and `_queues/...` function paths |
| `send TOPIC [PAYLOAD]` | `"{}"` | Deliver a JSON payload string (or `-` to read stdin) to matching consumers |
| `--consumer` | `None` | Restrict `send` to one consumer group |
| `--app` | `"app"` | Path to the `app/` directory |

During `chano dev`, Chano also exposes a hidden `POST {base_path}/_chano/queues/{topic}` trigger (accepting optional `?consumer=`).

### `chano schedule`

Inspect or run local `app/**/schedule.py` jobs that export a `ScheduleConfig` as `schedule`:

```sh
uv run chano schedule list [--app app]
uv run chano schedule run TARGET [--app app]
```

| Subcommand / Flag | Default | Description |
| --- | --- | --- |
| `list` | — | Print discovered schedule jobs with their cron expressions and optional timezones |
| `run TARGET` | — | Invoke a schedule by name, logical path, or function path |
| `--app` | `"app"` | Path to the `app/` directory |

During `chano dev`, Chano also exposes a hidden `POST {base_path}/_chano/schedules/{target}` trigger.

## Programmatic factories

For testing (for example with `httpx.AsyncClient(transport=httpx.ASGITransport(app=app))`) or custom ASGI hosting:

- `create_app(app_dir="app", *, public_dir=None, base_path=None) -> Chano`: discovers all routes, enables `/docs` and `/openapi.json`, serves optional `public_dir`, and wires local queue/schedule triggers (`app.dispatch_queue`, `app.run_schedule`) and optional workflow mounts.
- `invoke_queue(app_dir, topic, payload, *, consumer=None, headers=None)` and `invoke_schedule(app_dir, target, *, headers=None)`: async helpers to invoke local queues and schedules in tests.
- `load_config(pyproject) -> ChanoConfig`: reads and validates `[tool.chano]` and `[[tool.vercel.workflows]]` from a `pyproject.toml` path.

To test a route as it is deployed, with only its own function's routes and docs disabled, import `create_route_app(app_dir, function, *, base_path=None)` or `create_bundle_app(app_dir, functions, *, base_path=None)` from `chano.routing`.

Generated function entrypoints use `chano.routing.create_resolved_app`, `chano.queues.create_queue_app`, `chano.schedules.create_schedule_app`, and `chano.workflows.create_workflow_app`. These are build internals, not part of the `chano` namespace, and may change between releases.
