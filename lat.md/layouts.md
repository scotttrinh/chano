# Layouts

Core nested layouts wrap rendered representations in outer documents after the view runs, with typed view-to-layout metadata and slot updates.

## Layout Model

[[packages/chano/src/chano/layouts.py#Layout]] pairs a wrapper function `fn(content, ...)` with a target `media_type` (default `"text/html"`), a `match(request)` rule, an optional `on_slot(...)` callable, and `vary` header names.

- **Boundary collection**: [[packages/chano/src/chano/app.py#Boundary]] accepts `layouts` alongside `guards`, `recover`, `wrap`, and `cross_origin`. [[packages/chano/src/chano/app.py#Chano#add_route]] collects layouts root to leaf across a route's ancestor boundaries and compiles each via [[packages/chano/src/chano/layouts.py#bind_layout]] into a [[packages/chano/src/chano/layouts.py#BoundLayout]].
- **Pipeline step 8**: [[packages/chano/src/chano/app.py#Chano#_render_view_and_layouts]] extracts view output via [[packages/chano/src/chano/representations.py#extract_view_result]] and invokes [[packages/chano/src/chano/layouts.py#apply_layouts]] directly on the rendered text without `Boundary.wrap`, request-scope flags, or re-decoding response bytes. JSON, bodyless outcomes, and raw [[packages/chano/src/chano/responses.py#Response]] returns are never wrapped.
- **Sync, async, and shared cache**: [[packages/chano/src/chano/layouts.py#_CompiledLayoutFn]] supports sync and async `fn` and `on_slot` callables returning `str` or [[packages/chano/src/chano/representations.py#SupportsHtml]], resolving [[packages/chano/src/chano/requests.py#Request]] and [[packages/chano/src/chano/params.py#Depends]] against the request's shared per-request dependency cache.

## Matching, Slot Updates, and Vary

Only layouts whose `media_type` matches the response's media type participate; every matching layout's `match(request)` is evaluated root to leaf before any layout runs.

- **Match matrix**: [[packages/chano/src/chano/layouts.py#LayoutMatch]] has three values: `FULL` (default from [[packages/chano/src/chano/layouts.py#_default_match]]), `SLOT`, and `PARTIAL`. If all matching layouts return `FULL`, every one applies innermost first; if any returns `SLOT`, only layouts strictly inside the innermost `SLOT` layout apply (innermost first) and that `SLOT` layout's `on_slot(...)` output is appended after the content; otherwise none apply. On cached routes (`prerender = True` or `revalidate`), [[packages/chano/src/chano/layouts.py#apply_layouts]] runs with `force_full=True` so `match` is bypassed, every matching layout renders `FULL`, and no layout `Vary` headers are emitted.
- **`Vary` headers**: When any matching layout supplies a non-default `match` ([[packages/chano/src/chano/layouts.py#Layout#has_custom_match]]), [[packages/chano/src/chano/representations.py#merge_vary]] merges all matching layouts' `vary` header names into the response's `Vary` header regardless of whether `FULL`, `SLOT`, or `PARTIAL` won.
- **Recover responses**: Responses produced by [[packages/chano/src/chano/app.py#Boundary]] `recover` hooks run through [[packages/chano/src/chano/layouts.py#apply_layouts_to_response]], applying the same media-type, `match`, `on_slot`, and `Vary` rules to string-backed responses (including [[packages/chano/src/chano/responses.py#HTMLResponse]] and [[packages/chano/src/chano/representations.py#render_view_result]] with `_rendered_body` / `_rendered_meta`) while preserving status, headers, and cookies, and leaving bytes-backed [[packages/chano/src/chano/responses.py#Response]] untouched without re-decoding.

## Metadata and Load-Time Check

Views pass typed metadata to layouts via [[packages/chano/src/chano/representations.py#Rendered]] (`Rendered(content, meta=...)`), and Chano verifies required metadata contracts when routes load.

- **Parameter binding**: Any parameter on `fn` (after `content`) or `on_slot` that is neither [[packages/chano/src/chano/requests.py#Request]] nor a [[packages/chano/src/chano/params.py#Depends]] default is a metadata parameter. Without a default it is required; with a default (such as `meta: PageMeta | None = None`) it receives compatible `Rendered.meta` or falls back to its default.
- **Load-time check**: [[packages/chano/src/chano/routing.py#_add_route]] runs [[packages/chano/src/chano/layouts.py#check_route_layouts]] on each handler's matching representation views and [[packages/chano/src/chano/layouts.py#check_boundary_error_views]] on any error view attached to a recover hook via `__chano_error_view__`. Using [[packages/chano/src/chano/layouts.py#view_meta_types]] and [[packages/chano/src/chano/layouts.py#required_meta]], both `fn` and `on_slot` requirements must be satisfied by the view's return annotation (`Rendered[ThatType]`), raising `TypeError` naming the route, view, and layout function on unannotated, bare, `Rendered[None]`, or mixed-union views.
