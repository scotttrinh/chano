import asyncio

import httpx
import msgspec

from chano import Boundary, Chano, represent_html, represent_json
from chano.exceptions import RequestValidationError
from chano.status import OK, NotFound
from chano_htmx import HtmxRenderer, html_error_recover


class Todo(msgspec.Struct):
    title: str


def _todo_html(todo: Todo) -> str:
    return f"<li>{todo.title}</li>"


# @lat: [[tests#Chano HTMX#HTML error recovery and JSON passthrough]]
def test_html_error_recover_htmx_html_and_json_passthrough():
    async def run() -> None:
        renderer = HtmxRenderer()

        @renderer.register(RequestValidationError)
        def render_validation(exc: RequestValidationError) -> str:
            return f"<div class='errors'>{len(exc.errors)} error(s)</div>"

        boundary = Boundary(recover=(html_error_recover(renderer),))
        app = Chano()

        @represent_html(_todo_html)
        @represent_json
        async def create_todo(item: Todo) -> OK[Todo]:
            return OK(item)

        @represent_html(_todo_html)
        @represent_json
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
