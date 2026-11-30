from typing import Annotated

import msgspec

from chano import (
    Body,
    Boundary,
    Chano,
    Outcome,
    Request,
    represent_html,
    represent_json,
    represent_markdown,
    representation,
)
from chano.status import OK, Created, NoContent, NotFound


class HtmlOk[T](Outcome[T]):
    status = 200
    media_type = "text/html"


class JsonOk[T](Outcome[T]):
    status = 200


class ProblemBadRequest[T](Outcome[T]):
    status = 400
    media_type = "application/problem+json"


class TodoIn(msgspec.Struct):
    title: str


class Problem(msgspec.Struct):
    detail: str


# @lat: [[tests#OpenAPI media types#Emits Outcome media_type and form requestBody]]
def test_openapi_emits_outcome_media_type_and_form_body():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> HtmlOk[TodoIn]:
        return HtmlOk(body)

    app.add_route("/todos", create, ["POST"])
    spec = app.openapi()
    op = spec["paths"]["/todos"]["post"]
    assert "application/json" in op["requestBody"]["content"]
    assert "application/x-www-form-urlencoded" in op["requestBody"]["content"]
    assert (
        op["requestBody"]["content"]["application/x-www-form-urlencoded"]["schema"]
        == op["requestBody"]["content"]["application/json"]["schema"]
    )
    assert "text/html" in op["responses"]["200"]["content"]
    assert op["responses"]["200"]["content"]["text/html"] == {
        "schema": {"type": "string"}
    }


def test_openapi_body_media_types_restricts_request_body_content():
    app = Chano()

    async def json_only(
        body: Annotated[TodoIn, Body(media_types=("application/json",))],
    ) -> JsonOk[TodoIn]:
        return JsonOk(body)

    async def form_only(
        body: Annotated[
            TodoIn, Body(media_types=("application/x-www-form-urlencoded",))
        ],
    ) -> JsonOk[TodoIn]:
        return JsonOk(body)

    app.add_route("/json-only", json_only, ["POST"])
    app.add_route("/form-only", form_only, ["POST"])
    spec = app.openapi()

    json_op = spec["paths"]["/json-only"]["post"]
    assert list(json_op["requestBody"]["content"]) == ["application/json"]
    assert json_op["responses"]["200"]["content"]["application/json"] == {
        "schema": {"$ref": "#/components/schemas/TodoIn"}
    }

    form_op = spec["paths"]["/form-only"]["post"]
    assert list(form_op["requestBody"]["content"]) == [
        "application/x-www-form-urlencoded"
    ]


# @lat: [[tests#OpenAPI media types#Combines negotiated Outcome media types]]
def test_openapi_outcome_json_and_negotiated_media_types():
    app = Chano()

    async def get_item() -> (
        JsonOk[TodoIn] | HtmlOk[TodoIn] | ProblemBadRequest[Problem]
    ):
        return JsonOk(TodoIn(title="test"))

    app.add_route("/items", get_item, ["GET"])
    spec = app.openapi()
    responses = spec["paths"]["/items"]["get"]["responses"]

    assert responses["200"]["content"]["application/json"] == {
        "schema": {"$ref": "#/components/schemas/TodoIn"}
    }
    assert responses["200"]["content"]["text/html"] == {"schema": {"type": "string"}}
    assert responses["400"]["content"]["application/problem+json"] == {
        "schema": {"$ref": "#/components/schemas/Problem"}
    }


# @lat: [[tests#OpenAPI media types#Restricts and intersects Body media_types]]
def test_openapi_body_media_types_intersects_across_consumers():
    from chano import Depends

    app = Chano()

    def check_body(
        body: Annotated[TodoIn, Body(media_types=("application/json",))],
    ) -> TodoIn:
        return body

    async def create(
        body: Annotated[TodoIn, Body()],
        checked: TodoIn = Depends(check_body),
    ) -> JsonOk[TodoIn]:
        return JsonOk(checked)

    app.add_route("/todos", create, ["POST"])
    spec = app.openapi()
    op = spec["paths"]["/todos"]["post"]
    assert list(op["requestBody"]["content"]) == ["application/json"]


def test_openapi_body_empty_media_types_matches_runtime():
    from tests.helpers import make_client

    app = Chano()

    async def create(
        body: Annotated[TodoIn, Body(media_types=())],
    ) -> JsonOk[TodoIn]:
        return JsonOk(body)

    app.add_route("/none", create, ["POST"])
    spec = app.openapi()
    op = spec["paths"]["/none"]["post"]
    assert op["requestBody"]["content"] == {}

    client = make_client(app)
    res = client(
        "POST",
        "/none",
        content=b'{"title": "test"}',
        headers={"content-type": "application/json"},
    )
    assert res.status_code == 415


# @lat: [[tests#OpenAPI media types#Lists declared representations per success status]]
def test_openapi_lists_declared_representations_per_status():
    app = Chano()
    represent_csv = representation("text/csv")

    def render_html(todo: TodoIn) -> str:
        return f"<p>{todo.title}</p>"

    def render_md(todo: TodoIn) -> str:
        return f"# {todo.title}"

    def render_csv(todo: TodoIn) -> str:
        return todo.title

    @represent_html(render_html)
    @represent_json
    @represent_markdown(render_md)
    @represent_csv(render_csv)
    async def get_todo() -> OK[TodoIn] | Created[TodoIn] | NotFound:
        return OK(TodoIn(title="test"))

    app.add_route("/todos", get_todo, ["GET"])
    spec = app.openapi()
    responses = spec["paths"]["/todos"]["get"]["responses"]

    for status in ("200", "201"):
        content = responses[status]["content"]
        assert list(content) == [
            "text/html",
            "application/json",
            "text/markdown",
            "text/csv",
        ]
        assert content["text/html"] == {"schema": {"type": "string"}}
        assert content["application/json"] == {
            "schema": {"$ref": "#/components/schemas/TodoIn"}
        }
        assert content["text/markdown"] == {"schema": {"type": "string"}}
        assert content["text/csv"] == {"schema": {"type": "string"}}

    assert list(responses["404"]["content"]) == ["application/json"]


# @lat: [[tests#OpenAPI media types#Omits JSON when represent_json is absent]]
def test_openapi_omits_json_when_represent_json_absent():
    app = Chano()

    def render_html(todo: TodoIn) -> str:
        return f"<p>{todo.title}</p>"

    def render_md(todo: TodoIn) -> str:
        return f"# {todo.title}"

    @represent_html(render_html)
    @represent_markdown(render_md)
    async def html_and_md() -> OK[TodoIn] | NoContent | NotFound:
        return OK(TodoIn(title="test"))

    @represent_html(render_html)  # ty: ignore[no-matching-overload]
    async def plain_html() -> TodoIn:
        return TodoIn(title="test")

    app.add_route("/todos", html_and_md, ["GET"])
    app.add_route("/plain", plain_html, ["GET"])
    spec = app.openapi()

    responses = spec["paths"]["/todos"]["get"]["responses"]
    assert list(responses["200"]["content"]) == ["text/html", "text/markdown"]
    assert "application/json" not in responses["200"]["content"]
    assert responses["200"]["content"]["text/html"] == {"schema": {"type": "string"}}
    assert responses["200"]["content"]["text/markdown"] == {
        "schema": {"type": "string"}
    }
    assert "content" not in responses["204"]
    assert list(responses["404"]["content"]) == ["application/json"]

    plain_responses = spec["paths"]["/plain"]["get"]["responses"]
    assert list(plain_responses["200"]["content"]) == ["text/html"]
    assert plain_responses["200"]["content"]["text/html"] == {
        "schema": {"type": "string"}
    }


# @lat: [[tests#OpenAPI media types#Keeps recovered outcomes on JSON]]
def test_openapi_recover_outcome_skips_route_representations():
    app = Chano()

    def render_html(todo: TodoIn) -> str:
        return f"<p>{todo.title}</p>"

    def recover_not_found(request: Request, err: NotFound) -> Created[str]:
        return Created("fallback")

    @represent_html(render_html)
    async def get_todo() -> OK[TodoIn] | NotFound:
        return OK(TodoIn(title="test"))

    app.add_route(
        "/todos",
        get_todo,
        ["GET"],
        boundaries=(Boundary(recover=(recover_not_found,)),),
    )
    spec = app.openapi()
    responses = spec["paths"]["/todos"]["get"]["responses"]

    assert list(responses["200"]["content"]) == ["text/html"]
    assert responses["200"]["content"]["text/html"] == {"schema": {"type": "string"}}
    assert list(responses["201"]["content"]) == ["application/json"]
    assert responses["201"]["content"]["application/json"] == {
        "schema": {"type": "string"}
    }
