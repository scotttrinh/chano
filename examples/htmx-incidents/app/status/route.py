"""Public Status Page (``GET /status``) using Vercel ISR + dual-format negotiation.

- ``revalidate = 60`` emits ``status.prerender-config.json`` for 60s Edge ISR.
- ``bypass_token`` enables on-demand revalidation from service health updates
  and the notification queue consumer via ``x-prerender-revalidate``.
- Returns ``OK[StatusPage]`` so browsers get the DaisyUI status page, HTMX
  gets the fragment, and uptime monitors sending ``Accept: application/json``
  get the raw ``StatusPage`` JSON — with ``Vary: HX-Request, Accept`` set by
  ``chano_htmx.negotiate``.
"""

from __future__ import annotations

import os

from models import StatusPage
from store import store

from chano.status import OK

revalidate = 60
bypass_token = os.environ.get("PULSE_ISR_BYPASS_TOKEN", "dev-pulse-bypass-token")


async def GET() -> OK[StatusPage]:
    return OK(await store.status_page())
