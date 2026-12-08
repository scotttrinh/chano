from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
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
    represent_html,
    represent_json,
    represent_markdown,
    representation,
)
from chano.build import build
from chano.routing import create_resolved_app, discover_routes, route_to_resolved
from chano.status import (
    OK,
    Accepted,
    Created,
    NoContent,
    NotFound,
    NotModified,
    SeeOther,
)
from tests.helpers import HOST_PYTHON, REPO_ROOT, invoke, make_client, project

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
        "from chano.status import NotFound, OK\n"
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

        @Representation("text/html", item_html)
        @Representation("TEXT/HTML", item_html)
        async def dup_obj() -> OK[Item]:
            return OK(Item(id=1, name="x"))


def test_custom_media_type_renders_with_factory_and_object_declarations():
    def csv(item: Item, request: Request) -> str:
        rep = request.representation
        assert rep is not None
        return f"{rep.name}:{item.id},{item.name}"

    csv_rep = represent_csv(csv)
    assert csv_rep.selected == SelectedRepresentation(media_type="text/csv", name="csv")

    @csv_rep
    def download() -> OK[Item]:
        return OK(Item(id=7, name="bolt"))

    @Representation("text/csv", csv)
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


def test_recovery_handles_negotiation_rejection_before_decoding_or_guards():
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
    assert (res.status_code, res.text) == (400, "recovered")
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


@pytest.fixture
def view_tracking_client():
    app = Chano()
    view_calls: list[Item] = []

    def html_view(item: Item) -> str:
        view_calls.append(item)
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

    shell = (Boundary(layouts=(Layout(lambda text: f"<main>{text}</main>"),)),)
    app.add_route("/item", handler, ["GET"], boundaries=shell)
    app.add_route("/raw", raw_branch, ["GET"], boundaries=shell)
    return make_client(app), view_calls


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("no_content", 204),
        ("see_other", 303),
        ("not_modified", 304),
        ("accepted_empty", 202),
    ],
)
def test_bodyless_outcomes_skip_views(view_tracking_client, kind, status):
    client, view_calls = view_tracking_client
    res = client("GET", f"/item?kind={kind}", headers={"accept": "text/html"})
    assert (res.status_code, res.content) == (status, b"")
    assert "content-type" not in res.headers
    assert not view_calls


def test_raw_response_from_decorated_handler_skips_view_and_accept_check(
    view_tracking_client,
):
    client, view_calls = view_tracking_client
    r_raw = client("GET", "/raw?raw=true", headers={"accept": "text/html"})
    assert r_raw.status_code == 200
    assert r_raw.headers["content-type"] == "text/plain; charset=utf-8"
    assert r_raw.headers["x-raw"] == "1"
    assert r_raw.text == "raw-file"

    assert not view_calls


def test_accepted_with_payload_renders_view_in_layout(view_tracking_client):
    client, view_calls = view_tracking_client
    r_ab = client("GET", "/item?kind=accepted_body", headers={"accept": "text/html"})
    assert r_ab.status_code == 202
    assert r_ab.text == "<main><p>queued</p></main>"
    assert len(view_calls) == 1


def test_undecorated_raw_responses_bypass_accept_rejection():
    async def stream_route() -> StreamingResponse:
        return StreamingResponse(iter([b"chunk"]), media_type="text/html")

    async def sse_route() -> SSEResponse:
        return SSEResponse([ServerSentEvent(data="hello")])

    async def redirect_route() -> RedirectResponse:
        return RedirectResponse("/other")

    app = Chano()
    shell = (Boundary(layouts=(Layout(lambda text: f"<main>{text}</main>"),)),)
    app.add_route("/stream", stream_route, ["GET"], boundaries=shell)
    app.add_route("/sse", sse_route, ["GET"])
    app.add_route("/redir", redirect_route, ["GET"])

    client = make_client(app)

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


def test_vary_accept_on_negotiated_responses_and_rejections():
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

    assert client("GET", "/json-only").headers["vary"] == "Accept"
    assert client("POST", "/json-only").headers["vary"] == "Accept"
    assert "vary" not in client("OPTIONS", "/json-only").headers
    for accept, status in [("text/html", 200), ("application/json", 406)]:
        res = client("GET", "/html-only", headers={"accept": accept})
        assert (res.status_code, res.headers["vary"]) == (status, "Accept")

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
    ]:
        res = client(method, path, headers=headers)
        assert (res.status_code, res.headers["vary"]) == (status, "Accept")

    short_circuit_response = client("GET", "/multi", headers={"x-short": "1"})
    assert short_circuit_response.status_code == 202
    assert "vary" not in short_circuit_response.headers


@pytest.fixture(scope="module")
def vary_apps(tmp_path_factory: pytest.TempPathFactory) -> tuple[Chano, Chano]:
    files = {
        "app/boundary.py": """
            from chano import Boundary, CallNext, Request, Response

            async def observe_vary(request: Request, call_next: CallNext) -> Response:
                response = await call_next(request)
                vary = response.headers.get("vary", "absent")
                response.headers["x-wrapper-vary"] = vary
                return response

            boundary = Boundary(wrap=(observe_vary,))
        """,
    }
    for count in (0, 1, 2):
        for cached in (False, True):
            name = f"vary{count}{int(cached)}"
            decorators = (
                "",
                "@represent_html(view)\n",
                "@represent_json\n@represent_html(view)\n",
            )[count]
            response = "OK" if count else "JSONResponse"
            annotation = "OK[int]" if count else "JSONResponse"
            config = "route = RouteConfig(cache=Prerender())\n" if cached else ""
            files[f"app/{name}/route.py"] = (
                "from chano import JSONResponse, Prerender, RouteConfig, "
                "represent_html, represent_json\n"
                "from chano.status import NotFound, OK\n"
                f"{config}"
                "def view(value: int) -> str:\n"
                "    return f'<p>{value}</p>'\n"
                f"{decorators}"
                "def GET(value: int, missing: bool = False) "
                f"-> {annotation} | NotFound:\n"
                "    if missing:\n"
                "        return NotFound('missing')\n"
                f"    return {response}(value)\n"
                "PUT = GET\n"
            )
    app_dir = project(tmp_path_factory.mktemp("pipeline-vary"), files) / "app"
    entries = [route_to_resolved(route) for route in discover_routes(app_dir)]
    return create_app(app_dir), create_resolved_app(app_dir, entries)


@given(
    count=st.integers(min_value=0, max_value=2),
    cached=st.booleans(),
    method=st.sampled_from(("GET", "HEAD", "POST", "OPTIONS", "PUT")),
    outcome=st.sampled_from(
        ("success", "cross-origin", "bad-accept", "validation", "failure")
    ),
)
@example(count=1, cached=False, method="GET", outcome="success")
@example(count=1, cached=True, method="HEAD", outcome="bad-accept")
@example(count=1, cached=False, method="PUT", outcome="cross-origin")
@example(count=1, cached=True, method="POST", outcome="bad-accept")
def test_vary_accept_is_visible_to_wrappers_and_clients(
    vary_apps: tuple[Chano, Chano], count: int, cached: bool, method: str, outcome: str
):
    headers = {
        "accept": "application/xml"
        if outcome in ("bad-accept", "cross-origin")
        else "text/html",
    }
    if outcome == "cross-origin":
        headers["sec-fetch-site"] = "cross-site"
    path = (
        f"/vary{count}{int(cached)}?value={'bad' if outcome == 'validation' else '1'}"
    )
    if outcome == "failure":
        path += "&missing=true"

    for production, app in enumerate(vary_apps):
        skips_accept = bool(
            production and cached and method in ("GET", "HEAD") and count == 1
        )
        consults_accept = count > 0 and method != "OPTIONS" and not skips_accept
        if method == "OPTIONS":
            status = 204
        elif method == "POST":
            status = 405
        elif method == "PUT" and outcome == "cross-origin":
            status = 403
        elif consults_accept and outcome in ("bad-accept", "cross-origin"):
            status = 406
        else:
            status = {"validation": 422, "failure": 404}.get(outcome, 200)
        response = make_client(app)(method, path, headers=headers)
        assert response.status_code == status
        assert response.headers.get("vary") == ("Accept" if consults_accept else None)
        assert response.headers["x-wrapper-vary"] == (
            "Accept" if consults_accept else "absent"
        )


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["text/html", "application/json;q=0.1"], "text/html"),
        (["text/html;level=9"], None),
        (["text/html;level=9, application/json;q=0.1"], "application/json"),
        (["text/html;charset=iso-8859-1"], None),
        (['text/html; CHARSET="UTF-8"'], "text/html"),
        (["application/json; charset=utf-8"], "application/json"),
        (["application/json; charset=utf-8; profile=custom"], None),
        (["application/json;charset=utf-8;q=0, */*"], "text/html"),
        (
            ["text/html;charset=utf-8;q=0", "text/html;q=1, application/json;q=0.1"],
            "application/json",
        ),
        (['text/html;profile="a,b;c", application/json;q=0.1'], "application/json"),
        (['text/html;q=0.9;ext="x,y", application/json;q=0.1'], "text/html"),
        (["text/html;q=1e-1, application/json;q=0.01"], "application/json"),
    ],
)
def test_accept_field_lines_and_media_parameters(lines, expected):
    @represent_json
    @represent_html(item_html)
    def get_item() -> OK[Item]:
        return OK(Item(1, "bolt"))

    app = Chano()
    app.add_route("/item", get_item, ["GET"])
    response = make_client(app)(
        "GET", "/item", headers=[("accept", value) for value in lines]
    )
    assert response.headers["vary"] == "Accept"
    if expected is None:
        assert response.status_code == 406
    else:
        assert response.status_code == 200
        assert response.headers["content-type"].split(";")[0] == expected


@pytest.mark.parametrize(
    "accept", ["application/json; charset=utf-8", "application/json;charset=UTF-8"]
)
def test_default_json_representation_accepts_charset(accept):
    def item() -> dict:
        return {"id": 7}

    app = Chano()
    app.add_route("/item", item, ["GET"])
    response = make_client(app)("GET", "/item", headers={"Accept": accept})
    assert (response.status_code, response.json()) == (200, {"id": 7})


def test_unacceptable_post_requires_explicit_raw_type_before_running_user_code():
    writes = []

    def store():
        writes.append("stored")
        return PlainTextResponse("stored")

    def any_result() -> Any:
        return store()

    def object_result() -> object:
        return store()

    def guard():
        writes.append("guard")

    app = Chano()
    client = make_client(app)
    for handler in (store, any_result, object_result):
        path = f"/{handler.__name__}"
        app.add_route(path, handler, ["POST"], boundaries=[Boundary(guards=(guard,))])
        response = client("POST", path, headers={"accept": "text/plain"})
        assert (response.status_code, response.headers["vary"]) == (406, "Accept")
    assert writes == []


def test_mixed_return_negotiates_the_value_and_passes_raw_responses_through():
    def mixed(stream: bool = False) -> StreamingResponse | str:
        return (
            StreamingResponse(iter([b"raw"]), media_type="text/plain")
            if stream
            else "value"
        )

    app = Chano()
    app.add_route("/mixed", mixed, ["GET"])
    client = make_client(app)
    for accept in ("text/plain", "application/json"):
        response = client("GET", "/mixed?stream=true", headers={"accept": accept})
        assert (response.status_code, response.content) == (200, b"raw")
        assert response.headers["content-type"].startswith("text/plain")
    assert (
        client("GET", "/mixed", headers={"accept": "application/json"}).json()
        == "value"
    )
    rejected = client("GET", "/mixed", headers={"accept": "text/plain"})
    assert (rejected.status_code, rejected.headers["vary"]) == (406, "Accept")


_SHAPED_MEDIA_TYPE = "application/vnd.example+json"


@pytest.fixture
def shaped_project(tmp_path, isolated_project_imports):
    return project(
        tmp_path,
        {
            "pyproject.toml": f"""
                [project]
                name = "shaped-fixture"
                version = "0"
                requires-python = ">=3.13"
                dependencies = ["chano"]

                [tool.uv.sources]
                chano = {{path = {json.dumps(str(REPO_ROOT / "packages/chano"))}}}
            """,
            "app/boundary.py": """
                from chano import Boundary, Layout

                def shell(content: str) -> str:
                    raise AssertionError("a layout must not run for JSON data")

                boundary = Boundary(layouts=(
                    Layout(shell, media_type="application/vnd.example+json"),
                ))
            """,
            "app/items/route.py": """
                from __future__ import annotations

                from typing import Annotated
                from msgspec import Struct
                from chano import Depends, GenericRepresentation, Query, Request
                from chano.status import Created, NoContent, NotFound

                class Item(Struct):
                    id: int

                class ItemCreated(Created[Item]):
                    media_type = "application/vnd.original+json"

                class Document[T](Struct):
                    data: T
                    label: str

                def ticket(request: Request) -> int:
                    request.scope["ticket"] = request.scope.get("ticket", 0) + 1
                    return request.scope["ticket"]

                async def to_document[X](
                    data: X,
                    request: Request,
                    number: int = Depends(ticket),
                    label: Annotated[str, Query(alias="client-label")] = "default",
                ) -> Document[X] | NotFound:
                    if not label:
                        return NotFound("empty label")
                    return Document(data, f"{request.path}:{label}:{number}")

                represent_document = GenericRepresentation(
                    "application/vnd.example+json", shape=to_document,
                )

                @represent_document
                def GET(empty: bool = False, number: int = Depends(ticket)) -> (
                    ItemCreated | NoContent
                ):
                    if empty:
                        return NoContent()
                    result = ItemCreated(Item(number), headers={
                        "location": "/items/1", "content-type": "text/plain",
                    })
                    result.set_cookie("first", "1")
                    result.set_cookie("second", "2")
                    return result
            """,
            "app/plain/route.py": """
                from chano.status import NotFound
                from app.items.route import Item, represent_document

                @represent_document
                def GET(missing: bool = False) -> Item | NotFound:
                    return NotFound("gone") if missing else Item(3)
            """,
            "app/list/route.py": """
                from __future__ import annotations

                from typing import TypeVar
                from chano import GenericRepresentation
                from chano.status import OK
                from app.items.route import Document, Item

                X = TypeVar("X")

                def to_document(data: list[X]) -> Document[list[X]]:
                    return Document(data, "list")

                @GenericRepresentation(
                    "application/vnd.example+json", shape=to_document,
                )
                def GET() -> OK[list[Item]]:
                    return OK([Item(5)])
            """,
            "app/string/item_id_/route.py": """
                from chano import Representation
                from chano.status import OK

                def to_string(data: int, item_id: int) -> str:
                    return f"Item {item_id}: {data}"

                @Representation("application/vnd.example+json", shape=to_string)
                def GET() -> OK[int]:
                    return OK(3)
            """,
        },
    )


@pytest.mark.parametrize("mode", ["dev", pytest.param("built", marks=pytest.mark.slow)])
def test_structured_representations(shaped_project, mode):
    headers = {"accept": _SHAPED_MEDIA_TYPE}
    if mode == "dev":
        client = make_client(create_app(shaped_project / "app"))
        schema = client("GET", "/openapi.json").json()

        def request(path, *, function=None):
            return client("GET", path, headers=headers)
    else:
        subprocess.run(["uv", "lock"], cwd=shaped_project, check=True)
        output = build(shaped_project, python=HOST_PYTHON, platform=None)
        schema = json.loads((output / "static/openapi.json").read_bytes())

        def request(path, *, function=None):
            route = function or path.partition("?")[0].lstrip("/")
            result = invoke(output, route, path, headers=headers)
            return httpx.Response(
                result["statusCode"],
                headers=[
                    (k, v) for k, values in result["headers"].items() for v in values
                ],
                content=result["body"],
            )

    created = request("/items?client-label=web")
    assert created.status_code == 201
    assert created.json() == {"data": {"id": 1}, "label": "/items:web:1"}
    assert created.headers["content-type"] == _SHAPED_MEDIA_TYPE
    assert created.headers["location"] == "/items/1"
    assert int(created.headers["content-length"]) == len(created.content)
    assert created.headers.get_list("set-cookie") == [
        "first=1; HttpOnly; Path=/; SameSite=Lax; Secure",
        "second=2; HttpOnly; Path=/; SameSite=Lax; Secure",
    ]

    empty = request("/items?empty=true&client-label=")
    assert (empty.status_code, empty.content) == (204, b"")
    failed_shape = request("/items?client-label=")
    assert (failed_shape.status_code, failed_shape.json()) == (
        404,
        {"detail": "empty label"},
    )
    assert request("/plain").json() == {"data": {"id": 3}, "label": "/plain:default:1"}
    failed_handler = request("/plain?missing=true")
    assert (failed_handler.status_code, failed_handler.json()) == (
        404,
        {"detail": "gone"},
    )
    assert request("/list").json() == {"data": [{"id": 5}], "label": "list"}
    string = request("/string/42?item_id=99", function="string/[item_id]")
    assert string.status_code == 200
    assert (string.headers["content-type"], string.content) == (
        _SHAPED_MEDIA_TYPE,
        b'"Item 42: 3"',
    )
    invalid = request("/string/not-an-int?item_id=99", function="string/[item_id]")
    assert invalid.status_code == 422

    def responses(path):
        return schema["paths"][path]["get"]["responses"]

    def shaped_schema(path, status):
        content = responses(path)[status]["content"]
        assert list(content) == [_SHAPED_MEDIA_TYPE]
        return content[_SHAPED_MEDIA_TYPE]["schema"]

    def component(ref):
        return schema["components"]["schemas"][ref["$ref"].rsplit("/", 1)[-1]]

    item_document = shaped_schema("/items", "201")
    assert shaped_schema("/plain", "200") == item_document
    item = component(item_document)["properties"]["data"]
    assert component(item)["properties"]["id"] == {"type": "integer"}
    assert component(shaped_schema("/list", "200"))["properties"]["data"] == {
        "type": "array",
        "items": item,
    }
    path = "/string/{item_id}"
    assert shaped_schema(path, "200") == {"type": "string"}
    assert schema["paths"][path]["get"]["parameters"] == [
        {
            "name": "item_id",
            "in": "path",
            "required": True,
            "schema": {"type": "integer"},
        }
    ]
    assert "422" in responses(path)
    assert "content" not in responses("/items")["204"]
    assert list(responses("/plain")["404"]["content"]) == ["application/json"]


@pytest.mark.parametrize(
    "annotation",
    [
        "Rendered",
        "SupportsHtml",
        "Markup",
        "Response",
        "str | Rendered",
        "Awaitable[Response]",
    ],
)
def test_shape_rejects_markup_annotation_at_load(
    tmp_path, isolated_project_imports, annotation
):
    project(
        tmp_path,
        {
            "app/route.py": f"""
            from collections.abc import Awaitable
            from chano import Rendered, Representation, Response, SupportsHtml
            from chano.status import NoContent

            class Markup(str):
                def __html__(self) -> str:
                    return self

            def shape(data: int) -> {annotation}:
                raise AssertionError("validated without running the shape")

            @Representation("application/json", shape=shape)
            def GET() -> NoContent:
                return NoContent()
        """
        },
    )
    with pytest.raises(
        TypeError,
        match=r"representation 'application/json' shape .*must return JSON data",
    ):
        create_app(tmp_path / "app")


def test_shape_accepts_any_annotation():
    def shape(data: Item) -> Any:
        return {"id": data.id}

    @Representation("application/json", shape=shape)
    def handler() -> OK[Item]:
        return OK(Item(7, "widget"))

    app = Chano()
    app.add_route("/", handler, ["GET"])
    assert make_client(app)("GET", "/").json() == {"id": 7}


def test_shape_rejects_mismatched_payload_at_registration():
    def shape(data: str) -> list[str]:
        return [data]

    @Representation("application/json", shape=shape)  # ty: ignore[no-matching-overload]
    def handler() -> OK[int]:
        return OK(7)

    with pytest.raises(
        TypeError, match=r"shape .*expects str, but handler returns int"
    ):
        Chano().add_route("/", handler, ["GET"])


def test_representation_requires_exactly_one_renderer():
    def shape(data: Item) -> dict[str, int]:
        return {"id": data.id}

    with pytest.raises(TypeError, match="exactly one of view and shape"):
        Representation("application/json")  # ty: ignore[no-matching-overload]
    with pytest.raises(TypeError, match="exactly one of view and shape"):
        Representation("application/json", item_html, shape=shape)  # ty: ignore[no-matching-overload]
