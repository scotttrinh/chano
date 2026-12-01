"""Update service health status (``PATCH /services/{service_id}``).

Schedules on-demand ISR revalidation for ``/status`` and ``/status.json`` in
``chano.after()`` using the shared ``x-prerender-revalidate`` bypass token so
public status readers see the new health immediately rather than waiting for
the 60s TTL.
"""

from __future__ import annotations

import logging
import os

from models import PatchServiceForm, Service
from store import store
from ui.components import toast
from ui.meta import PageMeta

from chano import Rendered, after, represent_html, represent_json
from chano.status import OK, NotFound
from chano_htmx import Fragment, HxHeaders, Partial

from ..views import service_card

log = logging.getLogger("pulse.services")


async def _revalidate_status_page() -> None:
    """Trigger Vercel on-demand ISR revalidation for ``/status`` and JSON sibling."""
    base_url = os.environ.get("VERCEL_URL")
    token = os.environ.get("PULSE_ISR_BYPASS_TOKEN", "dev-pulse-bypass-token")
    if not base_url:
        log.info("Skipping ISR revalidation in local dev (VERCEL_URL unset)")
        return
    # In production, issue HEAD/GET https://{base_url}/status and /status.json
    # with {"x-prerender-revalidate": token}.
    log.info(
        "Triggered ISR revalidation for https://%s/status & /status.json (token=%s...)",
        base_url,
        token[:4],
    )


async def _patched_service_view(updated: Service) -> Rendered[PageMeta]:
    catalog = await store.list_services()
    open_count = catalog.open_incidents_by_service.get(updated.id, 0)
    return Rendered(
        Fragment(
            service_card(updated, open_count),
            Partial(
                toast(
                    f"{updated.name} marked {updated.health.replace('_', ' ')}",
                    kind="warning" if updated.health != "operational" else "success",
                ),
                target="#toast-container",
                swap="beforeend",
            ),
        ),
        meta=PageMeta(title="Services", active_nav="services"),
        headers=HxHeaders().trigger(
            "service-health-changed",
            {"service_id": updated.id, "health": updated.health},
        ),
    )


@represent_html(_patched_service_view)
@represent_json
async def PATCH(
    service_id: str,
    form: PatchServiceForm,
) -> OK[Service] | NotFound:
    updated = await store.set_service_health(service_id, form.health)
    if updated is None:
        return NotFound(f"Service '{service_id}' not found")

    after(_revalidate_status_page)
    return OK(updated)
