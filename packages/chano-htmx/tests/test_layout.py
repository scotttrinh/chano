import asyncio

import httpx

from chano import Boundary, Chano
from chano.responses import (
    HTMLResponse,
    JSONResponse,
    Response,
    SSEResponse,
    StreamingResponse,
)
from chano.status import Accepted
from chano_htmx.layout import layout
from chano_htmx.responses import Accepted as HtmlAccepted


# @lat: [[tests#Chano HTMX#Nested HTMX-aware layout wrapping]]
def test_nested_layouts_direct_boosted_targeted_and_passthrough():
    async def run() -> None:
        root_b = Boundary(wrap=(layout(lambda body, _req: f"<html>{body}</html>"),))
        dash_b = Boundary(
            wrap=(
                layout(
                    lambda body, _req: f"<section id='dash'>{body}</section>",
                    target="#dash",
                ),
            )
        )

        app = Chano()

        async def stats() -> HTMLResponse:
            return HTMLResponse("<p>ok</p>")

        async def json_data() -> JSONResponse:
            return JSONResponse({"ok": True})

        async def stream_data() -> StreamingResponse:
            return StreamingResponse(iter([b"<p>chunk</p>"]), media_type="text/html")

        async def sse_data() -> SSEResponse:
            return SSEResponse(iter(["<p>event</p>"]))

        async def no_content() -> Response:
            return Response(status_code=204)

        async def hx_redirect() -> HTMLResponse:
            return HTMLResponse("", headers={"HX-Redirect": "/login"})

        async def accepted_empty() -> Accepted:
            return Accepted()

        async def html_accepted_empty() -> HtmlAccepted:
            return HtmlAccepted()

        app.add_route("/dash/stats", stats, ["GET"], boundaries=[root_b, dash_b])
        app.add_route("/dash/json", json_data, ["GET"], boundaries=[root_b, dash_b])
        app.add_route("/dash/stream", stream_data, ["GET"], boundaries=[root_b, dash_b])
        app.add_route("/dash/sse", sse_data, ["GET"], boundaries=[root_b, dash_b])
        app.add_route("/dash/empty", no_content, ["GET"], boundaries=[root_b, dash_b])
        app.add_route(
            "/dash/redirect", hx_redirect, ["GET"], boundaries=[root_b, dash_b]
        )
        app.add_route(
            "/dash/accepted", accepted_empty, ["POST"], boundaries=[root_b, dash_b]
        )
        app.add_route(
            "/dash/html-accepted",
            html_accepted_empty,
            ["POST"],
            boundaries=[root_b, dash_b],
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            expected_vary = (
                "HX-Request, HX-Request-Type, HX-Boosted, "
                "HX-History-Restore-Request, HX-Target"
            )

            res_direct = await client.get("/dash/stats")
            assert (
                res_direct.text == "<html><section id='dash'><p>ok</p></section></html>"
            )
            assert res_direct.headers["vary"] == expected_vary

            res_partial = await client.get(
                "/dash/stats",
                headers={
                    "hx-request": "true",
                    "hx-request-type": "partial",
                    "hx-target": "section#dash",
                },
            )
            assert res_partial.text == "<section id='dash'><p>ok</p></section>"
            assert res_partial.headers["vary"] == expected_vary

            res_frag = await client.get(
                "/dash/stats",
                headers={
                    "hx-request": "true",
                    "hx-request-type": "partial",
                    "hx-target": "div#other",
                },
            )
            assert res_frag.text == "<p>ok</p>"
            assert res_frag.headers["vary"] == expected_vary

            res_full = await client.get(
                "/dash/stats",
                headers={
                    "hx-request": "true",
                    "hx-request-type": "full",
                    "hx-target": "body",
                },
            )
            assert (
                res_full.text == "<html><section id='dash'><p>ok</p></section></html>"
            )

            res_boosted = await client.get(
                "/dash/stats", headers={"hx-request": "true", "hx-boosted": "true"}
            )
            assert (
                res_boosted.text
                == "<html><section id='dash'><p>ok</p></section></html>"
            )

            res_json = await client.get("/dash/json")
            assert res_json.headers["content-type"].startswith("application/json")
            assert res_json.json() == {"ok": True}

            res_stream = await client.get("/dash/stream")
            assert res_stream.text == "<p>chunk</p>"

            res_sse = await client.get("/dash/sse")
            assert res_sse.headers["content-type"].startswith("text/event-stream")
            assert "data: <p>event</p>" in res_sse.text

            res_204 = await client.get("/dash/empty")
            assert res_204.status_code == 204
            assert res_204.text == ""

            res_redir = await client.get("/dash/redirect")
            assert res_redir.headers["hx-redirect"] == "/login"
            assert res_redir.text == ""

            res_accepted = await client.post("/dash/accepted")
            assert res_accepted.status_code == 202
            assert res_accepted.text == ""

            res_html_accepted = await client.post("/dash/html-accepted")
            assert res_html_accepted.status_code == 202
            assert res_html_accepted.text == ""

    asyncio.run(run())
