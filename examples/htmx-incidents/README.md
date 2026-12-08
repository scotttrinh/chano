# Pulse — Full-Stack Serverless Incident Command (`chano` + `chano-htmx` + HTMX 4)

> **Design stress-test example** written against the revised `chano` + `chano-htmx` representations, layouts, bundling, and valid Python module directory design (see [`lat.md/representations.md`](../../lat.md/representations.md) and [`lat.md/routing.md`](../../lat.md/routing.md) for the implemented behavior).

**Pulse** is an Incident & Status Page Command Center (Linear + Incident.io + Statuspage) built to exercise Chano's multi-representation, hypermedia, colocated views, and serverless primitives in a realistic web application.

## Run locally

From the repository root, with [uv](https://docs.astral.sh/uv/) and Node.js 22+ with npm installed:

```sh
cd examples/htmx-incidents
npm install
uv sync --locked
uv run chano dev
```

Open <http://127.0.0.1:8000/incidents>. Sign in as `maya@pulse.dev` with password `pulse`. The first run seeds `pulse.db`; `chano dev` also compiles and watches the stylesheet. With the same dependencies installed, `uv run --locked chano build` produces `.vercel/output`.

**Storage and streaming are instance-local.** Pulse uses a SQLite file and keeps SSE subscribers in memory. Isolated stream functions and other workers do not share the file or receive each other's broadcasts. Use shared persistent storage and a pub/sub service before running multiple instances.

**Demo authentication only.** The displayed accounts and shared password are public; do not use them to protect real data. The signed, unencrypted session expires after 24 hours on the server and in the browser. Its cookie is `HttpOnly; SameSite=Lax`, with `Secure` on HTTPS and in Vercel preview/production. Local HTTP works without `Secure`.

Set `PULSE_SESSION_SECRET` to a random secret shared by all instances for persistent sessions (for example, generate one with `openssl rand -hex 32`). Without it, local sessions use a random per-process key and stop working on restart. Vercel preview and production require an explicit secret. Replace the demo login with production identity and session management before using Pulse outside a demo.

To run the Pulse HTTP regressions from the repository root, use `uv run --locked pytest -q packages/chano/tests/test_pulse.py`. They use the example dependencies, an in-memory database and a local ASGI transport; no Node server or browser is required.

## Stack

- **API representations:** `GenericRepresentation(shape=...)` wraps the incident list and detail as `{"service":"pulse","data":...}` for `Accept: application/vnd.pulse+json`; `Accept: application/json` still returns the original payload. `recover_as` maps JSON clients' failures to RFC 9457 `application/problem+json`. OpenAPI describes the specialized envelope and Problem schemas.
- **Evidence uploads:** With `chano[multipart]` installed, the `Upload` parameter enables multipart decoding for the attachment route and binds the file alongside an optional caption. Pulse logs filename, content type, size, and caption to the internal timeline; it does not retain the file bytes. Treat all upload metadata as untrusted.
- **Build output:** `chano build` renders `404.html` and `404.json` from root recovery and emits `error`-phase routes. `[tool.chano] exclude` keeps `pulse.db*`, `styles/`, and `package*.json` out of function bundles; `app/` still ships with the functions and compiled `public/app.css` ships as a static asset.
- **Backend & Routing:** `chano` (identifier-only file-based routes with `_group` / `param_` markers and `Boundary(segment=...)`, colocated `views.py` via relative imports, stacked `@represent_html` / `@represent_json` / `@represent_markdown`, `Rendered[PageMeta]`, `Boundary(layouts=..., bundle=...)`, `Body` form decoding, cross-origin protection, `Prerender`, `Revalidate` ISR, `[[tool.chano.assets]]`, `static_url()`, `after()`, SSE, Vercel Queues, Vercel Schedules)
- **Persistence:** [`sqlstruct`](https://github.com/scotttrinh/sqlstruct) (`SQLStruct(..., table=True)`, `Field`, `Session.exec()`, `select`, `col`) + **SQLite** (WAL mode + `PRAGMA foreign_keys=ON`) — the same `SQLStruct` models back SQLite tables, `msgspec` JSON/OpenAPI responses, and HTML/Markdown views with zero DTO duplication
- **Hypermedia Layer:** `chano-htmx` (`Htmx` `Depends` with `hx.targets()`, `html_error_recover`, `layout(..., slot=..., on_slot=...)`, `Fragment`, `Partial`, `HxHeaders`, `sse_fragment`)
- **Python HTML Authoring:** [`htpy`](https://htpy.dev/) (type-safe Python elements implementing `__html__()`, auto-escaping all interpolated values)
- **Client Interactivity:** [**HTMX 4.0.2**](https://four.htmx.org/) (+ `hx-sse` 4.0.2) and [**Hyperscript**](https://hyperscript.org/) — zero custom JavaScript files
- **Component Library:** [**DaisyUI v5**](https://daisyui.com/) on **Tailwind CSS v4**, compiled via `[[tool.chano.assets]]`

## Application Map

| Path | Primitive(s) Exercised |
|---|---|
| `app/boundary.py` | Root `Boundary`: `html_error_recover(render_error)` + `recover_as(render_problem)` for DaisyUI alerts and Problem JSON, `layout(root_shell)`, and both build-time 404 pages |
| `app/route.py`, `app/views.py` | `GET /` with `RouteConfig(cache=Prerender())` and `@represent_html(landing_view)` (`from .views`) → static `.vercel/output/static/index.html` |
| `app/status/route.py`, `app/status/views.py` | `GET /status` with `RouteConfig(cache=Revalidate(...))` with a one-minute interval and bypass token (Vercel ISR) and `@represent_html(status_page_view)` alone |
| `app/status_json/boundary.py`, `app/status_json/route.py` | `GET /status.json` via `Boundary(segment="status.json")`, JSON-only ISR sibling sharing `store.status_page()` |
| `app/login/` (`route.py`, `views.py`), `app/logout/` (`route.py`, `views.py`) | `application/x-www-form-urlencoded` `Body` decoding, `HttpOnly` signed session cookie, stacked `@represent_html` + `@represent_json` with `HX-Redirect` in HTML views, HTMX 4 `hx-status:401` / `hx-status:422` inline error swaps |
| `app/_console/boundary.py` | Route-group auth `guard` (`request.representation`-aware), nested `layout(console_shell, slot="#console-main", on_slot=console_updates)` requiring `PageMeta`, and `bundle=Bundle(max_duration=timedelta(seconds=30), memory=1024)` |
| `app/_console/incidents/route.py`, `views.py` | Live search/filter (`hx-swap="morph"`, `hx-push-url="true"`), pagination, HTML, JSON, Markdown, and `@pulse_envelope` vendor JSON, view-level `hx.targets("#incidents-table")`, form creation with checkboxes & multi-value `tags: list[str]`, `Fragment` + `Partial` + `HxHeaders().trigger("incident-created")` in `Rendered[PageMeta]` |
| `app/_console/incidents/incident_id_/route.py`, `views.py` | War Room detail (`/incidents/{incident_id}`, HTML, JSON, Markdown, and `@pulse_envelope` vendor JSON) using `from .views` and `from ..views`, view-level `hx.targets("#incident-header")` on `PATCH`, `DELETE` returning `OK[DeletedIncident]` with HTMX 4 `swapEmpty:true` + `Partial` updates |
| `app/_console/incidents/incident_id_/updates/route.py` | Timeline updates (`from ..views import incident_header_card, timeline_item`), SSE broadcast, `after()` background notification enqueue, multi-target `Partial` updates in HTML view |
| `app/_console/incidents/incident_id_/attachments/route.py` | `POST /incidents/{incident_id}/attachments` binds multipart `Upload` and caption, records an internal timeline entry, and returns a `Rendered[PageMeta]` HTMX append or `Created[TimelineUpdate]` JSON |
| `app/_console/incidents/incident_id_/stream/route.py` | `SSEResponse` with `sse_fragment(timeline_item(update))` (`from ..views import timeline_item`) and HTMX 4 `hx-sse:connect` (`RouteConfig(isolate=True, max_duration=timedelta(minutes=1))`) |
| `app/_console/services/` (`route.py`, `views.py`, `service_id_/route.py`) | Service catalog & live health toggling (`from .views` / `from ..views`) with on-demand ISR revalidation of `/status` and `/status.json` |
| `app/queues/notifications/queue.py` | Private Vercel Queue consumer (`QueueConfig(topic="incident-notifications", ...)`) |
| `app/schedules/sla_check/schedule.py` | Private Vercel Cron schedule (`ScheduleConfig(cron="*/15 * * * *", ...)`) |
| `ui/` (`components.py`, `layouts.py`, `meta.py`) | Shared cross-route components (badges, toast, error alert, uptime bar), root/console layout shells, and `PageMeta` |

### Hyperscript (`_=""`) Patterns (Zero Custom JS)

- DaisyUI `<dialog>` modal open/close + auto-close & form reset on `incident-created from window`
- Global `⌘K` / `Ctrl+K` Command Palette (`on keydown[key=='k' and (metaKey or ctrlKey)] from window`)
- Theme switcher (`corporate`, `night`, `light`, `dark`) persisted in `localStorage` via `data-theme`
- Auto-dismissing DaisyUI toasts (`on load wait 4s then transition opacity to 0 over 250ms then remove me`)
- Clipboard copy feedback for War Room links and `curl .../status.json` snippets
- Demo login quick-fill buttons
