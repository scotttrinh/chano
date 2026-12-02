# ruff: noqa: E501
"""Views for the Public Status Page (``GET /status``)."""

from __future__ import annotations

import htpy as h
from models import StatusPage
from ui.components import (
    HEALTH_LABELS,
    health_badge,
    severity_badge,
    status_badge,
    uptime_bar,
)
from ui.meta import PageMeta

from chano import Rendered


def status_page_view(status: StatusPage) -> Rendered[PageMeta]:
    label, _, alert_cls = HEALTH_LABELS[status.overall_health]
    content = h.div(class_="max-w-4xl mx-auto px-4 py-10 space-y-8")[
        h.div(class_="flex flex-wrap items-center justify-between gap-4")[
            h.div[
                h.a(href="/", class_="text-xl font-bold tracking-tight")[
                    "Pulse Status"
                ],
                h.p(class_="text-xs opacity-60 font-mono")[
                    f"ISR snapshot generated at {status.generated_at} (one-minute cache)"
                ],
            ],
            h.div(class_="flex items-center gap-2")[
                h.button(
                    type="button",
                    class_="btn btn-xs btn-ghost font-mono",
                    _=(
                        "on click call navigator.clipboard.writeText("
                        "'curl ' + window.location.origin + '/status.json') "
                        "then put 'Copied curl!' into me wait 1.5s then put 'Copy /status.json curl' into me"
                    ),
                )["Copy /status.json curl"],
                h.a(href="/incidents", class_="btn btn-xs btn-primary")[
                    "Responder Console →"
                ],
            ],
        ],
        h.div(class_=f"alert {alert_cls} shadow-sm")[
            h.span(class_="font-semibold text-base")[f"System Status: {label}"]
        ],
        (
            h.section(class_="space-y-3")[
                h.h2(class_="text-lg font-semibold")["Active Incidents"],
                [
                    h.div(
                        class_="card bg-base-100 border border-base-300 p-4 space-y-1"
                    )[
                        h.div(class_="flex items-center gap-2")[
                            severity_badge(inc.severity),
                            status_badge(inc.status),
                            h.span(class_="font-semibold")[inc.title],
                        ],
                        h.p(class_="text-sm opacity-80")[inc.summary],
                        h.p(class_="text-xs font-mono opacity-60")[
                            f"{inc.service_name} · Updated {inc.updated_at}"
                        ],
                    ]
                    for inc in status.active_incidents
                ],
            ]
            if status.active_incidents
            else None
        ),
        h.section(class_="space-y-3")[
            h.h2(class_="text-lg font-semibold")["Services (30-Day Uptime)"],
            h.div(class_="space-y-3")[
                [
                    h.div(
                        class_="card bg-base-100 border border-base-300 p-4 space-y-2"
                    )[
                        h.div(class_="flex items-center justify-between")[
                            h.span(class_="font-medium")[svc.name],
                            h.div(class_="flex items-center gap-3")[
                                h.span(class_="text-xs font-mono opacity-70")[
                                    f"{svc.uptime_30d:.2f}%"
                                ],
                                health_badge(svc.health),
                            ],
                        ],
                        uptime_bar(svc.history_30d),
                    ]
                    for svc in status.services
                ]
            ],
        ],
    ]
    return Rendered(content, meta=PageMeta(title="System Status"))
