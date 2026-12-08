import asyncio
import threading
from datetime import timedelta

import msgspec
import pytest
from hypothesis import given
from hypothesis import strategies as st

from chano import (
    Chano,
    ClientDisconnect,
    Request,
    ServerSentEvent,
    SSEResponse,
    StreamingResponse,
)
from tests.helpers import (
    asgi,
    body_messages,
    http_scope,
    stream_app,
    wait_for_disconnect,
)


def post_app(handler):
    app = Chano(docs=False)
    app.add_route("/s", handler, ["POST"])
    return app


def upload(chunks, after=wait_for_disconnect):
    messages = iter(
        {"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
        for i, chunk in enumerate(chunks)
    )

    async def receive():
        if (message := next(messages, None)) is not None:
            return message
        return await after()

    return receive


def frames(sent):
    return [(m["body"], m["more_body"]) for m in body_messages(sent)]


def echo(request: Request):
    return StreamingResponse(request.stream())


def delayed_echo(request: Request):
    async def produce():
        await asyncio.sleep(0)
        async for chunk in request.stream():
            yield chunk

    return StreamingResponse(produce())


def event_echo(request: Request):
    return SSEResponse(request.stream())


@pytest.mark.parametrize(
    ("handler", "expected"),
    [
        (echo, [b"one", b"two"]),
        (delayed_echo, [b"one", b"two"]),
        (event_echo, [b'data: "b25l"\n\n', b'data: "dHdv"\n\n']),
    ],
)
def test_upload_echo_is_full_duplex(handler, expected):
    first_echo = asyncio.Event()
    incoming = upload([b"one", b"", b"two"])

    async def receive():
        msg = await incoming()
        if msg["body"] == b"two":
            await first_echo.wait()
        return msg

    def on_send(sent):
        if sent[-1].get("body") == expected[0]:
            first_echo.set()

    sent = asgi(post_app(handler)).post("/s", receive=receive, on_send=on_send)
    assert sent[0]["status"] == 200
    assert frames(sent) == [(body, True) for body in expected] + [(b"", False)]


def test_event_feed_keeps_idle_connection_alive_then_resumes():
    started = asyncio.Event()
    resume = asyncio.Event()

    async def events():
        yield ServerSentEvent(event="update", id="7", retry=1500, data="started")
        await resume.wait()
        yield "done"

    def on_send(sent):
        body = sent[-1].get("body", b"")
        if body.startswith(b"event: update\n"):
            started.set()
        if started.is_set() and body == b": ping\n\n":
            resume.set()

    app = stream_app(
        lambda: SSEResponse(
            events(),
            ping=timedelta(milliseconds=10),
            headers={
                "Content-Type": "text/plain",
                "Cache-Control": "public",
                "X-Trace": "t",
            },
        )
    )
    sent = asgi(app).get("/s", receive=wait_for_disconnect, on_send=on_send)
    headers = dict(sent[0]["headers"])
    assert headers[b"content-type"] == b"text/event-stream"
    assert headers[b"cache-control"] == b"no-cache"
    assert headers[b"x-trace"] == b"t"
    body = [m["body"] for m in body_messages(sent)]
    assert [frame for frame in body if frame != b": ping\n\n"] == [
        b"event: update\nid: 7\nretry: 1500\ndata: started\n\n",
        b"data: done\n\n",
        b"",
    ]


@given(st.lists(st.binary(max_size=32) | st.text(max_size=32), max_size=8))
def test_streamed_chunks_preserve_boundaries_and_utf8(chunks):
    sent = asgi(
        stream_app(
            lambda: StreamingResponse(
                iter(chunks),
                status_code=201,
                media_type="text/plain",
                headers={"Content-Length": "99", "X-Trace": "t"},
            )
        )
    ).get("/s", receive=wait_for_disconnect)
    assert sent[0]["status"] == 201
    headers = dict(sent[0]["headers"])
    assert b"content-length" not in headers
    assert headers[b"content-type"] == b"text/plain; charset=utf-8"
    assert headers[b"x-trace"] == b"t"
    assert frames(sent) == [
        (c.encode() if isinstance(c, str) else c, True) for c in chunks
    ] + [(b"", False)]


async def unexpected_receive():
    raise AssertionError("read past the terminal request body")


@given(st.lists(st.binary(max_size=32), min_size=1, max_size=8))
def test_raw_upload_preserves_only_nonempty_chunks(chunks):
    request = Request(http_scope("POST", "/s"), upload(chunks, unexpected_receive))
    assert asyncio.run(read_stream(request)) == [c for c in chunks if c]


@given(st.lists(st.binary(max_size=32), min_size=1, max_size=8))
def test_buffered_upload_replays_as_one_chunk(chunks):
    async def read():
        request = Request(http_scope("POST", "/s"), upload(chunks, unexpected_receive))
        payload = b"".join(chunks)
        assert await request.body() == payload
        for _ in range(2):
            assert [part async for part in request.stream()] == (
                [payload] if payload else []
            )

    asyncio.run(read())


@given(
    st.lists(
        st.text(
            alphabet=st.characters(
                exclude_characters="\r\n", exclude_categories=("Cs",)
            ),
            max_size=20,
        ),
        min_size=1,
        max_size=6,
    ),
    st.sampled_from(["\n", "\r\n", "\r"]),
)
def test_sse_data_lines_preserve_event_boundaries(lines, separator):
    frame = ServerSentEvent(data=separator.join(lines)).encode().decode()
    assert frame.split("\n") == [*(f"data: {line}" for line in lines), "", ""]


class Point(msgspec.Struct):
    x: int


def test_sync_event_feed_distinguishes_json_null_from_absent_data():
    events = [
        Point(1),
        None,
        ServerSentEvent(data=None),
        ServerSentEvent(event="tick"),
        ServerSentEvent(),
    ]
    sent = asgi(stream_app(lambda: SSEResponse(events))).get(
        "/s", receive=wait_for_disconnect
    )
    assert [m["body"] for m in body_messages(sent)] == [
        b'data: {"x":1}\n\n',
        b"data: null\n\n",
        b"data: null\n\n",
        b"event: tick\n\n",
        b"\n\n",
        b"",
    ]


@pytest.mark.parametrize("kwargs", [{"event": "a\nb"}, {"id": "1\r2"}])
def test_sse_single_line_fields_reject_newlines(kwargs):
    with pytest.raises(ValueError, match="newline"):
        ServerSentEvent(**kwargs)


@pytest.mark.parametrize(
    "ping", [0, -1, True, 4e-7, 1e100, float("nan"), float("inf"), float("-inf")]
)
def test_sse_rejects_invalid_ping(ping):
    with pytest.raises(ValueError, match="ping"):
        SSEResponse([], ping=ping)


class NeverIterate:
    def __iter__(self):
        raise AssertionError("started a producer for HEAD")


class NeverAsyncIterate:
    def __aiter__(self):
        raise AssertionError("started a producer for HEAD")


@pytest.mark.parametrize("response", [StreamingResponse, SSEResponse])
@pytest.mark.parametrize("producer", [NeverIterate, NeverAsyncIterate])
def test_head_skips_producer(response, producer):
    sent = asgi(
        stream_app(lambda: response(producer(), headers={"X-Trace": "t"}))
    ).request("HEAD", "/s", receive=wait_for_disconnect)
    assert sent[0]["status"] == 200
    assert dict(sent[0]["headers"])[b"x-trace"] == b"t"
    assert frames(sent) == [(b"", False)]


async def read_stream(request):
    return [part async for part in request.stream()]


@pytest.mark.parametrize("reader", [read_stream, Request.body])
def test_unbuffered_upload_has_one_reader(reader):
    async def read():
        request = Request(
            http_scope("POST", "/s"), upload([b"abc"], unexpected_receive)
        )
        assert await read_stream(request) == [b"abc"]
        with pytest.raises(RuntimeError, match="Stream consumed"):
            await reader(request)

    asyncio.run(read())


def partial_upload():
    messages = iter(
        [
            {"type": "http.request", "body": b"first", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )

    async def receive():
        return next(messages)

    return receive


@pytest.mark.parametrize("reader", [read_stream, Request.body])
def test_partial_upload_signals_disconnect(reader):
    async def read():
        with pytest.raises(ClientDisconnect):
            await reader(Request(http_scope("POST", "/s"), partial_upload()))

    asyncio.run(read())


def test_interrupted_echo_exits_cleanly():
    sent = asgi(post_app(echo)).post("/s", receive=partial_upload())
    assert frames(sent) == [(b"first", True)]


def test_disconnect_reaches_response_even_if_producer_catches_it():
    closed = asyncio.Event()

    def handler(request: Request):
        async def produce():
            try:
                async for chunk in request.stream():
                    yield chunk
            except ClientDisconnect:
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        return StreamingResponse(produce())

    sent = asgi(post_app(handler)).post("/s", receive=partial_upload())
    assert frames(sent) == [(b"first", True)]
    assert closed.is_set()


async def pause_on_terminal(request):
    async for chunk in request.stream():
        yield chunk
        await asyncio.Event().wait()


async def continue_after_upload(request):
    async for chunk in request.stream():
        yield chunk
    yield b"tick"
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    ("produce", "expected"),
    [(pause_on_terminal, [b"only"]), (continue_after_upload, [b"only", b"tick"])],
)
def test_disconnect_after_last_upload_chunk_stops_response(produce, expected):
    disconnect = asyncio.Event()

    async def after():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    def handler(request: Request):
        return StreamingResponse(produce(request))

    def on_send(sent):
        if sent[-1].get("body") == expected[-1]:
            disconnect.set()

    sent = asgi(post_app(handler)).post(
        "/s", receive=upload([b"only"], after), on_send=on_send
    )
    assert frames(sent) == [(part, True) for part in expected]


def test_disconnect_waits_for_blocked_sync_producer_to_close():
    async def run():
        loop = asyncio.get_running_loop()
        blocked = asyncio.Event()
        release = threading.Event()
        closed = threading.Event()

        def produce():
            try:
                yield "first"
                loop.call_soon_threadsafe(blocked.set)
                assert release.wait(2), "producer stalled the event loop"
                yield "second"
            finally:
                closed.set()

        async def receive():
            await blocked.wait()
            loop.call_soon(release.set)
            return {"type": "http.disconnect"}

        producer = produce()
        app = stream_app(lambda: StreamingResponse(producer))
        sent = await asgi(app).request_async("GET", "/s", receive=receive)
        assert frames(sent) == [(b"first", True)]
        assert closed.is_set()

    asyncio.run(asyncio.wait_for(run(), timeout=5))


async def fast_producer(closed):
    try:
        for _ in range(1000):
            yield "tick"
    finally:
        closed.set()


def test_disconnect_interrupts_fast_async_producer():
    async def run():
        first_chunk = asyncio.Event()
        closed = asyncio.Event()
        count = 0
        producer = fast_producer(closed)

        async def receive():
            await first_chunk.wait()
            return {"type": "http.disconnect"}

        def observe(sent):
            nonlocal count
            msg = sent[-1]
            if msg["type"] == "http.response.body":
                assert msg["more_body"]
                count += 1
                first_chunk.set()

        app = stream_app(lambda: StreamingResponse(producer))
        await asgi(app).request_async("GET", "/s", receive=receive, on_send=observe)
        assert 0 < count < 1000
        assert closed.is_set()

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_receive_failure_closes_suspended_producer_and_propagates():
    started = asyncio.Event()
    closed = asyncio.Event()

    async def produce():
        try:
            yield b"first"
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def receive():
        await started.wait()
        raise RuntimeError("receive failed")

    with pytest.raises(RuntimeError, match="receive failed"):
        asgi(stream_app(lambda: StreamingResponse(produce()))).get(
            "/s", receive=receive
        )
    assert closed.is_set()


def test_streaming_response_cancel_during_disconnect_cleanup():
    async def run():
        disconnect = asyncio.Event()
        cleanup_started = asyncio.Event()
        release = asyncio.Event()
        cleaned: list = []

        async def producer():
            try:
                yield "first"
                await asyncio.Event().wait()  # suspended inside the generator
            finally:
                cleanup_started.set()
                await release.wait()
                cleaned.append(True)

        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}

        def observe(sent):
            if sent[-1].get("body") == b"first":
                disconnect.set()

        app = stream_app(lambda: StreamingResponse(producer()))

        async def serve():
            try:
                await asgi(app).request_async(
                    "GET", "/s", receive=receive, on_send=observe
                )
            finally:
                assert cleaned == [True], "request exited before producer cleanup"

        request = asyncio.create_task(serve())
        await cleanup_started.wait()
        request.cancel()
        asyncio.get_running_loop().call_soon(release.set)
        with pytest.raises(asyncio.CancelledError):
            await request

    asyncio.run(asyncio.wait_for(run(), timeout=5))


def test_streaming_response_request_stream_backpressure():
    """While send() is blocked on chunk 1, receive() is not drained ahead."""

    async def run():
        chunks = [b"first", b"last"]
        incoming = upload(chunks)
        first_sent = asyncio.Event()

        async def receive():
            message = await incoming()
            if message["body"] == b"last":
                assert first_sent.is_set(), "read ahead while first send was blocked"
            return message

        async def observe(sent):
            if sent[-1].get("body") == b"first":
                release = asyncio.Event()
                asyncio.get_running_loop().call_soon(release.set)
                await release.wait()
                first_sent.set()

        sent = await asgi(post_app(echo)).request_async(
            "POST", "/s", receive=receive, on_send=observe
        )
        assert frames(sent) == [(b"first", True), (b"last", True), (b"", False)]

    asyncio.run(asyncio.wait_for(run(), timeout=5))


@pytest.mark.parametrize("milliseconds", [0, 1500])
def test_sse_retry_uses_milliseconds_and_preserves_positional_construction(
    milliseconds,
):
    duration = timedelta(milliseconds=milliseconds)
    event = ServerSentEvent(None, "tick", "1", duration)
    assert isinstance(event, ServerSentEvent)
    assert event.retry == duration
    assert event.encode() == ServerSentEvent(None, "tick", "1", milliseconds).encode()
    assert (
        event.encode()
        == f"event: tick\nid: 1\nretry: {milliseconds}\ndata: null\n\n".encode()
    )


@given(st.integers(min_value=0, max_value=86_400_000))
def test_sse_retry_frames_agree_for_integer_and_duration(milliseconds):
    assert (
        ServerSentEvent(retry=milliseconds).encode()
        == ServerSentEvent(retry=timedelta(milliseconds=milliseconds)).encode()
        == f"retry: {milliseconds}\n\n".encode()
    )


@pytest.mark.parametrize("retry", [-1, True, 1.5, 10**100, timedelta(microseconds=1)])
def test_sse_retry_rejects_invalid_whole_milliseconds(retry):
    with pytest.raises(ValueError, match="retry"):
        ServerSentEvent(retry=retry)
