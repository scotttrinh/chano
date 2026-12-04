from typing import Annotated

import pytest

from chano import Chano, Depends, Header, create_app
from chano.routing import create_route_app
from tests.helpers import make_client, write_project


def test_explicit_header_alias_is_not_normalized():
    def handler(x_id: Annotated[str, Header(alias="x_id")]):
        return x_id

    app = Chano()
    app.add_route("/", handler, ["GET"])
    client = make_client(app)
    assert (
        client("GET", "/", headers={"x-id": "wrong", "x_id": "right"}).json() == "right"
    )
    (parameter,) = client("GET", "/openapi.json").json()["paths"]["/"]["get"][
        "parameters"
    ]
    assert parameter["name"] == "x_id"


@pytest.mark.parametrize("deployed", [False, True], ids=["dev", "function"])
def test_header_lists_preserve_field_lines(
    tmp_path, isolated_project_imports, deployed
):
    write_project(
        tmp_path,
        {
            "app/items/route.py": """\
from typing import Annotated
from chano import Header

def GET(x_tag: Annotated[list[str], Header()], last_id: Annotated[int, Header()],
        counts: Annotated[list[int] | None, Header()] = None):
    return [x_tag, last_id, counts]
"""
        },
    )
    app_dir = tmp_path / "app"
    client = make_client(
        create_route_app(app_dir, "items") if deployed else create_app(app_dir)
    )
    headers = [("X-Tag", "one,two"), ("x-tag", ""), ("Last-Id", "1"), ("last-id", "2")]
    assert client("GET", "/items", headers=headers).json() == [["one,two", ""], 2, None]
    assert client("GET", "/items", headers=[*headers, ("counts", "3")]).json() == [
        ["one,two", ""],
        2,
        [3],
    ]
    assert client("GET", "/items", headers=[("last-id", "1")]).status_code == 422


def test_docs_reject_header_read_as_both_list_and_scalar():
    def first(x_tag: Annotated[str, Header()]):
        return x_tag

    def handler(
        tags: Annotated[list[str], Header(alias="X-Tag")], value=Depends(first)
    ):
        return tags

    app = Chano()
    app.add_route("/", handler, ["GET"])
    with pytest.raises(ValueError, match="header input"):
        app.openapi()


def sync_generator():
    yield "hello"


async def async_generator():
    yield "hello"


@pytest.mark.parametrize("dep", [sync_generator, async_generator])
def test_yield_dependency_rejected_at_registration(dep):
    def handler(value=Depends(dep)):
        return value

    with pytest.raises(TypeError, match="generator"):
        Chano().add_route("/", handler, ["GET"])


def positional_only(value: int, /): ...
def variadic_positional(*value: int): ...
def variadic_keyword(**value: int): ...


@pytest.mark.parametrize(
    "handler", [positional_only, variadic_positional, variadic_keyword]
)
def test_unbindable_parameters_rejected_at_registration(handler):
    with pytest.raises(TypeError, match="value"):
        Chano().add_route("/", handler, ["GET"])
