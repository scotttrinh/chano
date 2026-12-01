# Building Serverless Web Applications with Chano

This guide introduces serverless web architecture and explains how to build and deploy Python APIs with **Chano**. It is written for developers who are comfortable with **FastAPI** and Python type hints, but have little or no prior experience with **Next.js** or **Vercel**.

---

## 1. Serverless Architecture: The Mental Model

If you have built APIs with FastAPI, you are used to a **long-lived server process**:

1. You create a single `app = FastAPI()` instance.
2. You attach all your routes, middleware, and startup hooks to that object.
3. You run `uvicorn main:app` on a machine or container that stays alive 24/7, listening on a port.

**Serverless** (specifically Function-as-a-Service, or FaaS) flips this model around. Instead of one always-on process handling every endpoint, your application is split into **isolated functions** that a cloud platform (like Vercel) runs on demand.

### Key Serverless Concepts

- **One function per route**: When a request arrives for `GET /api/items/42`, the platform routes it to the function built specifically for that route. Other routes (`POST /api/orders`, `GET /api/users`) live in separate functions with their own memory, timeouts, and scaling.
- **Cold starts vs. warm invocations**: If no instance of a function is currently running, the platform boots a fresh Python runtime, imports your route's code, and runs the handler. This is a **cold start**. Subsequent requests arriving shortly after reuse that already-warm process (**warm invocations**), skipping startup overhead.
- **Bundle size drives cold-start speed**: Because each cold start loads the function's code and dependencies from disk/network, smaller packages mean faster cold starts. Keeping heavy unused libraries out of a route directly improves latency.
- **Ephemeral execution**: Once a response is sent, the platform may freeze or tear down the function container at any moment. Background threads or `asyncio.create_task()` calls started without telling the platform will be paused or killed—unless you use a platform-aware hook like `wait_until` (which Chano wraps for you via `after()`).
- **CDNs handle static files**: Files that do not change per request (images, text files, even API documentation) should be served directly from the edge CDN rather than waking up a Python function.

---

## 2. How Chano Bridges FastAPI and Serverless

Chano keeps the parts of FastAPI that make Python APIs pleasant to write—typed handler signatures, dependency injection with `Depends()`, automatic request validation, and OpenAPI/Swagger docs—while redesigning the application structure around **one-function-per-route** serverless deployments.

| Concept                 | FastAPI                         | Chano                                                       |
|-------------------------|---------------------------------|--------------------------------------------------------------|
| **App entry point**     | `app = FastAPI()`               | No central app object; routes live in `app/**/route.py`      |
| **Route registration**  | `@app.get("/items/{id}")`       | `def GET(id: int):` inside `app/items/id_/route.py`         |
| **Validation & JSON**   | Pydantic                        | `msgspec` (with optional `pydantic.BaseModel` support)       |
| **Dependencies**        | `Depends(fn)`                   | `Depends(fn)` (per-request cached) + `lazy(factory)`         |
| **Router-level checks** | `APIRouter(dependencies=[...])` | `Boundary(guards=[...])` in `boundary.py`                    |
| **Middleware**          | `@app.middleware("http")`       | `Boundary(wrap=[...])` in `boundary.py`                      |
| **Error handlers**      | `@app.exception_handler(Exc)`   | `Boundary(recover=[...])` in `boundary.py`                   |
| **Startup / lifespan**  | `@asynccontextmanager lifespan` | `lazy(factory)` (initializes on first use per warm instance) |
| **Background tasks**    | `BackgroundTasks`               | `after(fn, *args, **kwargs)` (`wait_until` in production)    |
| **OpenAPI & `/docs`**   | Generated at runtime in Python  | Pre-rendered at build time to static CDN files               |
| **Deployment unit**     | One container running `uvicorn` | One isolated `.func` per route in `.vercel/output`           |

### Why `msgspec` instead of Pydantic?

In a traditional server, Pydantic's import time (~100–200ms) and memory footprint only happen once when `uvicorn` boots. In serverless functions, every cold start pays that cost.

Chano uses [`msgspec`](https://jcristharif.com/msgspec/) for request decoding, validation, JSON serialization, and OpenAPI 3.1 schema generation. `msgspec` is a tiny C extension that decodes and validates JSON in a single pass. If you already use `pydantic.BaseModel`, Chano supports it automatically when Pydantic is imported, without adding Pydantic as a dependency for projects that do not need it.

---

## 3. Project Setup and Layout

Chano targets **Python 3.13+** and works with [`uv`](https://docs.astral.sh/uv/).

A minimal project looks like this:

```text
my-app/
├── pyproject.toml
├── app/
│   ├── route.py
│   └── api/
│       └── items/
│           └── item_id_/
│               └── route.py
└── public/
    └── hello.txt
```

In `pyproject.toml`, declare `chano` as a runtime dependency and `chano[dev]` in `[dependency-groups].dev`:

```toml
[project]
name = "my-app"
version = "0.1.0"
requires-python = ">=3.13"
dependencies = ["chano"]

[dependency-groups]
dev = ["chano[dev]"]
```

Why split `chano` and `chano[dev]`?
- `chano[dev]` installs `uvicorn`, which you need locally when running `chano dev`.
- Deployed Vercel functions run on Vercel's own Python runtime (`vercel-runtime`), so `uvicorn` is unnecessary in production. Keeping it in `[dependency-groups].dev` prevents it from being vendored into your serverless functions.

---

## 4. File-System Routing

Every directory under `app/` is a valid Python identifier, so route modules can colocate views, schemas, and helpers and import them with standard relative imports (`from .views import ...`). Folders define URLs, and special filenames define behavior.

Chano walks your `app/` directory for files named `route.py`:

| File path                      | Public URL           | Description                                                      |
|--------------------------------|----------------------|------------------------------------------------------------------|
| `app/route.py`                 | `/`                  | Root endpoint                                                    |
| `app/health/route.py`          | `/health`            | Static segment                                                   |
| `app/items/item_id_/route.py`  | `/items/{item_id}`   | Dynamic segment (trailing `_`; `item_id` passed to handler)      |
| `app/files/path__/route.py`    | `/files/{path:path}` | Catch-all segment (trailing `__`; matches `files/a/b/c.png`)     |
| `app/_admin/users/route.py`    | `/users`             | Route group (leading `_`; organizes files without changing URL)  |

For literal URL segments containing hyphens, dots, or underscores that collide with markers (such as `/sign-in`, `/status.json`, or `/_health`), or for explicit dynamic segments, declare `Boundary(segment=...)` in that folder's `boundary.py`:

```python
# app/status_json/boundary.py
from chano import Boundary

boundary = Boundary(segment="status.json")
```

Static files in `public/` are served at the root URL (`public/hello.txt` -> `/hello.txt`).

### Match Precedence

Just like Vercel's production router, Chano resolves paths in a predictable order:
1. **Literal routes** (no dynamic segments), e.g., `/items/new`
2. **Generated docs** (`/docs`, `/openapi.json`) and **static files** in `public/`
3. **Dynamic routes** (`item_id_/` or `Boundary(segment="{item_id}")`), e.g., `/items/{item_id}`
4. **Catch-all routes** (`path__/` or `Boundary(segment="{path:path}")`), e.g., `/files/{path:path}`

This guarantees that `/items/new` always wins over `/items/{item_id}`, and a catch-all route never accidentally shadows `/docs` or a file in `public/`.

To check what your `app/` tree resolves to—including URLs, discovery-time `Route.function` names (before build-time bundling or prerendering), and project-relative files in match order—run:

```sh
uv run chano routes
```

Pass `--app <dir>` (or `--app-dir <dir>`) to inspect a non-default app directory; any `base_path` configured in `[tool.chano]` is applied automatically.

### Defining HTTP Handlers in `route.py`

Export top-level functions named after HTTP methods (`GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `HEAD`). Handlers can be synchronous (`def`) or asynchronous (`async def`)—Chano automatically runs synchronous handlers in a worker thread (`asyncio.to_thread`) so they never block the event loop.

```python
# app/route.py
def GET():
    return {"message": "Hello from Chano"}
```

If a route defines `GET` without `HEAD`, Chano automatically handles `HEAD` requests using `GET` and omits the response body.

---

## 5. Request Parameters, Validation, and Models

Like FastAPI, Chano reads your handler's signature and type annotations to determine where each argument comes from and how to validate it. Invalid requests automatically receive a `422 Unprocessable Entity` JSON response with field-level error locations.

### Source Inference Rules

For each parameter in a handler (or a `Depends` function):

1. **`Depends(fn)`** (as a default value: `user: User = Depends(fn)`) — calls `fn`, resolving its own signature recursively and short-circuiting if `fn` returns a `Response`.
2. **`Request` annotation** — injects the raw `chano.Request` object.
3. **Explicit markers** — `Query()`, `Header()`, `Cookie()`, or `Body()` inside `Annotated[...]` override automatic inference. Using a source marker as a default value raises `TypeError`.
   - `Header()` automatically maps Python underscores to HTTP hyphens (e.g., `x_request_id: Annotated[str | None, Header()] = None` reads `x-request-id`) unless you specify `Header(alias=...)`.
4. **Path parameter** — if the parameter name matches a dynamic or catch-all segment in the route's directory path, it comes from the URL path.
5. **Request body model** — if the type is a `msgspec.Struct`, `dataclass`, `attrs` class, or `pydantic.BaseModel`, it is decoded from the JSON request body.
6. **Query parameter** — anything else defaults to a query parameter.

### Single vs. Multiple Body Parameters

- **One body parameter**: Chano decodes the raw request bytes directly into your model in a single pass.
- **Multiple body parameters** (e.g., `item: Item, count: Annotated[int, Body()]`): Chano expects a JSON object keyed by parameter name (`{"item": {...}, "count": 3}`), matching FastAPI's `Body(embed=True)` behavior automatically.

### Example with `msgspec.Struct` and `Meta`

Attach validation constraints to any parameter or model field using `Annotated[..., Meta(...)]`. You can combine `Meta(...)` with `Query()`, `Header()`, `Cookie()`, or `Body()` and a Python default value:

```python
# app/api/items/item_id_/route.py
from typing import Annotated

from msgspec import Meta, Struct

from chano import Cookie, Header, Query


class Item(Struct):
    name: Annotated[str, Meta(min_length=1, max_length=100)]
    price: Annotated[float, Meta(gt=0)]
    tags: Annotated[list[str], Meta(max_length=10)] = []


def GET(
    item_id: Annotated[int, Meta(ge=1)],
    limit: Annotated[int, Meta(ge=1, le=100), Query()] = 20,
    verbose: bool = False,
):
    """Fetch an item."""
    return {"item_id": item_id, "limit": limit, "verbose": verbose}


async def PUT(
    item_id: Annotated[int, Meta(ge=1)],
    item: Item,
    x_trace_id: Annotated[str | None, Meta(min_length=8), Header()] = None,
    session: Annotated[str | None, Cookie()] = None,
) -> Item:
    """Update an item."""
    return item
```

### Accessing Vercel Request Metadata

When deployed to Vercel, the edge network attaches request metadata headers. `Request` exposes them directly—with safe local fallbacks so your code works unchanged in `chano dev` and tests:

```python
from chano import Request


def GET(request: Request):
    return {
        "request_id": request.id,  # x-vercel-id, or a generated UUID locally
        "ip": request.ip,          # x-real-ip / x-forwarded-for / client host
        "country": request.geo.country,
        "city": request.geo.city,
    }
```

> **Security note**: Outside Vercel, `x-vercel-*` and `x-forwarded-for` headers can be spoofed by clients. Never use `request.ip` or `request.geo` for authorization decisions.

---

## 6. Chano Idioms for Application Structure

Because Chano deploys each `route.py` as an independent function, there is no central `app` object where you can call `app.include_router()`, `app.add_middleware()`, or `@app.on_event("startup")`. Instead, Chano uses **file-system conventions** and **lazy initialization**.

### 1. `Depends()` and `HTTPBearer()`

`user: User = Depends(fn)` works like FastAPI's dependency injection, with static type checking:
- Dependencies can declare their own parameters (queries, headers, cookies, bodies, or other `Depends`) and return `Outcome`/`Failure` responses to short-circuit the request.
- Results are cached **per request** by callable identity, so if two dependencies both depend on `get_db`, `get_db` runs once for that request.
- Because `Depends(...)` is a default value, place dependency parameters after required path/body parameters (or use `*`).

Dependencies can be plain functions, `async` functions, or callable instances—for example, sharing pagination or auth across handlers:

```python
from typing import Annotated

from msgspec import Meta, Struct

from chano import Depends, HTTPBearer, Query
from chano.status import Unauthorized

bearer = HTTPBearer()


class PageParams(Struct):
    skip: int
    limit: int


def pagination(
    skip: Annotated[int, Meta(ge=0), Query()] = 0,
    limit: Annotated[int, Meta(ge=1, le=100), Query()] = 20,
) -> PageParams:
    return PageParams(skip=skip, limit=limit)


def current_user(token: str = Depends(bearer)) -> str | Unauthorized:
    if token != "secret":
        return Unauthorized("Not authenticated")
    return "alice"


def GET(
    user: str = Depends(current_user),
    page: PageParams = Depends(pagination),
):
    return {"user": user, "skip": page.skip, "limit": page.limit}
```

- `token: str = Depends(bearer)` extracts the token from `Authorization: Bearer <token>`, returns `Unauthorized` (`401` with `WWW-Authenticate: Bearer`) if missing, and registers an HTTP Bearer security scheme and `401` response in `openapi.json`.
- Any `Outcome` or `Failure` in a handler's or dependency's return union is automatically documented in `openapi.json`.

### 2. `lazy()` Instead of Startup/Lifespan Hooks

In FastAPI, you create database pools or HTTP clients in a `lifespan` function at server startup. In serverless, **there is no global app startup**—a function only initializes what it needs when it cold-starts.

Use `lazy(factory)` to create a process-wide singleton on first call (thread-safe for sync factories, task-safe for async factories), which is then reused across warm invocations:

```python
import httpx

from chano import Depends, lazy


def create_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10.0)


get_http_client = lazy(create_http_client)


async def GET(client: httpx.AsyncClient = Depends(get_http_client)):
    resp = await client.get("https://httpbin.org/uuid")
    return resp.json()
```

### 3. Folder-Scoped `boundary.py`

In FastAPI, you protect a group of endpoints with `APIRouter(dependencies=[...])`, add middleware with `@app.middleware("http")`, and register error handlers with `@app.exception_handler(...)`. In Chano, drop a `boundary.py` file into any folder under `app/` exporting `boundary = Boundary(guards=..., recover=..., wrap=...)`:

```python
# app/_admin/boundary.py
import time

from chano import (
    Boundary,
    CallNext,
    Depends,
    ErrorDetail,
    Failure,
    HTTPBearer,
    JSONResponse,
    Request,
    Response,
)
from chano.status import Forbidden

bearer = HTTPBearer()


def require_admin(token: str = Depends(bearer)) -> None | Forbidden:
    if token != "admin-secret":
        return Forbidden("Admin access required")
    return None


def format_failure(request: Request, exc: Failure[ErrorDetail]) -> Response:
    return JSONResponse(
        {"error": exc.content.detail, "path": request.path},
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def timing(request: Request, call_next: CallNext) -> Response:
    start = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - start) * 1000
    response.headers["x-response-time"] = f"{elapsed_ms:.2f}ms"
    return response


boundary = Boundary(
    guards=[require_admin],
    recover=[format_failure],
    wrap=[timing],
)
```

- **`guards`** run root-to-leaf before handler arguments resolve (sharing the per-request `Depends` cache), and a returned `Response` short-circuits the request. Because `_admin` is a route group, `app/_admin/users/route.py` stays at `/users`.
- **`recover`** functions are matched by their second parameter's type annotation, running nearest-to-leaf first then in list order. Returning a `Response` is final; raising continues outward to remaining candidates or Chano's default error mapping.
- **`wrap`** functions run root-to-leaf (outermost to innermost) on HTTP routes only.

### 4. Colocating Views, Schemas, and Helpers

When every folder along a route's path is a valid Python identifier, Chano loads `route.py`, `boundary.py`, `queue.py`, and `schedule.py` under their real package name (`app.<dotted path>`). You can place views, schemas, and helpers beside your routes and import them with standard relative imports—with no `__init__.py` required (and if you add an `__init__.py`, it runs normally):

```python
# app/incidents/route.py
from .views import render_incidents


def GET():
    return render_incidents()
```

```python
# app/incidents/detail/route.py
from ..views import render_incident_row
```

- **Shared module identity**: Sibling and child routes importing the same colocated module share one module object, and importing `app.incidents.views` in a test or script returns that same object—so monkeypatching it affects the running app.
- **Tree-shaking**: `chano build` statically traces relative imports into colocated modules and vendors their third-party dependencies only for functions that import them.

#### Tooling Settings for Colocated Modules

| Tool | Configuration |
|------|---------------|
| **ty**, **pyright** | None required. |
| **mypy** | Set `explicit_package_bases = true` (namespace packages are enabled by default). |
| **pytest** | For tests colocated under `app/`, pass `--import-mode=importlib` and set `consider_namespace_packages = true`. Tests outside `app/` that import `app.…` need the project root on `pythonpath`. |
| **ruff** | Clean by default. If you enable `INP` rules, ignore `INP001` for `app/` or add `__init__.py` files—both work. |

---

## 7. Responses, Streaming, and Background Work

### Standard Responses and Cookies

Returning a `dict`, `list`, or `Struct` automatically returns a `JSONResponse` with status `200`. When you need custom status codes, headers, or non-JSON formats, return a `Response` subclass:
- `JSONResponse(content, status_code=200, headers=...)`
- `HTMLResponse(html)`
- `PlainTextResponse(text)`
- `RedirectResponse(url, status_code=307)`
- `Response(content, status_code=200, media_type=...)`

All response classes support `set_cookie()` and `delete_cookie()`. `set_cookie()` defaults to secure flags (`Secure=True`, `HttpOnly=True`, `SameSite="lax"`, `Path="/"`), which modern browsers also accept on `localhost` during development.

### Streaming and Server-Sent Events (SSE)

For LLM token streams or live updates, return `StreamingResponse` or `SSEResponse`:

```python
import asyncio

from chano import SSEResponse, ServerSentEvent


async def event_stream():
    for i in range(3):
        yield ServerSentEvent(data={"step": i}, event="progress")
        await asyncio.sleep(0.5)


async def GET():
    return SSEResponse(event_stream(), ping=15)
```

- `SSEResponse` sets `content-type: text/event-stream` and `cache-control: no-cache`, automatically encodes `dict` or `Struct` payloads as JSON, and optionally sends `: ping` keepalive comments every `ping` seconds.
- If the client disconnects mid-stream, Chano cancels the producer and closes the iterator cleanly.

### Background Work with `after()`

In serverless environments, returning an HTTP response signals to the platform that the invocation is done. If you spawn an unawaited task, it may be frozen before completing.

Chano provides `after(fn, /, *args, **kwargs)` to schedule sync or async work after the response is sent:

```python
from chano import after


async def send_audit_log(user_id: str, action: str) -> None:
    ...  # async HTTP call or DB write


def POST(user_id: str):
    after(send_audit_log, user_id, "created_item")
    return {"status": "accepted"}
```

- In **`chano dev`** and tests, queued callbacks drain cleanly in the request's `finally` block.
- In **built Vercel functions**, `after()` delegates to `vercel.functions.wait_until`, telling Vercel to keep the function alive until the background work finishes.

---

## 8. Taking Advantage of Serverless

### Per-Route Function Configuration

Because every `route.py` becomes its own function, you can tune compute resources per endpoint using module-level variables (modeled after Next.js route segment config):

```python
# app/api/reports/route.py
max_duration = 60  # seconds
memory = 2048      # MB
regions = ["iad1"] # pin to a specific Vercel region (e.g. near your database)
```

Other route-level options:
- `include = ["some-pkg"]` — explicitly bundles a package if it is loaded dynamically and missed by static import tracing.

To hide individual methods from `/openapi.json` and `/docs` (or set `tags`, `summary`, `deprecated`, `operation_id`, `response_description`, or `openapi_extra`), decorate the handler with `@openapi(include_in_schema=False)`.

### Dependency Tree-Shaking

When you run `chano build`, Chano performs **static AST import tracing** starting from each `route.py` and its ancestor `boundary.py` files. Only the third-party distributions that a route actually uses (plus their transitive dependencies) are hard-linked into that function's `_vendor/` directory.

For example, if only `app/api/reports/route.py` imports `pandas` or `pillow`, only that function pays the bundle-size cost—your `/api/health` function stays tiny and cold-starts in milliseconds.

To inspect why a distribution was included or excluded for a function, pass `--explain`:

```sh
uv run chano build --explain api/items/[item_id]
```

Chano also runs an isolated import check on each built function at build time (when targeting the host platform) and warns or fails if a function approaches Vercel's bundle size limits.

### Project Configuration (`[tool.chano]`)

You can configure project-wide settings in `pyproject.toml`:

```toml
[tool.chano]
base_path = "/api"   # mount all routes, static files, and /docs under /api
tree_shake = true    # default: true (set false to bundle all dependencies everywhere)
include = []         # distribution names to bundle into every function
```

Setting `base_path = "/api"` lets you write your `app/` directory without an extra `api/` wrapper folder while serving `/api`, `/api/docs`, `/api/openapi.json`, and `/api/<static>`.

---

## 9. Local Development, Building, and Deploying

### 1. Local Development

Run the local ASGI server with hot reload (reloads on `.py` and `pyproject.toml` changes):

```sh
uv run chano dev
```

- API routes: `http://127.0.0.1:8000`
- Interactive Swagger UI: `http://127.0.0.1:8000/docs`
- OpenAPI 3.1 schema: `http://127.0.0.1:8000/openapi.json`

### 2. Building for Production

Compile the project into Vercel's Build Output API v3 directory (`.vercel/output/`):

```sh
uv run chano build
```

What `chano build` produces:
- `.vercel/output/static/` — `public/` assets plus pre-rendered `openapi.json` and `docs.html`
- `.vercel/output/functions/` — one `<route>.func/` directory per `route.py`, containing a minimal ASGI entrypoint, your project files, `.vc-config.json`, and tree-shaken `_vendor/` dependencies
- `.vercel/output/config.json` — Vercel routing table (`filesystem` check first, then `/docs` rewrite, then dynamic route regex rewrites)

Useful flags:
- `--platform native` — target your local machine's architecture instead of Vercel's default Linux platform
- `--output <dir>` — write to a custom directory
- `--explain <function>` — print the dependency tree-shaking report for a specific function

### 3. Deploying to Vercel

Install the [Vercel CLI](https://vercel.com/docs/cli) and deploy the prebuilt output directly:

```sh
vercel deploy --prebuilt
```

Because `chano build` already assembled `.vercel/output/`, Vercel uploads the static files and functions directly without needing a remote build step.

### Pairing with a Frontend (Optional)

If you later add a Next.js (or other) frontend in the same repository, you can deploy both as **Vercel Services** using a `vercel.json` at the workspace root:
- Set `base_path = "/api"` in the backend's `pyproject.toml`.
- Configure `vercel.json` to route `/api/:path*` to the Chano service and `/(.*)` to the frontend service.
- Run `vercel dev --local` to develop both services together on `http://localhost:3000`.
