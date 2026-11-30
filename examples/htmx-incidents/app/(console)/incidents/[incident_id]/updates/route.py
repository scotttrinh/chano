"""Post a War Room timeline update (``POST /incidents/[incident_id]/updates``).

Demonstrates:
- Form-urlencoded + JSON ``Body`` decoding into ``CreateUpdateForm``
- Broadcasting the new update to connected HTMX 4 SSE clients
- Scheduling asynchronous notification fan-out via ``chano.after()``
- Composing multi-target ``Partial`` updates in the HTML view via ``Rendered``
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
from ui.meta import PageMeta

from chano import Depends, Rendered, after, represent_html, represent_json
from chano.status import Created, NotFound
from chano_htmx import Fragment, Partial

log = logging.getLogger("pulse.updates")


async def _enqueue_notification(job: NotificationJob) -> None:
    """In production, enqueue via ``vercel.queue.send('incident-notifications')``."""
    log.info(
        "Queued notification for %s (customer_facing=%s): %s",
        job.incident_key,
        job.customer_facing,
        job.message,
    )


async def _created_update_view(update: TimelineUpdate) -> Rendered[PageMeta]:
    detail = await store.get_incident(update.incident_id)
    assert detail is not None
    stats = await store.stats()
    return Rendered(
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
                toast(f"Posted update to {detail.incident.key}"),
                target="#toast-container",
                swap="beforeend",
            ),
        ),
        meta=PageMeta(
            title=f"{detail.incident.key}: {detail.incident.title}",
            active_nav="incidents",
        ),
    )


@represent_html(_created_update_view)
@represent_json
async def POST(
    incident_id: str,
    form: CreateUpdateForm,
    user: User = Depends(current_user),
) -> Created[TimelineUpdate] | NotFound:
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
    return Created(update)
