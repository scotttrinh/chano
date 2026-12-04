# Chano: deeper refactoring report

This report is for colleagues and the owner deciding what to refactor after first feedback. It covers structural refactors only. Each item lists the problem with evidence, why it matters, a proposed shape (a sketch, not an implementation), migration steps, risks and the tests that protect it, size, and dependencies. Citations are `file:line` at `main` (`001d729a`), relative to `packages/chano/src/chano/` unless a path says otherwise.

> Already addressed separately (not covered here): CLI error handling and `--version`, malformed JSON from `request.json()` returning the same 422 as body parsing, the OpenAPI version, binary prerender, `dist/`/`tests/` packaging, load-time checks for recover annotations, the guard `bool` annotation check, trimming `create_*_app` and typing helpers from `chano.__all__`, docstrings, splitting `test_vercel_primitives.py`, and replacing `stub_build_install`.

Verification legend: unmarked claims were checked against the source. "(unverified)" marks reviewer-reported facts not reproduced for this report.

## What is already good

Keep these properties through any refactor:

- **Build structure.** `plan_build` and `emit_build` are separate, with a frozen `BuildPlan` (`build.py:202`). Emit is staged and atomic, with rollback (`build.py:1372`). The store is hard-linked, tree-shaking is per function, and `--explain` exists. `_VENDOR_SETUP_SOURCE` is shared, JSON output is deterministic, and validation errors are precise. `_store`, `_report` and `_durations` are small and focused.
- **Tests.** Dev/deploy parity tests exist (`tests/test_public_contract.py`, and `apps/site/tests/conftest.py` parametrizes dev and built). `helpers.invoke` runs the built function under `python -ES`. There are 17 Hypothesis tests. A `ty` typing contract lives in `tests/typing/ok.py` and `bad.py`.

## Request path

### R1. One error pipeline

**Problem.** `recover` handles only part of the errors a request can hit:

| Error | Recover runs? | Where |
|---|---|---|
| 405, validation, handler/view errors | yes | `app.py:704`, `app.py:784-787` |
| Cross-origin 403 | no, returned directly | `app.py:708-711` |
| 406 Not Acceptable | no, `return rejection` | `app.py:730`, `app.py:742` |
| Unmatched 404 | no, `raise NotFound` then `error_response` | `app.py:560`, `app.py:541-542` |
| Errors raised in the same boundary's `wrap` | no | `app.py:587-589` wraps outside `_endpoint_call`; falls to `app.py:542` |

`error_response` (`app.py:229-235`) sends a `Failure` as-is and turns anything else into a plain-text 500. So a `Failure` raised in `wrap` bypasses recover and layouts and comes back as raw JSON, and a `RuntimeError` in `wrap` becomes the plain 500 (reviewer-verified behavior; the code path matches). `EndpointASGIApp` repeats the same fallback (`app.py:884-885`).

**Why it matters.** App authors can't predict which errors their HTML error pages will render. A `recover` for `NotAcceptable` or `NotFound` is silently ignored, and so is a `wrap` that raises an auth failure.

**Proposed shape.** One function decides how every error becomes a response, for each matched route plus a root fallback:

```python
# _errors.py
@dataclass(frozen=True)
class ErrorContext:
    request: Request
    recover: tuple[Recover, ...]   # nearest boundary first
    layouts: tuple[BoundLayout, ...]
    force_full: bool

async def to_response(exc: Exception, ctx: ErrorContext) -> Response: ...
```

`_dispatch` wraps the whole `wrap` chain plus the endpoint in this function. `_handle` routes unmatched 404s through the root boundary's recover. Early returns (403, 406) become raised `Failure`s.

**Migration.**
1. Add observable tests: recover for 406, 403, 404, and for a `Failure` and a `RuntimeError` raised in `wrap`. Test each in dev and built mode via `helpers.invoke`. Mark them xfail.
2. Turn 403 and 406 into raised `Failure`s, then remove those xfails.
3. Move the recover boundary outside the `wrap` chain, then remove the `wrap` xfails.
4. Route the 404 through root recover.
5. Point `EndpointASGIApp` at the same function.

**Risks and tests.** This changes behavior: a `wrap` that catches errors from inside would now see fewer of them. That needs an owner decision and a changelog note. It also has to keep the layout-error fallback (`app.py:689-691`). Protected by `test_boundaries.py`, `test_cross_origin.py`, `test_layouts.py`, `test_public_contract.py`. **Size:** M. **Depends on:** none. Best done before R2.

### R2. Split `_endpoint_call` into named stages, with one Vary rule

**Problem.** `_endpoint_call` (`app.py:667-792`) holds a ~100-line inner `call` (`app.py:693-790`). It does the method check and automatic OPTIONS, the cross-origin check, negotiation, guards/decoding/handler, the view, layouts and recover. Its numbered comments (`# 1.` through `# 8.`) are the stage list. `Vary: Accept` is added in three places under two different rules:

- `app.py:592-601`: representations exist, and not `skip_accept` with a single representation.
- `app.py:709-710` and `app.py:788-789`: `len(representations) > 1`.

`_render_view_and_layouts` builds the `Response` by hand (`app.py:652-663`), duplicating `render_view_result` (`representations.py:523-545`). The hand-built copy skips setting `_rendered_body`/`_rendered_meta`, which `layouts.py:465-468` depends on. `layouts._render_markup` (`layouts.py:139-153`) duplicates the `__html__` handling in `extract_view_result` (`representations.py:502-518`).

**Why it matters.** Readers can't see the request lifecycle at a glance. The Vary inconsistency is a latent cache bug: CDN caching depends on Vary being correct.

**Proposed shape.**

```python
# _pipeline.py
async def serve(route: CompiledRoute, request: Request) -> Response:
    endpoint = route.method_endpoint(request)   # raises MethodNotAllowed / answers OPTIONS
    route.cross_origin.enforce(request)          # raises a 403 Failure
    selected = negotiate(endpoint, request)      # raises NotAcceptable unless may_return_raw
    result = await endpoint.call(request, ...)
    return await render(result, selected, route.layouts, request)

def varies_by_accept(endpoint: Endpoint | None, endpoints: Mapping[str, Endpoint]) -> bool: ...
def to_markup(value: object, *, who: str) -> str: ...   # one __html__ coercion
```

**Migration.**
1. Add a Hypothesis test over representation counts, `skip_accept`, methods and error outcomes, asserting the `Vary` header in dev and built mode.
2. Extract `varies_by_accept` and use it at all three sites.
3. Extract `to_markup`.
4. Make `_render_view_and_layouts` call `render_view_result`.
5. Extract `negotiate` and `render`.
6. Introduce `CompiledRoute` (path, endpoints, boundaries, layouts, cross-origin), replacing the values `_dispatch` recomputes for every request (`app.py:575-589`).

**Risks and tests.** Header changes are observable. Protected by `test_representations.py`, `test_layouts.py`, `test_assets_and_isr.py` (prerender negotiation) and `test_streaming.py`. **Size:** M. **Depends on:** R1, ideally.

### R3. Make `Endpoint` a deep module and route layouts through it

**Problem.** `Endpoint` (`params.py:326-386`) compiles handlers, dependencies, guards (`check_groups`, `params.py:383-386`) and views (`leading_params`). Route-only flags start with defaults (`params.py:345-348`) and are mutated after construction by `Chano.add_route` (`app.py:475-487`: `cached`, `skip_accept`, `may_return_raw`, `representations`). Layouts bypass it with a second resolver, `_CompiledLayoutFn` (`layouts.py:221-334`). Its `_remaining_parameters` (`layouts.py:185-208`) copies `params.py:350-368` line for line. `layouts.py:15-43` imports 11 private names: 5 from `params`, 4 from `representations` and 2 from `responses`.

**Why it matters.** Two parameter-binding implementations drift apart; layouts already accept a different parameter set. Mutable route flags on a shared type make illegal states representable, for example a guard `Endpoint` with `cached=True`.

**Proposed shape.** A single callable compiler, plus a route type that wraps it:

```python
class CallPlan:                      # params.py: immutable, built from a callable
    @classmethod
    def compile(cls, func, *, path_params, leading: int = 0,
                checks: Sequence[Sequence[Callable]] = (),
                extra_kinds: Mapping[type, Resolver] = {}) -> CallPlan: ...
    async def call(self, *leading, request, cache, body_decoders) -> Any: ...

@dataclass(frozen=True)
class RouteEndpoint:                 # app-level
    plan: CallPlan
    representations: tuple[BoundRepresentation, ...]
    cached: bool
    skip_accept: bool
    may_return_raw: bool
```

The layout-only `meta` parameter kind becomes an `extra_kinds` resolver rather than a second compiler.

**Migration.**
1. Move `_remaining_parameters` into `params.py` and use it from both modules (no behavior change).
2. Add `RouteEndpoint` and stop mutating `Endpoint` attributes. Callers in `openapi.py` and `_dispatch` read the new type.
3. Express `_CompiledLayoutFn` as a `CallPlan` with a `meta` resolver, keeping its error messages (`layouts.py:320-334`).
4. Delete the private imports from `layouts.py`.

**Risks and tests.** Error-message parity for layout signature errors. Dependency cache sharing between layout and handler `Depends`. Protected by `test_layouts.py`, `test_inherited_deps.py`, `test_header_and_signature_binding.py` and `typing/`. **Size:** L. **Depends on:** R4, and R2 (`RouteEndpoint` lands with `CompiledRoute`).

### R4. A `_typing` module for type reflection

**Problem.** `_unwrap_type` and `_substitute_typevars` live in `responses.py:254-318` and are imported by six modules. Union flattening is written three times: `params.py:684-692`, `representations.py:296-309` (recursion-guarded) and `openapi.py:202-226` (alias-expanding). Recover-annotation matching is written twice: at runtime (`app.py:248-271`) and for the schema (`openapi.py:432-486`, which re-reads the signature instead of calling `_recover_annotation`).

**Why it matters.** When the runtime and the schema disagree about which recover matches, users get documentation that lies. Each copy handles aliases and recursion differently.

**Proposed shape.** One module of helpers that the runtime and the schema both call:

```python
# _typing.py
def unwrap(tp) -> Any                        # Annotated / aliases / NewType
def union_members(tp) -> tuple[Any, ...]     # flatten, alias-expanding, cycle-safe
def substitute_typevars(tp, mapping) -> Any
def recover_param(fn) -> Any
def recover_matches(error_or_type, annotation) -> bool   # shared by app and openapi
```

**Migration.**
1. Move the helpers, keeping the old names as re-exports.
2. Add a Hypothesis property: runtime and schema recover-matching agree on generated `Outcome`/union annotations.
3. Swap in the shared implementations at each site.
4. Drop the re-exports.

**Risks and tests.** The three flatteners differ subtly: only one guards recursion, and only one expands generic aliases. Unifying them may change OpenAPI output. Protected by `test_openapi.py`, `test_outcomes.py` and `test_pydantic.py`. **Size:** S–M. **Depends on:** none.

### R5. Reduce overlapping concepts (public API; needs owner decisions)

**Problem.**

- **Representations.** There are three declaration styles: `representation(mt)(view)` (`representations.py:221`), `Representation` with `represent()` (`representations.py:241-256`), and `represent_json`/`represent_html`/`represent_markdown` (`representations.py:280`). There are four classes: `Representation`, `DeclaredRepresentation`, `BoundRepresentation` and `SelectedRepresentation` (`representations.py:135-160`).
- **Guards.** `Boundary.guards` (`app.py:90`) becomes `dependencies` in `Endpoint.__init__`, then `check_groups`/`checks` (`params.py:339`, `params.py:383-386`).
- **`Boundary`** (`app.py:85-96`) mixes request hooks (guards, recover, wrap, layouts, cross-origin), deploy configuration (`bundle`) and routing (`segment`).
- **`recover_view`** lives in `layouts.py:53`.
- **`LayoutMatch.PARTIAL`** (`layouts.py:95`) is **not** unused, contrary to the review: `chano_htmx` returns it (`packages/chano-htmx/src/chano_htmx/layout.py:40`). But `apply_layouts` never names it; it falls into the `else` (`layouts.py:417-418`). Name the branch explicitly rather than removing the member.

**Why it matters.** New users must learn several ways to do one thing. Internal names that differ from the public ones make the code harder to trace.

**Proposed shape.** Keep one declaration style, `representation(mt)(view)`, plus the convenience shorthands. Deprecate `Representation`/`represent()`. Internally collapse `Declared` and `Bound` into one frozen type with an optional compiled view. Rename the internal fields to `guards`/`guard_groups`. Split `Boundary` internally into request and deploy views; keep the public dataclass unless the owner wants a breaking change. Move `recover_view` next to the error pipeline (R1).

**Migration.** Do the internal renames first, with no API change. Then deprecate the extra styles with warnings for one release. **Risks and tests.** Protected by the `typing/` contract and `test_representations.py`. **Size:** M. **Depends on:** R3 (for the representation types) and R1 (for `recover_view`'s home).

### R6. Fix inverted layers and leaky seams

**Problem.**

- **Import cycles.** `app` imports `openapi` (`app.py:37`), which late-imports `app._iter_path_params` (`openapi.py:763`). `_primitives.py:401` late-imports `app.Boundary`.
- **Private writes.** `routing.py` assigns `Chano` private attributes (`routing.py:493`, `:537`, `:691`).
- **Untyped fields.** `Chano.queues` and `schedules` are `tuple[Any, ...]` (`app.py:397-400`).
- **Misplaced type.** `EndpointASGIApp` (`app.py:842-888`) exists only for queues and schedules.
- **Protocol leak.** `params.py:567` checks `isinstance(decoder, FormBodyDecoder)` to call `decode_fields`, which is not part of the `BodyDecoder` protocol (`params.py:668-675`). A user-supplied form decoder therefore silently loses embedded-field handling.

**Proposed shape.**

- Move path-pattern helpers to `_paths.py`.
- Add a typed attachment method, for example `Chano.attach_triggers(queues=..., schedules=..., dispatcher=...)`, with `LoadedQueue`/`LoadedSchedule`.
- Move `EndpointASGIApp` beside the trigger code (R9).
- Add an optional `FieldsBodyDecoder` protocol (`decode_fields(request, fields)`) checked structurally.

**Migration.** Each bullet is one independently verifiable commit. **Risks and tests.** Mostly no behavior change; the decoder change adds behavior for custom decoders. Protected by `test_body_decoders.py`, `test_params_form.py`, `test_routing.py` and `uv run ty check`. **Size:** S–M. **Depends on:** none (R9 completes the trigger part).

## Build and platform

### R7. Split `plan_build` into phases and `build.py` into a package

**Problem.** `plan_build` (`build.py:961-1241`, ~280 lines) does all of the following, in about 15 mutable locals:

- loads config and detects the workspace;
- runs asset shell hooks, via `_run_asset_builds` at `build.py:997` → `subprocess.run(..., shell=True)` at `build.py:1302`;
- imports routes and validates prerender/revalidate;
- groups bundles;
- plans queues, schedules and workflows;
- assembles the app and executes prerenders;
- reserves names;
- generates the snapshot function;
- checks duplicates and collisions.

`build.py` (1,473 lines) also holds five entrypoint templates (`build.py:118-189`), an in-process ASGI client (`_invoke_asgi_get`, `build.py:634`), prerender rules, static planning, hard-link vendoring and the atomic emit. Its module docstring (`build.py:1-24`) describes only routes. It imports 13 underscore names from 8 modules (`build.py:42-89`), so the "private" prefix marks no real boundary. `"app"` and `"public"` are hard-coded (`build.py:992`, `:998`, `:1131`, `:1206`, `:1308`), while `routes`, `queue` and `schedule` accept `--app` (`cli.py:105`, `:120`, `:137`, `:147`, `:153`) and `build` does not (`cli.py:81-99`).

**Why it matters.** It is the hardest code to change safely, and every platform feature lands there.

**Proposed shape.** Make each phase a pure step over typed intermediates:

```text
build/
  __init__.py     build(), plan_build(), emit_build()
  layout.py       ProjectLayout(project_dir, app_dir, public_dir, output_dir, workspace_root, package)
  routes.py       classify(routes) -> RoutePlan(functions, bundles, prerenders)
  bundles.py      group_bundles(...) -> tuple[BundleGroup, ...]
  prerender.py    run_prerenders(app, prerenders) -> PrerenderResult; build-time ASGI client
  names.py        reserve_names(...) -> NameTable
  static.py       plan_static, asset manifest
  emit.py         staged emit, link distributions
  entrypoints.py  (shrinks to one constant under R8)
```

`plan_build` then reads as a sequence of named phase calls: `layout → assets → classify → triggers → app → prerender → names → assemble → check`.

**Migration.**
1. Before starting, add a golden output-tree test for one example project, so each later step is mechanical.
2. Introduce `ProjectLayout` and thread `app_dir`/`public_dir` through it. Add `--app`/`--public` to `build` as a separate, observable commit.
3. Extract one phase at a time, in order: prerender, names, bundles, classify. Run `uv run pytest -m "not slow"` after each.
4. Move them into the package, keeping `chano.build` imports stable.
5. Give cross-module helpers public names inside the package, or move them to their owner.

**Risks and tests.** Function naming and collision order are observable in the output tree. Protected by `test_build.py`, `test_tree_shaking.py`, `test_assets_and_isr.py`, `test_function_sources.py`, `apps/site` dev/built parity, and the byte-identical output expected from deterministic JSON. **Size:** L. **Depends on:** R12's fixture helper (recommended).

### R8. Replace generated Python with a typed build manifest

**Problem.**

- **Template codegen.** Entrypoints are `.format()`/`repr()` templates (`build.py:118-189`). `_format_resolved_routes` hand-builds Python literals (`build.py:420-437`). Prerender bodies are embedded with `repr()` (`build.py:1170-1176`).
- **Untyped contract.** The build/runtime contract (`create_resolved_app(routes=...)`, the literal `"app"` dir, `after_backend="wait_until"`) has no types.
- **Redundant spec fields.** `FunctionSpec`, the central build type, lives in `_trace.py:24-36`, with a redundant `route`/`routes` pair. `route=None` is passed at 6 sites (`build.py:496`, `:519`, `:546`, `:593`, `:613`, `:1171`). It is read only at `_trace.py:416` and `build.py:857`.
- **Inverted import.** `_trace` imports `_report` (`_trace.py:10`).

**Why it matters.** A mismatch between the build and the runtime shows up only after a deploy. The `repr`-embedded payloads grow the function source and can't be inspected or validated.

**Proposed shape.** Each function gets a `_chano_function.json` (msgspec struct), and one fixed entrypoint reads it:

```python
class FunctionManifest(msgspec.Struct, tag_field="kind"): ...
class RoutesFunction(FunctionManifest, tag="routes"):     routes: list[ResolvedRoute]; base_path: str
class QueueFunction(FunctionManifest, tag="queue"):       function: str; file: str
class ScheduleFunction(FunctionManifest, tag="schedule"): function: str; file: str; name: str
class WorkflowFunction(FunctionManifest, tag="workflow"): modules: list[str]; entrypoints: list[str]
class SnapshotFunction(FunctionManifest, tag="snapshot"): pages: dict[str, SnapshotPage]  # bodies as files

# the one entrypoint:
app = chano._runtime.load(Path(__file__).parent / "_chano_function.json")
```

`FunctionSpec` moves to `build/spec.py` with only `routes: tuple[Route, ...]`.

**Migration.**
1. Add `chano._runtime.load`, plus a test that decodes each kind and invokes it.
2. Switch one kind at a time, starting with snapshot, the most stringly-typed. Use `helpers.invoke` to prove the built function still responds.
3. Delete the templates.
4. Remove `FunctionSpec.route`.

**Risks and tests.** Trace roots must still include whatever the new entrypoint imports. `test_tree_shaking.py` and `--explain` output protect this. **Size:** M–L. **Depends on:** R7 (`entrypoints.py` home) and R9 (shared trigger loading).

### R9. A "trigger kind" abstraction for queues and schedules

**Problem.** Queues and schedules are parallel copies of each other:

- discovered/loaded dataclasses (`queues.py:65`, `:78`; `schedules.py:47`, `:62`);
- `_read_*_config` (`queues.py:143`, `schedules.py:101`);
- `load_*` and `load_all_*`;
- `resolve_*`;
- the invoke layers (`invoke_loaded_*`, `invoke_*`, plus `run_`/`dispatch_`);
- `create_*_app` with identical `file=` branches (`schedules.py:225-265`, `queues.py:603-642`);
- `_plan_queue_function`/`_plan_schedule_function` (`build.py:509-563`).

The flow and step `FunctionSpec` blocks in `_plan_workflow_functions` are duplicated (`build.py:584-624`).

**Proposed shape.** One protocol, implemented once per trigger kind:

```python
class TriggerKind[C, L](Protocol):
    file_name: str
    function_prefix: str
    def read_config(self, module, file) -> C: ...
    def load(self, discovered: Discovered) -> L: ...
    def validate_all(self, loaded: Sequence[L]) -> None: ...   # e.g. topic overlap
    def asgi_app(self, loaded: L, after_backend) -> ASGIApp: ...
    def vc_config(self, loaded: L, python: str) -> dict[str, object]: ...

def discover(kind, app_dir, cache) -> tuple[Discovered, ...]
def create_trigger_app(kind, app_dir, function, *, file=None, after_backend=...) -> ASGIApp
```

Workflow flow and step become two entries in a loop.

**Migration.**
1. Add the protocol and a schedule implementation, delegating from the existing functions.
2. Do the same for queues.
3. Collapse the build planners.
4. Collapse `create_*_app` (internal after the `__all__` trim).

**Risks and tests.** Queue topic-overlap validation (`queues.py:168-216`) and the Vercel callback adapter (`queues.py:483-600`) are queue-specific and must stay as hooks. Protected by the split `test_vercel_primitives.py` files, `test_cli.py` (`queue send`, `schedule run`) and `test_build.py`. **Size:** M. **Depends on:** R6 (typed attachment).

### R10. Split `_primitives.py`

**Problem.** `_primitives.py` (889 lines) is a grab bag:

- segment parsing (`:29-108`);
- the discovery cache (`:126`);
- directory classification and collisions (`:223-500`);
- a loader that mutates `sys.modules` (`:533-745`);
- synthetic requests (`:827`);
- the no-op lifespan (`:863`);
- optional imports (`:883`).

**Proposed shape.** Split along those lines: `_discovery.py` (segments, classification, cache, `discover_app_files`), `_loader.py` (`load_module` and the `sys.modules` handling) and `_asgi.py` (synthetic requests, lifespan, `headers_from_scope`). R6 removes the `Boundary` late import. **Migration.** Mechanical moves, one module per commit. **Risks.** Import-order side effects in the loader. Protected by `test_directory_conventions.py` and `test_lazy.py`. **Size:** S. **Depends on:** none.

### R11. Make function payloads reproducible and minimal

**Problem.**

- **Unpinned runtime.** `_vendor.py:105-106` installs unpinned `vercel-runtime` and `vercel>=0.10.0` next to the locked requirements, so two builds of the same lock can differ.
- **Whole-project payload.** Every function ships the whole project tree minus `IGNORE`/`ROOT_IGNORE` (`build.py:104-116`, copied at `build.py:1377-1381`), including `README.md` and `pyproject.toml`.
- **Silently dropped data files.** `IGNORE` drops `*.db`/`*.sqlite*`, so an app that reads a bundled SQLite file breaks only in deploy.

**Proposed shape.** Resolve the runtime packages through the lockfile, or pin them to versions recorded in the plan and shown by `--explain`. Make the source payload an explicit allowlist (the app dir, local packages reached by the trace, and `include`), and warn about ignored files that are referenced. **Risks.** Choosing pin versions is a product decision. Protected by `test_platform.py` and `test_function_sources.py`. **Size:** S–M. **Depends on:** R7.

## Tests

### R12. Test infrastructure for refactoring

**Problem.**

- **Coverage.** Reviewers measured 88% total, with low spots: `cli` 48% (understated, because tests run it in a subprocess), `_importcheck` 38%, `_trace` 73%, `_primitives` 78%, `representations` 82%, `_prerender` 0% (subprocess-only) (unverified: not rerun). `chano_htmx` and `apps/site` aren't measured. `pytest-cov` isn't a dev dependency (confirmed: no `pytest-cov`/`coverage` entry in any `pyproject.toml`).
- **Long tests.** 58 of 334 tests exceed 40 lines and 15 exceed 80 (measured with `ast` over all `test_*.py`). `test_assets_and_isr.py:21` runs 185 lines and `test_tree_shaking.py:42` runs 149.
- **Inline app sources.** App sources are inline escaped-`\n` string literals (`tests/helpers.py:21-34`; `test_assets_and_isr.py:52`).
- **Duplicate drivers.** There are two raw ASGI drivers (`helpers.py:61` `raw_get`, `helpers.py:162` `call_asgi`).
- **Private calls.** Tests call `plan_build`/`emit_build`, `discover_queues` and `swagger_html` directly (`test_vercel_primitives.py` alone has 16 `plan_build`/`emit_build` references), which breaks the AGENTS.md rule against asserting on private objects and call sequences.
- **Oversized file.** `test_routing.py` (970 lines) mixes bundle and resolved-app tests.
- **Gaps.** Untested: dynamic-import tree-shaking, client disconnect mid-upload for queues and workflows, and `_importcheck` failure paths.

**Proposed shape.**

- **Fixture-project helper.** Real files under `tests/fixtures/<name>/`, copied to `tmp_path`, or a `project(tmp_path, {"app/route.py": dedent(...)})` helper.
- **One driver.** A single `asgi(app).request(...)` driver.
- **Coverage in dev.** Add `pytest-cov` to the dev group, with `--cov=chano --cov=chano_htmx` and subprocess coverage.
- **Public seam.** Route build tests through `chano build` or a `build()`-level helper.
- **Tidy-ups.** Move bundle tests to `test_bundles.py`, and split the 80-line-plus tests by behavior.

**Migration.**
1. Add coverage tooling.
2. Add the fixture helper and port the build-heavy files first (they protect R7–R9).
3. Merge the drivers.
4. Fill the gaps listed above.

**Size:** M. **Depends on:** none. Do it first.

## Follow-up features (not refactors)

- `chano new` scaffold.
- Multipart and file uploads (would use R6's decoder protocol).
- A public `chano.testing` client for app authors, which R12's single driver could become.

## Recommended order

1. **R12 test infrastructure** and **R4 `_typing`**: cheap, and they protect everything after them.
2. **R6 layering** and **R10 `_primitives` split**: mechanical, and they unblock R9.
3. **R1 error pipeline**: needs an owner decision on `wrap` semantics; highest user-visible value.
4. **R2 request stages**, then **R3 `Endpoint`/layouts**.
5. **R7 build phases/package**, then **R9 trigger kinds**, then **R8 manifest**, then **R11 payloads**.
6. **R5 concept consolidation**: last, because it touches public API and benefits from R1 and R3.

The request-path track (R1–R5) and the build track (R7–R11) touch different modules and can proceed in parallel after step 2.

## Summary

| ID | Refactor | Area | Size | Depends on | Behavior change? |
|---|---|---|---|---|---|
| R1 | One error pipeline | request | M | — | Yes (recover covers 403/404/406/wrap) |
| R2 | Named request stages, one Vary rule | request | M | R1 | Possible Vary fixes |
| R3 | Deep `Endpoint`, layouts via one compiler | request | L | R4, R2 | No |
| R4 | `_typing` module | request/openapi | S–M | — | Possibly OpenAPI output |
| R5 | Consolidate representations/guards/Boundary | public API | M | R1, R3 | Deprecations |
| R6 | Fix cycles, typed triggers, decoder protocol | core | S–M | — | Custom form decoders |
| R7 | `plan_build` phases, `build/` package, `--app` | build | L | R12 | `--app` for build |
| R8 | Typed function manifest, one entrypoint | build/runtime | M–L | R7, R9 | Output layout |
| R9 | Trigger-kind abstraction | queues/schedules | M | R6 | No |
| R10 | Split `_primitives.py` | core | S | — | No |
| R11 | Reproducible, minimal payloads | build | S–M | R7 | Pins, payload contents |
| R12 | Test infrastructure and coverage | tests | M | — | No |
