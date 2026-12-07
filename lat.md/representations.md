# Representations and layouts

A representation chooses how to encode the handler’s result; a layout chooses how much of the surrounding page to send. The core owns both decisions. The HTMX package supplies an HTML layout policy, not a second router.

## Select before calling the handler

[[packages/chano/src/chano/representations.py#declared_representations|Undecorated handlers]] offer JSON unless their success annotation is raw-response-only. Explicit declarations replace that default: a route offering HTML and JSON must declare both.

A [[packages/chano/src/chano/representations.py#Representation|representation]] pairs a media type with either a view or a shape and is itself a handler decorator. [[packages/chano/src/chano/representations.py#representation|Factories]] let apps reuse a media type across views. Stack decorators to offer multiple formats, with the most preferred at the top.

[[packages/chano/src/chano/representations.py#select_representation|Negotiation]] uses the most specific matching `Accept` range for each candidate, then quality and declaration order. Media parameters must match; a requested `charset` is compatible when the candidate has no charset of its own, but cannot override a conflicting one.

If nothing matches, Chano sends 406 before guards, body decoding, or handler side effects. Only a return annotation that explicitly includes a raw `Response` type allows the handler to run on a mismatch. A raw result then bypasses rendering; a value still requires an acceptable representation. Missing annotations, `Any`, and `object` do not opt out.

[[packages/chano/src/chano/app.py#Chano#_render_representation|The selected view]] receives the successful payload and can use request dependencies. It changes the body, not the outcome’s status. A [[packages/chano/src/chano/representations.py#Rendered|rendered result]] can add headers and typed metadata for layouts. [[packages/chano/src/chano/representations.py#check_route_representations|Registration]] checks compatibility between handler payloads and their representations; [[packages/chano/src/chano/layouts.py#check_route_layouts|layout checks]] validate view metadata against ancestor layouts. Failures, bodyless outcomes and raw responses do not pass through success views. Negotiating routes [[packages/chano/src/chano/representations.py#merge_vary|merge `Accept` into `Vary`]] even with a single media type, because the same URL can return either that representation or 406.

## Structured response bodies

A [[packages/chano/src/chano/representations.py#Shape|shape]] transforms the successful payload into JSON data. It shares request dependencies with the handler but never invokes layouts.

Markup and raw response annotations are invalid on shapes. A shape returning `str` encodes a JSON string; a view returning `str` sends pre-rendered text. A returned failure enters recovery, and bodyless outcomes bypass the shape.

[[packages/chano/src/chano/representations.py#BoundRepresentation#serialized_type|OpenAPI’s wire type]] comes from the shape’s return annotation, with generic variables bound to the handler’s payload type. [[packages/chano/src/chano/representations.py#GenericRepresentation|The generic decorator base]] lets reusable envelopes bind the payload at decoration time so stacked views stay type-checked.

## Full document or fragment

[[packages/chano/src/chano/layouts.py#apply_layouts|Core layout composition]] considers ancestors of the selected media type. For a full document it wraps inside out.

A slot target keeps only the wrappers inside the innermost matching slot, then appends that slot’s optional update. A partial match without a slot sends the view alone. Layouts declare which headers can change that decision so caches can distinguish the results.

[[packages/chano-htmx/src/chano_htmx/layout.py#layout|The HTMX layout]] treats normal navigation, boosted requests, explicit full requests, and history restoration as full pages. For a partial swap it compares `HX-Target` to the slot. The [[examples/htmx-incidents/app/_console/boundary.py#boundary|Pulse console boundary]] uses this to replace the main panel while updating the surrounding navigation without resending the shell.

[[packages/chano-htmx/src/chano_htmx/responses.py#HxHeaders|HX response headers]] direct client actions; [[packages/chano-htmx/src/chano_htmx/responses.py#OOB|out-of-band swaps]] update another element and [[packages/chano-htmx/src/chano_htmx/responses.py#sse_fragment|event fragments]] send HTML over SSE. [[packages/chano-htmx/src/chano_htmx/errors.py#html_error_recover|HTML error recovery]] uses the same request-scoped dependencies as the handler and renders failures only when HTML was selected. If a recovered page’s layout fails, recovery handles the new exception without retrying the broken layout.

## One cached URL, one representation

[[packages/chano/src/chano/build.py#_check_cached_representations|Prerender and revalidation]] allow at most one GET/HEAD representation and require the two methods to agree. Cached GET/HEAD renders force full layouts rather than storing a request-specific fragment.

[[packages/chano/src/chano/routing.py#_add_route|Deployed cached endpoints]] skip `Accept` selection for their single representation; local requests still negotiate. Pulse’s [[examples/htmx-incidents/app/route.py#GET|landing page]] is rendered as a static document. The [[build#The documentation site|documentation site]] applies that model to every guide and reference page: each view supplies the page title, description, and active section to the shared document layout.
