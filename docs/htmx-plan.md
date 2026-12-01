# Representations, Forms, and HTMX Implementation Plan

> **Version control:** This repo uses Jujutsu (`jj`) with the Squash Workflow (see `.agents/skills/jujutsu/SKILL.md`). Each task is one described commit (`TASK`) beneath an undescribed scratch child (`@`). Squash verified changes into `TASK` with `jj squash --into TASK --use-destination-message`.

**Goal:** Move `chano` and `chano-htmx` from the first HTMX implementation (jj change `vrysyslw`) to the design in [htmx-spec.md](htmx-spec.md): representations declared on routes and selected before the handler, a body decoder registry, cross-origin protection, core layouts, one representation per cached route, an asset manifest, and opt-in function bundling.

**Starting point:**

- `vrysyslw` (bookmark `htmx`) has the first implementation: `Boundary.negotiate`, post-handler `Accept` check, form decoding in `params.py`, `[[tool.chano.assets]]`, `static_url`, `prerender`, `revalidate`, and the `chano-htmx` package with `HtmxRenderer`, `negotiate`, `html_error_recover`, and `layout`.
- `vmtpyrxm` (bookmark `htmx-incidents-example`) is a child of `vrysyslw` that adds `examples/htmx-incidents`. The `htmx` workspace has only stale `__pycache__` for it.
- `zsyoqlql` (workspace `represent-spike`) holds three typing spikes, all run against `ty 0.0.104`:
  - `spikes/represent_stack/`: stacked decorators and the third-party protocol. `core.py` has the signatures to port; `positive.py` and `negative.py` are the fixtures.
  - `spikes/meta/`: `Rendered[M]` metadata (`core.py`, `cases.py`) and a working load-time check (`check_route` in `core.py`, exercised by `runtime.py`).
  - `spikes/represent/`: the earlier single-decorator shape, superseded. `shape_preserve_return.py` records the bounded-type-variable trap.
- `/tmp/chano-dotted.ovJPDW` is a throwaway project used to check dotted folder names. It is not in the repo and need not survive.

## Global Constraints

- No backward compatibility. Delete what the spec removes; add no deprecations, aliases, or shims.
- `chano` runtime dependencies stay `["msgspec>=0.22.0"]`. `chano-htmx` depends only on `chano`.
- `chano` core must not import or name HTMX. HTMX header names appear only in `chano-htmx`.
- Every task ends green on:
  - `uv run pytest -m "not slow"`
  - `uv run ty check`
  - `uv run ruff check .`
  - `uv run ruff format --check packages examples apps/site/build.py`
  - `lat check`
- Update `lat.md/` in the task that changes the behaviour it describes, not before.
- Write the failing tests first in each task, then the implementation.

## Task Order

| Task | Scope | Depends on |
|---|---|---|
| 1 | Baseline and example in tree | none |
| 2 | Core: `represent`, views, selection before the handler | 1 |
| 3 | Core: OpenAPI content maps and load-time view check | 2 |
| 4 | Core: body decoder registry and form contract | 1 |
| 5 | Core: cross-origin protection | 1 |
| 6 | Core: layouts | 2 |
| 7 | `chano-htmx`: reduce to the new surface | 2, 6 |
| 8 | Build: one representation per cached route | 2 |
| 9 | Build: asset manifest for `static_url` | 1 |
| 10 | Build: opt-in bundling | 8 |
| 11 | Example and guide | 2 to 10 |
| 12 | Final verification and cleanup | all |

---

### Task 1: Baseline and Example in Tree

**Files:**
- Bring in: `examples/htmx-incidents/**` (from `vmtpyrxm`)
- Delete: stale `examples/htmx-incidents/**/__pycache__` in the `htmx` workspace

- [ ] **Step 1:** In the `htmx` workspace, start the stack on top of the example: `jj new vmtpyrxm -m "chore: baseline for representations redesign"`, then `jj new` for the scratch child. Record the task change ID.
- [ ] **Step 2:** Confirm `examples/htmx-incidents/pyproject.toml` resolves. Its `sqlstruct` source is a relative path to a sibling checkout; note in the task description if it is missing on this machine.
- [ ] **Step 3:** Run the full check list from Global Constraints and record the results. Any failure here is pre-existing; fix it in this task or list it in the commit description so later tasks are not blamed for it.

---

### Task 2: Core `represent`, Views, and Selection Before the Handler

**Files:**
- Create: `packages/chano/src/chano/representations.py`
- Modify: `packages/chano/src/chano/app.py`, `params.py`, `requests.py`, `responses.py`, `__init__.py`
- Delete: `Negotiate`, `Boundary.negotiate`, `Chano(negotiate=...)`, `_run_negotiate`, `_negotiate_candidates`, `_check_accept` in `app.py`
- Tests: replace `packages/chano/tests/test_negotiate.py` with `test_representations.py`; extend `tests/typing/ok.py` and `tests/typing/bad.py`

**Interfaces produced:**
- `represent_json` (bare), `represent_html(view)`, `represent_markdown(view)`.
- `representation(media_type)`, `Representation[T](media_type, view)`, and `represent(*representations)`.
- The `View[T]`, `RepresentDecorator[T]`, and `RepresentationFactory` protocols, ported from `spikes/represent_stack/core.py`. Add `Accepted[None]` to the accepted return union; the spike omitted it.
- `Rendered[M = None](content, *, meta=None, headers=None)` with the two `__init__` overloads from `spikes/meta/core.py`.
- `SupportsHtml` protocol in core (moved from `chano-htmx`).
- `request.representation` with `media_type` and `name`.
- A way to call a function with Chano's dependency resolution, one provided leading argument, and the handler's per-request dependency cache. `Endpoint._call` already takes the cache. Views use it here; layouts use it in Task 6.

- [ ] **Step 1: Typing fixtures.** Port `spikes/represent_stack/positive.py` to `tests/typing/ok.py` and `negative.py` to `tests/typing/bad.py` with `# type-error` markers. Port the two negative `Rendered` cases from `spikes/meta/cases.py` (wrong metadata type; metadata promised but not returned).
- [ ] **Step 2: Pin the signatures.** Add a test that fails if a stacked decorator stops rejecting a mismatched view on a union-returning handler, and one that fails if `Rendered("x")` becomes assignable to `Rendered[SomeMeta]`. Both regressions are silent in `ty`.
- [ ] **Step 3: Runtime tests** in `test_representations.py`:
  - no decorators produces JSON only;
  - the stack is the complete list: `@represent_html(view)` alone does not produce JSON;
  - selection by q-value and specificity; ties go to stack order, top first;
  - missing `Accept`, empty `Accept`, and `*/*` all select the top decorator;
  - browser `Accept` selects HTML when it is in the stack;
  - two decorators for one media type raise at load;
  - a decorator built with `representation("text/csv")` in a test module works like the core ones;
  - `406` is returned before the handler runs (assert a side effect did not happen), with a JSON body;
  - the outcome's status and headers survive a view; `Rendered.headers` are merged;
  - views receive `Request` and `Depends` parameters, and a dependency shared with the handler runs once;
  - sync and async views;
  - bodyless outcomes and raw `Response` returns skip views;
  - `Vary: Accept` is present only when the route has more than one representation;
  - a `Failure` reaches `recover` with `request.representation` set.
- [ ] **Step 4: Implement** the pipeline order from spec section 1.2: method, selection, guards, decoding, handler, view. (Cross-origin is added in Task 5.)
- [ ] **Step 5:** Update `lat.md/overview.md` and add a `lat.md` section for representations. Run the check list and squash.

---

### Task 3: OpenAPI Content Maps and Load-Time View Check

**Files:**
- Modify: `packages/chano/src/chano/openapi.py`, `routing.py`
- Tests: `packages/chano/tests/test_openapi_media_type.py`, `test_routing.py`

- [ ] **Step 1: Tests.**
  - `responses[status].content` has one entry per representation; JSON has the payload schema, views have `{"type": "string"}`.
  - A stack without `represent_json` omits `application/json` for success responses.
  - Loading a route whose view's first parameter type does not accept the handler's payload type raises an error naming the route file, the view, the view's parameter type, and the payload type.
- [ ] **Step 2: Implement** both. The load-time check runs in `chano dev` and `chano build`, where routes are already loaded.
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 4: Body Decoder Registry and Form Contract

**Files:**
- Modify: `packages/chano/src/chano/params.py`, `app.py`, `openapi.py`, `__init__.py`
- Tests: `packages/chano/tests/test_params_form.py`, new `test_body_decoders.py`

**Interfaces produced:**
- `BodyDecoder` protocol: `media_type`, async `decode(request, annotation)`.
- `Chano(body_decoders=[...])`, with JSON and urlencoded registered by default.

- [ ] **Step 1: Tests.**
  - A custom decoder registered on the app decodes its media type, and appears in OpenAPI `requestBody.content`.
  - `Body(media_types=...)` restricts a parameter; a disallowed type is `415`.
  - A non-empty body with no `Content-Type` is `415`; an empty body with none is a missing body.
  - A decoder receives the request and can read the body itself (assert with a decoder that streams).
  - The form coercion contract from spec section 1.3: sequences, last-value scalars, `bool` from `"on"` and absence, empty string to `None` for optional non-string fields, no nested structs.
- [ ] **Step 2: Implement.** Move the two existing branches of `_decode_body` behind the protocol; delete the hard-coded media type switch.
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 5: Cross-Origin Protection

**Files:**
- Modify: `packages/chano/src/chano/app.py`, `security.py`, `__init__.py`
- Tests: new `packages/chano/tests/test_cross_origin.py`

**Interfaces produced:**
- `CrossOrigin(trusted_origins=())` and `CrossOrigin.allow_all()`.
- `Chano(cross_origin=...)` and `Boundary(cross_origin=...)`; the nearest boundary wins.

- [ ] **Step 1: Tests**, for each of `POST`, `PUT`, `PATCH`, `DELETE`:
  - `Sec-Fetch-Site: same-origin` and `none` pass; `cross-site` and `same-site` are `403`.
  - With no `Sec-Fetch-Site`: `Origin` matching `Host` passes; a different origin is `403`; a trusted origin passes.
  - Neither header present passes.
  - `GET` and `HEAD` are never checked.
  - A boundary with `allow_all()` passes a cross-site request; a sibling folder without it does not.
  - The check runs before selection, guards, and the handler.
- [ ] **Step 2: Implement.**
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 6: Core Layouts

**Files:**
- Create: `packages/chano/src/chano/layouts.py`
- Modify: `packages/chano/src/chano/app.py`, `__init__.py`
- Tests: new `packages/chano/tests/test_layouts.py`

**Interfaces produced:**
- `Layout(fn, *, media_type="text/html", match=..., on_slot=None, vary=())`.
- `LayoutMatch` with `FULL`, `SLOT`, `PARTIAL`.
- `Boundary(layouts=...)`.

- [ ] **Step 1: Tests**, using plain test `match` functions keyed on a made-up header so nothing HTMX-specific enters core:
  - all `FULL`: every layout applies, innermost first;
  - a `SLOT` on the middle of three layouts: only the innermost applies;
  - a `SLOT` on the innermost: none apply;
  - all `PARTIAL`: none apply;
  - layouts for another media type are ignored;
  - layout functions receive `Request` and `Depends` parameters;
  - `Vary` gains the headers in `Layout.vary` when a non-default `match` is present;
  - JSON, bodyless, and raw `Response` results are never wrapped.
- [ ] **Step 1b: Metadata tests.**
  - A layout parameter annotated with the metadata type receives `Rendered.meta`.
  - An optional parameter (`PageMeta | None = None`) receives `None` when the view returns bare markup.
  - Load-time check, ported from `check_route` in `spikes/meta/core.py`: a view annotated `-> Rendered[PageMeta]` passes under a layout that requires `PageMeta`; a view returning `str`, `Rendered` without metadata, a union of the two, or with no return annotation fails, and the error names the route, the view, and the layout function.
  - The check covers `on_slot` functions as well as `fn`.
- [ ] **Step 1c: `on_slot` tests.**
  - It runs only for the innermost layout that returned `SLOT`, and its output is appended after the content.
  - It does not run when all layouts are `FULL` or when none returned `SLOT`.
  - It receives metadata and dependencies like `fn`.
- [ ] **Step 2: Implement** as the last pipeline step after the view. Do not use `Boundary.wrap`, request-scope flags, or re-decoding of response bytes.
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 7: Reduce `chano-htmx` to the New Surface

**Files:**
- Delete: `packages/chano-htmx/src/chano_htmx/renderer.py`, `negotiate.py`; `tests/test_renderer.py`, `tests/test_negotiate.py`
- Modify: `packages/chano-htmx/src/chano_htmx/__init__.py`, `layout.py`, `responses.py`, `request.py`
- Create: `packages/chano-htmx/src/chano_htmx/errors.py`; `tests/test_errors.py`
- Tests: `tests/test_layout.py`, `tests/test_responses.py`, `tests/test_request.py`

- [ ] **Step 1: Delete** `HtmxRenderer`, `RendererProtocol`, `negotiate`, `HTMLOutcome`, `Ok`, `Created`, `Accepted`, the `renderer=` parameter of the SSE helpers, and the `Wrap`-based `layout` with `_LAYOUT_STOP_KEY`. Import `SupportsHtml` from core.
- [ ] **Step 2: Tests for `layout(fn, *, slot=None, on_slot=None)`:** it passes `on_slot` through, and returns a core `Layout` whose `match` gives
  - `FULL` for a non-HTMX request, `HX-Request-Type: full`, boosted, and history-restore;
  - `SLOT` for a partial request whose `HX-Target` matches `slot` (`#id` against `tag#id`);
  - `PARTIAL` for any other partial request;
  - and whose `vary` lists the HTMX headers it reads.
- [ ] **Step 3: Tests for `html_error_recover(view, *, validation_status=422)`:** renders with the view when `request.representation` is `text/html`; re-raises otherwise; keeps the failure's headers.
- [ ] **Step 4: Implement,** then confirm `grep -ri "hx-trigger-name\|htmx 2" packages/chano-htmx` finds nothing.
- [ ] **Step 5:** Rewrite `lat.md/htmx.md` for the new surface, run the check list, squash.

---

### Task 8: One Representation per Cached Route

**Files:**
- Modify: `packages/chano/src/chano/build.py`
- Tests: `packages/chano/tests/test_assets_and_isr.py`, `test_build.py`

- [ ] **Step 1: Tests.**
  - A route with `prerender = True` or `revalidate` and two representations fails the build; the message names the route file and the representations.
  - A cached route with `@represent_html(view)` alone builds, and the prerendered file is HTML. The build requests that representation explicitly.
  - A cached JSON-only route builds as today.
  - Sibling routes `app/status/route.py` and `app/status_json/route.py` (with `Boundary(segment="status.json")`) both build and are both reachable.
  - `prerender = True` on `app/status_json/route.py` (with `Boundary(segment="status.json")`) writes `static/status.json`, not `status.json.json`.
  - A prerendered JSON route at `/report` next to a route at `app/report_json/` (`Boundary(segment="report.json")`) fails the build, and the message names both sources of `/report.json`.
  - `app/items/item_id_/json/route.py` builds as the dynamic sibling. (A suffix on a dynamic segment stays unsupported; no test asserts it works.)
  - A layout with a non-default `match` on a cached route renders the full document.
- [ ] **Step 2: Implement.** Remove the `negotiate` warning in `build()` and every `allowHeader` mention in `build.py` and `app.py`.
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 9: Asset Manifest for `static_url`

**Files:**
- Modify: `packages/chano/src/chano/build.py`, `responses.py`
- Tests: `packages/chano/tests/test_assets_and_isr.py`

- [ ] **Step 1: Tests.**
  - After `chano build`, every function bundle contains the manifest, and it reflects files produced by `[[tool.chano.assets]]` build hooks.
  - With a manifest present and no `public/` directory, `static_url` returns the hashed URL.
  - With a manifest present, an unknown path raises.
  - With no manifest, `static_url` hashes from disk and does not re-read an unchanged file.
  - A prerendered page and a function-rendered page produce the same URL for the same asset.
- [ ] **Step 2: Implement.**
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 10: Opt-In Bundling

**Files:**
- Modify: `packages/chano/src/chano/app.py` (`Bundle`, `Boundary.bundle`), `build.py`, `routing.py`, `_trace.py`, `__init__.py`
- Tests: `packages/chano/tests/test_build.py`, `test_routing.py`, `test_tree_shaking.py`

**Interfaces produced:**
- `Bundle(max_duration=None, memory=None, regions=None)`; `Boundary(bundle=True | Bundle(...))`.
- Module-level `isolate = True` in `route.py`.
- A bundle app factory generalising `create_route_app` to several routes.

- [ ] **Step 1: Tests.**
  - Routes under a bundling boundary produce one function; routes outside it are unchanged.
  - A nested bundling boundary produces a second function for its sub-tree.
  - A bundled route with module-level `max_duration`, `memory`, or `regions` fails the build, and the message names both fixes.
  - `isolate = True` produces a separate function that keeps its module-level config.
  - A route with `revalidate` inside a bundle is its own function.
  - A bundle rooted at a route group such as `(console)` gets a function name that cannot collide with a route's.
  - Every member route, static and dynamic, has a rewrite to the bundle function, ordered by the existing rank rules.
  - The bundle's vendored distributions are the union of its routes'.
  - Queue, schedule, and workflow functions are unaffected.
  - `chano build` prints the route-to-function map.
  - The deployed bundle app serves each member route and returns `404` for a path outside it.
- [ ] **Step 2: Implement.**
- [ ] **Step 3:** Update `lat.md`, run the check list, squash.

---

### Task 11: Example and Guide

**Files:**
- Modify: `examples/htmx-incidents/**`, `docs/guide.md`

- [ ] **Step 1: Port the example.**
  - Delete `ui/renderer.py`. Each route imports its own views.
  - Handlers return data outcomes under stacked `@represent_html(...)` and `@represent_json`. Move the `Fragment` / `Partial` / `HxHeaders` composition out of `POST` handlers into HTML views that return `Rendered`.
  - Confirm `grep -rn "hx.request\|_targets_id" examples/htmx-incidents/app` finds nothing.
  - Replace the root and console `layout(...)` wraps with `Boundary(layouts=...)`; the console layout uses `slot="#console-main"`.
  - Define a `PageMeta` (title, active navigation item). Views return `Rendered[PageMeta]`; `console_shell` requires it; an `on_slot` function emits the `<title>` and the navigation update. `console_shell` stops re-reading the path to work out the active link.
  - Make `/status` a cached route with `@represent_html` alone, and add `app/status_json/route.py` (with `Boundary(segment="status.json")`) as the JSON sibling.
  - Bundle the `_console` group and set `isolate = True` on the SSE stream route.
  - Add `@represent_markdown` to one read route.
- [ ] **Step 2: Guide.** Document representations, forms and the coercion contract, cross-origin protection, layouts, the cached-route rule with the sibling-route recipe, `static_url`, bundling with its tradeoffs, and the SSE limit.
- [ ] **Step 3:** Run the example with `chano dev` and check, with `curl`: browser `Accept` returns a full document; `HX-Request: true` with `HX-Target: main#console-main` returns content without either layout, followed by a `<title>`; `Accept: application/json` returns JSON; `Accept: text/markdown` returns Markdown on the route that has it; `Accept: application/xml` returns `406`; a cross-site form `POST` returns `403`.
- [ ] **Step 4:** Run `chano build` for the example and check the route-to-function map and the manifest. Run the check list and squash.

---

### Task 12: Final Verification and Cleanup

- [ ] **Step 1:** Run the full check list, including `uv run pytest` with slow tests.
- [ ] **Step 2:** Search for leftovers: `negotiate`, `HtmxRenderer`, `HTMLOutcome`, `allowHeader`, `_LAYOUT_STOP_KEY`, and "deprecated" across `packages`, `examples`, `docs`, and `lat.md`.
- [ ] **Step 2b:** Confirm core is HTMX-agnostic: `grep -ri "hx-\|htmx" packages/chano/src --include="*.py"` finds nothing.
- [ ] **Step 3:** Update the `Status` line of `docs/htmx-spec.md` to say the design is implemented.
- [ ] **Step 4:** Remove the spike workspace once Tasks 2 and 6 have ported its fixtures: `jj workspace forget represent-spike`, delete `.workspaces/represent-spike`, and `jj abandon zsyoqlql`. Delete `/tmp/chano-dotted.ovJPDW` if it still exists.

## Not Verified Before Implementation

- **Vercel's handling of a function named `status.json.func`.** Dotted static folders route, serve, and build locally, but nothing was deployed. Check it on the first preview deployment of the example in Task 11; if the platform mishandles it, the recipe changes to a child folder (`app/status/json/`), as dynamic routes already use.
- **Cold-start benefit of bundling** has not been measured. Task 10 delivers the mechanism; the guide should not quote numbers.
- **htmx applying a `<title>` from a slot-replacement response** is documented behaviour, not something tested here. Task 11 Step 3 only checks that the element is in the response; confirm the browser behaviour by hand in the example.
