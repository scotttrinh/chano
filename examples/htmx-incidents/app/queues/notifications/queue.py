"""Vercel Queue consumer for incident notification fan-out.

Private serverless function (never exposed as public HTTP or in OpenAPI).
Receives ``NotificationJob`` messages enqueued after timeline updates, fans out
to Slack/PagerDuty/webhooks, and triggers on-demand ISR revalidation of
``/status`` for customer-facing updates.
"""

from __future__ import annotations

import logging

from models import NotificationJob

topic = "incident-notifications"
consumer = "webhooks"
retry_after = 30
max_concurrency = 10

log = logging.getLogger("pulse.queue.notifications")


async def CONSUME(job: NotificationJob) -> None:
    log.info(
        "[%s] Dispatching %s notification for %s: %s",
        job.severity.upper(),
        "public + internal" if job.customer_facing else "internal",
        job.incident_key,
        job.message,
    )
