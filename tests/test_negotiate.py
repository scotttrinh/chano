import msgspec

from chano import (
    Boundary,
    Chano,
    Negotiate,
    NotAcceptable,
    RedirectResponse,
    Request,
)
from chano.responses import HTMLResponse, PlainTextResponse, Response, StreamingResponse
from chano.status import OK, NoContent
from tests.helpers import make_client


class Item(msgspec.Struct):
    name: str


# @lat: [[tests#Content negotiation#Boundary negotiate runs leaf to root]]
def test_negotiate_leaf_to_root_and_outcome_content_preserved():
    seen: list[str] = []

    def root_neg(req: Request, result: object) -> Response | None:
        seen.append("root")
        return None

    def leaf_neg(req: Request, result: object) -> Response | None:
        seen.append("leaf")
        if isinstance(result, OK) and isinstance(result.content, Item):
            return HTMLResponse(
                f"<p>{result.content.name}</p>", status_code=result.status_code
            )
        return None

    async def get_item() -> OK[Item]:
        return OK(Item(name="widget"))

    app = Chano(negotiate=(root_neg,))
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(Boundary(), Boundary(negotiate=(leaf_neg,))),
    )

    client = make_client(app)
    res = client("GET", "/item", headers={"accept": "text/html"})
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert res.text == "<p>widget</p>"
    assert seen == ["leaf"]


# @lat: [[tests#Content negotiation#Falls back to Chano negotiate hooks]]
def test_negotiate_falls_back_to_chano_root_hook():
    seen: list[str] = []

    def leaf_neg(req: Request, result: object) -> Response | None:
        seen.append("leaf")
        return None

    def app_neg(req: Request, result: object) -> Response | None:
        seen.append("app")
        if isinstance(result, Item):
            return HTMLResponse(f"<b>{result.name}</b>")
        return None

    async def get_item() -> Item:
        return Item(name="gadget")

    app = Chano(negotiate=(app_neg,))
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(Boundary(negotiate=(leaf_neg,)),),
    )

    client = make_client(app)
    res = client("GET", "/item", headers={"accept": "text/html"})
    assert res.status_code == 200
    assert res.text == "<b>gadget</b>"
    assert seen == ["leaf", "app"]


def test_async_negotiate_hook():
    async def async_neg(req: Request, result: object) -> Response | None:
        if isinstance(result, Item):
            return HTMLResponse(f"<span>{result.name}</span>")
        return None

    neg: Negotiate = async_neg

    async def get_item() -> Item:
        return Item(name="async-widget")

    app = Chano(negotiate=(neg,))
    app.add_route("/item", get_item, ["GET"])

    client = make_client(app)
    res = client("GET", "/item", headers={"accept": "text/html"})
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert res.text == "<span>async-widget</span>"


# @lat: [[tests#Content negotiation#Strict Accept returns 406]]
def test_strict_accept_returns_406_when_json_excluded():
    app = Chano()

    async def get_item() -> Item:
        return Item(name="widget")

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)
    res = client("GET", "/item", headers={"accept": "application/xml"})
    assert res.status_code == 406


# @lat: [[tests#Content negotiation#Accept q=0 and wildcards]]
def test_accept_q_zero_exclusion():
    app = Chano()

    async def get_item() -> Item:
        return Item(name="widget")

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    assert (
        client("GET", "/item", headers={"accept": "application/json;q=0"}).status_code
        == 406
    )
    assert (
        client(
            "GET", "/item", headers={"accept": "application/json;q=0, */*;q=0.8"}
        ).status_code
        == 406
    )


def test_accept_wildcards_and_browser_header_match_json():
    app = Chano()

    async def get_item() -> Item:
        return Item(name="widget")

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    assert client("GET", "/item", headers={"accept": "*/*"}).status_code == 200
    assert (
        client("GET", "/item", headers={"accept": "application/*"}).status_code == 200
    )
    browser_accept = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
    res = client("GET", "/item", headers={"accept": browser_accept})
    assert res.status_code == 200
    assert res.json() == {"name": "widget"}


# @lat: [[tests#Content negotiation#Boundary recover handles NotAcceptable]]
def test_boundary_recover_catches_not_acceptable():
    def recover_406(req: Request, exc: NotAcceptable) -> Response:
        return PlainTextResponse("custom 406", status_code=406)

    async def get_item() -> Item:
        return Item(name="widget")

    app = Chano()
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(Boundary(recover=(recover_406,)),),
    )

    client = make_client(app)
    res = client("GET", "/item", headers={"accept": "application/xml"})
    assert res.status_code == 406
    assert res.text == "custom 406"


def test_response_passthrough_when_no_hook_matches():
    def noop_neg(req: Request, result: object) -> Response | None:
        return None

    async def get_html() -> HTMLResponse:
        return HTMLResponse("<p>raw</p>")

    app = Chano(negotiate=(noop_neg,))
    app.add_route("/html", get_html, ["GET"])

    client = make_client(app)
    ok = client("GET", "/html", headers={"accept": "text/html"})
    assert ok.status_code == 200
    assert ok.text == "<p>raw</p>"

    not_ok = client("GET", "/html", headers={"accept": "application/json"})
    assert not_ok.status_code == 406


# @lat: [[tests#Content negotiation#Bodyless and raw responses skip Accept]]
def test_bodyless_and_untyped_responses_skip_accept_check():
    app = Chano()

    async def no_content() -> NoContent:
        return NoContent()

    async def redirect() -> RedirectResponse:
        return RedirectResponse("/other")

    async def stream() -> StreamingResponse:
        return StreamingResponse(iter([b"chunk"]))

    app.add_route("/empty", no_content, ["GET"])
    app.add_route("/redir", redirect, ["GET"])
    app.add_route("/stream", stream, ["GET"])

    client = make_client(app)
    assert (
        client("GET", "/empty", headers={"accept": "application/xml"}).status_code
        == 204
    )
    assert (
        client("GET", "/redir", headers={"accept": "application/xml"}).status_code
        == 307
    )
    assert (
        client("GET", "/stream", headers={"accept": "application/xml"}).status_code
        == 200
    )
