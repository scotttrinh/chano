"""Vercel Queues support: ``app/**/queue.py`` files become private consumers.

Each ``queue.py`` exports ``queue = QueueConfig(topic=...)`` beside a sync
or async ``CONSUME`` handler. The declaration holds the consumer, retry and
initial delivery delays (whole seconds or ``timedelta``), concurrency, and
function settings. Queue consumers have no public route or OpenAPI operation.

In deployed functions, ``create_queue_app`` registers the consumer with
``vercel.queue`` and serves push callbacks through
``vercel_runtime.workers.create_queue_service_app()`` (or
``vercel.queue.accept_and_handle``), so deliveries are accepted, leases are
renewed while running, messages are acknowledged on success, and failures
preserve retry semantics.
"""

from __future__ import annotations

import contextlib
import importlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import msgspec

from chano._asgi import handle_noop_lifespan, headers_from_scope, synthetic_post_request
from chano._discovery import AppDiscoveryCache
from chano._durations import _whole_units
from chano._errors import ProjectError, UserError
from chano._loader import load_module, try_import_optional
from chano._pydantic import enc_hook as _pydantic_enc_hook
from chano._triggers import (
    EndpointASGIApp,
    TriggerKind,
    create_trigger_app,
    discover_triggers,
    invoke_trigger,
    load_all_triggers,
    load_trigger,
)
from chano.app import AfterBackend, ASGIApp, _after_scope
from chano.module_config import QueueConfig
from chano.params import CallPlan
from chano.requests import Receive, Request, Scope, Send
from chano.responses import Failure, PlainTextResponse, Response

QUEUE_FILE = "queue.py"
QUEUE_FUNCTION_PREFIX = "_queues"
QUEUE_TRIGGER_TYPE = "queue/v2beta"
_queue_log = logging.getLogger("chano.queues")


class QueueNotFoundError(UserError, LookupError):
    """No queue consumer matched the requested topic/consumer."""


@dataclass(frozen=True)
class QueueConsumer:
    """One discovered ``queue.py`` module under ``app/``."""

    file: Path
    function: str
    """Function path in the build output, e.g. ``_queues/orders``."""
    app_dir: Path | None = None

    def load(self) -> ModuleType:
        return load_module(self.file, app_dir=self.app_dir)


@dataclass(frozen=True)
class LoadedQueue:
    """A discovered consumer with its declaration, platform name and endpoint."""

    spec: QueueConsumer
    config: QueueConfig
    consumer: str
    endpoint: CallPlan

    def to_vc_trigger(self) -> dict[str, object]:
        trigger: dict[str, object] = {
            "type": QUEUE_TRIGGER_TYPE,
            "topic": self.config.topic,
            "consumer": self.consumer,
        }
        if self.config.retry_after is not None:
            trigger["retryAfterSeconds"] = _whole_units(
                self.config.retry_after, "retry_after"
            )
        if self.config.initial_delay is not None:
            trigger["initialDelaySeconds"] = _whole_units(
                self.config.initial_delay, "initial_delay"
            )
        if self.config.max_concurrency is not None:
            trigger["maxConcurrency"] = self.config.max_concurrency
        return trigger


def discover_queues(
    app_dir: str | Path, *, _cache: AppDiscoveryCache | None = None
) -> list[QueueConsumer]:
    """Find all ``queue.py`` consumers under ``app_dir``, sorted deterministically."""
    return discover_triggers(_QUEUE_KIND, app_dir, cache=_cache)


def sanitize_queue_name(name: str) -> str:
    """Normalize a plain consumer group string identically to
    ``vercel.queue.sanitize_name`` and ``@vercel/build-utils``."""
    if not name:
        raise ProjectError("consumer name must be a non-empty string")
    result: list[str] = []
    for char in name:
        if char == "_":
            result.append("__")
        elif char == ".":
            result.append("_D")
        elif char == "/":
            result.append("_S")
        elif char.isascii() and (char.isalnum() or char == "-"):
            result.append(char)
        else:
            result.append(f"_{ord(char):02X}")
    return "".join(result)


# @lat: [[platform#Queue delivery]]
def load_queue(queue: QueueConsumer) -> LoadedQueue:
    """Import ``queue`` and validate its ``CONSUME`` handler and trigger config."""
    return load_trigger(_QUEUE_KIND, queue)


def _topic_matches_pattern(pattern: str, topic: str) -> bool:
    """Return whether a concrete ``topic`` matches exact or wildcard ``pattern``."""
    if pattern == "*":
        return bool(topic)
    if pattern.endswith("*"):
        return topic.startswith(pattern[:-1])
    return pattern == topic


def _topics_overlap(first: str, second: str) -> bool:
    """Return whether two exact/wildcard topic patterns can match a common topic."""
    first_wild = first.endswith("*")
    second_wild = second.endswith("*")
    if not first_wild and not second_wild:
        return first == second
    if first_wild and not second_wild:
        return second.startswith(first[:-1])
    if second_wild and not first_wild:
        return first.startswith(second[:-1])
    p1, p2 = first[:-1], second[:-1]
    return p1.startswith(p2) or p2.startswith(p1)


def load_all_queues(
    app_dir: str | Path, *, _cache: AppDiscoveryCache | None = None
) -> list[LoadedQueue]:
    """Discover and load every ``queue.py`` under ``app_dir``, rejecting
    duplicate or overlapping topic registrations for the same consumer group."""
    return load_all_triggers(_QUEUE_KIND, app_dir, cache=_cache)


def resolve_queues(
    queues: Sequence[LoadedQueue],
    topic: str,
    *,
    consumer: str | None = None,
) -> list[LoadedQueue]:
    """Resolve matching ``LoadedQueue`` consumers without invoking any handler.

    Supports both exact and wildcard (``prefix*`` / ``*``) topic patterns.
    When ``consumer`` is provided, matches deterministically against
    ``sanitize_queue_name(consumer)`` (the same reversible normalization applied
    to each ``queue.py``'s ``consumer`` declaration).
    """
    normalized_consumer = (
        sanitize_queue_name(consumer.strip()) if consumer is not None else None
    )
    matches = [
        q
        for q in queues
        if _topic_matches_pattern(q.config.topic, topic)
        and (normalized_consumer is None or q.consumer == normalized_consumer)
    ]
    if not matches:
        detail = f"topic {topic!r}" + (
            f" and consumer {consumer!r}" if consumer is not None else ""
        )
        topics = sorted({q.config.topic for q in queues})
        raise QueueNotFoundError(
            f"no queue consumer registered for {detail}",
            hint=(
                f"registered topics: {', '.join(topics)}"
                if topics
                else "no queue.py consumers were found under the app directory"
            ),
        )
    return matches


def _encode_payload(payload: Any) -> bytes:
    if isinstance(payload, bytes):
        return payload
    if isinstance(payload, bytearray | memoryview):
        return bytes(payload)
    return msgspec.json.encode(payload, enc_hook=_pydantic_enc_hook)


def _synthetic_queue_request(
    loaded: LoadedQueue,
    body: bytes,
    headers: Mapping[str, str] | None = None,
    *,
    topic: str | None = None,
) -> Request:
    default_headers = {
        "content-type": "application/json",
        "ce-type": "com.vercel.queue.v2beta",
        "ce-vqsqueuename": topic or loaded.config.topic,
        "ce-vqsconsumergroup": loaded.consumer,
    }
    return synthetic_post_request(
        f"/{loaded.spec.function}",
        body=body,
        default_headers=default_headers,
        headers=headers,
    )


async def invoke_loaded_queue(
    loaded: LoadedQueue,
    payload: Any,
    *,
    topic: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Invoke a ``LoadedQueue`` with ``payload`` and local ``after()`` support."""
    body = _encode_payload(payload)
    request = _synthetic_queue_request(loaded, body, headers, topic=topic)
    return await invoke_trigger(loaded.endpoint, request)


async def invoke_resolved_queues(
    matches: Sequence[LoadedQueue],
    payload: Any,
    *,
    topic: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Invoke already-resolved queue consumer(s)."""
    if len(matches) == 1:
        return await invoke_loaded_queue(
            matches[0], payload, topic=topic, headers=headers
        )
    results: dict[str, Any] = {}
    for item in matches:
        results[item.consumer] = await invoke_loaded_queue(
            item, payload, topic=topic, headers=headers
        )
    return results


async def dispatch_loaded_queues(
    queues: Sequence[LoadedQueue],
    topic: str,
    payload: Any,
    *,
    consumer: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Resolve and dispatch ``payload`` to matching ``queues`` for ``topic``."""
    matches = resolve_queues(queues, topic, consumer=consumer)
    return await invoke_resolved_queues(matches, payload, topic=topic, headers=headers)


async def invoke_queue(
    app_dir: str | Path,
    topic: str,
    payload: Any,
    *,
    consumer: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """Discover queues under ``app_dir`` and invoke consumer(s) for ``topic``."""
    return await dispatch_loaded_queues(
        load_all_queues(app_dir),
        topic,
        payload,
        consumer=consumer,
        headers=headers,
    )


def _headers_from_message_metadata(metadata: Any) -> dict[str, str]:
    headers: dict[str, str] = {}
    if metadata is None:
        return headers
    if content_type := getattr(metadata, "content_type", None):
        headers["content-type"] = str(content_type)
    if topic := getattr(metadata, "topic", None):
        headers["ce-vqsqueuename"] = str(topic)
    if consumer_group := getattr(metadata, "consumer_group", None):
        headers["ce-vqsconsumergroup"] = str(consumer_group)
    if message_id := getattr(metadata, "message_id", None):
        headers["ce-vqsmessageid"] = str(message_id)
    if (delivery_count := getattr(metadata, "delivery_count", None)) is not None:
        headers["ce-vqsdeliverycount"] = str(delivery_count)
    if receipt_handle := getattr(metadata, "receipt_handle", None):
        headers["ce-vqsreceipthandle"] = str(receipt_handle)
    if region := getattr(metadata, "region", None):
        headers["ce-vqsregion"] = str(region)
    if (created_at := getattr(metadata, "created_at", None)) is not None:
        headers["ce-vqscreatedat"] = (
            created_at.isoformat()
            if hasattr(created_at, "isoformat")
            else str(created_at)
        )
    return headers


def _make_queue_subscriber(
    loaded: LoadedQueue,
    after_backend: AfterBackend,
    *,
    message_annotation: Any = Any,
) -> Callable[[Any], Awaitable[None]]:
    """Wrap a Chano ``LoadedQueue`` as an async ``vercel.queue`` subscriber.

    Annotates ``message`` with ``vercel.queue.Message[bytes]`` when available
    so the SDK passes full ``Message`` objects (payload bytes + ``MessageMetadata``)
    instead of raw payload only. Returning normally lets ``vercel.queue``
    acknowledge the delivery; raising preserves lease/retry semantics.
    """

    async def subscriber(message: Any) -> None:
        payload = getattr(message, "payload", message)
        metadata = getattr(message, "metadata", None)
        headers = _headers_from_message_metadata(metadata)
        body = _encode_payload(payload)
        request = _synthetic_queue_request(loaded, body, headers)
        async with _after_scope(after_backend):
            result = await loaded.endpoint.call(request=request)
            if isinstance(result, Failure):
                raise result
            if isinstance(result, Response) and result.status_code >= 400:
                raise RuntimeError(
                    f"queue consumer {loaded.spec.function!r} returned error "
                    f"status {result.status_code}"
                )

    subscriber.__name__ = f"chano_queue_{loaded.spec.function.replace('/', '_')}"
    subscriber.__annotations__ = {"message": message_annotation, "return": None}
    return subscriber


def _register_vercel_queue_subscriber(
    queue_module: Any, loaded: LoadedQueue, after_backend: AfterBackend
) -> Callable[[Any], Awaitable[None]]:
    """Register ``loaded`` with ``vercel.queue.subscribe`` using raw bytes transport
    so Chano validates the payload against the ``CONSUME`` signature.

    Returns the registered subscriber callable; callers must retain a strong
    reference because ``vercel.queue`` stores weak references in its registry.
    """
    config = loaded.config
    byte_transport_cls = getattr(queue_module, "ByteBufferTransport", None)
    is_pattern = config.topic.endswith("*")
    topic_cls = getattr(queue_module, "TopicPattern" if is_pattern else "Topic", None)
    if callable(topic_cls) and callable(byte_transport_cls):
        topic_arg: Any = topic_cls(config.topic, transport=byte_transport_cls())
    else:
        topic_arg = config.topic

    sanitized_cls = getattr(queue_module, "SanitizedName", None)
    consumer_arg: Any = (
        sanitized_cls(loaded.consumer) if callable(sanitized_cls) else loaded.consumer
    )

    kwargs: dict[str, Any] = {
        "topic": topic_arg,
        "consumer_group": consumer_arg,
    }
    if config.retry_after is not None:
        kwargs["retry_after"] = _whole_units(config.retry_after, "retry_after")
    if config.initial_delay is not None:
        kwargs["initial_delay"] = _whole_units(config.initial_delay, "initial_delay")
    if config.max_concurrency is not None:
        kwargs["max_concurrency"] = config.max_concurrency

    msg_cls = getattr(queue_module, "Message", None)
    message_annotation: Any = Any
    if msg_cls is not None:
        try:
            message_annotation = msg_cls[bytes]
        except TypeError:
            message_annotation = msg_cls

    subscriber = _make_queue_subscriber(
        loaded, after_backend, message_annotation=message_annotation
    )
    queue_module.subscribe(**kwargs)(subscriber)
    return subscriber


def _is_vercel_queue_delivery(headers: Mapping[str, str]) -> bool:
    ce_type = headers.get("ce-type", "")
    return (
        "vercel.queue" in ce_type
        or "ce-vqsmessageid" in headers
        or "ce-vqsreceipthandle" in headers
    )


async def _iter_asgi_body(receive: Receive) -> AsyncIterator[bytes]:
    while True:
        message = await receive()
        msg_type = message.get("type")
        if msg_type == "http.disconnect":
            raise ValueError("request body disconnected before completion")
        if msg_type != "http.request":
            raise ValueError(f"unexpected ASGI message: {msg_type!r}")
        body = cast("bytes", message.get("body", b""))
        if body:
            yield body
        if not message.get("more_body", False):
            return


async def _send_status(send: Send, status: int) -> None:
    headers = [(b"allow", b"POST")] if status == 405 else []
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


class _VercelQueueCallbackASGIApp:
    """ASGI adapter delegating push callbacks to ``vercel.queue.accept_and_handle``
    when ``vercel_runtime.workers`` is not installed alongside ``vercel-queue``."""

    def __init__(self, queue_module: Any) -> None:
        self._accept_and_handle = queue_module.accept_and_handle
        protocol_error = getattr(queue_module, "ProtocolError", None)
        bad_req: list[type[BaseException]] = [TypeError, ValueError]
        if isinstance(protocol_error, type) and issubclass(
            protocol_error, BaseException
        ):
            bad_req.insert(0, protocol_error)
        self._bad_request_exceptions = tuple(bad_req)
        self._headers_module: Any = None
        with contextlib.suppress(ImportError):
            self._headers_module = importlib.import_module("vercel.headers")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await handle_noop_lifespan(receive, send)
            return
        if scope["type"] != "http":
            return
        if scope.get("method") != "POST":
            await _send_status(send, 405)
            return

        if self._headers_module is not None and hasattr(
            self._headers_module, "headers_from_asgi_scope"
        ):
            headers = self._headers_module.headers_from_asgi_scope(scope)
        else:
            headers = headers_from_scope(scope)

        ctx = (
            self._headers_module.HeadersContext(headers).use()
            if self._headers_module is not None
            and hasattr(self._headers_module, "HeadersContext")
            else contextlib.nullcontext()
        )
        try:
            with ctx:
                await self._accept_and_handle(_iter_asgi_body(receive), headers)
        except self._bad_request_exceptions as exc:
            _queue_log.warning("Vercel Queue push callback rejected: %s", exc)
            await _send_status(send, 400)
        except Exception:
            _queue_log.exception("Vercel Queue push callback failed")
            await _send_status(send, 500)
        else:
            await _send_status(send, 204)


class _LocalQueueASGIApp:
    """Fallback ASGI app when ``vercel-queue`` is not installed locally.

    Refuses platform CloudEvent push deliveries with 500 rather than faking
    HTTP 200 without acknowledging the queue lease, while still serving plain
    local JSON POST requests for unit testing.
    """

    def __init__(self, inner: EndpointASGIApp) -> None:
        self._inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and _is_vercel_queue_delivery(
            headers_from_scope(scope)
        ):
            response = PlainTextResponse(
                "vercel-queue is required to accept and acknowledge Vercel Queue "
                "push deliveries",
                status_code=500,
            )
            await response(receive, send)
            return
        await self._inner(scope, receive, send)


class _BoundQueueASGIApp:
    """Retains a strong reference to the registered ``vercel.queue`` subscriber
    (which the SDK tracks via weakref) for the lifetime of the ASGI app."""

    def __init__(
        self, inner: ASGIApp, subscriber: Callable[[Any], Awaitable[None]]
    ) -> None:
        self._inner = inner
        self._subscriber = subscriber

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._inner(scope, receive, send)


def _build_queue_asgi_app(loaded: LoadedQueue, after_backend: AfterBackend) -> ASGIApp:
    queue_module = try_import_optional("vercel.queue")
    if queue_module is not None and hasattr(queue_module, "subscribe"):
        subscriber = _register_vercel_queue_subscriber(
            queue_module, loaded, after_backend
        )
        workers_module = try_import_optional("vercel_runtime.workers")
        if workers_module is not None and hasattr(
            workers_module, "create_queue_service_app"
        ):
            return _BoundQueueASGIApp(
                cast("ASGIApp", workers_module.create_queue_service_app()),
                subscriber,
            )
        if hasattr(queue_module, "accept_and_handle"):
            return _BoundQueueASGIApp(
                _VercelQueueCallbackASGIApp(queue_module), subscriber
            )
    return _LocalQueueASGIApp(
        EndpointASGIApp(
            loaded.endpoint,
            methods=("POST",),
            after_backend=after_backend,
        )
    )


class _QueueKind:
    label = "queue"
    file_name = QUEUE_FILE
    function_prefix = QUEUE_FUNCTION_PREFIX
    handler_name = "CONSUME"
    handler_group = "queue consumers"
    target = "queue consumer"
    not_found = QueueNotFoundError
    config_type = QueueConfig
    unique_paths = False

    def make_spec(
        self, name: str, file: Path, function: str, app_dir: Path
    ) -> QueueConsumer:
        return QueueConsumer(file=file, function=function, app_dir=app_dir)

    def load(
        self, spec: QueueConsumer, config: QueueConfig, handler: Callable[..., Any]
    ) -> LoadedQueue:
        endpoint = CallPlan.compile(handler, default_source="body")
        return LoadedQueue(
            spec=spec,
            config=config,
            consumer=sanitize_queue_name(config.consumer),
            endpoint=endpoint,
        )

    def validation_group(self, loaded: LoadedQueue) -> str:
        return loaded.consumer

    def validate_all(
        self, loaded: LoadedQueue, previous: Sequence[LoadedQueue]
    ) -> None:
        topic = loaded.config.topic
        for existing in previous:
            other_topic = existing.config.topic
            if other_topic == topic:
                raise ProjectError(
                    f"duplicate queue consumer for topic {topic!r} "
                    f"and consumer {loaded.consumer!r}: "
                    f"{existing.spec.file} and {loaded.spec.file}"
                )
            if _topics_overlap(other_topic, topic):
                raise ProjectError(
                    f"overlapping queue topics {other_topic!r} and "
                    f"{topic!r} for consumer {loaded.consumer!r}: "
                    f"{existing.spec.file} and {loaded.spec.file}"
                )

    asgi_app = staticmethod(_build_queue_asgi_app)


_QUEUE_KIND: TriggerKind[QueueConsumer, QueueConfig, LoadedQueue, ASGIApp] = (
    _QueueKind()
)


def create_queue_app(
    app_dir: str | Path,
    function: str,
    *,
    file: str | None = None,
    after_backend: AfterBackend = "local",
) -> ASGIApp:
    """Build the single-consumer ASGI app that runs inside a deployed queue function.

    When ``file`` is provided (a POSIX path relative to ``app_dir``, emitted by
    ``chano build``), loads that consumer directly without walking ``app_dir``.
    Otherwise falls back to ``discover_queues(app_dir)`` for dev and tests.

    When ``vercel-queue`` is installed (always true in Vercel builds), registers
    the consumer via ``vercel.queue.subscribe`` and returns the platform queue
    callback ASGI app (``vercel_runtime.workers.create_queue_service_app()`` or
    an ``accept_and_handle`` adapter) so deliveries are accepted, leases are
    renewed, successes are acknowledged, and failures trigger retries.
    """
    return create_trigger_app(
        _QUEUE_KIND, app_dir, function, file=file, after_backend=after_backend
    )
