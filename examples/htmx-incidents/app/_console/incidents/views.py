# ruff: noqa: E501
"""HTML and Markdown views for the incident list (``/incidents``)."""

from __future__ import annotations

from urllib.parse import urlencode

import htpy as h
from models import Incident, IncidentListPage, IncidentStats, Service
from ui.components import severity_badge, status_badge


def stats_strip(stats: IncidentStats) -> h.Element:
    return h.div(
        id="incident-stats",
        class_="stats stats-vertical lg:stats-horizontal shadow-sm bg-base-100 border border-base-300 w-full",
    )[
        h.div(class_="stat")[
            h.div(class_="stat-title")["Open Incidents"],
            h.div(
                class_="stat-value text-error"
                if stats.open_count
                else "stat-value text-success"
            )[str(stats.open_count)],
            h.div(class_="stat-desc")["Active across all tiers"],
        ],
        h.div(class_="stat")[
            h.div(class_="stat-title")["SEV1 Critical"],
            h.div(class_="stat-value text-error" if stats.sev1_count else "stat-value")[
                str(stats.sev1_count)
            ],
            h.div(class_="stat-desc")["15m SLA acknowledgement"],
        ],
        h.div(class_="stat")[
            h.div(class_="stat-title")["Degraded Services"],
            h.div(
                class_="stat-value text-warning"
                if stats.degraded_services
                else "stat-value"
            )[str(stats.degraded_services)],
            h.div(class_="stat-desc")["Reflected on /status (ISR)"],
        ],
        h.div(class_="stat")[
            h.div(class_="stat-title")["Resolved (24h)"],
            h.div(class_="stat-value text-success")[str(stats.resolved_24h)],
            h.div(class_="stat-desc")["Closed incidents"],
        ],
    ]


def incident_row(inc: Incident) -> h.Element:
    return h.tr(id=f"incident-row-{inc.id}", class_="hover:bg-base-200/60")[
        h.td(class_="w-24")[severity_badge(inc.severity)],
        h.td[
            h.a(
                href=f"/incidents/{inc.id}",
                hx_get=f"/incidents/{inc.id}",
                hx_target="#console-main",
                hx_push_url="true",
                class_="link link-hover font-medium",
            )[
                h.span(class_="font-mono text-xs opacity-60 mr-2")[inc.key],
                inc.title,
            ],
            h.div(class_="flex flex-wrap gap-1 mt-1")[
                h.span(class_="badge badge-xs badge-outline opacity-75")[
                    inc.service_name
                ],
                (
                    h.span(class_="badge badge-xs badge-primary badge-outline")[
                        "Public"
                    ]
                    if inc.customer_facing
                    else None
                ),
                [
                    h.span(class_="badge badge-xs badge-ghost")[f"#{tag}"]
                    for tag in inc.tags
                ],
            ],
        ],
        h.td[status_badge(inc.status)],
        h.td(class_="text-sm opacity-80")[inc.commander],
        h.td(class_="text-xs font-mono opacity-60")[inc.updated_at],
        h.td(class_="text-right")[
            h.div(class_="join")[
                (
                    h.button(
                        type="button",
                        class_="btn btn-xs btn-success btn-outline join-item",
                        hx_patch=f"/incidents/{inc.id}",
                        hx_vals='{"status": "resolved"}',
                        hx_target=f"#incident-row-{inc.id}",
                        hx_swap="outerHTML",
                    )["Resolve"]
                    if inc.status != "resolved"
                    else None
                ),
                h.button(
                    type="button",
                    class_="btn btn-xs btn-ghost text-error join-item",
                    hx_delete=f"/incidents/{inc.id}",
                    hx_confirm=f"Delete {inc.key}? This cannot be undone.",
                    hx_target=f"#incident-row-{inc.id}",
                    hx_swap="outerHTML swapEmpty:true",
                )["Delete"],
            ]
        ],
    ]


def incidents_table(page: IncidentListPage) -> h.Element:
    def _page_url(target_page: int) -> str:
        params = {
            k: v
            for k, v in {
                "q": page.q,
                "status": page.status,
                "severity": page.severity,
                "service_id": page.service_id,
                "page": str(target_page),
            }.items()
            if v
        }
        return f"/incidents?{urlencode(params)}" if params else "/incidents"

    return h.div(
        id="incidents-table",
        class_="card bg-base-100 border border-base-300 shadow-sm overflow-x-auto",
    )[
        h.table(class_="table table-sm")[
            h.thead[
                h.tr[
                    h.th["Severity"],
                    h.th["Incident"],
                    h.th["Status"],
                    h.th["Commander"],
                    h.th["Updated"],
                    h.th(class_="text-right")["Actions"],
                ]
            ],
            h.tbody(id="incidents-tbody")[
                [incident_row(inc) for inc in page.items]
                if page.items
                else [
                    h.tr[
                        h.td(colspan=6, class_="text-center py-10 opacity-60")[
                            "No incidents match the current filters."
                        ]
                    ]
                ]
            ],
        ],
        h.div(
            class_="flex items-center justify-between px-4 py-3 border-t border-base-200 text-xs"
        )[
            h.span(class_="opacity-70")[
                f"Showing {len(page.items)} of {page.total_items} incidents "
                f"(page {page.page} of {page.total_pages})"
            ],
            h.div(class_="join")[
                h.button(
                    type="button",
                    class_="btn btn-xs join-item",
                    disabled=page.page <= 1,
                    hx_get=_page_url(page.page - 1),
                    hx_target="#incidents-table",
                    hx_swap="outerHTML",
                    hx_push_url="true",
                )["« Prev"],
                h.button(
                    type="button",
                    class_="btn btn-xs join-item",
                    disabled=page.page >= page.total_pages,
                    hx_get=_page_url(page.page + 1),
                    hx_target="#incidents-table",
                    hx_swap="outerHTML",
                    hx_push_url="true",
                )["Next »"],
            ],
        ],
    ]


def declare_incident_modal(services: list[Service]) -> h.Element:
    """DaisyUI <dialog> modal controlled via Hyperscript + HTMX."""
    return h.dialog(
        id="declare-incident-modal",
        class_="modal",
        _=(
            "on incident-created from window "
            "call me.close() then call #declare-incident-form.reset() "
            "then put '' into #incident-form-errors"
        ),
    )[
        h.div(class_="modal-box max-w-xl")[
            h.div(class_="flex items-center justify-between mb-4")[
                h.h3(class_="font-bold text-lg")["Declare Incident"],
                h.button(
                    type="button",
                    class_="btn btn-sm btn-circle btn-ghost",
                    _="on click call #declare-incident-modal.close()",
                )["✕"],
            ],
            h.div(id="incident-form-errors", class_="mb-3"),
            h.form(
                {
                    "id": "declare-incident-form",
                    "hx-post": "/incidents",
                    "hx-target": "#incidents-tbody",
                    "hx-swap": "afterbegin",
                    "hx-status:422": "target:#incident-form-errors swap:innerHTML",
                    "hx-status:400": "target:#incident-form-errors swap:innerHTML",
                    "class": "space-y-4",
                }
            )[
                h.label(class_="form-control w-full")[
                    h.div(class_="label")[h.span(class_="label-text")["Title"]],
                    h.input(
                        type="text",
                        name="title",
                        required=True,
                        minlength=4,
                        placeholder="e.g. Elevated 502s on EU checkout workers",
                        class_="input input-bordered w-full",
                    ),
                ],
                h.div(class_="grid grid-cols-1 sm:grid-cols-2 gap-3")[
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[h.span(class_="label-text")["Severity"]],
                        h.select(
                            name="severity", class_="select select-bordered w-full"
                        )[
                            h.option(value="sev1")["SEV1 — Critical Outage"],
                            h.option(value="sev2", selected=True)[
                                "SEV2 — Major Degradation"
                            ],
                            h.option(value="sev3")["SEV3 — Partial Impact"],
                            h.option(value="sev4")["SEV4 — Minor / Cosmetic"],
                        ],
                    ],
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[h.span(class_="label-text")["Service"]],
                        h.select(
                            name="service_id", class_="select select-bordered w-full"
                        )[[h.option(value=svc.id)[svc.name] for svc in services]],
                    ],
                ],
                h.label(class_="form-control w-full")[
                    h.div(class_="label")[h.span(class_="label-text")["Summary"]],
                    h.textarea(
                        name="summary",
                        required=True,
                        minlength=4,
                        rows=3,
                        placeholder="Customer impact, symptoms, and initial observations...",
                        class_="textarea textarea-bordered w-full",
                    ),
                ],
                h.div(class_="flex flex-wrap gap-4 items-center")[
                    h.label(class_="label cursor-pointer gap-2")[
                        h.input(
                            type="checkbox",
                            name="customer_facing",
                            class_="checkbox checkbox-sm checkbox-primary",
                        ),
                        h.span(class_="label-text")["Publish to /status page"],
                    ],
                    h.div(class_="flex items-center gap-2 text-xs")[
                        h.span(class_="opacity-70")["Tags:"],
                        [
                            h.label(class_="label cursor-pointer gap-1")[
                                h.input(
                                    type="checkbox",
                                    name="tags",
                                    value=tag,
                                    class_="checkbox checkbox-xs",
                                ),
                                h.span(class_="label-text text-xs")[tag],
                            ]
                            for tag in ("edge", "queues", "db", "customer-impact")
                        ],
                    ],
                ],
                h.div(class_="modal-action")[
                    h.button(
                        type="button",
                        class_="btn btn-ghost",
                        _="on click call #declare-incident-modal.close()",
                    )["Cancel"],
                    h.button(type="submit", class_="btn btn-error")[
                        "Declare Incident",
                        h.span(
                            class_="loading loading-spinner loading-xs htmx-indicator"
                        ),
                    ],
                ],
            ],
        ],
        h.form(method="dialog", class_="modal-backdrop")[h.button["close"]],
    ]


def incidents_page(page: IncidentListPage) -> h.Element:
    return h.div(class_="space-y-6")[
        h.div(class_="flex flex-wrap items-center justify-between gap-4")[
            h.div[
                h.h1(class_="text-2xl font-bold tracking-tight")["Incidents"],
                h.p(class_="text-sm opacity-70")[
                    "Live command queue. Multi-representation endpoint — try "
                    "Accept: application/json or Accept: text/markdown."
                ],
            ],
            h.button(
                type="button",
                class_="btn btn-error btn-sm",
                _="on click call #declare-incident-modal.showModal()",
            )["+ Declare Incident"],
        ],
        stats_strip(page.stats),
        h.form(
            id="incident-filters",
            hx_get="/incidents",
            hx_target="#incidents-table",
            hx_swap="morph",
            hx_push_url="true",
            hx_trigger="input changed delay:250ms from:#incident-q, change from:select",
            class_="flex flex-wrap gap-3 items-center bg-base-100 p-3 rounded-box border border-base-300",
        )[
            h.input(
                id="incident-q",
                type="search",
                name="q",
                value=page.q,
                placeholder="Search key, title, service, or tag...",
                class_="input input-bordered input-sm flex-1 min-w-52",
            ),
            h.select(name="status", class_="select select-bordered select-sm")[
                h.option(value="", selected=page.status == "")["All statuses"],
                h.option(value="open", selected=page.status == "open")["Open only"],
                h.option(
                    value="investigating", selected=page.status == "investigating"
                )["Investigating"],
                h.option(value="identified", selected=page.status == "identified")[
                    "Identified"
                ],
                h.option(value="monitoring", selected=page.status == "monitoring")[
                    "Monitoring"
                ],
                h.option(value="resolved", selected=page.status == "resolved")[
                    "Resolved"
                ],
            ],
            h.select(name="severity", class_="select select-bordered select-sm")[
                h.option(value="", selected=page.severity == "")["All severities"],
                [
                    h.option(value=sev, selected=page.severity == sev)[sev.upper()]
                    for sev in ("sev1", "sev2", "sev3", "sev4")
                ],
            ],
            h.select(name="service_id", class_="select select-bordered select-sm")[
                h.option(value="", selected=page.service_id == "")["All services"],
                [
                    h.option(value=svc.id, selected=page.service_id == svc.id)[svc.name]
                    for svc in page.services
                ],
            ],
            h.span(class_="loading loading-dots loading-sm htmx-indicator"),
        ],
        incidents_table(page),
        declare_incident_modal(page.services),
    ]


def incidents_markdown(page: IncidentListPage) -> str:
    """Render the incident list as GitHub-flavored Markdown."""
    lines = [
        "# Incidents",
        "",
        f"- Open: {page.stats.open_count}",
        f"- SEV1: {page.stats.sev1_count}",
        f"- Degraded services: {page.stats.degraded_services}",
        f"- Resolved (24h): {page.stats.resolved_24h}",
        "",
    ]
    if not page.items:
        lines.append("_No incidents match the current filters._")
        return "\n".join(lines) + "\n"

    lines.extend(
        [
            "| Key | Severity | Status | Service | Commander | Title |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
    )
    for inc in page.items:
        title = inc.title.replace("|", "\\|")
        lines.append(
            f"| {inc.key} | {inc.severity.upper()} | {inc.status} | "
            f"{inc.service_name} | {inc.commander} | {title} |"
        )
    lines.append("")
    lines.append(
        f"_Showing {len(page.items)} of {page.total_items} incidents "
        f"(page {page.page} of {page.total_pages})._"
    )
    return "\n".join(lines) + "\n"
