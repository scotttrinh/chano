"""Public Status Page (``GET /status``) using Vercel ISR.

- ``Revalidate`` sets a one-minute Edge ISR expiration.
- ``bypass_token`` enables on-demand revalidation from service health updates
  and the notification queue consumer via ``x-prerender-revalidate``.
- Cached routes declare a single representation (``@represent_html`` alone)
  because Vercel's ISR cache keys on URL; JSON consumers use the sibling route
  ``app/status_json/route.py`` (``/status.json``) sharing ``store.status_page()``.
"""

from __future__ import annotations

import os
from datetime import timedelta

from models import StatusPage
from store import store

from chano import Revalidate, RouteConfig, represent_html
from chano.status import OK

from .views import status_page_view

route = RouteConfig(
    cache=Revalidate(
        after=timedelta(minutes=1),
        bypass_token=os.environ.get("PULSE_ISR_BYPASS_TOKEN", "dev-pulse-bypass-token"),
    )
)


@represent_html(status_page_view)
async def GET() -> OK[StatusPage]:
    return OK(await store.status_page())
