from typing import Annotated

import msgspec

from chano import Body, Chano, Outcome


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
