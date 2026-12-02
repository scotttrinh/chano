"""Public Status JSON snapshot (``GET /status.json``) using Vercel ISR.

JSON-only sibling of ``app/status/route.py`` sharing the same
``store.status_page()`` capability function so both ``/status`` (HTML) and
``/status.json`` (JSON) cache cleanly on Vercel's URL-keyed ISR cache.
"""

from __future__ import annotations

import os
from datetime import timedelta

from models import StatusPage
from store import store

from chano import Revalidate, RouteConfig
from chano.status import OK

route = RouteConfig(
    cache=Revalidate(
        after=timedelta(minutes=1),
        bypass_token=os.environ.get("PULSE_ISR_BYPASS_TOKEN", "dev-pulse-bypass-token"),
    )
)


async def GET() -> OK[StatusPage]:
    return OK(await store.status_page())
