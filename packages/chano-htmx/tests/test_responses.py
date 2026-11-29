import msgspec
import pytest

import chano_htmx
from chano_htmx.responses import (
    OOB,
    Accepted,
    Created,
    Fragment,
    HxHeaders,
    HxResponseHeaders,
    Ok,
    Partial,
    SupportsHtml,
    hx_push_url,
    hx_redirect,
    hx_refresh,
    hx_reswap,
    hx_retarget,
    hx_trigger,
    sse_fragment,
    sync_sse_fragment,
)


class SafeHtml:
    def __init__(self, raw: str) -> None:
        self._raw = raw

    def __html__(self) -> str:
        return self._raw


def test_hx_headers_builder_and_typed_dict():
    headers: HxResponseHeaders = (
        HxHeaders()
        .trigger("todo-created", {"id": 1})
        .retarget("#list")
        .reswap("beforeend")
        .build()
    )
    assert headers["HX-Trigger"] == '{"todo-created":{"id":1}}'
    assert headers["HX-Retarget"] == "#list"
    assert headers["HX-Reswap"] == "beforeend"
    assert hx_trigger("saved") == {"HX-Trigger": "saved"}


def test_hx_headers_all_methods_and_helpers():
    headers = (
        HxHeaders()
        .trigger("first")
        .trigger("second", {"n": 2})
        .reselect("#inner")
        .redirect("/done")
        .refresh()
        .push_url(False)
        .replace_url("/new")
        .location({"path": "/alt", "target": "#main"})
        .build()
    )
    assert msgspec.json.decode(headers["HX-Trigger"]) == {
        "first": None,
        "second": {"n": 2},
    }
    assert headers["HX-Reselect"] == "#inner"
    assert headers["HX-Redirect"] == "/done"
    assert headers["HX-Refresh"] == "true"
    assert headers["HX-Push-Url"] == "false"
    assert headers["HX-Replace-Url"] == "/new"
    assert msgspec.json.decode(headers["HX-Location"]) == {
        "path": "/alt",
        "target": "#main",
    }

    assert hx_redirect("/next") == {"HX-Redirect": "/next"}
    assert hx_refresh() == {"HX-Refresh": "true"}
    assert hx_retarget("#box") == {"HX-Retarget": "#box"}
    assert hx_reswap("innerHTML") == {"HX-Reswap": "innerHTML"}
    assert hx_push_url("/pushed") == {"HX-Push-Url": "/pushed"}
    assert hx_push_url(False) == {"HX-Push-Url": "false"}


# @lat: [[tests#Chano HTMX#HTML outcomes, fragments, OOB, and HX headers]]
def test_fragment_oob_and_html_outcome():
    frag = Fragment(
        SafeHtml("<li>1</li>"),
        Partial(SafeHtml("<span>2</span>"), target="#count", swap="innerHTML"),
        OOB(SafeHtml("<span>3</span>"), target="#badge"),
    )
    res = Ok(frag).render()
    assert res.status_code == 200
    assert res.media_type == "text/html"
    assert b"<li>1</li>" in res.body
    assert (
        b'<hx-partial hx-target="#count" hx-swap="innerHTML">'
        b"<span>2</span></hx-partial>" in res.body
    )
    assert b'hx-swap-oob="outerHTML:#badge"' in res.body

    created = Created("<script>alert(1)</script>").render()
    assert created.status_code == 201
    assert b"&lt;script&gt;" in created.body


def test_oob_variants_and_accepted_outcome():
    wrapped = OOB("<plain>", swap="innerHTML", target="#msg").__html__()
    assert wrapped == '<div hx-swap-oob="innerHTML:#msg">&lt;plain&gt;</div>'

    self_closing = OOB(SafeHtml('<input value="x"/>'), swap="true").__html__()
    assert self_closing == '<input value="x" hx-swap-oob="true"/>'

    bool_attr = OOB(SafeHtml("<input disabled/>")).__html__()
    assert bool_attr == '<input disabled hx-swap-oob="outerHTML"/>'

    unquoted_attr = OOB(SafeHtml("<input type=text/>")).__html__()
    assert unquoted_attr == '<input type=text hx-swap-oob="outerHTML"/>'

    multi_root = OOB(
        Fragment(SafeHtml("<li>1</li>"), SafeHtml("<li>2</li>"))
    ).__html__()
    assert multi_root == '<div hx-swap-oob="outerHTML"><li>1</li><li>2</li></div>'

    nested_multi = OOB(
        SafeHtml("<div><div>a</div></div><div>b</div>"), target="#box"
    ).__html__()
    assert (
        nested_multi
        == '<div hx-swap-oob="outerHTML:#box"><div><div>a</div></div><div>b</div></div>'
    )

    malformed = OOB(SafeHtml("<div " + "a " * 200)).__html__()
    assert malformed.startswith('<div hx-swap-oob="outerHTML">')

    empty_acc = Accepted().render()
    assert empty_acc.status_code == 202
    assert empty_acc.body == b""

    with_body = Accepted(
        SafeHtml("<p>queued</p>"), headers=HxHeaders().trigger("queued")
    ).render()
    assert with_body.status_code == 202
    assert with_body.body == b"<p>queued</p>"
    assert with_body.headers["hx-trigger"] == "queued"


def test_sse_fragment_formats_unnamed_and_named_events():
    import asyncio

    unnamed = asyncio.run(sse_fragment(SafeHtml("<li>new</li>"), id="42"))
    assert unnamed.event is None
    assert unnamed.id == "42"
    assert unnamed.data == "<li>new</li>"
    assert b"event:" not in unnamed.encode()

    named = asyncio.run(sse_fragment(SafeHtml("<li>new</li>"), event="todo", id="42"))
    assert named.event == "todo"
    assert named.id == "42"
    assert named.data == "<li>new</li>"


# @lat: [[tests#Chano HTMX#SSE fragment with sync and async renderers]]
def test_sse_fragment_with_sync_and_async_renderer():
    import asyncio

    class SyncRenderer:
        def render(self, value: object) -> str:
            return f"<b>{value}</b>"

    class AsyncRenderer:
        async def render(self, value: object) -> str:
            return f"<i>{value}</i>"

    ev = sync_sse_fragment("hello", event="item", renderer=SyncRenderer(), retry=3000)
    assert ev.event == "item"
    assert ev.data == "<b>hello</b>"
    assert ev.retry == 3000

    with pytest.raises(TypeError, match="sse_fragment"):
        sync_sse_fragment("hello", event="item", renderer=AsyncRenderer())

    async_ev = asyncio.run(
        sse_fragment("hello", event="item", renderer=AsyncRenderer(), id="9")
    )
    assert async_ev.event == "item"
    assert async_ev.id == "9"
    assert async_ev.data == "<i>hello</i>"

    async_from_sync = asyncio.run(sse_fragment("hello", renderer=SyncRenderer()))
    assert async_from_sync.event is None
    assert async_from_sync.data == "<b>hello</b>"


def test_public_exports():
    ok_html: Ok[SupportsHtml] = Ok(SafeHtml("<p>hi</p>"))
    assert ok_html.body == b"<p>hi</p>"

    for name in (
        "Htmx",
        "get_htmx",
        "HTMLOutcome",
        "Ok",
        "Created",
        "Accepted",
        "Fragment",
        "Partial",
        "OOB",
        "HxHeaders",
        "HxResponseHeaders",
        "SupportsHtml",
        "hx_trigger",
        "hx_redirect",
        "hx_refresh",
        "hx_retarget",
        "hx_reswap",
        "hx_push_url",
        "sse_fragment",
        "sync_sse_fragment",
    ):
        assert hasattr(chano_htmx, name)
