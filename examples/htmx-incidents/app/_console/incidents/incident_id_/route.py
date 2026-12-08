"""Incident War Room detail, inline updates, and deletion.

Route: ``/incidents/{incident_id}``.
"""

from __future__ import annotations

from models import (
    DeletedIncident,
    Incident,
    IncidentDetail,
    PatchIncidentForm,
    pulse_envelope,
)
from store import store
from ui.components import open_incident_badge, toast
from ui.meta import PageMeta

from chano import (
    Depends,
    Rendered,
    represent_html,
    represent_json,
    represent_markdown,
)
from chano.status import OK, NotFound
from chano_htmx import Fragment, Htmx, HxHeaders, Partial, get_htmx

from ..views import incident_row, stats_strip
from .views import (
    incident_detail_markdown,
    incident_detail_view,
    incident_header_card,
)


def _incident_detail_html_view(detail: IncidentDetail) -> Rendered[PageMeta]:
    inc = detail.incident
    return Rendered(
        incident_detail_view(detail),
        meta=PageMeta(title=f"{inc.key}: {inc.title}", active_nav="incidents"),
    )


async def _patched_incident_view(
    updated: Incident,
    hx: Htmx = Depends(get_htmx),
) -> Rendered[PageMeta]:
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
        detail = await store.get_incident(updated.id)
        assert detail is not None
        primary = incident_header_card(detail.incident, detail.service)
    else:
        primary = incident_row(updated)
        partials.append(
            Partial(stats_strip(stats), target="#incident-stats", swap="outerHTML")
        )

    return Rendered(
        Fragment(primary, *partials),
        meta=PageMeta(title=f"{updated.key}: {updated.title}", active_nav="incidents"),
        headers=HxHeaders().trigger("incident-updated", {"id": updated.id}),
    )


async def _deleted_incident_view(deleted: DeletedIncident) -> Rendered[PageMeta]:
    # In HTMX 4, the delete button sets `hx-swap="outerHTML swapEmpty:true"`
    # so the empty primary body removes the row while <hx-partial> updates apply.
    stats = await store.stats()
    return Rendered(
        Fragment(
            "",
            Partial(
                open_incident_badge(stats.open_count),
                target="#open-incident-badge",
                swap="outerHTML",
            ),
            Partial(stats_strip(stats), target="#incident-stats", swap="outerHTML"),
            Partial(
                toast(f"Deleted incident {deleted.key}", kind="info"),
                target="#toast-container",
                swap="beforeend",
            ),
        ),
        meta=PageMeta(title="Incidents", active_nav="incidents"),
    )


@represent_html(_incident_detail_html_view)
@represent_json
@pulse_envelope
@represent_markdown(incident_detail_markdown)
async def GET(incident_id: str) -> OK[IncidentDetail] | NotFound:
    detail = await store.get_incident(incident_id)
    if detail is None:
        return NotFound(f"Incident '{incident_id}' not found")
    return OK(detail)


@represent_html(_patched_incident_view)
@represent_json
async def PATCH(
    incident_id: str,
    form: PatchIncidentForm,
) -> OK[Incident] | NotFound:
    updated = await store.patch_incident(incident_id, form)
    if updated is None:
        return NotFound(f"Incident '{incident_id}' not found")
    return OK(updated)


@represent_html(_deleted_incident_view)
@represent_json
async def DELETE(incident_id: str) -> OK[DeletedIncident] | NotFound:
    deleted = await store.delete_incident(incident_id)
    if deleted is None:
        return NotFound(f"Incident '{incident_id}' not found")
    return OK(deleted)
