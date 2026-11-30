from dataclasses import dataclass
from typing import Annotated, Any, Literal

import msgspec
import pytest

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


# @lat: [[tests#Form body and media types#Form bool coercion and absent checkbox]]
@pytest.mark.parametrize("raw_val", ["on", "true", "1", "ON", "True"])
def test_form_bool_truthy_values(raw_val: str):
    class Flags(msgspec.Struct):
        enabled: bool

    app = Chano()

    async def update(body: Flags) -> Flags:
        return body

    app.add_route("/flags", update, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/flags",
        content=f"enabled={raw_val}".encode(),
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {"enabled": True}


def test_form_absent_bool_is_false():
    class Settings(msgspec.Struct):
        title: str
        active: bool
        notify: bool = True
        optional_flag: bool | None = None

    app = Chano()

    async def update(body: Settings) -> Settings:
        return body

    app.add_route("/settings", update, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/settings",
        content=b"title=Alerts",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {
        "title": "Alerts",
        "active": False,
        "notify": False,
        "optional_flag": None,
    }


# @lat: [[tests#Form body and media types#Empty string coercion in forms]]
def test_form_empty_string_optional_non_string_becomes_none_and_strings_stay_empty():
    class Profile(msgspec.Struct):
        name: str
        bio: str | None = None
        age: int | None = None
        rating: float | None = None
        verified: bool | None = None
        role: Literal["admin", "member"] | None = None

    app = Chano()

    async def update(body: Profile) -> Profile:
        return body

    app.add_route("/profile", update, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/profile",
        content=b"name=&bio=&age=&rating=&verified=&role=",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {
        "name": "",
        "bio": "",
        "age": None,
        "rating": None,
        "verified": None,
        "role": None,
    }


def test_form_empty_string_for_required_int_returns_422():
    class Counter(msgspec.Struct):
        count: int

    app = Chano()

    async def update(body: Counter) -> Counter:
        return body

    app.add_route("/counter", update, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/counter",
        content=b"count=",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 422


# @lat: [[tests#Form body and media types#Repeated scalars and sequences]]
def test_form_repeated_scalar_takes_last_and_sequence_coerces_all():
    class FilterForm(msgspec.Struct):
        title: str
        ids: list[int]

    app = Chano()

    async def search(body: FilterForm) -> FilterForm:
        return body

    app.add_route("/search", search, ["POST"])
    client = make_client(app)
    res = client(
        "POST",
        "/search",
        content=b"title=first&title=second&ids=10&ids=20&ids=30",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {"title": "second", "ids": [10, 20, 30]}


# @lat: [[tests#Form body and media types#Flat forms reject nested structs]]
def test_form_does_not_decode_nested_structs():
    class Address(msgspec.Struct):
        city: str

    class RequiredNested(msgspec.Struct):
        name: str
        address: Address

    class OptionalNested(msgspec.Struct):
        name: str
        address: Address | None = None

    app = Chano()

    async def req(body: RequiredNested) -> RequiredNested:
        return body

    async def opt(body: OptionalNested) -> OptionalNested:
        return body

    app.add_route("/req", req, ["POST"])
    app.add_route("/opt", opt, ["POST"])
    client = make_client(app)

    res_req = client(
        "POST",
        "/req",
        content=b"name=Alice&address.city=NYC",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_req.status_code == 422

    res_opt = client(
        "POST",
        "/opt",
        content=b"name=Alice&address.city=NYC&address[city]=LA",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_opt.status_code == 200
    assert res_opt.json() == {"name": "Alice", "address": None}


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


def test_form_empty_string_optional_sequence():
    class OptionalSeqForm(msgspec.Struct):
        ids: list[int] | None = None
        tags: list[str] | None = None
        pair: tuple[int, str] | None = None
        note: str | None = None

    class RequiredSeqForm(msgspec.Struct):
        ids: list[int]

    app = Chano()

    async def opt(body: OptionalSeqForm) -> OptionalSeqForm:
        return body

    async def req(body: RequiredSeqForm) -> RequiredSeqForm:
        return body

    app.add_route("/opt", opt, ["POST"])
    app.add_route("/req", req, ["POST"])
    client = make_client(app)

    res_opt = client(
        "POST",
        "/opt",
        content=b"ids=&tags=&pair=&note=",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_opt.status_code == 200
    assert res_opt.json() == {"ids": None, "tags": None, "pair": None, "note": ""}

    res_req = client(
        "POST",
        "/req",
        content=b"ids=",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_req.status_code == 422


@dataclass
class _PostponedForm:
    ids: "list[int]"
    enabled: "bool"
    age: "int | None" = None


def test_form_dataclass_postponed_annotations():
    app = Chano()

    async def submit(body: _PostponedForm) -> dict[str, Any]:
        return {"ids": body.ids, "enabled": body.enabled, "age": body.age}

    app.add_route("/postponed", submit, ["POST"])
    client = make_client(app)

    res = client(
        "POST",
        "/postponed",
        content=b"ids=1&ids=2&enabled=on&age=",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res.status_code == 200
    assert res.json() == {"ids": [1, 2], "enabled": True, "age": None}

    res_unchecked = client(
        "POST",
        "/postponed",
        content=b"ids=5",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert res_unchecked.status_code == 200
    assert res_unchecked.json() == {"ids": [5], "enabled": False, "age": None}
