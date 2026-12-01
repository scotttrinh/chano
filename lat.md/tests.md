---
lat:
  require-code-mention: true
---
# Tests

Test specifications for Chano, anchored to [[tests]].

## Routes and parameters

Verify basic routing, query/path parameter binding, `HEAD` handling, `405` `Allow` headers, and `404` responses.

## Validation errors

Verify `422` `RequestValidationError` responses and `loc` paths for invalid path types, missing body fields, `msgspec.Meta` constraints, malformed JSON, and missing required bodies.

## Body and dependencies

Verify JSON body decoding alongside `Depends` and `HTTPBearer` resolution, a missing credential's `401` with `WWW-Authenticate: Bearer`, and a wrong token's `Unauthorized` `401`.

## Dev docs and static files

Verify `public/` static file serving, raw-scope path traversal and trailing-slash rejection (`404`), `/docs` Swagger UI, and `/openapi.json` schema generation including summaries, parameters, `$ref` schemas, and `Meta` constraints.

It also checks the hello `PUT`'s bearer `security` and declared `401`, with no `authorization` header parameter and no `security` on the public `GET`.

## Project config

Verify [[packages/chano/src/chano/config.py#load_config]] and [[packages/chano/src/chano/config.py#normalize_base_path]] parsing, normalization, and validation errors.

### Defaults and keys

Verify default [[packages/chano/src/chano/config.py#ChanoConfig]] values, explicit `[tool.chano]` keys, NUL and `.func` rejection, and `.funcs` acceptance.

### Base path normalization

Verify [[packages/chano/src/chano/config.py#ChanoConfig]] normalizes empty, root, trailing-slash, nested, and punctuation-bearing `base_path` values.

### Invalid tool.chano table

Verify unknown keys, wrong types, control characters, `%`, quotes, `\`, `<>`, `$`, non-ASCII, and `.func` segments raise `ValueError`.

### Invalid tool table

Verify non-table `tool` and `tool.chano` values raise `ValueError` referencing `[tool.chano]`.

## Prefixed dev routing

Verify a `base_path = "/api/"` project served by `create_app` picks up the config: prefixed routes, static files, docs and `openapi.json` paths, and JSON 404s outside the prefix.

Uses `isolated_project_imports`. Also checks raw-scope traversal rejection (httpx would normalize `..`), that `/api/` misses the root route, and that an explicit `base_path=""` overrides the config.

## Root path reconstruction

Verify [[packages/chano/src/chano/requests.py#Request#path]] joins `root_path + path` with the prefix-root exception and no `startswith` check, and that routing matches the reconstructed path.

### Request path joining

Verify `Request.path` joins `root_path` and `path` across empty, prefixed, trailing-slash, `/apiary`, and missing `root_path` scopes.

### Routing with root_path

Verify `create_app` and `create_route_app` route requests using the reconstructed path and return JSON 404s for unstripped or double-prefixed misses.

## Dev routing priority

Verify a prefixed catch-all route does not shadow `/api/docs.html`, `/api/openapi.json` or `/api/hello.txt` in dev, while literal routes still win: a `POST`-only `app/docs/route.py` makes `GET /api/docs` a `405`.

Raw scopes check that trailing slashes, symlink loops, `..` and NUL bytes fall through to the catch-all instead of serving a file or returning `500`.

## Dev docs precedence

Verify dev follows the build's file precedence: `public/docs` beats the Swagger UI on `/api/docs`, while generated `docs.html` and `openapi.json` beat their `public/` copies.

Non-`GET`/`HEAD` requests to those files get `405` with `Allow: GET, HEAD` before generating the OpenAPI schema or reading static file bytes, instead of reaching a `POST` catch-all, and without `public/docs` the docs path serves Swagger.

## Route load cache

Verify [[packages/chano/src/chano/routing.py#Route#load]] returns one module for a file discovered under two prefixes, and that a failing import removes the failing route entry from `sys.modules` and raises again on retry.

## Route segments

Verify `Route.segments` lists the directories from `app/` to the route's own directory, root to leaf, for the root route, nested routes, `_group` directories, and `id_` and `path__` segments, with and without `base_path`.

## Segment module loading

Verify [[packages/chano/src/chano/_primitives.py#load_module]] runs a segment file once when two sibling routes load it, shares the cache with [[packages/chano/src/chano/routing.py#Route#load]], and leaves `sys.modules` clean after a failing import that raises again on retry.

## Ancestor segment loading

Verify [[packages/chano/src/chano/routing.py#Route#load_segments]] loads only the route's own ancestor files, root to leaf, skipping a sibling directory's file and missing files, and that routes sharing an ancestor (including through a route group) reuse its module.

## Middleware

Exercise `boundary.py` `wrap` chains ([[routing#Boundary]]); each request test runs against both [[packages/chano/src/chano/routing.py#create_app]] and [[packages/chano/src/chano/routing.py#create_route_app]] to prove parity.

### Runs outer to inner

Root, `_group` and leaf wrappers enter outermost first, the handler runs, and they exit in reverse; a sibling outside the group runs only the root's wrapper.

### Short-circuits

A wrapper that returns a response without calling `call_next` skips inner wrappers and the handler; outer wrappers still see its response.

### Sees the error response

A handler's `Unauthorized` 401 (with headers), a query `RequestValidationError` 422, and an unhandled 500 reach every wrapper as a `Response` from `call_next`, which can still edit it.

### Middleware errors get the default mapping

`Failure`, `RequestValidationError` and other exceptions raised by a wrapper propagate past outer wrappers and become JSON 403 with headers, JSON 422, and plain-text 500.

### Skips unmatched paths but runs on 405

A 404 runs no wrapper. A literal route's 405 runs its chain; a path matching two dynamic routes is the first one's 405 through its chain, as the platform's first rewrite would send it, not the later catch-all.

### Skips dev files

In `create_app`, `public_dir` files, `openapi.json`, and a docs 405 are served without running any wrapper.

## Boundary

Exercise `boundary.py` loading, recover matching, conflict checks, and OpenAPI replacement ([[routing#Boundary]]).

### Invalid boundary.py

A `boundary.py` with no `boundary` or a non-`Boundary` value makes both factories raise `TypeError` naming the file.

### Non-response wrap result

A `wrap` function that returns something other than a `Response` becomes a plain-text 500 under both factories.

### Conflicting boundaries for one path

Two route files with the same URL path but different ancestor `boundary.py` chains make `create_app` raise `ValueError` instead of picking one chain.

### Awaitable recover handlers

A recover callable instance with `async def __call__` and a sync wrapper returning a coroutine both handle the error at the nearest boundary without unawaited-coroutine warnings, and a bare `raise` in the awaited body reaches the ancestor.

### Recover matching and order

Verify recover matches by exception class and `Failure[ContentType]`, runs nearest folder first then list order, passes raised exceptions outward, handles returned failures, and skips wrapper errors.

### OpenAPI recover replacement

Verify fixed-status `Outcome` recover functions replace matching documented `Failure` responses (such as `RequestValidationError` -> `ApiUnprocessable`), respect earlier catch-all precedence, and never rewrite non-`Failure` outcomes.

### Local schedule runner ignores boundary

Verify local schedule execution (`run_schedule`) ignores ancestor `boundary.py` (`guards`, `recover`, and `wrap`), returning a returned `Failure` directly and letting raised exceptions propagate.

### HTTP-only boundary scoping for queues and schedules

Verify an ancestor `boundary.py` applies `guards`, `recover`, and `wrap` to `route.py` while `queue.py` and `schedule.py` ignore it at runtime and exclude it from build `trace_roots` and vendored packages.

## Error boundaries

Exercise `boundary.py` `recover` chains ([[routing#Boundary]]) with sync root and leaf handlers and an async `_group` handler; request tests run against both factories to prove parity.

### Nearest recover wins

The leaf-most recover function (sync for `/admin`, async for `/other`, root for `/plain`) handles a handler error, a 422 and a 405; wrappers see its response, and successful requests skip it.

### Re-raising passes to the next ancestor

A bare `raise` passes the same exception to the next ancestor, a new exception replaces it even through a later bare `raise` (sync or async), and past the root the default mapping renders the last exception.

### Unhandled errors get the default mapping

When every recover function re-raises the result is a plain-text 500 seen by wrappers; a project without `boundary.py` keeps the JSON 401 with headers, 422, and plain-text 500.

### Wrapper errors skip recover

Exceptions raised by wrappers get the default 500, 403 and 422 without running any recover function, and a 404 runs no segment file.

### Non-response result

A recover function returning `None` passes a `TypeError` to the next ancestor; if every handler does, the result is a plain-text 500.

## Route module isolation

Verify `app/route.py` in two projects loads two modules, and that `base_path = "/v1+"` keeps `app/route.py` and `app/!/route.py` apart: modules are keyed by file, not by the function path.

## Symlinked app directory

Verify a project whose `app` symlinks to `src/app` reads `base_path` from the root `pyproject.toml` in `create_app`, `create_route_app` and `plan_build`.

## Build plan

Verify [[packages/chano/src/chano/build.py#plan_build]] on a temporary project without writing output: paths, functions, entrypoints, `.vc-config.json` overrides, generated docs, and `config.json` routes.

The `isolated_project_imports` fixture restores `sys.path` and evicts non-installed modules added to `sys.modules` while keeping installed environment modules (stdlib, site-packages, built-in, and frozen). The test session never writes bytecode.

## Build emit

Verify [[packages/chano/src/chano/build.py#emit_build]] (with vendoring stubbed) preserves `copytree` semantics for `public/` (symlinks, modes, late files/dirs) and clones route config safely.

Checks mutable `regions` isolation, mixed dict keys, and values whose `__deepcopy__` raises.

## Build output layout

Verify `.vercel/output` `config.json` rewrites, static docs/assets, per-route `.func` directories, `.vc-config.json` overrides, and `_vendor` contents (`chano`, `msgspec`, `vercel`, and no `uvicorn`).

## Built function invocation

Verify built `.func` directories execute standalone via `vc_handler` with `python -S` using only vendored dependencies, handle their own route, and return `404` for other routes and `/docs`.

## Prefixed build output

Verify a real build of a `base_path = "/api/"` project: prefixed `config.json` rewrites, `static/api/` files and docs, `functions/api.func`-style paths, and standalone invocation under the prefix.

Dependencies are vendored from `examples/hello`'s lock, since the temporary project has none. The module-scoped `prefixed_output` fixture restores `sys.path`, `sys.modules` and bytecode writes after building.

## Prefixed build without public

Verify a prefixed build with no `public/` writes only `static/api/` docs, and that a `public/` created while route modules import is still copied under `static/api/`.

## Custom build output directory

Verify [[packages/chano/src/chano/build.py#plan_build]], [[packages/chano/src/chano/build.py#build]], and [[packages/chano/src/chano/cli.py#main]] (`--output`) handle custom output paths and reject unsafe overlapping directories.

### Custom output directory

Verify builds to paths outside or inside `project_dir` do not create `.vercel/output` and never leak output or `.chano-*` staging directories into `.func` payloads.

### Rejects overlapping output directory

Verify [[packages/chano/src/chano/build.py#plan_build]] rejects output directories containing the project or overlapping `app/` or `public/` with `ValueError` before deleting files.

## Locked lockfile

Verify [[packages/chano/src/chano/build.py#build]] fails with `RuntimeError` when `uv.lock` is stale relative to `pyproject.toml` or missing, without modifying `uv.lock`.

## Deterministic build output

Verify repeated builds of the same project into separate directories produce byte-for-byte identical trees and that `config.json`, `openapi.json`, and `.vc-config.json` serialize with sorted keys.

## Workspace discovery

Verify [[packages/chano/src/chano/build.py#plan_build]] finds the nearest `[tool.uv.workspace]` with `uv.lock`, stops at standalone `uv.lock` boundaries, sets `package` from `[project].name` in workspaces (`None` outside), and rejects unnamed workspace projects.

Covers ancestors missing `uv.lock` or `[tool.uv.workspace]`, standalone projects or ancestors with their own `uv.lock` under a workspace root, nested workspaces where the nearest match wins, a non-virtual workspace root acting as a service, and `ValueError` rejection for unnamed workspace members or virtual roots.

## Workspace build

Verify [[packages/chano/src/chano/build.py#build]] on a uv workspace with `apps/api`, `packages/core`, and an unrelated `apps/worker`/`packages/unused` sibling resolves `workspace_root`, vendors `core` non-editably, omits `api` and `unused`, and serves `core` via `vc_handler`.

## Full-stack example build

Verify [[examples/fullstack]] declares the Vercel Services config and Python 3.13 pin, builds [[examples/fullstack/backend]] as a uv workspace member under `/api`, emits prefixed docs/static/functions without `uvicorn` in `_vendor/`, and invokes each built function standalone.

## Dev requires uvicorn

Verify [[packages/chano/src/chano/cli.py#main]] exits with a `SystemExit` message pointing to `chano[dev]` when `chano dev` cannot import `uvicorn`.

## Store index

Verify [[packages/chano/src/chano/_store.py#normalize_dist_name]] and [[packages/chano/src/chano/_store.py#index_store]] record PEP 503 names, in-store `RECORD` paths, top-level import names, `Requires-Dist` names, and byte sizes.

Covers a synthetic store fixture (including `top_level.txt`, namespace packages, quoted CSV paths, escaped/absolute `RECORD` entries, excluded `*.dist-info`/`*.data`/`__pycache__`/`bin/`, and missing stores) and the real `_vendor/` from `examples/hello`.

## Build size report and limits

Verify [[packages/chano/src/chano/_report.py#SIZE_WARN_BYTES]], [[packages/chano/src/chano/_report.py#SIZE_LIMIT_BYTES]], per-function size and distribution count reporting in [[packages/chano/src/chano/build.py#build]] and [[packages/chano/src/chano/cli.py#main]], warnings above the warn threshold, and `RuntimeError` failure above the limit.

Lowers thresholds via `monkeypatch` to confirm warning messages name the largest distributions in descending size order while letting the build succeed, and that exceeding the fail limit raises `RuntimeError` naming the oversized function and largest distributions.

## Per-function tree-shaking

Verify [[packages/chano/src/chano/build.py#build]] on a multi-package uv workspace bundles only each route's traced dependencies plus `chano`, `vercel-runtime`, and their closures, invokes every built function standalone via `vc_handler`, and honors `include` and `tree_shake = false`.

Covers recursive project helpers with relative imports and cycles, transitive `Requires-Dist`, lazy imports inside handlers, skipped `TYPE_CHECKING` blocks, `importlib.import_module` and `__import__` string literals, route and project `include`, hard-linking across functions, per-function reported distribution counts, and `tree_shake = false` restoring the full store.

## Import tracer and closure

Verify [[packages/chano/src/chano/_trace.py#_trace_function_chains]], [[packages/chano/src/chano/_trace.py#_resolve_closure_with_reasons]], [[packages/chano/src/chano/_trace.py#ALWAYS_INCLUDED]], and [[packages/chano/src/chano/build.py#_read_module_include]] handle tracer, closure, size-report, and validation edge cases against a synthetic store.

Covers `vercel` inclusion with its closure, cyclic `Requires-Dist`, namespace packages in the store and project helpers, package `__init__.py` tracing, `if TYPE_CHECKING:` `else` branches and `if not TYPE_CHECKING:`, aliased/relative `importlib.import_module`, unknown/stdlib ignores, per-function size warnings, and `ValueError` on invalid route `include`.

## Segment files as trace roots

Verify [[packages/chano/src/chano/build.py#plan_build]] adds each route's ancestor `boundary.py` files to its `trace_roots`, so their dependencies are bundled only under that subtree.

A dependency imported only by `app/admin/boundary.py` (directly or through a project helper) lands in every HTTP route function (`route.py`) under `app/admin/`, including route-group and dynamic descendants, but not in sibling routes, `queue.py`, or `schedule.py`; a sibling's own `boundary.py` never enters an admin function's roots. `--explain` names the segment file at the head of each reason chain.

## Build-time import check

Verify [[packages/chano/src/chano/build.py#build]] with `platform=None` fails with a `RuntimeError` naming the function, missing module, and `include` when a route imports a workspace package by computed name, and succeeds once added to route or project `include`.

Also verifies `PYTHONPATH` is ignored by `-I` and no `__pycache__` directories are written into built functions.

## Import check platform matching

Verify [[packages/chano/src/chano/_importcheck.py#_check_function_imports]] skips with a printed message (without invoking `uv python find`) when `plan.platform` does not match the host OS/architecture, and runs when it matches.

## Import check target interpreter

Verify [[packages/chano/src/chano/_importcheck.py#_check_function_imports]] executes the interpreter returned by `uv python find <python>` with `-I` instead of `sys.executable`, and skips with a printed message when `uv python find` finds none.

## Build explain

Verify `chano build --explain <function>` (via [[packages/chano/src/chano/cli.py#main]] and [[packages/chano/src/chano/build.py#build]]) prints reason chains for included distributions and lists excluded ones.

Covers direct and helper-file traced imports, multi-hop transitive `Requires-Dist` chains, always-included packages and their dependencies, route and project `include`, excluded distributions omitted from `_vendor/`, `.func` suffix normalization, `tree_shake = false`, and `ValueError` on unknown function names without modifying an existing output directory.

## Streaming responses

Verify [[packages/chano/src/chano/responses.py#StreamingResponse]] and [[packages/chano/src/chano/responses.py#SSEResponse]] streaming chunk order and `HEAD` handling.

### Streams chunks in order

Verify async-generator, sync-generator, and list chunks stream in order (`str` as UTF-8) with `more_body: True`, a final empty body, and no `content-length`.

### HEAD skips producer

Verify `HEAD` on `StreamingResponse` and `SSEResponse` sends `200` headers and an empty final body without stepping a generator or calling `__iter__`/`__aiter__`.

## Streaming disconnect

Verify an `http.disconnect` from `receive` during an endless stream cancels the producer and closes both async and sync generators (their `finally` runs), with chunks still sent in order and no final `more_body: False` message.

## SSE framing

Verify [[packages/chano/src/chano/responses.py#SSEResponse]] headers and framing for `ServerSentEvent` fields, multi-line data, and `str`, dict and `msgspec.Struct` events.

Also covers raw `None` as `data: null` versus data-less `ServerSentEvent`s, `: ping` lines while the source is idle, sync iterables, and `ValueError` for newlines in `event`/`id`.

## Streaming fast producer disconnect

Verify a disconnect that becomes ready after the first chunk stops a 10,000-chunk producer early even when neither the producer nor `send` suspends, and the generator is closed.

## Streaming receive errors

Verify an exception raised by `receive()` while streaming closes the producer and propagates out of the response instead of returning normally.

## Streaming cancellation during cleanup

Verify that cancelling the request while a disconnect is closing the producer waits for the producer's `finally` to finish, then raises `CancelledError` rather than `RuntimeError` from `aclose()`.

## SSE headers and ping validation

Verify [[packages/chano/src/chano/responses.py#SSEResponse]] header enforcement and `ping` validation.

### Enforces SSE headers

Verify `SSEResponse` always sends `content-type: text/event-stream` and `cache-control: no-cache` over caller headers and accepts `None` or positive `ping`.

### Rejects invalid ping

Verify `SSEResponse` rejects zero, negative, and non-finite `ping` values with `ValueError`.

## Request body streaming

Verify [[packages/chano/src/chano/requests.py#Request#stream]], [[packages/chano/src/chano/exceptions.py#ClientDisconnect]], and [[packages/chano/src/chano/requests.py#Request#_response_receive]] coordination through ASGI.

### Streams chunks incrementally

Verify `request.stream()` delivers each non-empty chunk to the handler before the next ASGI `http.request` message is produced, skipping empty chunks.

### Empty body yields zero chunks

Verify `request.stream()` yields zero chunks when the ASGI `http.request` body is empty.

### Stream after body yields cached bytes

Verify calling `request.stream()` after `await request.body()` yields the cached payload for non-empty bodies and zero chunks for an empty body.

### Consumed stream raises RuntimeError

Verify reading a second time via `request.stream()` or `await request.body()` after streaming raises `RuntimeError("Stream consumed")`.

### Disconnect raises ClientDisconnect

Verify an `http.disconnect` message during `request.stream()` or `await request.body()` raises [[packages/chano/src/chano/exceptions.py#ClientDisconnect]].

### Unexpected ASGI message raises RuntimeError

Verify an unrecognized ASGI message type during `request.stream()` raises `RuntimeError`.

### Full-duplex echo with StreamingResponse

Verify `StreamingResponse(request.stream())` through `Chano` echoes every chunk in order without `_listen_for_disconnect` stealing `http.request` messages.

### Disconnect after stream cancels response

Verify `http.disconnect` arriving after `request.stream()` finishes still cancels a continuing `StreamingResponse` producer and runs its cleanup.

### Disconnect during stream stops response

Verify a disconnect seen by `request.stream()` is replayed to `StreamingResponse`'s disconnect listener without calling the underlying ASGI `receive` again.

### SSEResponse receives all request stream chunks

Verify `SSEResponse(request.stream())` receives every `http.request` chunk without `_listen_for_disconnect` stealing messages before the inner SSE task starts.

### Disconnect while paused on terminal chunk

Verify `http.disconnect` still cancels a `StreamingResponse` producer that pauses after receiving the terminal (`more_body=False`) chunk from `request.stream()`.

### StreamingResponse ignores ClientDisconnect

Verify a direct `StreamingResponse(request.stream())` sends chunks received before disconnect and exits cleanly without re-raising `ClientDisconnect`.

### Lazy stream after await loses no chunks

Verify a `StreamingResponse` producer that calls `request.stream()` lazily after an `await` receives every `http.request` chunk without losing any to `_listen_for_disconnect`.

### Backpressure prevents draining receive ahead

Verify `StreamingResponse(request.stream())` does not drain upcoming `http.request` frames from `receive()` while `send()` is blocked on an earlier chunk.

## Request cookies

Verify [[packages/chano/src/chano/requests.py#Request#cookies]] for a missing or empty header, several cookies, stray whitespace and `;`, `=` in values, quoted and escaped values, name-less pairs, several `cookie` headers, and first-wins repeats.

## Cookie parameters

Verify `Cookie()` binding in handlers and dependencies with defaults, `alias`, `int` coercion, `422` `loc: ["cookie", name]` errors, the `chano` export, and OpenAPI `in: cookie` parameters.

## Set-cookie headers

Verify through the ASGI boundary that [[packages/chano/src/chano/responses.py#Response#set_cookie]] and `delete_cookie` send secure defaults and every attribute, each `set-cookie` as its own raw header tuple after the single-valued headers.

Also covers `ValueError` for a bad name or `samesite`, and `TypeError` for `delete_cookie` keywords beyond the spec's `path` and `domain`.

## Set-cookie on every response type

Verify `JSONResponse`, `StreamingResponse` and `SSEResponse` each send two separate `set-cookie` headers through the ASGI boundary.

## Set-cookie encoding

Verify `set_cookie` rejects non-Latin-1 values, non-ASCII `path`/`domain`/`expires`, and `;` or newlines in attributes with `ValueError`, and that an app doing so sends a complete `500` rather than failing while sending headers.

## Cookie round trip

Verify cookies set through an app, including empty values and ones with spaces, `=`, quotes, backslashes, `;`, `,` and Latin-1 text, come back intact through `Cookie()` and `request.cookies` when sent back.

## Platform metadata from Vercel headers

Verify `request.id`, `request.ip` and `request.geo` read `x-vercel-id`, `x-real-ip` and every `x-vercel-ip-*` field, percent-decoding `city` (including non-ASCII), and that `Geo` is exported from `chano` and `chano.requests`.

## Platform client IP sources

Verify [[packages/chano/src/chano/requests.py#Request#ip]] prefers `x-real-ip`, then the first trimmed `x-forwarded-for` entry over the ASGI client, then the client host, and is `None` when `client` is missing or empty.

## Platform metadata dev fallbacks

Verify that without Vercel headers `request.id` is a UUID4 hex string, stable on one request and distinct across requests, `ip` is the client host, and `geo` is an all-`None` `Geo`.

## Platform metadata through create_app

Verify a `route.py` handler taking `Request` sees Vercel header metadata through `create_app`, and without the headers gets distinct generated ids, the ASGI client host and an all-`None` geo.

## Platform client IP from repeated forwarded headers

Verify that with two raw `x-forwarded-for` header tuples [[packages/chano/src/chano/requests.py#Request#ip]] returns the first entry of the first line, while `request.headers` still keeps the last value.

## Platform request id under concurrent reads

Verify that threads released together by a barrier all read the same generated `request.id` from one `Request`, repeated over many requests to expose races.

## Hidden routes leave the schema

Verify `@openapi(include_in_schema=False)` hides individual methods or whole routes and exclusive schemas from dev and built `openapi.json`, while keeping sibling methods, shared schemas, and request serving.

## Schema with only hidden routes

Verify that when every route handler is hidden via `@openapi(include_in_schema=False)`, `openapi.json` has empty `paths` and no `components`, while the hidden route still answers requests.

## Invalid openapi metadata

Verify invalid argument types passed to [[packages/chano/src/chano/openapi.py#openapi]] (such as non-`bool` `include_in_schema`/`deprecated`, non-`str` text fields, string or non-`str` `tags`, or non-mapping/non-`str`-key `openapi_extra`) raise `TypeError` naming the field at decoration time.

## OpenAPI decorator metadata

Verify [[packages/chano/src/chano/openapi.py#openapi]] sets `summary`, `description`, `operation_id`, `tags`, `deprecated`, `response_description`, and deep-merged `openapi_extra`, supports stacking with outer winning, and ignores module-level `include_in_schema`.

## Explicit security and responses

Verify a protected operation references one `HTTPBearer` scheme in `security` with no credential header parameter, a public sibling has no `security`, and `Outcome` return annotations document `401`/`403` alongside `200`/`422`.

The same project checks that a dependency raising if called still documents its scheme and `HTTPBearer`'s `401`, that a hidden protected route leaks no scheme into `components.securitySchemes`, that the build's static `openapi.json` matches dev, and that the protected route enforces its token.

## HTTP bearer credentials

Verify `HTTPBearer` returns the stripped token for a case-insensitive `Bearer` credential and answers missing, empty, malformed or non-bearer credentials with `401` and `WWW-Authenticate: Bearer`.

## HTTP bearer scheme names

Verify `HTTPBearer` names outside the OpenAPI component-name pattern (empty, spaces, `/`, `:`, non-ASCII) raise `ValueError` at declaration, while valid names become `components.securitySchemes` keys.

## Declared response precedence

Verify through the generated schema that a handler's outcome docstring beats its dependencies, and a direct dependency beats a nested one in an earlier parameter.

## Inherited typed dependencies

Verify `boundary.py` guards on a project with a protected `_group`, a nested `admin` guard, a handler requesting the inherited callable, a newly added route and a public sibling.

### Run root to leaf before the handler

Under both factories, independent checks prove the group's run before the admin directory's and the handler, once per request even though the admin check and handler `Depends` on them; the new route inherits both and the sibling runs none.

### Rejection stops the handler

Under both factories, a missing bearer token (`401`) or a non-admin (`403`) answers through the group's `boundary.py` recover function before the handler runs, keeping `WWW-Authenticate`.

### Check validation stops the handler

Verify a check whose own query input fails validation answers `422` naming only that input, and neither the check nor the handler runs.

### No check without a selected handler

Under both factories, a 405 on a protected route and a 404 under a protected directory run no inherited check.

### Documented once without running

Verify protected operations document one bearer `security` requirement, one shared `tenant` input, no `authorization` header and the checks' `401`/`403`, without calling a check.

The build's `openapi.json` matches dev, and the public sibling documents no security, parameters or error responses.

### Declared response precedence

Verify a repeated outcome status prefers the handler, then its direct dependency, then inherited checks nearest segment first and, within a segment, the first declared.

### Async callable checks

Verify an inherited check that is an instance with `async def __call__`, or a sync callable returning a coroutine, is awaited and its `403` stops the handler, and an async callable `Depends` yields its value.

### Unhashable callable checks

Verify a non-frozen dataclass instance works as an inherited check and as the handler's `Depends` under both factories: it runs once per request, rejects, and documents its header once.

### Shared input stays required

Verify an input optional in a check but required by the handler is documented as required, matching the `422` when it is omitted.

### Distinct equal callables

Verify two distinct inherited checks that compare equal (frozen dataclasses) both run, so the second one's `403` stops the handler.

### Bound method checks run once

Verify a bound method used as an inherited check and as the handler's `Depends` runs once per request, though each `obj.method` access makes a new object.

### Shared inputs keep every constraint

Verify a query parameter and a keyed body field read by a check and the handler with different constraints document the `allOf` of both, matching requests rejected by either.

Identical schemas stay a single schema, and an input is required if any consumer requires it.

### Generator checks are rejected

Verify sync and async generator functions, and instances whose `__call__` is one, fail `add_route` and both factories with a `TypeError`, instead of being called and skipped.

### Mixed list and scalar query inputs

Verify a query input read as `list[int]` by a check and as `int` by the handler makes schema generation raise `ValueError`, while the same list shape everywhere stays one input.

### Keyed body list and scalar consumers

Verify a keyed body field read as `Any` by a check and `list[int]` by the handler documents both schemas without raising, matching a list body accepted and a scalar rejected.

### Checks returning generators fail closed

Verify `functools.wraps` wrappers returning a generator or async generator, including one already cached by an earlier check's `Depends`, fail the request without running the handler.

### Header names are case-insensitive

Verify `X-Key` in a check and `x-key` in the handler document one header, required, with both schemas, matching requests rejected by either consumer.

### Body consumers across checks

Verify whole-body consumers and a multi-field check document the request body as `allOf` of their schemas, a body satisfying all succeeds and one missing a key fails, and a lone consumer keeps its plain schema.

### Shared inputs are documented once

Verify an input reached through several dependencies and an inherited check, or a dependency used twice, is documented as one parameter while requests still resolve it.

### Trace roots and bundling

Verify a group's `boundary.py` is a trace root of the functions beneath it, its package is bundled only there and not into the sibling, and the built schema documents the guard's header and `403`.

## Lazy values

Tests for [[packages/chano/src/chano/params.py#lazy]]: one creation per process for sync and async factories, retry after failure, and use as a dependency.

### Sync lazy creates once

Verify 16 threads released by a barrier get the same value from one `factory` call, including `None` and falsy values, and later calls reuse it.

### Async lazy creates once

Verify `asyncio.gather` callers share one creation, the callable is a coroutine function, and the value is reused from later event loops without calling `factory` again.

### Failed creation is not cached

Verify a sync `factory` that raises is retried on the next call, and that async callers sharing a failed attempt all get its error while the next call starts a fresh attempt.

### Cancelled waiter keeps creation

Verify cancelling one caller awaiting an async creation does not cancel it: another caller still gets the value and `factory` runs once.

### Lazy as a dependency

Verify sync and async `lazy` callables work with `Depends` (as a default and in `Annotated`) in sync and async handlers through `create_app`, creating once across requests and adding no OpenAPI parameters from the factory's own defaults.

### Lazy exports

Verify `lazy` is exported from `chano` and `chano.params`, and that a sync `lazy` callable has an empty signature and is not a coroutine function.

### Async lazy across event loops

Verify two threads each running `asyncio.run` share one in-flight async creation started on the other thread's loop, get the same value, and call `factory` once.

The second loop sets an event via `call_soon` just before awaiting, so the creation is only released once that caller is suspended on it.

### Async callable instance factory

Verify `Depends(lazy(Pool()))` where `Pool` has `async def __call__` awaits the factory through `create_app`, returning its value rather than a coroutine, created once across requests.

### Async factory raising synchronously

Verify a `markcoroutinefunction` factory that raises before returning an awaitable fails that call, leaves no unresolved attempt behind, and lets the next call create the value.

### Creation outlives its initiator

Verify that after the initiating caller is cancelled and dropped and `gc.collect()` runs, the creation task survives (its awaited future is only weakly referenced by the test), another caller gets the value, and asyncio logs no errors.

### Abandoned waiter after failure

Verify that when a cancelled caller's creation later fails, an active caller still gets the error and asyncio logs no unretrieved-exception error after `gc.collect()`.

## Lazy Pydantic model detection

Tests for [[packages/chano/src/chano/_pydantic.py#is_pydantic_model]] and [[packages/chano/src/chano/params.py#_is_model]] body-source inference without importing `pydantic`.

### Msgspec routes never import pydantic

Verify in a fresh subprocess with a rejecting `sys.meta_path` finder that serving a `msgspec.Struct` JSON route, an `SSEResponse` route, and `/openapi.json` never import `pydantic`.

### BaseModel parameter infers body source

Verify over HTTP that unmarked and `Annotated` `pydantic.BaseModel` parameters report missing-input `422` errors at `["body"]`, while explicit `Query()` overrides and plain classes report missing-input `422` errors at `["query", ...]`.

## Pydantic request validation

Tests for cached `pydantic.TypeAdapter` decoding, validation, and `422` error mapping across HTTP endpoints.

### Body binding for BaseModel shapes

Verify over HTTP that single `BaseModel`, `Annotated[BaseModel, ...]`, multiple embedded `BaseModel` fields, optional/defaulted `BaseModel` with empty bodies, and `list[BaseModel]` all validate and bind.

### Invalid payloads and malformed JSON

Verify over HTTP that invalid single, nested, `list[BaseModel]`, and strict embedded `BaseModel` payloads, empty required bodies, and malformed JSON return `422` with field-level `loc` paths and messages.

### Cached TypeAdapter and containers

Verify that `pydantic.TypeAdapter` is built once per Pydantic-backed field at route registration and reused across requests, and that `dict[str, BaseModel]` bodies and string-sourced `Query()` models validate with `strict=False`.

### Specialized TypeAliasType and strict JSON

Verify that a specialized `TypeAliasType` wrapping a `BaseModel` (`type Payload[T] = tuple[T, Item]`) caches a `TypeAdapter` and binds over HTTP, and that a strict `BaseModel` `date` field validates via `validate_json(raw)` from raw JSON bytes.

## Pydantic responses and OpenAPI

Tests for lazy `pydantic.BaseModel` JSON/SSE response serialization and OpenAPI 3.1 schema generation in dev and build outputs.

### JSON and SSE serialization

Verify over HTTP that returning a `BaseModel`, `list[BaseModel]`, `dict[str, BaseModel]`, a `Struct` holding a `BaseModel`, and `SSEResponse` yielding `BaseModel` serialize to JSON, while unsupported objects still raise `TypeError`.

### Dev and build OpenAPI schemas

Verify dev `/openapi.json` and the emitted `build()` `static/openapi.json` on disk match and emit `BaseModel` request/response schemas (including `Annotated`, `list`, and `| None`) with `$defs` hoisted into `components.schemas`.

### Component name collisions

Verify that same-named `msgspec.Struct` and `pydantic.BaseModel` models (including discriminated union members) keep distinct `components.schemas` entries with rewritten `$ref` and `discriminator.mapping` targets.

### Response serialization schema mode

Verify that `BaseModel`s with `@field_serializer`, `Field(alias=...)`, and `ConfigDict(serialize_by_alias=True)` emit validation request schemas and serialization response schemas matching the JSON returned over HTTP.

## Background work with after()

Tests for [[packages/chano/src/chano/app.py#after]], `after_backend` selection, and build wiring for `vercel.functions.wait_until`.

### Runs after response body

Verify over ASGI that sync and async tasks scheduled via [[packages/chano/src/chano/app.py#after]] (including a `fn` keyword argument) run after the final `http.response.body` (`more_body=False`) is sent, sync tasks run in a worker thread, and nested calls raise `RuntimeError`.

### Logs exceptions safely

Verify that exceptions and callback-raised `asyncio.CancelledError` in [[packages/chano/src/chano/app.py#after]] tasks are logged to `stderr`, never affect the client response, and do not stop subsequent scheduled tasks from running.

### Outside request raises RuntimeError

Verify that calling [[packages/chano/src/chano/app.py#after]] outside an active request or from a detached task after request completion raises `RuntimeError`.

### Runs on disconnect and send error

Verify that queued local [[packages/chano/src/chano/app.py#after]] tasks still run after a streaming `http.disconnect` and after a send-side `BrokenPipeError` while letting `BrokenPipeError` propagate.

### Cancellation and callback GC

Verify that outer request cancellation skips queued local callbacks, cancels a running callback without letting a swallowed `CancelledError` suppress cancellation, and releases callback payloads for GC while a detached task lives.

### wait_until backend and backend validation

Verify invalid `after_backend` values raise `ValueError`, `"local"` never imports `vercel`, and `"wait_until"` lazily passes wrapped awaitables to `vercel.functions.wait_until` while blocking nested `after()` even in copied registration contexts.

### Build entrypoint and vercel install

Verify [[packages/chano/src/chano/build.py#plan_build]] emits `after_backend="wait_until"` in `index.py`, [[packages/chano/src/chano/_vendor.py#_install_dependencies]] installs `vercel>=0.10.0`, and executing the emitted `index.py` schedules route `after()` work via `vercel.functions.wait_until`.

## Vercel Queues

Tests for `app/**/queue.py` discovery, validation, local/SDK delivery, tree-shaken builds, and `chano queue` CLI commands.

### Discovery and OpenAPI isolation

Verify [[packages/chano/src/chano/queues.py#discover_queues]] strips `_group` segments, maps to `_queues/...`, and keeps queue consumers and dev triggers out of public routes, `openapi.json`, and `/docs`.

### Sync, async, validation, and Depends

Verify `CONSUME` supports sync/async handlers, `msgspec.Struct` body binding, `Depends()`, `after()`, and `RequestValidationError` `loc` reporting.

### Multi-consumer dev trigger and ASGI fallback

Verify multiple consumer groups on one topic dispatch via [[packages/chano/src/chano/app.py#Chano#dispatch_queue]] and `/_chano/queues/{topic}`, and [[packages/chano/src/chano/queues.py#_LocalQueueASGIApp]] rejects CloudEvent deliveries with `500` when `vercel-queue` is absent.

### Delivery lifecycle, ack, and retry

Verify [[packages/chano/src/chano/queues.py#create_queue_app]] registers with `vercel.queue`, acknowledges successful runs, retries on exceptions or `>= 400` responses, and supports both `create_queue_service_app()` and `accept_and_handle`.

### Real vercel-queue SDK registration and delivery

Verify end-to-end registration and delivery with the real `vercel-queue` SDK, including `Message[bytes]` metadata headers, sanitized consumer groups, and strong subscriber retention.

### Build requires vercel-queue in store

Verify [[packages/chano/src/chano/build.py#emit_build]] raises `RuntimeError` when a project defines `queue.py` consumers but `vercel-queue` is missing from the dependency store.

### Queue validation errors

Verify invalid `queue.py` files (dynamic segments, missing/non-callable/generator `CONSUME`, bad `topic`, `consumer`, `retry_after`, `initial_delay`, or `max_concurrency`) fail during planning.

### Duplicate topic and consumer rejected

Verify [[packages/chano/src/chano/queues.py#load_all_queues]] raises `ValueError` when two `queue.py` modules register the same topic and consumer group.

### Wildcard dispatch and consumer sanitization

Verify wildcard topic patterns (`prefix*` and `*`) and sanitized consumer names resolve deterministically in [[packages/chano/src/chano/queues.py#resolve_queues]], [[packages/chano/src/chano/app.py#Chano#dispatch_queue]], and `/_chano/queues/{topic}`.

### Overlapping wildcard topics rejected

Verify [[packages/chano/src/chano/queues.py#load_all_queues]] rejects overlapping wildcard/exact topics on the same consumer group while permitting distinct consumer groups on overlapping topics.

### Queue build output and tree-shaking

Verify [[packages/chano/src/chano/build.py#emit_build]] emits `_queues/*.func` with `queue/v2beta` triggers, `max_duration`/`memory`/`regions`/`include`, `vercel-queue`, and per-function tree-shaking isolated from HTTP routes.

### Queue CLI list and send

Verify `chano queue list` and `chano queue send` (including `--consumer` and stdin `-` payload) list and invoke local queue consumers.

### Consumer lookup strips whitespace

Verify [[packages/chano/src/chano/queues.py#resolve_queues]] strips whitespace from `consumer` before sanitizing so `" default "` matches `"default"` as in [[packages/chano/src/chano/queues.py#read_queue_trigger]].

## Vercel Schedules

Tests for `app/**/schedule.py` private jobs, cron/timezone/name validation, build output, and `chano schedule` CLI commands.

### Discovery and OpenAPI isolation

Verify [[packages/chano/src/chano/schedules.py#discover_schedules]] strips `_group` segments, maps to `_schedules/...`, and keeps private schedules and dev triggers out of public routes and `openapi.json`.

### Sync, async, Depends, and ASGI app

Verify `RUN` supports sync/async handlers, `Depends()`, `after()`, and [[packages/chano/src/chano/schedules.py#create_schedule_app]] accepts `POST`/`GET` and returns `405` on other methods.

### Schedule build output and tree-shaking

Verify [[packages/chano/src/chano/build.py#emit_build]] emits `_schedules/*.func` with `schedule/v1beta` triggers, `config.json["schedules"]` (including optional `timezone` and custom `name`), no legacy `crons`, and isolated per-function tree-shaking.

### Schedule validation errors

Verify invalid `schedule.py` modules (dynamic segments, missing/generator `RUN`, malformed/out-of-bounds/DOM+DOW crons, unknown timezones, or invalid names) fail planning.

### Schedule name collision rejected

Verify [[packages/chano/src/chano/schedules.py#load_all_schedules]] raises `ValueError` when two `schedule.py` modules resolve to the same Vercel schedule name.

### Schedule handler KeyError returns 500

Verify an unhandled `KeyError` inside a `schedule.py` `RUN` handler runs the handler once and returns `500` rather than being misclassified as missing.

### Schedule dev trigger and CLI

Verify `POST /_chano/schedules/{target:path}` plus `chano schedule list` and `chano schedule run` inspect and execute `schedule.py` jobs by schedule name, logical path, or function path.

## Vercel Workflows

Tests for `[[tool.vercel.workflows]]` config parsing, optional SDK behavior, live subscription introspection, build output, and local dev mounting.

### Config parsing and optional dependency

Verify Chano's `pyproject.toml` does not require `vercel-workflow`, and [[packages/chano/src/chano/config.py#load_config]] parses `[[tool.vercel.workflows]]` into [[packages/chano/src/chano/config.py#WorkflowConfig]] entries.

### Config validation errors

Verify malformed `[tool.vercel]` / `[[tool.vercel.workflows]]` tables, invalid `module:object` entrypoints, and duplicate entrypoints raise `ValueError`.

### Build output and sequential replays

Verify [[packages/chano/src/chano/build.py#plan_build]] introspects live subscriptions to emit `.well-known/workflow/v1/flow.func` (and `step.func` only when step subscriptions exist), honoring `WORKFLOW_SEQUENTIAL_REPLAYS=1`.

### Build fails without SDK or subscriptions

Verify building `[[tool.vercel.workflows]]` fails with `RuntimeError` when `vercel-workflow`/`vercel-queue` is missing, `http_handler` is unavailable, or no subscriptions are registered.

### Local dev without SDK is graceful

Verify [[packages/chano/src/chano/routing.py#create_app]] succeeds without mounting `/.well-known/workflow/v1/flow` (404) when `vercel-workflow` is not installed, while deployed workflow factories raise `RuntimeError`.

### Partial SDK fallback to http_handler

Verify [[packages/chano/src/chano/workflows.py#create_workflow_app]] falls back to the registry's `http_handler` when importing `vercel_runtime.workers` raises `ModuleNotFoundError` for another optional Vercel SDK package (such as `vercel_workflow.dependencies`).

### Real vercel-workflow SDK end-to-end run and build

Verify end-to-end workflow execution and build output against the real `vercel-workflow` and `vercel-queue` SDKs, including namespaced topics and local `LocalWorld` runs.

### Ignores unrelated queue subscribers

Verify [[packages/chano/src/chano/workflows.py#introspect_workflow_triggers]] attributes only subscriptions owned by the configured `Workflows` registry and ignores unrelated `@vercel.queue.subscribe` handlers on step topics.

### Real SDK shape local dev and build

Verify multi-namespace `Workflows` registries mount `/.well-known/workflow/v1/flow` and `manifest.json` in `create_app`, route by `x-vqs-queue-name`, manage lifespan hooks, and emit valid build artifacts.

### Multi-namespace step topic routing

Verify [[packages/chano/src/chano/workflows.py#create_workflow_app]] routes step-prefixed `x-vqs-queue-name` headers to the matching namespace registry and raises `ValueError` on unexpected ASGI body messages.

### Namespace validation and prefix fallback

Verify [[packages/chano/src/chano/workflows.py#validate_workflow_namespace]], [[packages/chano/src/chano/workflows.py#get_workflow_topic_prefix]], and [[packages/chano/src/chano/workflows.py#get_step_topic_prefix]] reject invalid namespaces with `ValueError`.

### Topic prefix fallback and concurrency

Verify [[packages/chano/src/chano/workflows.py#get_workflow_topic_prefix]] falls back when `vercel.workflow` is absent and [[packages/chano/src/chano/workflows.py#workflow_flow_trigger]] emits `maxConcurrency`.

### Src trace roots and missing attribute

Verify [[packages/chano/src/chano/workflows.py#resolve_workflow_trace_roots]] finds package `__init__.py` under `src/` and [[packages/chano/src/chano/workflows.py#load_workflow_entrypoint]] raises `AttributeError` on missing attributes.

### Trigger introspection error paths

Verify [[packages/chano/src/chano/workflows.py#introspect_workflow_triggers]] reports missing `get_subscriptions`, missing `vercel-workflow`, propagated user `ModuleNotFoundError`, non-string namespaces, and unregistered subscriptions.

### ASGI adapter lifespan and chunking

Verify [[packages/chano/src/chano/workflows.py#create_workflow_app]] handles ASGI `lifespan`, ignores non-HTTP scopes, chunks request bodies in `aiter_bytes(chunk_size=...)`, encodes `str` bodies, and stops on `http.disconnect`.

### Dev mount edge cases

Verify [[packages/chano/src/chano/workflows.py#mount_workflows]] returns `False` for empty configs or non-serving registries, propagates user `ModuleNotFoundError`, and mounts flow even when `manifest_handler` raises.

## Combined Vercel primitives

Verify a single project combining HTTP `route.py`, `queue.py`, `schedule.py`, and `[[tool.vercel.workflows]]` builds cleanly with all functions, `config.json` sections, and isolated OpenAPI output.

## Outcomes

Tests for [[packages/chano/src/chano/responses.py#Outcome]], [[packages/chano/src/chano/responses.py#Failure]], [[packages/chano/src/chano/status.py]], OpenAPI return-annotation schemas, queue retries, and static typing fixtures.

### Returned and raised outcomes

Verify status, body, headers, cookies, bodyless framing, and payload wrapping for returned and raised outcomes.

#### Base types require status

Verify instantiating abstract [[packages/chano/src/chano/responses.py#Outcome]] or [[packages/chano/src/chano/responses.py#Failure]] directly raises `TypeError`.

#### Success outcomes

Verify `Created` and `Accepted` outcomes serialize JSON payloads, empty `Accepted()`, custom headers, and `Set-Cookie` headers.

#### Bodyless outcomes

Verify `103`, `204`, custom `204`, and `304` outcomes send empty bodies without `content-type` or `content-length`, while `OK(None)` sends an empty body with `content-length: 0` and no `content-type`.

#### Returned vs raised failures

Verify returning or raising `NotFound` produces identical `404` JSON, headers, and cookies.

#### Custom failure media type

Verify a `Failure` subclass with custom `media_type` emits `application/problem+json` and its struct payload.

#### Failure payload wrapping

Verify `Failure[str]` preserves raw strings while default/explicit/aliased `ErrorDetail` wraps strings, generic subclass `__init__` and nesting work, and `RequestValidationError` is a `422` `Failure`.

### Returned failures reach error boundaries

Verify a returned `Failure` passes through `boundary.py` `recover` identically to a raised `Failure`.

### OpenAPI from return annotations

Verify OpenAPI schema generation from handler, dependency, and guard return annotations.

#### Handler, deps, and guards

Verify `GET /items/{item_id}` combines `@openapi` description, guard `303`, nested `HTTPBearer` `401`, dependency `403`, merged `anyOf` `404`, and `422`.

#### Envelopes and media types

Verify generic `ApiCreated[Item]` resolves to `Document[Item]` at `201` and `ApiNotFound` emits `application/problem+json` at `404` without inventing `200`.

#### Bodyless, unions, bearer

Verify `204` omits `content`, plain unions form `anyOf` on `200` without `422`, and bare `HTTPBearer` documents `401` without `422`.

#### Aliases and generics

Verify `Annotated` outcomes/aliases, unhashable metadata, PEP 695 default and chained type parameters, multi-param subclasses, and generic mixins resolve cleanly.

#### Union meta and dep 200

Verify `Annotated` union `Meta(description=...)` is preserved on plain and struct unions and `@openapi(response_description=...)` overrides a dependency's `200`.

### Queue retry on returned and raised Failure

Verify a queue consumer returning or raising a `Failure` triggers a retry even when an ancestor `boundary.py` defines `guards`, `recover`, and `wrap`.

### Static typing fixtures

Verify `ty check` passes on [[packages/chano/tests/typing/ok.py]] and reports errors on the exact marked lines of [[packages/chano/tests/typing/bad.py]].

### Outcome type aliases

Verify routes returning PEP 695 `Outcome` aliases produce the expected HTTP response and OpenAPI schema, and [[packages/chano/src/chano/responses.py#resolve_outcome_content]] unwraps plain and generic aliases.

## List query parameters with unions and aliases

Verify [[packages/chano/src/chano/params.py#Field#is_list]] binds list-only unions and PEP 695 aliases as repeated query lists while keeping mixed scalar/list unions scalar.

Covers `list[str] | None`, `Optional[list[str]]`, PEP 695 aliases, and a mixed `str | list[str]` query parameter paired with a scalar `Depends` (both request handling and `/openapi.json`).

## Embedded body fields

Verify [[packages/chano/src/chano/params.py#Endpoint#_resolve]] behavior on routes with multiple embedded `Body()` fields for invalid and empty request bodies.

### Malformed or non-object JSON

Verify malformed JSON, JSON arrays, and JSON `null` report only the top-level `["body"]` validation error.

### Empty body reports missing fields

Verify an empty request body reports `Field required` for each missing embedded `Body()` field.

## Root-only build ignores preserve nested public and tests

Verify [[packages/chano/src/chano/build.py#_project_ignore]] ignores `public` and `tests` only at the project root while ignoring dotfiles, `__pycache__`, `*.pyc`, `node_modules`, and `uv.lock` at every depth.

## Sibling dotted and dynamic format routes

Verify sibling routes `app/status/route.py`, `app/status_json/route.py` (with `Boundary(segment="status.json")`), and `app/items/item_id_/json/route.py` build with ISR configs and are reachable in both [[packages/chano/src/chano/routing.py#create_app]] and [[packages/chano/src/chano/routing.py#create_route_app]].

Invokes built functions in a fresh interpreter after deleting the source tree to cover `app/public/` importing a nested `tests/` package alongside nested `node_modules`, a dangling symlink inside nested `subpkg/tests/fixtures/`, `public -> app/images`, and `public -> shared` with an imported `shared` package.

## Checked Depends

Tests for default-value [[packages/chano/src/chano/params.py#Depends]] short-circuiting and caching.

### Short-circuiting and caching

Verify a dependency or inherited check returning a `Failure` or `SeeOther` short-circuits later dependencies and the handler, while a shared dependency returning a value is cached once per request.

## CLI

Tests for [[packages/chano/src/chano/cli.py#main]] and [[packages/chano/src/chano/cli.py#dev_app]].

### Dev app factory

Verify [[packages/chano/src/chano/cli.py#dev_app]] loads routes from `app/` and static files from `public/` in the current working directory.

### Dev command delegates to uvicorn

Verify `chano dev` passes `chano.cli:dev_app`, host, port, reload directory, and reload includes to `uvicorn.run`.

### Dev propagates non-uvicorn import errors

Verify `chano dev` re-raises `ModuleNotFoundError` when importing `uvicorn` fails on a different missing dependency.

### Empty queue and schedule lists

Verify `chano queue list` and `chano schedule list` print their empty-state messages when no consumers or schedules exist.

### Queue and schedule result formatting

Verify `chano schedule run` prints nothing for `None` or empty `Response`, prints decoded text for non-empty `Response`, and falls back to `str()` for non-JSON objects.

### Invalid arguments exit with usage error

Verify missing or unknown subcommands exit with code `2` and print `usage: chano` to stderr.

### Routes command lists discovered routes in match order

Verify `chano routes` prints one tab-separated line per route (`url`, `function`, project-relative `file`) in match order for an app mixing `param_`, `path__`, `Boundary(segment=...)`, and `_group`, with `--app`, `--app-dir`, or default `app`.

### Routes command respects base_path and empty apps

Verify `chano routes` applies `[tool.chano]` `base_path` from `pyproject.toml` and prints `(no routes)` when `app/` has no `route.py` files.

## Form body and media types

Tests for [[packages/chano/src/chano/params.py#FormBodyDecoder]] form coercion contract, `Body(media_types=...)` filtering, and `406`/`415` exports.

### Form urlencoded decoding and coercion

Verify `application/x-www-form-urlencoded` decodes scalars, repeated list fields, single list items, and defaults with lenient type coercion.

### Unsupported media types return 415

Verify unsupported request `content-type` headers and `Body(media_types=...)` rejections return `415` [[packages/chano/src/chano/status.py#UnsupportedMediaType]].

### Form validation returns 422

Verify empty form bodies, missing required form fields, and invalid field values return `422` `RequestValidationError`.

### Form bool coercion and absent checkbox

Verify `"on"`, `"true"`, and `"1"` coerce to `True`, absent plain `bool` fields coerce to `False`, and absent optional `bool | None` fields stay `None`.

### Empty string coercion in forms

Verify empty strings coerce to `None` for optional non-string fields, remain `""` for string fields (`str` and `str | None`), and fail with `422` for required non-string fields.

### Repeated scalars and sequences

Verify repeated form keys pass the last value to scalar fields and all coerced values to sequence fields.

### Flat forms reject nested structs

Verify dotted or bracketed form keys are not decoded into nested structs.

### Status 406 and 415 exports

Verify [[packages/chano/src/chano/status.py#NotAcceptable]] (`406`) and [[packages/chano/src/chano/status.py#UnsupportedMediaType]] (`415`) are re-exported from `chano`.

## Body decoders

Tests for the [[packages/chano/src/chano/params.py#BodyDecoder]] protocol, `Chano(body_decoders=...)` registry, streaming access, missing `Content-Type` handling, and OpenAPI `requestBody.content`.

### Custom decoder decodes and appears in OpenAPI

Verify a custom [[packages/chano/src/chano/params.py#BodyDecoder]] registered via `Chano(body_decoders=[...])` decodes its media type alongside core defaults and appears in OpenAPI `requestBody.content`.

### Body media_types restricts allowed decoders

Verify `Body(media_types=...)` intersects with registered decoders at runtime (`415` when disallowed or unregistered) and in OpenAPI `requestBody.content`.

### Decoder streams request without pre-read

Verify decoders receive the [[packages/chano/src/chano/requests.py#Request]] without pre-reading bytes so `request.stream()` yields individual chunks.

### Missing Content-Type handling

Verify non-empty bodies without `Content-Type` return `415`, while empty bodies without `Content-Type` behave as a missing body (`422` when required, `None` when optional).

## Representations

Tests for declared representations, views, `Rendered`, and pre-handler RFC 9110 `Accept` selection via [[packages/chano/src/chano/representations.py]].

### Undecorated route produces JSON only

Verify handlers with no representation decorators serve `application/json` for matching `Accept` headers and reject non-matching or `q=0` headers with `406`.

### Stack is the complete list

Verify `@represent_html(view)` alone serves `text/html` and rejects `application/json` with `406`.

### Selection by q-value, specificity, and stack order

Verify [[packages/chano/src/chano/representations.py#select_representation]] uses RFC 9110 specificity to resolve each candidate's q-value, picks the highest q-value, respects `q=0` exclusions, and breaks equal-q ties by top-to-bottom decorator order.

### Missing, empty, and wildcard Accept

Verify absent, empty, whitespace-only, and `*/*` `Accept` headers all select the top decorator.

### Browser Accept selects HTML

Verify a standard browser `Accept` header selects `text/html` when present in the stack even when `@represent_json` is stacked above it.

### Duplicate media types fail at load

Verify stacking two decorators or passing duplicate media types to [[packages/chano/src/chano/representations.py#represent]] raises `ValueError` at load time.

### Third-party representation factory and object

Verify custom decorators built with [[packages/chano/src/chano/representations.py#representation]] and [[packages/chano/src/chano/representations.py#Representation]] work end-to-end and set `request.representation`.

### 406 runs before handler and guards

Verify `406` [[packages/chano/src/chano/status.py#NotAcceptable]] returns a JSON body directly before guards, body decoding, handlers, or `Boundary.recover` execute.

### Outcome status, headers, cookies, and Rendered headers

Verify a view preserves outcome status, headers, and cookies, merges `Rendered.headers` without letting it override `Content-Type` or `Content-Length`, renders `SupportsHtml`, and leaves plain `str` unescaped.

### Views receive Request and shared Depends cache

Verify views receive `Request` (with `request.representation`) and `Depends` parameters sharing the per-request dependency cache with guards and handlers.

### Sync and async views

Verify both sync and async views returning `str`, `SupportsHtml`, or `Rendered` execute and produce responses with the selected media type.

### Bodyless outcomes and raw Responses skip views

Verify `NoContent`, `SeeOther`, `NotModified`, empty `Accepted()`, and raw `Response` returns skip views, while non-empty `Accepted(payload)` runs views and undecorated raw `Response` routes opt out of `Accept` rejection.

### Vary Accept only with multiple representations

Verify `Vary: Accept` is omitted on single-representation routes and added (or merged) on all responses from multi-representation routes, including wrapper short-circuits, `405`, `406`, and failures.

### Failures reach recover with request.representation

Verify returned `Failure`, raised `Failure`, and `RequestValidationError` reach `Boundary.recover` with `request.representation` populated.

### Pinned static signature traps

Verify `ty` rejects a mismatched stacked view on a union-returning handler (guarding against the bounded-type-variable trap) and rejects `Rendered("x")` where `Rendered[PageMeta]` is expected.

## OpenAPI media types

Tests for `Outcome.media_type`, `application/x-www-form-urlencoded` request bodies, and `Body(media_types=...)` in OpenAPI 3.1.

### Emits Outcome media_type and form requestBody

Verify non-JSON `Outcome.media_type` (`text/html`) emits a string schema and `Body()` documents both JSON and form-urlencoded content types.

### Restricts and intersects Body media_types

Verify `Body(media_types=...)` narrows `requestBody.content` and intersects media types across handler and dependency consumers.

### Combines negotiated Outcome media types

Verify union return annotations with distinct `Outcome.media_type` values emit separate media-type entries per status code.

### Lists declared representations per success status

Verify stacked representations populate `responses[status].content` for each success status with the payload schema for JSON and `{"type": "string"}` for views, leaving failure responses on JSON.

### Omits JSON when represent_json is absent

Verify a representation stack without `represent_json` omits `application/json` for success outcomes and plain returns while leaving bodyless outcomes without content and failures on JSON.

### Keeps recovered outcomes on JSON

Verify an HTML-only route whose `Boundary.recover` hook maps a `Failure` to a non-failure `Outcome` documents the recovered status as `application/json` rather than `text/html`.

## Load-time view type check

Tests for [[packages/chano/src/chano/representations.py#check_route_representations]] running during route loading in [[packages/chano/src/chano/routing.py#create_app]] and [[packages/chano/src/chano/routing.py#create_route_app]].

### Rejects mismatched view parameter type

Verify loading a route whose view expects a different payload type raises `TypeError` naming the route file, view, parameter type, and handler payload type.

### Checks union and generic payloads

Verify mismatched branches in union outcomes, `Annotated` wrappers, and parameterized generics (such as `list[Other]` vs `list[Item]`) are rejected at load time.

### Allows compatible and Any types

Verify subclasses, covering unions, covariant generic sequences, `Any`, bodyless/failure branches, and unannotated handlers or views load without false positives.

### Handles recursive type aliases

Verify recursive PEP 695 type aliases (such as `type Node = list[Node] | int`) load without `RecursionError` when matched and report a clean `TypeError` when mismatched.

### Checks tuple against Sequence

Verify homogeneous `tuple[T, ...]` and heterogeneous `tuple[T1, T2]` payloads are checked elementwise against `Sequence[U]` (and `Collection`/`Iterable`) at load time.

## Static assets and ISR

Tests for `[[tool.chano.assets]]`, [[packages/chano/src/chano/responses.py#static_url]], static `prerender`, and `revalidate`/`bypass_token` ISR outputs.

### Asset config and static_url hashing

Verify `[[tool.chano.assets]]` config parsing/validation and [[packages/chano/src/chano/responses.py#static_url]] `base_path`, SHA-256 `?v=` hashing, and traversal safety.

### Build hooks and dev watchers

Verify [[packages/chano/src/chano/build.py#_write_static]] runs asset build commands before copying `public/` and [[packages/chano/src/chano/cli.py#_cmd_dev]] spawns and terminates `dev` watchers.

### Prerender and ISR build outputs

Verify `prerender = True` writes static files/rewrites without a `.func` for GET-only routes and `revalidate`/`bypass_token` emit `.prerender-config.json`.

### Prerender mixed methods and validation

Verify prerendered routes with `POST` keep their `.func`, honor `base_path`, and reject dynamic `prerender` or boolean `revalidate`.

### Cached route single representation

Verify `prerender = True` and `revalidate` enforce a single representation, send an explicit `Accept` header when prerendering, avoid doubling matching extensions, and reject colliding output paths.

### Cached route layouts and Accept

Verify cached routes (`prerender = True` and `revalidate`) always render full layouts without layout `Vary` headers, and that production ISR functions via [[packages/chano/src/chano/routing.py#create_route_app]] do not reject mismatched `Accept` headers.

### Asset manifest written into function bundles

Verify `chano build` computes a `{path: hash}` manifest from `public/` (including files produced by `[[tool.chano.assets]]` hooks and symlinked files/directories) and writes `_chano_asset_manifest.json` into every `.func` bundle.

### static_url manifest lookup and missing paths

Verify [[packages/chano/src/chano/responses.py#static_url]] resolves hashed URLs from `_chano_asset_manifest.json` (or an explicit `manifest`) without a `public/` directory and raises `FileNotFoundError` for unknown or traversal paths.

### static_url disk mtime caching

Verify [[packages/chano/src/chano/responses.py#static_url]] hashes from disk when no manifest is present, avoids re-reading unchanged files, and recomputes the hash after modification.

### Prerender and function static_url parity

Verify a prerendered route and a built function route emit identical `base_path`-prefixed `?v=<hash>` asset URLs even when built and served without `public/` in the working directory.

## Chano HTMX

Tests for the [[packages/chano-htmx]] workspace package (`chano_htmx`).

### HTMX request metadata and base_path URLs

Verify [[packages/chano-htmx/src/chano_htmx/request.py#get_htmx]] parses `HX-*` headers into [[packages/chano-htmx/src/chano_htmx/request.py#Htmx]] and prefixes `url()` with `base_path` inside `Depends`.

### Fragments, partials, OOB, and HX headers

Verify [[packages/chano-htmx/src/chano_htmx/responses.py#Fragment]], [[packages/chano-htmx/src/chano_htmx/responses.py#Partial]], [[packages/chano-htmx/src/chano_htmx/responses.py#OOB]] single/multi-root wrapping, and [[packages/chano-htmx/src/chano_htmx/responses.py#HxHeaders]] builders.

### SSE fragment helpers

Verify [[packages/chano-htmx/src/chano_htmx/responses.py#sse_fragment]] and [[packages/chano-htmx/src/chano_htmx/responses.py#sync_sse_fragment]] format already-rendered `str` and `SupportsHtml` markup into `ServerSentEvent`.

### HTML error recovery and JSON passthrough

Verify [[packages/chano-htmx/src/chano_htmx/errors.py#html_error_recover]] renders HTML errors with an explicit view when `request.representation` is `text/html`, preserves headers and `validation_status`, participates in load-time layout metadata checks, and re-raises failures for JSON callers.

### HTMX-aware core layout rules

Verify [[packages/chano-htmx/src/chano_htmx/layout.py#layout]] returns a core `Layout` whose matcher emits `FULL`, `SLOT`, and `PARTIAL` for HTMX 4 headers, runs `on_slot`, and merges `Vary`.

## Cross-origin protection

Tests for [[packages/chano/src/chano/security.py#CrossOrigin]] enforcement across `Chano`, `Boundary`, `create_app`, and `create_route_app`.

### Sec-Fetch-Site rules

Verify `POST`, `PUT`, `PATCH`, and `DELETE` allow `Sec-Fetch-Site: same-origin` and `none` (case-insensitive) and reject `cross-site`, `same-site`, and unknown values with `403`.

### Origin fallback without Sec-Fetch-Site

Verify that without `Sec-Fetch-Site`, `POST`, `PUT`, `PATCH`, and `DELETE` allow an `Origin` whose host matches `Host` (case-insensitive) and reject mismatched, `null`, port-mismatched, or malformed IPv6 origins with `403`.

### Requests without origin headers pass

Verify `POST`, `PUT`, `PATCH`, and `DELETE` pass when neither `Sec-Fetch-Site` nor `Origin` is present.

### GET and HEAD are never checked

Verify `GET` and `HEAD` pass even with `Sec-Fetch-Site: cross-site` and a cross-origin `Origin` header.

### Trusted origins and app factories

Verify `CrossOrigin(trusted_origins=...)` allows listed origins with or without `Sec-Fetch-Site`, rejects unlisted origins, and forwards cleanly through `create_app` and `create_route_app`.

### Boundary overrides and nearest wins

Verify `Boundary(cross_origin=CrossOrigin.allow_all())` allows cross-site requests in its folder and nested `cross_origin=None` boundaries, while a nearer `Boundary(cross_origin=CrossOrigin())` and sibling folders reject them.

### Pipeline order

Verify method check (`405`) runs before cross-origin (`403`), and cross-origin (`403`) runs before representation selection (`406`), guards, body decoding (`415`), and the handler.

### Pre-selection 403 bypasses recover

Verify a cross-origin `403` is returned directly without invoking `Boundary.recover` hooks that handle `Forbidden`.

## Layouts

Tests for [[packages/chano/src/chano/layouts.py#Layout]], [[packages/chano/src/chano/layouts.py#LayoutMatch]], `Boundary(layouts=...)`, `on_slot`, `Rendered[M]` metadata, and load-time validation ([[layouts]]).

### Match matrix across three nested layouts

Verify three nested layouts apply innermost-first when all return `FULL`, apply only inner layouts on `SLOT` (root, middle, leaf), and apply none when all return `PARTIAL`.

### Mixed FULL/PARTIAL and multiple SLOTs

Verify a mix of `FULL` and `PARTIAL` with no `SLOT` applies no layouts, and multiple `SLOT` matches select only the innermost `SLOT` layout and its `on_slot`.

### Media type filtering

Verify layouts only apply to responses matching their `media_type` (`text/html` vs `text/markdown`) and leave JSON untouched.

### Sync/async, SupportsHtml, Request, and shared Depends

Verify sync and async layouts returning `str` or `SupportsHtml` resolve `Request` and `Depends` sharing the per-request dependency cache with handlers and views.

### Vary headers for custom match

Verify default `match` leaves `Vary` untouched while non-default `match` merges `Layout.vary` across `FULL`, `SLOT`, and `PARTIAL` without leaking to JSON responses.

### Preserves status, headers, cookies and skips non-views

Verify layout wrapping preserves outcome status, headers, `Rendered.headers`, and cookies while never wrapping JSON, bodyless outcomes, or raw `Response` returns.

### on_slot runs for innermost SLOT with metadata and Depends

Verify `on_slot` runs only for the innermost `SLOT` layout, appends its output after inner-wrapped content, and resolves `Request`, `Depends`, and `Rendered.meta`.

### Required and optional Rendered metadata

Verify required metadata parameters receive `Rendered.meta` and optional parameters receive compatible metadata or fall back to their default for bare, empty, or mismatched views.

### Load-time metadata check for views

Verify [[packages/chano/src/chano/layouts.py#check_route_layouts]] accepts `Rendered[PageMeta]` views (and unrelated media types) and rejects bare, unannotated, `Rendered[None]`, union, and mismatched views naming route, view, and layout.

### Load-time metadata check covers on_slot and error views

Verify load-time validation enforces metadata required by `on_slot` and checks error views attached to `Boundary.recover` hooks via `__chano_error_view__`.

### Recover responses follow layout rules

Verify string-backed HTML responses from `Boundary.recover` (`render_view_result` and `HTMLResponse`) apply layouts, `on_slot`, and `Vary`, while bytes-backed `Response` and JSON recover responses are never re-decoded or wrapped.

### Filesystem boundaries collect layouts root to leaf

Verify `create_app` and `create_route_app` collect `Boundary(layouts=...)` root to leaf across nested folders and `_group` directories without leaking to siblings.

## Opt-in bundling

Tests for [[packages/chano/src/chano/app.py#Bundle]], `Boundary(bundle=...)`, `isolate = True`, [[packages/chano/src/chano/routing.py#create_bundle_app]], bundle build planning, collision checks, tree-shaking unions, and route-to-function reporting ([[build#Opt-In Function Bundling]]).

### Bundle and Boundary validation

Verify [[packages/chano/src/chano/app.py#Bundle]] defaults, sequence-to-tuple `regions` normalization, invalid `regions` rejection, and [[packages/chano/src/chano/app.py#Boundary]] `bundle` validation.

### Bundle app factory

Verify [[packages/chano/src/chano/routing.py#create_bundle_app]] serves member routes in specificity order, preserves `base_path`, `cross_origin`, `body_decoders`, `Boundary` hooks, and `_chano_asset_manifest.json`, returns `404` outside the bundle, and rejects missing or invalid function lists.

### Bundle plan, nesting, isolation, and rewrites

Verify route-group bundling, nested bundle splitting, `bundle=False` opt-outs, `bundle=None` inheritance, `isolate = True`, `revalidate`, `prerender = True`, unbundled queues/schedules/workflows, `Bundle` `.vc-config.json`, and rank-ordered rewrites.

### Bundle config conflicts and output collisions

Verify a bundled route setting `max_duration`, `memory`, or `regions` at module level fails [[packages/chano/src/chano/build.py#plan_build]] with an error naming the setting, `Bundle(...)`, and `isolate = True`.

### Bundle collision detection

Verify [[packages/chano/src/chano/build.py#_check_output_collisions]] rejects bundled routes colliding with prerendered files or duplicate route paths, invalid `isolate` values raise `ValueError`, root vs `index/` bundles and `app/_bundles/...` routes never collide, and empty bundles are omitted.

### Route-to-function map and deployed bundle app

Verify `chano build` prints the `Routes:` map and the emitted bundle function serves member routes while returning `404` for paths outside the bundle.

### Bundled tree-shaking union

Verify a bundled function vendors the union of its member routes' traced imports, `include` lists, and ancestor boundaries without leaking across nested bundles, isolated routes, or unbundled routes, and supports `--explain`.

## Colocated imports

Verify [[packages/chano/src/chano/_primitives.py#load_module]] loads identifier-named app files under their real package name (`app.<...>`) for relative imports, shared module identity, user `__init__.py`, eviction, retries, and build vendoring.

### Relative imports and shared identity

Verify `from .views` in `route.py` and `boundary.py`, `from ..views` from child routes and colocated helpers, `from .helpers` in `queue.py` and `schedule.py`, and shared module identity across routes importing the same module.

### Direct import after app loads

Verify `import app.<...>.views` after [[packages/chano/src/chano/routing.py#create_app]] returns the running app's module object so monkeypatching it changes responses.

### Direct import before app loads

Verify importing `app.<...>.views` before [[packages/chano/src/chano/routing.py#create_app]] reuses the existing namespace package and module object so monkeypatching it changes responses.

### User init files execute

Verify user-provided `app/__init__.py` and nested `__init__.py` files execute once when loading routes beneath them.

### Second app evicts first

Verify loading a second app directory with the same package name evicts the first project's `app.*` modules from `sys.modules` while keeping the earlier app instance serving requests.

### Failed colocated import retries

Verify a route that fails during package-based import leaves no entry in `sys.modules`, re-runs on retry, and succeeds once the failure clears.

### Colocated views build vendoring

Verify `chano build` traces relative imports into colocated `views.py` files, vendors third-party dependencies only for functions that reach them, reports the chain in `--explain`, and serves the built route.

### Package init build vendoring

Verify `chano build` includes existing `app/__init__.py` and intermediate `__init__.py` files in `trace_roots` so third-party dependencies imported only by package `__init__.py` files are vendored into route, bundle, queue, and schedule functions.

### Non-package sibling directory keeps relative imports

Verify a route file beside a sibling directory without `__init__.py` (such as `app/route.py` beside `app/route/assets.txt`) still loads as a package module so relative imports like `from .views` resolve.

### Second app binds over prior regular package

Verify loading a second project with no `app/__init__.py` binds `sys.modules["app"]` to the second project's directory so `from app.views` does not re-import an earlier project's regular `app/__init__.py` package from `sys.path`.

## Build-resolved entrypoints

Verify deployed route, bundle, queue, and schedule entrypoints load from build-resolved manifests without running filesystem discovery or importing sibling boundaries.

### Resolved app parity with discovery

Verify [[packages/chano/src/chano/routing.py#create_resolved_app]] registers the exact same routes in the same order as [[packages/chano/src/chano/routing.py#create_route_app]] and [[packages/chano/src/chano/routing.py#create_bundle_app]], preserving boundaries and asset manifests.

### Resolved app skips discovery and siblings

Verify [[packages/chano/src/chano/routing.py#create_resolved_app]] never calls [[packages/chano/src/chano/routing.py#discover_routes]] and never imports a sibling `boundary.py` that raises on import.

### Built route entrypoints skip discovery

Verify `chano build` emits route and bundle `index.py` entrypoints that serve requests when `discover_routes` is patched to fail and sibling `boundary.py` files raise on import.

### Built primitive entrypoints skip discovery

Verify `chano build` emits queue and schedule `index.py` entrypoints that serve requests when `discover_queues` and `discover_schedules` are patched to fail.

### Resolved app rejects invalid paths

Verify [[packages/chano/src/chano/routing.py#create_resolved_app]] rejects empty, absolute, and `..`-escaping relative paths.

### Resolved app symlink manifest

Verify [[packages/chano/src/chano/routing.py#create_resolved_app]] loads `_chano_asset_manifest.json` from `Path(app_dir).parent` when `app_dir` is a symlink so `static_url()` returns fingerprinted URLs.

### Plan build avoids redundant discovery

Verify [[packages/chano/src/chano/build.py#plan_build]] shares a per-build [[packages/chano/src/chano/_primitives.py#AppDiscoveryCache]] and reuses discovered routes, queues, and schedules without re-walking `app/` or using a process-global cache.

## Directory conventions

Verify identifier-only directory classification, `Boundary(segment=...)` grammar and agreement, and discovery error and warning checks.

### Valid directory markers

Verify `_group`, `name_`, `name__`, and literal folders with inner underscores resolve to the expected URL paths, function names, ranks, and regex patterns.

### Rejected directory names

Verify `_`, `__*`, `_x_`, `_x__`, `x___`, invalid marker names, Python keywords, and legacy names (`(group)`, `[param]`, `[...path]`, `status.json`, `sign-in`) raise `ValueError` with migration guidance.

### App dir name and ignored directories

Verify non-identifier or keyword `app_dir.name` raises `ValueError` and `.`-prefixed directories plus `__pycache__` are ignored by discovery.

### Boundary segment grammar

Verify `Boundary(segment=...)` accepts valid literal, dynamic (`{param}`), and catch-all (`{param:path}`) segment strings.

### Boundary segment invalid grammar

Verify `Boundary(segment=...)` rejects empty strings, `.`/`..`, invalid characters, partial-segment templates, unsupported converters, and invalid or keyword parameter names.

### Boundary segment agreement

Verify `Boundary(segment=...)` overrides literal folders with literals, dynamic, or catch-all segments and accepts exact-matching declarations on marked folders.

### Boundary segment conflicts

Verify conflicting `Boundary(segment=...)` values on marked folders, any `segment` on a route group, and any `segment` on the root `app/boundary.py` raise `ValueError`.

### Boundary segment child inheritance and unused

Verify child routes inherit a parent directory's `Boundary(segment=...)` without a parent `route.py`, `segment` is not inherited onto children, and unused `segment` folders do not fail discovery.

### Duplicate URLs rejected

Verify duplicate URLs across route groups, parameter-name-only dynamic/catch-all duplicates, and duplicate `Boundary(segment=...)` literals raise `ValueError` naming both files.

### Module directory collisions rejected

Verify `x.py` beside `x/` on discovered route, queue, or schedule paths and `route.py` beside `route/__init__.py` raise `ValueError`.

### Queues and schedules conventions

Verify `_group` omission, literal `Boundary(segment=...)` preservation of directory names, and rejection of dynamic/catch-all directories (by marker or `Boundary(segment=...)`) for queues and schedules.

### Literal folder matching parameter warns

Verify an unmarked literal directory matching a handler candidate path parameter with no such URL parameter emits `UserWarning` suggesting `name_`, while dynamic folders and explicit `segment` emit no warning.

### Non-ASCII dynamic parameter identifiers

Verify non-ASCII Python identifier segments (`a·b_`, `K_`) NFKC-normalize in `url_path`, OpenAPI, [[packages/chano/src/chano/app.py#_compile_path]], and [[packages/chano/src/chano/_primitives.py#load_module]] so dispatch and Python imports share module identity.

### Orphan boundary directories validated

Verify `boundary.py` files with no routes beneath them still have their directory names and `Boundary(segment=...)` agreement validated during discovery.

### Literal folder warning follows method aliases

Verify top-level `METHOD = func` and `METHOD: Any = func` aliases in `route.py` still trigger the literal-directory-matching-parameter warning.

### NFKC-colliding sibling names rejected

Verify NFKC-equivalent sibling directories (`K/` vs `Ｋ/`), NFKC-equivalent module/directory pairs (`K.py` vs `Ｋ/`), and direct [[packages/chano/src/chano/_primitives.py#load_module]] reuse of colliding subpackages or files raise `ValueError`.

### Routes load before queues and schedules

Verify [[packages/chano/src/chano/routing.py#create_app]] loads routes before loading `queue.py` and `schedule.py` modules so primitives can import routes under non-NFKC directories like `app.Ｋ.route`.
