"""Public Status Page (``GET /status``) using Vercel ISR.

- ``revalidate = 60`` emits ``status.prerender-config.json`` for 60s Edge ISR.
- ``bypass_token`` enables on-demand revalidation from service health updates
  and the notification queue consumer via ``x-prerender-revalidate``.
- Cached routes declare a single representation (``@represent_html`` alone)
  because Vercel's ISR cache keys on URL; JSON consumers use the sibling route
  ``app/status.json/route.py`` (``/status.json``) sharing ``store.status_page()``.
"""

from __future__ import annotations

import os

from models import StatusPage
from store import store
from ui.components import status_page_view

from chano import represent_html
from chano.status import OK

revalidate = 60
bypass_token = os.environ.get("PULSE_ISR_BYPASS_TOKEN", "dev-pulse-bypass-token")


@represent_html(status_page_view)
async def GET() -> OK[StatusPage]:
    return OK(await store.status_page())
