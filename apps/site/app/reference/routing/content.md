---
title: Routing and special files
description: File-system routing conventions, HTTP method exports, match precedence, folder-scoped hooks, and route-level options.
lede: Folders under app/ define URLs, route.py exports HTTP handlers, and sibling special files scope middleware, errors, and dependencies to a subtree.
section: reference
order: 1
nav_title: Routing and special files
---

## File-system routing

Every directory under `app/` is a valid Python identifier, enabling standard relative imports (`from .views import ...`) from colocated modules. Chano discovers every `route.py` file under `app/` and maps its directory path to a URL pattern:

| File path | URL path | Function name | Notes |
| --- | --- | --- | --- |
| `app/route.py` | `/` | `index` | Root endpoint |
| `app/health/route.py` | `/health` | `health` | Static segment (rank `0`) |
| `app/items/item_id_/route.py` | `/items/{item_id}` | `items/[item_id]` | Dynamic segment (trailing `_`, rank `1`, matches `[^/]+`) |
| `app/files/path__/route.py` | `/files/{path:path}` | `files/[...path]` | Catch-all segment (trailing `__`, rank `2`, matches `.+`) |
| `app/_admin/users/route.py` | `/users` | `users` | Route group (leading `_`); stripped from URL and function name |

To declare a URL segment containing hyphens, dots, or underscores that collide with markers (such as `/sign-in`, `/status.json`, or `/_health`), or an explicit dynamic/catch-all segment on an unmarked folder, set `segment` on that folder's `Boundary`:

```python
# app/status_json/boundary.py
from chano import Boundary

boundary = Boundary(segment="status.json")
```

Static files in `public/` are served at `/` (or `{base_path}/` when `base_path` is configured).

## Match precedence

Both `chano dev` and the generated Vercel Build Output `config.json` resolve paths in this order:

1. **Literal routes** (routes with no dynamic segments)
2. **Generated docs** (`/openapi.json`, `/docs.html`, `/docs`) and **`public/` static files**
3. **Dynamic routes** (`param_/` or `Boundary(segment="{param}")`), sorted by specificity rank then path
4. **Catch-all routes** (`path__/` or `Boundary(segment="{path:path}")`)

First matching route wins. If a matched route does not define the requested HTTP method, Chano returns `405 Method Not Allowed` with a sorted `Allow` header rather than falling through to a less specific route.

To inspect what your `app/` tree resolves to (URL path, discovery-time `Route.function` name before build-time bundling or prerendering, and project-relative file path, in match order, with any `[tool.chano]` `base_path` applied), run:

```sh
uv run chano routes [--app app]
```

## HTTP method handlers

Each `route.py` exports top-level functions named after supported HTTP methods:

```text
GET  POST  PUT  PATCH  DELETE  OPTIONS  HEAD
```

- Handlers may be `def` (executed in a worker thread via `asyncio.to_thread`) or `async def` (awaited on the event loop).
- If `GET` is defined without `HEAD`, `HEAD` requests run `GET` and suppress the response body.
- Returning a `dict`, `list`, `msgspec.Struct`, or other JSON-serializable value produces a `200` `JSONResponse`. Returning a `Response` instance sends it directly.

## Module settings

In `route.py`, export `route = RouteConfig(...)` only if the handlers need
settings. A handler-only module uses the defaults. `RouteConfig`, `QueueConfig`,
and `ScheduleConfig` are frozen, keyword-only records and share these optional fields:

| Field | Input | Default | Effect |
| --- | --- | --- | --- |
| `max_duration` | `int` or `timedelta` | `None` | Positive whole seconds for `maxDuration` in `.vc-config.json` |
| `memory` | `int` | `None` | Positive `memory` (MB) in `.vc-config.json` |
| `regions` | sequence of region names | `None` | Nonempty `regions` in `.vc-config.json` |
| `include` | sequence of distribution names | `()` | Extra distributions bundled into this function |

A route can also set `isolate=True` (default `False`) to opt out of an ancestor
bundle and `cache` (default `None`) to select one cache mode:

```python
from datetime import timedelta
from chano import Revalidate, RouteConfig

route = RouteConfig(cache=Revalidate(after=timedelta(minutes=1)))
```

Use `Prerender()` for a build-time snapshot of a static GET. `Revalidate(after=..., bypass_token=None)`
keeps a dedicated ISR function. `after` is a positive finite number of seconds
or a `timedelta`, including fractional seconds. Numeric intervals round to the
nearest microsecond; an interval that rounds to zero is rejected.

Function duration fields store `timedelta` values even when passed numbers.
`Bundle` accepts the same `max_duration`, `memory`, and `regions` inputs. In a
bundle those settings come from `Bundle`, not its routes; route includes are merged.

## OpenAPI operation metadata

Decorate individual HTTP method handlers with `@openapi(...)` to customize or hide them in `/openapi.json` and `/docs` without changing runtime dispatch:

```python
from chano import openapi

@openapi(tags=["items"], summary="List items", deprecated=False)
def GET() -> list[dict]:
    return []

@openapi(include_in_schema=False)
def DELETE() -> dict[str, bool]:
    return {"deleted": True}
```

| Parameter | Type | Default | Effect |
| --- | --- | --- | --- |
| `include_in_schema` | `bool` | `True` | When `False`, omits this method from `/openapi.json` and `/docs` |
| `summary` | `str` | Docstring first line | Overrides the operation `summary` |
| `description` | `str` | Docstring body | Overrides the operation `description` |
| `operation_id` | `str` | Generated | Overrides the operation `operationId` |
| `tags` | `Sequence[str]` | None | Adds OpenAPI `tags` to group the operation |
| `deprecated` | `bool` | `False` | Emits `"deprecated": true` when `True` |
| `response_description` | `str` | `"Successful Response"` | Overrides the `200` response description |
| `openapi_extra` | `Mapping[str, Any]` | None | Deep-merged into the generated operation object |

Stacking `@openapi(...)` decorators lets the outermost decorator override each specified field and deep-merge `openapi_extra` with outer keys winning.

## Folder-scoped `boundary.py`

A `boundary.py` placed in any folder under `app/` exports `boundary = Boundary(guards=..., recover=..., wrap=..., segment=...)` and applies to every HTTP route (`route.py`) in that folder and all nested subfolders, including inside route groups (`_group`) and dynamic segments (`param_`). Private `queue.py` and `schedule.py` functions do not inherit `boundary.py` hooks, and sibling folders are never affected. Missing or non-`Boundary` exports raise `TypeError` naming the file.

Each `Boundary` field combines with ancestor boundaries differently:

| Field | How it combines with ancestors |
| --- | --- |
| `guards` | Accumulate and run root-to-leaf. |
| `recover` | Accumulate, but Chano tries hooks leaf-to-root, in declaration order within each folder. |
| `wrap` | Accumulate and run root-to-leaf, with root wrappers outermost. |
| `layouts` | Accumulate and match root-to-leaf; matching layouts render from the inside out. |
| `cross_origin` | The nearest explicit policy replaces the ancestor or app policy for the subtree. |
| `bundle` | The nearest explicit setting replaces the inherited bundle for the subtree. `bundle=False` disables an ancestor bundle. |
| `segment` | Overrides only this folder's URL segment. Descendant URLs include that segment, but nested folders keep their own segment rules. |

### Cross-origin protection

By default Chano checks `POST`, `PUT`, `PATCH`, and `DELETE` on matched HTTP handlers before guards or body decoding. A foreign browser `POST` is rejected with `403` and `{"detail":"Cross-origin request forbidden"}`, even when the body is JSON. `GET`, `HEAD`, and `OPTIONS` are not subject to this check.

- With `Sec-Fetch-Site`, `same-origin` and `none` pass. Other values (including `same-site`) are rejected unless `Origin` is explicitly trusted.
- Without `Sec-Fetch-Site`, an `Origin` must be trusted or its authority (host and port) must match the `Host` header. Requests with neither header pass, so this is not authentication.

To permit writes from a second frontend for one subtree:

```python
# app/orders/boundary.py
from chano import Boundary, CrossOrigin

boundary = Boundary(
    cross_origin=CrossOrigin(trusted_origins=("https://shop.example.com",)),
)
```

The nearest boundary with `cross_origin` set replaces the app policy for that subtree. Use `Chano(cross_origin=...)` to set an app-wide policy, or `CrossOrigin.allow_all()` to disable this check in the chosen scope. This is **not CORS**: trusting an origin does not add `Access-Control-Allow-*` headers or grant browsers permission to read responses.

### `guards`

- Sequence of dependency callables (`Callable[..., object]`); generator callables are rejected with `TypeError`.
- Executes **root-to-leaf** in declared order before any handler argument is resolved.
- Shares the per-request dependency cache with handler `Depends(...)`, and short-circuits if any guard returns a `Response`.
- Any `HTTPBearer` or `Outcome` return annotations on guards are included in generated OpenAPI schemas.

### `recover`

- Sequence of sync or async callables `(request: Request, error: ...) -> Response`.
- Selected by parameter 2's annotation: `C` matches `isinstance(error, C)`; `C[B]` where `C` is an `Outcome` and `B` is a class also requires `isinstance(error.content, B)`.
- Tries the **nearest folder first**, then list order within that folder, not the most specific exception type. Handles endpoint `Failure` outcomes (returned or raised), validation and other endpoint exceptions, and matched-route `403`, `405`, and `406` errors.
- A `405` negotiates `Accept` against all representations on that route, with `GET`'s first. A cross-origin `403` takes precedence over a `406`, but can use an already selected representation. A `406` has no selected representation, so `recover_view` and gated `recover_as` hooks skip it.
- In dev, errors from built-in docs or public files use the root boundary's recovery and layouts, without running wrappers.
- A returned `Response` stops recovery, though matching layouts can still render it. Raising passes the exception to remaining candidates, then to Chano's default error mapping (`Failure` sent as-is, or `500` plain text).
- When the return annotation is a fixed-status `Outcome`, OpenAPI replaces a documented failure if the fixed-status `Outcome` types in parameter 2's annotation cover that failure (for example `RequestValidationError -> ApiUnprocessable`). Parameter 2 can be a union of error types; an earlier matching hook still takes precedence.

#### `recover_as`

`recover_as(fn, *, media_type="application/json", when=None, validation_status=None)` creates a `Recover` hook. `fn(error, ...)` can be sync or async. Its first parameter annotation selects the errors it handles; the remaining parameters use normal request injection, including `Request`, `Depends(...)`, and `Query(...)`. Dependencies share the handler's request cache.

- `when` takes a media type or a sequence of media types. It matches the selected request representation, not the response's `media_type`. A matched plain JSON handler counts as `application/json` without setting `request.representation`. A gate never matches a `406`. Omit `when` to handle errors regardless of representation.
- Non-`Response` results are JSON-encoded with the declared response `media_type`. A `Failure` keeps its status, headers, and cookies, with a fresh `Content-Type` and `Content-Length`; a normal exception uses `500`. Set `validation_status` to override the status for `RequestValidationError` only. A returned `Response` is used directly.
- OpenAPI uses the annotated return body and response media type for each documented failure the hook handles, honoring hook order and representation gates. Earlier matching hooks take precedence.
- `recover_view(media_type, view, *, validation_status=422)` is the markup counterpart. It gates on that media type and renders the error view with the matching layouts.

### Unmatched paths

Use `recover_view("text/html", view)` in the root `app/boundary.py` to render a site-wide not-found page. Chano passes `NotFound("Not Found")` to root recovery and renders the full HTML layout. Wrappers do not run because no route matched. A matched handler that returns or raises `NotFound` still uses its own route's normal recovery and response format.

At build time Chano probes root recovery with HTML and JSON requests. It writes the resulting variants as `404.html` and `404.json` under the configured `base_path` and serves them with status 404 without invoking a function. The HTML view can use the default JSON response or pair with `recover_as(..., when=("application/json",))` for a custom JSON body. An unconditional HTML recovery can instead serve just the HTML page. Without a root hook that handles `NotFound`, dev returns the default JSON 404 and deployment keeps the platform's 404.

With both variants, dev and deployment use a first-preference check, not full `Accept` negotiation: JSON is selected only when `application/json` comes first and has no weight or a weight of `1`. Missing `Accept`, `*/*`, a browser's HTML-first header, and `application/json;q=0.9, text/html` all select HTML. Both variants send `Vary: Accept`.

Not-found pages must be renderable without incoming request data such as a required query parameter. If either build probe fails or returns a status other than 404, the build fails.

### `wrap`

- Sequence of async callables `async def wrap(request: Request, call_next: CallNext) -> Response`.
- Executes **root-to-leaf** (outermost first) for HTTP routes only, after a route matches (including `405` responses; never for unmatched `404`s, `/docs`, `public/` files, queues, or schedules).
- `call_next(request)` returns a `Response` before streaming begins. Endpoint errors pass through the route's `recover` hooks before returning to wrappers. Errors raised after the response starts streaming cannot be recovered.
- An exception raised by a wrapper uses the recovery hooks and layouts of its own folder and ancestors, not those of deeper folders. Outer wrappers still receive and can decorate the recovered response.
- Returning without calling `call_next` short-circuits inner wrappers and the handler. A `Failure` returned by a wrapper is sent onward as a response, not recovered again.

## Private Vercel primitive files

Queue consumers (`queue.py`) and private schedules (`schedule.py`) live under `app/` alongside routes, do not inherit ancestor `boundary.py` hooks (which apply to HTTP routes only), support `max_duration`, `memory`, `regions`, and `include`, and are excluded from public HTTP routes and OpenAPI. Route groups (`_group`) are stripped from function names; dynamic and catch-all segments (by name marker or `Boundary(segment=...)`) are rejected.

### `queue.py` (Vercel Queues)

Export `queue = QueueConfig(topic=...)` and a sync or async `CONSUME` handler. The handler cannot be a generator; its parameters default to JSON body fields.

Each `app/**/queue.py` compiles to `functions/_queues/<path>.func/` (`app/queue.py` -> `_queues/index`) with a `queue/v2beta` trigger in `.vc-config.json` and requires `vercel-queue` in the build dependency store.

| Config field | Input | Required / Default | Description |
| --- | --- | --- | --- |
| `topic` | `str` | Required | Topic name (`[A-Za-z0-9_-]+`), wildcard prefix (`prefix*`), or `*` |
| `consumer` | `str` | `"default"` | Consumer group name (reversibly sanitized to match `vercel.queue`) |
| `retry_after` | `int` or `timedelta` | `None` | Whole seconds before retry (`1`–`86400` -> `retryAfterSeconds`) |
| `initial_delay` | `int` or `timedelta` | `None` | Initial delivery delay in whole seconds (`0`–`86400` -> `initialDelaySeconds`) |
| `max_concurrency` | `int` | `None` | Maximum concurrent deliveries (`>= 1` -> `maxConcurrency`) |

Duplicate or overlapping wildcard topics within the same consumer group raise `ValueError`. Returning normally acknowledges the message; raising or returning a `>= 400` `Response` triggers retries.

### `schedule.py` (Vercel Schedules)

Export `schedule = ScheduleConfig(cron=...)` and a sync or async `RUN` handler. The handler cannot be a generator; it supports `Depends()` and `after()`.

Each `app/**/schedule.py` compiles to `functions/_schedules/<path>.func/` (`app/schedule.py` -> `_schedules/index`) with `experimentalTriggers: [{"type": "schedule/v1beta"}]` and a `config.json["schedules"][name]` entry.

| Config field | Input | Required / Default | Description |
| --- | --- | --- | --- |
| `cron` | `str` | Required | 5-field cron expression (cannot constrain both day-of-month and day-of-week) |
| `timezone` | `str` | `None` | Optional IANA timezone name (for example `"UTC"` or `"America/New_York"`) |
| `name` | `str` | Path with `/` -> `-` | Schedule key (`1`–`256` chars, alnum start, `[A-Za-z0-9._-]`) |

Duplicate logical paths or colliding schedule names raise `ValueError`.
