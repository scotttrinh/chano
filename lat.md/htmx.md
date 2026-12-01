# Chano HTMX

`chano-htmx` (`chano_htmx`) is a companion workspace package in [[packages/chano-htmx]] depending only on `chano` that layers HTMX 4 request metadata, `<hx-partial>` / OOB fragments, response headers, SSE helpers, layout rules, and HTML error recovery onto Chano's core.

## Request Metadata

[[packages/chano-htmx/src/chano_htmx/request.py#get_htmx]] extracts incoming HTMX 4 `HX-*` headers into a frozen [[packages/chano-htmx/src/chano_htmx/request.py#Htmx]] struct for use with `Depends(get_htmx)`.

- **Headers**: Reads `hx-request`, `hx-request-type` (`"partial"` or `"full"`), `hx-boosted`, `hx-history-restore-request`, `hx-target` (`tag#id` or `tag`), `hx-source` (`tag#id` or `tag`), and `hx-current-url`, exposing [[packages/chano-htmx/src/chano_htmx/request.py#Htmx#is_partial]] (false for non-HTMX, `full`, boosted, and history-restore requests) and [[packages/chano-htmx/src/chano_htmx/request.py#Htmx#targets]] (backed by [[packages/chano-htmx/src/chano_htmx/request.py#_targets_match]]).
- **Base path URLs**: Reads `request.base_path` if present or falls back to `scope["root_path"]`, normalizing trailing slashes so [[packages/chano-htmx/src/chano_htmx/request.py#Htmx#url]] prefixes paths cleanly when mounted under a `base_path`.

## Fragments, Headers, and SSE

[[packages/chano-htmx/src/chano_htmx/responses.py]] provides composable HTML fragments, HTMX 4 `<hx-partial>` and `hx-swap-oob` wrappers, fluent `HX-*` response headers, and SSE fragment helpers.

- **Fragments, Partials, and OOB**: [[packages/chano-htmx/src/chano_htmx/responses.py#Fragment]] joins parts via `__html__()`. [[packages/chano-htmx/src/chano_htmx/responses.py#Partial]] emits HTMX 4 `<hx-partial hx-target="..." hx-swap="...">` elements via [[packages/chano-htmx/src/chano_htmx/responses.py#_wrap_partial]]. [[packages/chano-htmx/src/chano_htmx/responses.py#OOB]] uses [[packages/chano-htmx/src/chano_htmx/responses.py#_wrap_oob]] (backed by [[packages/chano-htmx/src/chano_htmx/responses.py#_RootElementCounter]]) to inject `hx-swap-oob` directly onto single-root HTML elements or wrap text/multi-root markup in `<div hx-swap-oob="...">`.
- **Response headers**: [[packages/chano-htmx/src/chano_htmx/responses.py#HxHeaders]] is a fluent `dict[str, str]` builder (with `.build()` returning [[packages/chano-htmx/src/chano_htmx/responses.py#HxResponseHeaders]]) supporting `trigger` (HTMX 4's unified post-swap `HX-Trigger`, merging multiple/JSON payloads), `retarget`, `reswap`, `reselect`, `redirect`, `refresh`, `push_url`, `replace_url`, and `location`, alongside `hx_trigger`, `hx_redirect`, `hx_refresh`, `hx_retarget`, `hx_reswap`, and `hx_push_url`. Views return [[packages/chano/src/chano/representations.py#Rendered]] with `headers=HxHeaders()...`.
- **SSE fragments**: [[packages/chano-htmx/src/chano_htmx/responses.py#sse_fragment]] and [[packages/chano-htmx/src/chano_htmx/responses.py#sync_sse_fragment]] format already-rendered markup (`str` or [[packages/chano/src/chano/representations.py#SupportsHtml]]) into [[packages/chano/src/chano/responses.py#ServerSentEvent]] via [[packages/chano-htmx/src/chano_htmx/responses.py#_format_markup]], defaulting `event=None` for HTMX 4 `hx-sse` direct target swaps.

## Error Recovery

[[packages/chano-htmx/src/chano_htmx/errors.py#html_error_recover]] builds a Chano `Recover` hook (for [[packages/chano/src/chano/app.py#Boundary]]) that renders failures with an explicit view when `request.representation` is `text/html`.

- **Dispatch**: Checks `request.representation.media_type == "text/html"` and re-raises `exc` otherwise so Chano's default JSON error handling applies.
- **View execution**: Compiles the error view with [[packages/chano/src/chano/params.py#Endpoint]] (`leading_params=1`) so sync/async views, `Request`, and `Depends` work, then converts the result with [[packages/chano/src/chano/representations.py#render_view_result]] so [[packages/chano/src/chano/representations.py#Rendered]] headers and layout metadata work while preserving the failure's headers and status (or `validation_status` for [[packages/chano/src/chano/exceptions.py#RequestValidationError]]).
- **Load-time metadata check**: Attaches `__chano_error_view__` and `__chano_error_media_type__ = "text/html"` so [[packages/chano/src/chano/layouts.py#check_boundary_error_views]] verifies the error view's metadata against matching boundary layouts.

## Layout Rule

[[packages/chano-htmx/src/chano_htmx/layout.py#layout]] returns a core [[packages/chano/src/chano/layouts.py#Layout]] for `text/html` driven by HTMX 4 request headers.

It passes `on_slot` through and declares `vary` for `HX-Request`, `HX-Request-Type`, `HX-Boosted`, `HX-History-Restore-Request`, and `HX-Target` ([[packages/chano-htmx/src/chano_htmx/layout.py#_LAYOUT_VARY_HEADERS]]). Its matcher returns [[packages/chano/src/chano/layouts.py#LayoutMatch|`LayoutMatch.FULL`]] for non-HTMX, `HX-Request-Type: full`, boosted, and history-restore requests; `LayoutMatch.SLOT` for partial requests whose `HX-Target` matches `slot` (including `#id` against `tag#id`); and `LayoutMatch.PARTIAL` for all other partial requests.
