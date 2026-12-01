from __future__ import annotations

from pathlib import Path
from typing import Any

import msgspec
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from markupsafe import Markup

from chano import (
    Boundary,
    CallNext,
    Chano,
    Depends,
    Layout,
    NotAcceptable,
    PlainTextResponse,
    RedirectResponse,
    Rendered,
    Representation,
    Request,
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


represent_csv = representation("text/csv")


def item_html(item: Item) -> str:
    return f"<h1>{item.name}</h1>"


def item_md(item: Item) -> str:
    return f"# {item.name}"


def test_declarations_replace_implicit_json_and_set_the_default_representation():
    def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app = Chano()
    app.add_route("/default", get_item, ["GET"])

    @represent_html(item_html)
    def html_only() -> OK[Item]:
        return get_item()

    app.add_route("/page", html_only, ["GET"])

    @represent_markdown(item_md)
    @represent_html(item_html)
    def page() -> OK[Item]:
        return get_item()

    app.add_route("/docs", page, ["GET"])
    client = make_client(app)

    assert client("GET", "/default", headers={"accept": BROWSER_ACCEPT}).json() == {
        "id": 1,
        "name": "widget",
    }
    assert client("GET", "/default", headers={"accept": "text/html"}).status_code == 406
    assert (
        client(
            "GET", "/default", headers={"accept": "application/json;q=0,*/*"}
        ).status_code
        == 406
    )
    assert (
        client("GET", "/page", headers={"accept": "application/json"}).status_code
        == 406
    )
    for accept in ("", "   ", "*/*"):
        assert client("GET", "/docs", headers={"accept": accept}).text == "# widget"
    assert (
        client("GET", "/docs", headers={"accept": BROWSER_ACCEPT}).text
        == "<h1>widget</h1>"
    )


@given(
    html=st.integers(0, 100),
    other_text=st.integers(0, 100),
    any_type=st.integers(0, 100),
    reverse=st.booleans(),
)
@example(html=0, other_text=0, any_type=0, reverse=False)
@example(html=50, other_text=50, any_type=50, reverse=True)
@example(html=0, other_text=75, any_type=75, reverse=False)
def test_specific_ranges_set_quality_and_declaration_order_breaks_ties(
    html, other_text, any_type, reverse
):
    @represent_html(item_html)
    @represent_json
    @represent_markdown(item_md)
    def get_item() -> OK[Item]:
        return OK(Item(id=1, name="bolt"))

    app = Chano()
    app.add_route("/item", get_item, ["GET"])
    ranges = [
        f"text/html;q={html / 100:.2f}",
        f"text/*;q={other_text / 100:.2f}",
        f"*/*;q={any_type / 100:.2f}",
    ]
    accept = ", ".join(reversed(ranges) if reverse else ranges)
    res = make_client(app)("GET", "/item", headers={"accept": accept})
    qualities = [html, any_type, other_text]
    if not max(qualities):
        assert res.status_code == 406
        return
    choices = [
        ("text/html", "<h1>bolt</h1>"),
        ("application/json", {"id": 1, "name": "bolt"}),
        ("text/markdown", "# bolt"),
    ]
    media, body = choices[qualities.index(max(qualities))]
    assert res.headers["content-type"].split(";")[0] == media
    assert (res.json() if media == "application/json" else res.text) == body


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


def test_custom_media_type_renders_with_factory_and_object_declarations():
    def csv(item: Item, request: Request) -> str:
        rep = request.representation
        assert rep is not None
        return f"{rep.name}:{item.id},{item.name}"

    @represent_csv(csv)
    def download() -> OK[Item]:
        return OK(Item(id=7, name="bolt"))

    @represent(Representation("text/csv", csv))
    def export() -> OK[Item]:
        return OK(Item(id=8, name="nut"))

    app = Chano()
    app.add_route("/download", download, ["GET"])
    app.add_route("/export", export, ["GET"])
    client = make_client(app)
    for path, expected in [("/download", "csv:7,bolt"), ("/export", "csv:8,nut")]:
        res = client("GET", path, headers={"accept": "text/csv"})
        assert res.headers["content-type"] == "text/csv; charset=utf-8"
        assert res.text == expected


def test_negotiation_rejects_invalid_body_before_guard_handler_or_recovery():
    events: list[str] = []

    def guard(request: Request) -> None:
        events.append("guard")

    def recover(request: Request, exc: NotAcceptable) -> Response:
        return PlainTextResponse("recovered", 400)

    @represent_html(item_html)
    async def create_item(item: Item) -> OK[Item]:
        events.append("handler")
        return OK(item)

    app = Chano()
    app.add_route(
        "/items",
        create_item,
        ["POST"],
        boundaries=[Boundary(guards=(guard,), recover=(recover,))],
    )
    res = make_client(app)(
        "POST",
        "/items",
        content=b"not-json",
        headers={"content-type": "application/json", "accept": "application/json"},
    )
    assert res.status_code == 406 and res.json()["detail"]
    assert events == []


def test_outcome_status_headers_cookies_and_rendered_headers_survive_view():
    app = Chano()

    def view(item: Item) -> Rendered:
        return Rendered(
            Markup(f"<article>{item.name}</article>"),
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

    app.add_route(
        "/items",
        create_item,
        ["POST"],
        boundaries=(Boundary(layouts=(Layout(lambda body: f"<main>{body}</main>"),)),),
    )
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
    assert res.text == "<main><article><b>raw</b></article></main>"

    # Plain str returned by a view is not HTML-escaped by core
    res_raw = client("GET", "/raw", headers={"accept": "text/html"})
    assert res_raw.status_code == 200
    assert res_raw.text == "<p><em>unescaped</em></p>"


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
        return StreamingResponse(iter([b"chunk"]), media_type="text/html")

    async def sse_route() -> SSEResponse:
        return SSEResponse([ServerSentEvent(data="hello")])

    async def redirect_route() -> RedirectResponse:
        return RedirectResponse("/other")

    shell = (Boundary(layouts=(Layout(lambda text: f"<main>{text}</main>"),)),)
    app.add_route("/item", handler, ["GET"], boundaries=shell)
    app.add_route("/raw", raw_branch, ["GET"], boundaries=shell)
    app.add_route("/stream", stream_route, ["GET"], boundaries=shell)
    app.add_route("/sse", sse_route, ["GET"])
    app.add_route("/redir", redirect_route, ["GET"])

    client = make_client(app)

    for kind, status in [
        ("no_content", 204),
        ("see_other", 303),
        ("not_modified", 304),
        ("accepted_empty", 202),
    ]:
        res = client("GET", f"/item?kind={kind}", headers={"accept": "text/html"})
        assert (res.status_code, res.content) == (status, b"")
        assert "content-type" not in res.headers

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
    assert r_ab.text == "<main><p>queued</p></main>"
    assert view_calls == 1

    # Undecorated raw Response endpoints opt out of Accept rejection
    assert (
        client("GET", "/stream", headers={"accept": "application/xml"}).content
        == b"chunk"
    )
    assert (
        client("GET", "/sse", headers={"accept": "text/event-stream"}).status_code
        == 200
    )
    assert (
        client("GET", "/redir", headers={"accept": "application/xml"}).status_code
        == 307
    )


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
            return PlainTextResponse("short-circuited", 202)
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

    for method, path, headers, status in [
        ("GET", "/multi?missing=true", {}, 404),
        ("GET", "/multi", {"accept": "application/xml"}, 406),
        ("POST", "/multi", {}, 405),
        ("GET", "/multi", {"x-short": "1"}, 202),
    ]:
        res = client(method, path, headers=headers)
        assert (res.status_code, res.headers["vary"]) == (status, "Accept")
