# First-Class HTMX Support for Chano (`chano` Core Affordances + `chano-htmx`)

**Date:** 2026-11-29  
**Status:** Agreed design, not yet implemented. The build order is in [htmx-plan.md](htmx-plan.md).

## Goal

Enable first-class HTMX support for Chano applications while keeping `chano` core dependency-free (`msgspec` only), serverless-bundle-minimal, and HTMX-agnostic. The design splits into:

1. **Minimal format-agnostic affordances in `chano` core** — content-type-aware `Body` decoding (`415` on unsupported types), a `Boundary` / `Chano` response `negotiate` hook (`406` when `Accept` excludes produced media types), and `Outcome.media_type` support in OpenAPI.
2. **A separate `chano-htmx` companion package** — `Htmx` request `Depends`, `HTMLOutcome` (`Ok`, `Created`, etc.), `Fragment` / `OOB`, `HxHeaders` builder + `TypedDict`, `HtmxRenderer` (`Struct` → HTML fragment via registry or `__html__()`), content negotiation, and HTML error recovery.

---

## 1. `chano` Core Affordances

### 1.1 Content-Type-Aware `Body` (`src/chano/params.py`, `src/chano/status.py`)

- Add `UnsupportedMediaType` (**415**) and `NotAcceptable` (**406**) as `Failure` subclasses in `src/chano/status.py`.
- `_decode_body` inspects the request `Content-Type` header (stripping parameters such as `; charset=utf-8`):
  - `application/json` (or absent `Content-Type`, preserving existing behavior): `msgspec.json.decode` (or Pydantic adapter).
  - `application/x-www-form-urlencoded`: decode UTF-8 and parse with `urllib.parse.parse_qs(text, keep_blank_values=True)`. Fields annotated as sequence/list types receive the full list of values; scalar fields receive the last value. Convert to the target `Struct` / type via `msgspec.convert(data, annotation, strict=False)` so `"42"` → `int`, `"true"` / `"on"` → `bool`, etc.
  - Any other `Content-Type`: raise `UnsupportedMediaType` (**415**).
- **OpenAPI (`src/chano/openapi.py`):** Document `application/x-www-form-urlencoded` alongside `application/json` for `Body` parameters (with optional `Body(media_types=...)` to restrict a route when desired).

### 1.2 Response Negotiation Hook (`src/chano/app.py`, `src/chano/responses.py`)

- Define `Negotiate = Callable[[Request, Any], Response | Awaitable[Response] | None]`.
- Add `negotiate: Sequence[Negotiate] = ()` to `Boundary` (and app-level `negotiate` on `Chano` if desired).
- Ensure `Outcome[T]` retains `self.content` (already true) so negotiators can inspect the typed payload of `OK(todo)` without re-parsing JSON.
- **Execution order after a handler returns `result`:**
  1. If `isinstance(result, Failure)`: raise `result` so it flows through `Boundary.recover` as today.
  2. Run `negotiate` hooks from leaf `Boundary` to root (and app-level): the first hook returning a `Response` wins. If a hook raises `NotAcceptable` (or another `Failure`), it flows through `Boundary.recover`.
  3. Default fallback (when all hooks return `None` or none are configured):
     - If `isinstance(result, Response)`: use it as-is.
     - Otherwise: wrap in `JSONResponse(result)`.
  4. **Strict `Accept` enforcement:** When the client sends an `Accept` header that explicitly excludes the selected response's `media_type` (i.e., neither `*/*`, `type/*`, nor the exact `media_type` is accepted with `q > 0`), raise `NotAcceptable` (**406**) instead of silently sending `application/json`. (`Accept: */*`, missing `Accept`, and browser defaults containing `*/*` continue to match `application/json`.)

### 1.3 OpenAPI `Outcome.media_type` Support (`src/chano/openapi.py`)

- When a handler's return union contains an `Outcome` subclass whose `media_type` is not `"application/json"` (e.g., `htmx.Ok[Todo]` with `media_type = "text/html"`), emit that `media_type` under `responses[status]["content"]` with `{"schema": {"type": "string"}}` rather than assuming `application/json`.

### 1.4 General Build-Time Asset Hooks (`src/chano/config.py`, `src/chano/build.py`, `src/chano/cli.py`)

- **`[[tool.chano.assets]]` in `pyproject.toml`:** Tool-agnostic asset pipeline entries with `build` (run by `chano build` before `_write_static()` copies `public/` to `.vercel/output/static/<base_path>/`, failing the build on non-zero exit) and optional `dev` (spawned as managed watcher processes by `chano dev` and terminated on exit). Supports Tailwind CLI, Sass, Lightning CSS, esbuild, TypeScript, etc. without special-casing any tool.
- **`static_url(path)` helper:** Prefixes `base_path` and optionally appends a content-hash query string (`?v=<sha256[:8]>`) from the file in `public/` for cache-busted CDN serving without requiring a bundler manifest.

### 1.5 Static Prerendering & ISR (`src/chano/build.py`)

- **Per-route build metadata** (alongside Chano's existing per-route function config):
  - `prerender = True`: executes the route at `chano build` time and writes the resulting HTML/JSON directly into `.vercel/output/static/<base_path>/...` for 0ms Edge CDN serving (extending `_plan_static` beyond `docs.html`).
  - `revalidate = <seconds>` (ISR): emits a sibling `<route>.prerender-config.json` (`{"expiration": <seconds>, ...}`) next to the route's `.func` in `.vercel/output/functions/` (with optional `bypass_token` for on-demand revalidation via `x-prerender-revalidate`).
- **Negotiation safety:** Negotiated routes that opt into caching/ISR must emit `Vary: HX-Request, Accept` (or separate static/API routes) so Edge caches never serve HTML fragments to JSON clients or vice versa.

---

## 2. `chano-htmx` Package Architecture (HTMX 4)

`chano-htmx` depends only on `chano` (and `msgspec` transitively). Because routes and boundaries import it normally, Chano's static AST import tracer (`_trace.py`) automatically bundles it only into the serverless functions that use it.

### 2.1 Request Primitives (`Htmx` via `Depends`)

- `Htmx` (frozen `msgspec.Struct`) injected via `htmx: Htmx = Depends(get_htmx)` targeting HTMX 4 headers:
  - `request: bool` (`HX-Request == "true"`)
  - `request_type: Literal["partial", "full"] | None` (`HX-Request-Type`: `"partial"` or `"full"`)
  - `boosted: bool` (`HX-Boosted == "true"`)
  - `history_restore: bool` (`HX-History-Restore-Request == "true"`)
  - `target: str | None` (`HX-Target`, formatted as `tag#id` or `tag`)
  - `source: str | None` (`HX-Source`, formatted as `tag#id` or `tag`)
  - `current_url: str | None` (`HX-Current-URL`)
  - `is_partial` property (`True` for partial swaps, `False` for `"full"`, `HX-Boosted`, or `HX-History-Restore-Request`)
- `base_path`-aware URL helper (e.g., `htmx.url("/todos/1")`) that prefixes `request.base_path` so `hx-get` / `hx-post` attributes work identically in local dev and deployed prefixes.

### 2.2 Response Primitives & `HxHeaders` Builder

- **`HTMLOutcome[T]` (`Ok[T]`, `Created[T]`, `Accepted[T]`):** Subclasses of `chano.responses.Outcome[T]` with `media_type = "text/html"` and `render()` honoring `__html__()` and HTML-escaping plain strings.
- **`Fragment(*parts)`, `Partial(content, *, target=None, id=None, swap=None)`, & `OOB(content, *, swap="outerHTML", target=None)`:** Compose multiple rendered `Struct`s, `__html__()` objects, HTMX 4 `<hx-partial>` elements, or `hx-swap-oob` blocks into a single `text/html` response.
- **`HxResponseHeaders` (`TypedDict`) & `HxHeaders` Builder:**
  - `HxResponseHeaders` defines HTMX 4 typed keys (`HX-Location`, `HX-Push-Url`, `HX-Redirect`, `HX-Refresh`, `HX-Replace-Url`, `HX-Reswap`, `HX-Retarget`, `HX-Reselect`, `HX-Trigger`). (HTMX 4 consolidates `HX-Trigger-After-Swap` / `HX-Trigger-After-Settle` into `HX-Trigger`.)
  - `HxHeaders` provides a fluent builder (`HxHeaders().trigger("todo-created").retarget("#list").reswap("beforeend")`) that is usable directly as `headers=...` (a `dict[str, str]` subclass with `.build()`), alongside standalone helper functions (`hx_trigger(...)`, `hx_redirect(...)`, etc.).
- **HTMX + SSE:** `sse_fragment(event, data, renderer=...)` and `async_sse_fragment(...)` render a `Struct` or `Fragment` into a `chano.ServerSentEvent` for HTMX 4's `hx-sse` extension.

### 2.3 `Struct` → Fragment Rendering (`HtmxRenderer`)

`HtmxRenderer` resolves a Python value `v` to an HTML string in this order:

1. **Registered type renderer** (`@renderer.register(Todo)` or `renderer.register(list[Todo], ...)`): keeps `Struct`s pure data with zero HTML coupling; supports both sync and async renderers.
2. **`__html__()` protocol:** Works natively with `htpy`, `markupsafe`, Jinja2 `Markup`, or a `Struct` implementing `def __html__(self) -> str:`.
3. **`str` fallback:** HTML-escaped via `html.escape(v)` unless marked safe via `__html__()`.

### 2.4 Content Negotiation & Error Recovery

- **`negotiate(renderer, *, layout=None)`** (for `Boundary.negotiate`):
  - Extracts `payload = result.content` if `isinstance(result, Outcome)` else `result` (preserving `result.status_code` and `result.headers` when present).
  - If `HX-Request: true`: returns `HTMLResponse` with `Vary: HX-Request, Accept` (applying `layout` when `HX-Request-Type: full`, `HX-Boosted: true`, or `HX-History-Restore-Request: true`).
  - Else if `Accept` prefers/matches `text/html`: renders `layout(fragment, request)` if `layout` is provided, otherwise the bare fragment, with `Vary: HX-Request, Accept`.
  - Else if `Accept` matches `application/json` (or `*/*`): returns `JSONResponse(payload)` (preserving status/headers) with `Vary: HX-Request, Accept`.
  - Else: raises `NotAcceptable` (**406**).
- **`html_error_recover(renderer, *, validation_status=422)`** (for `Boundary.recover`):
  - When `HX-Request: true` (or `Accept: text/html`), renders `RequestValidationError` (422) and `Failure`s (404, 403, 406, 415, etc.) into HTML error fragments (which HTMX 4 swaps into the target by default).
  - For non-HTML API clients, re-raises `exc` so Chano's default JSON `Failure` response is emitted.

### 2.5 Nested `Boundary` Layouts (`layout`)

`Boundary.wrap` in `chano` already composes root-to-leaf (`app/boundary.py` outermost, sub-folder `boundary.py` inner). `chano-htmx` provides `layout(fn, *, target=None)` as a standard `Wrap` middleware:

- Runs outside `negotiate` and `recover`, passing through non-`text/html` responses, `StreamingResponse`/`SSEResponse`, `204`/`304`, and `HX-Redirect`/`HX-Location` responses untouched while preserving status, headers, and cookies.
- **Direct navigation / `HX-Request-Type: full` / `HX-Boosted: true` / `HX-History-Restore-Request: true`:** All ancestor layouts wrap leaf → root into a full HTML document.
- **Targeted partial HTMX swap (`HX-Request: true`):** If `HX-Target` matches a layout's `target` (matching `#id` or `tag#id`, e.g. `section#dash`), wrapping stops inside that layout (partial layout rendering); otherwise all layouts are skipped so only the bare fragment is returned.

---

## 3. Testing Plan

- **`chano` core (`tests/`):**
  - `params.py`: `application/x-www-form-urlencoded` decoding (scalars, `list[T]`, `strict=False` coercion, empty body) and `415 UnsupportedMediaType` on unknown `Content-Type`.
  - `app.py` / `Boundary`: `negotiate` execution order (leaf-to-root), fallback to `JSONResponse` / `Response`, `Outcome.content` preservation, and `406 NotAcceptable` (including `Boundary.recover` handling).
  - `openapi.py`: `Outcome.media_type = "text/html"` schema output and `application/x-www-form-urlencoded` request body schemas.
  - Static checks: `uv run ty check`, `uv run ruff check .`, `lat check`.
- **`chano-htmx`:**
  - `Htmx` `Depends` header parsing and `base_path` URL generation.
  - `HxHeaders` builder + `HxResponseHeaders` `TypedDict` + `Fragment` / `OOB`.
  - `HtmxRenderer` resolution order and `negotiate` matrix (`HX-Request`, `Accept: text/html`, `Accept: application/json`, `Accept: application/xml` → `406`).
  - `html_error_recover` for `RequestValidationError` and `Failure`.
