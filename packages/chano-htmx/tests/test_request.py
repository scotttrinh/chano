import asyncio

import httpx
import pytest

from chano import Chano, Depends
from chano.requests import Request
from chano_htmx.request import Htmx, get_htmx


async def _empty_receive() -> dict[str, object]:
    return {"type": "http.request", "body": b"", "more_body": False}


def _make_request(headers: dict[str, str], root_path: str = "") -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "root_path": root_path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    return Request(scope, _empty_receive)


# @lat: [[tests#Chano HTMX#HTMX request metadata and base_path URLs]]
def test_get_htmx_parses_headers_and_builds_base_path_urls():
    req = _make_request(
        {
            "HX-Request": "true",
            "HX-Request-Type": "partial",
            "HX-Target": "ul#todo-list",
            "HX-Source": "button#add-btn",
        },
        root_path="/web",
    )
    hx = get_htmx(req)
    assert isinstance(hx, Htmx)
    assert hx.request is True
    assert hx.request_type == "partial"
    assert hx.is_partial is True
    assert hx.boosted is False
    assert hx.history_restore is False
    assert hx.target == "ul#todo-list"
    assert hx.source == "button#add-btn"
    assert hx.url("/todos/1") == "/web/todos/1"
    assert hx.url("/") == "/web/"
    assert hx.targets("#todo-list") is True
    assert hx.targets("ul#todo-list") is True
    assert hx.targets("#other") is False
    assert hx.targets("div#todo-list") is False


def test_get_htmx_non_htmx_defaults_and_url_without_base_path():
    req = _make_request({})
    hx = get_htmx(req)
    assert hx == Htmx()
    assert hx.request is False
    assert hx.request_type is None
    assert hx.is_partial is False
    assert hx.boosted is False
    assert hx.history_restore is False
    assert hx.target is None
    assert hx.targets("#anything") is False
    assert hx.source is None
    assert hx.current_url is None
    assert hx.base_path == ""
    assert hx.url("/todos/1") == "/todos/1"
    assert hx.url("todos/1") == "/todos/1"
    assert hx.url("/") == "/"


def test_get_htmx_full_boosted_and_history_restore_headers():
    req_full = _make_request(
        {
            "HX-Request": "true",
            "HX-Request-Type": "full",
            "HX-Boosted": "false",
            "HX-History-Restore-Request": "true",
            "HX-Source": "a#nav-link",
            "HX-Current-URL": "https://example.com/todos",
        },
        root_path="/web/",
    )
    hx = get_htmx(req_full)
    assert hx.request is True
    assert hx.request_type == "full"
    assert hx.is_partial is False
    assert hx.boosted is False
    assert hx.history_restore is True
    assert hx.source == "a#nav-link"
    assert hx.current_url == "https://example.com/todos"
    assert hx.url("/todos/1") == "/web/todos/1"
    assert hx.url("/") == "/web/"

    req_boosted = _make_request(
        {
            "HX-Request": "true",
            "HX-Request-Type": "partial",
            "HX-Boosted": "true",
        }
    )
    hx_boosted = get_htmx(req_boosted)
    assert hx_boosted.boosted is True
    assert hx_boosted.is_partial is False

    req_history = _make_request(
        {
            "HX-Request": "true",
            "HX-History-Restore-Request": "true",
        }
    )
    hx_history = get_htmx(req_history)
    assert hx_history.history_restore is True
    assert hx_history.is_partial is False


def test_htmx_struct_is_frozen():
    hx = Htmx(request=True)
    with pytest.raises(AttributeError):
        hx.request = False  # ty: ignore[invalid-assignment]


def test_depends_get_htmx_in_chano_route():
    from chano_htmx import Htmx as ExportedHtmx
    from chano_htmx import get_htmx as exported_get_htmx

    assert ExportedHtmx is Htmx
    assert exported_get_htmx is get_htmx

    app = Chano(base_path="/web")

    async def route_handler(hx: Htmx = Depends(get_htmx)) -> dict[str, object]:
        return {
            "request": hx.request,
            "boosted": hx.boosted,
            "target": hx.target,
            "url": hx.url("/todos/1"),
        }

    app.add_route("/web/todos", route_handler, ["GET"])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app, root_path="/web")
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            res_hx = await client.get(
                "/todos",
                headers={"HX-Request": "true", "HX-Target": "list"},
            )
            assert res_hx.status_code == 200
            assert res_hx.json() == {
                "request": True,
                "boosted": False,
                "target": "list",
                "url": "/web/todos/1",
            }

            res_plain = await client.get("/todos")
            assert res_plain.status_code == 200
            assert res_plain.json() == {
                "request": False,
                "boosted": False,
                "target": None,
                "url": "/web/todos/1",
            }

    asyncio.run(run())


def test_depends_get_htmx_propagates_chano_base_path_without_root_path():
    app = Chano(base_path="/web")

    async def route_handler(hx: Htmx = Depends(get_htmx)) -> dict[str, str]:
        return {"base_path": hx.base_path, "url": hx.url("/todos/1")}

    app.add_route("/web/todos", route_handler, ["GET"])

    async def run() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            res = await client.get("/web/todos")
            assert res.status_code == 200
            assert res.json() == {"base_path": "/web", "url": "/web/todos/1"}

    asyncio.run(run())
