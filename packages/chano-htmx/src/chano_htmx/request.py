from __future__ import annotations

import msgspec

from chano.requests import Request


class Htmx(msgspec.Struct, frozen=True):
    """Typed HTMX request headers and base-path-aware URL helper."""

    request: bool = False
    boosted: bool = False
    history_restore: bool = False
    target: str | None = None
    trigger: str | None = None
    trigger_name: str | None = None
    current_url: str | None = None
    prompt: str | None = None
    base_path: str = ""

    def url(self, path: str) -> str:
        """Prefix ``path`` with ``base_path`` when mounted under a sub-path."""
        clean = "/" + path.lstrip("/")
        if not self.base_path:
            return clean
        return f"{self.base_path.rstrip('/')}{clean}"


def get_htmx(request: Request) -> Htmx:
    """Extract HTMX headers from the incoming request for ``Depends(get_htmx)``."""
    h = request.headers
    raw_base = getattr(request, "base_path", None)
    if not isinstance(raw_base, str):
        scope_root = request.scope.get("root_path", "")
        raw_base = scope_root if isinstance(scope_root, str) else ""
    return Htmx(
        request=h.get("hx-request") == "true",
        boosted=h.get("hx-boosted") == "true",
        history_restore=h.get("hx-history-restore-request") == "true",
        target=h.get("hx-target"),
        trigger=h.get("hx-trigger"),
        trigger_name=h.get("hx-trigger-name"),
        current_url=h.get("hx-current-url"),
        prompt=h.get("hx-prompt"),
        base_path=raw_base.rstrip("/"),
    )
