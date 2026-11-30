# Parameters and Validation

Chano infers each handler parameter's source, coercion rules, and dependencies directly from its Python signature and type annotations.

## Source Inference

[[packages/chano/src/chano/params.py#_field]] classifies each parameter of a handler or dependency into one of seven sources (`path`, `query`, `header`, `cookie`, `body`, `request`, `depends`).

1. [[packages/chano/src/chano/params.py#Depends]] as a default value (`user: User = Depends(current_user)`) creates a recursive [[packages/chano/src/chano/params.py#Endpoint]] (`depends`). Its overloads strip [[packages/chano/src/chano/responses.py#Response]] branches from sync and async dependency return types so static type checkers verify the parameter annotation.
2. A [[packages/chano/src/chano/requests.py#Request]] annotation receives the raw request (`request`).
3. Explicit [[packages/chano/src/chano/params.py#Query]], [[packages/chano/src/chano/params.py#Header]], [[packages/chano/src/chano/params.py#Cookie]], or [[packages/chano/src/chano/params.py#Body]] markers inside `Annotated` override inference; `Header()` converts parameter underscores to hyphens unless `alias` is set, and `Body(media_types=...)` restricts accepted request `content-type` media types (normalized on [[packages/chano/src/chano/params.py#ParamInfo]] and [[packages/chano/src/chano/params.py#Field]]). Using a source marker as a default value raises `TypeError`.
4. A parameter name matching a route `{segment}` comes from `path`.
5. A model type ([[packages/chano/src/chano/params.py#_is_model]]: `msgspec.Struct`, `dataclass`, `attrs` class, or `pydantic.BaseModel` via [[packages/chano/src/chano/_pydantic.py#is_pydantic_model]]) comes from `body`.
6. Everything else defaults to `default_source` (`query` for HTTP routes and schedules, or `body` for queue consumers via [[packages/chano/src/chano/queues.py#load_queue]]).

[[packages/chano/src/chano/_pydantic.py#pydantic_module]] inspects `sys.modules.get("pydantic")` without importing `pydantic`, so `BaseModel` detection adds no import or runtime dependency when user code has not loaded `pydantic`.

## Body Decoding and Conversion

[[packages/chano/src/chano/params.py#Endpoint#_resolve]] applies distinct decoding strategies depending on parameter source and body field count.

Fields are planned per function: [[packages/chano/src/chano/params.py#Endpoint]] marks a function's body fields `embed` when it has more than one.

- **Single body field**: Resolves a [[packages/chano/src/chano/params.py#BodyDecoder]] from the app's registry via [[packages/chano/src/chano/params.py#_select_body_decoder]] and calls `await decoder.decode(request, field.annotation)` without pre-reading the request stream. Core registers [[packages/chano/src/chano/params.py#JSONBodyDecoder]] (`application/json`) and [[packages/chano/src/chano/params.py#FormBodyDecoder]] (`application/x-www-form-urlencoded`) via [[packages/chano/src/chano/params.py#build_body_decoders]], and apps extend or override them with `Chano(body_decoders=[...])` (preserved by [[packages/chano/src/chano/routing.py#create_app]] and [[packages/chano/src/chano/routing.py#create_route_app]]). Missing `content-type` with a non-empty body raises [[packages/chano/src/chano/status.py#UnsupportedMediaType]] (`415`), while an empty body with no `content-type` is treated as a missing body. A `content-type` outside `Body(media_types=...)` or missing from the registry raises `415`. Form-urlencoded bodies follow the flat form coercion contract via [[packages/chano/src/chano/params.py#_coerce_form_data]]: sequence fields receive all values, scalars receive the last value, `bool` fields coerce `"on"`/`"true"`/`"1"` to `True` and absent plain `bool` fields to `False`, empty strings become `None` for optional non-string fields while staying `""` for string fields, and nested structs are not decoded.
- **Multiple body fields**: Selects the decoder for the intersected `Body(media_types=...)` once and decodes the body as a mapping (using [[packages/chano/src/chano/params.py#FormBodyDecoder#decode_fields]] for form coercion, or `decoder.decode(request, dict[str, Any])` otherwise), then validates each field by alias in [[packages/chano/src/chano/params.py#_convert]] (`strict=False` for forms, `strict=True` otherwise).
- **Path, query, header, and cookie**: Values arrive as strings, so [[packages/chano/src/chano/params.py#_convert]] runs lenient coercion (`strict=False`, e.g. `"7"` -> `int`) through `msgspec.convert` or [[packages/chano/src/chano/_pydantic.py#validate_python]]. Non-list query parameters take the last value when repeated. Cookie fields read [[packages/chano/src/chano/requests.py#Request#cookies]] by `alias` (the parameter name unless set), and OpenAPI documents them as `in: cookie`.

When a field's annotation is or wraps a `pydantic.BaseModel` (checked lazily via [[packages/chano/src/chano/_pydantic.py#contains_pydantic_model]]), [[packages/chano/src/chano/params.py#_field]] caches a `pydantic.TypeAdapter` on [[packages/chano/src/chano/params.py#Field]] via [[packages/chano/src/chano/_pydantic.py#pydantic_adapter]] at [[packages/chano/src/chano/params.py#Endpoint]] construction time rather than per request. Empty bodies still flow through [[packages/chano/src/chano/params.py#_or_default]] so required/default semantics match `msgspec` fields.

## Dependencies and Execution

[[packages/chano/src/chano/params.py#Endpoint#_call]] resolves dependencies recursively, caches results per request, and offloads sync functions to a worker thread.

Dependencies are cached in a per-request dictionary keyed by callable identity ([[packages/chano/src/chano/params.py#_key]]) through [[packages/chano/src/chano/params.py#_depend]], so a shared dependency runs at most once per request. If any dependency or inherited check returns a [[packages/chano/src/chano/responses.py#Response]] (for example [[packages/chano/src/chano/status.py#Unauthorized]] or [[packages/chano/src/chano/status.py#SeeOther]]), [[packages/chano/src/chano/params.py#Endpoint#call]] short-circuits via [[packages/chano/src/chano/params.py#_ShortCircuit]] and returns that response immediately without running later dependencies or the handler. Async handlers and dependencies are awaited directly; synchronous ones run via `asyncio.to_thread`.

## Inherited Checks

An [[packages/chano/src/chano/params.py#Endpoint]] built with `dependencies` (one group of inherited guards per segment, root to leaf, from [[routing#Boundary]]) runs them before resolving any handler argument.

[[packages/chano/src/chano/params.py#Endpoint#call]] runs each check through [[packages/chano/src/chano/params.py#_depend]] with the same cache the handler's `Depends` uses, so a handler or nested dependency requesting a check's callable gets its cached result and the check runs once per request. A check that raises stops the request before the handler's arguments resolve; a check whose own inputs fail validation raises `RequestValidationError` right away, so no later check, handler dependency or handler runs. Check results are otherwise discarded. [[packages/chano/src/chano/params.py#Endpoint]] rejects a check for which [[packages/chano/src/chano/params.py#is_generator_callable]] holds (a sync or async generator function, or an instance whose `__call__` is one) with `TypeError`, since calling it would only create a generator. A wrapper (such as `functools.wraps`) can hide one, so [[packages/chano/src/chano/params.py#Endpoint#call]] also fails closed with `TypeError` when a check's result, fresh or from the shared cache, is a generator or async generator; the handler never runs. A `Depends` may still return a generator as an ordinary value.

[[packages/chano/src/chano/params.py#Endpoint#_call]] treats callables the same way wherever they appear: [[packages/chano/src/chano/params.py#_is_async]] sends coroutine functions and instances with `async def __call__` to the event loop, others to a worker thread, and any awaitable result is awaited, so an async check can never be dropped unawaited and let the handler run. [[packages/chano/src/chano/params.py#_key]] keys the cache and traversal by identity, never equality: a bound method by `id` of its instance and function (each `obj.method` access is a new object, yet runs once), anything else by `id`. Distinct but equal instances, such as two equal frozen dataclasses, each run, and unhashable callables work; the `Endpoint` tree keeps each one alive.

Schema traversal reads the same tree without calling it. [[packages/chano/src/chano/params.py#Endpoint#_walk]] visits inherited checks root to leaf, then the handler, each callable once and its `Depends` in place, so [[packages/chano/src/chano/params.py#Endpoint#request_inputs]] lists each path, query, header, cookie or embedded body input (`source`, `alias`, header names lowercased as dispatch reads them) once at its first use as a [[packages/chano/src/chano/params.py#RequestInput]] holding every consumer, plus each whole-body field on its own. An input is required if any consumer requires it, and [[packages/chano/src/chano/openapi.py#_input_schema]] documents the `allOf` of its consumers' distinct schemas (or the one schema), so every constraint the runtime enforces is published. A query input (only query strings switch between one and repeated values) that one consumer reads as a list and another as a single value raises `ValueError`, since no `allOf` of an array and a scalar accepts any request. [[packages/chano/src/chano/params.py#Endpoint#security_schemes]] includes checks' `HTTPBearer`s.

## Security and Response Traversal

Dependencies declare a credential scheme with [[packages/chano/src/chano/security.py#HTTPBearer]], and handlers, dependencies, and inherited checks declare responses through their return annotations.

- **Bearer credentials**: an `HTTPBearer` instance is an ordinary dependency (`token: str = Depends(bearer)`). Its `name` must match [[packages/chano/src/chano/security.py#_COMPONENT_NAME]], the OpenAPI component-name pattern, or the constructor raises `ValueError`. [[packages/chano/src/chano/security.py#HTTPBearer#__call__]] takes the raw [[packages/chano/src/chano/requests.py#Request]] (adding no `authorization` header parameter) and is annotated `-> str | Unauthorized`. It splits `Authorization` on its first space, matches `Bearer` case-insensitively, strips the token, and returns [[packages/chano/src/chano/status.py#Unauthorized]] (`401`, `WWW-Authenticate: Bearer`) when missing or invalid, so its `401` is documented without any decorator.
- **Traversal**: [[packages/chano/src/chano/params.py#Endpoint#security_schemes]] yields every `HTTPBearer` in the dependency tree and inherited checks, and [[packages/chano/src/chano/params.py#Endpoint#response_endpoints]] walks the endpoint breadth-first (handler, direct dependencies in parameter order, inherited checks nearest segment first, then nested dependencies) so [[packages/chano/src/chano/openapi.py#_operation]] can collect [[packages/chano/src/chano/responses.py#Outcome]] return branches without calling any dependency.

[[packages/chano/src/chano/openapi.py#_operation]] turns these into OpenAPI ([[build#Static Docs and Routing Config]]).

## Validation Errors

All conversion and decoding failures are collected into a list of `{"loc": [...], "msg": ...}` dictionaries and raised as [[packages/chano/src/chano/exceptions.py#RequestValidationError]] (`422`).

[[packages/chano/src/chano/params.py#_error]] parses `msgspec`'s `- at $.path` error suffix and appends object keys and array indices to `loc`, giving field-level error locations even for nested `Struct` constraints. For Pydantic-backed fields, [[packages/chano/src/chano/_pydantic.py#_format_errors]] maps each `pydantic.ValidationError.errors()` entry (including malformed JSON) into `{"loc": [*loc, *err["loc"]], "msg": err["msg"]}`.

## Request Cookies

[[packages/chano/src/chano/requests.py#Request#cookies]] parses every `cookie` request header into a `dict[str, str]`, which `Cookie()` parameters read from.

Each `;`-separated pair splits on its first `=`, so values may contain `=`; names and values are stripped, and pairs without `=` or a name are skipped. [[packages/chano/src/chano/requests.py#_unquote]] reverses `http.cookies` quoting (surrounding quotes, backslash and `\ooo` octal escapes), so values written by [[packages/chano/src/chano/responses.py#Response#set_cookie]] round-trip. When a name repeats the first value wins, since browsers send the most specific path first.

## Platform Metadata

[[packages/chano/src/chano/requests.py#Request]] exposes Vercel's per-request metadata as `id`, `ip` and `geo`, each with a local fallback so handlers run unchanged in dev and tests.

- [[packages/chano/src/chano/requests.py#Request#id]] is `x-vercel-id`, else a UUID4 hex string generated when the `Request` is constructed, so repeated and concurrent reads from several threads agree.
- [[packages/chano/src/chano/requests.py#Request#ip]] is `x-real-ip`, else the first trimmed `x-forwarded-for` entry, else the host of `scope["client"]`, or `None` without a client.

[[packages/chano/src/chano/requests.py#Request#_first_header]] reads `x-vercel-id`, `x-real-ip` and `x-forwarded-for` in `scope["headers"]` order. `Request.headers` keeps the last of repeated field lines, which would pick a proxy-appended `x-forwarded-for` line over the client's.
- [[packages/chano/src/chano/requests.py#Request#geo]] returns a frozen [[packages/chano/src/chano/requests.py#Geo]] from the `x-vercel-ip-*` headers; fields are `None` when their header is absent.

`Geo.region` reads `x-vercel-ip-country-region`, Vercel's ISO 3166-2 region code (`countryRegion` in `@vercel/functions`); there is no `x-vercel-ip-region` header, and the edge region lives in `x-vercel-id`. Vercel percent-encodes non-ASCII city names (RFC 3986), so `city` is decoded with `urllib.parse.unquote`.

Vercel sets these headers at the edge, but outside Vercel they come straight from the client, so they must not be trusted for authorization.

## Lazy Values

[[packages/chano/src/chano/params.py#lazy]] turns a zero-argument `factory` into a callable that creates a process-wide value (a client or pool) on first call, in place of startup hooks.

- **Sync factories**: creation runs under a `threading.Lock` with a double check against a private sentinel, so concurrent first calls run `factory` once and `None` or falsy values are cached too.
- **Async factories**: [[packages/chano/src/chano/params.py#_is_async]] treats coroutine functions and instances with `async def __call__` as async. The callable is then a coroutine function, so [[packages/chano/src/chano/params.py#Endpoint#_call]] awaits it.
- **Shared creation**: the first call starts a task on its own loop that calls and awaits `factory()`, and publishes the outcome to a `concurrent.futures.Future`. Every caller awaits that through [[packages/chano/src/chano/params.py#_await_shared]], which bridges the shared future onto the caller's own `asyncio.Future` via `loop.call_soon_threadsafe`, so callers on other threads' event loops share the creation and cancelling one caller leaves it running for the others. Once settled, calls return the stored value directly.
- **Task lifetime**: the shared state holds the creation task alongside its future until it settles, since event loops only keep weak references to tasks and the initiating caller may be cancelled and garbage-collected.
- **Abandoned waiters**: because each caller awaits its own `asyncio.Future` rather than `asyncio.shield(asyncio.wrap_future(...))`, a cancelled caller's waiter is already done when the shared future settles, so [[packages/chano/src/chano/params.py#_await_shared]] skips forwarding a later failure and asyncio never logs an unretrieved or shielded-future exception while active waiters still receive the error.
- **Failures**: if `factory` raises, even synchronously from a function marked with `inspect.markcoroutinefunction`, nothing is cached. Callers sharing that attempt get the error, and the next call tries again. If the creating task is cancelled (for example its `asyncio.run` loop ends first), waiters get `CancelledError` and the next call retries.
- **As a dependency**: [[packages/chano/src/chano/params.py#_named]] copies the factory's name and docstring but not `__wrapped__`, so `inspect.signature` reports no parameters and `Depends(lazy(factory))` adds no request inputs. Its per-request cache key is the `lazy` callable itself.
