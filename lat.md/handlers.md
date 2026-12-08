# Handler contracts

Chano compiles a handler signature into an [[packages/chano/src/chano/params.py#CallPlan|call plan]]. The argument plan serves both request dispatch and OpenAPI, so a dependency can add an input or a failure to a route without changing the handler signature.

## Inputs and lifetimes

[[packages/chano/src/chano/params.py#_field|Parameter binding]] injects the request by type, binds capture names to the path, treats unmarked models as bodies, and otherwise reads the query string. Source markers belong in `Annotated`; [[packages/chano/src/chano/params.py#Depends|dependencies]] are defaults.

A model remains a body input when its annotation allows `None`; a default makes that body optional. Repeated query values and [[packages/chano/src/chano/requests.py#Request#header_values|header lines]] feed list inputs in order; a scalar takes the last value. Explicit header aliases are literal, while parameter names translate underscores to hyphens.

[[packages/chano/src/chano/params.py#_select_body_decoder|Content-Type selects the decoder]], independently of response negotiation. JSON and URL-encoded forms are built in; apps can register others. Several body parameters describe keys in one object. Missing or unsupported media types for a nonempty body produce 415; invalid input produces a [[packages/chano/src/chano/exceptions.py#RequestValidationError|422 with error locations]]. JSON decoding supports msgspec and optional Pydantic models.

[[packages/chano/src/chano/params.py#_depend|Dependencies share a per-request cache]] across inherited guards, handlers, renderers, and layouts, so a callable runs at most once when requested by multiple stages. In contrast, [[packages/chano/src/chano/params.py#lazy|lazy factories]] share a successful initialization across calls in one process, not across deployed functions. [[packages/chano/src/chano/params.py#CallPlan#_call|Invocation]] runs sync callables in a worker thread and awaits async results.

## Bodies and responses

An [[packages/chano/src/chano/_multipart.py#Upload|upload input]] or [[packages/chano/src/chano/params.py#Body|explicit multipart body media type]] enables buffered multipart for that operation, including when a guard, dependency, or renderer declares the input.

OpenAPI and build dependency selection use the same endpoint policy. Installing the parser extra alone does not enable it for siblings. Registering a [[packages/chano/src/chano/params.py#MultipartBodyDecoder|multipart decoder]] on the app opts every route in and sets the limits. This decoder implements [[packages/chano/src/chano/params.py#FieldsBodyDecoder|field decoding]] so multiple inputs can share the form.

[[packages/chano/src/chano/requests.py#Request#stream|Streaming an upload]] consumes it once without buffering. If [[packages/chano/src/chano/requests.py#Request#body|the buffered body]] is read first, later reads can replay it. Choose one owner for an unbuffered stream; a dependency that consumes it cannot leave the original chunks for the handler.

A plain return value defaults to JSON. An [[packages/chano/src/chano/responses.py#Outcome|outcome]] carries a status and typed payload; a [[packages/chano/src/chano/responses.py#Failure|failure]] can be raised or returned and enters route recovery. A raw [[packages/chano/src/chano/responses.py#Response|response]] controls its own body and headers. [[packages/chano/src/chano/responses.py#StreamingResponse|Streaming responses]] send iterator chunks as they arrive and close the producer on disconnect; [[packages/chano/src/chano/responses.py#SSEResponse|server-sent events]] add event framing and optional keepalives. [[packages/chano/src/chano/app.py#after|Post-response work]] is request-scoped: local execution drains callbacks; deployed functions register them with Vercel rather than changing the client response.

## Duration units

A Chano duration is a `timedelta` after construction. Number shorthand keeps the unit of its boundary: seconds for keepalives, cookie lifetimes, and deployment durations; milliseconds for reconnect delays.

[[packages/chano/src/chano/responses.py#Response#set_cookie|Cookie lifetimes]] accept signed whole seconds; relative expiration uses the current time when encoding the HTTP date. [[packages/chano/src/chano/responses.py#SSEResponse|SSE keepalives]] accept fractional seconds. [[packages/chano/src/chano/responses.py#ServerSentEvent|SSE retry]] and [[packages/chano-htmx/src/chano_htmx/responses.py#sse_fragment|HTMX event fragments]] accept whole milliseconds, including zero. Integral outputs reject fractions instead of truncating.

## Schema ownership

[[packages/chano/src/chano/openapi.py#openapi_schema|OpenAPI generation]] walks documented endpoints, not the directory tree. It combines inputs from handlers, guards and dependencies with body media types, security schemes, declared representations, and annotated outcomes and recovery responses.

[[packages/chano/src/chano/openapi.py#openapi|Operation metadata]] can refine or hide an operation without disabling its route. Local docs read this schema from the app; [[build|the build]] publishes it as a static file. Both take the document title and version from [[packages/chano/src/chano/config.py#project_info|the project's `[project]` table]] when it declares them.
