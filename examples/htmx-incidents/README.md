# Pulse — Full-Stack Serverless Incident Command (`chano` + `chano-htmx` + HTMX 4)

> **Design stress-test example** written against the target `chano` + `chano-htmx` end-state API (see [`docs/htmx-spec.md`](../../docs/htmx-spec.md) and [`docs/htmx-plan.md`](../../docs/htmx-plan.md)).

**Pulse** is an Incident & Status Page Command Center (Linear + Incident.io + Statuspage) built to stress-test Chano's hypermedia and serverless primitives in a realistic, multi-surface web application.

## Stack

- **Backend & Routing:** `chano` (file-based routes, route groups, nested `Boundary`, `Body` form decoding, `prerender`, `revalidate` ISR, `[[tool.chano.assets]]`, `static_url()`, `after()`, SSE, Vercel Queues, Vercel Schedules)
- **Persistence:** [`sqlstruct`](https://github.com/scotttrinh/sqlstruct) (`SQLStruct(..., table=True)`, `Field`, `Session.exec()`, `select`, `col`) + **SQLite** (WAL mode + `PRAGMA foreign_keys=ON`) — the same `SQLStruct` models back SQLite tables, `msgspec` JSON/OpenAPI responses, and `HtmxRenderer` HTML fragments with zero DTO duplication
- **Hypermedia Layer:** `chano-htmx` (`Htmx` `Depends` with `hx.targets()`, `HtmxRenderer`, `negotiate`, `html_error_recover`, nested `layout`, `HTMLOutcome`, `SupportsHtml`, `Fragment`, `Partial`, `HxHeaders`, `sse_fragment`)
- **Python HTML Authoring:** [`htpy`](https://htpy.dev/) (type-safe Python elements implementing `__html__()`, auto-escaping all interpolated values)
- **Client Interactivity:** [**HTMX 4.0.2**](https://four.htmx.org/) (+ `hx-sse` 4.0.2) and [**Hyperscript**](https://hyperscript.org/) — zero custom JavaScript files
- **Component Library:** [**DaisyUI v5**](https://daisyui.com/) on **Tailwind CSS v4**, compiled via `[[tool.chano.assets]]`

## Application Map

| Path | Primitive(s) Exercised |
|---|---|
| `app/boundary.py` | Root `Boundary`: `negotiate(renderer)`, `html_error_recover(renderer)`, `layout(root_shell)` |
| `app/route.py` | `GET /` with `prerender = True` → static `.vercel/output/static/index.html` |
| `app/status/route.py` | `GET /status` with `revalidate = 60` + `bypass_token` (Vercel ISR), dual-format HTML + JSON (`Accept: application/json`) |
| `app/login/route.py`, `app/logout/route.py` | `application/x-www-form-urlencoded` `Body` decoding, `HttpOnly` signed session cookie, `HX-Redirect` vs `303 SeeOther`, HTMX 4 `hx-status:401` / `hx-status:422` inline error swaps |
| `app/(console)/boundary.py` | Route-group auth `guard` (HTMX → `HX-Redirect`, Browser → `303`, JSON → `401`) + nested `layout(console_shell, target="#console-shell")` |
| `app/(console)/incidents/route.py` | Live search/filter (`hx-swap="morph"`, `hx-push-url="true"`), pagination, dual-format `OK[IncidentListPage]`, `hx.targets("#incidents-table")`, form creation with checkboxes & multi-value `tags: list[str]`, `Fragment` + `Partial` badge/stats/toast + `HxHeaders().trigger("incident-created")` |
| `app/(console)/incidents/[incident_id]/route.py` | War Room detail (`OK[IncidentDetail]`), context-aware `PATCH` (`hx.targets("#incident-header")`) with `Partial`, `DELETE` with HTMX 4 `swapEmpty:true` |
| `app/(console)/incidents/[incident_id]/updates/route.py` | Timeline updates, SSE broadcast, `after()` background notification enqueue, multi-target `OOB` |
| `app/(console)/incidents/[incident_id]/stream/route.py` | `SSEResponse` with `sse_fragment()` and HTMX 4 `hx-sse:connect` (`max_duration = 60`) |
| `app/(console)/services/` | Service catalog & live health toggling with on-demand ISR revalidation of `/status` |
| `app/queues/notifications/queue.py` | Private Vercel Queue consumer (`topic = "incident-notifications"`) |
| `app/schedules/sla_check/schedule.py` | Private Vercel Cron schedule (`*/15 * * * *`) |

### Hyperscript (`_=""`) Patterns (Zero Custom JS)

- DaisyUI `<dialog>` modal open/close + auto-close & form reset on `incident-created from window`
- Global `⌘K` / `Ctrl+K` Command Palette (`on keydown[key=='k' and (metaKey or ctrlKey)] from window`)
- Theme switcher (`corporate`, `night`, `light`, `dark`) persisted in `localStorage` via `data-theme`
- Auto-dismissing DaisyUI toasts (`on load wait 4s then transition opacity to 0 over 250ms then remove me`)
- Clipboard copy feedback for War Room links and `curl -H "Accept: application/json"` snippets
- Demo login quick-fill buttons
