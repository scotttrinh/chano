# Chano HTMX

`chano-htmx` (`chano_htmx`) is a companion workspace package in [[packages/chano-htmx]] that layers HTMX 4 request metadata, HTML outcomes, `<hx-partial>` / OOB fragments, type-based rendering, content negotiation, and nested layouts onto Chano's core.

## Request Metadata

[[packages/chano-htmx/src/chano_htmx/request.py#get_htmx]] extracts incoming HTMX 4 `HX-*` headers into a frozen [[packages/chano-htmx/src/chano_htmx/request.py#Htmx]] struct for use with `Depends(get_htmx)`.

- **Headers**: Reads `hx-request`, `hx-request-type` (`"partial"` or `"full"`), `hx-boosted`, `hx-history-restore-request`, `hx-target` (`tag#id` or `tag`), `hx-source` (`tag#id` or `tag`), and `hx-current-url`, exposing [[packages/chano-htmx/src/chano_htmx/request.py#Htmx#is_partial]] and [[packages/chano-htmx/src/chano_htmx/request.py#Htmx#targets]] (backed by [[packages/chano-htmx/src/chano_htmx/request.py#_targets_match]]).
- **Base path URLs**: Reads `request.base_path` if present or falls back to `scope["root_path"]`, normalizing trailing slashes so [[packages/chano-htmx/src/chano_htmx/request.py#Htmx#url]] prefixes paths cleanly when mounted under a `base_path`.

## HTML Outcomes, Fragments, and Headers

[[packages/chano-htmx/src/chano_htmx/responses.py]] provides HTML-typed outcomes, composable fragments, HTMX 4 `<hx-partial>` and `hx-swap-oob` wrappers, fluent `HX-*` response headers, and SSE fragment helpers.

- **HTML outcomes**: [[packages/chano-htmx/src/chano_htmx/responses.py#HTMLOutcome]] subclasses [[packages/chano/src/chano/responses.py#Outcome]] with `media_type = "text/html"` and renders [[packages/chano/src/chano/responses.py#HTMLResponse]] via [[packages/chano-htmx/src/chano_htmx/responses.py#_render_html]] (honoring [[packages/chano-htmx/src/chano_htmx/responses.py#SupportsHtml|`__html__()`]] and HTML-escaping plain strings/values). Named outcomes are [[packages/chano-htmx/src/chano_htmx/responses.py#Ok]] (`200`), [[packages/chano-htmx/src/chano_htmx/responses.py#Created]] (`201`), and [[packages/chano-htmx/src/chano_htmx/responses.py#Accepted]] (`202`, defaulting content to `None`).
- **Fragments, Partials, and OOB**: [[packages/chano-htmx/src/chano_htmx/responses.py#Fragment]] joins parts via `__html__()`. [[packages/chano-htmx/src/chano_htmx/responses.py#Partial]] emits HTMX 4 `<hx-partial hx-target="..." hx-swap="...">` elements via [[packages/chano-htmx/src/chano_htmx/responses.py#_wrap_partial]]. [[packages/chano-htmx/src/chano_htmx/responses.py#OOB]] uses [[packages/chano-htmx/src/chano_htmx/responses.py#_wrap_oob]] (backed by [[packages/chano-htmx/src/chano_htmx/responses.py#_RootElementCounter]]) to inject `hx-swap-oob` directly onto single-root HTML elements or wrap text/multi-root markup in `<div hx-swap-oob="...">`.
- **Response headers**: [[packages/chano-htmx/src/chano_htmx/responses.py#HxHeaders]] is a fluent `dict[str, str]` builder (with `.build()` returning [[packages/chano-htmx/src/chano_htmx/responses.py#HxResponseHeaders]]) supporting `trigger` (HTMX 4's unified post-swap `HX-Trigger`, merging multiple/JSON payloads), `retarget`, `reswap`, `reselect`, `redirect`, `refresh`, `push_url`, `replace_url`, and `location`, alongside `hx_trigger`, `hx_redirect`, `hx_refresh`, `hx_retarget`, `hx_reswap`, and `hx_push_url`.
- **SSE fragments**: [[packages/chano-htmx/src/chano_htmx/responses.py#sse_fragment]] (async-first) and [[packages/chano-htmx/src/chano_htmx/responses.py#sync_sse_fragment]] format HTML markup or values rendered by a [[packages/chano-htmx/src/chano_htmx/responses.py#RendererProtocol]] into [[packages/chano/src/chano/responses.py#ServerSentEvent]], defaulting `event=None` for HTMX 4 `hx-sse` direct target swaps. `sync_sse_fragment` closes and rejects awaitable renderer results with `TypeError`.

## Renderer Registry

[[packages/chano-htmx/src/chano_htmx/renderer.py#HtmxRenderer]] maps Python types and generic origins to sync or async template functions while safely escaping fallback values.

- **Lookup order**: [[packages/chano-htmx/src/chano_htmx/renderer.py#HtmxRenderer#_lookup]] checks `__orig_class__` (specialized generics), then walks `type(value).__mro__` against `_registry` and `_origin_registry` so base-class registrations (such as `Failure`) match subclasses.
- **Rendering**: [[packages/chano-htmx/src/chano_htmx/renderer.py#HtmxRenderer#render]] awaits async renderers, recursively renders `Fragment`, `Partial`, and `OOB` trees, invokes `__html__()` (awaiting if needed), and escapes plain values with `html.escape(..., quote=True)`. [[packages/chano-htmx/src/chano_htmx/renderer.py#HtmxRenderer#render_response]] wraps the rendered string in [[packages/chano/src/chano/responses.py#HTMLResponse]].

## Content Negotiation and Error Recovery

[[packages/chano-htmx/src/chano_htmx/negotiate.py]] implements Chano `Negotiate` and `Recover` hooks (for [[packages/chano/src/chano/app.py#Chano]] and [[packages/chano/src/chano/app.py#Boundary]]) for HTMX 4, full-page HTML, and JSON API clients.

- **Negotiation**: [[packages/chano-htmx/src/chano_htmx/negotiate.py#negotiate]] passes through `HTMLOutcome`, bodyless or `content=None` outcomes (`1xx`, `204`, `303`, `304`, `Accepted()`), and non-`Outcome` `Response` objects, merges `Vary` headers via [[packages/chano-htmx/src/chano_htmx/negotiate.py#_merge_vary]] (`HX-Request, Accept`, plus `HX-Request-Type, HX-Boosted, HX-History-Restore-Request` when `layout` is configured), renders HTML for `HX-Request: true` (applying `layout` when `HX-Request-Type: full`, `HX-Boosted: true`, or `HX-History-Restore-Request: true`) or when `Accept` prefers `text/html` over `application/json` by effective quality (applying `layout`), returns `JSONResponse` when `Accept` is absent or allows JSON, and raises [[packages/chano/src/chano/status.py#NotAcceptable]] (`406`) otherwise.
- **Error recovery**: [[packages/chano-htmx/src/chano_htmx/negotiate.py#html_error_recover]] checks `HX-Request: true` or [[packages/chano-htmx/src/chano_htmx/negotiate.py#_prefers_html]], re-raising `exc` for JSON/non-HTML callers so Chano's default error mapping runs. For HTML/HTMX callers it renders `exc` (if registered), `exc.content` (for `RequestValidationError` or custom models), or `exc.content.detail` (for unregistered `ErrorDetail`), returning `HTMLResponse` with `Vary: HX-Request, Accept` and configurable `validation_status` (swapped by default in HTMX 4).

## Nested Layouts

[[packages/chano-htmx/src/chano_htmx/layout.py#layout]] builds a `Wrap` middleware (for [[packages/chano/src/chano/app.py#Boundary]]) that wraps HTML responses while respecting HTMX 4 partial and full requests.

[[packages/chano-htmx/src/chano_htmx/layout.py#_is_html_response]] skips streaming responses, bodyless statuses (`1xx`, `204`, `304`), responses with `HX-Redirect`/`HX-Location`, and non-`text/html` responses. For all HTML responses (including early partial/stop returns), `layout` merges `HX-Request`, `HX-Request-Type`, `HX-Boosted`, `HX-History-Restore-Request`, and `HX-Target` into `Vary`. Direct requests, `HX-Request-Type: full`, `HX-Boosted: true`, and `HX-History-Restore-Request: true` requests are always wrapped; partial `HX-Request: true` requests are wrapped only when `HX-Target` matches `target` (matching either `#id` or `tag#id` via [[packages/chano-htmx/src/chano_htmx/request.py#_targets_match]]), which sets [[packages/chano-htmx/src/chano_htmx/layout.py#_LAYOUT_STOP_KEY]] on `request.scope` so outer ancestor layouts pass the response through untouched.
