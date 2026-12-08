from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Annotated, Any, Optional, get_args, get_origin
from urllib.parse import parse_qs

import msgspec
import pytest

from chano import (
    Body,
    BodyDecoder,
    Chano,
    Depends,
    FieldsBodyDecoder,
    Request,
    RequestValidationError,
    create_app,
    represent_html,
)
from chano.routing import create_route_app
from chano.status import OK
from tests.helpers import make_client


class TodoIn(msgspec.Struct):
    title: str
    priority: int = 1


class CsvRowsDecoder:
    media_type = "text/csv"

    async def decode(self, request: Request, annotation: Any) -> Any:
        raw = await request.body()
        text = raw.decode("utf-8")
        rows = [line.split(",") for line in text.splitlines() if line]
        return msgspec.convert(rows, annotation, strict=False)


def test_create_app_and_create_route_app_preserve_body_decoders(
    tmp_path, isolated_project_imports
):
    app_dir = tmp_path / "app"
    route_dir = app_dir / "rows"
    route_dir.mkdir(parents=True)
    (route_dir / "route.py").write_text(
        "from typing import Annotated\n"
        "from chano import Body\n\n"
        "async def POST(rows: Annotated[list[list[str]], Body()]) -> list[list[str]]:\n"
        "    return rows\n"
    )

    decoder: BodyDecoder = CsvRowsDecoder()
    dev_app = create_app(app_dir, body_decoders=[decoder])
    route_app = create_route_app(app_dir, "rows", body_decoders=[CsvRowsDecoder()])

    content = dev_app.openapi()["paths"]["/rows"]["post"]["requestBody"]["content"]
    assert set(content) == {"text/csv", "application/json"}

    for app in (dev_app, route_app):
        client = make_client(app)
        res = client(
            "POST",
            "/rows",
            content=b"a,b\n",
            headers={"content-type": "text/csv; charset=utf-8"},
        )
        assert res.status_code == 200
        assert res.json() == [["a", "b"]]
        assert client("POST", "/rows", json=[["default"]]).json() == [["default"]]


def test_custom_fields_decoder_converts_embedded_text_values():
    class TextFieldsDecoder:
        media_type = "text/x-form-fields"

        async def decode(self, request: Request, annotation: Any) -> Any:
            raise NotImplementedError

        async def decode_fields(
            self, request: Request, fields: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            data = parse_qs((await request.body()).decode(), keep_blank_values=True)
            decoded: dict[str, Any] = {}
            for alias, annotation in fields.items():
                if alias not in data:
                    continue
                if get_origin(annotation) is Annotated:
                    annotation = get_args(annotation)[0]
                decoded[alias] = (
                    data[alias] if get_origin(annotation) is list else data[alias][-1]
                )
            return MappingProxyType(decoded)

    decoder: FieldsBodyDecoder = TextFieldsDecoder()
    app = Chano(body_decoders=[decoder])

    async def create(
        accepted: Annotated[bool, Body()],
        count: Annotated[int, Body(alias="item-count")],
        prices: Annotated[list[int], Body()],
        limit: Annotated[int | None, Body()],
        label: Annotated[str | None, Body()],
    ) -> dict[str, Any]:
        return {
            "accepted": accepted,
            "count": count,
            "prices": prices,
            "limit": limit,
            "label": label,
        }

    app.add_route("/items", create, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/items",
        content=b"accepted=true&item-count=3&prices=7&prices=8&limit=&label=",
        headers={"content-type": decoder.media_type},
    )
    assert res.status_code == 200, res.text
    assert res.json() == {
        "accepted": True,
        "count": 3,
        "prices": [7, 8],
        "limit": None,
        "label": "",
    }

    res = client(
        "POST",
        "/items",
        json={
            "accepted": True,
            "item-count": "3",
            "prices": [7, 8],
            "limit": None,
            "label": "",
        },
    )
    assert res.status_code == 422
    assert [error["loc"] for error in res.json()["detail"]] == [["body", "item-count"]]


def test_body_media_types_restricts_custom_and_default_decoders():
    app = Chano(body_decoders=[CsvRowsDecoder()])

    async def csv_only(
        rows: Annotated[list[list[str]], Body(media_types=("text/csv",))],
    ) -> list[list[str]]:
        return rows

    async def unregistered_only(
        body: Annotated[TodoIn, Body(media_types=("application/xml",))],
    ) -> TodoIn:
        return body

    app.add_route("/csv", csv_only, ["POST"])
    app.add_route("/xml", unregistered_only, ["POST"])
    client = make_client(app)

    assert (
        client(
            "POST",
            "/csv",
            content=b"1,2",
            headers={"content-type": "text/csv"},
        ).status_code
        == 200
    )
    assert (
        client(
            "POST",
            "/csv",
            content=b'[["1", "2"]]',
            headers={"content-type": "application/json"},
        ).status_code
        == 415
    )
    assert (
        client(
            "POST",
            "/xml",
            content=b"<todo/>",
            headers={"content-type": "application/xml"},
        ).status_code
        == 415
    )

    spec = app.openapi()
    assert list(spec["paths"]["/csv"]["post"]["requestBody"]["content"]) == ["text/csv"]
    assert spec["paths"]["/xml"]["post"]["requestBody"]["content"] == {}


def test_custom_decoder_overrides_default_media_type():
    class CustomJsonDecoder:
        media_type = "application/json"

        async def decode(self, request: Request, annotation: Any) -> Any:
            raw = await request.body()
            data = msgspec.json.decode(raw)
            data["title"] = f"custom:{data['title']}"
            return msgspec.convert(data, annotation)

    app = Chano(body_decoders=[CustomJsonDecoder()])

    async def create(body: TodoIn) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)

    res = client("POST", "/todos", json={"title": "milk"})
    assert res.status_code == 200
    assert res.json()["title"] == "custom:milk"


def test_decoder_receives_request_and_streams_chunks():
    class ChunkListDecoder:
        media_type = "application/octet-stream"

        async def decode(self, request: Request, annotation: Any) -> Any:
            chunks: list[str] = []
            async for chunk in request.stream():
                if chunk:
                    chunks.append(chunk.decode("utf-8"))
            return chunks

    app = Chano(body_decoders=[ChunkListDecoder()])

    async def upload(chunks: Annotated[list[str], Body()]) -> list[str]:
        return chunks

    app.add_route("/upload", upload, ["POST"])

    async def chunks():
        for chunk in (b"one-", b"two-", b"three"):
            yield chunk

    response = make_client(app)(
        "POST",
        "/upload",
        content=chunks(),
        headers={"content-type": "application/octet-stream"},
    )
    assert response.json() == ["one-", "two-", "three"]


@pytest.mark.parametrize(
    "headers",
    [{}, {"content-type": "   "}],
)
def test_non_empty_body_without_content_type_returns_415(headers: dict[str, str]):
    app = Chano()

    async def create(body: TodoIn) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)

    res = client("POST", "/todos", content=b'{"title": "hi"}', headers=headers)
    assert res.status_code == 415


def test_empty_body_without_content_type_is_missing_body():
    app = Chano()

    async def required_body(body: TodoIn) -> TodoIn:
        return body

    async def optional_body(body: TodoIn | None = None) -> dict[str, Any]:
        return {"body": body}

    app.add_route("/required", required_body, ["POST"])
    app.add_route("/optional", optional_body, ["POST"])
    client = make_client(app)

    res_req = client("POST", "/required", content=b"")
    assert res_req.status_code == 422
    assert res_req.json()["detail"] == [{"loc": ["body"], "msg": "Field required"}]

    res_opt = client("POST", "/optional", content=b"")
    assert res_opt.status_code == 200
    assert res_opt.json() == {"body": None}


def test_decoder_raising_validation_error_returns_422():
    class RejectingDecoder:
        media_type = "text/plain"

        async def decode(self, request: Request, annotation: Any) -> Any:
            _ = await request.body()
            raise RequestValidationError([{"loc": ["body"], "msg": "bad plain text"}])

    app = Chano(body_decoders=[RejectingDecoder()])

    async def submit(body: Annotated[str, Body()]) -> str:
        return body

    app.add_route("/plain", submit, ["POST"])
    client = make_client(app)

    res = client(
        "POST", "/plain", content=b"oops", headers={"content-type": "text/plain"}
    )
    assert res.status_code == 422
    assert res.json() == {"detail": [{"loc": ["body"], "msg": "bad plain text"}]}


def test_view_dependency_uses_app_body_decoders():
    app = Chano(body_decoders=[CsvRowsDecoder()])

    def read_csv(rows: Annotated[list[list[str]], Body()]) -> list[list[str]]:
        return rows

    def render_html(
        payload: dict[str, str],
        rows: list[list[str]] = Depends(read_csv),
    ) -> str:
        return f"<p>{payload['label']}:{len(rows)}</p>"

    @represent_html(render_html)
    async def submit() -> OK[dict[str, str]]:
        return OK({"label": "rows"})

    app.add_route("/view-csv", submit, ["POST"])
    client = make_client(app)

    res = client(
        "POST",
        "/view-csv",
        content=b"a,b\nc,d\n",
        headers={"content-type": "text/csv", "accept": "text/html"},
    )
    assert res.status_code == 200
    assert res.text == "<p>rows:2</p>"


def test_optional_model_body_binds_and_is_documented_as_optional():
    def modern(item: TodoIn | None = None):
        return {"item": item}

    def classic(item: Optional[TodoIn] = None):  # noqa: UP045
        return {"item": item}

    app = Chano()
    client = make_client(app)
    for path, handler in (("/modern", modern), ("/classic", classic)):
        app.add_route(path, handler, ["POST"])
        assert client("POST", path, json={"title": "milk"}).json()["item"] == {
            "title": "milk",
            "priority": 1,
        }
        assert client("POST", path).json() == {"item": None}
        operation = app.openapi()["paths"][path]["post"]
        assert "parameters" not in operation
        assert not operation["requestBody"].get("required", False)
        assert "application/json" in operation["requestBody"]["content"]


@pytest.mark.parametrize(
    "path,raw",
    [
        ("/model", b'{"title":"\xff"}'),
        ("/dict", b'{"name":"\xff"}'),
        ("/str", b'"\xff"'),
    ],
)
def test_invalid_json_string_encoding_returns_validation_error(path, raw):
    def model(item: TodoIn):
        return item

    def mapping(item: Annotated[dict, Body()]):
        return item

    def text(item: Annotated[str, Body()]):
        return item

    app = Chano()
    for route, handler in (("/model", model), ("/dict", mapping), ("/str", text)):
        app.add_route(route, handler, ["POST"])
    response = make_client(app)(
        "POST", path, content=raw, headers={"content-type": "application/json"}
    )
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body"]


class OtherItem(msgspec.Struct):
    count: int


def test_untagged_body_struct_union_is_rejected_at_registration():
    def create(item: Annotated[TodoIn | OtherItem, Body()]):
        return item

    with pytest.raises(TypeError, match="(?i)tagged"):
        Chano().add_route("/items", create, ["POST"])


@dataclass
class TextRecord:
    text: str


@dataclass
class CountRecord:
    count: int


def test_dataclass_union_body_is_rejected_at_registration():
    def create(item: Annotated[TextRecord | CountRecord, Body()]):
        return item

    with pytest.raises(TypeError, match="body parameter 'item'"):
        Chano().add_route("/items", create, ["POST"])


def test_struct_or_dict_body_is_rejected_at_registration():
    def create(item: Annotated[TodoIn | dict, Body()]):
        return item

    with pytest.raises(TypeError, match="body parameter 'item'"):
        Chano().add_route("/items", create, ["POST"])


class TextItem(msgspec.Struct, tag=True):
    text: str


class CountItem(msgspec.Struct, tag=True):
    count: int


def test_tagged_body_struct_union_dispatches_to_each_member():
    def create(item: Annotated[TextItem | CountItem, Body()]):
        return item.text if isinstance(item, TextItem) else item.count

    app = Chano()
    app.add_route("/items", create, ["POST"])
    client = make_client(app)
    assert (
        client("POST", "/items", json={"type": "TextItem", "text": "hi"}).json() == "hi"
    )
    assert client("POST", "/items", json={"type": "CountItem", "count": 2}).json() == 2


@pytest.mark.parametrize(
    "raw", [b"{bad", b"", b'"\xff"'], ids=["syntax", "empty", "utf8"]
)
def test_request_json_rejects_malformed_json_like_a_body_parameter(raw):
    def model(item: TodoIn):
        return item

    async def untyped(request: Request):
        return await request.json()

    app = Chano()
    app.add_route("/model", model, ["POST"])
    app.add_route("/untyped", untyped, ["POST"])
    client = make_client(app)
    headers = {"content-type": "application/json"}

    typed = client("POST", "/model", content=b"{bad", headers=headers)
    response = client("POST", "/untyped", content=raw, headers=headers)

    assert response.status_code == typed.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [["body"]]
    assert response.json().keys() == typed.json().keys()
    assert response.json()["detail"][0]["msg"].startswith("JSON is malformed")
    assert typed.json()["detail"][0]["msg"].startswith("JSON is malformed")
