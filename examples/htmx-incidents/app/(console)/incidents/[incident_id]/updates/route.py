"""Post a War Room timeline update (``POST /incidents/[incident_id]/updates``).

Demonstrates:
- Form-urlencoded + JSON ``Body`` decoding into ``CreateUpdateForm``
- Broadcasting the new update to connected HTMX 4 SSE clients
- Scheduling asynchronous notification fan-out via ``chano.after()``
- Returning the new timeline item plus OOB header, sidebar badge, and toast
"""

from __future__ import annotations

import logging

from auth import current_user
from models import CreateUpdateForm, NotificationJob, TimelineUpdate, User
from store import store
from ui.components import (
    incident_header_card,
    open_incident_badge,
    timeline_item,
    toast,
)

import chano_htmx as htmx
from chano import Depends, after
from chano.status import Created, NotFound
from chano_htmx import Fragment, Htmx, Partial, get_htmx

log = logging.getLogger("pulse.updates")


async def _enqueue_notification(job: NotificationJob) -> None:
    """In production, enqueue via ``vercel.queue.send('incident-notifications')``."""
    log.info(
        "Queued notification for %s (customer_facing=%s): %s",
        job.incident_key,
        job.customer_facing,
        job.message,
    )


async def POST(
    incident_id: str,
    form: CreateUpdateForm,
    user: User = Depends(current_user),
    hx: Htmx = Depends(get_htmx),
) -> Created[TimelineUpdate] | htmx.Created[Fragment] | NotFound:
    result = await store.add_update(incident_id, form, author=user.email)
    if result is None:
        return NotFound(f"Incident '{incident_id}' not found")

    updated_inc, update = result
    after(
        _enqueue_notification,
        NotificationJob(
            incident_id=updated_inc.id,
            incident_key=updated_inc.key,
            update_id=update.id,
            title=updated_inc.title,
            message=update.message,
            severity=updated_inc.severity,
            customer_facing=update.customer_facing,
        ),
    )

    if not hx.request:
        return Created(update)

    detail = await store.get_incident(incident_id)
    assert detail is not None
    stats = await store.stats()

    return htmx.Created(
        Fragment(
            timeline_item(update),
            Partial(
                incident_header_card(detail.incident, detail.service),
                target="#incident-header",
                swap="outerHTML",
            ),
            Partial(
                open_incident_badge(stats.open_count),
                target="#open-incident-badge",
                swap="outerHTML",
            ),
            Partial(
                toast(f"Posted update to {updated_inc.key}"),
                target="#toast-container",
                swap="beforeend",
            ),
        )
    )
