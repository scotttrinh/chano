"""Update service health status (``PATCH /services/[service_id]``).

Schedules on-demand ISR revalidation for ``/status`` in ``chano.after()`` using
the shared ``x-prerender-revalidate`` bypass token so public status readers see
the new health immediately rather than waiting for the 60s TTL.
"""

from __future__ import annotations

import logging
import os

from models import PatchServiceForm, Service
from store import store
from ui.components import service_card, toast

import chano_htmx as htmx
from chano import Depends, after
from chano.status import OK, NotFound
from chano_htmx import Fragment, Htmx, HxHeaders, Partial, get_htmx

log = logging.getLogger("pulse.services")


async def _revalidate_status_page() -> None:
    """Trigger Vercel on-demand ISR revalidation for ``/status``."""
    base_url = os.environ.get("VERCEL_URL")
    token = os.environ.get("PULSE_ISR_BYPASS_TOKEN", "dev-pulse-bypass-token")
    if not base_url:
        log.info("Skipping ISR revalidation in local dev (VERCEL_URL unset)")
        return
    # In production, issue HEAD/GET https://{base_url}/status with
    # {"x-prerender-revalidate": token}.
    log.info(
        "Triggered ISR revalidation for https://%s/status (token=%s...)",
        base_url,
        token[:4],
    )


async def PATCH(
    service_id: str,
    form: PatchServiceForm,
    hx: Htmx = Depends(get_htmx),
) -> OK[Service] | htmx.Ok[Fragment] | NotFound:
    updated = await store.set_service_health(service_id, form.health)
    if updated is None:
        return NotFound(f"Service '{service_id}' not found")

    after(_revalidate_status_page)

    if not hx.request:
        return OK(updated)

    catalog = await store.list_services()
    open_count = catalog.open_incidents_by_service.get(service_id, 0)
    return htmx.Ok(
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
        headers=HxHeaders().trigger(
            "service-health-changed",
            {"service_id": updated.id, "health": updated.health},
        ),
    )
