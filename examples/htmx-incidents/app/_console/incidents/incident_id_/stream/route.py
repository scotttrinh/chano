"""Live War Room timeline SSE stream (``GET /incidents/{incident_id}/stream``).

Uses HTMX 4's ``hx-sse`` extension (``hx-sse:connect`` on ``#timeline-list``):
- Unnamed SSE events (``event=None``, the default) are swapped directly into
  ``#timeline-list`` using its ``hx-swap="beforeend"``.
- ``RouteConfig(isolate=True)`` opts this streaming route out of the ``_console`` bundle
  so its one-minute ``max_duration`` applies independently from bundled CRUD routes.
- Note: in-memory pub/sub only fans out within a single function instance
  (suitable for local development; production deployments need external pub/sub).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import timedelta

from store import store

from chano import RouteConfig, ServerSentEvent, SSEResponse
from chano.status import NotFound
from chano_htmx import sse_fragment

from ..views import timeline_item

route = RouteConfig(isolate=True, max_duration=timedelta(minutes=1))


async def GET(incident_id: str) -> SSEResponse | NotFound:
    if await store.get_incident(incident_id) is None:
        return NotFound(f"Incident '{incident_id}' not found")

    async def events() -> AsyncIterator[ServerSentEvent]:
        async for update in store.subscribe_updates(incident_id):
            # HTMX 4 hx-sse swaps unnamed events (no `event:` line) directly.
            yield await sse_fragment(timeline_item(update), id=update.id)

    return SSEResponse(events())
