# ruff: noqa: E501
"""Views for the static prerendered landing page (``GET /``)."""

from __future__ import annotations

import htpy as h
from models import LandingPage
from ui.meta import PageMeta

from chano import Rendered


def landing_view(page: LandingPage) -> Rendered[PageMeta]:
    """Prerendered static landing page (``RouteConfig(cache=Prerender())`` in ``app/route.py``)."""
    content = h.div(class_="hero min-h-[80vh]")[
        h.div(class_="hero-content text-center max-w-2xl")[
            h.div(class_="space-y-6")[
                h.span(class_="badge badge-primary badge-outline font-mono")[
                    "Chano + chano-htmx + htpy + HTMX + Hyperscript + DaisyUI"
                ],
                h.h1(class_="text-5xl font-extrabold tracking-tight")[page.title],
                h.p(class_="text-base opacity-80 leading-relaxed")[
                    "A full-stack serverless hypermedia application exercising "
                    "Chano's file-based routing, declared HTML/JSON/Markdown "
                    "representations, nested Boundary layouts with typed PageMeta, "
                    "form-urlencoded Body decoding, HTMX 4 partials, live SSE "
                    "fragments, ISR sibling routes, function bundling, Queues, "
                    "and Schedules."
                ],
                h.div(class_="flex flex-wrap justify-center gap-3")[
                    h.a(href="/incidents", class_="btn btn-primary")[
                        "Open Responder Console →"
                    ],
                    h.a(href="/status", class_="btn btn-outline")[
                        "Public Status Page (ISR)"
                    ],
                    h.a(href="/docs", class_="btn btn-ghost")["OpenAPI Docs"],
                ],
            ]
        ]
    ]
    return Rendered(content, meta=PageMeta(title=page.title))
