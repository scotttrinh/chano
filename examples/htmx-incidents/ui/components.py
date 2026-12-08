# ruff: noqa: E501
"""Shared htpy + DaisyUI v5 + Hyperscript UI components used across routes.

Every component returns an ``htpy.Element`` (which implements ``__html__()``),
so components compose naturally inside ``Rendered``, ``Fragment``, ``Partial``,
and ``sse_fragment`` with automatic HTML escaping for all interpolated text.
Route-specific views live in colocated ``views.py`` modules under ``app/``.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

import htpy as h
from models import IncidentStatus, Problem, ProblemError, ServiceHealth, Severity

from chano import Failure, Rendered, Request, RequestValidationError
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


def render_problem(failure: Failure[Any], request: Request) -> Problem:
    status = failure.status
    title = HTTPStatus(status).phrase if status in HTTPStatus else "Request failed"
    if isinstance(failure, RequestValidationError):
        return Problem(
            type="about:blank",
            title=title,
            status=status,
            detail="Correct the invalid request fields and try again.",
            errors=[
                ProblemError(loc=item["loc"], msg=item["msg"])
                for item in failure.errors
            ],
        )
    return Problem(
        type="about:blank",
        title=title,
        status=status,
        detail=getattr(failure.content, "detail", str(failure.content)),
    )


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
