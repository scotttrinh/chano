# ruff: noqa: E501
"""HTML and Markdown views for the Incident War Room (``/incidents/{incident_id}``)."""

from __future__ import annotations

import htpy as h
from models import Incident, IncidentDetail, Service, TimelineUpdate
from ui.components import health_badge, severity_badge, status_badge


def timeline_item(update: TimelineUpdate) -> h.Element:
    return h.li(
        id=f"update-{update.id}",
        class_="card bg-base-100 border border-base-300 p-4 space-y-2",
    )[
        h.div(class_="flex flex-wrap items-center justify-between gap-2 text-xs")[
            h.div(class_="flex items-center gap-2")[
                h.span(class_="font-semibold")[update.author],
                status_badge(update.status),
                (
                    h.span(class_="badge badge-xs badge-primary badge-outline")[
                        "Customer-facing"
                    ]
                    if update.customer_facing
                    else h.span(class_="badge badge-xs badge-ghost")["Internal"]
                ),
            ],
            h.span(class_="font-mono opacity-60")[update.created_at],
        ],
        h.p(class_="text-sm leading-relaxed")[update.message],
    ]


def incident_header_card(inc: Incident, svc: Service) -> h.Element:
    return h.div(
        id="incident-header",
        class_="card bg-base-100 border border-base-300 shadow-sm p-6 space-y-4",
    )[
        h.div(class_="flex flex-wrap items-start justify-between gap-4")[
            h.div(class_="space-y-2")[
                h.div(class_="flex items-center gap-2")[
                    h.span(class_="font-mono text-sm opacity-60")[inc.key],
                    severity_badge(inc.severity),
                    status_badge(inc.status),
                    health_badge(svc.health),
                ],
                h.h1(class_="text-2xl font-bold")[inc.title],
                h.p(class_="text-sm opacity-80 max-w-3xl")[inc.summary],
            ],
            h.div(class_="flex flex-wrap items-center gap-2")[
                h.button(
                    type="button",
                    class_="btn btn-xs btn-outline",
                    _=(
                        "on click call navigator.clipboard.writeText(window.location.href) "
                        "then put 'Copied!' into me wait 1.5s then put 'Copy Link' into me"
                    ),
                )["Copy Link"],
                (
                    h.a(
                        href=svc.runbook_url,
                        target="_blank",
                        rel="noopener",
                        class_="btn btn-xs btn-ghost",
                    )["Runbook ↗"]
                    if svc.runbook_url
                    else None
                ),
            ],
        ],
        h.div(
            class_="flex flex-wrap items-center gap-4 pt-3 border-t border-base-200 text-sm"
        )[
            h.div(class_="flex items-center gap-2")[
                h.span(class_="opacity-60 text-xs")["Status:"],
                h.select(
                    name="status",
                    class_="select select-bordered select-xs",
                    hx_patch=f"/incidents/{inc.id}",
                    hx_target="#incident-header",
                    hx_swap="outerHTML",
                )[
                    [
                        h.option(value=st, selected=inc.status == st)[st.title()]
                        for st in (
                            "investigating",
                            "identified",
                            "monitoring",
                            "resolved",
                        )
                    ]
                ],
            ],
            h.div(class_="flex items-center gap-2")[
                h.span(class_="opacity-60 text-xs")["Severity:"],
                h.select(
                    name="severity",
                    class_="select select-bordered select-xs",
                    hx_patch=f"/incidents/{inc.id}",
                    hx_target="#incident-header",
                    hx_swap="outerHTML",
                )[
                    [
                        h.option(value=sev, selected=inc.severity == sev)[sev.upper()]
                        for sev in ("sev1", "sev2", "sev3", "sev4")
                    ]
                ],
            ],
            h.span(class_="text-xs opacity-70")[f"Commander: {inc.commander}"],
            h.span(class_="text-xs opacity-70")[f"Service: {svc.name}"],
        ],
    ]


def attachment_form(incident_id: str) -> h.Element:
    path = f"/incidents/{incident_id}/attachments"
    return h.div(class_="border-t border-base-300 pt-4 space-y-3")[
        h.h3(class_="font-semibold")["Attach Evidence"],
        h.div(id="attachment-form-errors"),
        h.form(
            {
                "action": path,
                "method": "post",
                "enctype": "multipart/form-data",
                "hx-post": path,
                "hx-target": "#timeline-list",
                "hx-swap": "beforeend",
                "hx-status:422": "target:#attachment-form-errors swap:innerHTML",
                "_": (
                    "on htmx:after:request "
                    "if event.detail.ctx.response.ok "
                    "call me.reset() then put '' into #attachment-form-errors"
                ),
                "class": "space-y-3",
            }
        )[
            h.label(class_="form-control w-full space-y-1")[
                h.span(class_="label-text text-xs")["File"],
                h.input(
                    type="file",
                    name="file",
                    required=True,
                    class_="file-input file-input-sm w-full",
                ),
            ],
            h.label(class_="form-control w-full space-y-1")[
                h.span(class_="label-text text-xs")["Caption (optional)"],
                h.input(
                    type="text",
                    name="caption",
                    maxlength=240,
                    class_="input input-sm w-full",
                ),
            ],
            h.button(type="submit", class_="btn btn-outline btn-sm w-full")[
                "Upload Evidence"
            ],
        ],
    ]


def incident_detail_view(detail: IncidentDetail) -> h.Element:
    inc = detail.incident
    return h.div(class_="space-y-6")[
        h.div(class_="text-sm breadcrumbs")[
            h.ul[
                h.li[
                    h.a(
                        href="/incidents",
                        hx_get="/incidents",
                        hx_target="#console-main",
                        hx_push_url="true",
                    )["Incidents"]
                ],
                h.li[inc.key],
            ]
        ],
        incident_header_card(inc, detail.service),
        h.div(class_="grid grid-cols-1 lg:grid-cols-3 gap-6")[
            # Left 2 columns: live SSE timeline
            h.div(class_="lg:col-span-2 space-y-4")[
                h.div(class_="flex items-center justify-between")[
                    h.h2(class_="text-lg font-semibold")["War Room Timeline"],
                    h.span(class_="badge badge-xs badge-success gap-1")[
                        h.span(
                            class_="w-1.5 h-1.5 rounded-full bg-current animate-pulse"
                        ),
                        "Live SSE",
                    ],
                ],
                h.ul(
                    {
                        "id": "timeline-list",
                        "class": "space-y-3",
                        "hx-sse:connect": f"/incidents/{inc.id}/stream",
                        "hx-swap": "beforeend",
                    }
                )[[timeline_item(u) for u in detail.updates]],
            ],
            # Right column: post update form
            h.div(
                class_="card bg-base-100 border border-base-300 shadow-sm p-5 h-fit space-y-4"
            )[
                h.h3(class_="font-semibold")["Post Timeline Update"],
                h.div(id="update-form-errors"),
                h.form(
                    {
                        "id": "timeline-update-form",
                        "hx-post": f"/incidents/{inc.id}/updates",
                        "hx-target": "#timeline-list",
                        "hx-swap": "beforeend",
                        "hx-status:422": "target:#update-form-errors swap:innerHTML",
                        "_": (
                            "on htmx:after:request "
                            "if event.detail.ctx.response.ok "
                            "call me.reset() then put '' into #update-form-errors"
                        ),
                        "class": "space-y-3",
                    }
                )[
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[
                            h.span(class_="label-text text-xs")["New Status"]
                        ],
                        h.select(
                            name="status",
                            class_="select select-bordered select-sm w-full",
                        )[
                            [
                                h.option(value=st, selected=inc.status == st)[
                                    st.title()
                                ]
                                for st in (
                                    "investigating",
                                    "identified",
                                    "monitoring",
                                    "resolved",
                                )
                            ]
                        ],
                    ],
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[
                            h.span(class_="label-text text-xs")["Update"]
                        ],
                        h.textarea(
                            name="message",
                            required=True,
                            minlength=3,
                            rows=4,
                            placeholder="Share mitigation steps, metrics, or customer comms...",
                            class_="textarea textarea-bordered textarea-sm w-full",
                        ),
                    ],
                    h.label(class_="label cursor-pointer justify-start gap-2")[
                        h.input(
                            type="checkbox",
                            name="customer_facing",
                            checked=inc.customer_facing,
                            class_="checkbox checkbox-xs checkbox-primary",
                        ),
                        h.span(class_="label-text text-xs")[
                            "Broadcast to /status & enqueue webhook fan-out"
                        ],
                    ],
                    h.button(type="submit", class_="btn btn-primary btn-sm w-full")[
                        "Post Update",
                        h.span(
                            class_="loading loading-spinner loading-xs htmx-indicator"
                        ),
                    ],
                ],
                attachment_form(inc.id),
            ],
        ],
    ]


def incident_detail_markdown(detail: IncidentDetail) -> str:
    """Render an incident War Room detail view as Markdown."""
    inc = detail.incident
    svc = detail.service
    lines = [
        f"# {inc.key}: {inc.title}",
        "",
        f"- **Severity:** {inc.severity.upper()}",
        f"- **Status:** {inc.status}",
        f"- **Service:** {svc.name} ({svc.health})",
        f"- **Commander:** {inc.commander}",
        f"- **Customer-facing:** {'yes' if inc.customer_facing else 'no'}",
        f"- **Updated:** {inc.updated_at}",
        "",
        "## Summary",
        "",
        inc.summary,
        "",
        "## Timeline",
        "",
    ]
    if not detail.updates:
        lines.append("_No timeline updates yet._")
    else:
        for update in detail.updates:
            visibility = "customer-facing" if update.customer_facing else "internal"
            lines.append(
                f"- **{update.created_at}** — `{update.author}` "
                f"({update.status}, {visibility}): {update.message}"
            )
    return "\n".join(lines) + "\n"
