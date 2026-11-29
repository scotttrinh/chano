from typing import Annotated, Any

import msgspec

from chano import Body, Chano
from tests.helpers import make_client


class TodoIn(msgspec.Struct):
    title: str
    priority: int = 1
    done: bool = False
    tags: list[str] = []


# @lat: [[tests#Form body and media types#Form urlencoded decoding and coercion]]
def test_form_urlencoded_body_decodes_scalars_lists_and_coerces():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/todos",
        content=b"title=Buy+milk&priority=3&done=true&tags=home&tags=errand",
        headers={"content-type": "application/x-www-form-urlencoded; charset=utf-8"},
    )
    assert res.status_code == 200
    assert res.json() == {
        "title": "Buy milk",
        "priority": 3,
        "done": True,
        "tags": ["home", "errand"],
    }


def test_form_urlencoded_single_list_item_and_defaults():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/todos",
        content=b"title=Walk+dog&tags=pets",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {
        "title": "Walk dog",
        "priority": 1,
        "done": False,
        "tags": ["pets"],
    }


# @lat: [[tests#Form body and media types#Unsupported media types return 415]]
def test_unsupported_content_type_returns_415():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/todos",
        content=b"<todo><title>x</title></todo>",
        headers={"content-type": "application/xml"},
    )
    assert res.status_code == 415


def test_body_media_types_restricts_form_urlencoded():
    app = Chano()

    async def create(
        body: Annotated[TodoIn, Body(media_types=("application/json",))],
    ) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)

    res_form = client(
        "POST",
        "/todos",
        content=b"title=Buy+milk",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_form.status_code == 415

    res_json = client(
        "POST",
        "/todos",
        content=b'{"title": "Buy milk"}',
        headers={"content-type": "application/json"},
    )
    assert res_json.status_code == 200
    assert res_json.json()["title"] == "Buy milk"


# @lat: [[tests#Form body and media types#Form validation returns 422]]
def test_empty_form_body_and_missing_fields_return_422():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)

    res_empty = client(
        "POST",
        "/todos",
        content=b"",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_empty.status_code == 422

    res_missing = client(
        "POST",
        "/todos",
        content=b"priority=2",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_missing.status_code == 422


def test_form_validation_error_returns_422():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/todos",
        content=b"title=Buy+milk&priority=notanint",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 422


# @lat: [[tests#Form body and media types#Absent content-type defaults to JSON]]
def test_absent_content_type_defaults_to_json():
    app = Chano()

    async def create(body: Annotated[TodoIn, Body()]) -> TodoIn:
        return body

    app.add_route("/todos", create, ["POST"])
    client = make_client(app)
    res = client("POST", "/todos", content=b'{"title": "From JSON"}')
    assert res.status_code == 200
    assert res.json()["title"] == "From JSON"


# @lat: [[tests#Form body and media types#Status 406 and 415 exports]]
def test_status_406_and_415_exports():
    from chano import NotAcceptable, UnsupportedMediaType
    from chano.status import NotAcceptable as StatusNotAcceptable
    from chano.status import UnsupportedMediaType as StatusUnsupportedMediaType

    assert NotAcceptable is StatusNotAcceptable
    assert UnsupportedMediaType is StatusUnsupportedMediaType
    assert NotAcceptable("nope").status == 406
    assert UnsupportedMediaType("bad media").status == 415


def test_form_dict_body():
    app = Chano()

    async def create(body: Annotated[dict[str, Any], Body()]) -> dict[str, Any]:
        return body

    app.add_route("/raw", create, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/raw",
        content=b"a=1&b=2&b=3",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {"a": "1", "b": "3"}


def test_embedded_multi_field_body_form_decoding_and_media_types():
    app = Chano()

    async def create(
        title: Annotated[str, Body()],
        priority: Annotated[int, Body()] = 1,
        done: Annotated[bool, Body()] = False,
        tags: Annotated[list[str] | None, Body()] = None,
    ) -> dict[str, Any]:
        return {
            "title": title,
            "priority": priority,
            "done": done,
            "tags": tags or [],
        }

    app.add_route("/embedded", create, ["POST"])

    async def json_only(
        title: Annotated[str, Body(media_types=("application/json",))],
        priority: Annotated[int, Body()] = 1,
    ) -> dict[str, Any]:
        return {"title": title, "priority": priority}

    app.add_route("/embedded-json", json_only, ["POST"])

    client = make_client(app)

    res_form = client(
        "POST",
        "/embedded",
        content=b"title=Buy+milk&priority=3&done=on&tags=home&tags=errand",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_form.status_code == 200
    assert res_form.json() == {
        "title": "Buy milk",
        "priority": 3,
        "done": True,
        "tags": ["home", "errand"],
    }

    res_json_strict = client(
        "POST",
        "/embedded",
        content=b'{"title": "Buy milk", "priority": "3"}',
        headers={"content-type": "application/json"},
    )
    assert res_json_strict.status_code == 422

    res_415 = client(
        "POST",
        "/embedded-json",
        content=b"title=Buy+milk&priority=3",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_415.status_code == 415

    res_200 = client(
        "POST",
        "/embedded-json",
        content=b'{"title": "Buy milk", "priority": 3}',
        headers={"content-type": "application/json"},
    )
    assert res_200.status_code == 200
    assert res_200.json() == {"title": "Buy milk", "priority": 3}


def test_optional_union_body_form_list_and_checkbox_coercion():
    app = Chano()

    async def create(body: Annotated[TodoIn | None, Body()] = None) -> TodoIn | None:
        return body

    app.add_route("/optional", create, ["POST"])
    client = make_client(app)

    res = client(
        "POST",
        "/optional",
        content=b"title=on&done=on&tags=a&tags=b",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {
        "title": "on",
        "priority": 1,
        "done": True,
        "tags": ["a", "b"],
    }
