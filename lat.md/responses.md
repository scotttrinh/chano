# Responses

Response classes are ASGI callables that [[packages/chano/src/chano/app.py#Chano#__call__]] invokes with `receive`, `send` and `include_body` (false for `HEAD`).

[[packages/chano/src/chano/responses.py#Response#__call__]] takes `receive` as well as `send`, so streaming responses can watch for a client disconnect. Buffered responses ([[packages/chano/src/chano/responses.py#Response]], [[packages/chano/src/chano/responses.py#JSONResponse]], [[packages/chano/src/chano/responses.py#HTMLResponse]], [[packages/chano/src/chano/responses.py#PlainTextResponse]], [[packages/chano/src/chano/responses.py#RedirectResponse]]) render their body up front and send a `content-length`. [[packages/chano/src/chano/responses.py#JSONResponse#render]] passes [[packages/chano/src/chano/_pydantic.py#enc_hook]] to `msgspec.json.encode` so `pydantic.BaseModel` instances (directly or inside containers and `msgspec.Struct`s) serialize via `model_dump(mode="json")` without importing `pydantic` when unused.

## Outcomes and Failures

[[packages/chano/src/chano/responses.py#Outcome]] is a typed [[packages/chano/src/chano/responses.py#Response]] whose HTTP status is fixed by its class, and [[packages/chano/src/chano/responses.py#Failure]] is an `Outcome` that is also an `Exception`.

- **Rendering**: [[packages/chano/src/chano/responses.py#Outcome]] defaults `media_type` to `"application/json"` (subclasses can override it, e.g. `"application/problem+json"` or `"text/html"`) and JSON-encodes `content` with `msgspec` and [[packages/chano/src/chano/_pydantic.py#enc_hook]], keeping `Response.body`, `headers`, `set_cookie`, and `delete_cookie`. Bodyless statuses (`1xx`, `204`, `304`) and `None` content send no body and no default `content-type`; `1xx`, `204`, and `304` also omit `content-length`. Instantiating a class without a `status` (`Outcome`, `Failure`) raises `TypeError`.
- **Failures and `ErrorDetail`**: [[packages/chano/src/chano/responses.py#Failure]] defaults its type parameter to [[packages/chano/src/chano/responses.py#ErrorDetail]] (`detail: str`), so `NotFound("gone")` renders `{"detail": "gone"}`. A failure may be returned (checked against the return union) or raised (from deep code); both flow identically through error boundaries and queue retries. [[packages/chano/src/chano/exceptions.py#RequestValidationError]] subclasses [[packages/chano/src/chano/status.py#UnprocessableContent]] with [[packages/chano/src/chano/exceptions.py#ValidationErrorDetail]] while keeping `.errors`.
- **Named statuses**: [[packages/chano/src/chano/status.py]] provides `OK`, `Created`, `Accepted`, `NoContent`, `SeeOther`, `NotModified`, and the failures `BadRequest`, `Unauthorized`, `Forbidden`, `NotFound`, `MethodNotAllowed`, `NotAcceptable` (`406`), `Conflict`, `Gone`, `UnsupportedMediaType` (`415`), `UnprocessableContent`, `TooManyRequests`, `InternalServerError`, and `ServiceUnavailable`. Envelopes and custom error formats are ordinary subclasses whose constructors build the wire payload.

## Headers and Cookies

`Response.headers` stays a single-valued, lower-cased dict; `set-cookie` headers are kept apart by the private [[packages/chano/src/chano/responses.py#Response#_append_header]] and sent after it.

The multi-value store is private so it cannot bypass framing (for example, a second `content-length`); only `set_cookie` writes to it. [[packages/chano/src/chano/responses.py#Response#_init_headers]] sets up both stores for buffered and streaming responses alike, so `JSONResponse`, `StreamingResponse` and `SSEResponse` can set cookies too. [[packages/chano/src/chano/responses.py#Response#_start_message]] emits the dict entries, then each `set-cookie` as its own tuple.

[[packages/chano/src/chano/responses.py#Response#set_cookie]] builds the header with `http.cookies`, quoting values as needed. Defaults are secure (`Secure`, `HttpOnly`, `SameSite=Lax`, `Path=/`); browsers accept `Secure` cookies on `localhost`, so dev still works. `expires` takes a datetime (naive means UTC), seconds from now, or a date string.

Everything is validated when `set_cookie` is called, so a bad cookie fails in the handler (a `500`) rather than while headers are being sent. The value must be Latin-1 text ([[packages/chano/src/chano/responses.py#_is_latin_1]]), which `http.cookies` escapes to ASCII; other text must be encoded by the caller. `path`, `domain` and a string `expires` must match [[packages/chano/src/chano/responses.py#_COOKIE_ATTRIBUTE]] (printable ASCII without `;`), which also blocks attribute and header injection. An invalid name or `samesite` raises `ValueError` too.

[[packages/chano/src/chano/responses.py#Response#delete_cookie]] takes only `key`, `path` and `domain`, as specified. It sets an empty value with `Max-Age=0` and a 1970 `expires`, keeping `set_cookie`'s `Secure; HttpOnly; SameSite=Lax`, since browsers can ignore a non-`Secure` overwrite of a `Secure` cookie. `path` and `domain` must match the original.

## Streaming

[[packages/chano/src/chano/responses.py#StreamingResponse]] streams an async or sync iterable of `bytes` or `str` chunks, with `more_body: True` on each chunk and no `content-length`, even a caller-supplied one.

A final empty body with `more_body: False` ends the stream. Sync iterables are wrapped in [[packages/chano/src/chano/responses.py#_ThreadedIterator]], which advances them with `asyncio.to_thread` so blocking producers never stall the event loop. For `HEAD`, the response sends headers and an empty final body before obtaining an iterator, so `__iter__`/`__aiter__` are never called and no producer work runs.

While streaming, [[packages/chano/src/chano/responses.py#StreamingResponse#__call__]] races the producer against [[packages/chano/src/chano/responses.py#StreamingResponse#_listen_for_disconnect]], which reads `receive` until `http.disconnect`. On a disconnect the producer task is cancelled and the iterator is always closed (`aclose()` for async iterators, `close()` in a worker thread for sync ones). [[packages/chano/src/chano/responses.py#StreamingResponse#_stream]] yields to the event loop after every chunk, so a producer and `send` that never suspend still let the listener observe a disconnect promptly.

A worker thread cannot be interrupted, so [[packages/chano/src/chano/responses.py#_ThreadedIterator#aclose]] first waits for an in-flight `next()` to return before calling `close()`; a generator cannot be closed while it is executing. A sync producer blocked forever in `next()` therefore keeps the response from returning after a disconnect. Errors from the producer or from `receive()` propagate after both tasks finish and the iterator is closed, so a failing `receive()` never ends the response silently.

Cleanup is [[packages/chano/src/chano/responses.py#_stop]]: cancel the stream and listener tasks, wait for both to stop, then close the iterator, because an async generator cannot be closed while a task is still running it (for example, a producer whose `finally` awaits). [[packages/chano/src/chano/responses.py#_run_to_completion]] runs that cleanup as a shielded task. If the caller cancels the request meanwhile, the response still waits for cleanup to finish, then re-raises `CancelledError`.

### Request Body Streaming

[[packages/chano/src/chano/requests.py#Request#stream]] yields non-empty `bytes` chunks from ASGI `receive` incrementally, raising [[packages/chano/src/chano/exceptions.py#ClientDisconnect]] on `http.disconnect` and `RuntimeError` if consumed twice or on an unexpected message type.

[[packages/chano/src/chano/requests.py#Request#body]] consumes `stream()` once and caches the bytes so later `stream()` calls yield the cached body without re-reading `receive`. Direct `stream()` iteration does not buffer or cache, so a second `stream()` or subsequent `body()` raises `RuntimeError("Stream consumed")`.

To support full-duplex `StreamingResponse(request.stream())` and `SSEResponse(request.stream())`, [[packages/chano/src/chano/app.py#Chano#__call__]] and [[packages/chano/src/chano/app.py#EndpointASGIApp#__call__]] pass [[packages/chano/src/chano/requests.py#Request#_response_receive]] to the response instead of the raw ASGI `receive`. `Request.stream()` marks `_stream_consumed` synchronously on call, and both [[packages/chano/src/chano/requests.py#Request#_stream_body]] and `_response_receive` serialize `receive()` calls behind a single `asyncio.Lock` (released before yielding chunks) coordinated by a single `_pending_message` slot and a `_body_done` event. While `stream()` is active or a single unread `http.request` frame sits in `_pending_message` with `more_body=True`, `_response_receive` awaits `_body_done` instead of calling `receive()`, preserving ASGI backpressure and ensuring producers that lazily call `request.stream()` after an `await` never lose frames. Once `more_body=False` is seen (set before yielding the terminal chunk) or `_stream_body` exits, `_body_done` wakes `_response_receive` to watch for `http.disconnect` (or immediately replay it if `_disconnected` is already set). [[packages/chano/src/chano/responses.py#StreamingResponse#__call__]] treats [[packages/chano/src/chano/exceptions.py#ClientDisconnect]] from a producer task as a normal disconnect rather than propagating it after `http.response.start`.

## Server-Sent Events

[[packages/chano/src/chano/responses.py#SSEResponse]] is a streaming response with `content-type: text/event-stream` and `cache-control: no-cache`, which always win over caller `headers`.

Each event is a [[packages/chano/src/chano/responses.py#ServerSentEvent]] (`data`, `event`, `id`, `retry`), a `str` used as the data, or any other value, which becomes the data of an event JSON-encoded by `msgspec` with [[packages/chano/src/chano/_pydantic.py#enc_hook]] (so `Struct`s, `pydantic.BaseModel`s, dicts and lists work, and a raw `None` is `data: null`). Only a `ServerSentEvent` whose `data` is left unset (`msgspec.UNSET`) has no `data:` line. [[packages/chano/src/chano/responses.py#ServerSentEvent#encode]] writes `event`, `id` and `retry` lines, then one `data:` line per line of the data (splitting on `\r\n`, `\r` or `\n`), then a blank line. `event` and `id` containing a newline are rejected with `ValueError` at construction, since they would break framing.

With `ping`, [[packages/chano/src/chano/responses.py#SSEResponse#_frames]] sends a `: ping` comment line every `ping` seconds on a fixed schedule, interleaved with events, to keep proxies from closing idle connections. `ping` must be a positive finite number, so a zero interval cannot become a tight loop; anything else raises `ValueError` at construction, and `None` disables pings. Closing the frames generator on a disconnect cancels any pending read and closes the events iterator.

## Static Asset URLs

[[packages/chano/src/chano/responses.py#static_url]] builds `base_path`-prefixed URLs for `public/` assets and appends an 8-character SHA-256 cache-busting query parameter when present.

It normalizes `base_path` via [[packages/chano/src/chano/config.py#normalize_base_path]], strips leading `/` from `path`, and when `hash=True` and the resolved path is a file strictly inside `public_dir` (`Path.is_relative_to`), appends `?v=<sha256[:8]>`. Missing files or traversal paths return the normalized URL without a query hash.
