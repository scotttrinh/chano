"""HTMX 4 layout rules for Chano core layouts."""

from __future__ import annotations

from chano.layouts import Layout, LayoutFn, LayoutMatch, OnSlotFn
from chano.requests import Request
from chano_htmx.request import get_htmx

_LAYOUT_VARY_HEADERS = (
    "HX-Request",
    "HX-Request-Type",
    "HX-Boosted",
    "HX-History-Restore-Request",
    "HX-Target",
)


def layout(
    fn: LayoutFn,
    *,
    slot: str | None = None,
    on_slot: OnSlotFn | None = None,
) -> Layout:
    """Build a core ``Layout`` for ``text/html`` driven by HTMX 4 request headers.

    Returns:
    - ``LayoutMatch.FULL`` for non-HTMX requests, ``HX-Request-Type: full``,
      boosted requests, or history-restore requests.
    - ``LayoutMatch.SLOT`` for partial requests whose ``HX-Target`` matches
      ``slot`` (supporting ``#id`` against ``tag#id`` or an exact match).
    - ``LayoutMatch.PARTIAL`` for any other partial request.
    """

    def _match(request: Request) -> LayoutMatch:
        hx = get_htmx(request)
        if not hx.is_partial:
            return LayoutMatch.FULL
        if slot is not None and hx.targets(slot):
            return LayoutMatch.SLOT
        return LayoutMatch.PARTIAL

    return Layout(
        fn,
        media_type="text/html",
        match=_match,
        on_slot=on_slot,
        vary=_LAYOUT_VARY_HEADERS,
    )
