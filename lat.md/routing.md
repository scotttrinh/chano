# Public paths and ancestor policies

A route has two addresses: its public URL and its place in the app tree. Two folders can share policy without sharing a URL prefix. [[packages/chano/src/chano/routing.py#Route|Route discovery records both addresses]].

## From folder to URL

[[packages/chano/src/chano/routing.py#discover_routes|Discovery]] looks for `route.py`. A literal directory contributes its name; `item_id_` captures one segment, `path__` captures the remaining path, and `_group` contributes no segment.

A route module exports callables named for HTTP methods. It can also export [[packages/chano/src/chano/module_config.py#RouteConfig|`route = RouteConfig(...)`]] for cache and deployment settings. The [[packages/chano/src/chano/routing.py#_read_route_config|shared reader]] uses defaults only when the export is absent.

A [[packages/chano/src/chano/_discovery.py#resolve_directory_segment|boundary segment override]] can give a Python directory a public spelling such as `status.json`. [[packages/chano/src/chano/routing.py#discover_routes|Discovery]] rejects duplicate URL shapes even when group or parameter names differ. Literal segments outrank captures, and catch-alls rank last. [[packages/chano/src/chano/app.py#Chano#_handle|Local matching]] checks literal routes, then docs and public files, then dynamic routes. Once a path matches, an unsupported method yields 405 rather than trying a less specific route; HEAD falls back to GET without sending a body.

The configured [[packages/chano/src/chano/config.py#normalize_base_path|base path]] prefixes route URLs and function paths. [[packages/chano/src/chano/requests.py#Request#path|The request path]] joins the ASGI mount prefix (`root_path`) and relative `path`; at the mount root the result is the prefix alone. Handlers see the public path, not a function filename.

## From folder to policy

[[packages/chano/src/chano/routing.py#Route#segment_files|Ancestor lookup]] follows directories from the app root to the route, including groups but never siblings. Each `boundary.py` can export a [[packages/chano/src/chano/_boundary.py#Boundary|boundary]]; it need not own a route itself.

[[packages/chano/src/chano/app.py#Chano#_dispatch|Wrappers]] nest with the root outermost, so they see both the request and the response, including a method rejection. The nearest explicit [[packages/chano/src/chano/security.py#CrossOrigin#check|cross-origin policy]] controls browser-origin checks on unsafe methods; it rejects requests rather than adding CORS headers. [[packages/chano/src/chano/params.py#CallPlan#call|Guards]] run root to leaf before handler arguments, and can stop dispatch only with a response; any other result is kept for dependencies, so a guard annotated to return `bool` is rejected at load.

[[packages/chano/src/chano/_recovery.py#to_response|Recovery]] tries matching exception annotations nearest folder first, in declaration order within a folder, not by exception specificity. [[packages/chano/src/chano/_recovery.py#_recover_rules|Those annotations resolve at route registration]], so an invalid one fails at load, not per request. A hook can return a response or raise to pass the exception onward; without a match the framework uses its default error response.

[[packages/chano/src/chano/_recovery.py#recover_as|Structured recovery]] turns matched errors into typed JSON while retaining their statuses by default. Its gate matches the selected route representation (or implicit JSON on a plain route), never a negotiation rejection. [[packages/chano/src/chano/openapi.py#_add_route_outcome|OpenAPI]] applies the same matching and hook order to documented failures. [[packages/chano/src/chano/_recovery.py#recover_view|Markup recovery]] uses the same gate and can participate in layouts.

The [[packages/chano/src/chano/_pipeline.py#serve|endpoint pipeline]] negotiates before cross-origin checks, so a recovered 403 can use the selected representation and still takes precedence over a 406. A method mismatch uses the union of the route's representations, with GET's first. A 406 has no selected representation. Errors resolved here return to all wrappers as responses. The pipeline adds `Vary: Accept` before wrappers observe the response, and only if negotiation consulted `Accept`.

A [[packages/chano/src/chano/_pipeline.py#_wrap|wrapper's raised exception]] uses only its own folder's recovery and layouts plus its ancestors'. Outer wrappers can still decorate the result. A returned failure is not recovered again, and exceptions after streaming starts are outside recovery. In development, errors from built-in docs or public files use the root boundary without running wrappers. Boundary ancestry also supplies [[representations|layouts]] and [[build|bundle membership]], but neither changes the route URL.

## Unmatched paths

[[packages/chano/src/chano/_recovery.py#render_not_found|Local recovery]] passes a synthetic `NotFound` to the root boundary and renders full layouts. No route matched, so wrappers do not run. Handler-produced 404s remain on the ordinary route pipeline.

An unmatched request can select `text/html` when a matching recovery hook declares it; otherwise it selects `application/json`. With HTML available, JSON wins only if `application/json` is the first `Accept` entry with no weight or a weight of one. This first-preference check is shared with [[build#Not-found pages|the static deployment rules]], not full HTTP negotiation. A gated HTML recovery can pair with the default JSON 404 or a custom JSON recovery, varying both responses by `Accept`.
