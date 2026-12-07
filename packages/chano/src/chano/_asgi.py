from __future__ import annotations

from collections.abc import Mapping

from chano.requests import Message, Receive, Request, Scope, Send


def synthetic_post_request(
    path: str,
    *,
    body: bytes = b"",
    default_headers: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
) -> Request:
    merged: dict[str, str] = dict(default_headers) if default_headers else {}
    if headers:
        for key, value in headers.items():
            merged[key.lower()] = value
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (k.encode("latin-1"), v.encode("latin-1")) for k, v in merged.items()
        ],
    }
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return Request(scope, receive)


async def handle_noop_lifespan(receive: Receive, send: Send) -> None:
    while True:
        message = await receive()
        await send({"type": f"{message['type']}.complete"})
        if message["type"] == "lifespan.shutdown":
            return


def headers_from_scope(scope: Scope) -> dict[str, str]:
    return {
        raw_k.decode("latin-1").lower(): raw_v.decode("latin-1")
        for raw_k, raw_v in scope.get("headers", ())
    }
