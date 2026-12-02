import asyncio
from datetime import timedelta

import httpx
import msgspec
from markupsafe import Markup

from chano import Chano, SSEResponse
from chano_htmx import (
    OOB,
    Fragment,
    HxHeaders,
    Partial,
    hx_push_url,
    hx_redirect,
    hx_refresh,
    hx_trigger,
    sse_fragment,
    sync_sse_fragment,
)


def test_rendered_event_stream_carries_html_fragments_and_escaped_text():
    app = Chano()

    async def events() -> SSEResponse:
        return SSEResponse(
            [
                await sse_fragment(
                    Fragment(
                        Markup("<li>saved</li>"),
                        "<em>A & B</em>",
                        Partial("A & B", target="#count"),
                    ),
                    retry=timedelta(seconds=1.5),
                ),
                sync_sse_fragment(
                    "<p>done</p>", event="done", id="2", retry=timedelta(seconds=3)
                ),
            ]
        )

    app.add_route("/stream", events, ["GET"])

    async def read():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            res = await client.get("/stream", headers={"accept": "text/event-stream"})
            assert res.headers["content-type"].startswith("text/event-stream")
            first, last = res.text.strip().split("\n\n")
            assert (
                first
                == "retry: 1500\ndata: <li>saved</li>&lt;em&gt;A &amp; B&lt;/em&gt;"
                '<hx-partial hx-target="#count">A &amp; B</hx-partial>'
            )
            assert set(last.splitlines()) == {
                "event: done",
                "id: 2",
                "retry: 3000",
                "data: <p>done</p>",
            }

    asyncio.run(read())


def test_navigation_headers_encode_location_and_boolean_controls():
    headers = (
        HxHeaders()
        .location({"path": "/new", "target": "#main"})
        .replace_url("/new")
        .reselect("#body")
        .build()
    )
    assert msgspec.json.decode(headers["HX-Location"]) == {
        "path": "/new",
        "target": "#main",
    }
    assert headers["HX-Replace-Url"] == "/new"
    assert headers["HX-Reselect"] == "#body"
    assert hx_push_url(False) == {"HX-Push-Url": "false"}
    assert hx_refresh() == {"HX-Refresh": "true"}
    assert hx_trigger("saved") == {"HX-Trigger": "saved"}
    assert hx_redirect("/next") == {"HX-Redirect": "/next"}


def test_oob_variants():
    wrapped = OOB("<plain>", swap="innerHTML", target="#msg").__html__()
    assert wrapped == '<div hx-swap-oob="innerHTML:#msg">&lt;plain&gt;</div>'

    self_closing = OOB(Markup('<input value="x"/>'), swap="true").__html__()
    assert self_closing == '<input value="x" hx-swap-oob="true"/>'

    bool_attr = OOB(Markup("<input disabled/>")).__html__()
    assert bool_attr == '<input disabled hx-swap-oob="outerHTML"/>'

    unquoted_attr = OOB(Markup("<input type=text/>")).__html__()
    assert unquoted_attr == '<input type=text hx-swap-oob="outerHTML"/>'

    multi_root = OOB(Fragment(Markup("<li>1</li>"), Markup("<li>2</li>"))).__html__()
    assert multi_root == '<div hx-swap-oob="outerHTML"><li>1</li><li>2</li></div>'

    nested_multi = OOB(
        Markup("<div><div>a</div></div><div>b</div>"), target="#box"
    ).__html__()
    assert (
        nested_multi
        == '<div hx-swap-oob="outerHTML:#box"><div><div>a</div></div><div>b</div></div>'
    )

    malformed = OOB(Markup("<div " + "a " * 200)).__html__()
    assert malformed.startswith('<div hx-swap-oob="outerHTML">')
