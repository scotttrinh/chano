# ruff: noqa: E501
"""Reusable htpy + DaisyUI v5 + HTMX + Hyperscript UI components and views.

Every component returns an ``htpy.Element`` (which implements ``__html__()``),
so components compose naturally inside ``Rendered``, ``Fragment``, ``Partial``,
and ``sse_fragment`` with automatic HTML escaping for all interpolated text.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

import htpy as h
from models import (
    Incident,
    IncidentDetail,
    IncidentListPage,
    IncidentStats,
    IncidentStatus,
    LandingPage,
    LoginPage,
    LoginResult,
    LogoutResult,
    Service,
    ServiceCatalog,
    ServiceHealth,
    Severity,
    StatusPage,
    TimelineUpdate,
)

from chano import Depends, Failure, Rendered, RequestValidationError
from chano_htmx import Htmx, HxHeaders, get_htmx
from ui.meta import PageMeta

SEVERITY_LABELS: dict[Severity, tuple[str, str]] = {
    Severity.SEV1: ("SEV1", "badge-error"),
    Severity.SEV2: ("SEV2", "badge-warning"),
    Severity.SEV3: ("SEV3", "badge-info"),
    Severity.SEV4: ("SEV4", "badge-ghost"),
}

STATUS_LABELS: dict[IncidentStatus, tuple[str, str]] = {
    IncidentStatus.INVESTIGATING: ("Investigating", "badge-error badge-outline"),
    IncidentStatus.IDENTIFIED: ("Identified", "badge-warning badge-outline"),
    IncidentStatus.MONITORING: ("Monitoring", "badge-info badge-outline"),
    IncidentStatus.RESOLVED: ("Resolved", "badge-success badge-outline"),
}

HEALTH_LABELS: dict[ServiceHealth, tuple[str, str, str]] = {
    ServiceHealth.OPERATIONAL: ("Operational", "badge-success", "alert-success"),
    ServiceHealth.DEGRADED: (
        "Degraded Performance",
        "badge-warning",
        "alert-warning",
    ),
    ServiceHealth.MAJOR_OUTAGE: ("Major Outage", "badge-error", "alert-error"),
}


def severity_badge(severity: Severity) -> h.Element:
    label, cls = SEVERITY_LABELS[severity]
    return h.span(class_=f"badge badge-sm font-mono font-semibold {cls}")[label]


def status_badge(status: IncidentStatus) -> h.Element:
    label, cls = STATUS_LABELS[status]
    return h.span(class_=f"badge badge-sm {cls}")[label]


def health_badge(health: ServiceHealth) -> h.Element:
    label, cls, _ = HEALTH_LABELS[health]
    return h.span(class_=f"badge badge-sm {cls}")[label]


def open_incident_badge(count: int) -> h.Element:
    cls = "badge badge-sm badge-error" if count > 0 else "badge badge-sm badge-ghost"
    return h.span(id="open-incident-badge", class_=cls)[str(count)]


def toast(message: str, *, kind: str = "success") -> h.Element:
    """Auto-dismissing DaisyUI toast driven purely by Hyperscript."""
    cls = {
        "success": "alert-success",
        "info": "alert-info",
        "warning": "alert-warning",
        "error": "alert-error",
    }.get(kind, "alert-info")
    return h.div(
        class_=f"alert {cls} shadow-lg text-sm",
        role="status",
        _=(
            "on load wait 4s then transition opacity to 0 over 250ms then remove me "
            "on click remove me"
        ),
    )[
        h.span[message],
        h.button(
            type="button",
            class_="btn btn-ghost btn-xs",
            aria_label="Dismiss",
        )["×"],
    ]


def error_alert(title: str, details: list[str] | None = None) -> h.Element:
    return h.div(class_="alert alert-error text-sm shadow-sm", role="alert")[
        h.div[
            h.p(class_="font-semibold")[title],
            (
                h.ul(class_="list-disc list-inside mt-1 space-y-0.5")[
                    [h.li[item] for item in details]
                ]
                if details
                else None
            ),
        ]
    ]


def render_error(failure: Failure[Any]) -> Rendered[PageMeta]:
    """Explicit HTML error view passed to ``html_error_recover(render_error)``."""
    if isinstance(failure, RequestValidationError):
        details = [
            f"{'.'.join(str(p) for p in item.get('loc', ()))}: "
            f"{item.get('msg', 'Invalid value')}"
            for item in failure.errors
        ]
        return Rendered(
            error_alert("Please fix the following errors:", details),
            meta=PageMeta(title="Validation Error"),
        )
    detail = getattr(failure.content, "detail", str(failure.content))
    return Rendered(
        error_alert(f"{failure.status} — {detail}"),
        meta=PageMeta(title=f"Error {failure.status}"),
    )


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
            ],
        ],
    ]


def uptime_bar(history: list[str] | tuple[str, ...]) -> h.Element:
    color_map = {
        "ok": "bg-success",
        "degraded": "bg-warning",
        "outage": "bg-error",
    }
    return h.div(
        class_="flex gap-0.5 h-6 items-end",
        aria_label="30-day uptime history",
    )[
        [
            h.span(
                class_=f"flex-1 h-full rounded-xs {color_map.get(day, 'bg-base-300')}",
                title=f"Day {idx + 1}: {day}",
            )
            for idx, day in enumerate(history)
        ]
    ]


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


def status_page_view(status: StatusPage) -> Rendered[PageMeta]:
    label, _, alert_cls = HEALTH_LABELS[status.overall_health]
    content = h.div(class_="max-w-4xl mx-auto px-4 py-10 space-y-8")[
        h.div(class_="flex flex-wrap items-center justify-between gap-4")[
            h.div[
                h.a(href="/", class_="text-xl font-bold tracking-tight")[
                    "Pulse Status"
                ],
                h.p(class_="text-xs opacity-60 font-mono")[
                    f"ISR snapshot generated at {status.generated_at} (revalidate = 60s)"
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


def login_page_view(page: LoginPage) -> Rendered[PageMeta]:
    return Rendered(login_view(page), meta=PageMeta(title="Sign in"))


def login_success_view(
    result: LoginResult,
    hx: Htmx = Depends(get_htmx),
) -> Rendered[PageMeta]:
    target = hx.url(result.next_url)
    if hx.request:
        return Rendered(
            "",
            meta=PageMeta(title="Signed in"),
            headers=HxHeaders().redirect(target),
        )
    content = h.div(class_="min-h-[80vh] flex items-center justify-center px-4")[
        h.div(
            class_="card bg-base-100 border border-base-300 shadow-md w-full max-w-md"
        )[
            h.div(class_="card-body space-y-3 text-center")[
                h.h1(class_="text-xl font-bold")[f"Signed in as {result.user.name}"],
                h.a(href=target, class_="btn btn-primary btn-sm")[
                    "Continue to Console →"
                ],
            ]
        ]
    ]
    return Rendered(content, meta=PageMeta(title="Signed in"))


def logout_success_view(
    result: LogoutResult,
    hx: Htmx = Depends(get_htmx),
) -> Rendered[PageMeta]:
    login_url = hx.url(result.redirect_to)
    if hx.request:
        return Rendered(
            "",
            meta=PageMeta(title="Signed out"),
            headers=HxHeaders().redirect(login_url),
        )
    content = h.div(class_="min-h-[80vh] flex items-center justify-center px-4")[
        h.div(
            class_="card bg-base-100 border border-base-300 shadow-md w-full max-w-md"
        )[
            h.div(class_="card-body space-y-3 text-center")[
                h.h1(class_="text-xl font-bold")["Signed out"],
                h.a(href=login_url, class_="btn btn-primary btn-sm")["Sign in again"],
            ]
        ]
    ]
    return Rendered(content, meta=PageMeta(title="Signed out"))


def login_view(page: LoginPage) -> h.Element:
    return h.div(class_="min-h-[80vh] flex items-center justify-center px-4")[
        h.div(
            class_="card bg-base-100 border border-base-300 shadow-md w-full max-w-md"
        )[
            h.div(class_="card-body space-y-4")[
                h.div[
                    h.h1(class_="card-title text-2xl")["Sign in to Pulse"],
                    h.p(class_="text-sm opacity-70")[
                        "Incident Command Console — demo password is ",
                        h.code(class_="font-mono")["pulse"],
                    ],
                ],
                h.div(id="login-errors")[
                    error_alert(page.error) if page.error else None
                ],
                h.form(
                    {
                        "id": "login-form",
                        "method": "post",
                        "action": "/login",
                        "hx-post": "/login",
                        "hx-target": "#login-errors",
                        "hx-swap": "innerHTML",
                        "hx-status:401": "target:#login-errors swap:innerHTML",
                        "hx-status:422": "target:#login-errors swap:innerHTML",
                        "class": "space-y-3",
                    }
                )[
                    h.input(type="hidden", name="next_url", value=page.next_url),
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[h.span(class_="label-text")["Email"]],
                        h.input(
                            id="login-email",
                            type="email",
                            name="email",
                            required=True,
                            placeholder="maya@pulse.dev",
                            class_="input input-bordered w-full",
                        ),
                    ],
                    h.label(class_="form-control w-full")[
                        h.div(class_="label")[h.span(class_="label-text")["Password"]],
                        h.input(
                            id="login-password",
                            type="password",
                            name="password",
                            required=True,
                            placeholder="•••••",
                            class_="input input-bordered w-full",
                        ),
                    ],
                    h.button(type="submit", class_="btn btn-primary w-full")[
                        "Sign In",
                        h.span(
                            class_="loading loading-spinner loading-xs htmx-indicator"
                        ),
                    ],
                ],
                h.div(class_="divider text-xs opacity-60")["Quick-fill demo account"],
                h.div(class_="flex flex-wrap gap-2")[
                    h.button(
                        type="button",
                        class_="btn btn-xs btn-outline flex-1",
                        _=(
                            "on click set #login-email.value to 'maya@pulse.dev' "
                            "then set #login-password.value to 'pulse'"
                        ),
                    )["Maya (Commander)"],
                    h.button(
                        type="button",
                        class_="btn btn-xs btn-outline flex-1",
                        _=(
                            "on click set #login-email.value to 'alex@pulse.dev' "
                            "then set #login-password.value to 'pulse'"
                        ),
                    )["Alex (Responder)"],
                ],
            ]
        ]
    ]


def landing_view(page: LandingPage) -> Rendered[PageMeta]:
    """Prerendered static landing page (``prerender = True`` in ``app/route.py``)."""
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
