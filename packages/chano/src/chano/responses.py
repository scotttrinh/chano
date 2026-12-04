from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import operator
import os
import re
import stat
import time
import types
from collections.abc import (
    AsyncIterable,
    AsyncIterator,
    Coroutine,
    Generator,
    Iterable,
    Mapping,
)
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    ClassVar,
    Literal,
    TypeAliasType,
    TypeVar,
    Union,
    get_args,
    get_origin,
    overload,
)
from urllib.parse import quote

import msgspec

from chano._durations import (
    _MILLISECOND,
    _ZERO,
    _integral_duration,
    _positive_interval,
    _whole_units,
)
from chano._pydantic import enc_hook as _pydantic_enc_hook
from chano.config import normalize_base_path

if TYPE_CHECKING:
    from chano.requests import Message, Receive, Send


def _header_dict(
    headers: dict[str, str] | None, media_type: str | None
) -> dict[str, str]:
    """Lower-case ``headers``, adding ``content-type`` from ``media_type``
    (with ``charset=utf-8`` for ``text/*``) unless one was given."""
    result = {key.lower(): value for key, value in (headers or {}).items()}
    if media_type and "content-type" not in result:
        if media_type.startswith("text/"):
            media_type += "; charset=utf-8"
        result["content-type"] = media_type
    return result


_SAMESITE = ("lax", "strict", "none")
_EPOCH = "Thu, 01 Jan 1970 00:00:00 GMT"
_COOKIE_ATTRIBUTE = re.compile(r"[\x20-\x3a\x3c-\x7e]*")


def _is_latin_1(text: str) -> bool:
    try:
        text.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


class Response:
    """A buffered response.

    ``headers`` holds one value per name. Headers that repeat, such as
    ``set-cookie``, go through ``_append_header`` and are sent after them.
    """

    media_type: str | None = None
    _rendered_body: str | None = None
    _rendered_meta: Any = None

    def __init__(
        self,
        content: Any = b"",
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        media_type: str | None = None,
    ) -> None:
        self.status_code = status_code
        bodyless = _is_bodyless_status(status_code)
        self._init_headers(headers, None if bodyless else media_type or self.media_type)
        if bodyless:
            self.body = b""
            if status_code != 304:
                self.headers.pop("content-length", None)
            return
        self.body = self.render(content)
        if isinstance(content, str) and type(self).render is Response.render:
            self._rendered_body = content
        self.headers["content-length"] = str(len(self.body))

    def _init_headers(
        self, headers: dict[str, str] | None, media_type: str | None
    ) -> None:
        self.headers = _header_dict(headers, media_type)
        self._appended_headers: list[tuple[str, str]] = []
        self._rendered_body: str | None = None
        self._rendered_meta: Any = None

    def _append_header(self, key: str, value: str) -> None:
        """Send another ``key`` header, keeping any already set."""
        self._appended_headers.append((key.lower(), value))

    def set_cookie(
        self,
        key: str,
        value: str = "",
        *,
        max_age: int | timedelta | None = None,
        expires: datetime | int | timedelta | str | None = None,
        path: str | None = "/",
        domain: str | None = None,
        secure: bool = True,
        httponly: bool = True,
        samesite: Literal["lax", "strict", "none"] | None = "lax",
    ) -> None:
        """Add a ``set-cookie`` header; each call adds another.

        ``value`` may be any Latin-1 text and is quoted as needed; encode
        other text yourself (for example with ``urllib.parse.quote``).
        ``path``, ``domain`` and a string ``expires`` must be printable ASCII
        without ``;``. ``max_age`` and relative ``expires`` accept signed whole
        seconds or a ``timedelta``. ``expires`` also accepts an absolute datetime
        (naive means UTC) or an HTTP date string.
        """
        if not _is_latin_1(value):
            raise ValueError(f"cookie value must be Latin-1 text, not {value!r}")
        cookie: SimpleCookie = SimpleCookie()
        try:
            cookie[key] = value
        except CookieError as exc:
            raise ValueError(f"invalid cookie name {key!r}") from exc
        morsel = cookie[key]
        if max_age is not None:
            age = _integral_duration(max_age, "max_age")
            morsel["max-age"] = _whole_units(age, "max_age")
        if expires is not None and not isinstance(expires, (datetime, str)):
            relative = _integral_duration(expires, "expires")
            try:
                expires = datetime.fromtimestamp(time.time(), UTC) + relative
            except (OverflowError, OSError, ValueError) as exc:
                raise ValueError(
                    "invalid `expires`: relative HTTP date out of range"
                ) from exc
        if isinstance(expires, datetime):
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            expires = format_datetime(expires.astimezone(UTC), usegmt=True)
        for attribute, setting in (
            ("expires", expires),
            ("path", path),
            ("domain", domain),
        ):
            if setting is None:
                continue
            if isinstance(setting, str) and not _COOKIE_ATTRIBUTE.fullmatch(setting):
                raise ValueError(
                    f"cookie {attribute} must be printable ASCII without ';', "
                    f"not {setting!r}"
                )
            morsel[attribute] = setting
        morsel["secure"] = secure
        morsel["httponly"] = httponly
        if samesite is not None:
            if samesite.lower() not in _SAMESITE:
                raise ValueError(
                    f"samesite must be one of {_SAMESITE} or None, not {samesite!r}"
                )
            morsel["samesite"] = samesite.capitalize()
        self._append_header("set-cookie", morsel.OutputString())

    def delete_cookie(
        self, key: str, *, path: str | None = "/", domain: str | None = None
    ) -> None:
        """Expire cookie ``key``; ``path`` and ``domain`` must match the ones
        it was set with. It keeps ``set_cookie``'s default flags, since a
        browser may ignore a non-``Secure`` overwrite of a ``Secure`` cookie."""
        self.set_cookie(key, max_age=0, expires=_EPOCH, path=path, domain=domain)

    def render(self, content: Any) -> bytes:
        if content is None:
            return b""
        return content if isinstance(content, bytes) else str(content).encode()

    def _start_message(self) -> Message:
        return {
            "type": "http.response.start",
            "status": self.status_code,
            "headers": [
                (key.encode("latin-1"), value.encode("latin-1"))
                for key, value in [*self.headers.items(), *self._appended_headers]
            ],
        }

    async def __call__(
        self, receive: Receive, send: Send, *, include_body: bool = True
    ) -> None:
        await send(self._start_message())
        body = self.body if include_body else b""
        await send({"type": "http.response.body", "body": body})


class ErrorDetail(msgspec.Struct):
    """Default JSON payload for ``Failure`` instances created with a ``str``."""

    detail: str


def _type_param_mapping(obj: Any, args: tuple[Any, ...]) -> dict[Any, Any]:
    params = getattr(obj, "__type_params__", ()) or getattr(obj, "__parameters__", ())
    mapping: dict[Any, Any] = {}
    for i, param in enumerate(params):
        if i < len(args):
            mapping[param] = _substitute_typevars(args[i], mapping)
        elif hasattr(param, "has_default") and param.has_default():
            mapping[param] = _substitute_typevars(param.__default__, mapping)
        else:
            mapping[param] = Any
    return mapping


def _type_key(annotation: Any) -> Any:
    try:
        hash(annotation)
    except TypeError:
        return id(annotation)
    return annotation


def _unwrap_type(annotation: Any) -> Any:
    seen: set[Any] = set()
    while True:
        key = _type_key(annotation)
        if key in seen:
            return annotation
        seen.add(key)
        origin = get_origin(annotation)
        if origin is Annotated:
            annotation = get_args(annotation)[0]
        elif isinstance(annotation, TypeAliasType):
            annotation = _substitute_typevars(
                annotation.__value__, _type_param_mapping(annotation, ())
            )
        elif isinstance(origin, TypeAliasType):
            annotation = _substitute_typevars(
                origin.__value__, _type_param_mapping(origin, get_args(annotation))
            )
        else:
            return annotation


def _substitute_typevars(
    annotation: Any,
    mapping: dict[Any, Any],
    _seen: frozenset[Any] = frozenset(),
) -> Any:
    if not mapping:
        return annotation
    if isinstance(annotation, TypeVar):
        return mapping.get(annotation, annotation)
    if isinstance(annotation, TypeAliasType):
        key = _type_key(annotation)
        if key in _seen:
            return annotation
        return _substitute_typevars(annotation.__value__, mapping, _seen | {key})
    origin = get_origin(annotation)
    args = get_args(annotation) if origin is not None else ()
    if not args:
        return annotation
    if origin is Annotated:
        base, *meta = args
        return Annotated[_substitute_typevars(base, mapping, _seen), *meta]
    new_args = tuple(_substitute_typevars(arg, mapping, _seen) for arg in args)
    if new_args == args:
        return annotation
    if origin in (types.UnionType, Union):
        return functools.reduce(operator.or_, new_args)
    return origin[new_args] if len(new_args) > 1 else origin[new_args[0]]


def resolve_outcome_content(annotation: Any) -> Any:
    """Resolve ``T`` in ``Outcome[T]`` for an ``Outcome`` subclass or alias."""
    annotation = _unwrap_type(annotation)
    origin = get_origin(annotation)
    cls = origin or annotation
    args = get_args(annotation) if origin is not None else ()
    if cls is Outcome:
        return args[0] if args else Any
    mapping = _type_param_mapping(cls, args)
    for base in types.get_original_bases(cls):
        base_cls = get_origin(base) or base
        if isinstance(base_cls, type) and issubclass(base_cls, Outcome):
            return resolve_outcome_content(_substitute_typevars(base, mapping))
    return Any


def _is_bodyless_status(status: int) -> bool:
    return 100 <= status < 200 or status in (204, 304)


class Outcome[T](Response):
    """A ``Response`` whose status is fixed by its class and whose payload is typed."""

    status: ClassVar[int]
    media_type: str | None = "application/json"
    content: T

    def __init__(self, content: T, *, headers: dict[str, str] | None = None) -> None:
        status = getattr(type(self), "status", None)
        if not isinstance(status, int) or isinstance(status, bool):
            raise TypeError(
                f"{type(self).__name__} has no `status`; instantiate a subclass"
            )
        self.content = content
        self.status_code = status
        bodyless_status = _is_bodyless_status(status)
        bodyless = bodyless_status or content is None
        self.body = b"" if bodyless else self.render(content)
        self.headers = _header_dict(headers, None if bodyless else self.media_type)
        self._appended_headers = []
        if not bodyless_status:
            self.headers["content-length"] = str(len(self.body))

    def render(self, content: Any) -> bytes:
        return msgspec.json.encode(content, enc_hook=_pydantic_enc_hook)


_active_failure_alias: ContextVar[Any] = ContextVar(
    "chano_active_failure_alias", default=None
)


class _FailureGenericAlias(types.GenericAlias):
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        origin = self.__origin__
        assert isinstance(origin, type)
        token = _active_failure_alias.set(self)
        try:
            result = origin(*args, **kwargs)
        finally:
            _active_failure_alias.reset(token)
        result.__orig_class__ = self
        return result


class Failure[T = ErrorDetail](Outcome[T], Exception):
    """A 4xx or 5xx outcome. Return it (checked) or raise it (from deep code)."""

    if not TYPE_CHECKING:

        def __class_getitem__(cls, item: Any) -> Any:
            alias = super().__class_getitem__(item)
            origin, args = get_origin(alias), get_args(alias)
            if origin is cls and args:
                return _FailureGenericAlias(origin, args)
            return alias

        def __new__(cls, *args: Any, **kwargs: Any) -> Any:
            obj = Exception.__new__(cls)
            alias = _active_failure_alias.get()
            if alias is not None and get_origin(alias) is cls:
                _active_failure_alias.set(None)
                obj._failure_target = alias
            return obj

    @overload
    def __init__(
        self: Failure[ErrorDetail],
        content: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None: ...
    @overload
    def __init__(
        self, content: T, *, headers: dict[str, str] | None = None
    ) -> None: ...
    def __init__(self, content: Any, *, headers: dict[str, str] | None = None) -> None:
        target = self.__dict__.pop("_failure_target", type(self))
        if (
            isinstance(content, str)
            and _unwrap_type(resolve_outcome_content(target)) is ErrorDetail
        ):
            content = ErrorDetail(detail=content)
        Outcome.__init__(self, content, headers=headers)
        detail = content.detail if isinstance(content, ErrorDetail) else content
        Exception.__init__(self, f"{self.status_code}: {detail}")


class JSONResponse(Response):
    """Serializes Structs, dataclasses, attrs, BaseModels, datetimes, etc. as JSON."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return msgspec.json.encode(content, enc_hook=_pydantic_enc_hook)


class HTMLResponse(Response):
    """A buffered ``text/html; charset=utf-8`` response from a ``str`` or ``bytes``."""

    media_type = "text/html"


class PlainTextResponse(Response):
    """A buffered ``text/plain; charset=utf-8`` response from a ``str`` or ``bytes``."""

    media_type = "text/plain"


class RedirectResponse(Response):
    """An empty response redirecting to ``url`` through the ``location`` header.

    The default ``307`` keeps the method and body; pass ``303`` to follow a
    form post with a ``GET``. Characters not allowed in a URL are
    percent-encoded.
    """

    def __init__(
        self, url: str, status_code: int = 307, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(status_code=status_code, headers=headers)
        self.headers["location"] = quote(url, safe=":/?#[]@!$&'()*+,;=%")


_DONE: Any = object()


class _ThreadedIterator:
    """Advance a sync iterator in a worker thread, as an async iterator.

    Cancelling ``__anext__`` leaves the in-flight ``next()`` running (threads
    cannot be interrupted); ``aclose`` waits for it before closing, since a
    generator cannot be closed while it is executing.
    """

    def __init__(self, iterable: Iterable[Any]) -> None:
        self._iterator = iter(iterable)
        self._pending: asyncio.Future[Any] | None = None

    def __aiter__(self) -> _ThreadedIterator:
        return self

    async def __anext__(self) -> Any:
        self._pending = asyncio.ensure_future(
            asyncio.to_thread(next, self._iterator, _DONE)
        )
        item = await asyncio.shield(self._pending)
        self._pending = None
        if item is _DONE:
            raise StopAsyncIteration
        return item

    async def aclose(self) -> None:
        if self._pending is not None:
            await asyncio.wait([self._pending])
        if close := getattr(self._iterator, "close", None):
            await asyncio.to_thread(close)


def _async_iterator(content: AsyncIterable[Any] | Iterable[Any]) -> AsyncIterator[Any]:
    if isinstance(content, AsyncIterable):
        return aiter(content)
    return _ThreadedIterator(content)


async def _aclose(iterator: AsyncIterator[Any]) -> None:
    if aclose := getattr(iterator, "aclose", None):
        await aclose()


async def _stop(iterator: AsyncIterator[Any], *tasks: asyncio.Future[Any]) -> None:
    """Cancel ``tasks`` and wait for them to stop before closing ``iterator``:
    an async generator cannot be closed while a task is still running it."""
    for task in tasks:
        task.cancel()
    await asyncio.wait(tasks)
    await _aclose(iterator)


async def _run_to_completion(cleanup: Coroutine[Any, Any, None]) -> None:
    """Await ``cleanup`` even if the caller is cancelled meanwhile, then
    re-raise that ``CancelledError``."""
    task = asyncio.ensure_future(cleanup)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    task.result()


class StreamingResponse(Response):
    """Stream ``content``, an async or sync iterable of ``bytes`` or ``str``.

    No ``content-length`` is sent. A client disconnect cancels the producer
    and closes the iterator.
    """

    def __init__(
        self,
        content: AsyncIterable[bytes | str] | Iterable[bytes | str],
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        media_type: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.content = content
        self._init_headers(headers, media_type or self.media_type)
        self.headers.pop("content-length", None)

    async def __call__(
        self, receive: Receive, send: Send, *, include_body: bool = True
    ) -> None:
        await send(self._start_message())
        if not include_body:
            # Never touch the content, so a HEAD costs no producer work.
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return
        iterator = _async_iterator(self.content)
        stream = asyncio.ensure_future(self._stream(iterator, send))
        listen = asyncio.ensure_future(self._listen_for_disconnect(receive))
        try:
            await asyncio.wait([stream, listen], return_when="FIRST_COMPLETED")
        finally:
            await _run_to_completion(_stop(iterator, stream, listen))
        for task in (stream, listen):
            if not task.cancelled() and (error := task.exception()):
                from chano.exceptions import ClientDisconnect

                if isinstance(error, ClientDisconnect):
                    continue
                raise error

    @staticmethod
    async def _stream(iterator: AsyncIterator[bytes | str], send: Send) -> None:
        async for chunk in iterator:
            body = chunk.encode() if isinstance(chunk, str) else bytes(chunk)
            await send({"type": "http.response.body", "body": body, "more_body": True})
            # Yield even if the producer and `send` never suspend, so the
            # disconnect listener gets to run.
            await asyncio.sleep(0)
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    @staticmethod
    async def _listen_for_disconnect(receive: Receive) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass


# @lat: [[handlers#Duration units]]
@dataclass(init=False, slots=True)
class ServerSentEvent:
    """One SSE event. Non-string data is JSON-encoded; omit it for no data.

    ``retry`` is a nonnegative number of whole milliseconds or a ``timedelta``.
    """

    data: Any
    event: str | None
    id: str | None
    retry: timedelta | None

    def __init__(
        self,
        data: Any = msgspec.UNSET,
        event: str | None = None,
        id: str | None = None,
        retry: int | timedelta | None = None,
    ) -> None:
        for field, value in (("event", event), ("id", id)):
            if value is not None and ("\n" in value or "\r" in value):
                raise ValueError(f"SSE {field} must not contain a newline")
        self.data = data
        self.event = event
        self.id = id
        self.retry = (
            None
            if retry is None
            else _integral_duration(retry, "retry", unit=_MILLISECOND, minimum=_ZERO)
        )

    def encode(self) -> bytes:
        """The event's wire framing, ending in a blank line."""
        lines = [
            f"{field}: {value}"
            for field, value in (("event", self.event), ("id", self.id))
            if value is not None
        ]
        if self.retry is not None:
            retry_ms = _whole_units(self.retry, "retry", unit=_MILLISECOND)
            lines.append(f"retry: {retry_ms}")
        if self.data is not msgspec.UNSET:
            data = self.data
            if not isinstance(data, str):
                data = msgspec.json.encode(data, enc_hook=_pydantic_enc_hook).decode()
            lines.extend(f"data: {line}" for line in re.split(r"\r\n|\r|\n", data))
        return ("\n".join(lines) + "\n\n").encode()


_PING = b": ping\n\n"


class SSEResponse(StreamingResponse):
    """Server-sent events from an async or sync iterable.

    Each event is a ``ServerSentEvent``, a ``str`` (the data) or any value
    ``msgspec`` can JSON-encode. Set ``ping`` to a positive interval in seconds
    or a ``timedelta`` to send keepalive comments.
    """

    def __init__(
        self,
        events: AsyncIterable[Any] | Iterable[Any],
        ping: float | timedelta | None = None,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        interval = _positive_interval(ping, "ping") if ping is not None else None
        headers = {key.lower(): value for key, value in (headers or {}).items()}
        headers["content-type"] = "text/event-stream"
        headers["cache-control"] = "no-cache"
        super().__init__(self._frames(events, interval), status_code, headers)

    @staticmethod
    async def _frames(
        events: AsyncIterable[Any] | Iterable[Any], interval: timedelta | None
    ) -> AsyncIterator[bytes]:
        iterator = _async_iterator(events)
        loop = asyncio.get_running_loop()
        ping = interval.total_seconds() if interval is not None else None
        next_ping = None if ping is None else loop.time() + ping
        pending: asyncio.Future[Any] | None = None
        try:
            while True:
                if pending is None:
                    pending = asyncio.ensure_future(anext(iterator))
                timeout = None if next_ping is None else max(next_ping - loop.time(), 0)
                done, _ = await asyncio.wait([pending], timeout=timeout)
                if not done:
                    assert ping is not None and next_ping is not None
                    next_ping += ping
                    yield _PING
                    continue
                try:
                    event = pending.result()
                except StopAsyncIteration:
                    return
                finally:
                    pending = None
                if not isinstance(event, ServerSentEvent):
                    event = ServerSentEvent(data=event)
                yield event.encode()
        finally:
            if pending is not None:
                pending.cancel()
                await asyncio.wait([pending])
            await _aclose(iterator)


ASSET_MANIFEST_FILE = "_chano_asset_manifest.json"

_active_asset_manifest: ContextVar[Mapping[str, str] | None] = ContextVar(
    "chano_active_asset_manifest", default=None
)
_DISK_HASH_CACHE: dict[Path, tuple[int, int, str]] = {}
_MANIFEST_FILE_CACHE: dict[Path, tuple[int, int, dict[str, str]]] = {}


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8]


@contextmanager
def _asset_manifest_scope(manifest: Mapping[str, str] | None) -> Generator[None]:
    token = _active_asset_manifest.set(manifest)
    try:
        yield
    finally:
        _active_asset_manifest.reset(token)


def _load_manifest_file(path: Path) -> dict[str, str]:
    st = path.stat()
    resolved = path.resolve()
    cached = _MANIFEST_FILE_CACHE.get(resolved)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw.items()
    ):
        raise ValueError(f"invalid asset manifest in {path}: expected string mapping")
    _MANIFEST_FILE_CACHE[resolved] = (st.st_mtime_ns, st.st_size, raw)
    return raw


def _find_manifest_file() -> dict[str, str] | None:
    candidates = [Path(ASSET_MANIFEST_FILE)]
    entrypoint = os.environ.get("__VC_HANDLER_ENTRYPOINT_ABS")
    if entrypoint:
        candidates.append(Path(entrypoint).parent / ASSET_MANIFEST_FILE)
    for candidate in candidates:
        try:
            return _load_manifest_file(candidate)
        except OSError:
            continue
    return None


def _hash_file_cached(candidate: Path, mtime_ns: int, size: int) -> str:
    cached = _DISK_HASH_CACHE.get(candidate)
    if cached is not None and cached[0] == mtime_ns and cached[1] == size:
        return cached[2]
    digest = _hash_bytes(candidate.read_bytes())
    _DISK_HASH_CACHE[candidate] = (mtime_ns, size, digest)
    return digest


def static_url(
    path: str,
    *,
    base_path: str = "",
    public_dir: str | Path | None = "public",
    hash: bool = True,
    manifest: str | Path | Mapping[str, str] | None = None,
) -> str:
    """Return the URL for a static asset, optionally suffixed with ``?v=<hash>``.

    When ``hash`` is true and an asset manifest is present (passed explicitly,
    active for a built function or prerender, or found at
    ``_chano_asset_manifest.json``), the digest is read from the manifest and
    unknown paths raise ``FileNotFoundError``. Without a manifest, ``path`` is
    hashed from ``public_dir`` on disk and cached by modification time.
    """
    prefix = normalize_base_path(base_path)
    clean_path = path.lstrip("/")
    url = f"{prefix}/{clean_path}"
    if not hash:
        return url

    resolved_manifest: Mapping[str, str] | None
    if isinstance(manifest, Mapping):
        resolved_manifest = manifest
    elif manifest is not None:
        resolved_manifest = _load_manifest_file(Path(manifest))
    elif (active := _active_asset_manifest.get()) is not None:
        resolved_manifest = active
    else:
        resolved_manifest = _find_manifest_file()

    if resolved_manifest is not None:
        digest = resolved_manifest.get(clean_path)
        if digest is None:
            digest = resolved_manifest.get(f"/{clean_path}")
        if digest is None:
            raise FileNotFoundError(
                f"static asset {path!r} not found in asset manifest"
            )
        return f"{url}?v={digest}"

    if public_dir is not None:
        root = Path(public_dir).resolve()
        candidate = (root / clean_path).resolve()
        if candidate.is_relative_to(root):
            try:
                st = candidate.stat()
            except OSError:
                return url
            if stat.S_ISREG(st.st_mode):
                digest = _hash_file_cached(candidate, st.st_mtime_ns, st.st_size)
                return f"{url}?v={digest}"
    return url
