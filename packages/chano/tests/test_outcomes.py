"""HTTP outcomes, dependency short circuits, recovery schemas, and static typing."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
from pathlib import Path
from typing import Annotated, Any, Literal, NewType

import msgspec
import pytest
from hypothesis import given
from hypothesis import strategies as st

from chano import (
    Boundary,
    Chano,
    Depends,
    ErrorDetail,
    Failure,
    HTTPBearer,
    Outcome,
    Request,
    RequestValidationError,
    create_app,
    openapi,
    recover_as,
)
from chano.status import (
    OK,
    Accepted,
    BadRequest,
    Created,
    Forbidden,
    NoContent,
    NotFound,
    NotModified,
    SeeOther,
    UnprocessableContent,
)
from tests.helpers import make_client, write_project


class Item(msgspec.Struct):
    id: int
    name: str


class User(msgspec.Struct):
    name: str


class Problem(msgspec.Struct):
    title: str
    status: int = 404


class Document[T](msgspec.Struct):
    data: T


class ItemNotFound(NotFound[Problem]):
    """No item has this ID."""


class ApiCreated[T](Created[Document[T]]):
    def __init__(self, data: T, *, headers: dict[str, str] | None = None) -> None:
        super().__init__(Document(data), headers=headers)


class ApiNotFound(NotFound[Problem]):
    """Problem-formatted missing resource."""

    media_type = "application/problem+json"

    def __init__(self, title: str) -> None:
        super().__init__(Problem(title=title, status=self.status))


class EarlyHints(Outcome[None]):
    status = 103


class Bodyless204WithArg(Outcome[str]):
    status = 204


type GetResult = Item | ItemNotFound
type Enveloped[T] = ApiCreated[T] | ApiNotFound
type DefaultResult[T = int] = Created[T] | NotFound
type ChainedDefault[T = int, U = T] = Created[U] | NotFound
type AliasDetail = ErrorDetail
type PlainUnion = int | str
type MissingAlias = NotFound
type ReplacementAlias = Created[str]


class StrNotFound(NotFound[str]):
    """Plain string missing error."""


class NestedFailure[T = ErrorDetail](NotFound[T]):
    def __init__(
        self,
        content: Any,
        *,
        make_inner: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(content, headers=headers)
        self.inner = NestedFailure("inner") if make_inner else None


class MultiCreated[T = str, U = T](Created[U]):
    pass


class MultiFailure[T = str, U = T](NotFound[U]):
    pass


class GenericBase[T]:
    pass


class GenericMixin(GenericBase[int]):
    pass


class MixinNotFound(GenericMixin, NotFound):
    pass


class UnhashableMetaCreated[T](Created[Annotated[T, {"note": "unhashable"}]]):
    pass


@pytest.fixture(scope="module")
def outcomes_client():
    app = Chano(docs=False)

    def created() -> Created[Item]:
        res = Created(Item(id=1, name="book"), headers={"location": "/items/1"})
        res.set_cookie("session", "abc")
        return res

    def accepted(empty: bool = False) -> Accepted[Item] | Accepted[None]:
        if empty:
            return Accepted()
        return Accepted(Item(id=2, name="job"))

    def no_content() -> NoContent:
        res = NoContent(headers={"x-done": "1"})
        res.delete_cookie("session")
        return res

    def not_modified() -> NotModified:
        return NotModified(headers={"etag": '"v1"'})

    def ok_none() -> OK[None]:
        return OK(None, headers={"x-empty": "yes"})

    def early() -> EarlyHints:
        return EarlyHints(None, headers={"link": "</a.css>; rel=preload"})

    def custom_204() -> Bodyless204WithArg:
        return Bodyless204WithArg("ignored")

    def fail_return() -> Item | NotFound:
        err = NotFound("gone", headers={"x-reason": "missing"})
        err.set_cookie("err_cookie", "1")
        return err

    def fail_raise() -> Item | NotFound:
        err = NotFound("gone", headers={"x-reason": "missing"})
        err.set_cookie("err_cookie", "1")
        raise err

    def fail_struct() -> Item | ApiNotFound:
        return ApiNotFound("No such item")

    app.add_route("/created", created, ["POST"])
    app.add_route("/accepted", accepted, ["POST"])
    app.add_route("/no-content", no_content, ["DELETE"])
    app.add_route("/not-modified", not_modified, ["GET"])
    app.add_route("/ok-none", ok_none, ["GET"])
    app.add_route("/early", early, ["GET"])
    app.add_route("/custom-204", custom_204, ["GET"])
    app.add_route("/fail-return", fail_return, ["GET"])
    app.add_route("/fail-raise", fail_raise, ["GET"])
    app.add_route("/fail-struct", fail_struct, ["GET"])
    return make_client(app)


def test_outcome_and_failure_require_status():
    with pytest.raises(TypeError, match="status"):
        Outcome("x")
    with pytest.raises(TypeError, match="status"):
        Failure("x")


def test_outcome_created_and_accepted_responses(outcomes_client):
    r = outcomes_client("POST", "/created")
    assert r.status_code == 201
    assert r.json() == {"id": 1, "name": "book"}
    assert r.headers["location"] == "/items/1"
    assert r.headers["content-type"] == "application/json"
    assert "session=abc" in r.headers["set-cookie"]

    r = outcomes_client("POST", "/accepted")
    assert (r.status_code, r.json()) == (202, {"id": 2, "name": "job"})
    r = outcomes_client("POST", "/accepted?empty=true")
    assert (r.status_code, r.content) == (202, b"")
    assert "content-type" not in r.headers


def test_outcome_bodyless_responses(outcomes_client):
    r = outcomes_client("DELETE", "/no-content")
    assert (r.status_code, r.content) == (204, b"")
    assert r.headers["x-done"] == "1"
    assert "content-type" not in r.headers
    assert "content-length" not in r.headers
    assert "Max-Age=0" in r.headers["set-cookie"]

    r = outcomes_client("GET", "/not-modified")
    assert (r.status_code, r.content) == (304, b"")
    assert r.headers["etag"] == '"v1"'
    assert "content-type" not in r.headers
    assert "content-length" not in r.headers

    r = outcomes_client("GET", "/ok-none")
    assert (r.status_code, r.content) == (200, b"")
    assert r.headers["x-empty"] == "yes"
    assert "content-type" not in r.headers
    assert r.headers["content-length"] == "0"

    r = outcomes_client("GET", "/early")
    assert (r.status_code, r.content) == (103, b"")
    assert "content-type" not in r.headers
    assert "content-length" not in r.headers

    r = outcomes_client("GET", "/custom-204")
    assert (r.status_code, r.content) == (204, b"")
    assert "content-type" not in r.headers
    assert "content-length" not in r.headers


@pytest.mark.parametrize(
    "path",
    ["/fail-return", "/fail-raise"],
    ids=["returned", "raised"],
)
def test_outcome_returned_and_raised_failure_responses(outcomes_client, path):
    res = outcomes_client("GET", path)
    assert res.status_code == 404
    assert res.json() == {"detail": "gone"}
    assert res.headers["x-reason"] == "missing"
    assert "err_cookie=1" in res.headers["set-cookie"]


def test_outcome_problem_struct_failure_response(outcomes_client):
    r_prob = outcomes_client("GET", "/fail-struct")
    assert r_prob.status_code == 404
    assert r_prob.headers["content-type"] == "application/problem+json"
    assert r_prob.json() == {"title": "No such item", "status": 404}


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (NotFound[str], "gone"),
        (StrNotFound, "gone"),
        (NotFound[ErrorDetail], {"detail": "gone"}),
        (NotFound[Annotated[ErrorDetail, "marker"]], {"detail": "gone"}),
        (NotFound[AliasDetail], {"detail": "gone"}),
        (MultiFailure[ErrorDetail], {"detail": "gone"}),
    ],
)
def test_failure_annotation_selects_wire_payload(failure, expected):
    app = Chano(docs=False)

    def missing():
        return failure("gone")

    app.add_route("/", missing, ["GET"])
    response = make_client(app)("GET", "/")
    assert (response.status_code, response.json()) == (404, expected)


def test_nested_failure_does_not_inherit_outer_payload_type():
    outer = NestedFailure[str]("outer", make_inner=True)
    assert outer.content == "outer"
    assert outer.inner is not None
    assert outer.inner.content == ErrorDetail(detail="inner")


def test_nested_dependency_can_return_redirect_instead_of_value():
    def session() -> str | SeeOther:
        return SeeOther("/login")

    def current_user(token: str = Depends(session)) -> User:
        raise AssertionError("redirect must stop dependent calls")

    def profile(user: User = Depends(current_user)) -> User:
        return user

    app = Chano()
    app.add_route("/me", profile, ["GET"])
    response = make_client(app)("GET", "/me")
    assert (response.status_code, response.headers["location"], response.content) == (
        303,
        "/login",
        b"",
    )


@pytest.fixture(scope="module")
def return_annotation_openapi_schema():
    bearer = HTTPBearer()

    def dep_auth(token: str = Depends(bearer)) -> User | Forbidden:
        return User(name=token)

    def dep_alt_404() -> str | NotFound:
        return "ok"

    def guard() -> None | SeeOther:
        return None

    @openapi(response_description="Fetched item")
    def get_item(
        item_id: Annotated[int, msgspec.Meta(gt=0)],
        user: User = Depends(dep_auth),
        alt: str = Depends(dep_alt_404),
    ) -> GetResult:
        return Item(id=item_id, name=f"{user.name}:{alt}")

    def create_item(item: Item) -> Enveloped[Item]:
        return ApiCreated(item)

    def delete_item(item_id: int) -> NoContent | NotFound:
        return NoContent()

    def multi_200() -> Item | User:
        return Item(id=1, name="x")

    def annotated_outcome() -> Annotated[Created[int], "marker"]:
        return Created(1)

    def annotated_alias() -> Annotated[Enveloped[Item], "marker"]:
        return ApiCreated(Item(id=1, name="x"))

    def unhashable_meta() -> UnhashableMetaCreated[int]:
        return UnhashableMetaCreated(1)

    def default_alias() -> DefaultResult:
        return Created(1)

    def chained_default() -> ChainedDefault:
        return Created(1)

    def chained_override() -> ChainedDefault[str]:
        return Created("ok")

    def annotated_union() -> Annotated[int | str, msgspec.Meta(description="Keep me")]:
        return 1

    def annotated_plain_alias() -> Annotated[
        PlainUnion, msgspec.Meta(description="Alias desc")
    ]:
        return "x"

    def annotated_struct_union() -> Annotated[
        Item | User, msgspec.Meta(description="Either model")
    ]:
        return Item(id=1, name="x")

    def multi_created() -> MultiCreated[int]:
        return MultiCreated(1)

    def mixin_not_found() -> MixinNotFound:
        return MixinNotFound("gone")

    def dep_ok() -> str | OK[int]:
        return "ok"

    @openapi(response_description="Custom 200")
    def dep_200_override(x: str = Depends(dep_ok)) -> Created[int]:
        return Created(len(x))

    app = Chano()
    app.add_route(
        "/items/{item_id}", get_item, ["GET"], boundaries=[Boundary(guards=[guard])]
    )
    app.add_route("/items", create_item, ["POST"])
    app.add_route("/delete/{item_id}", delete_item, ["DELETE"])
    app.add_route("/multi", multi_200, ["GET"])
    app.add_route("/annotated-outcome", annotated_outcome, ["POST"])
    app.add_route("/annotated-alias", annotated_alias, ["POST"])
    app.add_route("/unhashable-meta", unhashable_meta, ["POST"])
    app.add_route("/default-alias", default_alias, ["POST"])
    app.add_route("/chained-default", chained_default, ["POST"])
    app.add_route("/chained-override", chained_override, ["POST"])
    app.add_route("/annotated-union", annotated_union, ["GET"])
    app.add_route("/annotated-plain-alias", annotated_plain_alias, ["GET"])
    app.add_route("/annotated-struct-union", annotated_struct_union, ["GET"])
    app.add_route("/multi-created", multi_created, ["POST"])
    app.add_route("/mixin-not-found", mixin_not_found, ["GET"])
    app.add_route("/dep-200", dep_200_override, ["POST"])
    return app.openapi()


def test_openapi_return_annotations_combines_handler_deps_and_guards(
    return_annotation_openapi_schema,
):
    # GET /items/{item_id}: 200 (with @openapi response_description), 303 (guard),
    # 401 (nested HTTPBearer without decorator), 403 (dep_auth), 404 (anyOf
    # ItemNotFound's Problem + dep_alt_404's ErrorDetail), 422 (has request inputs).
    get_res = return_annotation_openapi_schema["paths"]["/items/{item_id}"]["get"][
        "responses"
    ]
    assert list(get_res) == ["200", "303", "401", "403", "404", "422"]
    assert get_res["200"]["description"] == "Fetched item"
    assert get_res["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Item"
    }
    assert get_res["303"] == {"description": "See Other"}
    assert get_res["401"]["description"] == "Unauthorized"
    assert get_res["401"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorDetail"
    }
    assert get_res["403"]["description"] == "Forbidden"
    assert get_res["404"]["description"] == "No item has this ID."
    assert get_res["404"]["content"]["application/json"]["schema"] == {
        "anyOf": [
            {"$ref": "#/components/schemas/Problem"},
            {"$ref": "#/components/schemas/ErrorDetail"},
        ]
    }
    assert get_res["422"]["description"] == "Validation Error"
    assert get_res["422"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ValidationErrorDetail"
    }


def test_openapi_return_annotations_envelopes_and_problem_media_type(
    return_annotation_openapi_schema,
):
    schemas = return_annotation_openapi_schema["components"]["schemas"]
    # POST /items: envelope subclass resolves ApiCreated[Item] -> Document[Item] at 201,
    # ApiNotFound -> application/problem+json at 404, no invented 200.
    post_res = return_annotation_openapi_schema["paths"]["/items"]["post"]["responses"]
    assert list(post_res) == ["201", "404", "422"]
    assert post_res["201"]["description"] == "Created"
    doc_ref = post_res["201"]["content"]["application/json"]["schema"]["$ref"]
    doc_name = doc_ref.rsplit("/", 1)[-1]
    assert schemas[doc_name]["properties"]["data"] == {
        "$ref": "#/components/schemas/Item"
    }
    assert post_res["404"]["description"] == "Problem-formatted missing resource."
    assert post_res["404"]["content"]["application/problem+json"]["schema"] == {
        "$ref": "#/components/schemas/Problem"
    }


def test_openapi_return_annotations_bodyless_and_plain_unions(
    return_annotation_openapi_schema,
):
    # DELETE /delete/{item_id}: 204 bodyless, 404 ErrorDetail, 422, no 200.
    del_res = return_annotation_openapi_schema["paths"]["/delete/{item_id}"]["delete"][
        "responses"
    ]
    assert list(del_res) == ["204", "404", "422"]
    assert del_res["204"] == {"description": "No Content"}

    # GET /multi: two plain return types form anyOf on 200, no 422 (no inputs).
    multi_res = return_annotation_openapi_schema["paths"]["/multi"]["get"]["responses"]
    assert list(multi_res) == ["200"]
    assert multi_res["200"]["content"]["application/json"]["schema"] == {
        "anyOf": [
            {"$ref": "#/components/schemas/Item"},
            {"$ref": "#/components/schemas/User"},
        ]
    }


def test_openapi_return_annotations_annotated_and_generic_aliases(
    return_annotation_openapi_schema,
):
    paths = return_annotation_openapi_schema["paths"]
    ann_out = paths["/annotated-outcome"]["post"]["responses"]
    assert list(ann_out) == ["201"]
    assert ann_out["201"]["content"]["application/json"]["schema"] == {
        "type": "integer"
    }

    ann_alias = paths["/annotated-alias"]["post"]["responses"]
    assert list(ann_alias) == ["201", "404"]

    unhash = paths["/unhashable-meta"]["post"]["responses"]
    assert list(unhash) == ["201"]
    assert unhash["201"]["content"]["application/json"]["schema"] == {"type": "integer"}

    def_alias = paths["/default-alias"]["post"]["responses"]
    assert list(def_alias) == ["201", "404"]
    assert def_alias["201"]["content"]["application/json"]["schema"] == {
        "type": "integer"
    }
    assert def_alias["404"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorDetail"
    }

    chained_res = paths["/chained-default"]["post"]["responses"]
    assert chained_res["201"]["content"]["application/json"]["schema"] == {
        "type": "integer"
    }
    chained_str = paths["/chained-override"]["post"]["responses"]
    assert chained_str["201"]["content"]["application/json"]["schema"] == {
        "type": "string"
    }

    multi_res = paths["/multi-created"]["post"]["responses"]
    assert list(multi_res) == ["201"]
    assert multi_res["201"]["content"]["application/json"]["schema"] == {
        "type": "integer"
    }

    mixin_res = paths["/mixin-not-found"]["get"]["responses"]
    assert list(mixin_res) == ["404"]
    assert mixin_res["404"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/ErrorDetail"
    }


def test_openapi_return_annotations_annotated_unions_and_dep_override(
    return_annotation_openapi_schema,
):
    paths = return_annotation_openapi_schema["paths"]
    ann_union = paths["/annotated-union"]["get"]["responses"]["200"]
    assert ann_union["content"]["application/json"]["schema"] == {
        "anyOf": [{"type": "integer"}, {"type": "string"}],
        "description": "Keep me",
    }
    ann_plain = paths["/annotated-plain-alias"]["get"]["responses"]["200"]
    assert ann_plain["content"]["application/json"]["schema"] == {
        "anyOf": [{"type": "integer"}, {"type": "string"}],
        "description": "Alias desc",
    }

    ann_structs = paths["/annotated-struct-union"]["get"]["responses"]["200"]
    assert ann_structs["content"]["application/json"]["schema"] == {
        "anyOf": [
            {"$ref": "#/components/schemas/Item"},
            {"$ref": "#/components/schemas/User"},
        ],
        "description": "Either model",
    }

    dep_200 = paths["/dep-200"]["post"]["responses"]
    assert list(dep_200) == ["200", "201"]
    assert dep_200["200"]["description"] == "Custom 200"


class ApiUnprocessable(UnprocessableContent[Problem]):
    """Problem-formatted validation error."""

    media_type = "application/problem+json"

    def __init__(self, title: str) -> None:
        super().__init__(Problem(title=title, status=self.status))


def test_recover_selects_handler_by_failure_payload_type():
    def recover_detail(request: Request, exc: Failure[ErrorDetail]) -> BadRequest:
        return BadRequest(exc.content.detail)

    def recover_any(request: Request, exc: Failure[Any]) -> Forbidden:
        return Forbidden("other failure")

    def get_item(
        problem: bool = False, raised: bool = False
    ) -> Item | NotFound | ApiNotFound:
        if problem:
            return ApiNotFound("structured")
        if raised:
            raise NotFound("raised")
        return NotFound("returned")

    app = Chano()
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=[Boundary(recover=[recover_detail, recover_any])],
    )
    client = make_client(app)
    for query, status, detail in [
        ("", 400, "returned"),
        ("?raised=true", 400, "raised"),
        ("?problem=true", 403, "other failure"),
    ]:
        response = client("GET", f"/item{query}")
        assert (response.status_code, response.json()) == (status, {"detail": detail})


def test_child_lookup_recover_reraises_key_error_to_parent():
    def get_item(item_id: str):
        raise KeyError(item_id)

    def child(request: Request, error: LookupError):
        error.add_note("item lookup failed")
        raise

    def parent(request: Request, error: KeyError) -> NotFound:
        return NotFound(f"{error.args[0]}: {error.__notes__[0]}")

    app = Chano()
    app.add_route(
        "/items/{item_id}",
        get_item,
        ["GET"],
        boundaries=[Boundary(recover=[parent]), Boundary(recover=[child])],
    )
    response = make_client(app)("GET", "/items/book")
    assert (response.status_code, response.json()) == (
        404,
        {"detail": "book: item lookup failed"},
    )


def test_boundary_openapi_recover_replaces_422():
    def invalid(request: Request, error: RequestValidationError) -> ApiUnprocessable:
        return ApiUnprocessable("invalid input")

    def missing(request: Request, error: LookupError) -> ApiNotFound:
        return ApiNotFound(str(error))

    def handler(item: Item) -> Item:
        return item

    app = Chano()
    app.add_route(
        "/items", handler, ["POST"], boundaries=[Boundary(recover=[invalid, missing])]
    )
    response = make_client(app)("POST", "/items", json={})
    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {"title": "invalid input", "status": 422}
    schema = app.openapi()
    responses = schema["paths"]["/items"]["post"]["responses"]
    assert list(responses) == ["200", "422"]
    assert responses["422"]["description"] == "Problem-formatted validation error."
    assert responses["422"]["content"]["application/problem+json"]["schema"] == {
        "$ref": "#/components/schemas/Problem"
    }
    assert "ValidationErrorDetail" not in schema["components"]["schemas"]


def test_boundary_openapi_recover_respects_catch_all_precedence():
    # Earlier non-documentable catch-all stops later NotFound -> Created rewrite,
    # and non-Failure Outcomes (OK[str]) are never rewritten by recover.
    def catch_all(request: Request, error: Exception) -> Forbidden:
        return Forbidden("blocked")

    def not_found_to_created(request: Request, error: NotFound) -> Created[Item]:
        return Created(Item(id=0, name="fallback"))

    def to_problem(error: Failure[Any]) -> Problem:
        return Problem(title="recovered", status=error.status_code)

    def ok_to_forbidden(request: Request, error: OK[str]) -> Forbidden:
        return Forbidden("never")

    def ok_or_missing() -> OK[str] | NotFound:
        return OK("hi")

    app = Chano()
    app.add_route(
        "/prec",
        ok_or_missing,
        ["GET"],
        boundaries=[
            Boundary(
                recover=[
                    catch_all,
                    recover_as(to_problem, media_type="application/problem+json"),
                    not_found_to_created,
                    ok_to_forbidden,
                ]
            )
        ],
    )
    prec_res = app.openapi()["paths"]["/prec"]["get"]["responses"]
    assert list(prec_res) == ["200", "404"]
    assert set(prec_res["404"]["content"]) == {"application/json"}
    assert prec_res["200"]["content"]["application/json"]["schema"] == {
        "type": "string"
    }


def test_boundary_openapi_recover_rewrites_aliased_failure():
    def recover_aliased(request: Request, error: MissingAlias) -> ReplacementAlias:
        return Created("recovered")

    def missing_handler() -> NotFound:
        return NotFound("gone")

    app = Chano()
    app.add_route(
        "/aliased",
        missing_handler,
        ["GET"],
        boundaries=[Boundary(recover=[recover_aliased])],
    )
    aliased_res = app.openapi()["paths"]["/aliased"]["get"]["responses"]
    assert list(aliased_res) == ["201"]
    assert aliased_res["201"]["content"]["application/json"]["schema"] == {
        "type": "string"
    }


def test_boundary_openapi_recover_matches_union_payload_to_object():
    def recover_obj_payload(request: Request, error: NotFound[object]) -> Created[str]:
        return Created("obj")

    def union_payload_handler() -> NotFound[str | None]:
        return NotFound[str | None]("gone")

    app = Chano()
    app.add_route(
        "/union-payload",
        union_payload_handler,
        ["GET"],
        boundaries=[Boundary(recover=[recover_obj_payload])],
    )
    union_res = app.openapi()["paths"]["/union-payload"]["get"]["responses"]
    assert list(union_res) == ["201"]
    assert union_res["201"]["content"]["application/json"]["schema"] == {
        "type": "string"
    }


TicketNumber = NewType("TicketNumber", int)


@given(
    failure_cls=st.sampled_from([NotFound, Forbidden]),
    payload=st.one_of(
        st.tuples(st.just(int), st.integers()),
        st.tuples(st.just(bool), st.booleans()),
        st.tuples(st.just(str), st.text()),
        st.just((Literal[7], 7)),
        st.just((type(None), None)),
    ),
    recover_cls=st.sampled_from([NotFound, Forbidden]),
    expected_payload=st.sampled_from(
        [(int, int), (str, str), (object, object), (TicketNumber, int)]
    ),
)
def test_runtime_and_openapi_agree_on_recover_union(
    failure_cls: Any, payload, recover_cls: Any, expected_payload
):
    payload_annotation, value = payload
    recover_annotation, runtime_type = expected_payload
    failure_annotation = failure_cls[payload_annotation]

    def handler():
        return failure_annotation(value)

    def recover(request: Request, error) -> Created[str]:
        return Created("recovered")

    handler.__annotations__["return"] = OK[str] | failure_annotation
    recover.__annotations__["error"] = (
        Outcome[bytes]
        | Failure[bytes]
        | Annotated[recover_cls[recover_annotation], "recoverable"]
    )

    app = Chano()
    app.add_route("/item", handler, ["GET"], boundaries=[Boundary(recover=[recover])])
    response = make_client(app)("GET", "/item")
    statuses = app.openapi()["paths"]["/item"]["get"]["responses"].keys()
    matches = issubclass(failure_cls, recover_cls) and isinstance(value, runtime_type)
    expected_status = 201 if matches else failure_cls.status
    assert response.status_code == expected_status
    assert statuses == {"200", str(response.status_code)}


def test_recover_union_covers_all_failure_payload_members():
    def handler(text: bool = False) -> NotFound[int | str]:
        return NotFound[int | str]("gone" if text else 1)

    def recover(request: Request, error: NotFound[int] | NotFound[str]) -> Created[str]:
        return Created("recovered")

    app = Chano()
    app.add_route("/item", handler, ["GET"], boundaries=[Boundary(recover=[recover])])
    client = make_client(app)
    assert client("GET", "/item").status_code == 201
    assert client("GET", "/item?text=true").status_code == 201
    assert app.openapi()["paths"]["/item"]["get"]["responses"].keys() == {"201", "422"}


type Positive[T] = Annotated[T, msgspec.Meta(gt=0)]
type PositiveOrText = Positive[int] | str


def test_openapi_preserves_constraints_on_aliased_union_members():
    def handler() -> PositiveOrText:
        return 1

    app = Chano()
    app.add_route("/item", handler, ["GET"])
    schema = app.openapi()["paths"]["/item"]["get"]["responses"]["200"]
    assert schema["content"]["application/json"]["schema"] == {
        "anyOf": [{"type": "integer", "exclusiveMinimum": 0}, {"type": "string"}]
    }


def test_local_schedule_runner_ignores_boundary(tmp_path, isolated_project_imports):
    app_dir = tmp_path / "app"
    schedule_module = (
        "from chano import ScheduleConfig\n"
        "from chano.status import NotFound\n"
        "schedule = ScheduleConfig(cron='0 * * * *')\n"
    )
    write_project(
        app_dir,
        {
            "boundary.py": (
                "from chano import Boundary\nfrom chano.status import SeeOther\n"
                "def login(): return SeeOther('/login')\n"
                "boundary = Boundary(guards=[login])\n"
            ),
            "ret/schedule.py": schedule_module
            + "def RUN(): return NotFound('returned')\n",
            "exc/schedule.py": schedule_module
            + "def RUN(): raise NotFound('raised')\n",
        },
    )
    app = create_app(app_dir)
    res_ret = asyncio.run(app.run_schedule("ret"))
    assert isinstance(res_ret, NotFound)
    assert res_ret.content.detail == "returned"

    with pytest.raises(NotFound) as exc_info:
        asyncio.run(app.run_schedule("exc"))
    assert exc_info.value.content.detail == "raised"


def test_typing_fixtures():
    fixtures = Path(__file__).parent / "typing"
    bad_file = fixtures / "bad.py"

    def check(path):
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "ty",
                "check",
                "--output-format",
                "concise",
                str(path),
            ],
            cwd=fixtures,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )

    ok = check(fixtures / "ok.py")
    assert ok.returncode == 0, ok.stdout

    expected_lines = {
        lineno
        for lineno, line in enumerate(bad_file.read_text().splitlines(), start=1)
        if "# type-error" in line
    }
    assert expected_lines, "bad.py must contain marked # type-error lines"

    bad_result = check(bad_file)
    assert bad_result.returncode != 0
    reported_lines = {
        int(match.group(1))
        for match in re.finditer(r"bad\.py:(\d+):\d+:\s+error\[", bad_result.stdout)
    }
    assert reported_lines == expected_lines, bad_result.stdout


type _MyOK = OK[int]


def test_outcome_type_alias_route_and_schema():
    app = Chano()

    def get_number() -> _MyOK:
        return OK(42)

    app.add_route("/num", get_number, methods=["GET"])
    client = make_client(app)

    resp = client("GET", "/num")
    assert resp.status_code == 200
    assert resp.json() == 42

    schema = app.openapi()
    ok_schema = schema["paths"]["/num"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert ok_schema == {"type": "integer"}
