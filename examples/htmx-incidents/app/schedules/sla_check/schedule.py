"""Vercel Cron schedule checking SEV1/SEV2 acknowledgement SLAs every 15 minutes."""

from __future__ import annotations

import logging

from store import store

from chano import ScheduleConfig

schedule = ScheduleConfig(cron="*/15 * * * *", timezone="UTC", name="pulse-sla-check")

log = logging.getLogger("pulse.schedule.sla_check")


async def RUN() -> None:
    breaches = await store.open_sla_breaches()
    if not breaches:
        log.info("SLA check passed: no active SEV1/SEV2 incidents")
        return
    for inc in breaches:
        log.warning(
            "SLA escalation check: %s (%s, %s) commander=%s",
            inc.key,
            inc.severity.upper(),
            inc.status,
            inc.commander,
        )
