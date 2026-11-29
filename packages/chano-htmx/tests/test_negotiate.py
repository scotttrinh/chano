import asyncio

import httpx
import msgspec

from chano import Boundary, Chano
from chano.exceptions import RequestValidationError
from chano.status import OK, Accepted, NotFound
from chano_htmx import HtmxRenderer, html_error_recover, negotiate


class Todo(msgspec.Struct):
    title: str


# @lat: [[tests#Chano HTMX#HTMX negotiation matrix and Vary header]]
def test_negotiate_matrix_and_vary_header():
    async def run() -> None:
        renderer = HtmxRenderer()

        @renderer.register(Todo)
        def render_todo(todo: Todo) -> str:
            return f"<li>{todo.title}</li>"

        app = Chano(
            negotiate=(
                negotiate(
                    renderer,
                    layout=lambda body, _req: f"<main>{body}</main>",
                ),
            ),
        )

        async def get_todo() -> OK[Todo]:
            return OK(Todo(title="Test"), headers={"X-Custom": "1"})

        async def accept_job() -> Accepted[None]:
            return Accepted()

        app.add_route("/todo", get_todo, ["GET"])
        app.add_route("/accept", accept_job, ["POST"])

        expected_vary = (
            "HX-Request, HX-Request-Type, HX-Boosted, "
            "HX-History-Restore-Request, Accept"
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            # 1. HX-Request: true -> fragment + full Vary
            res_hx = await client.get("/todo", headers={"hx-request": "true"})
            assert res_hx.status_code == 200
            assert res_hx.text == "<li>Test</li>"
            assert res_hx.headers["vary"] == expected_vary
            assert res_hx.headers["x-custom"] == "1"

            # 2. Accept: text/html -> layout-wrapped + full Vary
            res_html = await client.get("/todo", headers={"accept": "text/html"})
            assert res_html.status_code == 200
            assert res_html.text == "<main><li>Test</li></main>"
            assert res_html.headers["vary"] == expected_vary

            # 3. Accept: application/json -> JSON + full Vary
            res_json = await client.get("/todo", headers={"accept": "application/json"})
            assert res_json.status_code == 200
            assert res_json.json() == {"title": "Test"}
            assert res_json.headers["vary"] == expected_vary

            # 4. Accept: text/html;q=0.1, */*;q=1 -> JSON wins on quality
            res_q = await client.get(
                "/todo", headers={"accept": "text/html;q=0.1, */*;q=1"}
            )
            assert res_q.status_code == 200
            assert res_q.headers["content-type"].startswith("application/json")
            assert res_q.json() == {"title": "Test"}

            # 5. Accept: application/xml -> 406
            res_406 = await client.get("/todo", headers={"accept": "application/xml"})
            assert res_406.status_code == 406

            # 6. Accepted() (content=None) preserves empty body for JSON and HTML
            res_acc_json = await client.post(
                "/accept", headers={"accept": "application/json"}
            )
            assert res_acc_json.status_code == 202
            assert res_acc_json.content == b""
            assert "content-type" not in res_acc_json.headers

            res_acc_html = await client.post("/accept", headers={"accept": "text/html"})
            assert res_acc_html.status_code == 202
            assert res_acc_html.content == b""
            assert "content-type" not in res_acc_html.headers

    asyncio.run(run())


# @lat: [[tests#Chano HTMX#HTML error recovery and JSON passthrough]]
def test_html_error_recover_htmx_html_and_json_passthrough():
    async def run() -> None:
        renderer = HtmxRenderer()

        @renderer.register(RequestValidationError)
        def render_validation(exc: RequestValidationError) -> str:
            return f"<div class='errors'>{len(exc.errors)} error(s)</div>"

        boundary = Boundary(recover=(html_error_recover(renderer),))
        app = Chano(negotiate=(negotiate(renderer),))

        async def create_todo(item: Todo) -> OK[Todo]:
            return OK(item)

        async def missing_todo() -> OK[Todo]:
            raise NotFound("Todo not found")

        app.add_route("/todos", create_todo, ["POST"], boundaries=[boundary])
        app.add_route("/missing", missing_todo, ["GET"], boundaries=[boundary])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            # Validation error for HTMX client -> 422 HTML
            res_hx_val = await client.post(
                "/todos",
                json={"wrong": 1},
                headers={"hx-request": "true"},
            )
            assert res_hx_val.status_code == 422
            assert res_hx_val.headers["content-type"].startswith("text/html")
            assert res_hx_val.text == "<div class='errors'>1 error(s)</div>"

            # Validation error for JSON client -> passes through to JSON 422
            res_json_val = await client.post(
                "/todos",
                json={"wrong": 1},
                headers={"accept": "application/json"},
            )
            assert res_json_val.status_code == 422
            assert res_json_val.headers["content-type"].startswith("application/json")
            assert "detail" in res_json_val.json()

            # Failure (404) for Accept: text/html;q=0.1, */*;q=1 -> JSON wins on quality
            res_q_404 = await client.get(
                "/missing",
                headers={"accept": "text/html;q=0.1, */*;q=1"},
            )
            assert res_q_404.status_code == 404
            assert res_q_404.headers["content-type"].startswith("application/json")

            # Failure (404) for Accept: text/html -> 404 HTML
            res_html_404 = await client.get(
                "/missing",
                headers={"accept": "text/html"},
            )
            assert res_html_404.status_code == 404
            assert res_html_404.headers["content-type"].startswith("text/html")
            assert "Todo not found" in res_html_404.text

            # Failure (404) for JSON client -> JSON 404
            res_json_404 = await client.get(
                "/missing",
                headers={"accept": "application/json"},
            )
            assert res_json_404.status_code == 404
            assert res_json_404.headers["content-type"].startswith("application/json")
            assert res_json_404.json() == {"detail": "Todo not found"}

    asyncio.run(run())
