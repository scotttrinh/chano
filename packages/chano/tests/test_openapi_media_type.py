from typing import Annotated

import msgspec
import pytest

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
from tests.helpers import make_client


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


JSON = "application/json"
FORM = "application/x-www-form-urlencoded"


@pytest.mark.parametrize(
    ("media_types", "documented", "json_status", "form_status"),
    [
        (None, {JSON, FORM}, 200, 200),
        ((JSON,), {JSON}, 200, 415),
        ((FORM,), {FORM}, 415, 200),
        ((), set(), 415, 415),
    ],
)
def test_declared_body_types_match_http_dispatch(
    media_types, documented, json_status, form_status
):
    app = Chano()

    def create(body: Annotated[TodoIn, Body(media_types=media_types)]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)
    content = client("GET", "/openapi.json").json()["paths"]["/todos"]["post"][
        "requestBody"
    ]["content"]
    assert content == {
        media: {"schema": {"$ref": "#/components/schemas/TodoIn"}}
        for media in documented
    }
    assert client("POST", "/todos", json={"title": "milk"}).status_code == json_status
    assert (
        client(
            "POST", "/todos", content="title=milk", headers={"content-type": FORM}
        ).status_code
        == form_status
    )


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
    assert set(op["requestBody"]["content"]) == {JSON}
    client = make_client(app)
    assert client("POST", "/todos", json={"title": "milk"}).json() == {"title": "milk"}
    assert (
        client(
            "POST", "/todos", content="title=milk", headers={"content-type": FORM}
        ).status_code
        == 415
    )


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


@pytest.mark.parametrize(
    ("annotation", "payload", "form", "supported"),
    [
        (int, 7, "value=7", False),
        (list[str], ["milk"], "value=milk", False),
        (dict[str, int], {"value": 7}, "value=7", True),
        (TodoIn | None, {"title": "milk"}, "title=milk", True),
    ],
)
def test_form_documentation_matches_whole_body_shape(
    annotation, payload, form, supported
):
    app = Chano()

    def create(body: Annotated[annotation, Body()]):
        return body

    app.add_route("/value", create, ["POST"])
    client = make_client(app)
    assert client("POST", "/value", json=payload).json() == payload
    submitted = client("POST", "/value", content=form, headers={"content-type": FORM})
    assert submitted.status_code == (200 if supported else 422)
    content = client("GET", "/openapi.json").json()["paths"]["/value"]["post"][
        "requestBody"
    ]["content"]
    assert set(content) == ({JSON, FORM} if supported else {JSON})


def test_custom_form_decoder_can_accept_a_whole_scalar():
    class ScalarForm:
        media_type = FORM

        async def decode(self, request, annotation):
            return int((await request.body()).split(b"=")[1])

    app = Chano(body_decoders=[ScalarForm()])

    def create(body: Annotated[int, Body()]):
        return body

    app.add_route("/value", create, ["POST"])
    client = make_client(app)
    assert (
        client(
            "POST", "/value", content="value=7", headers={"content-type": FORM}
        ).json()
        == 7
    )
    content = client("GET", "/openapi.json").json()["paths"]["/value"]["post"][
        "requestBody"
    ]["content"]
    assert FORM in content
