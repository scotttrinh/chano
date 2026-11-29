"""Central ``HtmxRenderer`` registry mapping pure domain Structs -> htpy fragments.

Because every domain model in ``models.py`` is registered here, route handlers
simply return typed ``OK(model)`` / ``Created(model)`` outcomes and work
identically for browsers, HTMX 4 partial swaps, and ``Accept: application/json``
API clients.
"""

from __future__ import annotations

from models import (
    Incident,
    IncidentDetail,
    IncidentListPage,
    IncidentStats,
    LoginPage,
    ServiceCatalog,
    StatusPage,
    TimelineUpdate,
)

from chano import Failure, RequestValidationError
from chano_htmx import HtmxRenderer
from ui.components import (
    error_alert,
    incident_detail_view,
    incident_row,
    incidents_page,
    login_view,
    service_catalog_view,
    stats_strip,
    status_page_view,
    timeline_item,
)

renderer = HtmxRenderer()

renderer.register(IncidentListPage)(incidents_page)
renderer.register(IncidentDetail)(incident_detail_view)
renderer.register(Incident)(incident_row)
renderer.register(IncidentStats)(stats_strip)
renderer.register(TimelineUpdate)(timeline_item)
renderer.register(ServiceCatalog)(service_catalog_view)
renderer.register(StatusPage)(status_page_view)
renderer.register(LoginPage)(login_view)


@renderer.register(RequestValidationError)
def render_validation_error(err: RequestValidationError):
    details = [
        f"{'.'.join(str(p) for p in item.get('loc', ()))}: "
        f"{item.get('msg', 'Invalid value')}"
        for item in err.errors
    ]
    return error_alert("Please fix the following errors:", details)


@renderer.register(Failure)
def render_failure(err: Failure):
    detail = getattr(err.content, "detail", str(err.content))
    return error_alert(f"{err.status} — {detail}")
