"""Static prerendered landing page (``GET /``).

At ``chano build`` time, Chano executes ``GET()`` once and writes the rendered
document directly to ``.vercel/output/static/index.html`` for 0ms Edge CDN
serving with no serverless function generated for ``/``.
"""

from __future__ import annotations

from ui.components import landing_view

import chano_htmx as htmx
from chano_htmx import SupportsHtml

prerender = True


async def GET() -> htmx.Ok[SupportsHtml]:
    return htmx.Ok(landing_view())
