"""Incident War Room detail, inline updates, and deletion.

Route: ``/incidents/[incident_id]``.
"""

from __future__ import annotations

from models import Incident, IncidentDetail, PatchIncidentForm
from store import store
from ui.components import (
    incident_header_card,
    incident_row,
    open_incident_badge,
    stats_strip,
    toast,
)

import chano_htmx as htmx
from chano import Depends
from chano.status import OK, NoContent, NotFound
from chano_htmx import Fragment, Htmx, HxHeaders, Partial, get_htmx


async def GET(incident_id: str) -> OK[IncidentDetail] | NotFound:
    detail = await store.get_incident(incident_id)
    if detail is None:
        return NotFound(f"Incident '{incident_id}' not found")
    return OK(detail)


async def PATCH(
    incident_id: str,
    form: PatchIncidentForm,
    hx: Htmx = Depends(get_htmx),
) -> OK[Incident] | htmx.Ok[Fragment] | NotFound:
    updated = await store.patch_incident(incident_id, form)
    if updated is None:
        return NotFound(f"Incident '{incident_id}' not found")

    if not hx.request:
        return OK(updated)

    stats = await store.stats()
    partials = [
        Partial(
            open_incident_badge(stats.open_count),
            target="#open-incident-badge",
            swap="outerHTML",
        ),
        Partial(
            toast(
                f"Updated {updated.key} ({updated.severity.upper()} · {updated.status})"
            ),
            target="#toast-container",
            swap="beforeend",
        ),
    ]

    # Called from the war room header vs the incidents table row:
    if hx.targets("#incident-header"):
        detail = await store.get_incident(incident_id)
        assert detail is not None
        primary = incident_header_card(detail.incident, detail.service)
    else:
        primary = incident_row(updated)
        partials.append(
            Partial(stats_strip(stats), target="#incident-stats", swap="outerHTML")
        )

    return htmx.Ok(
        Fragment(primary, *partials),
        headers=HxHeaders().trigger("incident-updated", {"id": updated.id}),
    )


async def DELETE(
    incident_id: str,
    hx: Htmx = Depends(get_htmx),
) -> NoContent | htmx.Ok[Fragment] | NotFound:
    deleted = await store.delete_incident(incident_id)
    if not deleted:
        return NotFound(f"Incident '{incident_id}' not found")

    if not hx.request:
        return NoContent()

    # In HTMX 4, the delete button sets `hx-swap="outerHTML swapEmpty:true"`
    # so the empty primary body removes the row while <hx-partial> updates apply.
    stats = await store.stats()
    return htmx.Ok(
        Fragment(
            "",
            Partial(
                open_incident_badge(stats.open_count),
                target="#open-incident-badge",
                swap="outerHTML",
            ),
            Partial(stats_strip(stats), target="#incident-stats", swap="outerHTML"),
            Partial(
                toast(f"Deleted incident {incident_id}", kind="info"),
                target="#toast-container",
                swap="beforeend",
            ),
        )
    )
