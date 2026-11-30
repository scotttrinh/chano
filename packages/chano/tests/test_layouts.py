from __future__ import annotations

from pathlib import Path

import msgspec
import pytest

from chano import (
    Boundary,
    Chano,
    Depends,
    HTMLResponse,
    JSONResponse,
    Layout,
    LayoutMatch,
    PlainTextResponse,
    Rendered,
    Request,
    Response,
    SSEResponse,
    StreamingResponse,
    create_app,
    create_route_app,
    represent_html,
    represent_json,
    represent_markdown,
)
from chano.representations import render_view_result
from chano.status import (
    OK,
    Accepted,
    Created,
    NoContent,
    NotFound,
    NotModified,
    SeeOther,
)
from tests.helpers import FACTORIES, make_client, write_project


class Item(msgspec.Struct):
    id: int
    name: str


class PageMeta(msgspec.Struct):
    title: str
    section: str = "main"


class OtherMeta(msgspec.Struct):
    crumb: str


class SafeHtml:
    def __init__(self, markup: str) -> None:
        self._markup = markup

    def __html__(self) -> str:
        return self._markup


def _header_matcher(slot_name: str):
    """Test-only matcher reading a made-up ``X-Test-Layout`` header.

    Header values:
    - missing or ``"full"`` -> ``LayoutMatch.FULL``
    - ``f"slot:{slot_name}"`` -> ``LayoutMatch.SLOT``
    - anything else -> ``LayoutMatch.PARTIAL``
    """

    def match(request: Request) -> LayoutMatch:
        mode = request.headers.get("x-test-layout")
        if not mode or mode == "full":
            return LayoutMatch.FULL
        if mode == f"slot:{slot_name}":
            return LayoutMatch.SLOT
        return LayoutMatch.PARTIAL

    return match


def item_html(item: Item) -> str:
    return f"<p>{item.name}</p>"


def item_md(item: Item) -> str:
    return f"# {item.name}"


# @lat: [[tests#Layouts#Match matrix across three nested layouts]]
def test_layout_match_matrix_three_levels():
    root = Layout(
        lambda body: f"<root>{body}</root>",
        match=_header_matcher("root"),
        vary=("X-Test-Layout",),
    )
    mid = Layout(
        lambda body: f"<mid>{body}</mid>",
        match=_header_matcher("mid"),
        vary=("X-Test-Layout",),
    )
    leaf = Layout(
        lambda body: f"<leaf>{body}</leaf>",
        match=_header_matcher("leaf"),
        vary=("X-Test-Layout",),
    )

    @represent_html(item_html)
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="widget"))

    app = Chano()
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(
            Boundary(layouts=(root,)),
            Boundary(layouts=(mid,)),
            Boundary(layouts=(leaf,)),
        ),
    )
    client = make_client(app)

    # All FULL -> apply every layout, innermost first
    res_full = client("GET", "/item", headers={"accept": "text/html"})
    assert res_full.status_code == 200
    assert res_full.text == "<root><mid><leaf><p>widget</p></leaf></mid></root>"

    # SLOT on root -> apply mid and leaf (innermost first), skip root
    res_slot_root = client(
        "GET",
        "/item",
        headers={"accept": "text/html", "x-test-layout": "slot:root"},
    )
    assert res_slot_root.text == "<mid><leaf><p>widget</p></leaf></mid>"

    # SLOT on middle of three -> only leaf applies
    res_slot_mid = client(
        "GET",
        "/item",
        headers={"accept": "text/html", "x-test-layout": "slot:mid"},
    )
    assert res_slot_mid.text == "<leaf><p>widget</p></leaf>"

    # SLOT on innermost -> none apply
    res_slot_leaf = client(
        "GET",
        "/item",
        headers={"accept": "text/html", "x-test-layout": "slot:leaf"},
    )
    assert res_slot_leaf.text == "<p>widget</p>"

    # All PARTIAL -> none apply
    res_partial = client(
        "GET",
        "/item",
        headers={"accept": "text/html", "x-test-layout": "partial"},
    )
    assert res_partial.text == "<p>widget</p>"


# @lat: [[tests#Layouts#Mixed FULL/PARTIAL and multiple SLOTs]]
def test_layout_match_mixed_full_partial_and_multiple_slots():
    # Outer has default FULL; inner returns PARTIAL -> none apply.
    outer = Layout(lambda body: f"<outer>{body}</outer>")
    inner_partial = Layout(
        lambda body: f"<inner>{body}</inner>",
        match=_header_matcher("inner"),
        vary=("X-Test-Layout",),
    )

    @represent_html(item_html)
    async def mixed() -> OK[Item]:
        return OK(Item(id=1, name="x"))

    app = Chano()
    app.add_route(
        "/mixed",
        mixed,
        ["GET"],
        boundaries=(Boundary(layouts=(outer, inner_partial)),),
    )

    # Two layouts both returning SLOT -> innermost SLOT wins.
    calls: list[str] = []
    slot_outer = Layout(
        lambda body: f"<s1>{body}</s1>",
        match=lambda _req: LayoutMatch.SLOT,
        on_slot=lambda: calls.append("outer") or "<update>outer</update>",
    )
    slot_mid = Layout(
        lambda body: f"<s2>{body}</s2>",
        match=lambda _req: LayoutMatch.SLOT,
        on_slot=lambda: calls.append("mid") or "<update>mid</update>",
    )
    slot_leaf = Layout(
        lambda body: f"<s3>{body}</s3>",
        match=lambda _req: LayoutMatch.PARTIAL,
    )
    app.add_route(
        "/multi-slot",
        mixed,
        ["GET"],
        boundaries=(Boundary(layouts=(slot_outer, slot_mid, slot_leaf)),),
    )

    client = make_client(app)

    res_partial = client(
        "GET",
        "/mixed",
        headers={"accept": "text/html", "x-test-layout": "other"},
    )
    assert res_partial.text == "<p>x</p>"

    res_full = client("GET", "/mixed", headers={"accept": "text/html"})
    assert res_full.text == "<outer><inner><p>x</p></inner></outer>"

    res_multi = client("GET", "/multi-slot", headers={"accept": "text/html"})
    assert res_multi.text == "<s3><p>x</p></s3><update>mid</update>"
    assert calls == ["mid"]


# @lat: [[tests#Layouts#Media type filtering]]
def test_layout_media_type_filtering():
    html_layout = Layout(lambda body: f"<html>{body}</html>", media_type="text/html")
    md_layout = Layout(lambda body: f"---\n{body}\n---", media_type="text/markdown")

    @represent_html(item_html)
    @represent_markdown(item_md)
    @represent_json
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="doc"))

    app = Chano()
    app.add_route(
        "/doc",
        get_item,
        ["GET"],
        boundaries=(Boundary(layouts=(html_layout, md_layout)),),
    )
    client = make_client(app)

    res_html = client("GET", "/doc", headers={"accept": "text/html"})
    assert res_html.text == "<html><p>doc</p></html>"
    assert res_html.headers["content-type"] == "text/html; charset=utf-8"

    res_md = client("GET", "/doc", headers={"accept": "text/markdown"})
    assert res_md.text == "---\n# doc\n---"
    assert res_md.headers["content-type"] == "text/markdown; charset=utf-8"

    res_json = client("GET", "/doc", headers={"accept": "application/json"})
    assert res_json.json() == {"id": 1, "name": "doc"}


# @lat: [[tests#Layouts#Sync/async, SupportsHtml, Request, and shared Depends]]
def test_layout_sync_async_supports_html_request_and_shared_depends():
    calls = 0

    def get_viewer(request: Request) -> str:
        nonlocal calls
        calls += 1
        return request.headers.get("x-viewer", "anon")

    def view(item: Item, viewer: str = Depends(get_viewer)) -> SafeHtml:
        return SafeHtml(f"<span>{item.name}:{viewer}</span>")

    async def async_inner(
        content: str,
        request: Request,
        viewer: str = Depends(get_viewer),
    ) -> SafeHtml:
        return SafeHtml(f"<inner path='{request.path}' u='{viewer}'>{content}</inner>")

    def sync_outer(content: str, viewer: str = Depends(get_viewer)) -> str:
        return f"<outer u='{viewer}'>{content}</outer>"

    @represent_html(view)
    async def get_item(viewer: str = Depends(get_viewer)) -> OK[Item]:
        return OK(Item(id=1, name=f"hi-{viewer}"))

    app = Chano()
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(Boundary(layouts=(Layout(sync_outer), Layout(async_inner))),),
    )
    client = make_client(app)

    res = client("GET", "/item", headers={"accept": "text/html", "x-viewer": "ada"})
    assert res.status_code == 200
    expected = (
        "<outer u='ada'>"
        "<inner path='/item' u='ada'><span>hi-ada:ada</span></inner>"
        "</outer>"
    )
    assert res.text == expected
    assert calls == 1


# @lat: [[tests#Layouts#Vary headers for custom match]]
def test_layout_vary_headers():
    default_layout = Layout(lambda body: f"<html>{body}</html>")
    custom_layout = Layout(
        lambda body: f"<main>{body}</main>",
        match=_header_matcher("main"),
        vary=("X-Test-Layout", "X-Test-Extra"),
    )

    def rendered_view(item: Item) -> Rendered:
        return Rendered(f"<p>{item.name}</p>", headers={"Vary": "X-View-Hint"})

    @represent_html(rendered_view)
    async def html_default() -> OK[Item]:
        return OK(Item(id=1, name="a"))

    @represent_html(rendered_view)
    @represent_json
    async def multi_custom() -> OK[Item]:
        return OK(Item(id=1, name="b"))

    app = Chano()
    app.add_route(
        "/default",
        html_default,
        ["GET"],
        boundaries=(Boundary(layouts=(default_layout,)),),
    )
    app.add_route(
        "/custom",
        multi_custom,
        ["GET"],
        boundaries=(Boundary(layouts=(default_layout, custom_layout)),),
    )
    client = make_client(app)

    # Default match adds nothing beyond what the view set
    res_def = client("GET", "/default", headers={"accept": "text/html"})
    assert res_def.headers["vary"] == "X-View-Hint"

    # Custom match merges Layout.vary for FULL, SLOT, and PARTIAL
    for extra_headers in (
        {},
        {"x-test-layout": "slot:main"},
        {"x-test-layout": "partial"},
    ):
        res = client(
            "GET",
            "/custom",
            headers={"accept": "text/html", **extra_headers},
        )
        vary_tokens = [t.strip() for t in res.headers["vary"].split(",")]
        assert "X-View-Hint" in vary_tokens
        assert "X-Test-Layout" in vary_tokens
        assert "X-Test-Extra" in vary_tokens
        assert "Accept" in vary_tokens

    # JSON representation on same route only varies on Accept, not HTML layout vary
    res_json = client("GET", "/custom", headers={"accept": "application/json"})
    assert res_json.headers["vary"] == "Accept"


# @lat: [[tests#Layouts#Preserves status, headers, cookies and skips non-views]]
def test_layout_preserves_status_headers_cookies_and_skips_non_view_responses():
    shell = Layout(
        lambda body: f"<html>{body}</html>",
        match=_header_matcher("shell"),
        vary=("X-Test-Layout",),
    )
    boundaries = (Boundary(layouts=(shell,)),)

    def created_view(item: Item) -> Rendered:
        return Rendered(f"<p>{item.name}</p>", headers={"X-From-View": "yes"})

    @represent_html(created_view)
    async def create_item() -> Created[Item]:
        out = Created(Item(id=2, name="created"), headers={"Location": "/items/2"})
        out.set_cookie("sid", "abc")
        return out

    @represent_html(item_html)
    @represent_json
    async def json_or_bodyless(mode: str = "json"):
        if mode == "204":
            return NoContent()
        if mode == "304":
            return NotModified()
        if mode == "303":
            return SeeOther("/next")
        if mode == "202":
            return Accepted()
        return OK(Item(id=1, name="ok"))

    async def raw_html() -> HTMLResponse:
        return HTMLResponse("<p>raw-html</p>")

    async def raw_text() -> PlainTextResponse:
        return PlainTextResponse("raw-text")

    async def raw_stream() -> StreamingResponse:
        return StreamingResponse(iter([b"<p>chunk</p>"]), media_type="text/html")

    async def raw_sse() -> SSEResponse:
        return SSEResponse(iter(["<p>event</p>"]))

    async def raw_json() -> JSONResponse:
        return JSONResponse({"ok": True})

    app = Chano()
    app.add_route("/create", create_item, ["POST"], boundaries=boundaries)
    app.add_route("/modes", json_or_bodyless, ["GET"], boundaries=boundaries)
    app.add_route("/raw-html", raw_html, ["GET"], boundaries=boundaries)
    app.add_route("/raw-text", raw_text, ["GET"], boundaries=boundaries)
    app.add_route("/raw-stream", raw_stream, ["GET"], boundaries=boundaries)
    app.add_route("/raw-sse", raw_sse, ["GET"], boundaries=boundaries)
    app.add_route("/raw-json", raw_json, ["GET"], boundaries=boundaries)
    client = make_client(app)

    res_create = client("POST", "/create", headers={"accept": "text/html"})
    assert res_create.status_code == 201
    assert res_create.text == "<html><p>created</p></html>"
    assert res_create.headers["location"] == "/items/2"
    assert res_create.headers["x-from-view"] == "yes"
    assert int(res_create.headers["content-length"]) == len(res_create.content)
    cookies = res_create.headers.get_list("set-cookie")
    assert any(c.startswith("sid=abc") for c in cookies)

    # JSON never wrapped
    res_json = client("GET", "/modes", headers={"accept": "application/json"})
    assert res_json.json() == {"id": 1, "name": "ok"}

    # Bodyless outcomes never wrapped
    for mode, expected_status in (
        ("204", 204),
        ("304", 304),
        ("303", 303),
        ("202", 202),
    ):
        res = client("GET", f"/modes?mode={mode}", headers={"accept": "text/html"})
        assert res.status_code == expected_status
        assert res.text == ""

    # Raw Response returns never wrapped
    assert client("GET", "/raw-html").text == "<p>raw-html</p>"
    assert client("GET", "/raw-text").text == "raw-text"
    assert client("GET", "/raw-stream").text == "<p>chunk</p>"
    assert "data: <p>event</p>" in client("GET", "/raw-sse").text
    assert client("GET", "/raw-json").json() == {"ok": True}


# @lat: [[tests#Layouts#on_slot runs for innermost SLOT with metadata and Depends]]
def test_layout_on_slot_runs_only_for_innermost_slot_with_meta_and_depends():
    dep_calls = 0

    def get_actor(request: Request) -> str:
        nonlocal dep_calls
        dep_calls += 1
        return request.headers.get("x-actor", "guest")

    def view(item: Item, actor: str = Depends(get_actor)) -> Rendered[PageMeta]:
        return Rendered(
            f"<article>{item.name}</article>",
            meta=PageMeta(title=f"Item {item.name}", section="items"),
        )

    def root_fn(content: str, meta: PageMeta) -> str:
        return f"<html><title>{meta.title}</title>{content}</html>"

    def root_on_slot(meta: PageMeta) -> str:
        return f"<title>{meta.title}</title>"

    def mid_fn(content: str, meta: PageMeta) -> str:
        return f"<section data-sec='{meta.section}'>{content}</section>"

    async def mid_on_slot(
        meta: PageMeta,
        request: Request,
        actor: str = Depends(get_actor),
    ) -> SafeHtml:
        return SafeHtml(
            f"<update title='{meta.title}' path='{request.path}' by='{actor}'/>"
        )

    def leaf_fn(content: str) -> str:
        return f"<div class='leaf'>{content}</div>"

    root = Layout(
        root_fn,
        match=_header_matcher("root"),
        on_slot=root_on_slot,
        vary=("X-Test-Layout",),
    )
    mid = Layout(
        mid_fn,
        match=_header_matcher("mid"),
        on_slot=mid_on_slot,
        vary=("X-Test-Layout",),
    )
    leaf = Layout(
        leaf_fn,
        match=_header_matcher("leaf"),
        vary=("X-Test-Layout",),
    )

    @represent_html(view)
    async def get_item(actor: str = Depends(get_actor)) -> OK[Item]:
        return OK(Item(id=1, name=f"bolt-{actor}"))

    app = Chano()
    app.add_route(
        "/items/1",
        get_item,
        ["GET"],
        boundaries=(
            Boundary(layouts=(root,)),
            Boundary(layouts=(mid,)),
            Boundary(layouts=(leaf,)),
        ),
    )
    client = make_client(app)

    # FULL: all layouts wrap, no on_slot runs
    dep_calls = 0
    res_full = client(
        "GET", "/items/1", headers={"accept": "text/html", "x-actor": "zoe"}
    )
    expected_full = (
        "<html><title>Item bolt-zoe</title>"
        "<section data-sec='items'>"
        "<div class='leaf'><article>bolt-zoe</article></div>"
        "</section></html>"
    )
    assert res_full.text == expected_full
    assert dep_calls == 1

    # SLOT on mid: leaf wraps, mid.on_slot appends, root.on_slot does NOT run
    dep_calls = 0
    res_slot = client(
        "GET",
        "/items/1",
        headers={
            "accept": "text/html",
            "x-test-layout": "slot:mid",
            "x-actor": "zoe",
        },
    )
    assert (
        res_slot.text == "<div class='leaf'><article>bolt-zoe</article></div>"
        "<update title='Item bolt-zoe' path='/items/1' by='zoe'/>"
    )
    assert dep_calls == 1

    # PARTIAL: no layout wraps, no on_slot runs
    res_partial = client(
        "GET",
        "/items/1",
        headers={
            "accept": "text/html",
            "x-test-layout": "partial",
            "x-actor": "zoe",
        },
    )
    assert res_partial.text == "<article>bolt-zoe</article>"


# @lat: [[tests#Layouts#Required and optional Rendered metadata]]
def test_layout_metadata_required_and_optional():
    def shell_req(content: str, meta: PageMeta) -> str:
        return f"<h1 data-sec='{meta.section}'>{meta.title}</h1>{content}"

    def shell_opt(content: str, meta: PageMeta | None = None) -> str:
        title = meta.title if meta is not None else "Untitled"
        return f"<title>{title}</title>{content}"

    def view_with_meta(item: Item) -> Rendered[PageMeta]:
        return Rendered(
            f"<p>{item.name}</p>",
            meta=PageMeta(title=item.name, section="catalog"),
        )

    def view_bare(item: Item) -> str:
        return f"<p>{item.name}</p>"

    def view_rendered_no_meta(item: Item) -> Rendered:
        return Rendered(f"<p>{item.name}</p>")

    def view_other_meta(item: Item) -> Rendered[OtherMeta]:
        return Rendered(f"<p>{item.name}</p>", meta=OtherMeta(crumb="other"))

    @represent_html(view_with_meta)
    async def with_meta() -> OK[Item]:
        return OK(Item(id=1, name="Alpha"))

    @represent_html(view_bare)
    async def bare() -> OK[Item]:
        return OK(Item(id=1, name="Bare"))

    @represent_html(view_rendered_no_meta)
    async def no_meta() -> OK[Item]:
        return OK(Item(id=1, name="NoMeta"))

    @represent_html(view_other_meta)
    async def other_meta() -> OK[Item]:
        return OK(Item(id=1, name="Other"))

    app = Chano()
    app.add_route(
        "/req", with_meta, ["GET"], boundaries=(Boundary(layouts=(Layout(shell_req),)),)
    )
    opt_b = (Boundary(layouts=(Layout(shell_opt),)),)
    app.add_route("/opt-meta", with_meta, ["GET"], boundaries=opt_b)
    app.add_route("/opt-bare", bare, ["GET"], boundaries=opt_b)
    app.add_route("/opt-none", no_meta, ["GET"], boundaries=opt_b)
    app.add_route("/opt-other", other_meta, ["GET"], boundaries=opt_b)
    client = make_client(app)

    assert (
        client("GET", "/req", headers={"accept": "text/html"}).text
        == "<h1 data-sec='catalog'>Alpha</h1><p>Alpha</p>"
    )
    assert (
        client("GET", "/opt-meta", headers={"accept": "text/html"}).text
        == "<title>Alpha</title><p>Alpha</p>"
    )
    assert (
        client("GET", "/opt-bare", headers={"accept": "text/html"}).text
        == "<title>Untitled</title><p>Bare</p>"
    )
    assert (
        client("GET", "/opt-none", headers={"accept": "text/html"}).text
        == "<title>Untitled</title><p>NoMeta</p>"
    )
    assert (
        client("GET", "/opt-other", headers={"accept": "text/html"}).text
        == "<title>Untitled</title><p>Other</p>"
    )


# @lat: [[tests#Layouts#Load-time metadata check for views]]
def test_load_time_metadata_check_accepts_valid_and_rejects_invalid(
    tmp_path: Path, isolated_project_imports: None
):
    shared_meta = (
        "import msgspec\n"
        "class PageMeta(msgspec.Struct):\n"
        "    title: str\n"
        "class DerivedMeta(PageMeta):\n"
        "    extra: str = ''\n"
        "class OtherMeta(msgspec.Struct):\n"
        "    crumb: str\n"
    )
    boundary_req_fn = (
        "from chano import Boundary, Layout\n"
        "from meta_types import PageMeta\n"
        "def console_shell(content: str, meta: PageMeta) -> str:\n"
        "    return f'<title>{meta.title}</title>{content}'\n"
        "boundary = Boundary(layouts=(Layout(console_shell),))\n"
    )

    # Valid sync and async views returning Rendered[PageMeta] pass;
    # unrelated media types (text/markdown) are not checked against text/html layouts.
    ok_project = write_project(
        tmp_path / "ok_proj",
        {
            "meta_types.py": shared_meta,
            "app/boundary.py": boundary_req_fn,
            "app/items/route.py": (
                "from chano import Rendered, represent_html, represent_markdown\n"
                "from chano.status import OK\n"
                "from meta_types import PageMeta\n"
                "def sync_view(data: str) -> Rendered[PageMeta]:\n"
                "    return Rendered(data, meta=PageMeta(title='S'))\n"
                "async def async_view(data: str) -> Rendered[PageMeta]:\n"
                "    return Rendered(data, meta=PageMeta(title='A'))\n"
                "def md_view(data: str) -> str:\n"
                "    return f'# {data}'\n"
                "@represent_html(sync_view)\n"
                "@represent_markdown(md_view)\n"
                "async def GET() -> OK[str]:\n"
                "    return OK('hi')\n"
                "@represent_html(async_view)\n"
                "async def POST() -> OK[str]:\n"
                "    return OK('hi')\n"
            ),
        },
    )
    app = create_app(ok_project / "app")
    assert make_client(app)("GET", "/items").text == "<title>S</title>hi"
    assert make_client(app)("POST", "/items").text == "<title>A</title>hi"

    # Invalid views fail in both create_app and create_route_app with route,
    # view, and layout names in the error message.
    bad_views = [
        ("bare_str", "def bad_view(data: str) -> str:\n    return data\n"),
        (
            "rendered_no_meta",
            "def bad_view(data: str) -> Rendered:\n    return Rendered(data)\n",
        ),
        (
            "rendered_none",
            "def bad_view(data: str) -> Rendered[None]:\n    return Rendered(data)\n",
        ),
        (
            "union_with_bare",
            "def bad_view(data: str) -> Rendered[PageMeta] | str:\n    return data\n",
        ),
        (
            "wrong_meta",
            "def bad_view(data: str) -> Rendered[OtherMeta]:\n"
            "    return Rendered(data, meta=OtherMeta(crumb='x'))\n",
        ),
        (
            "derived_meta",
            "def bad_view(data: str) -> Rendered[DerivedMeta]:\n"
            "    return Rendered(data, meta=DerivedMeta(title='x'))\n",
        ),
        ("unannotated", "def bad_view(data: str):\n    return data\n"),
    ]
    for case_name, view_src in bad_views:
        proj = write_project(
            tmp_path / f"bad_{case_name}",
            {
                "meta_types.py": shared_meta,
                "app/boundary.py": boundary_req_fn,
                "app/incidents/route.py": (
                    "from chano import Rendered, represent_html\n"
                    "from chano.status import OK\n"
                    "from meta_types import DerivedMeta, OtherMeta, PageMeta\n"
                    f"{view_src}"
                    "@represent_html(bad_view)\n"
                    "async def GET() -> OK[str]:\n"
                    "    return OK('hi')\n"
                ),
            },
        )
        with pytest.raises(TypeError) as exc_info:
            create_app(proj / "app")
        msg = str(exc_info.value)
        assert "/incidents" in msg, (case_name, msg)
        assert "bad_view" in msg, (case_name, msg)
        assert "console_shell" in msg, (case_name, msg)

        if case_name == "bare_str":
            with pytest.raises(TypeError, match="console_shell"):
                create_route_app(proj / "app", "incidents")

    # Parameter typed ``PageMeta | None`` with NO default is still required
    # and rejects bare ``-> str`` views.
    no_default_union_proj = write_project(
        tmp_path / "bad_union_no_default",
        {
            "meta_types.py": shared_meta,
            "app/boundary.py": (
                "from chano import Boundary, Layout\n"
                "from meta_types import PageMeta\n"
                "def union_no_default(content: str, meta: PageMeta | None) -> str:\n"
                "    return content\n"
                "boundary = Boundary(layouts=(Layout(union_no_default),))\n"
            ),
            "app/incidents/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n"
                "def bare_view(data: str) -> str:\n"
                "    return data\n"
                "@represent_html(bare_view)\n"
                "async def GET() -> OK[str]:\n"
                "    return OK('hi')\n"
            ),
        },
    )
    with pytest.raises(TypeError) as exc_info:
        create_app(no_default_union_proj / "app")
    msg = str(exc_info.value)
    assert "/incidents" in msg
    assert "bare_view" in msg
    assert "union_no_default" in msg

    # Rendered[PageMeta | OtherMeta] satisfies meta: PageMeta | OtherMeta
    # (and OtherMeta | PageMeta) without splitting the inner union.
    union_meta_proj = write_project(
        tmp_path / "ok_union_meta",
        {
            "meta_types.py": shared_meta,
            "app/boundary.py": (
                "from chano import Boundary, Layout\n"
                "from meta_types import OtherMeta, PageMeta\n"
                "def union_shell(\n"
                "    content: str, meta: OtherMeta | PageMeta\n"
                ") -> str:\n"
                "    label = meta.title if isinstance(meta, PageMeta) else meta.crumb\n"
                "    return f'<u label={label!r}>{content}</u>'\n"
                "boundary = Boundary(layouts=(Layout(union_shell),))\n"
            ),
            "app/items/route.py": (
                "from chano import Rendered, represent_html\n"
                "from chano.status import OK\n"
                "from meta_types import OtherMeta, PageMeta\n"
                "def union_view(data: str) -> Rendered[PageMeta | OtherMeta]:\n"
                "    if data == 'other':\n"
                "        return Rendered(data, meta=OtherMeta(crumb='c'))\n"
                "    return Rendered(data, meta=PageMeta(title='t'))\n"
                "@represent_html(union_view)\n"
                "async def GET(kind: str = 'page') -> OK[str]:\n"
                "    return OK(kind)\n"
            ),
        },
    )
    union_app = create_app(union_meta_proj / "app")
    union_client = make_client(union_app)
    assert union_client("GET", "/items").text == "<u label='t'>page</u>"
    assert union_client("GET", "/items?kind=other").text == "<u label='c'>other</u>"


# @lat: [[tests#Layouts#Load-time metadata check covers on_slot and error views]]
def test_load_time_metadata_check_covers_on_slot_and_error_views(
    tmp_path: Path, isolated_project_imports: None
):
    shared_meta = "import msgspec\nclass PageMeta(msgspec.Struct):\n    title: str\n"

    # 1. on_slot requires PageMeta even when fn does not
    slot_proj = write_project(
        tmp_path / "slot_check",
        {
            "meta_types.py": shared_meta,
            "app/boundary.py": (
                "from chano import Boundary, Layout\n"
                "from meta_types import PageMeta\n"
                "def plain_shell(content: str) -> str:\n"
                "    return f'<div>{content}</div>'\n"
                "def slot_updates(meta: PageMeta) -> str:\n"
                "    return f'<title>{meta.title}</title>'\n"
                "boundary = Boundary(\n"
                "    layouts=(Layout(plain_shell, on_slot=slot_updates),)\n"
                ")\n"
            ),
            "app/alerts/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n"
                "def alerts_view(data: str) -> str:\n"
                "    return data\n"
                "@represent_html(alerts_view)\n"
                "async def GET() -> OK[str]:\n"
                "    return OK('ok')\n"
            ),
        },
    )
    with pytest.raises(TypeError) as exc_info:
        create_app(slot_proj / "app")
    msg = str(exc_info.value)
    assert "/alerts" in msg
    assert "alerts_view" in msg
    assert "slot_updates" in msg

    # 2. Recover hook with __chano_error_view__ checked against layouts
    err_bad_proj = write_project(
        tmp_path / "err_bad",
        {
            "meta_types.py": shared_meta,
            "app/boundary.py": (
                "from chano import Boundary, Layout, Request, Response\n"
                "from chano.status import NotFound\n"
                "from meta_types import PageMeta\n"
                "def page_shell(content: str, meta: PageMeta) -> str:\n"
                "    return f'<title>{meta.title}</title>{content}'\n"
                "def bad_error_view(err: NotFound) -> str:\n"
                "    return '<p>missing</p>'\n"
                "def recover_html(request: Request, err: NotFound) -> Response:\n"
                "    body = bad_error_view(err)\n"
                "    return Response(body, status_code=404, media_type='text/html')\n"
                "recover_html.__chano_error_view__ = bad_error_view\n"
                "boundary = Boundary(\n"
                "    recover=(recover_html,), layouts=(Layout(page_shell),)\n"
                ")\n"
            ),
            "app/items/route.py": (
                "from chano import Rendered, represent_html\n"
                "from chano.status import OK\n"
                "from meta_types import PageMeta\n"
                "def good_view(data: str) -> Rendered[PageMeta]:\n"
                "    return Rendered(data, meta=PageMeta(title='Items'))\n"
                "@represent_html(good_view)\n"
                "async def GET() -> OK[str]:\n"
                "    return OK('ok')\n"
            ),
        },
    )
    with pytest.raises(TypeError) as exc_info:
        create_app(err_bad_proj / "app")
    msg = str(exc_info.value)
    assert "/items" in msg
    assert "bad_error_view" in msg
    assert "page_shell" in msg

    # Valid error view returning Rendered[PageMeta] passes load-time check and
    # renders through the layout with its PageMeta over ASGI.
    err_ok_proj = write_project(
        tmp_path / "err_ok",
        {
            "meta_types.py": shared_meta,
            "app/boundary.py": (
                "from chano import Boundary, Layout, Rendered, Request, Response\n"
                "from chano.representations import render_view_result\n"
                "from chano.status import NotFound\n"
                "from meta_types import PageMeta\n"
                "def page_shell(content: str, meta: PageMeta) -> str:\n"
                "    return f'<title>{meta.title}</title>{content}'\n"
                "def good_error_view(err: NotFound) -> Rendered[PageMeta]:\n"
                "    return Rendered('<p>missing</p>', meta=PageMeta(title='404'))\n"
                "def recover_html(request: Request, err: NotFound) -> Response:\n"
                "    return render_view_result(\n"
                "        good_error_view(err),\n"
                "        status_code=err.status_code,\n"
                "        headers={},\n"
                "        appended_headers=[],\n"
                "        media_type='text/html',\n"
                "        view_name='good_error_view',\n"
                "    )\n"
                "recover_html.__chano_error_view__ = good_error_view\n"
                "boundary = Boundary(\n"
                "    recover=(recover_html,), layouts=(Layout(page_shell),)\n"
                ")\n"
            ),
            "app/items/route.py": (
                "from chano import Rendered, represent_html\n"
                "from chano.status import OK, NotFound\n"
                "from meta_types import PageMeta\n"
                "def good_view(data: str) -> Rendered[PageMeta]:\n"
                "    return Rendered(data, meta=PageMeta(title='Items'))\n"
                "@represent_html(good_view)\n"
                "async def GET(missing: bool = False) -> OK[str] | NotFound:\n"
                "    if missing:\n"
                "        return NotFound('gone')\n"
                "    return OK('ok')\n"
            ),
        },
    )
    err_ok_app = create_app(err_ok_proj / "app")
    err_res = make_client(err_ok_app)(
        "GET", "/items?missing=true", headers={"accept": "text/html"}
    )
    assert err_res.status_code == 404
    assert err_res.text == "<title>404</title><p>missing</p>"


# @lat: [[tests#Layouts#Recover responses follow layout rules]]
def test_layout_applies_to_recover_html_and_skips_json():
    shell = Layout(
        lambda body, meta=None: (
            f"<html><title>{meta.title if meta else 'Err'}</title>{body}</html>"
        ),
        match=_header_matcher("shell"),
        on_slot=lambda meta=None: f"<title>{meta.title if meta else 'Err'}</title>",
        vary=("X-Test-Layout",),
    )

    def recover_not_found(request: Request, exc: NotFound) -> Response:
        if request.representation and request.representation.media_type == "text/html":
            rendered = Rendered(
                "<p>not found</p>",
                meta=PageMeta(title="404 Missing"),
                headers={"X-Recovered": "yes"},
            )
            resp = render_view_result(
                rendered,
                status_code=exc.status_code,
                headers={"X-Failure-Hdr": "kept"},
                appended_headers=[],
                media_type="text/html",
                view_name="recover_not_found",
            )
            resp.set_cookie("err_cookie", "1")
            return resp
        raise exc

    def recover_bare_rendered(request: Request, exc: LookupError) -> Response:
        return render_view_result(
            f"<p>lookup:{exc}</p>",
            status_code=500,
            headers={},
            appended_headers=[],
            media_type="text/html",
            view_name="recover_bare_rendered",
        )

    partial_calls: list[str] = []

    class TrackedHTMLResponse(HTMLResponse):
        async def __call__(self, receive, send, *, include_body: bool = True) -> None:
            partial_calls.append("tracked-send")
            await super().__call__(receive, send, include_body=include_body)

    class TransformedHTMLResponse(HTMLResponse):
        def render(self, content) -> bytes:
            return b"TRANSFORMED:" + str(content).encode("utf-8")

    def recover_raw_bytes(request: Request, exc: ValueError) -> Response:
        # Bytes-backed Response must never be re-decoded or wrapped.
        return Response(b"\xff\xfe<p>raw</p>", status_code=500, media_type="text/html")

    def recover_str_html(request: Request, exc: RuntimeError) -> Response:
        return TrackedHTMLResponse("<p>str-html</p>", status_code=502)

    def recover_transformed_html(request: Request, exc: ArithmeticError) -> Response:
        return TransformedHTMLResponse("<p>encoded</p>", status_code=503)

    def recover_json(request: Request, exc: KeyError) -> Response:
        return JSONResponse({"error": str(exc)}, status_code=400)

    @represent_html(item_html)
    @represent_json
    async def get_item(kind: str = "404") -> OK[Item] | NotFound:
        if kind == "404":
            return NotFound("gone")
        if kind == "lookup":
            raise LookupError("missing")
        if kind == "raw-bytes":
            raise ValueError("bad")
        if kind == "str-html":
            raise RuntimeError("str")
        if kind == "transformed":
            raise ArithmeticError("enc")
        if kind == "key":
            raise KeyError("k")
        return OK(Item(id=1, name="ok"))

    app = Chano()
    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(
            Boundary(
                recover=(
                    recover_not_found,
                    recover_json,
                    recover_bare_rendered,
                    recover_raw_bytes,
                    recover_str_html,
                    recover_transformed_html,
                ),
                layouts=(shell,),
            ),
        ),
    )
    client = make_client(app)

    # Rendered recover response gets layout, meta, status, headers, cookies, Vary
    r_full = client("GET", "/item?kind=404", headers={"accept": "text/html"})
    assert r_full.status_code == 404
    assert r_full.text == "<html><title>404 Missing</title><p>not found</p></html>"
    assert r_full.headers["x-recovered"] == "yes"
    assert r_full.headers["x-failure-hdr"] == "kept"
    assert "X-Test-Layout" in r_full.headers["vary"]
    assert "Accept" in r_full.headers["vary"]
    err_cookies = r_full.headers.get_list("set-cookie")
    assert any(c.startswith("err_cookie=1") for c in err_cookies)

    # SLOT match on recover response skips layout and appends on_slot with meta
    r_slot = client(
        "GET",
        "/item?kind=404",
        headers={"accept": "text/html", "x-test-layout": "slot:shell"},
    )
    assert r_slot.status_code == 404
    assert r_slot.text == "<p>not found</p><title>404 Missing</title>"

    # Bare render_view_result from recover gets layout with meta=None
    r_bare = client("GET", "/item?kind=lookup", headers={"accept": "text/html"})
    assert r_bare.status_code == 500
    assert r_bare.text == "<html><title>Err</title><p>lookup:missing</p></html>"

    # String-backed HTMLResponse from recover is wrapped on FULL without re-decoding
    r_str_html = client("GET", "/item?kind=str-html", headers={"accept": "text/html"})
    assert r_str_html.status_code == 502
    assert r_str_html.text == "<html><title>Err</title><p>str-html</p></html>"
    assert "X-Test-Layout" in r_str_html.headers["vary"]

    # PARTIAL match with vary preserves the original Response instance (not rebuilt)
    partial_calls.clear()
    r_partial_html = client(
        "GET",
        "/item?kind=str-html",
        headers={"accept": "text/html", "x-test-layout": "partial"},
    )
    assert r_partial_html.status_code == 502
    assert r_partial_html.text == "<p>str-html</p>"
    assert "X-Test-Layout" in r_partial_html.headers["vary"]
    assert partial_calls == ["tracked-send"]

    # Response subclass overriding render() does not store pre-render str and is
    # preserved untouched even on FULL requests.
    r_transformed = client(
        "GET", "/item?kind=transformed", headers={"accept": "text/html"}
    )
    assert r_transformed.status_code == 503
    assert r_transformed.content == b"TRANSFORMED:<p>encoded</p>"

    # Bytes-backed Response (including non-UTF-8) is never re-decoded or wrapped,
    # even on FULL or PARTIAL requests.
    for extra in ({}, {"x-test-layout": "partial"}):
        r_bytes = client(
            "GET", "/item?kind=raw-bytes", headers={"accept": "text/html", **extra}
        )
        assert r_bytes.status_code == 500
        assert r_bytes.content == b"\xff\xfe<p>raw</p>"

    # JSON recover response and re-raised JSON failure are NOT wrapped
    r_json_rec = client("GET", "/item?kind=key", headers={"accept": "text/html"})
    assert r_json_rec.status_code == 400
    assert r_json_rec.json() == {"error": "'k'"}

    r_json_fail = client(
        "GET", "/item?kind=404", headers={"accept": "application/json"}
    )
    assert r_json_fail.status_code == 404
    assert r_json_fail.json() == {"detail": "gone"}


# @lat: [[tests#Layouts#Filesystem boundaries collect layouts root to leaf]]
@pytest.mark.parametrize("factory", FACTORIES)
def test_filesystem_boundaries_collect_layouts_root_to_leaf(
    tmp_path: Path, isolated_project_imports: None, factory: str
):
    project = write_project(
        tmp_path / "fs_layouts",
        {
            "app/boundary.py": (
                "from chano import Boundary, Layout\n"
                "boundary = Boundary(\n"
                "    layouts=(Layout(lambda c: f'<root>{c}</root>'),)\n"
                ")\n"
            ),
            "app/(console)/boundary.py": (
                "from chano import Boundary, Layout\n"
                "boundary = Boundary(\n"
                "    layouts=(Layout(lambda c: f'<console>{c}</console>'),)\n"
                ")\n"
            ),
            "app/(console)/incidents/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n"
                "def page(data: str) -> str:\n"
                "    return f'<p>{data}</p>'\n"
                "@represent_html(page)\n"
                "async def GET() -> OK[str]:\n"
                "    return OK('inc')\n"
            ),
            "app/public/route.py": (
                "from chano import represent_html\n"
                "from chano.status import OK\n"
                "def page(data: str) -> str:\n"
                "    return f'<p>{data}</p>'\n"
                "@represent_html(page)\n"
                "async def GET() -> OK[str]:\n"
                "    return OK('pub')\n"
            ),
        },
    )
    app_dir = project / "app"
    expected_inc = "<root><console><p>inc</p></console></root>"
    if factory == "dev":
        app = create_app(app_dir)
        client = make_client(app)
        assert client("GET", "/incidents").text == expected_inc
        assert client("GET", "/public").text == "<root><p>pub</p></root>"
    else:
        inc_app = create_route_app(app_dir, "incidents")
        pub_app = create_route_app(app_dir, "public")
        assert make_client(inc_app)("GET", "/incidents").text == expected_inc
        assert make_client(pub_app)("GET", "/public").text == "<root><p>pub</p></root>"


def test_on_slot_does_not_escape_when_body_is_str_subclass():
    import html

    class EscapingMarkup(str):
        def __add__(self, other: str) -> str:
            return f"{self}{html.escape(other)}"

    app = Chano()

    def shell(content: str) -> str:
        return f"<shell>{content}</shell>"

    def slot_updates() -> str:
        return "<title>Updated</title>"

    def page(item: Item) -> str:
        return EscapingMarkup(f"<p>{item.name}</p>")

    @represent_html(page)
    async def get_item() -> OK[Item]:
        return OK(Item(id=1, name="x"))

    app.add_route(
        "/item",
        get_item,
        ["GET"],
        boundaries=(
            Boundary(
                layouts=(
                    Layout(
                        shell,
                        match=lambda r: LayoutMatch.SLOT,
                        on_slot=slot_updates,
                    ),
                )
            ),
        ),
    )
    res = make_client(app)("GET", "/item", headers={"accept": "text/html"})
    assert res.status_code == 200
    assert res.text == "<p>x</p><title>Updated</title>"
