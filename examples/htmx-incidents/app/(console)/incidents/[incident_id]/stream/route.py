"""Live War Room timeline SSE stream (``GET /incidents/[incident_id]/stream``).

Uses HTMX 4's ``hx-sse`` extension (``hx-sse:connect`` on ``#timeline-list``):
- Unnamed SSE events (``event=None``, the default) are swapped directly into
  ``#timeline-list`` using its ``hx-swap="beforeend"``.
- ``max_duration = 60`` configures the Vercel Fluid Compute timeout for this
  streaming function independently from CRUD routes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from store import store
from ui.renderer import renderer

from chano import ServerSentEvent, SSEResponse
from chano.status import NotFound
from chano_htmx import sse_fragment

max_duration = 60


async def GET(incident_id: str) -> SSEResponse | NotFound:
    if await store.get_incident(incident_id) is None:
        return NotFound(f"Incident '{incident_id}' not found")

    async def events() -> AsyncIterator[ServerSentEvent]:
        async for update in store.subscribe_updates(incident_id):
            # HTMX 4 hx-sse swaps unnamed events (no `event:` line) directly.
            yield await sse_fragment(update, renderer=renderer, id=update.id)

    return SSEResponse(events())
