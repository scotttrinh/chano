# Valid Python Module Directories Implementation Plan

> **Version control:** This repo uses Jujutsu (`jj`) with the Squash Workflow (see `.agents/skills/jujutsu/SKILL.md`). Each phase is one described commit (`TASK`) beneath an undescribed scratch child (`@`). Squash verified changes into `TASK` with `jj squash --into TASK --use-destination-message`.

**Goal:** Implement [valid-python-modules-spec.md](valid-python-modules-spec.md): identifier-only directories under `app/`, name markers plus `Boundary(segment=...)`, colocated relative imports, and deployed functions that never run discovery.

**Starting point:**

- `vourrtov`: opt-in boundary function bundling. The `htmx` bookmark is one commit above it, on the commit holding the spec and this plan.
- `examples/hello` and `examples/fullstack` are in the `htmx` stack and use `[item_id]` folders.
- `examples/htmx-incidents` is **not** in the `htmx` stack. It lives on the `htmx-incidents-example` bookmark (`vmtpyrxm`, `omwrklmp`; pushed to origin; workspace `.workspaces/htmx-incidents-example`), which forks from `vourrtov`. It uses `(console)`, `[incident_id]`, `[service_id]`, and `app/status.json/`. The `htmx` workspace has only stale `__pycache__` directories at that path.
- `/tmp/chano-probe.MrVG26` holds the throwaway probes behind the spec's "Empirically verified" section. It need not survive.

## Global Constraints

- No backward compatibility. Phase 3 deletes `(group)`, `[param]`, `[...path]`, and non-identifier folders with no shims.
- Each phase is shippable on its own: the tree is green and every example runs at the end of it.
- Every phase ends green on:
  - `uv run pytest -m "not slow"`
  - `uv run ty check`
  - `uv run ruff check .`
  - `uv run ruff format --check packages examples apps/site/build.py`
  - `lat check`
- Phases 2 and 3 also run `uv run pytest` (slow tests included), since they change build output.
- Write the failing tests first, then the implementation. Update `lat.md/` in the phase that changes the behaviour it describes.
- Resolve the spec's "Decisions to confirm" before the phase that depends on each: decision 3 before Phase 1; decisions 1, 4, 5 before Phase 3; decision 2 before Phase 5.

## Phase Order

| Phase | Outcome | Depends on |
|---|---|---|
| 1 | `from .views import ...` works in dev, tests, and built functions | none |
| 2 | Deployed functions load build-resolved routes; no discovery at cold start | none |
| 3 | New directory conventions in the framework; `hello`, `fullstack`, and docs migrated | 1, 2 |
| 4 | `htmx-incidents` rebased onto the stack, migrated, and using colocated views | 3 |
| 5 | `chano routes` (optional, spec decision 2) | 3 |

Phases 1 and 2 keep the bracket conventions and change no user-facing layout. They can land in either order.

Phases 1 to 3 and 5 are commits above `htmx`, made in the `htmx` workspace. Phase 4 is a commit on the `htmx-incidents-example` branch, made in its own workspace. Between Phase 3 and Phase 4 that branch does not run against the new `htmx` tip; nothing in the `htmx` stack depends on it.

---

### Phase 1: Colocated Imports

Spec section 3. A route in an identifier-named directory can import a sibling or parent module relatively, and tests see the same module object.

**Files:**
- Modify: `packages/chano/src/chano/_primitives.py` (`load_module(path, *, app_dir)`)
- Modify: `routing.py`, `queues.py`, `schedules.py`, `build.py` (the six `load_module` call sites pass `app_dir`)
- Modify: `docs/guide.md` (colocation, tooling settings)
- Tests: `test_routing.py`, `test_tree_shaking.py`, `test_build.py`

- [ ] **Step 1:** Failing tests: `from .views` in `route.py` and `boundary.py`; `from ..views` from a child route and a colocated helper; shared identity between two routes; `import app.<…>.views` is the app's module when imported before and after the app loads; a user `__init__.py` runs; a second `tmp_path` app evicts the first; a failed import retries; `chano build` vendors a package imported only by a colocated `views.py`.
- [ ] **Step 2:** Implement `load_module` per spec section 3. Paths with no `app_dir` keep the flat hashed loading.
- [ ] **Step 3:** Under the bracket conventions a directory like `[item_id]` cannot be a package. Load files under such a path with the flat hashed fallback so existing apps keep working; Phase 3 removes the fallback.
- [ ] **Step 4:** Run the existing suite and fix any test that relied on per-file isolation between `tmp_path` apps.
- [ ] **Step 5:** Document the mypy, pytest, and ruff settings in `docs/guide.md`. Update `lat.md/routing.md` and `lat.md/tests.md`.

**Risk:** eviction on app switch touches every test that builds more than one app in a process. If Step 4 shows the cost is high, stop and revisit spec decision 3 before continuing.

---

### Phase 2: Build-Resolved Entrypoints

Spec section 2. Behaviour-preserving: the same routes are served, but a deployed function reads its routes from its entrypoint.

**Files:**
- Modify: `packages/chano/src/chano/routing.py` (`create_resolved_app`; `create_route_app` and `create_bundle_app` become discovery wrappers over it)
- Modify: `build.py` (`ENTRYPOINT_SOURCE`, `BUNDLE_ENTRYPOINT_SOURCE`, `QUEUE_ENTRYPOINT_SOURCE`, `SCHEDULE_ENTRYPOINT_SOURCE`, `_plan_function`, `_plan_bundle_function`, `_plan_queue_function`, `_plan_schedule_function`)
- Modify: `queues.py`, `schedules.py` (`create_queue_app`, `create_schedule_app` accept a resolved consumer)
- Tests: `test_build.py`, `test_routing.py`, `test_vercel_primitives.py`, `test_tree_shaking.py`

- [ ] **Step 1:** Failing tests: for one project, the resolved app and the discovered app register the same routes in the same order, for a single-route function and a bundle; a resolved app never imports a sibling `boundary.py` that raises on import; queue and schedule entrypoints load their consumer with discovery patched to fail.
- [ ] **Step 2:** Implement `create_resolved_app` and the route entry shape (app-relative POSIX paths; `pattern` and `rank` recomputed from `url_path`).
- [ ] **Step 3:** Switch the four entrypoint templates and the `_plan_*` functions. Keep the asset-manifest handling from `create_bundle_app`.
- [ ] **Step 4:** Run the slow build tests and diff one built example's `config.json` against a build from the parent commit; only the `index.py` entrypoints should differ.
- [ ] **Step 5:** Update `lat.md/build.md`, `lat.md/routing.md`, `lat.md/vercel-primitives.md`, `lat.md/tests.md`.

---

### Phase 3: Directory Conventions

Spec section 1. One slice, because with no compatibility layer the framework, its fixtures, the examples, and the docs must change together.

**Files:**
- Modify: `packages/chano/src/chano/app.py` (`Boundary.segment`, grammar validation)
- Modify: `_primitives.py` (name classification, `discover_app_files`, remove the Phase 1 flat fallback for app paths)
- Modify: `routing.py` (`_route`, `discover_routes`, checks from spec 1.3)
- Migrate: `packages/chano/tests/**`, `packages/chano-htmx/tests/**` fixtures
- Migrate: `examples/hello/**`, `examples/fullstack/**`
- Modify: `docs/guide.md`, `docs/htmx-spec.md`, `docs/htmx-plan.md`, `apps/site/content/**`, `packages/chano/README.md`, `lat.md/**`

- [ ] **Step 1:** Failing tests for classification: each row of the spec 1.1 table and each rejected shape, including legacy names with the migration message.
- [ ] **Step 2:** Failing tests for `Boundary(segment=...)`: grammar, each row of the 1.2 agreement table, inheritance by child routes with no parent `route.py`, root and group rejection.
- [ ] **Step 3:** Failing tests for the 1.3 checks: duplicate URL, parameter-name-only duplicate, module/directory collision, queues and schedules under either dynamic style, the literal-named-like-a-parameter warning.
- [ ] **Step 4:** Implement classification, `segment`, and the checks. Discovery imports `boundary.py`.
- [ ] **Step 5:** Migrate the test fixtures. Prefer name markers; use `segment` only where a test is about it or the URL needs a dot or hyphen.
- [ ] **Step 6:** Migrate `examples/hello` and `examples/fullstack` (`[item_id]` becomes `item_id_`).
- [ ] **Step 7:** Update the docs and site content listed above. Completed plans and the `serverless-*` docs are historical and stay as written.
- [ ] **Step 8:** Full check list plus `uv run pytest`, and `chano build` on both examples.

**Stop condition:** if Step 5 is still producing unrelated failures after the fixtures are migrated, split the test migration into its own commit beneath this one rather than widening the phase.

---

### Phase 4: `htmx-incidents` Example

The example is the only app in the repo with a route group, nested dynamic segments, a dotted URL, a bundle, queues, and schedules together, so it is the end-to-end proof of Phases 1 to 3.

**Workspace:** `.workspaces/htmx-incidents-example`.

**Files:**
- Rebase: `vmtpyrxm` and `omwrklmp` onto the Phase 3 tip
- Migrate: `examples/htmx-incidents/app/**`
- Modify: `examples/htmx-incidents/ui/components.py`, `ui/markdown.py`, `README.md`

- [ ] **Step 1:** `jj rebase -s vmtpyrxm -o htmx` once `htmx` is at the Phase 3 commit. The branch only adds files under `examples/htmx-incidents/`, so no conflicts are expected; check `jj log -r 'conflicts()'`. Both commits are on origin, so this rewrites published history on a personal branch; confirm before pushing.
- [ ] **Step 2:** Start the phase commit above `omwrklmp` (`jj new htmx-incidents-example -m "examples: migrate htmx-incidents to valid module directories"`, then `jj new`). Confirm discovery now fails with the legacy-name error, which is the migration message a user would see.
- [ ] **Step 3:** Rename to the tree in spec section 4: `(console)` to `_console`, `[incident_id]` to `incident_id_`, `[service_id]` to `service_id_`, and `status.json/` to `status_json/` with `Boundary(segment="status.json")`. The name markers cover everything except the dotted segment.
- [ ] **Step 4:** Move route-specific views out of `ui/components.py` (1054 lines) and `ui/markdown.py` into colocated `views.py` files, imported with `from .views` and `from ..views`. Components used across unrelated routes (toast, badges, shells) stay in `ui/`.
- [ ] **Step 5:** Check that the migration is layout-only. Before Step 1, run `chano build` on the example at `omwrklmp` and keep its `config.json`. After Step 4, build again: the routes and function names (`incidents/[incident_id]`, `status.json`, the console bundle) must be the same.
- [ ] **Step 6:** Run the full check list in this workspace (`ty check` now resolves the colocated imports), then `chano dev` and the `curl` checks from `htmx-plan.md` Task 11 Step 3.
- [ ] **Step 7:** Squash, then `jj bookmark set htmx-incidents-example -r TASK`.

---

### Phase 5: `chano routes` (optional)

Pending spec decision 2. Skip the phase if the answer is no.

**Files:**
- Modify: `packages/chano/src/chano/cli.py`
- Modify: `docs/guide.md`, `apps/site/content/reference/routing.md`
- Tests: `test_cli.py`

- [ ] **Step 1:** Failing test: `chano routes` prints one line per route with URL, function, and project-relative file, in match order, for an app mixing both segment styles and a group.
- [ ] **Step 2:** Implement on top of `discover_routes`.
- [ ] **Step 3:** Document it as the way to check what a tree resolves to.

## Not Verified Before Implementation

- The entrypoint manifest (Phase 2) is designed from reading `build.py`, `routing.py`, and `queues.py`; nothing was prototyped.
- Real-name loading (Phase 1) was probed in a scratch project only, not against the test suite. How many existing tests depend on per-file module isolation is unknown.
- Whether the example's rebase in Phase 4 is conflict-free; it is inferred from the branch diff touching only `examples/htmx-incidents/`.
- Whether `vercel-runtime` or the workflow entrypoints import anything under the name `app` that the root-package registration could shadow.
