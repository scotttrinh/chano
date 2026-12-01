# ruff: noqa: E501
"""Views for the Service Catalog (``/services`` and ``/services/{service_id}``)."""

from __future__ import annotations

import htpy as h
from models import Service, ServiceCatalog
from ui.components import health_badge, uptime_bar


def service_card(svc: Service, open_count: int) -> h.Element:
    return h.div(
        id=f"service-card-{svc.id}",
        class_="card bg-base-100 border border-base-300 shadow-sm p-5 space-y-3",
    )[
        h.div(class_="flex items-start justify-between gap-2")[
            h.div[
                h.div(class_="flex items-center gap-2")[
                    h.h3(class_="font-semibold")[svc.name],
                    h.span(class_="badge badge-xs badge-ghost font-mono")[svc.tier],
                ],
                h.p(class_="text-xs opacity-60")[
                    f"Owner: {svc.owner_team} · {svc.uptime_30d:.2f}% (30d)"
                ],
            ],
            health_badge(svc.health),
        ],
        uptime_bar(svc.history_30d),
        h.div(class_="flex items-center justify-between pt-2 border-t border-base-200")[
            h.span(class_="text-xs opacity-70")[
                f"{open_count} open incident{'s' if open_count != 1 else ''}"
            ],
            h.select(
                name="health",
                class_="select select-bordered select-xs",
                hx_patch=f"/services/{svc.id}",
                hx_target=f"#service-card-{svc.id}",
                hx_swap="outerHTML",
            )[
                h.option(value="operational", selected=svc.health == "operational")[
                    "Operational"
                ],
                h.option(value="degraded", selected=svc.health == "degraded")[
                    "Degraded"
                ],
                h.option(value="major_outage", selected=svc.health == "major_outage")[
                    "Major Outage"
                ],
            ],
        ],
    ]


def service_catalog_view(catalog: ServiceCatalog) -> h.Element:
    return h.div(class_="space-y-6")[
        h.div(class_="flex flex-wrap items-center justify-between gap-4")[
            h.div[
                h.h1(class_="text-2xl font-bold tracking-tight")["Service Catalog"],
                h.p(class_="text-sm opacity-70")[
                    "Updating health status immediately refreshes the card and triggers "
                    "on-demand ISR revalidation for /status."
                ],
            ],
            h.a(href="/status", class_="btn btn-sm btn-outline")[
                "View Public /status ↗"
            ],
        ],
        h.div(id="services-grid", class_="grid grid-cols-1 md:grid-cols-2 gap-4")[
            [
                service_card(svc, catalog.open_incidents_by_service.get(svc.id, 0))
                for svc in catalog.services
            ]
        ],
    ]
