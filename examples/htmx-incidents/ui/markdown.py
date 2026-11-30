"""Markdown views for ``@represent_markdown(...)`` routes."""

from __future__ import annotations

from models import IncidentDetail, IncidentListPage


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
