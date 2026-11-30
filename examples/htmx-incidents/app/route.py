"""Static prerendered landing page (``GET /``).

At ``chano build`` time, Chano requests the route's single declared
representation (``text/html``) once and writes the rendered document directly
to ``.vercel/output/static/index.html`` for 0ms Edge CDN serving with no
serverless function generated for ``/``.
"""

from __future__ import annotations

from models import LandingPage
from ui.components import landing_view

from chano import represent_html
from chano.status import OK

prerender = True


@represent_html(landing_view)
async def GET() -> OK[LandingPage]:
    return OK(LandingPage())
