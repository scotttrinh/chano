from __future__ import annotations

from typing import Literal

import msgspec

from chano.requests import Request


def _targets_match(hx_target: str, target: str) -> bool:
    """Return ``True`` when ``hx_target`` matches ``target`` (with ``tag#id``)."""
    if hx_target == target:
        return True
    if target.startswith("#") and "#" in hx_target:
        return hx_target.split("#", 1)[1] == target[1:]
    return False


class Htmx(msgspec.Struct, frozen=True):
    """Typed HTMX 4 request headers and base-path-aware URL helper."""

    request: bool = False
    request_type: Literal["partial", "full"] | None = None
    boosted: bool = False
    history_restore: bool = False
    target: str | None = None
    source: str | None = None
    current_url: str | None = None
    base_path: str = ""

    @property
    def is_partial(self) -> bool:
        """Return ``True`` when the request targets a partial swap rather than full."""
        if not self.request:
            return False
        if self.request_type is not None:
            return self.request_type == "partial"
        return not self.boosted and not self.history_restore

    def targets(self, selector: str) -> bool:
        """Return ``True`` when ``HX-Target`` matches ``selector``.

        Matches exact values (such as ``div#list`` or ``body``) and normalizes
        HTMX 4 ``tag#id`` headers against ``#id`` selectors.
        """
        if self.target is None:
            return False
        return _targets_match(self.target, selector)

    def url(self, path: str) -> str:
        """Prefix ``path`` with ``base_path`` when mounted under a sub-path."""
        clean = "/" + path.lstrip("/")
        if not self.base_path:
            return clean
        return f"{self.base_path.rstrip('/')}{clean}"


def get_htmx(request: Request) -> Htmx:
    """Extract HTMX 4 headers from the incoming request for ``Depends(get_htmx)``."""
    h = request.headers
    raw_type = h.get("hx-request-type")
    request_type: Literal["partial", "full"] | None = (
        raw_type if raw_type in ("partial", "full") else None
    )
    raw_base = getattr(request, "base_path", None)
    if not isinstance(raw_base, str):
        scope_root = request.scope.get("root_path", "")
        raw_base = scope_root if isinstance(scope_root, str) else ""
    return Htmx(
        request=h.get("hx-request") == "true",
        request_type=request_type,
        boosted=h.get("hx-boosted") == "true",
        history_restore=h.get("hx-history-restore-request") == "true",
        target=h.get("hx-target"),
        source=h.get("hx-source"),
        current_url=h.get("hx-current-url"),
        base_path=raw_base.rstrip("/"),
    )
