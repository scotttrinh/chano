import asyncio

import msgspec
import pytest

import chano_htmx
from chano_htmx.responses import (
    OOB,
    Fragment,
    HxHeaders,
    HxResponseHeaders,
    Partial,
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


# @lat: [[tests#Chano HTMX#Fragments, partials, OOB, and HX headers]]
def test_fragment_partial_and_oob():
    frag = Fragment(
        SafeHtml("<li>1</li>"),
        Partial(SafeHtml("<span>2</span>"), target="#count", swap="innerHTML"),
        OOB(SafeHtml("<span>3</span>"), target="#badge"),
    )
    rendered = frag.__html__()
    assert "<li>1</li>" in rendered
    assert (
        '<hx-partial hx-target="#count" hx-swap="innerHTML">'
        "<span>2</span></hx-partial>" in rendered
    )
    assert 'hx-swap-oob="outerHTML:#badge"' in rendered

    escaped = Fragment("<script>alert(1)</script>").__html__()
    assert escaped == "&lt;script&gt;alert(1)&lt;/script&gt;"


def test_oob_variants():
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


# @lat: [[tests#Chano HTMX#SSE fragment helpers]]
def test_sse_fragment_and_sync_sse_fragment_accept_str_and_supports_html():
    unnamed = asyncio.run(sse_fragment(SafeHtml("<li>new</li>"), id="42"))
    assert unnamed.event is None
    assert unnamed.id == "42"
    assert unnamed.data == "<li>new</li>"
    assert b"event:" not in unnamed.encode()

    named_str = asyncio.run(
        sse_fragment("<li>raw</li>", event="todo", id="43", retry=3000)
    )
    assert named_str.event == "todo"
    assert named_str.id == "43"
    assert named_str.retry == 3000
    assert named_str.data == "<li>raw</li>"

    sync_str = sync_sse_fragment("<b>hi</b>", event="item", id="7", retry=1500)
    assert sync_str.event == "item"
    assert sync_str.id == "7"
    assert sync_str.retry == 1500
    assert sync_str.data == "<b>hi</b>"

    sync_html = sync_sse_fragment(
        Fragment(SafeHtml("<li>1</li>"), OOB(SafeHtml("<span>2</span>"), target="#n"))
    )
    assert sync_html.event is None
    assert sync_html.data == '<li>1</li><span hx-swap-oob="outerHTML:#n">2</span>'

    with pytest.raises(TypeError):
        sync_sse_fragment("<b>hi</b>", renderer=object())  # ty: ignore[unknown-argument]


def test_public_exports_and_removed_surface():
    for name in (
        "Htmx",
        "get_htmx",
        "Fragment",
        "Partial",
        "OOB",
        "HxHeaders",
        "HxResponseHeaders",
        "hx_trigger",
        "hx_redirect",
        "hx_refresh",
        "hx_retarget",
        "hx_reswap",
        "hx_push_url",
        "sse_fragment",
        "sync_sse_fragment",
        "layout",
        "html_error_recover",
    ):
        assert hasattr(chano_htmx, name)

    for removed in (
        "HtmxRenderer",
        "RendererProtocol",
        "negotiate",
        "HTMLOutcome",
        "Ok",
        "Created",
        "Accepted",
    ):
        assert not hasattr(chano_htmx, removed)
