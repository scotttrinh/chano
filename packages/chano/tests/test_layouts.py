from __future__ import annotations

import msgspec
import pytest
from hypothesis import given
from hypothesis import strategies as st
from markupsafe import Markup

from chano import (
    Boundary,
    Chano,
    Depends,
    Failure,
    HTMLResponse,
    JSONResponse,
    Layout,
    LayoutMatch,
    Rendered,
    Request,
    Response,
    create_app,
    recover_view,
    represent_html,
    represent_json,
    represent_markdown,
)
from chano.routing import create_route_app
from chano.status import (
    OK,
    Forbidden,
    MethodNotAllowed,
    NotFound,
)
from tests.helpers import make_client, write_project


class Item(msgspec.Struct):
    id: int
    name: str


class PageMeta(msgspec.Struct):
    title: str


class OtherMeta(msgspec.Struct):
    crumb: str


class SafeHtml:
    def __init__(self, markup: str) -> None:
        self._markup = markup

    def __html__(self) -> str:
        return self._markup


def item_html(item: Item) -> str:
    return f"<p>{item.name}</p>"


def item_md(item: Item) -> str:
    return f"# {item.name}"


def test_recovery_view_renders_selected_media_type_and_preserves_failure_headers():
    def markdown(failure: Failure) -> str:
        return f"# {failure.content.detail}"

    @represent_markdown(item_md)
    @represent_json
    def get_item() -> OK[Item] | NotFound:
        missing = NotFound("Not available", headers={"X-Reason": "missing"})
        missing.set_cookie("first", "1")
        missing.set_cookie("second", "2")
        return missing

    app = Chano()
    boundary = Boundary(recover=[recover_view("text/markdown", markdown)])
    app.add_route("/item", get_item, ["GET"], boundaries=[boundary])
    client = make_client(app)
    response = client("GET", "/item", headers={"Accept": "text/markdown"})
    assert (response.status_code, response.text) == (404, "# Not available")
    assert response.headers["content-type"].startswith("text/markdown")
    assert response.headers["x-reason"] == "missing"
    assert dict(response.cookies) == {"first": "1", "second": "2"}
    assert client("GET", "/item", headers={"Accept": "application/json"}).json() == {
        "detail": "Not available"
    }


@given(
    outer=st.lists(st.sampled_from(list(LayoutMatch)), max_size=3),
    inner=st.lists(
        st.sampled_from([LayoutMatch.PARTIAL, LayoutMatch.FULL]), max_size=3
    ),
)
def test_slot_keeps_only_inner_wrappers_and_its_own_update(outer, inner):
    def layer(i, mode):
        return Layout(
            lambda body: f"<l{i}>{body}</l{i}>",
            match=lambda request: mode,
            on_slot=lambda: f"<title>{i}</title>",
        )

    def markup(text: str) -> str:
        return Markup(text)

    @represent_html(markup)
    def page() -> OK[str]:
        return OK("<p>ok</p>")

    modes = [*outer, LayoutMatch.SLOT, *inner]
    app = Chano()
    app.add_route(
        "/",
        page,
        ["GET"],
        boundaries=[Boundary(layouts=tuple(layer(i, m) for i, m in enumerate(modes)))],
    )
    inside = range(len(outer) + 1, len(modes))
    expected = (
        "".join(f"<l{i}>" for i in inside)
        + "<p>ok</p>"
        + "".join(f"</l{i}>" for i in reversed(inside))
    )
    assert (
        make_client(app)("GET", "/").text == expected + f"<title>{len(outer)}</title>"
    )


@pytest.mark.parametrize("method", ["GET", "POST"], ids=["handler", "method-mismatch"])
@pytest.mark.parametrize(
    "returned_failure", [False, True], ids=["raises", "returns-failure"]
)
def test_recovered_layout_failure_is_recovered_without_reapplying_layout(
    method, returned_failure
):
    def page():
        raise NotFound("missing")

    def error_page(request: Request, exc: NotFound | MethodNotAllowed):
        return HTMLResponse("error page", status_code=exc.status_code)

    def fallback(request: Request, exc: ValueError | Forbidden):
        return HTMLResponse(f"fallback: {type(exc).__name__}", status_code=503)

    attempts = 0

    def dependency():
        nonlocal attempts
        attempts += 1
        if attempts > 1:
            return "retried"
        if returned_failure:
            return Forbidden("layout denied")
        raise ValueError("layout unavailable")

    def layout(body: str, value=Depends(dependency)):
        return f"{value}: {body}"

    app = Chano()
    boundary = Boundary(recover=(error_page, fallback), layouts=(Layout(layout),))
    app.add_route("/", page, ["GET"], boundaries=[boundary])
    response = make_client(app)(method, "/")
    error = "Forbidden" if returned_failure else "ValueError"
    assert (response.status_code, response.text) == (503, f"fallback: {error}")
    assert attempts == 1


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
        /,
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

    res = client("GET", "/item", headers={"accept": "text/html", "x-viewer": "zoe"})
    assert res.text == expected.replace("ada", "zoe")
    assert calls == 2


@pytest.mark.parametrize("slot", [False, True], ids=["wrap", "slot"])
@pytest.mark.parametrize("failure", [False, True], ids=["response", "failure"])
def test_layout_dependency_response_short_circuits(slot, failure):
    def stop():
        if failure:
            return Forbidden("layout denied")
        return Response("layout stopped", status_code=202)

    def recover(request: Request, exc: Forbidden) -> Response:
        return JSONResponse({"recovered": exc.content.detail}, status_code=403)

    def wrap(body: str, result=Depends(stop)) -> str:
        raise AssertionError("layout must not render")

    def on_slot(result=Depends(stop), /) -> str:
        raise AssertionError("slot must not render")

    @represent_html(item_html)
    def page() -> OK[Item]:
        return OK(Item(id=1, name="bolt"))

    layout = (
        Layout(wrap, match=lambda request: LayoutMatch.SLOT, on_slot=on_slot)
        if slot
        else Layout(wrap)
    )
    app = Chano()
    app.add_route(
        "/",
        page,
        ["GET"],
        boundaries=[
            Boundary(
                layouts=(Layout(lambda body: f"<outer>{body}</outer>"), layout),
                recover=(recover,),
            )
        ],
    )
    response = make_client(app)("GET", "/")
    if failure:
        assert response.status_code == 403
        assert response.json() == {"recovered": "layout denied"}
    else:
        assert (response.status_code, response.text) == (202, "layout stopped")


def test_slot_update_uses_view_metadata_request_and_shared_dependency():
    calls = 0

    def actor(request: Request) -> str:
        nonlocal calls
        calls += 1
        return request.headers["x-actor"]

    def view(item: Item, name: str = Depends(actor)) -> Rendered[PageMeta]:
        return Rendered(f"<article>{item.name}</article>", meta=PageMeta(title=name))

    async def update(
        meta: PageMeta, request: Request, /, name: str = Depends(actor)
    ) -> SafeHtml:
        return SafeHtml(f"<title>{meta.title} / {request.path} / {name}</title>")

    @represent_html(view)
    def get_item() -> OK[Item]:
        return OK(Item(id=1, name="bolt"))

    app = Chano()
    shell = Layout(
        lambda body: body, match=lambda req: LayoutMatch.SLOT, on_slot=update
    )
    app.add_route("/item", get_item, ["GET"], boundaries=[Boundary(layouts=(shell,))])
    res = make_client(app)("GET", "/item", headers={"x-actor": "zoe"})
    assert res.text == "<article>bolt</article><title>zoe / /item / zoe</title>"
    assert calls == 1


@pytest.mark.parametrize(
    ("render", "title"),
    [
        (lambda text: Rendered(text, meta=PageMeta(title="Alpha")), "Alpha"),
        (lambda text: text, "Untitled"),
        (lambda text: Rendered(text), "Untitled"),
        (lambda text: Rendered(text, meta=OtherMeta(crumb="other")), "Untitled"),
    ],
)
def test_optional_layout_metadata_uses_default_when_missing_or_unrelated(render, title):
    def shell(body: str, meta: PageMeta | None = None) -> str:
        return f"<title>{meta.title if meta else 'Untitled'}</title>{body}"

    @represent_html(render)
    def page() -> OK[str]:
        return OK("body")

    app = Chano()
    app.add_route("/", page, ["GET"], boundaries=[Boundary(layouts=(Layout(shell),))])
    assert make_client(app)("GET", "/").text == f"<title>{title}</title>body"


@pytest.mark.parametrize("meta", [None, "not metadata"], ids=["missing", "wrong"])
def test_required_layout_metadata_error_reaches_recovery(meta):
    def shell(body: str, page: PageMeta, /) -> str:
        return f"<title>{page.title}</title>{body}"

    def recover(request: Request, exc: TypeError) -> Response:
        return JSONResponse({"layout_error": str(exc)}, status_code=500)

    @represent_html(lambda body: Rendered(body, meta=meta))
    def page() -> OK[str]:
        return OK("body")

    app = Chano()
    boundary = Boundary(layouts=(Layout(shell),), recover=(recover,))
    app.add_route("/", page, ["GET"], boundaries=[boundary])
    response = make_client(app)("GET", "/")
    assert response.status_code == 500
    assert response.json() == {
        "layout_error": (
            f"layout {shell.__module__}.{shell.__qualname__} "
            f"parameter 'page' requires PageMeta, got {meta!r}"
        )
    }


@pytest.mark.parametrize(
    "annotation",
    [
        "str",
        "Rendered",
        "Rendered[None]",
        "Rendered[Page] | str",
        "Rendered[Other]",
        "Rendered[Derived]",
        "",
    ],
)
def test_loaders_reject_views_that_cannot_guarantee_layout_metadata(
    tmp_path, isolated_project_imports, annotation
):
    returns = f" -> {annotation}" if annotation else ""
    write_project(
        tmp_path,
        {
            "meta.py": """class Page: pass
class Other: pass
class Derived(Page): pass
""",
            "app/boundary.py": """from chano import Boundary, Layout
from meta import Page
def shell(body: str, meta: Page) -> str: return body
boundary = Boundary(layouts=(Layout(shell),))
""",
            "app/items/route.py": f"""from chano import Rendered, represent_html
from meta import Page, Other, Derived
def item_view(data: str){returns}: return data
@represent_html(item_view)
def GET() -> str: return 'hi'
""",
        },
    )
    for load in (
        lambda: create_app(tmp_path / "app"),
        lambda: create_route_app(tmp_path / "app", "items"),
    ):
        with pytest.raises(TypeError) as exc:
            load()
        assert all(word in str(exc.value) for word in ("/items", "item_view", "shell"))


@pytest.mark.parametrize(
    "layout", ["Layout(shell)", "Layout(lambda body: body, on_slot=update)"]
)
def test_nullable_metadata_without_a_default_is_required_by_shell_and_slot(
    tmp_path, isolated_project_imports, layout
):
    write_project(
        tmp_path,
        {
            "app/boundary.py": f"""from chano import Boundary, Layout
def shell(body: str, meta: int | None) -> str: return body
def update(meta: int | None) -> str: return str(meta)
boundary = Boundary(layouts=({layout},))
""",
            "app/items/route.py": """from chano import represent_html
def page(text: str) -> str: return text
@represent_html(page)
def GET() -> str: return 'hi'
""",
        },
    )
    with pytest.raises(TypeError, match="page"):
        create_app(tmp_path / "app")


class TransformedHTML(HTMLResponse):
    def render(self, content) -> bytes:
        return b"custom:" + str(content).encode()


class PartialHTML(HTMLResponse):
    async def __call__(self, receive, send, *, include_body=True):
        self.headers["x-delivery"] = "from-subclass"
        await super().__call__(receive, send, include_body=include_body)


@pytest.mark.parametrize(
    ("response", "mode", "expected"),
    [
        (
            HTMLResponse("<p>gone</p>", status_code=404),
            "full",
            b"<main><p>gone</p></main>",
        ),
        (PartialHTML("<p>gone</p>", status_code=404), "partial", b"<p>gone</p>"),
        (TransformedHTML("gone", status_code=404), "full", b"custom:gone"),
        (Response(b"\xff", status_code=404, media_type="text/html"), "full", b"\xff"),
        (JSONResponse({"error": "gone"}, status_code=404), "full", b'{"error":"gone"}'),
    ],
)
def test_recovery_layout_changes_only_wrappable_html(response, mode, expected):
    def recover(request: Request, exc: NotFound) -> Response:
        response.set_cookie("reason", "gone")
        return response

    @represent_html(item_html)
    def page() -> OK[Item] | NotFound:
        return NotFound("gone")

    app = Chano()
    shell = Layout(
        lambda body: f"<main>{body}</main>",
        match=lambda r: (
            LayoutMatch.PARTIAL
            if r.headers.get("x-test-layout") == "partial"
            else LayoutMatch.FULL
        ),
        vary=("X-Test-Layout",),
    )
    app.add_route(
        "/", page, ["GET"], boundaries=[Boundary(recover=(recover,), layouts=(shell,))]
    )
    res = make_client(app)("GET", "/", headers={"X-Test-Layout": mode})
    assert (res.status_code, res.content) == (404, expected)
    assert res.cookies["reason"] == "gone"
    assert int(res.headers["content-length"]) == len(expected)
    if mode == "partial":
        assert res.headers["x-delivery"] == "from-subclass"
        assert res.headers["vary"] == "X-Test-Layout, Accept"


def test_deployed_route_collects_only_ancestor_layouts_and_accepts_union_metadata(
    tmp_path, isolated_project_imports
):
    route = """from chano import Rendered, represent_html, represent_markdown
def page(text: str) -> Rendered[int | str]: return Rendered(text, meta=1)
@represent_html(page)
@represent_markdown(lambda text: text)
def GET() -> str: return 'body'
"""
    write_project(
        tmp_path,
        {
            "app/boundary.py": """from chano import Boundary, Layout
def shell(body: str, meta: str | int) -> str: return f'<root>{meta}:{body}</root>'
boundary = Boundary(layouts=(Layout(shell),))
""",
            "app/_console/boundary.py": """from chano import Boundary, Layout
boundary = Boundary(layouts=(Layout(lambda body: f'<console>{body}</console>'),))
""",
            "app/_console/items/route.py": route,
            "app/public/route.py": route,
        },
    )
    for name, expected in [
        ("items", "<root>1:<console>body</console></root>"),
        ("public", "<root>1:body</root>"),
    ]:
        app = create_route_app(tmp_path / "app", name)
        assert make_client(app)("GET", "/" + name).text == expected
