# Chano: deeper refactoring report

This report is for colleagues and the owner deciding what to refactor after first feedback. It covers structural refactors, plus four features (F1–F4) that the owner chose to ship alongside them. Each item lists the problem with evidence, why it matters, a proposed shape (a sketch, not an implementation), migration steps, risks and the tests that protect it, size, and dependencies. Citations are `file:line` at `main` (`001d729a`), relative to `packages/chano/src/chano/` unless a path says otherwise.

> Already addressed separately (not covered here): CLI error handling and `--version`, malformed JSON from `request.json()` returning the same 422 as body parsing, the OpenAPI version, binary prerender, `dist/`/`tests/` packaging, load-time checks for recover annotations, the guard `bool` annotation check, trimming `create_*_app` and typing helpers from `chano.__all__`, docstrings, splitting `test_vercel_primitives.py`, and replacing `stub_build_install`.

Decisions the owner made while reviewing this report are recorded in place, under "Decided (owner)". Citations added with those decisions are `file:line` at `20655273`, the commit that added this report, so they can differ by a few lines from the original citations for the same code.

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

`_handle` routes unmatched 404s through the root boundary's recover. Early returns (403, 406) become raised `Failure`s.

**Decided (owner): `wrap` semantics.** Recover does not move outside the `wrap` chain. The endpoint's recover stays where it is, inside every wrapper, and a second catch goes just outside each wrapper:

- **Contract.** Before the response starts, `call_next(request)` returns a `Response` at every level. Handler errors are recovered before any wrapper sees them, as today.
- **Wrapper errors.** An exception a wrapper raises is recovered by the recover hooks of that wrapper's own folder and its ancestors, nearest first. Hooks in deeper folders do not see it. The resulting response then passes out through the wrappers outside the one that raised.
- **Raised only.** A `Failure` that a wrapper returns is not recovered again, because wrappers legitimately pass through a `Failure` that came back from `call_next`.
- **Why not recover outside the whole chain.** Response-decorating wrappers would be skipped on every error. Both wrappers in the repo have that shape: `timing` (`apps/site/site_views.py:74`) and `private_console` (`examples/htmx-incidents/app/_console/boundary.py:26`), whose `cache-control` header would vanish from error pages in the private console.
- **Prior art (researched for this decision; summarized from primary docs, only the two linked pages re-checked).** Starlette handles typed exceptions inside user middleware and sends the response back through it; only its catch-all `Exception`/500 handler sits outside ([Starlette exceptions](https://starlette.dev/exceptions/)). Next.js keeps outer layouts around an `error.js` fallback ([error.js](https://nextjs.org/docs/app/api-reference/file-conventions/error)). Neither lets scoped handlers catch an error raised in middleware, and both have user complaints about that. Next.js does not let a segment's `error.js` catch that segment's own `layout.js`; Chano deliberately includes the wrapper's own folder, so that a root `boundary.py` holding both `wrap` and `recover` works.

**Decided (owner): 4xx on a matched route.** The cross-origin 403 and the 406 become raised `Failure`s that recover sees. Three details:

- **Negotiate before the cross-origin check.** The selected representation is set only after that check today (`app.py:803`), so a media-type-gated hook such as `recover_view("text/html", ...)` would skip the 403 even once it is raised. Compute the selection first; the 403 still wins over a 406.
- **405 gets the same fix.** A method mismatch returns before selection (`app.py:775`), so a gated hook cannot render it today (confirmed by the spike below). Negotiate before raising it. Proposed set to negotiate against, since the methods of one route can declare different representations: the union across the route's methods, GET's first.
- **Gated hooks do not apply to a 406.** Nothing was selected, so `recover_view` and F2's `recover_as(when=...)` pass it on. A plain hook annotated `NotAcceptable` handles it.

**Spike result: today's behavior, measured.** A scratch app with a root boundary holding a plain recover, a `recover_view("text/html", ...)`, a layout and a header-adding `wrap` was run in dev and as built functions; the two modes matched in every case. Requests sent `Accept: text/html`.

| Error | Recover hooks | HTML view and layout | Wrapper header | `Vary` seen by the wrapper |
|---|---|---|---|---|
| Validation 422, handler `Failure`, guard `Failure` (returned or raised) | run | yes | yes | `Accept` |
| 405 | plain hook runs; the HTML view is entered with no selected representation and passes | no (JSON) | yes | none |
| Cross-origin 403 | none | no (JSON) | yes | `Accept` |
| 406 | none | no (JSON) | yes | none |
| Unmatched 404 (function invoked directly) | none | no (JSON) | no | none |
| `Failure` or `RuntimeError` raised by a root or nested wrapper | none, including the nested folder's own recover | no (raw JSON, or plain-text 500) | no | none |

This confirms the readings this section relies on, and adds three facts:

- **Guards already see the selected representation,** so a guard's failure renders as HTML today. Only the checks that run before selection are affected.
- **A deferred 406 runs the handler first.** On a route that may return a raw `Response`, the handler executes and its negotiated result is then discarded in favor of the 406 (`app.py:810-813`). R1 keeps this order; it is worth a sentence in the representations guide because the handler's side effects happen.
- **Streaming bounds the `wrap` contract.** `call_next` returns the `StreamingResponse` before its body is iterated, so a wrapper always receives a `Response`. An error raised after the first chunk cannot be recovered: the status and headers are already sent, the stream is cut off, and recover does not run. That is the "before the response starts" limit, and R1 does not change it.

**Decided (owner): unmatched 404.** Root recover produces the not-found response, but as a build-time page rather than a per-request function. The deployed app has no function for an unmatched path today (the generated routes end with per-route rewrites, `build.py:951`), so "route the 404 through root recover" alone would change dev only. See F3.

**Migration.**
1. Add observable tests: recover for 406, 403, 404, and for a `Failure` and a `RuntimeError` raised in `wrap`. Test each in dev and built mode via `helpers.invoke`. Mark them xfail.
2. Move representation selection ahead of the method and cross-origin checks, turn 403 and 406 into raised `Failure`s, then remove those xfails. Add a test that an HTML recover view renders a 403 and a 405.
3. Add the per-wrapper catch, then remove the `wrap` xfails. Cover: a deeper folder's recover does not handle an outer wrapper's error, outer wrappers still decorate the recovered response, and a streamed response that has already started.
4. Route the unmatched 404 through root recover in dev; F3 does the deployed half.
5. Point `EndpointASGIApp` at the same function.
6. Update the routing reference: the `wrap` and `recover` bullets, and one sentence stating that recover picks the nearest folder first rather than the most specific error type.

**Risks and tests.** This changes behavior: exceptions raised by a wrapper are now recovered instead of using the default mapping, which `test_recovery_covers_method_and_validation_errors_not_wrapper_errors` (`test_boundaries.py:165`) asserts today. That needs a changelog note. The current behavior is documented: the routing reference says exceptions raised by a wrapper skip `recover` (`apps/site/app/reference/routing/content.md:167`), so that page changes too. It also has to keep the layout-error fallback (`app.py:689-691`). Protected by `test_boundaries.py`, `test_cross_origin.py`, `test_layouts.py`, `test_public_contract.py`. **Size:** M. **Depends on:** none. Best done before R2.

### R2. Split `_endpoint_call` into named stages, with one Vary rule

**Problem.** `_endpoint_call` (`app.py:667-792`) holds a ~100-line inner `call` (`app.py:693-790`). It does the method check and automatic OPTIONS, the cross-origin check, negotiation, guards/decoding/handler, the view, layouts and recover. Its numbered comments (`# 1.` through `# 8.`) are the stage list. `Vary: Accept` is added in three places under two different rules:

- `app.py:592-601`: representations exist, and not `skip_accept` with a single representation.
- `app.py:709-710` and `app.py:788-789`: `len(representations) > 1`.

`_render_view_and_layouts` builds the `Response` by hand (`app.py:652-663`), duplicating `render_view_result` (`representations.py:523-545`). The hand-built copy skips setting `_rendered_body`/`_rendered_meta`, which `layouts.py:465-468` depends on. `layouts._render_markup` (`layouts.py:139-153`) duplicates the `__html__` handling in `extract_view_result` (`representations.py:502-518`).

**Why it matters.** Readers can't see the request lifecycle at a glance. The Vary rule is not a client-visible bug today: the first site runs on every matched response, adds to whatever is present, and its rule covers every case the narrower one does, so the final header always follows the first rule. The duplication still costs something: a wrapper sees the response before the first site runs, so it observes the narrower rule, and three copies of a rule that CDN caching depends on can drift.

**Decided (owner): the Vary rule.** Add `Vary: Accept` exactly when the `Accept` header was consulted to produce the response. That is the first site's rule stated as a principle: a route with a single representation still negotiates and can answer 406, so its response depends on the header; a cached production route with one representation skips negotiation and does not. It also covers the 405, which consults `Accept` once R1 moves negotiation ahead of the method check. Every plain JSON endpoint therefore keeps sending `Vary: Accept`, as it does today.

**Proposed shape.**

```python
# _pipeline.py
async def serve(route: CompiledRoute, request: Request) -> Response:
    endpoint = route.method_endpoint(request)   # raises MethodNotAllowed / answers OPTIONS
    route.cross_origin.enforce(request)          # raises a 403 Failure
    selected = negotiate(endpoint, request)      # raises NotAcceptable unless may_return_raw
    result = await endpoint.call(request, ...)
    return await render(result, selected, route.layouts, request)

def negotiate(...) -> Negotiation: ...   # records whether Accept was consulted; Vary is added from that one fact
def to_markup(value: object, *, who: str) -> str: ...   # one __html__ coercion
```

**Migration.**
1. Add a Hypothesis test over representation counts, `skip_accept`, methods and error outcomes, asserting the `Vary` header in dev and built mode.
2. Record "Accept was consulted" where negotiation happens, add `Vary: Accept` from it before the response reaches any wrapper, and delete the three predicates.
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

**Problem.** `_unwrap_type` and `_substitute_typevars` live in `responses.py:254-318` and are imported by six modules. Union flattening is written three times: `params.py:684-692`, `representations.py:296-309` (recursion-guarded) and `openapi.py:202-226` (keeps `Annotated` metadata). Recover-annotation matching is written twice: at runtime (`app.py:248-271`) and for the schema (`openapi.py:432-486`, which re-reads the signature instead of calling `_recover_annotation`).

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

**Decided (owner): OpenAPI output.**

- **Flattener unification must leave OpenAPI output byte-identical.** All three flatteners expand aliases (the two runtime copies through `_unwrap_type`, `responses.py:254-273`). The difference that matters is that the OpenAPI copy keeps `Annotated` metadata on each union member, which is how constraints reach the schema, while the runtime copies strip it. The shared `union_members` is therefore the metadata-preserving one plus the cycle guard, and runtime callers unwrap each member afterwards. Verify with a before/after comparison of the generated `openapi.json` for `apps/site` and `examples/htmx-incidents`.
- **Recover matching follows the runtime.** Where the schema's matching (`openapi.py:466-485`) disagrees with what the runtime does (`app.py:287-303`), the schema changes, and each change is listed in the changelog as a fix.

**Risks and tests.** The three flatteners differ subtly: only one guards recursion, and only one keeps `Annotated` metadata. Protected by `test_openapi.py`, `test_outcomes.py` and `test_pydantic.py`. **Size:** S–M. **Depends on:** none.

### R5. Reduce overlapping concepts (public API; needs owner decisions)

**Problem.**

- **Representations.** There are three declaration styles: `representation(mt)(view)` (`representations.py:221`), `Representation` with `represent()` (`representations.py:241-256`), and `represent_json`/`represent_html`/`represent_markdown` (`representations.py:280`). There are four classes: `Representation`, `DeclaredRepresentation`, `BoundRepresentation` and `SelectedRepresentation` (`representations.py:135-160`).
- **Guards.** `Boundary.guards` (`app.py:90`) becomes `dependencies` in `Endpoint.__init__`, then `check_groups`/`checks` (`params.py:339`, `params.py:383-386`).
- **`Boundary`** (`app.py:85-96`) mixes request hooks (guards, recover, wrap, layouts, cross-origin), deploy configuration (`bundle`) and routing (`segment`).
- **`recover_view`** lives in `layouts.py:53`.
- **`LayoutMatch.PARTIAL`** (`layouts.py:95`) is **not** unused, contrary to the review: `chano_htmx` returns it (`packages/chano-htmx/src/chano_htmx/layout.py:40`). But `apply_layouts` never names it; it falls into the `else` (`layouts.py:417-418`). Name the branch explicitly rather than removing the member.

**Why it matters.** New users must learn several ways to do one thing. Internal names that differ from the public ones make the code harder to trace.

**Decided (owner).**

- **`Representation` is the extension point and stays.** Its purpose is to let separate packages ship representations, for example a JSON:API `Document[T]`/`Collection[T]` envelope. App code rarely needs to construct one directly. It becomes the single declared type, and the decorators become sugar over it.
- **`represent()` is removed outright**, with no warning cycle: the package is an alpha (`1.0.0a3`) and `represent()` appears in no guide, example or site route, only in tests.
- **Structured bodies and structured error recovery ship as part of this effort**, as F1 and F2 below. They are not deferred.

- **One public folder-settings object stays.** The owner wants a single "apply this config to this folder" object, so `Boundary` is not split in the public API.

- **The name `Boundary` stays.** Every field configures the folder's whole subtree: `guards`, `recover`, `wrap` and `layouts` accumulate; `cross_origin` and `bundle` take the nearest value (`build.py:363-382`); and `segment` names the folder's own URL segment, which is part of every path beneath it. The routing reference and the class docstring should state how each field combines with its ancestors.

**Proposed shape.** One public type that is also the decorator:

```python
class Representation[T]:
    media_type: str
    name: str
    view: View[T] | None
    def __call__(self, fn): ...   # attaches itself; same overloads as RepresentDecorator[T]

class RepresentationFactory(Protocol):
    def __call__[T](self, view: View[T], /) -> Representation[T]: ...

def representation(media_type, *, name=None) -> RepresentationFactory: ...
represent_html = representation("text/html")
```

**Spike result (settled).** A prototype of this shape type-checks under `ty 0.0.104`: every representation pattern in `tests/typing/ok.py`, rewritten to the callable form, passes with no diagnostics, and all 23 representation `# type-error` cases from `tests/typing/bad.py`, rewritten without `represent()`, are reported on the marked lines, including the mismatched view at `bad.py:271`. Handler signatures are preserved for sync and async handlers. Three constraints came out of it:

- **Keep `RepresentationFactory` as a `Protocol` with a generic `__call__`.** Annotating `representation()` as returning `Callable[[View[T]], Representation[T]]` binds `T` at the outer call under standard semantics.
- **A representation must be built with a view or a shape.** A bare `Representation("application/json")` infers `Representation[Unknown]`, which silently accepts mismatched decorators stacked above it. The built-in JSON representation therefore stays generic on its call (`represent_json` as today, or a subclass that overrides `__call__[**P, T]`; both checked).
- **Generic and untyped views infer `Unknown` too,** with the same masking effect. This is the same limitation the current `RepresentDecorator[T]` design would have; F1 covers what it means for generic envelopes.

Not checked: pyright and mypy (neither was available offline).

A package returns a `Representation[T]` and the app writes `@jsonapi.document(...)`. `DeclaredRepresentation` collapses into this public type; `BoundRepresentation` stays as the compiled form until R3 reshapes it. `SelectedRepresentation` is public (guards read it from `request.representation`) and is unchanged.

Rename the internal guard fields to `guards`/`guard_groups`. No separate internal split of `Boundary` is planned: its fields already have disjoint readers (request hooks in `app.py`, `layouts.py` and `openapi.py`; `bundle` in `build.py`; `segment` in `_primitives.py`), and R2's `CompiledRoute` gathers the request hooks. Move `recover_view` next to the error pipeline (R1), where F2 generalizes it.

**Migration.**
1. Internal renames, with no API change.
2. Make `Representation` callable and have `representation()` return it, following the spiked signatures above.
3. Port the `represent(...)` tests and typing cases to the callable form, including the mismatched-view error at `typing/bad.py:271`, then delete `represent()` and `DeclaredRepresentation`.

**Risks and tests.** Protected by the `typing/` contract and `test_representations.py`. **Size:** M. **Depends on:** R1 (for `recover_view`'s home). The representation steps no longer wait on R3, because the collapse is into the public type and leaves `BoundRepresentation` alone.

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
- Add an optional public `FieldsBodyDecoder` protocol, checked structurally (owner agreed). Its method is `decode_fields(request, fields: Mapping[str, Any])`, mapping each field's name to its annotation, so the internal `Field` type stays private; the built-in decoder uses only the alias and annotation (`params.py:896-898`). Implementing it means "my values arrive as text", so the framework converts the result leniently, as it does for the built-in form decoder today (`params.py:613-619`). The parameters reference must state that.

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

### R11. Make function payloads reproducible and visible

**Problem.**

- **Unpinned runtime.** `_vendor.py:105-106` installs unpinned `vercel-runtime` and `vercel>=0.10.0` next to the locked requirements, so two builds of the same lock can differ.
- **Whole-project payload.** Every function ships the whole project tree minus `IGNORE`/`ROOT_IGNORE` (`build.py:104-116`, copied at `build.py:1377-1381`), including `README.md` and `pyproject.toml`.
- **Silently dropped data files.** `IGNORE` drops `*.db`/`*.sqlite*`, so an app that reads a bundled SQLite file breaks only in deploy.

**Decided (owner): runtime pins.** Use the project's locked version of `vercel-runtime` and `vercel` when the lock has one; otherwise install exact versions pinned by the Chano release. `--explain` shows each version and which of the two sources it came from. The fallback matters in practice: the build exports the lock with `--no-dev` (`_vendor.py:86-98`), so a project that lists these packages only in a dev group, as this repository does, gets unpinned versions today.

**Decided (owner): payload contents.** The allowlist this report first proposed is dropped. Files that no import reaches (templates, content, data, a SQLite file) often have to ship, file reads cannot be traced, and an allowlist would make unlisted files go missing only in deploy.

- **Ship the project directory by default.** That is today's unit and it stays. No rule is keyed on file type: the `*.db`/`*.sqlite*` exclusions go, and so does `uv.lock`.
- **A short structural exclusion list.** Dot-entries, `__pycache__` and `*.pyc`, `node_modules`, the build output, and the root `public/`, `dist/` and `tests/` directories. The existing exception stays: a root directory that a traced import reaches is copied as an application package (`build.py:983-995`).
- **One adjustable list in `pyproject.toml`.** `[tool.chano] exclude = [...]` takes gitignore-style patterns relative to the project directory. The defaults are its first entries, so a `!pattern` restores anything, including a default exclusion.
- **`.gitignore` is not applied.** A file that git ignores is often needed at runtime.
- **Not in scope.** Per-function file selection: every function keeps receiving the same copy.

**Decided (owner): visibility.** It must be obvious what ships.

- The build summary states how many project files shipped, their total size, and how many paths each exclusion rule removed.
- A listing shows every included and excluded path with the rule responsible, with a JSON form for automation.
- The build warns about large project files, because each one counts against every function's size limit.

**Prior art (researched for this decision; summarized from primary docs, not re-checked here).** Shipping the tree minus an ignore list is the common model: Vercel CLI uploads (`.vercelignore`), Docker (`.dockerignore`), Serverless Framework (`package.patterns`) and AWS SAM's Python builder. Next.js and Netlify trace or allowlist instead, and Next.js documents that tracing can miss files chosen at runtime. Vercel declined to apply `.gitignore` to CLI uploads ([issue](https://github.com/vercel/vercel/issues/10187)).

**Proposed shape.** Resolve the runtime packages as decided above. Replace `IGNORE` and `ROOT_IGNORE` (`build.py:114-126`) with one ordered pattern list built from the defaults plus `exclude`, and have the plan record, for each project path, whether it ships and which pattern decided it. The summary, the listing and `--explain` all read that record.

**Migration.**
1. Add observable tests through `chano build`: a root-level data file and a SQLite file ship; an `exclude` pattern removes a file; a `!` pattern restores a default exclusion; the listing names the deciding rule.
2. Introduce the pattern list with today's exclusions as its defaults, so the output is unchanged.
3. Remove the SQLite and `uv.lock` entries and add the `exclude` setting.
4. Add the summary line, the listing and the large-file warning.
5. Pin the runtime packages and show their source in `--explain`.
6. Rewrite the payload paragraph in the configuration reference (`apps/site/app/reference/configuration_and_cli/content.md:102`) and the import-failure hint that mentions database files (`build.py:1373-1378`).

**Risks and tests.**

- **`.vercelignore` does not strip Chano's output (spike result, settled).** Two anonymous prebuilt deployments, identical except for a project-root `.vercelignore` listing `*.db`, `data/`, `*.md`, `tests/` and `.env`, were inspected by a function listing its own directory: the same files arrived in both, and the static files were all served. `vercel deploy --prebuilt` uploads only `.vercel/output/**`. The documented interaction applies to files referenced through a function's `filePathMap`, which Chano does not emit (that part is from the CLI source, not a deployment). No warning is needed.
- **Nothing inside a `.func` is filtered by the platform.** Dotfiles including `.env`, `node_modules`, bytecode, a `.git` directory, symlinks and a `.db` file all arrived, and hard-linked files arrived with full content. Chano's own exclusion list is therefore the only thing keeping a `.env` out of a function.
- **Empty directories.** An empty directory inside a `.func` made the anonymous deployment fail validation. Whether an authenticated deployment accepts one was not tested; the build should not emit them.
- **Limits (spike-reported from Vercel's docs, not re-checked).** 500 MB uncompressed per Python function, and 2,048 routes per deployment on Hobby and Pro ([limits](https://vercel.com/docs/functions/limitations)).
- **Naming.** `include` already means distribution names in `[tool.chano]` and `RouteConfig`, so `exclude` for file patterns is not its opposite. The configuration reference must say so plainly.
- **Dot-entries stay excluded by default,** which keeps `.env` files out of functions.

Protected by `test_platform.py` and `test_function_sources.py`. **Size:** M. **Depends on:** R7.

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

## Features shipped with this effort

These came out of the discussion of this report's open questions. They are features, not refactors, but the owner wants them built while the refactors that enable them are fresh, so they are scheduled in the recommended order rather than deferred.

**What exists today.** The outcomes guide already documents envelopes and Problem Details as `Outcome`/`Failure` subclasses, for example `ApiCreated[T](Created[Document[T]])` and `ApiNotFound(NotFound[Problem])` with `media_type = "application/problem+json"`, and OpenAPI documents both (`apps/site/app/guides/outcomes/content.md:79-112`). That works per handler: each handler must return the envelope class, and it covers only failures the handler itself declares. F1 and F2 are the declarative counterparts: F1 applies an envelope per representation without changing the handler's return type, and F2 applies an error format per folder, including validation errors and failures the framework raises. Their guides should say when to use which.

### F1. Structured representations

**Problem.** A view must return `str | SupportsHtml | Rendered` (`representations.py:90`), so an envelope package has to serialize its own JSON. OpenAPI documents every representation that has a view as `{"type": "string"}` (`openapi.py:306-313`, `openapi.py:659-667`), so a `Document[T]` envelope has no schema.

**Requirement (owner).** A structured representation must be documented in OpenAPI as a structured response type.

**Proposed shape.** A second, explicit kind of callable on `Representation` (owner agreed to an explicit parameter rather than inferring the kind from the return annotation; the name `shape` is a placeholder):

```python
Representation("text/html", view=incident_page)                  # markup, documented as a string
Representation("application/vnd.api+json", shape=to_document)    # returns Document[T]; encoded and documented
```

- A shape takes the payload plus the same injected parameters a view can take, and returns an object.
- The framework encodes the result with the JSON encoder it already uses for plain payloads.
- OpenAPI takes the schema from the shape's return annotation, substituting the handler's payload type for a generic envelope.
- Exactly one of `view` and `shape` may be set. A `str`-returning callable for a JSON media type stays unambiguous: `view` means pre-serialized text, `shape` means a JSON string.

**Spike result (settled).** Checked under `ty 0.0.104` with a prototype:

```python
class Shape[T, U](Protocol):
    def __call__(self, payload: T, /, *args: Any, **kwargs: Any) -> U | Awaitable[U]: ...

class Representation[T]:
    @overload
    def __init__(self, media_type: str, view: View[T], *, name: str | None = None) -> None: ...
    @overload
    def __init__[U](self, media_type: str, *, shape: Shape[T, U], name: str | None = None) -> None: ...
```

- **One class type parameter.** `U` is scoped to the `shape` overload. A second class parameter (`Representation[T, U]`) adds no checking and breaks inference for generic shapes.
- **Rejected by the type checker:** passing both `view` and `shape`, passing neither, and a shape whose payload type differs from the handler's, at any position in a decorator stack.
- **Not expressible in types:** rejecting a markup-returning callable passed as `shape`. The attempts either missed it or broke shapes annotated `-> Any`. Check it at load time instead, from the return annotation.
- **Generic envelopes need a generic call.** A generic shape such as `def to_document[X](data: X) -> Document[X]` passed straight to `Representation(...)` infers `Representation[Unknown]`, because `T` is bound at construction, before the handler is seen. It then accepts any handler and masks mismatched decorators stacked above it. This is the main F1 use case, so a package's envelope decorator must bind `T` at the call instead, as `represent_json` does: a subclass of `Representation` that overrides `__call__[**P, T]` type-checks cleanly. Chano should ship that as a documented base or helper so package authors do not have to rediscover it.

**Migration.**
1. Add observable tests in dev and built mode: a generic envelope shape on a route returns the encoded envelope, and `/openapi.json` shows the envelope schema under the representation's media type.
2. Add `shape` to `Representation` and the encode path, plus the generic-call base for envelope decorators.
3. Replace the two `view_endpoint is None` branches in `openapi.py` with one question asked of the representation: "what type do you serialize for this payload type?"
4. Add typing cases: both `view` and `shape`, neither, and a shape whose payload type differs from the handler's are type errors; a generic envelope decorator built on the generic-call base rejects a mismatched decorator stacked above it. Add a load-time test that a markup-returning `shape` is rejected.
5. Document it in the representations guide, aimed at package authors.

**Risks and tests.** Typevar substitution for generic envelopes relies on the R4 helpers. Layouts apply to markup only and must skip shaped responses. Protected by `test_representations.py`, `test_openapi_media_type.py` and `typing/`. **Size:** M. **Depends on:** R5 (callable `Representation`) and R4.

### F2. Structured error recovery

**Problem.** A package can ship a plain `Recover` that returns `application/problem+json`, but three things stop that being a usable mechanism:

- **OpenAPI can't document it.** A recover rewrites a documented failure only when both its parameter and its return annotation have a fixed status (`openapi.py:445-450`). "Every failure becomes a Problem" therefore leaves `ErrorDetail` in the schema.
- **No gating on one media type while answering with another.** `recover_view` fires only when the selected media type equals its own and responds with that same type (`layouts.py:68`, `layouts.py:81`). Problem JSON needs "selected `application/json`, respond `application/problem+json`".
- **Some errors never reach recover.** That is R1.

**Requirement (owner).** Some mechanism that hooks into error recovery must cover a case like Problem JSON. It does not have to be `Representation`.

**Proposed shape.** A recover constructor that declares its body type, as the structured sibling of `recover_view`:

```python
recover_as(
    to_problem,                                  # (Failure[Any], ...) -> Problem
    media_type="application/problem+json",       # what the response is sent as
    when=("application/json",),                  # which selected representations it applies to
) -> Recover
```

`recover_view` becomes the markup case of the same constructor. OpenAPI applies the declared body type and media type to every failure the recover matches, keeping each failure's own status.

**Migration.**
1. Add observable tests in dev and built mode: a boundary using `recover_as` turns a handler `Failure`, a validation error and an unhandled exception into the declared body and media type, leaves HTML requests alone, and `/openapi.json` shows the declared schema for each documented failure status.
2. Add `recover_as` beside the R1 error pipeline and re-express `recover_view` through it.
3. Extend the shared recover matching from R4 to carry the schema rewrite, so the runtime and the schema keep one implementation.
4. Document it in the outcomes guide and the routing reference.

**Decided with R1.** A `when=` gate never applies to a 406, which has no selected representation. For an unmatched 404, which has no route, F3 defines what is selected.

**Risks and tests.** Protected by `test_boundaries.py`, `test_openapi.py`, `test_outcomes.py` and `packages/chano-htmx/tests/test_errors.py` (which uses `recover_view`). **Size:** M. **Depends on:** R1 and R4.

### F3. Build-time not-found page

**Problem.** An unmatched path is answered differently in each mode. In dev, Chano raises `NotFound` and sends the default JSON, with no recover and no wrappers (`app.py:631`). When deployed, no Chano function runs: the generated `config.json` has only per-route rewrites after the filesystem check (`build.py:951`), so the platform's own 404 is served. An app cannot give its site a not-found page.

**Requirement (owner).** Root recover produces the not-found response without a function invocation per stray URL. Serve HTML and JSON if that is possible statically; if only one variant is possible, HTML. Handlers that return or raise `NotFound` themselves are unaffected and keep their own format.

**Proposed shape.**

- **Build.** Run root recover for `NotFound` once per variant (HTML and JSON) and emit the bodies as static files. Add routes in the Build Output `error` phase that serve them with status 404.
- **Variants without a function.** The build already picks a prerendered variant by `Accept` using static `has`/`missing` route conditions (`_negotiated_prerender_rules`, `build.py:794-807`). The same mechanism can send a request whose `Accept` asks for JSON to the JSON file and everything else, including a browser's long `Accept` value, to the HTML file. This is an approximation of negotiation, not RFC 9110 selection: there is no fallback function to handle weighted values.
- **Dev.** Serve root recover's output for an unmatched path, so both modes return the same bodies.
- **Wrappers.** Root wrappers still do not run for an unmatched 404, as the routing reference already states.
- **No root recover for `NotFound`.** Nothing is emitted and the platform's 404 stays, as today.

**Spike result (settled): both variants can be served statically.** Tested on anonymous temporary deployments of hand-written Build Output (Vercel CLI 68.2.0, 7 December 2026); the status, the `Accept` routing and the function-404 case were re-checked against the live deployment for this report.

- **Status and body.** A rule `{"src": ..., "status": 404, "dest": "/404.html"}` after `{"handle": "error"}` serves the static file with HTTP 404, for GET, HEAD and POST. Without an error phase the platform sends its own plain-text `NOT_FOUND` page.
- **A function's own 404 is untouched.** A function that returns 404 keeps its body and headers, so handlers that return `NotFound` are unaffected.
- **Two rules cover both variants.** A regular-expression condition on `Accept` sends "JSON first" requests to the JSON file and everything else to HTML:

  ```json
  {"handle": "error"},
  {"src": "/.*", "status": 404, "dest": "/404.json", "headers": {"Vary": "Accept"},
   "has": [{"type": "header", "key": "accept",
            "value": {"re": "^application/json(?:\\s*;\\s*q=1(?:\\.0+)?)?(?:\\s*,|$)"}}]},
  {"src": "/.*", "status": 404, "dest": "/404.html", "headers": {"Vary": "Accept"}}
  ```

  | Request `Accept` | Served |
  |---|---|
  | absent, `*/*`, `text/html` | HTML |
  | a browser's value (`text/html,application/xhtml+xml,...`) | HTML |
  | `application/json` | JSON |
  | `application/json, text/plain, */*` (axios default) | JSON |
  | `application/json;q=0.9, text/html` | HTML |

  This is a first-preference check, not RFC 9110 negotiation: a client that lists JSON second gets HTML.
- **`Vary: Accept` works.** A `headers` entry on the rules adds it, and the edge cache kept the two variants apart for the same URL.
- **`base_path` works.** Rules scoped to the prefix (`^/docs-app(?:/.*)?$`) serve that prefix's own files.
- **Operators available** on `has`/`missing` values: a bare string (a regular expression matched against the whole value), and the object forms `eq`, `neq`, `inc`, `ninc`, `pre`, `suf`, `re` (the numeric `gt`/`gte`/`lt`/`lte` exist in the schema and were not tested).
- **Precedent.** `@vercel/next` emits the same shape for its static 404 (spike-reported from its source).
- **One thing to respect.** A request whose method a route's `methods` list excludes also falls through to this page. Chano's function routes carry no `methods` restriction except prerender rewrites, which have a function fallback, so a 405 still comes from the function; keep it that way.

**To define during the work.** Which representation counts as selected for an unmatched path, since gated hooks such as `recover_view` read `request.representation`. Proposed: negotiate the request's `Accept` against the media types that root recover hooks declare, plus JSON.

**Migration.**
1. Add observable tests in dev and built mode: an unmatched path returns root recover's HTML with status 404, a JSON `Accept` gets the JSON body, and an app with no root recover is unchanged. The built-mode test asserts the emitted files and `error`-phase rules, since no function runs.
2. Emit the files and the `error`-phase routes; make dev serve the same output, using the same first-preference rule so the two modes agree.
3. Document it in the routing reference, including the `Accept` approximation and that wrappers do not run.

**Risks and tests.** A not-found page that depends on request data cannot be rendered at build time; the build should fail with the same kind of message a failed prerender gives (`build.py:773-776`). Protected by `test_assets_and_isr.py`, `test_platform.py` and `apps/site/tests/test_site.py` (`test_asset_and_not_found`). **Size:** M. **Depends on:** R1. It adds to `_plan_routes`, which R7 later moves.

### F4. Multipart form uploads (buffered)

**Problem.** There is no `multipart/form-data` parser; the parameters reference says so (`apps/site/app/reference/parameters_and_validation/content.md:100`), and such a request gets a 415. A browser form with a file input cannot post to a Chano handler.

**Requirement (owner).** Add it as part of this effort if the scope fits a single task. The scope below is cut to make that true.

**In scope.**

- A `MultipartBodyDecoder` for `multipart/form-data` that implements `BodyDecoder` and R6's `FieldsBodyDecoder`, so text fields get the same lenient per-field conversion as URL-encoded forms.
- A small public upload type carrying `filename`, `content_type` and the bytes, usable as a handler parameter and as `list[...]` for repeated fields.
- OpenAPI documents an upload field as a binary string under `multipart/form-data`.
- The whole body is read into memory. That fits the platform, which caps a function's request body (see the limit below).

**Out of scope.** Streaming parts to disk or to a handler, per-part size limits, and nested multipart. A handler that needs a large upload keeps using `request.stream()`.

**Decided (owner).**

- **Parser: an optional extra, not an in-tree parser.** `chano[multipart]` adds `python-multipart`; the decoder imports it lazily and fails with a hint naming the extra when it is missing. Chano's core keeps `msgspec` as its only runtime dependency, and apps that do not upload files install nothing new. The owner's first choice, the standard library `email` parser, failed its spike (below).
- **Opt-in.** Apps register it with `Chano(body_decoders=[MultipartBodyDecoder()])`. A handler that declares an upload parameter without it fails at load time with an error naming the decoder. The reason: the request-body schema lists every registered decoder's media type for each body-taking operation (`openapi.py:608-623`), so registering it by default would add `multipart/form-data` to every existing app's schema.

**Spike result: the `email` parser is not suitable.** Run on Python 3.14.10 with `BytesParser(policy=email.policy.HTTP).parsebytes`; the first five rows were reproduced independently for this report.

| Case | Result with `email` |
|---|---|
| File content containing a line `--<boundary>` preceded by a bare LF | split into two parts; the upload is corrupted |
| An uploaded `.eml` file (`Content-Type: message/rfc822`) | parsed as a nested message; its bytes are lost |
| Filename `C:\fakepath\secret.txt` | returned as `C:fakepathsecret.txt` |
| A valid empty form (`--<boundary>--`) | reported as malformed |
| A 4 MiB file part | exact bytes, but 86 ms and 42 MiB peak, against 2 ms and 4 MiB for a `bytes.find` scan |
| About 60 KiB of nested multipart headers | `RecursionError` |
| Long crafted `Content-Disposition` values | superlinear parse time (spike-reported; see [python/cpython#136063](https://github.com/python/cpython/issues/136063)) |

Request bodies from `httpx`, `requests` and `curl -F` did round-trip, including all 256 byte values, so the failures are in edge cases and hostile input rather than the common path. They cannot be guarded away without replacing the parser. The spike also found that Starlette, Django and Werkzeug each avoid `email` for these reasons.

**Why not an in-tree parser.** With the whole body in memory, splitting on the boundary is a few lines of `bytes.find`, and that is what makes a purpose-built parser look small. The rest is not: the spike's prototype was about 30 lines and only split the body, with no `Content-Disposition` parsing, no boundary parsing, no limits and no error reporting. A complete version is closer to 150 to 250 lines of parsing for hostile input, which Chano would then own.

**Why `python-multipart` is larger than that.** Version 0.0.34 is about 2,300 lines, most of it for problems a buffered decoder does not have: a 14-state streaming state machine fed arbitrary chunks (about 590 lines), spooling uploads to temporary files (about 250), a streaming URL-encoded parser (about 250), content-type dispatch and callbacks (about 320), and transfer-encoding decoders (about 185).

**`msgspec` does not parse multipart.** `msgspec` 0.22.0 ships `json`, `msgpack`, `yaml` and `toml` only. Its role here is the one it already has for URL-encoded forms: converting parsed text fields to the annotated types. Litestar, the best-known framework built on `msgspec`, also uses a third-party parser (the `multipart` package) behind about 140 lines of glue.

**Alternative considered.** The `multipart` package (single file, about 1,360 lines, used by Litestar) would also work. In the spike both libraries handled the edge cases that broke `email`; `python-multipart` used about half the time and memory on large parts. The two can be installed together: with both present, `import multipart` resolved to the `multipart` package and `import python_multipart` to the other (checked with `multipart` 2.0.2 and `python-multipart` 0.0.34).

**Guards the decoder still owns,** each returning a clean validation error:

- a body size cap, since nothing limits the body outside Vercel;
- limits on the number of parts and on header bytes per part, passed to the library where it supports them;
- no nested multipart and no `Content-Transfer-Encoding` decoding;
- text fields decoded as UTF-8; the filename exposed as untrusted client input.

**Request body limit (spike-reported, not re-checked).** Vercel caps a function's request body at 4.5 MB by default, with an opt-in beta of 20 MiB for Python ([limits](https://vercel.com/docs/functions/limitations)). Buffering is acceptable at those sizes.

**Migration.**
1. Add the `multipart` extra to `packages/chano/pyproject.toml` and the lazy import with its hint.
2. Add observable tests in dev and built mode: a form with text fields and a file binds both, repeated files bind as a list, a malformed body is a 422, and `/openapi.json` shows the binary field. Port the spike's edge cases (the table above) as parser tests, with Hypothesis round-tripping arbitrary part bytes.
3. Add the upload type, the decoder and the OpenAPI rule.
4. Add typing cases and replace the "no built-in parser" sentence in the parameters reference.

**Risks and tests.** The build must include the extra's distribution in functions that use the decoder; cover that with a tree-shaking test. Protected by `test_body_decoders.py`, `test_params_form.py`, `test_openapi.py` and `typing/`. **Size:** M. **Depends on:** R6 (`FieldsBodyDecoder`).

## Follow-up features (not refactors)

- `chano new` scaffold.
- A public `chano.testing` client for app authors, which R12's single driver could become.

## Recommended order

1. **R12 test infrastructure** and **R4 `_typing`**: cheap, and they protect everything after them.
2. **R6 layering** and **R10 `_primitives` split**: mechanical, and they unblock R9. Then **F4 multipart uploads**, which needs only R6's decoder protocol.
3. **R1 error pipeline**: needs an owner decision on `wrap` semantics; highest user-visible value. Then **F2 structured error recovery** and **F3 build-time not-found page**, which build directly on it. Run F3's deployment spike early, since it decides whether F3 ships both variants.
4. **R5 representation steps** (callable `Representation`, remove `represent()`), then **F1 structured representations**. These need only R4, so they do not wait for R2 or R3.
5. **R2 request stages**, then **R3 `Endpoint`/layouts**.
6. **R7 build phases/package**, then **R9 trigger kinds**, then **R8 manifest**, then **R11 payloads**.
7. **R5 remainder** (guard renames, per-field `Boundary` docs): last, because the renames benefit from R3.

The request-path track (R1–R5, F1–F4) and the build track (R7–R11) touch different modules and can proceed in parallel after step 2.

## Summary

| ID | Refactor | Area | Size | Depends on | Behavior change? |
|---|---|---|---|---|---|
| R1 | One error pipeline | request | M | — | Yes (recover covers 403/405 views/406/wrapper errors; dev 404) |
| R2 | Named request stages, one Vary rule | request | M | R1 | Possible Vary fixes |
| R3 | Deep `Endpoint`, layouts via one compiler | request | L | R4, R2 | No |
| R4 | `_typing` module | request/openapi | S–M | — | OpenAPI only where it disagreed with runtime recover matching |
| R5 | Consolidate representations/guards/Boundary | public API | M | R1 | Yes (`represent()` removed; `Representation` callable) |
| R6 | Fix cycles, typed triggers, decoder protocol | core | S–M | — | New public `FieldsBodyDecoder`; custom form decoders |
| R7 | `plan_build` phases, `build/` package, `--app` | build | L | R12 | `--app` for build |
| R8 | Typed function manifest, one entrypoint | build/runtime | M–L | R7, R9 | Output layout |
| R9 | Trigger-kind abstraction | queues/schedules | M | R6 | No |
| R10 | Split `_primitives.py` | core | S | — | No |
| R11 | Reproducible, visible payloads | build | M | R7 | Runtime pins; SQLite files and `uv.lock` now ship; new `exclude` setting |
| R12 | Test infrastructure and coverage | tests | M | — | No |
| F1 | Structured representations (`shape`) | public API/openapi | M | R5, R4 | New feature |
| F2 | Structured error recovery (`recover_as`) | public API/openapi | M | R1, R4 | New feature |
| F3 | Build-time not-found page | request/build | M | R1 | New feature |
| F4 | Multipart form uploads (buffered) | request/openapi | M | R6 | New feature; new optional extra `chano[multipart]` |
