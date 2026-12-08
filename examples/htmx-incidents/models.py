"""Domain models, SQLite ``SQLStruct`` tables, and form payloads for Pulse.

``Service``, ``Incident``, and ``TimelineUpdate`` are ``sqlstruct.SQLStruct``
tables backed by SQLite. Because ``SQLStruct`` subclasses ``msgspec.Struct``,
the exact same model classes serve:
- SQLite persistence via SQLAlchemy / ``sqlstruct.Session``
- JSON serialization for ``Accept: application/json`` clients & OpenAPI
- HTML and Markdown views via ``@represent_html`` / ``@represent_markdown``
"""

from __future__ import annotations

import enum
from typing import Annotated, Literal

from msgspec import Meta, Struct
from sqlstruct import Field, SQLStruct

from chano import GenericRepresentation


class ProblemError(Struct, frozen=True):
    loc: list[str | int]
    msg: str


class Problem(Struct, frozen=True, omit_defaults=True, kw_only=True):
    type: str
    title: str
    status: int
    detail: str
    errors: list[ProblemError] | None = None


class PulseEnvelope[T](Struct, frozen=True):
    service: str
    data: T


def to_pulse_envelope[T](data: T) -> PulseEnvelope[T]:
    return PulseEnvelope(service="pulse", data=data)


pulse_envelope = GenericRepresentation(
    "application/vnd.pulse+json", shape=to_pulse_envelope
)


class Severity(enum.StrEnum):
    SEV1 = "sev1"
    SEV2 = "sev2"
    SEV3 = "sev3"
    SEV4 = "sev4"


class IncidentStatus(enum.StrEnum):
    INVESTIGATING = "investigating"
    IDENTIFIED = "identified"
    MONITORING = "monitoring"
    RESOLVED = "resolved"


class ServiceHealth(enum.StrEnum):
    OPERATIONAL = "operational"
    DEGRADED = "degraded"
    MAJOR_OUTAGE = "major_outage"


class ServiceTier(enum.StrEnum):
    TIER0 = "tier0"
    TIER1 = "tier1"
    TIER2 = "tier2"


class User(Struct, frozen=True):
    id: str
    email: str
    name: str
    role: Literal["commander", "responder", "viewer"] = "commander"


# --- SQLite tables via sqlstruct (msgspec.Struct + SQLAlchemy ORM) ---


class Service(SQLStruct, table=True):
    id: str = Field(primary_key=True)
    slug: str = Field(unique=True, index=True)
    name: str
    tier: ServiceTier = ServiceTier.TIER1
    owner_team: str = ""
    health: ServiceHealth = ServiceHealth.OPERATIONAL
    uptime_30d: float = 100.0
    runbook_url: str = ""
    # 30 daily uptime buckets ("ok" | "degraded" | "outage") stored as JSON.
    history_30d: list[str] = Field(default_factory=list)


class Incident(SQLStruct, table=True):
    id: str = Field(primary_key=True)
    key: str = Field(unique=True, index=True)
    title: str
    summary: str
    severity: Severity = Field(default=Severity.SEV2, index=True)
    status: IncidentStatus = Field(default=IncidentStatus.INVESTIGATING, index=True)
    service_id: str = Field(foreign_key="service.id", index=True)
    service_name: str
    commander: str
    customer_facing: bool = False
    tags: list[str] = Field(default_factory=list)
    created_at: str = Field(default="", index=True)
    updated_at: str = ""


class TimelineUpdate(SQLStruct, table=True):
    id: str = Field(primary_key=True)
    incident_id: str = Field(foreign_key="incident.id", ondelete="CASCADE", index=True)
    author: str
    status: IncidentStatus = IncidentStatus.INVESTIGATING
    message: str = ""
    customer_facing: bool = False
    created_at: str = Field(default="", index=True)


# --- Composite view models (returned in OK[...] for both HTML & JSON) ---


class IncidentStats(Struct, frozen=True):
    open_count: int
    sev1_count: int
    degraded_services: int
    resolved_24h: int


class IncidentListPage(Struct, frozen=True):
    items: list[Incident]
    stats: IncidentStats
    services: list[Service]
    q: str = ""
    status: str = ""
    severity: str = ""
    service_id: str = ""
    page: int = 1
    total_pages: int = 1
    total_items: int = 0


class IncidentDetail(Struct, frozen=True):
    incident: Incident
    service: Service
    updates: list[TimelineUpdate]


class StatusPage(Struct, frozen=True):
    overall_health: ServiceHealth
    services: list[Service]
    active_incidents: list[Incident]
    generated_at: str


class ServiceCatalog(Struct, frozen=True):
    services: list[Service]
    open_incidents_by_service: dict[str, int]


class LoginPage(Struct, frozen=True):
    next_url: str = "/incidents"
    error: str | None = None


class LoginResult(Struct, frozen=True):
    user: User
    next_url: str = "/incidents"


class LogoutResult(Struct, frozen=True):
    redirect_to: str = "/login"


class DeletedIncident(Struct, frozen=True):
    id: str
    key: str


class LandingPage(Struct, frozen=True):
    title: str = "Pulse Incident Command"


# --- Form & JSON request payloads (decoded via Chano's content-type-aware Body) ---


class LoginForm(Struct):
    email: Annotated[str, Meta(min_length=3)]
    password: Annotated[str, Meta(min_length=4)]
    next_url: str = "/incidents"


class CreateIncidentForm(Struct):
    title: Annotated[str, Meta(min_length=4, max_length=140)]
    summary: Annotated[str, Meta(min_length=4, max_length=2000)]
    severity: Severity = Severity.SEV2
    service_id: Annotated[str, Meta(min_length=1)] = "svc-edge-api"
    # HTML checkboxes submit "on" when checked and are omitted when unchecked.
    customer_facing: bool = False
    # Multi-checkbox / multi-select form field tests parse_qs list handling.
    tags: list[str] = []


class PatchIncidentForm(Struct):
    status: IncidentStatus | None = None
    severity: Severity | None = None
    commander: str | None = None


class CreateUpdateForm(Struct):
    message: Annotated[str, Meta(min_length=3, max_length=2000)]
    status: IncidentStatus = IncidentStatus.INVESTIGATING
    customer_facing: bool = False


class CreateServiceForm(Struct):
    name: Annotated[str, Meta(min_length=2, max_length=80)]
    slug: Annotated[str, Meta(min_length=2, max_length=60, pattern=r"^[a-z0-9-]+$")]
    owner_team: Annotated[str, Meta(min_length=2, max_length=80)]
    tier: ServiceTier = ServiceTier.TIER1
    runbook_url: str = ""


class PatchServiceForm(Struct):
    health: ServiceHealth


class NotificationJob(Struct):
    incident_id: str
    incident_key: str
    update_id: str
    title: str
    message: str
    severity: Severity
    customer_facing: bool
