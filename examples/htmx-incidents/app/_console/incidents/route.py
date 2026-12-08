"""Incident list, live search/filter, and creation (``/incidents``)."""

from __future__ import annotations

from auth import current_user
from models import CreateIncidentForm, Incident, IncidentListPage, User, pulse_envelope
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
from chano.status import OK, BadRequest, Created
from chano_htmx import Fragment, Htmx, HxHeaders, Partial, get_htmx

from .views import (
    incident_row,
    incidents_markdown,
    incidents_page,
    incidents_table,
    stats_strip,
)


def _incidents_html_view(
    data: IncidentListPage,
    hx: Htmx = Depends(get_htmx),
) -> Rendered[PageMeta]:
    meta = PageMeta(title="Incidents", active_nav="incidents")
    if hx.is_partial and hx.targets("#incidents-table"):
        return Rendered(incidents_table(data), meta=meta)
    return Rendered(incidents_page(data), meta=meta)


async def _created_incident_view(inc: Incident) -> Rendered[PageMeta]:
    stats = await store.stats()
    return Rendered(
        Fragment(
            incident_row(inc),
            Partial(
                open_incident_badge(stats.open_count),
                target="#open-incident-badge",
                swap="outerHTML",
            ),
            Partial(
                stats_strip(stats),
                target="#incident-stats",
                swap="outerHTML",
            ),
            Partial(
                toast(f"Declared {inc.key}: {inc.title}", kind="warning"),
                target="#toast-container",
                swap="beforeend",
            ),
        ),
        meta=PageMeta(title="Incidents", active_nav="incidents"),
        headers=HxHeaders().trigger("incident-created", {"id": inc.id, "key": inc.key}),
    )


@represent_html(_incidents_html_view)
@represent_json
@pulse_envelope
@represent_markdown(incidents_markdown)
async def GET(
    q: str = "",
    status: str = "",
    severity: str = "",
    service_id: str = "",
    page: int = 1,
) -> OK[IncidentListPage]:
    """List incidents with live search/filtering.

    - ``Accept: text/html`` -> ``incidents_page`` (or bare ``incidents_table``
      when ``HX-Target`` matches ``#incidents-table``)
    - ``Accept: application/json`` -> ``IncidentListPage`` JSON
    - ``Accept: application/vnd.pulse+json`` -> wrapped ``IncidentListPage`` JSON
    - ``Accept: text/markdown`` -> Markdown summary and incident table
    """
    data = await store.list_incidents(
        q=q,
        status=status,
        severity=severity,
        service_id=service_id,
        page=page,
    )
    return OK(data)


@represent_html(_created_incident_view)
@represent_json
async def POST(
    form: CreateIncidentForm,
    user: User = Depends(current_user),
) -> Created[Incident] | BadRequest:
    """Declare a new incident from either HTML form POST or JSON API."""
    try:
        inc = await store.create_incident(form, commander=user.email)
    except KeyError as exc:
        return BadRequest(str(exc))
    return Created(inc)
