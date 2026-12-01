from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import msgspec
import pytest

from chano import (
    Boundary,
    CallNext,
    Chano,
    Depends,
    NotAcceptable,
    PlainTextResponse,
    RedirectResponse,
    Rendered,
    Representation,
    Request,
    RequestValidationError,
    Response,
    SelectedRepresentation,
    ServerSentEvent,
    SSEResponse,
    StreamingResponse,
    create_app,
    represent,
    represent_html,
    represent_json,
    represent_markdown,
    representation,
)
from chano.status import (
    OK,
    Accepted,
    Created,
    NoContent,
    NotFound,
    NotModified,
    SeeOther,
)
from tests.helpers import make_client

BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


class Item(msgspec.Struct):
    id: int
    name: str


class SafeHtml:
    def __init__(self, markup: str) -> None:
        self._markup = markup

    def __html__(self) -> str:
        return self._markup


represent_csv = representation("text/csv")


def item_html(item: Item) -> str:
    return f"<h1>{item.name}</h1>"


def item_md(item: Item) -> str:
    return f"# {item.name}"


def item_csv(item: Item) -> str:
    return f"{item.id},{item.name}"


# @lat: [[tests#Representations#Undecorated route produces JSON only]]
def test_undecorated_route_produces_json_only():
    app = Chano()

    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    for headers in (
        {},
        {"accept": ""},
        {"accept": "*/*"},
        {"accept": "application/json"},
        {"accept": "application/*"},
        {"accept": BROWSER_ACCEPT},
    ):
        res = client("GET", "/item", headers=headers)
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("application/json")
        assert res.json() == {"id": 1, "name": "widget"}

    for headers in (
        {"accept": "text/html"},
        {"accept": "application/xml"},
        {"accept": "application/json;q=0"},
        {"accept": "application/json;q=0, */*;q=0.8"},
    ):
        res = client("GET", "/item", headers=headers)
        assert res.status_code == 406
        assert res.headers["content-type"].startswith("application/json")
        assert "detail" in res.json()


# @lat: [[tests#Representations#Stack is the complete list]]
def test_stack_is_complete_list_html_only_rejects_json():
    app = Chano()

    @represent_html(item_html)
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    html_res = client("GET", "/item", headers={"accept": "text/html"})
    assert html_res.status_code == 200
    assert html_res.headers["content-type"] == "text/html; charset=utf-8"
    assert html_res.text == "<h1>widget</h1>"

    default_res = client("GET", "/item")
    assert default_res.status_code == 200
    assert default_res.text == "<h1>widget</h1>"

    json_res = client("GET", "/item", headers={"accept": "application/json"})
    assert json_res.status_code == 406
    assert json_res.headers["content-type"].startswith("application/json")


# @lat: [[tests#Representations#Selection by q-value, specificity, and stack order]]
def test_selection_by_q_value_specificity_and_stack_order():
    app = Chano()

    @represent_html(item_html)
    @represent_json
    @represent_markdown(item_md)
    async def html_first() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    @represent_json
    @represent_html(item_html)
    @represent_markdown(item_md)
    async def json_first() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app.add_route("/html-first", html_first, ["GET"])
    app.add_route("/json-first", json_first, ["GET"])
    client = make_client(app)

    # Higher q-value wins regardless of stack order
    res = client(
        "GET",
        "/html-first",
        headers={"accept": "text/html;q=0.5, text/markdown;q=0.9"},
    )
    assert res.status_code == 200
    assert res.headers["content-type"] == "text/markdown; charset=utf-8"
    assert res.text == "# widget"

    # Equal q-values and equal specificity break ties by stack order (top first)
    tie_accept = "text/html;q=0.8, application/json;q=0.8"
    res_hf = client("GET", "/html-first", headers={"accept": tie_accept})
    assert res_hf.headers["content-type"].startswith("text/html")

    res_jf = client("GET", "/json-first", headers={"accept": tie_accept})
    assert res_jf.headers["content-type"].startswith("application/json")

    # Equal q-values break ties by stack order (top first), even with wildcard
    res_tie_wildcard = client(
        "GET", "/json-first", headers={"accept": "text/html, */*"}
    )
    assert res_tie_wildcard.headers["content-type"].startswith("application/json")

    # Specificity picks the q-value for each candidate; highest q wins
    res_spec_low = client(
        "GET", "/html-first", headers={"accept": "text/html;q=0.5, */*;q=0.8"}
    )
    assert res_spec_low.headers["content-type"].startswith("application/json")

    res_spec_high = client(
        "GET", "/json-first", headers={"accept": "text/html;q=0.9, */*;q=0.8"}
    )
    assert res_spec_high.headers["content-type"].startswith("text/html")

    # Explicit q=0 overrides a matching wildcard
    res_excl = client(
        "GET",
        "/json-first",
        headers={"accept": "application/json;q=0, text/html;q=0, */*;q=0.8"},
    )
    assert res_excl.status_code == 200
    assert res_excl.headers["content-type"].startswith("text/markdown")


# @lat: [[tests#Representations#Missing, empty, and wildcard Accept]]
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"accept": ""},
        {"accept": "   "},
        {"accept": "*/*"},
    ],
)
def test_missing_empty_and_wildcard_accept_select_top_decorator(
    headers: dict[str, str],
):
    app = Chano()

    @represent_markdown(item_md)
    @represent_html(item_html)
    @represent_json
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    res = client("GET", "/item", headers=headers)
    assert res.status_code == 200
    assert res.headers["content-type"] == "text/markdown; charset=utf-8"
    assert res.text == "# widget"


# @lat: [[tests#Representations#Browser Accept selects HTML]]
def test_browser_accept_selects_html_when_in_stack():
    app = Chano()

    @represent_json
    @represent_html(item_html)
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    res = client("GET", "/item", headers={"accept": BROWSER_ACCEPT})
    assert res.status_code == 200
    assert res.headers["content-type"] == "text/html; charset=utf-8"
    assert res.text == "<h1>widget</h1>"


# @lat: [[tests#Representations#Duplicate media types fail at load]]
def test_duplicate_media_type_raises_at_load(
    tmp_path: Path, isolated_project_imports: None
):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "route.py").write_text(
        "from chano import represent_html\n"
        "from chano.status import OK\n"
        "def v1(x: str) -> str:\n"
        "    return x\n"
        "def v2(x: str) -> str:\n"
        "    return x\n"
        "@represent_html(v1)\n"
        "@represent_html(v2)\n"
        "async def GET() -> OK[str]:\n"
        "    return OK('hi')\n"
    )

    with pytest.raises(ValueError, match="text/html"):
        create_app(app_dir)

    with pytest.raises(ValueError, match="text/html"):

        @represent(
            Representation("text/html", item_html),
            Representation("TEXT/HTML", item_html),
        )
        async def dup_obj() -> OK[Item]:
            return OK(Item(id=1, name="x"))


# @lat: [[tests#Representations#Third-party representation factory and object]]
def test_third_party_representation_factory_and_object():
    app = Chano()
    seen: list[SelectedRepresentation | None] = []

    def csv_with_req(item: Item, request: Request) -> str:
        seen.append(request.representation)
        return item_csv(item)

    @represent_csv(csv_with_req)
    @represent_json
    async def via_factory() -> OK[Item]:
        return OK(Item(id=7, name="bolt"))

    @represent(Representation("text/csv", csv_with_req))
    @represent_html(item_html)
    async def via_object() -> OK[Item]:
        return OK(Item(id=8, name="nut"))

    app.add_route("/factory", via_factory, ["GET"])
    app.add_route("/object", via_object, ["GET"])
    client = make_client(app)

    r1 = client("GET", "/factory", headers={"accept": "text/csv"})
    assert r1.status_code == 200
    assert r1.headers["content-type"] == "text/csv; charset=utf-8"
    assert r1.text == "7,bolt"

    r2 = client("GET", "/object", headers={"accept": "text/csv"})
    assert r2.status_code == 200
    assert r2.headers["content-type"] == "text/csv; charset=utf-8"
    assert r2.text == "8,nut"

    assert seen == [
        SelectedRepresentation(media_type="text/csv", name="csv"),
        SelectedRepresentation(media_type="text/csv", name="csv"),
    ]


# @lat: [[tests#Representations#406 runs before handler and guards]]
def test_406_returned_before_handler_guards_and_decoding_with_json_body():
    app = Chano()
    events: list[str] = []

    def guard(request: Request) -> None:
        events.append(f"guard:{request.representation}")

    @represent_html(item_html)
    async def create_item(item: Item) -> OK[Item]:
        events.append("handler")
        return OK(item)

    app.add_route(
        "/items",
        create_item,
        ["POST"],
        boundaries=(Boundary(guards=(guard,)),),
    )

    def recover_406(request: Request, exc: NotAcceptable) -> Response:
        events.append("recover")
        return PlainTextResponse(f"custom-406:{request.representation}", 406)

    app.add_route(
        "/recovered",
        create_item,
        ["POST"],
        boundaries=(Boundary(guards=(guard,), recover=(recover_406,)),),
    )

    client = make_client(app)

    # Invalid body + unsupported Accept -> 406 before guard, body decoding, or handler
    res = client(
        "POST",
        "/items",
        content=b"not-json",
        headers={"accept": "application/json", "content-type": "application/json"},
    )
    assert res.status_code == 406
    assert res.headers["content-type"].startswith("application/json")
    assert "detail" in res.json()
    assert events == []

    # Selection 406 returns JSON directly and does NOT flow through Boundary.recover
    rec = client("POST", "/recovered", headers={"accept": "application/xml"})
    assert rec.status_code == 406
    assert rec.headers["content-type"].startswith("application/json")
    assert "detail" in rec.json()
    assert events == []


# @lat: [[tests#Representations#Outcome status, headers, cookies, and Rendered headers]]
def test_outcome_status_headers_cookies_and_rendered_headers_survive_view():
    app = Chano()

    def view(item: Item) -> Rendered:
        return Rendered(
            SafeHtml(f"<article>{item.name}</article>"),
            headers={
                "HX-Trigger": "itemCreated",
                "X-Override": "from-view",
                "Content-Type": "application/json",
                "Content-Length": "999",
            },
        )

    @represent_html(view)
    async def create_item() -> Created[Item]:
        outcome = Created(
            Item(id=2, name="<b>raw</b>"),
            headers={
                "Location": "/items/2",
                "X-From-Outcome": "yes",
                "X-Override": "from-outcome",
            },
        )
        outcome.set_cookie("sid", "abc123")
        return outcome

    def raw_str_view(item: Item) -> str:
        return f"<p>{item.name}</p>"

    @represent_html(raw_str_view)
    async def raw_str() -> OK[Item]:
        return OK(Item(id=3, name="<em>unescaped</em>"))

    app.add_route("/items", create_item, ["POST"])
    app.add_route("/raw", raw_str, ["GET"])
    client = make_client(app)

    res = client("POST", "/items", headers={"accept": "text/html"})
    assert res.status_code == 201
    assert res.headers["content-type"] == "text/html; charset=utf-8"
    assert res.headers["content-length"] == str(len(res.content))
    assert res.headers["location"] == "/items/2"
    assert res.headers["x-from-outcome"] == "yes"
    assert res.headers["hx-trigger"] == "itemCreated"
    assert res.headers["x-override"] == "from-view"
    assert "sid=abc123" in res.headers["set-cookie"]
    assert res.text == "<article><b>raw</b></article>"

    # Plain str returned by a view is not HTML-escaped by core
    res_raw = client("GET", "/raw", headers={"accept": "text/html"})
    assert res_raw.status_code == 200
    assert res_raw.text == "<p><em>unescaped</em></p>"


# @lat: [[tests#Representations#Views receive Request and shared Depends cache]]
def test_view_receives_request_and_shared_depends_cache():
    app = Chano()
    shared_calls = 0
    view_only_calls = 0
    guard_seen: list[SelectedRepresentation | None] = []

    def get_shared() -> str:
        nonlocal shared_calls
        shared_calls += 1
        return f"user-{shared_calls}"

    def get_nav() -> str:
        nonlocal view_only_calls
        view_only_calls += 1
        return "main-nav"

    def guard(
        request: Request,
        user: str = Depends(get_shared),
    ) -> None:
        guard_seen.append(request.representation)

    def html_view(
        item: Item,
        request: Request,
        user: str = Depends(get_shared),
        nav: str = Depends(get_nav),
    ) -> str:
        rep = request.representation
        assert rep is not None
        return f"{item.name}|{user}|{nav}|{rep.media_type}|{rep.name}"

    @represent_html(html_view)
    @represent_json
    async def get_item(user: str = Depends(get_shared)) -> OK[Item]:
        return OK(Item(id=1, name=f"for:{user}"))

    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(Boundary(guards=(guard,)),),
    )
    client = make_client(app)

    # HTML: guard, handler, and view share get_shared (1 call); get_nav runs once
    res_html = client("GET", "/item", headers={"accept": "text/html"})
    assert res_html.status_code == 200
    assert res_html.text == "for:user-1|user-1|main-nav|text/html|html"
    assert shared_calls == 1
    assert view_only_calls == 1
    assert guard_seen == [SelectedRepresentation(media_type="text/html", name="html")]

    # JSON: get_shared runs once for this request; view-only get_nav is skipped
    res_json = client("GET", "/item", headers={"accept": "application/json"})
    assert res_json.status_code == 200
    assert res_json.json() == {"id": 1, "name": "for:user-2"}
    assert shared_calls == 2
    assert view_only_calls == 1
    assert guard_seen[-1] == SelectedRepresentation(
        media_type="application/json", name="json"
    )


# @lat: [[tests#Representations#Sync and async views]]
def test_sync_and_async_views():
    app = Chano()

    def sync_view(item: Item) -> SafeHtml:
        return SafeHtml(f"<span>sync:{item.name}</span>")

    async def async_view(item: Item, request: Request) -> Rendered:
        return Rendered(
            f"async:{item.name}:{request.method}",
            headers={"X-Async": "true"},
        )

    @represent_html(sync_view)
    @represent_markdown(async_view)
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app.add_route("/item", get_item, ["GET"])
    client = make_client(app)

    r_sync = client("GET", "/item", headers={"accept": "text/html"})
    assert r_sync.status_code == 200
    assert r_sync.text == "<span>sync:widget</span>"

    r_async = client("GET", "/item", headers={"accept": "text/markdown"})
    assert r_async.status_code == 200
    assert r_async.headers["content-type"] == "text/markdown; charset=utf-8"
    assert r_async.headers["x-async"] == "true"
    assert r_async.text == "async:widget:GET"


# @lat: [[tests#Representations#Bodyless outcomes and raw Responses skip views]]
def test_bodyless_outcomes_and_raw_responses_skip_views():
    app = Chano()
    view_calls = 0

    def html_view(item: Item) -> str:
        nonlocal view_calls
        view_calls += 1
        return f"<p>{item.name}</p>"

    @represent_html(html_view)
    async def handler(
        kind: str = "item",
    ) -> (
        OK[Item] | Accepted[Item] | Accepted[None] | NoContent | SeeOther | NotModified
    ):
        if kind == "no_content":
            return NoContent()
        if kind == "see_other":
            return SeeOther("/next")
        if kind == "not_modified":
            return NotModified()
        if kind == "accepted_empty":
            return Accepted()
        if kind == "accepted_body":
            return Accepted(Item(id=5, name="queued"))
        return OK(Item(id=1, name="ok"))

    @represent_html(html_view)
    async def raw_branch(raw: bool = False) -> Any:
        if raw:
            return PlainTextResponse("raw-file", headers={"X-Raw": "1"})
        return OK(Item(id=1, name="ok"))

    async def stream_route() -> StreamingResponse:
        return StreamingResponse(iter([b"chunk"]))

    async def sse_route() -> SSEResponse:
        return SSEResponse([ServerSentEvent(data="hello")])

    async def redirect_route() -> RedirectResponse:
        return RedirectResponse("/other")

    app.add_route("/item", handler, ["GET"])
    app.add_route("/raw", raw_branch, ["GET"])
    app.add_route("/stream", stream_route, ["GET"])
    app.add_route("/sse", sse_route, ["GET"])
    app.add_route("/redir", redirect_route, ["GET"])

    client = make_client(app)

    r_nc = client("GET", "/item?kind=no_content", headers={"accept": "text/html"})
    assert r_nc.status_code == 204
    assert r_nc.content == b""

    r_so = client("GET", "/item?kind=see_other", headers={"accept": "text/html"})
    assert r_so.status_code == 303
    assert r_so.headers["location"] == "/next"
    assert r_so.content == b""

    r_nm = client("GET", "/item?kind=not_modified", headers={"accept": "text/html"})
    assert r_nm.status_code == 304
    assert r_nm.content == b""

    r_ae = client("GET", "/item?kind=accepted_empty", headers={"accept": "text/html"})
    assert r_ae.status_code == 202
    assert r_ae.content == b""
    assert "content-type" not in r_ae.headers

    # Raw Response returned from a decorated handler skips view and Accept check
    r_raw = client("GET", "/raw?raw=true", headers={"accept": "text/html"})
    assert r_raw.status_code == 200
    assert r_raw.headers["content-type"] == "text/plain; charset=utf-8"
    assert r_raw.headers["x-raw"] == "1"
    assert r_raw.text == "raw-file"

    assert view_calls == 0

    # Accepted with a payload DOES invoke the view
    r_ab = client("GET", "/item?kind=accepted_body", headers={"accept": "text/html"})
    assert r_ab.status_code == 202
    assert r_ab.text == "<p>queued</p>"
    assert view_calls == 1

    # Undecorated raw Response endpoints opt out of Accept rejection
    assert (
        client("GET", "/stream", headers={"accept": "application/xml"}).status_code
        == 200
    )
    assert (
        client("GET", "/sse", headers={"accept": "text/event-stream"}).status_code
        == 200
    )
    assert (
        client("GET", "/redir", headers={"accept": "application/xml"}).status_code
        == 307
    )


# @lat: [[tests#Representations#Vary Accept only with multiple representations]]
def test_vary_accept_added_only_with_multiple_representations():
    app = Chano()

    async def json_only() -> OK[Item]:
        return OK(Item(id=1, name="a"))

    @represent_html(item_html)
    async def html_only() -> OK[Item]:
        return OK(Item(id=1, name="a"))

    def html_with_vary(item: Item) -> Rendered:
        return Rendered(f"<p>{item.name}</p>", headers={"Vary": "Origin"})

    @represent_html(html_with_vary)
    @represent_json
    async def multi(missing: bool = False) -> OK[Item] | NotFound:
        if missing:
            return NotFound("nope")
        return OK(Item(id=1, name="a"))

    async def short_circuit(request: Request, call_next: CallNext) -> Response:
        if request.headers.get("x-short"):
            return PlainTextResponse("short-circuited", 200)
        return await call_next(request)

    app.add_route("/json-only", json_only, ["GET"])
    app.add_route("/html-only", html_only, ["GET"])
    app.add_route(
        "/multi",
        multi,
        ["GET"],
        boundaries=(Boundary(wrap=(short_circuit,)),),
    )
    client = make_client(app)

    assert "vary" not in client("GET", "/json-only").headers
    assert "vary" not in client("POST", "/json-only").headers
    assert (
        "vary"
        not in client("GET", "/html-only", headers={"accept": "text/html"}).headers
    )

    r_html = client("GET", "/multi", headers={"accept": "text/html"})
    assert r_html.status_code == 200
    assert r_html.headers["vary"] == "Origin, Accept"

    r_json = client("GET", "/multi", headers={"accept": "application/json"})
    assert r_json.status_code == 200
    assert r_json.headers["vary"] == "Accept"

    r_404 = client("GET", "/multi?missing=true", headers={"accept": "text/html"})
    assert r_404.status_code == 404
    assert r_404.headers["vary"] == "Accept"

    r_406 = client("GET", "/multi", headers={"accept": "application/xml"})
    assert r_406.status_code == 406
    assert r_406.headers["vary"] == "Accept"

    r_405 = client("POST", "/multi")
    assert r_405.status_code == 405
    assert r_405.headers["vary"] == "Accept"

    r_wrap = client("GET", "/multi", headers={"x-short": "1"})
    assert r_wrap.status_code == 200
    assert r_wrap.text == "short-circuited"
    assert r_wrap.headers["vary"] == "Accept"


# @lat: [[tests#Representations#Failures reach recover with request.representation]]
def test_failure_reaches_recover_with_request_representation_set():
    app = Chano()
    seen: list[tuple[int, SelectedRepresentation | None]] = []

    def recover_failure(
        request: Request, exc: NotFound | RequestValidationError
    ) -> Response:
        seen.append((exc.status_code, request.representation))
        rep = request.representation
        if rep is not None and rep.media_type == "text/html":
            return Response(
                f"<div class='err'>{exc.status_code}</div>",
                status_code=exc.status_code,
                media_type="text/html",
            )
        raise exc

    @represent_html(item_html)
    @represent_json
    async def get_item(item_id: int) -> OK[Item] | NotFound:
        if item_id == 0:
            return NotFound("missing")
        if item_id < 0:
            raise NotFound("raised")
        return OK(Item(id=item_id, name="ok"))

    app.add_route(
        "/items/{item_id}",
        get_item,
        ["GET"],
        boundaries=(Boundary(recover=(recover_failure,)),),
    )
    client = make_client(app)

    # Returned Failure for HTML request -> recover sees text/html
    r_ret = client("GET", "/items/0", headers={"accept": "text/html"})
    assert r_ret.status_code == 404
    assert r_ret.headers["content-type"] == "text/html; charset=utf-8"
    assert r_ret.text == "<div class='err'>404</div>"

    # Raised Failure for JSON request -> recover re-raises to JSON default
    r_raise = client("GET", "/items/-1", headers={"accept": "application/json"})
    assert r_raise.status_code == 404
    assert r_raise.headers["content-type"].startswith("application/json")
    assert r_raise.json() == {"detail": "raised"}

    # Validation error (422) after selection -> recover sees text/html
    r_val = client("GET", "/items/not-an-int", headers={"accept": "text/html"})
    assert r_val.status_code == 422
    assert r_val.headers["content-type"] == "text/html; charset=utf-8"
    assert r_val.text == "<div class='err'>422</div>"

    assert seen == [
        (404, SelectedRepresentation(media_type="text/html", name="html")),
        (404, SelectedRepresentation(media_type="application/json", name="json")),
        (422, SelectedRepresentation(media_type="text/html", name="html")),
    ]


# @lat: [[tests#Representations#Pinned static signature traps]]
def test_signature_pins_in_ty(tmp_path: Path):
    """Pin the two silent-regression traps in ty:

    1. Preserving the exact return type with a bounded type variable causes ty
       to silently accept a mismatched view on a union-returning handler.
    2. Collapsing Rendered.__init__'s two overloads causes ty to silently
       accept Rendered("x") where Rendered[PageMeta] is expected.
    """
    snippet = tmp_path / "pin_traps.py"
    snippet.write_text(
        "from __future__ import annotations\n"
        "import msgspec\n"
        "from chano import Rendered, represent_html, represent_markdown\n"
        "from chano.status import OK, NotFound\n"
        "class A(msgspec.Struct):\n"
        "    x: int\n"
        "class B(msgspec.Struct):\n"
        "    y: str\n"
        "class PageMeta(msgspec.Struct):\n"
        "    title: str\n"
        "def view_a(data: A) -> str:\n"
        "    return str(data.x)\n"
        "def view_b(data: B) -> str:\n"
        "    return data.y\n"
        "@represent_html(view_b)\n"  # line 15: mismatched stacked view on union
        "@represent_markdown(view_a)\n"
        "async def handler() -> OK[A] | NotFound:\n"
        "    return OK(A(x=1))\n"
        "def missing_meta(data: A) -> Rendered[PageMeta]:\n"
        "    return Rendered('<p>x</p>')\n"  # line 20: Rendered without meta
    )

    repo_root = Path(__file__).parent.parent
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--output-format",
            "concise",
            str(snippet),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "pin_traps.py:15:" in output, output
    assert "pin_traps.py:20:" in output, output
