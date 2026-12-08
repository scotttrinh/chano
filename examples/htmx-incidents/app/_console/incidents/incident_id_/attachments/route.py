"""Record evidence from a multipart upload in the War Room timeline."""

from __future__ import annotations

from typing import Annotated

from auth import current_user
from models import TimelineUpdate, User
from msgspec import Meta
from store import store
from ui.meta import PageMeta

from chano import Depends, Rendered, Request, Upload, represent_html, represent_json
from chano.status import Created, NotFound, SeeOther
from chano_htmx import get_htmx

from ..views import timeline_item


def _attachment_view(entry: TimelineUpdate) -> Rendered[PageMeta]:
    return Rendered(
        timeline_item(entry), meta=PageMeta(title="Evidence", active_nav="incidents")
    )


@represent_html(_attachment_view)
@represent_json
async def POST(
    incident_id: str,
    file: Upload,
    request: Request,
    caption: Annotated[str, Meta(max_length=240)] = "",
    user: User = Depends(current_user),
) -> Created[TimelineUpdate] | NotFound | SeeOther:
    """Log evidence metadata without storing the uploaded file itself."""
    name = file.filename or "Unnamed file"
    media_type = file.content_type or "application/octet-stream"
    description = f"Attached {name} ({media_type}, {len(file.content)} bytes)"
    if caption.strip():
        description += f": {caption.strip()}"
    entry = await store.add_attachment(
        incident_id, author=user.email, description=description
    )
    if entry is None:
        return NotFound(f"Incident '{incident_id}' not found")
    if (
        request.representation is not None
        and request.representation.media_type == "text/html"
        and not (hx := get_htmx(request)).request
    ):
        return SeeOther(hx.url(f"/incidents/{incident_id}"))
    return Created(entry)
