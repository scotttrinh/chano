# Representations

Routes declare the media types they can produce via stacked decorators, selecting one from `Accept` before the handler runs and rendering payloads through typed views.

## Declared Representations

Stacked decorators attach an ordered list of [[packages/chano/src/chano/representations.py#DeclaredRepresentation]] records to a route handler without wrapping the function at runtime.

- **Core decorators**: [[packages/chano/src/chano/representations.py#represent_json]] (applied bare for `application/json`), [[packages/chano/src/chano/representations.py#represent_html]] (`text/html`), and [[packages/chano/src/chano/representations.py#represent_markdown]] (`text/markdown`).
- **Extensible protocol**: [[packages/chano/src/chano/representations.py#representation]] builds a typed [[packages/chano/src/chano/representations.py#RepresentationFactory]] for any media type, and [[packages/chano/src/chano/representations.py#represent]] accepts one or more [[packages/chano/src/chano/representations.py#Representation]] objects.
- **Complete list and order**: [[packages/chano/src/chano/representations.py#declared_representations]] defaults undecorated handlers to `application/json` (except handlers annotated to return only raw [[packages/chano/src/chano/responses.py#Response]] subclasses, which opt out of selection). When decorated, the stack is the complete list in top-to-bottom preference order; duplicate media types on one handler raise `ValueError` at load time via [[packages/chano/src/chano/representations.py#_attach]].
- **Static typing**: [[packages/chano/src/chano/representations.py#RepresentDecorator]] ties each [[packages/chano/src/chano/representations.py#View]]'s first parameter to the handler's payload type across unions and stacked decorators without a bounded return type variable (which would silently weaken `ty`'s checks). [[packages/chano/src/chano/representations.py#Rendered]] uses two `__init__` overloads so `Rendered(content)` stays `Rendered[None]` and cannot satisfy `Rendered[SomeMeta]`.

## Views and Rendered

A [[packages/chano/src/chano/representations.py#View]] renders a handler's success payload into `str`, [[packages/chano/src/chano/representations.py#SupportsHtml]], or [[packages/chano/src/chano/representations.py#Rendered]].

- **Execution and shared cache**: [[packages/chano/src/chano/app.py#Chano#add_route]] compiles each view into an [[packages/chano/src/chano/params.py#Endpoint]] with `leading_params=1` and wraps it in [[packages/chano/src/chano/representations.py#BoundRepresentation]]. At runtime, [[packages/chano/src/chano/params.py#Endpoint#call_with]] invokes sync views via `asyncio.to_thread` and async views on the event loop, resolving `Request` and `Depends` parameters against the same per-request dependency cache used by guards and the handler.
- **Outcome preservation**: [[packages/chano/src/chano/representations.py#render_view_result]] keeps the outcome's status code, headers, and appended headers (such as `set-cookie`), merges `Rendered.headers` (stripping `content-type` and `content-length`, and combining `Vary` tokens), and leaves `str` output unescaped.
- **Opt-outs**: Bodyless outcomes (`1xx`, `204`, `304`, or `content is None` such as `SeeOther` and empty `Accepted()`) and raw [[packages/chano/src/chano/responses.py#Response]] returns skip views and are sent as-is.

## Pre-Handler Selection

[[packages/chano/src/chano/app.py#Chano#_endpoint_call]] selects a representation from `Accept` immediately after the method check, before guards, parameter decoding, or the handler run.

- **RFC 9110 matching**: [[packages/chano/src/chano/representations.py#select_representation]] scores each candidate via [[packages/chano/src/chano/representations.py#_accept_score]] (using RFC 9110 specificity `exact > type/* > */*` to pick each candidate's `q`), then selects the highest `q` and breaks ties by top-to-bottom stack order. Missing, empty, and `*/*` `Accept` headers select the top candidate.
- **Rejection and metadata**: When no candidate has `q > 0`, [[packages/chano/src/chano/status.py#NotAcceptable]] (`406`) is returned directly as JSON before guards, handlers, or `Boundary.recover` run. On success, `request.representation` on [[packages/chano/src/chano/requests.py#Request]] is populated with a [[packages/chano/src/chano/representations.py#SelectedRepresentation]] (`media_type` and `name`) visible to guards, recover hooks, and views.
- **`Vary: Accept`**: Routes with more than one representation call [[packages/chano/src/chano/representations.py#merge_vary]] in [[packages/chano/src/chano/app.py#Chano#_dispatch]] to add `Vary: Accept` to every response (including wrapper short-circuits, `405`, `406`, and failures).
