"""Incident list, live search/filter, and creation (``/incidents``)."""

from __future__ import annotations

from auth import current_user
from models import CreateIncidentForm, Incident, IncidentListPage, User
from store import store
from ui.components import (
    incident_row,
    incidents_table,
    open_incident_badge,
    stats_strip,
    toast,
)

import chano_htmx as htmx
from chano import Depends
from chano.status import OK, BadRequest, Created
from chano_htmx import Fragment, Htmx, HxHeaders, Partial, SupportsHtml, get_htmx


async def GET(
    q: str = "",
    status: str = "",
    severity: str = "",
    service_id: str = "",
    page: int = 1,
    hx: Htmx = Depends(get_htmx),
) -> OK[IncidentListPage] | htmx.Ok[SupportsHtml]:
    """List incidents with live search/filtering.

    - ``Accept: application/json`` -> ``IncidentListPage`` JSON
    - ``HX-Target: div#incidents-table`` -> bare table fragment for morph swap
    - ``HX-Target: main#console-main`` -> full ``incidents_page`` fragment
    - Direct browser navigation -> wrapped in ``console_shell`` + ``root_shell``
    """
    data = await store.list_incidents(
        q=q,
        status=status,
        severity=severity,
        service_id=service_id,
        page=page,
    )
    if hx.request and hx.targets("#incidents-table"):
        return htmx.Ok(incidents_table(data))
    return OK(data)


async def POST(
    form: CreateIncidentForm,
    user: User = Depends(current_user),
    hx: Htmx = Depends(get_htmx),
) -> Created[Incident] | htmx.Created[Fragment] | BadRequest:
    """Declare a new incident from either HTML form POST or JSON API."""
    try:
        inc = await store.create_incident(form, commander=user.email)
    except KeyError as exc:
        return BadRequest(str(exc))

    if not hx.request:
        return Created(inc)

    stats = await store.stats()
    return htmx.Created(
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
        headers=HxHeaders().trigger("incident-created", {"id": inc.id, "key": inc.key}),
    )
