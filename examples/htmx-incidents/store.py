"""SQLite persistence layer powered by ``sqlstruct`` + lightweight SSE pub/sub.

Uses ``PULSE_DATABASE_URL`` (defaults to ``sqlite:///pulse.db`` next to the
app, or ``sqlite:///:memory:`` in tests). On first boot, creates tables via
``SQLStruct.metadata.create_all(engine)`` and seeds realistic incident data.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from models import (
    CreateIncidentForm,
    CreateServiceForm,
    CreateUpdateForm,
    DeletedIncident,
    Incident,
    IncidentDetail,
    IncidentListPage,
    IncidentStats,
    IncidentStatus,
    PatchIncidentForm,
    Service,
    ServiceCatalog,
    ServiceHealth,
    ServiceTier,
    Severity,
    StatusPage,
    TimelineUpdate,
)
from sqlalchemy import Engine, event, func, or_
from sqlstruct import Session, SQLStruct, col, create_engine, select

_PAGE_SIZE = 8
_DEFAULT_DB_PATH = Path(__file__).resolve().parent / "pulse.db"


def _iso_ago(*, minutes: int = 0, hours: int = 0) -> str:
    dt = datetime.now(UTC) - timedelta(minutes=minutes, hours=hours)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _history(*overrides: tuple[int, str]) -> list[str]:
    days = ["ok"] * 30
    for idx, state in overrides:
        days[idx] = state
    return days


def build_engine(database_url: str | None = None) -> Engine:
    url = database_url or os.environ.get(
        "PULSE_DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH}"
    )
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args)

    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn: Any, _connection_record: Any) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    return engine


class IncidentStore:
    def __init__(self, database_url: str | None = None) -> None:
        self.engine = build_engine(database_url)
        SQLStruct.metadata.create_all(self.engine)
        self._seed_if_empty()
        # Per-incident subscriber queues for live HTMX 4 SSE war-room updates.
        self._subscribers: dict[str, set[asyncio.Queue[TimelineUpdate]]] = {}

    def _session(self) -> Session:
        return Session(self.engine, expire_on_commit=False)

    def _seed_if_empty(self) -> None:
        with self._session() as session:
            existing = session.exec(select(Service).limit(1)).first()
            if existing is not None:
                return

            session.add_all(
                [
                    Service(
                        id="svc-edge-api",
                        slug="edge-api",
                        name="Edge API Gateway",
                        tier=ServiceTier.TIER0,
                        owner_team="Core Edge",
                        health=ServiceHealth.DEGRADED,
                        uptime_30d=99.91,
                        runbook_url="https://runbooks.example.com/edge-api",
                        history_30d=_history((12, "degraded"), (29, "degraded")),
                    ),
                    Service(
                        id="svc-billing",
                        slug="billing-webhooks",
                        name="Billing & Webhooks",
                        tier=ServiceTier.TIER0,
                        owner_team="Revenue Infra",
                        health=ServiceHealth.OPERATIONAL,
                        uptime_30d=99.98,
                        runbook_url="https://runbooks.example.com/billing",
                        history_30d=_history((5, "degraded")),
                    ),
                    Service(
                        id="svc-workers",
                        slug="queue-workers",
                        name="Async Queue Workers",
                        tier=ServiceTier.TIER1,
                        owner_team="Platform Runtime",
                        health=ServiceHealth.MAJOR_OUTAGE,
                        uptime_30d=99.42,
                        runbook_url="https://runbooks.example.com/workers",
                        history_30d=_history(
                            (18, "degraded"), (28, "degraded"), (29, "outage")
                        ),
                    ),
                    Service(
                        id="svc-search",
                        slug="search-index",
                        name="Search & Indexing",
                        tier=ServiceTier.TIER2,
                        owner_team="Discovery",
                        health=ServiceHealth.OPERATIONAL,
                        uptime_30d=99.99,
                        runbook_url="https://runbooks.example.com/search",
                        history_30d=_history(),
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    Incident(
                        id="inc-104",
                        key="INC-104",
                        title="Queue worker lease renewals timing out in iad1",
                        summary=(
                            "Consumer pods in iad1 are failing to renew queue message "
                            "leases within the 30s window, causing duplicate webhook "
                            "deliveries."
                        ),
                        severity=Severity.SEV1,
                        status=IncidentStatus.INVESTIGATING,
                        service_id="svc-workers",
                        service_name="Async Queue Workers",
                        commander="maya@pulse.dev",
                        customer_facing=True,
                        tags=["iad1", "queues", "customer-impact"],
                        created_at=_iso_ago(minutes=22),
                        updated_at=_iso_ago(minutes=4),
                    ),
                    Incident(
                        id="inc-103",
                        key="INC-103",
                        title="Elevated p99 latency on Edge API TLS handshakes",
                        summary=(
                            "p99 handshake latency climbed from 45ms to 420ms after "
                            "edge certificate bundle rotation."
                        ),
                        severity=Severity.SEV2,
                        status=IncidentStatus.IDENTIFIED,
                        service_id="svc-edge-api",
                        service_name="Edge API Gateway",
                        commander="alex@pulse.dev",
                        customer_facing=True,
                        tags=["edge", "tls"],
                        created_at=_iso_ago(hours=2),
                        updated_at=_iso_ago(minutes=19),
                    ),
                    Incident(
                        id="inc-102",
                        key="INC-102",
                        title="Delayed Stripe invoice sync for enterprise seats",
                        summary=(
                            "Webhook retry backlog delayed seat count reconciliation "
                            "by ~12m."
                        ),
                        severity=Severity.SEV3,
                        status=IncidentStatus.MONITORING,
                        service_id="svc-billing",
                        service_name="Billing & Webhooks",
                        commander="sam@pulse.dev",
                        customer_facing=False,
                        tags=["billing", "webhooks"],
                        created_at=_iso_ago(hours=5),
                        updated_at=_iso_ago(minutes=45),
                    ),
                    Incident(
                        id="inc-101",
                        key="INC-101",
                        title="Stale autocomplete index after nightly rebuild",
                        summary="Blue/green alias swap rolled back cleanly.",
                        severity=Severity.SEV4,
                        status=IncidentStatus.RESOLVED,
                        service_id="svc-search",
                        service_name="Search & Indexing",
                        commander="alex@pulse.dev",
                        customer_facing=False,
                        tags=["search"],
                        created_at=_iso_ago(hours=11),
                        updated_at=_iso_ago(hours=9),
                    ),
                ]
            )
            session.flush()

            session.add_all(
                [
                    TimelineUpdate(
                        id="upd-1",
                        incident_id="inc-104",
                        author="maya@pulse.dev",
                        status=IncidentStatus.INVESTIGATING,
                        message=(
                            "Paged on-call. Seeing 504s from the lease coordinator in "
                            "iad1; isolating traffic to sfo1 consumers."
                        ),
                        customer_facing=True,
                        created_at=_iso_ago(minutes=18),
                    ),
                    TimelineUpdate(
                        id="upd-2",
                        incident_id="inc-104",
                        author="alex@pulse.dev",
                        status=IncidentStatus.INVESTIGATING,
                        message=(
                            "Connection pool saturation confirmed on read-replica-02. "
                            "Rolling pool max_size bump now."
                        ),
                        customer_facing=False,
                        created_at=_iso_ago(minutes=4),
                    ),
                    TimelineUpdate(
                        id="upd-3",
                        incident_id="inc-103",
                        author="alex@pulse.dev",
                        status=IncidentStatus.IDENTIFIED,
                        message=(
                            "OCSP stapling cache was evicted during cert roll. "
                            "Re-warming edge POPs incrementally."
                        ),
                        customer_facing=True,
                        created_at=_iso_ago(minutes=19),
                    ),
                ]
            )
            session.commit()

    def _next_incident_seq(self, session: Session) -> int:
        keys = session.exec(select(col(Incident.key))).all()
        nums = [
            int(k.split("-", 1)[1])
            for k in keys
            if "-" in k and k.split("-", 1)[1].isdigit()
        ]
        return max(nums, default=100) + 1

    async def stats(self) -> IncidentStats:
        with self._session() as session:
            open_count = (
                session.exec(
                    select(func.count())
                    .select_from(Incident)
                    .where(col(Incident.status) != IncidentStatus.RESOLVED)
                ).one()
                or 0
            )
            sev1_count = (
                session.exec(
                    select(func.count())
                    .select_from(Incident)
                    .where(
                        col(Incident.status) != IncidentStatus.RESOLVED,
                        col(Incident.severity) == Severity.SEV1,
                    )
                ).one()
                or 0
            )
            degraded_services = (
                session.exec(
                    select(func.count())
                    .select_from(Service)
                    .where(col(Service.health) != ServiceHealth.OPERATIONAL)
                ).one()
                or 0
            )
            resolved_24h = (
                session.exec(
                    select(func.count())
                    .select_from(Incident)
                    .where(col(Incident.status) == IncidentStatus.RESOLVED)
                ).one()
                or 0
            )
            return IncidentStats(
                open_count=int(open_count),
                sev1_count=int(sev1_count),
                degraded_services=int(degraded_services),
                resolved_24h=int(resolved_24h),
            )

    async def list_incidents(
        self,
        *,
        q: str = "",
        status: str = "",
        severity: str = "",
        service_id: str = "",
        page: int = 1,
    ) -> IncidentListPage:
        with self._session() as session:
            stmt = select(Incident)
            needle = q.strip()
            if needle:
                pattern = f"%{needle}%"
                stmt = stmt.where(
                    or_(
                        col(Incident.title).ilike(pattern),
                        col(Incident.key).ilike(pattern),
                        col(Incident.summary).ilike(pattern),
                        col(Incident.service_name).ilike(pattern),
                    )
                )
            if status == "open":
                stmt = stmt.where(col(Incident.status) != IncidentStatus.RESOLVED)
            elif status:
                stmt = stmt.where(col(Incident.status) == IncidentStatus(status))
            if severity:
                stmt = stmt.where(col(Incident.severity) == Severity(severity))
            if service_id:
                stmt = stmt.where(col(Incident.service_id) == service_id)

            all_matching = list(
                session.exec(stmt.order_by(col(Incident.created_at).desc())).all()
            )
            services = list(
                session.exec(select(Service).order_by(col(Service.name))).all()
            )

        total_items = len(all_matching)
        total_pages = max(1, (total_items + _PAGE_SIZE - 1) // _PAGE_SIZE)
        safe_page = max(1, min(page, total_pages))
        start = (safe_page - 1) * _PAGE_SIZE
        page_items = all_matching[start : start + _PAGE_SIZE]

        return IncidentListPage(
            items=page_items,
            stats=await self.stats(),
            services=services,
            q=q,
            status=status,
            severity=severity,
            service_id=service_id,
            page=safe_page,
            total_pages=total_pages,
            total_items=total_items,
        )

    async def get_incident(self, incident_id: str) -> IncidentDetail | None:
        with self._session() as session:
            inc = session.get(Incident, incident_id)
            if inc is None:
                return None
            svc = session.get(Service, inc.service_id)
            if svc is None:
                return None
            updates = list(
                session.exec(
                    select(TimelineUpdate)
                    .where(col(TimelineUpdate.incident_id) == incident_id)
                    .order_by(col(TimelineUpdate.created_at))
                ).all()
            )
            return IncidentDetail(incident=inc, service=svc, updates=updates)

    async def create_incident(
        self, form: CreateIncidentForm, *, commander: str
    ) -> Incident:
        with self._session() as session:
            svc = session.get(Service, form.service_id)
            if svc is None:
                raise KeyError(f"Unknown service: {form.service_id}")

            seq = self._next_incident_seq(session)
            inc_id = f"inc-{seq}"
            now = _now_iso()
            incident = Incident(
                id=inc_id,
                key=f"INC-{seq}",
                title=form.title.strip(),
                summary=form.summary.strip(),
                severity=form.severity,
                status=IncidentStatus.INVESTIGATING,
                service_id=svc.id,
                service_name=svc.name,
                commander=commander,
                customer_facing=form.customer_facing,
                tags=[t.strip() for t in form.tags if t.strip()],
                created_at=now,
                updated_at=now,
            )
            session.add(incident)
            session.flush()
            session.add(
                TimelineUpdate(
                    id=f"upd-{uuid4().hex[:8]}",
                    incident_id=inc_id,
                    author=commander,
                    status=IncidentStatus.INVESTIGATING,
                    message=f"Incident declared: {incident.summary}",
                    customer_facing=form.customer_facing,
                    created_at=now,
                )
            )
            session.commit()
            return incident

    async def patch_incident(
        self, incident_id: str, form: PatchIncidentForm
    ) -> Incident | None:
        with self._session() as session:
            inc = session.get(Incident, incident_id)
            if inc is None:
                return None
            if form.status is not None:
                inc.status = form.status
            if form.severity is not None:
                inc.severity = form.severity
            if form.commander is not None:
                inc.commander = form.commander
            inc.updated_at = _now_iso()
            session.add(inc)
            session.commit()
            return inc

    async def delete_incident(self, incident_id: str) -> DeletedIncident | None:
        with self._session() as session:
            inc = session.get(Incident, incident_id)
            if inc is None:
                return None
            deleted = DeletedIncident(id=inc.id, key=inc.key)
            session.delete(inc)
            session.commit()
            return deleted

    async def add_update(
        self, incident_id: str, form: CreateUpdateForm, *, author: str
    ) -> tuple[Incident, TimelineUpdate] | None:
        with self._session() as session:
            inc = session.get(Incident, incident_id)
            if inc is None:
                return None
            now = _now_iso()
            update = TimelineUpdate(
                id=f"upd-{uuid4().hex[:8]}",
                incident_id=incident_id,
                author=author,
                status=form.status,
                message=form.message.strip(),
                customer_facing=form.customer_facing,
                created_at=now,
            )
            inc.status = form.status
            inc.customer_facing = inc.customer_facing or form.customer_facing
            inc.updated_at = now
            session.add(update)
            session.add(inc)
            session.commit()

        for queue in list(self._subscribers.get(incident_id, ())):
            queue.put_nowait(update)

        return inc, update

    async def add_attachment(
        self, incident_id: str, *, author: str, description: str
    ) -> TimelineUpdate | None:
        with self._session() as session:
            inc = session.get(Incident, incident_id)
            if inc is None:
                return None
            entry = TimelineUpdate(
                id=f"upd-{uuid4().hex[:8]}",
                incident_id=incident_id,
                author=author,
                status=inc.status,
                message=description,
                created_at=_now_iso(),
            )
            session.add(entry)
            session.commit()
        return entry

    async def subscribe_updates(
        self, incident_id: str
    ) -> AsyncIterator[TimelineUpdate]:
        queue: asyncio.Queue[TimelineUpdate] = asyncio.Queue()
        subs = self._subscribers.setdefault(incident_id, set())
        subs.add(queue)
        try:
            while True:
                update = await queue.get()
                yield update
        finally:
            subs.discard(queue)

    async def list_services(self) -> ServiceCatalog:
        with self._session() as session:
            services = list(
                session.exec(select(Service).order_by(col(Service.name))).all()
            )
            open_incidents = session.exec(
                select(Incident).where(col(Incident.status) != IncidentStatus.RESOLVED)
            ).all()
            open_counts: dict[str, int] = {}
            for inc in open_incidents:
                open_counts[inc.service_id] = open_counts.get(inc.service_id, 0) + 1
            return ServiceCatalog(
                services=services, open_incidents_by_service=open_counts
            )

    async def create_service(self, form: CreateServiceForm) -> Service:
        with self._session() as session:
            svc_id = f"svc-{form.slug}"
            if session.get(Service, svc_id) is not None:
                raise ValueError(f"Service slug '{form.slug}' already exists")
            svc = Service(
                id=svc_id,
                slug=form.slug,
                name=form.name.strip(),
                tier=form.tier,
                owner_team=form.owner_team.strip(),
                health=ServiceHealth.OPERATIONAL,
                uptime_30d=100.0,
                runbook_url=form.runbook_url.strip(),
                history_30d=_history(),
            )
            session.add(svc)
            session.commit()
            return svc

    async def set_service_health(
        self, service_id: str, health: ServiceHealth
    ) -> Service | None:
        with self._session() as session:
            svc = session.get(Service, service_id)
            if svc is None:
                return None
            svc.health = health
            session.add(svc)
            session.commit()
            return svc

    async def status_page(self) -> StatusPage:
        with self._session() as session:
            services = list(
                session.exec(select(Service).order_by(col(Service.name))).all()
            )
            active = list(
                session.exec(
                    select(Incident)
                    .where(
                        col(Incident.customer_facing) == True,  # noqa: E712
                        col(Incident.status) != IncidentStatus.RESOLVED,
                    )
                    .order_by(col(Incident.created_at).desc())
                ).all()
            )

        if any(s.health == ServiceHealth.MAJOR_OUTAGE for s in services):
            overall = ServiceHealth.MAJOR_OUTAGE
        elif any(s.health == ServiceHealth.DEGRADED for s in services):
            overall = ServiceHealth.DEGRADED
        else:
            overall = ServiceHealth.OPERATIONAL

        return StatusPage(
            overall_health=overall,
            services=services,
            active_incidents=active,
            generated_at=_now_iso(),
        )

    async def open_sla_breaches(self) -> list[Incident]:
        """Return open SEV1/SEV2 incidents that need SLA escalation."""
        with self._session() as session:
            return list(
                session.exec(
                    select(Incident).where(
                        col(Incident.status).in_(
                            [IncidentStatus.INVESTIGATING, IncidentStatus.IDENTIFIED]
                        ),
                        col(Incident.severity).in_([Severity.SEV1, Severity.SEV2]),
                    )
                ).all()
            )


store = IncidentStore()
