# Representations, Forms, and HTMX for Chano (`chano` Core + `chano-htmx`)

**Date:** 2026-11-29
**Status:** Agreed design. It replaces the first implementation (jj change `vrysyslw`), which shipped a post-handler `negotiate` hook, a type-dispatched `HtmxRenderer`, and `layout()` middleware. The build order is in [htmx-plan.md](htmx-plan.md).

**Compatibility:** None. `chano` and `chano-htmx` are unreleased, so everything this spec replaces is deleted outright, with no deprecations or shims.

## Goal

A Chano application is a set of capabilities with several interfaces: an HTMX web app, a JSON API for mobile and scripts, Markdown for agents and CLIs. A route handler is the capability. It returns typed data and knows nothing about presentation. Each route declares the representations it can produce, and the router picks one from the request's `Accept` header before the handler runs.

`chano` core stays dependency-free (`msgspec` only) and HTMX-agnostic. `chano-htmx` adds HTMX 4 request metadata, fragment helpers, response headers, and an HTMX-aware layout rule.

## Non-goals

- **MCP and CLI projections.** They are other projections of the same typed handlers, like OpenAPI, not `Accept` variants of a URL. The constraint this spec keeps for them: handlers stay free of presentation.
- **Multipart bodies and file uploads.** A follow-up. Section 1.3 defines the interface it will plug into.
- **HTMX below version 4.**
- **More than one representation on a cached route**, whether by framework-mediated extension URLs (`/status.json`) or by edge-resolved cache variants. Section 1.6 gives the rule and the do-it-yourself recipe.
- **Cross-instance SSE fan-out.** Section 2.5 states the limit.

---

## 1. `chano` Core

### 1.1 Declared representations

```python
# app/_console/incidents/route.py
from chano import represent_html, represent_json, represent_markdown
from chano.status import OK, NotFound

@represent_html(incidents_page)
@represent_json
@represent_markdown(incidents_md)
async def GET(q: str = "") -> OK[IncidentList] | NotFound: ...
```

- Representations are decorators that stack. Each attaches one representation to the handler and returns the function unchanged at runtime.
- Core provides three:
  - `represent_json`, applied bare, for `application/json`. It serialises the payload as today.
  - `represent_html(view)` for `text/html`.
  - `represent_markdown(view)` for `text/markdown`.
- **The stack is the complete list.** A handler with no decorators produces `application/json` only. A handler with decorators produces exactly what is stacked, so a route that wants HTML and JSON lists both.
- **Order is preference order.** The top decorator is first; it wins ties in selection (section 1.2).
- Two decorators for the same media type on one handler are a load-time error.

**Protocol for other packages.** Both forms keep the static check when defined outside core:

```python
represent_csv = representation("text/csv")          # a named decorator

@represent_csv(incidents_csv)
async def GET() -> OK[IncidentList] | NotFound: ...

@represent(Representation("text/csv", incidents_csv))   # the object form
```

- `representation(media_type)` returns a decorator factory. `represent_html` and `represent_markdown` are defined with it.
- `Representation[T](media_type, view)` with `represent(*representations)` is the lower-level form, for one-off or computed cases.

**Views.** A view is a function of the handler's success payload: `view(payload, ...) -> str | SupportsHtml | Rendered`.

- It may be sync or async.
- Parameters after the payload are resolved like handler parameters: `Request`, and `Depends(...)` defaults. They share the handler's per-request dependency cache, so a dependency the handler already resolved is not run again. This is how an HTML view reads `Htmx` or loads data that only the HTML interface needs.
- A `str` returned by a view is the finished body. Core does not escape it; escaping belongs to the template library.
- `Rendered[M](content, *, meta=None, headers=None)` lets a view add response headers, such as `HX-Trigger`, and typed metadata for layouts (section 1.5). `Rendered(content)` is `Rendered[None]`.
- The outcome's status code and headers are kept. A view only replaces the body and `Content-Type`.
- Bodyless outcomes (`NoContent`, `SeeOther`, `NotModified`, `Accepted()` with no content) skip views.
- A handler that returns a raw `Response` (streaming, SSE, files) opts out of representation for that response. Core sends it as is and does not check it against `Accept`.

**Static checking.** `ty` ties each view's first parameter to the handler's payload type. Spikes against `ty 0.0.104` confirmed it for stacks of two and three in any order, for union returns (`OK[T] | NotFound`, `OK[T] | Created[T] | BadRequest`, unions with bodyless outcomes), for sync and async handlers, for sync and async views, for views with extra parameters, and for decorators defined in another module. A mismatch is reported on the line of the offending decorator. The limits:

- The decorated handler's static return type is widened to "an outcome of `T`, a bodyless outcome, or a failure". The handler body is still checked against its own annotation, and OpenAPI reads the exact annotation at runtime. Only code that calls a handler directly sees the wider type.
- Preserving the exact return type with a bounded type variable makes `ty` accept mismatched views silently. The decorator signature must stay as the spike wrote it, and a negative typing test pins it.
- The diagnostic is a generic "no matching overload". `chano build` and `chano dev` repeat the check at load time with a message that names the view, its parameter type, and the handler's payload type.
- Two views that disagree with each other are caught through the handler's return type. A handler typed `OK[Any]` gives that check up.
- `Rendered.__init__` uses two overloads (no metadata, or metadata of type `M`). With a single signature and a default, `ty` accepts a view annotated `-> Rendered[PageMeta]` that returns no metadata.

### 1.2 Selection before the handler

The request pipeline for a matched route is:

1. Method check (`405`).
2. Cross-origin check (section 1.4, `403`).
3. Representation selection (`406`).
4. Guards.
5. Parameter and body decoding (`415`, `422`).
6. Handler.
7. View for the selected representation.
8. Layouts for that media type (section 1.5).

Selection rules:

- The candidates are the route's representations in stack order, top decorator first.
- `Accept` is parsed with q-values and RFC 9110 specificity. The candidate with the highest q wins; ties go to server order.
- A missing or empty `Accept` is treated as `*/*`. Both therefore select the first candidate.
- If no candidate has `q > 0`, the response is `406 NotAcceptable` with a JSON error body, and the handler never runs.
- The selection is available as `request.representation` (media type and name) to guards, recover hooks, and views.
- A route with more than one representation adds `Vary: Accept` to every response.

Fragment versus full document is not negotiation. Both are `text/html`; layouts decide (section 1.5).

**Failures.** A `Failure` returned or raised after selection flows through `Boundary.recover` as today. Recover hooks read `request.representation` to choose a format. With no matching hook, the failure is JSON.

**Removed:** the `Negotiate` type, `Boundary.negotiate`, `Chano(negotiate=...)`, and the post-handler `Accept` check.

### 1.3 Request bodies as a decoder registry

Request bodies mirror representations: a route accepts the media types it has decoders for.

- `BodyDecoder` is a protocol with a `media_type` and an async `decode(request, annotation)`. A decoder receives the request, not pre-read bytes. `Request.stream()` already exists, so a streaming multipart decoder needs no new interface.
- Core registers two decoders: `application/json` and `application/x-www-form-urlencoded`. More are registered on the app with `Chano(body_decoders=[...])`.
- `Body(media_types=...)` restricts a parameter to a subset.
- `415 UnsupportedMediaType` is returned when the request's `Content-Type` has no decoder allowed for that parameter.
- A non-empty body with no `Content-Type` is `415`. It is no longer read as JSON. An empty body with no `Content-Type` is a missing body.
- The OpenAPI `requestBody.content` map lists the decoders allowed for the parameter.

**Form coercion contract** (urlencoded, and multipart later):

- Fields annotated as a sequence receive every value; scalar fields receive the last value.
- Values convert with `msgspec.convert(..., strict=False)`, so `"42"` becomes `int`.
- For `bool` fields, `"on"`, `"true"`, and `"1"` are true, and an absent field is false.
- An empty string for an optional non-string field is `None`. For a string field it stays `""`.
- Forms are flat. Nested structs are not decoded from forms.

### 1.4 Cross-origin protection

Form bodies do not trigger a CORS preflight, so accepting them makes cookie-authenticated endpoints reachable from other sites. Core rejects those requests by default.

- The check applies to `POST`, `PUT`, `PATCH`, and `DELETE`.
- If `Sec-Fetch-Site` is present, the request passes when it is `same-origin` or `none`.
- Otherwise, if `Origin` is present, the request passes when its host matches `Host`.
- If neither header is present, the request passes. Browsers send them; mobile apps, CLIs, and server-to-server callers do not.
- A rejected request is `403 Forbidden`.
- `Chano(cross_origin=CrossOrigin(trusted_origins=(...)))` lists extra origins. `Boundary(cross_origin=...)` overrides it for a folder, and `CrossOrigin.allow_all()` turns the check off there (for webhooks, for example).

The check is stateless and needs no tokens.

### 1.5 Layouts

A layout wraps a rendered representation in an outer document. Core owns the mechanism and knows nothing about HTMX.

```python
# app/_console/boundary.py
boundary = Boundary(
    guards=(require_console_auth,),
    layouts=(layout(console_shell, slot="#console-main", on_slot=console_updates),),   # chano_htmx.layout
)
```

- `Layout(fn, *, media_type="text/html", match=..., on_slot=None, vary=())` is a core type. `Boundary(layouts=...)` holds them; core collects them root to leaf.
- `fn(content, ...)` returns the wrapped body. Parameters after `content` are resolved like view parameters (`Request`, `Depends`, sharing the request's dependency cache).
- Only layouts whose `media_type` equals the selected representation's are considered.
- `match(request)` returns one of three values:
  - `FULL`: the client wants a complete document.
  - `SLOT`: the client already has this layout and is replacing its slot.
  - `PARTIAL`: the client wants a partial, and it is not this layout's slot.
- Core evaluates `match` on every layout first, then applies them:
  - All `FULL`: apply every layout, innermost first.
  - Any `SLOT`: apply only the layouts inside the innermost one that returned `SLOT`. That layout and everything outside it are skipped.
  - Otherwise: apply none; the bare view output is the response.
- The default `match` returns `FULL`.
- When any layout has a non-default `match`, core adds the request headers the layouts declare (`Layout.vary`) to `Vary`.
- A response produced by a recover hook goes through the same rule: its media type and the `match` results decide which layouts apply.

There is one layout mechanism. `Boundary.wrap` remains for general middleware and is no longer used for layouts.

**Metadata from view to layout.** A view passes typed metadata, such as a title or the active navigation item, by returning `Rendered(content, meta=PageMeta(...))`.

- The application defines the metadata type. Core ships none.
- There is one metadata object per response.
- A layout function asks for it by type: a parameter annotated with the metadata's type receives the object.
- A parameter with no default makes the metadata required. A parameter such as `meta: PageMeta | None = None` makes it optional.
- The link between a view and its layouts runs through the folder tree, which a type checker cannot see, so it is checked when routes load. For each route and each `text/html` view, every layout in the chain that requires a metadata type must be satisfied by the view's return annotation, which must then be exactly `Rendered[ThatType]`. A view with no return annotation, or one that can return bare markup, fails the check. The error names the route, the view, and the layout function.
- Inside the view, `ty` checks that the returned `Rendered` carries metadata of the annotated type.
- Error views passed to recover hooks follow the same rule.

**Out-of-band updates when a slot is replaced.** When layouts are skipped, the parts of the page outside the slot still need to change: the title, the active navigation item.

- `on_slot(...)` is an optional second function on a layout. It takes the same kinds of parameters as `fn`, without `content`, and returns markup.
- It runs only for the innermost layout whose `match` returned `SLOT`. Its output is appended to the response body.
- It is not run for `FULL` (the layout itself renders those parts) or when no slot matched.
- Its metadata requirements are part of the load-time check above.

### 1.6 Caching: one representation per cached route

Vercel's cache keys on the URL. `prerender = True` writes one static file per path. `revalidate = N` caches one function response per URL; the documented prerender config has `allowQuery` and no header-based key.

- A route with `prerender` or `revalidate` must have exactly one representation: no decorators (JSON), or a single decorator. Anything else is a build error that names the route and its representations.
- The build requests that one representation explicitly when prerendering.
- A cached route is not checked against `Accept` in production, because the cache answers before any code runs. Layouts on a cached route always render the full document.
- All references to `allowHeader` are removed from warnings and docstrings.
- Two build outputs that claim the same path are a build error. Today a prerendered JSON `/report` (written to `static/report.json`) and a route at `app/report_json/` with `Boundary(segment="report.json")` both build silently.
- A prerendered route whose path already ends in the right extension is written without doubling it (`status.json`, not `status.json.json`).

**Several formats for cached content** are sibling routes that share a capability function:

```text
app/status/route.py          @represent_html(status_page); revalidate = 60
app/status_json/boundary.py  Boundary(segment="status.json")
app/status_json/route.py     JSON only; revalidate = 60
```

- Dotted URL segments use `Boundary(segment="status.json")` in a valid identifier directory (`status_json/`), producing `status.json.func` with its prerender config. It was not deployed, so how Vercel serves a function with that name is unverified.
- A dynamic segment cannot carry a suffix (partial-segment templates like `"{item_id}.json"` are rejected). For dynamic routes the sibling is a child folder, `app/items/item_id_/json/route.py`.
- This is a guide recipe, not a framework feature, so a framework-level answer can still be added later.

### 1.7 Asset manifest for `static_url`

`public/` is served from the CDN and is not in function bundles, so `static_url` cannot hash files at runtime in production.

- After the `[[tool.chano.assets]]` build hooks run, `chano build` writes a `{path: hash}` manifest for `public/` into every function bundle.
- `static_url(path)` reads the manifest when one is present. A path missing from the manifest raises.
- With no manifest (dev and tests), `static_url` hashes the file on disk, and caches the result by modification time.
- Prerendered pages and function-rendered pages therefore emit the same URLs.

### 1.8 Opt-in function bundling

By default each `route.py` is one function. A boundary can bundle its routes into one.

```python
# app/_console/boundary.py
boundary = Boundary(bundle=Bundle(max_duration=30, memory=1024))   # or bundle=True
```

- Every route at or below the folder deploys as one function.
- The nearest enclosing `bundle` wins, so an inner boundary splits its sub-tree into its own function.
- `Bundle(max_duration=, memory=, regions=)` carries the function config for the bundle.
- A route inside a bundle that sets `max_duration`, `memory`, or `regions` at module level is a build error. The message names the two fixes: move the setting to `Bundle(...)`, or set `isolate = True`.
- `isolate = True` in `route.py` deploys that route as its own function with its own module-level config.
- A route with `revalidate` is always its own function, because ISR config attaches to a function. A route with `prerender = True` and no other methods needs no function.
- Queue, schedule, and workflow functions are never bundled.
- The bundle's import trace is the union of its routes' traces. Every member route gets an explicit rewrite to the bundle function.
- `chano build` prints the route-to-function map.

Bundling trades fewer cold starts for a larger bundle, shared limits, and one failing import affecting every route in the bundle.

### 1.9 OpenAPI

- `responses[status].content` lists every representation in the route's stack. JSON carries the payload schema; view representations carry `{"type": "string"}`.
- `Outcome.media_type` support stays for outcomes with a fixed non-JSON media type.
- `requestBody.content` comes from the decoder registry (section 1.3).

### 1.10 Kept from the first implementation

- `NotAcceptable` (`406`) and `UnsupportedMediaType` (`415`).
- `[[tool.chano.assets]]` build and dev hooks.
- `prerender = True` and `revalidate` with `bypass_token`, under the rule in section 1.6.

---

## 2. `chano-htmx` (HTMX 4)

`chano-htmx` depends only on `chano`. Routes import the views they use, so the import tracer bundles a route's own templates and no others.

### 2.1 Request metadata

`Htmx` is a frozen struct injected with `Depends(get_htmx)`, in handlers, views, guards, and layouts:

- `request`, `request_type` (`"partial"` or `"full"`), `boosted`, `history_restore`, `target`, `source`, `current_url`.
- `is_partial`: true for a targeted swap; false for `HX-Request-Type: full`, boosted, and history-restore requests.
- `targets(selector)`: matches `HX-Target` (`tag#id` or `tag`) against `#id` or an exact value.
- `url(path)`: prefixes `base_path`.

Handlers should not need `Htmx`. A handler that branches on `hx.request` is a sign that the logic belongs in the HTML view.

### 2.2 Fragments and headers

- `Fragment(*parts)`, `Partial(content, *, target, id, swap)` for `<hx-partial>`, and `OOB(content, *, swap, target)` for `hx-swap-oob`.
- `HxHeaders`, the fluent `dict[str, str]` builder, and `HxResponseHeaders`. Views return `Rendered(fragment, headers=HxHeaders().trigger(...))`.
- `sse_fragment(data, *, event, id, retry)` and `sync_sse_fragment(...)` format already-rendered markup as a `ServerSentEvent`.

### 2.3 Layout rule

`layout(fn, *, slot=None, on_slot=None)` returns a core `Layout` for `text/html` whose `match` reads HTMX 4 headers:

- `FULL` when the request is not an HTMX request, or is `HX-Request-Type: full`, boosted, or history-restore.
- `SLOT` when it is a partial request and `HX-Target` matches `slot`.
- `PARTIAL` otherwise.

`slot` is the element inside the layout that receives content, such as `#console-main`. A partial request targeting the slot gets the content without this layout or any outer one, followed by the output of `on_slot`.

`on_slot` typically returns a `<title>` element, which htmx applies to the document, and `Partial` or `OOB` fragments for elements outside the slot.

### 2.4 Error rendering

`html_error_recover(view, *, validation_status=422)` returns a `Recover` hook. When `request.representation` is `text/html`, it renders the failure with `view(failure, ...)`; otherwise it re-raises so the JSON default applies. The view is an explicit function; there is no registry.

### 2.5 SSE limit

A function instance holds its own memory. A broadcast kept in one instance does not reach clients connected to another, and connections end at the function's duration limit. Applications that push updates need external pub/sub. The guide says so, and the example demonstrates the pattern only for local development.

### 2.6 Removed

- `HtmxRenderer` and `RendererProtocol`.
- `negotiate()`.
- `HTMLOutcome`, `Ok`, `Created`, `Accepted`. An HTML-only route is a handler with `@represent_html(view)` alone.
- The `layout(fn, target=...)` middleware and its request-scope flag.
- The `renderer=` parameter of the SSE helpers.
- Any HTMX 2 header handling.

---

## 3. Testing

- **Typing fixtures** (`packages/chano/tests/typing`): the positive and negative cases from the three spikes (stacking, third-party decorators, `Rendered` metadata), including the negative case that fails if the decorator signature gains a bounded return type variable.
- **Core:** selection (q-values, ties by stack order, missing `Accept`, `406` before the handler with no side effect), views with dependencies, `Rendered` headers and metadata, the decoder registry and `415` cases, the form coercion contract, cross-origin rules, the layout `match` matrix, `on_slot`, the metadata load-time check, and OpenAPI content maps.
- **Build:** the cached-route build error, the path-collision build error, the sibling-route recipe (`status` and `status.json`), the asset manifest in bundles, bundle planning (nesting, `isolate`, config conflict error, rewrites, route-to-function map).
- **`chano-htmx`:** `Htmx` parsing, fragments and headers, the `layout` rule, `html_error_recover`.
- **Example:** `examples/htmx-incidents` ported to this design, with no handler reading `hx.request`.
- **Static checks:** `uv run ty check`, `uv run ruff check .`, `uv run ruff format --check packages examples apps/site/build.py`, `lat check`.
