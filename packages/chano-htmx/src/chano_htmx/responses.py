"""Fragments, OOB helpers, HTMX response headers, and SSE fragments."""

from __future__ import annotations

import html
import re
from datetime import timedelta
from html.parser import HTMLParser
from typing import Any, Self, TypedDict, cast

import msgspec

from chano import SupportsHtml
from chano.responses import ServerSentEvent

_OPENING_TAG_RE = re.compile(
    r"""^<([A-Za-z][A-Za-z0-9:-]*)((?:\s+[^\s<>'"=/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=<>`/]+))?)*\s*)(/?)>"""
)
_VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)


class _RootElementCounter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.depth = 0
        self.root_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.depth == 0:
            self.root_count += 1
        if tag.lower() not in _VOID_ELEMENTS:
            self.depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.depth == 0:
            self.root_count += 1

    def handle_endtag(self, tag: str) -> None:
        if self.depth > 0:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth == 0 and data.strip():
            self.root_count += 1


def _is_single_root_element(markup: str) -> bool:
    parser = _RootElementCounter()
    parser.feed(markup)
    parser.close()
    return parser.root_count == 1 and parser.depth == 0


HxResponseHeaders = TypedDict(
    "HxResponseHeaders",
    {
        "HX-Location": str,
        "HX-Push-Url": str,
        "HX-Redirect": str,
        "HX-Refresh": str,
        "HX-Replace-Url": str,
        "HX-Reswap": str,
        "HX-Retarget": str,
        "HX-Reselect": str,
        "HX-Trigger": str,
    },
    total=False,
)


def _encode_json(value: Any) -> str:
    return msgspec.json.encode(value).decode("utf-8")


def _render_html(value: Any) -> str:
    if value is None:
        return ""
    html_method = getattr(value, "__html__", None)
    if callable(html_method):
        return str(html_method())
    if isinstance(value, str):
        return html.escape(value, quote=True)
    return html.escape(str(value), quote=True)


def _format_markup(data: str | SupportsHtml) -> str:
    if isinstance(data, str):
        return data
    html_method = getattr(data, "__html__", None)
    if callable(html_method):
        return str(html_method())
    raise TypeError(f"expected str or SupportsHtml, got {type(data).__name__}")


def _format_bool_or_url(value: str | bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


class HxHeaders(dict[str, str]):
    """Fluent builder for HTMX response headers.

    Inherits from ``dict[str, str]`` so instances can be passed directly as
    ``headers=...`` or finalized via ``.build()`` as ``HxResponseHeaders``.
    """

    def _set_trigger(self, header: str, event: str, detail: Any = None) -> Self:
        existing = self.get(header)
        if existing is None:
            self[header] = event if detail is None else _encode_json({event: detail})
            return self

        if detail is None and not existing.lstrip().startswith("{"):
            self[header] = f"{existing}, {event}"
            return self

        if existing.lstrip().startswith("{"):
            merged = msgspec.json.decode(existing, type=dict[str, Any])
        else:
            merged = {
                name.strip(): None for name in existing.split(",") if name.strip()
            }
        merged[event] = detail
        self[header] = _encode_json(merged)
        return self

    def trigger(self, event: str, detail: Any = None) -> Self:
        return self._set_trigger("HX-Trigger", event, detail)

    def retarget(self, target: str) -> Self:
        self["HX-Retarget"] = target
        return self

    def reswap(self, swap: str) -> Self:
        self["HX-Reswap"] = swap
        return self

    def reselect(self, selector: str) -> Self:
        self["HX-Reselect"] = selector
        return self

    def redirect(self, url: str) -> Self:
        self["HX-Redirect"] = url
        return self

    def refresh(self, value: bool = True) -> Self:
        self["HX-Refresh"] = "true" if value else "false"
        return self

    def push_url(self, url: str | bool) -> Self:
        self["HX-Push-Url"] = _format_bool_or_url(url)
        return self

    def replace_url(self, url: str | bool) -> Self:
        self["HX-Replace-Url"] = _format_bool_or_url(url)
        return self

    def location(self, url: str | dict[str, Any]) -> Self:
        self["HX-Location"] = url if isinstance(url, str) else _encode_json(url)
        return self

    def build(self) -> HxResponseHeaders:
        return cast(HxResponseHeaders, dict(self))


def hx_trigger(event: str, detail: Any = None) -> HxResponseHeaders:
    return HxHeaders().trigger(event, detail).build()


def hx_redirect(url: str) -> HxResponseHeaders:
    return HxHeaders().redirect(url).build()


def hx_refresh() -> HxResponseHeaders:
    return HxHeaders().refresh().build()


def hx_retarget(target: str) -> HxResponseHeaders:
    return HxHeaders().retarget(target).build()


def hx_reswap(swap: str) -> HxResponseHeaders:
    return HxHeaders().reswap(swap).build()


def hx_push_url(url: str | bool) -> HxResponseHeaders:
    return HxHeaders().push_url(url).build()


class Fragment:
    """Concatenate multiple HTML parts (strings, ``__html__`` objects, ``OOB``)."""

    def __init__(self, *parts: Any) -> None:
        self.parts = parts

    def __html__(self) -> str:
        return "".join(_render_html(part) for part in self.parts)


def _wrap_oob(rendered: str, swap: str, target: str | None) -> str:
    oob_value = f"{swap}:{target}" if target else swap
    attr = f'hx-swap-oob="{html.escape(oob_value, quote=True)}"'
    stripped = rendered.strip()
    match = _OPENING_TAG_RE.match(stripped)
    if (
        match
        and "hx-swap-oob" not in match.group(2)
        and _is_single_root_element(stripped)
    ):
        tag, attrs, self_close = match.group(1), match.group(2), match.group(3)
        suffix = "/>" if self_close else ">"
        rest = stripped[match.end() :]
        return f"<{tag}{attrs} {attr}{suffix}{rest}"
    return f"<div {attr}>{rendered}</div>"


class Partial:
    """Wrap HTML content in an HTMX 4 ``<hx-partial>`` element."""

    def __init__(
        self,
        content: Any,
        *,
        target: str | None = None,
        id: str | None = None,
        swap: str | None = None,
    ) -> None:
        self.content = content
        self.target = target
        self.id = id
        self.swap = swap

    def __html__(self) -> str:
        return _wrap_partial(
            _render_html(self.content),
            target=self.target,
            id=self.id,
            swap=self.swap,
        )


def _wrap_partial(
    rendered: str,
    *,
    target: str | None = None,
    id: str | None = None,
    swap: str | None = None,
) -> str:
    attrs: list[str] = []
    if id is not None:
        attrs.append(f'id="{html.escape(id, quote=True)}"')
    if target is not None:
        attrs.append(f'hx-target="{html.escape(target, quote=True)}"')
    if swap is not None:
        attrs.append(f'hx-swap="{html.escape(swap, quote=True)}"')
    attr_str = (" " + " ".join(attrs)) if attrs else ""
    return f"<hx-partial{attr_str}>{rendered}</hx-partial>"


class OOB:
    """Wrap or annotate HTML content with ``hx-swap-oob`` for out-of-band swaps."""

    def __init__(
        self,
        content: Any,
        *,
        swap: str = "outerHTML",
        target: str | None = None,
    ) -> None:
        self.content = content
        self.swap = swap
        self.target = target

    def __html__(self) -> str:
        return _wrap_oob(_render_html(self.content), self.swap, self.target)


async def sse_fragment(
    data: str | SupportsHtml,
    *,
    event: str | None = None,
    id: str | None = None,
    retry: int | timedelta | None = None,
) -> ServerSentEvent:
    """Format already-rendered HTML markup as a ``ServerSentEvent``.

    Defaults to an unnamed event (``event=None``), which HTMX 4's ``hx-sse``
    swaps directly into the target element. Pass ``event`` to dispatch a named
    DOM event instead. ``retry`` takes whole milliseconds or a ``timedelta``.
    """
    return ServerSentEvent(data=_format_markup(data), event=event, id=id, retry=retry)


def sync_sse_fragment(
    data: str | SupportsHtml,
    *,
    event: str | None = None,
    id: str | None = None,
    retry: int | timedelta | None = None,
) -> ServerSentEvent:
    """Format already-rendered HTML markup as a ``ServerSentEvent`` synchronously."""
    return ServerSentEvent(data=_format_markup(data), event=event, id=id, retry=retry)
