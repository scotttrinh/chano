import asyncio
from dataclasses import dataclass

import httpx
import pytest

from chano import (
    Boundary,
    Chano,
    Layout,
    LayoutMatch,
    Rendered,
    represent_html,
    represent_json,
)
from chano.requests import Request
from chano.responses import Response, SSEResponse, StreamingResponse
from chano.status import OK, Accepted
from chano_htmx import Fragment, Partial, layout


@dataclass(frozen=True)
class PageMeta:
    title: str
    section: str = "main"


# @lat: [[tests#Chano HTMX#HTMX-aware core layout rules]]
def test_layout_returns_core_layout_and_matches_htmx4_headers():
    expected_vary = (
        "HX-Request",
        "HX-Request-Type",
        "HX-Boosted",
        "HX-History-Restore-Request",
        "HX-Target",
    )

    def root_shell(body: str, meta: PageMeta) -> str:
        return f"<html><title>{meta.title}</title><body>{body}</body></html>"

    def console_shell(body: str, meta: PageMeta) -> str:
        return (
            f"<div data-section='{meta.section}'>"
            f"<main id='console-main'>{body}</main></div>"
        )

    def on_console_slot(meta: PageMeta) -> Fragment:
        return Fragment(
            f"<title>{meta.title}</title>",
            Partial(meta.section, target="#nav", swap="innerHTML"),
        )

    root_layout = layout(root_shell)
    console_layout = layout(
        console_shell,
        slot="#console-main",
        on_slot=on_console_slot,
    )

    assert isinstance(root_layout, Layout)
    assert root_layout.media_type == "text/html"
    assert root_layout.vary == expected_vary
    assert console_layout.on_slot is on_console_slot
    assert console_layout.vary == expected_vary

    root_b = Boundary(layouts=(root_layout,))
    console_b = Boundary(layouts=(console_layout,))

    def view(data: dict[str, str]) -> Rendered[PageMeta]:
        return Rendered(
            f"<p>{data['msg']}</p>",
            meta=PageMeta(title="Incidents", section="incidents"),
        )

    @represent_html(view)
    @represent_json
    async def incidents() -> OK[dict[str, str]]:
        return OK({"msg": "ok"})

    app = Chano()
    app.add_route("/incidents", incidents, ["GET"], boundaries=[root_b, console_b])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            full_doc = (
                "<html><title>Incidents</title><body>"
                "<div data-section='incidents'><main id='console-main'>"
                "<p>ok</p></main></div></body></html>"
            )

            # 1. Direct browser request -> FULL
            res = await client.get("/incidents", headers={"Accept": "text/html"})
            assert res.status_code == 200
            assert res.text == full_doc
            vary_tokens = {v.strip() for v in res.headers["vary"].split(",")}
            assert set(expected_vary).issubset(vary_tokens)

            # 2. HX-Request-Type: full -> FULL
            res_full = await client.get(
                "/incidents",
                headers={
                    "Accept": "text/html",
                    "HX-Request": "true",
                    "HX-Request-Type": "full",
                    "HX-Target": "body",
                },
            )
            assert res_full.text == full_doc

            # 3. HX-Boosted: true -> FULL
            res_boosted = await client.get(
                "/incidents",
                headers={
                    "Accept": "text/html",
                    "HX-Request": "true",
                    "HX-Boosted": "true",
                },
            )
            assert res_boosted.text == full_doc

            # 4. HX-History-Restore-Request: true -> FULL
            res_history = await client.get(
                "/incidents",
                headers={
                    "Accept": "text/html",
                    "HX-Request": "true",
                    "HX-History-Restore-Request": "true",
                },
            )
            assert res_history.text == full_doc

            # 5. Partial targeting slot (tag#id matching #id) -> SLOT + on_slot
            res_slot = await client.get(
                "/incidents",
                headers={
                    "Accept": "text/html",
                    "HX-Request": "true",
                    "HX-Request-Type": "partial",
                    "HX-Target": "main#console-main",
                },
            )
            assert res_slot.text == (
                "<p>ok</p>"
                "&lt;title&gt;Incidents&lt;/title&gt;"
                '<hx-partial hx-target="#nav" hx-swap="innerHTML">'
                "incidents</hx-partial>"
            )
            vary_slot = {v.strip() for v in res_slot.headers["vary"].split(",")}
            assert set(expected_vary).issubset(vary_slot)

            # 6. Partial targeting exact slot value -> SLOT
            res_slot_exact = await client.get(
                "/incidents",
                headers={
                    "Accept": "text/html",
                    "HX-Request": "true",
                    "HX-Request-Type": "partial",
                    "HX-Target": "#console-main",
                },
            )
            assert res_slot_exact.text == res_slot.text

            # 7. Partial targeting something else -> PARTIAL (unwrapped, no on_slot)
            res_partial = await client.get(
                "/incidents",
                headers={
                    "Accept": "text/html",
                    "HX-Request": "true",
                    "HX-Request-Type": "partial",
                    "HX-Target": "div#other",
                },
            )
            assert res_partial.text == "<p>ok</p>"

            # 8. JSON request is not wrapped by HTML layouts
            res_json = await client.get(
                "/incidents", headers={"Accept": "application/json"}
            )
            assert res_json.headers["content-type"].startswith("application/json")
            assert res_json.json() == {"msg": "ok"}

    asyncio.run(run())


def test_layout_skips_bodyless_streaming_and_sse_responses():
    root_b = Boundary(layouts=(layout(lambda body: f"<html>{body}</html>"),))
    app = Chano()

    async def stream_data() -> StreamingResponse:
        return StreamingResponse(iter([b"<p>chunk</p>"]), media_type="text/html")

    async def sse_data() -> SSEResponse:
        return SSEResponse(iter(["<p>event</p>"]))

    async def no_content() -> Response:
        return Response(status_code=204)

    async def accepted_empty() -> Accepted:
        return Accepted()

    app.add_route("/stream", stream_data, ["GET"], boundaries=[root_b])
    app.add_route("/sse", sse_data, ["GET"], boundaries=[root_b])
    app.add_route("/empty", no_content, ["GET"], boundaries=[root_b])
    app.add_route("/accepted", accepted_empty, ["POST"], boundaries=[root_b])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            res_stream = await client.get("/stream")
            assert res_stream.text == "<p>chunk</p>"

            res_sse = await client.get("/sse")
            assert res_sse.headers["content-type"].startswith("text/event-stream")
            assert "data: <p>event</p>" in res_sse.text

            res_204 = await client.get("/empty")
            assert res_204.status_code == 204
            assert res_204.text == ""

            res_accepted = await client.post("/accepted")
            assert res_accepted.status_code == 202
            assert res_accepted.text == ""

    asyncio.run(run())


@pytest.mark.parametrize(
    ("headers", "slot", "expected"),
    [
        ({}, "#main", LayoutMatch.FULL),
        ({"HX-Request": "true", "HX-Request-Type": "full"}, "#main", LayoutMatch.FULL),
        ({"HX-Request": "true", "HX-Boosted": "true"}, "#main", LayoutMatch.FULL),
        (
            {"HX-Request": "true", "HX-Request-Type": "partial", "HX-Boosted": "true"},
            "#main",
            LayoutMatch.FULL,
        ),
        (
            {"HX-Request": "true", "HX-History-Restore-Request": "true"},
            "#main",
            LayoutMatch.FULL,
        ),
        (
            {
                "HX-Request": "true",
                "HX-Request-Type": "partial",
                "HX-Target": "main#main",
            },
            "#main",
            LayoutMatch.SLOT,
        ),
        (
            {
                "HX-Request": "true",
                "HX-Request-Type": "partial",
                "HX-Target": "div#other",
            },
            "#main",
            LayoutMatch.PARTIAL,
        ),
        (
            {
                "HX-Request": "true",
                "HX-Request-Type": "partial",
                "HX-Target": "main#main",
            },
            None,
            LayoutMatch.PARTIAL,
        ),
    ],
)
def test_layout_match_matrix(
    headers: dict[str, str], slot: str | None, expected: LayoutMatch
):
    async def empty_receive() -> dict[str, object]:
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        },
        empty_receive,
    )
    lay = layout(lambda body: body, slot=slot)
    assert lay.match(req) is expected
