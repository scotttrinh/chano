import asyncio
import gc
import subprocess
import sys
import threading
import weakref
from typing import Any

import pytest

from chano import Chano, StreamingResponse, after
from chano.build import build
from tests.helpers import (
    EXAMPLE,
    HOST_PYTHON,
    call_asgi,
    make_client,
    stream_scope,
    wait_for_disconnect,
    write_project,
)


def request_app(handler):
    app = Chano()
    app.add_route("/s", handler, ["GET"])
    return app


async def ignore_send(message):
    pass


def test_sync_handler_defers_callbacks_until_the_response_is_sent():
    events = []
    main_thread = threading.get_ident()

    def record_sync(label, *, fn):
        events.append((label, fn, threading.get_ident() != main_thread))

    async def record_async():
        events.append(("async", threading.get_ident() == main_thread))

    def handler():
        after(record_sync, "sync", fn="job")
        after(record_async)
        return "accepted"

    def observe(sent):
        if sent[-1]["type"] == "http.response.body" and not sent[-1].get("more_body"):
            events.append("sent")

    call_asgi(request_app(handler), wait_for_disconnect, on_send=observe)
    assert events == ["sent", ("sync", "job", True), ("async", True)]


def test_callback_errors_are_logged_without_changing_the_response_or_skipping_work(
    capsys,
):
    completed = []

    def nested_registration():
        after(completed.append, "nested")

    async def self_cancelled():
        raise asyncio.CancelledError("job cancelled")

    async def handler():
        after(nested_registration)
        after(self_cancelled)
        after(completed.append, "next")
        return {"accepted": True}

    response = make_client(request_app(handler))("GET", "/s")
    assert response.json() == {"accepted": True}
    assert completed == ["next"]
    err = capsys.readouterr().err
    assert "RuntimeError: after()" in err
    assert "CancelledError: job cancelled" in err


@pytest.mark.slow
def test_emitted_entrypoint_hands_deferred_work_to_wait_until(
    tmp_path, isolated_project_imports
):
    (tmp_path / "packages").mkdir()
    (tmp_path / "packages/chano").symlink_to(EXAMPLE.parents[1] / "packages/chano")
    project = write_project(
        tmp_path / "examples/jobs",
        {
            "pyproject.toml": (EXAMPLE / "pyproject.toml").read_text(),
            "uv.lock": (EXAMPLE / "uv.lock").read_text(),
            "app/notify/route.py": (
                "from pathlib import Path\nfrom chano import after\n\n"
                "def GET():\n"
                "    after(Path('receipt').write_text, 'sent')\n"
                "    return {'accepted': True}\n"
            ),
        },
    )
    output = build(
        project, platform=None, python=HOST_PYTHON, output=tmp_path / "deploy"
    )
    runner = """
import asyncio, json, site
from pathlib import Path
site.addsitedir('_vendor')
from _chano_entrypoint import app
from vercel_runtime.wait_until import begin_wait_until, finish_wait_until_async

async def run():
    collector = begin_wait_until()
    messages = []
    async def send(message):
        messages.append(message)
    async def receive():
        return {"type": "http.request", "body": b""}
    await app({"type": "http", "method": "GET", "path": "/notify", "headers": [],
               "query_string": b""}, receive, send)
    assert messages[0]["status"] == 200, messages
    assert json.loads(messages[-1]["body"]) == {"accepted": True}
    assert not Path('receipt').exists(), 'work ran without the platform draining it'
    await finish_wait_until_async(collector)
    assert Path('receipt').read_text() == 'sent'

asyncio.run(run())
"""
    result = subprocess.run(
        [sys.executable, "-ES", "-c", runner],
        cwd=output / "functions/notify.func",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_unknown_scheduler_is_rejected_at_app_creation():
    backend: Any = "wait_later"
    with pytest.raises(ValueError, match="after_backend"):
        Chano(after_backend=backend)


def test_closed_request_releases_payload_and_rejects_detached_registration():
    class Payload:
        pass

    async def run():
        release = asyncio.Event()
        detached = []
        payload_refs = []

        async def later():
            await release.wait()
            after(lambda: None)

        async def handler():
            obj = Payload()
            payload_refs.append(weakref.ref(obj))
            after(lambda payload: None, obj)
            detached.append(asyncio.create_task(later()))
            return "accepted"

        await request_app(handler)(stream_scope(), wait_for_disconnect, ignore_send)
        gc.collect()
        assert payload_refs[0]() is None
        release.set()
        with pytest.raises(RuntimeError, match="request"):
            await detached[0]

    with pytest.raises(RuntimeError, match="request"):
        after(lambda: None)
    asyncio.run(asyncio.wait_for(run(), 5))


def test_disconnect_drains_after_callbacks():
    completed = []
    disconnect = asyncio.Event()

    async def handler():
        after(completed.append, "disconnected")

        async def chunks():
            yield b"first"
            await asyncio.Event().wait()

        return StreamingResponse(chunks())

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    def observe(sent):
        if sent[-1].get("body") == b"first":
            disconnect.set()

    call_asgi(request_app(handler), receive, on_send=observe)
    assert completed == ["disconnected"]


def test_broken_send_drains_after_callbacks_but_propagates_the_error():
    completed = []

    async def handler():
        after(completed.append, "broken")
        return "accepted"

    def observe(sent):
        if sent[-1]["type"] == "http.response.body":
            raise BrokenPipeError("client gone")

    with pytest.raises(BrokenPipeError, match="client gone"):
        call_asgi(request_app(handler), wait_for_disconnect, on_send=observe)
    assert completed == ["broken"]


async def cancel_request_when(handler, started):
    request = asyncio.create_task(
        request_app(handler)(stream_scope(), wait_for_disconnect, ignore_send)
    )
    await started.wait()
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await request


def test_cancelling_in_handler_discards_queued_work():
    async def run():
        started = asyncio.Event()
        completed = []

        async def handler():
            after(completed.append, "unreachable")
            started.set()
            await asyncio.Event().wait()

        await cancel_request_when(handler, started)
        assert completed == []

    asyncio.run(asyncio.wait_for(run(), 5))


def test_callback_swallowing_cancellation_does_not_uncancel_the_request():
    async def run():
        started = asyncio.Event()
        completed = []

        async def callback():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                completed.append("swallowed")

        async def handler():
            after(callback)
            after(completed.append, "unreachable")
            return "accepted"

        await cancel_request_when(handler, started)
        assert completed == ["swallowed"]

    asyncio.run(asyncio.wait_for(run(), 5))
