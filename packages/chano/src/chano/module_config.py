from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from chano._durations import (
    _DAY,
    _SECOND,
    _ZERO,
    _integral_duration,
    _positive_interval,
    _SettingError,
)
from chano._store import normalize_dist_name


@dataclass(frozen=True, init=False)
class _FunctionSettings:
    max_duration: timedelta | None
    memory: int | None
    regions: tuple[str, ...] | None

    def __init__(
        self,
        max_duration: int | timedelta | None = None,
        memory: int | None = None,
        regions: Sequence[str] | None = None,
    ) -> None:
        if max_duration is not None:
            max_duration = _integral_duration(
                max_duration, "max_duration", minimum=_SECOND
            )
        if memory is not None and (type(memory) is not int or memory <= 0):
            raise _SettingError("invalid `memory`: expected a positive integer")
        if regions is not None and (
            isinstance(regions, (str, bytes, bytearray))
            or not isinstance(regions, Sequence)
            or not regions
            or not all(isinstance(region, str) and region.strip() for region in regions)
        ):
            raise _SettingError(
                "invalid `regions`: expected a non-empty sequence of region names"
            )
        object.__setattr__(self, "max_duration", max_duration)
        object.__setattr__(self, "memory", memory)
        object.__setattr__(
            self, "regions", tuple(regions) if regions is not None else None
        )


def _includes(include: Sequence[str]) -> tuple[str, ...]:
    if isinstance(include, (str, bytes, bytearray)) or not isinstance(
        include, Sequence
    ):
        raise _SettingError("invalid `include`: expected a sequence of strings")
    names: list[str] = []
    for item in include:
        if not isinstance(item, str) or not item.strip():
            raise _SettingError(
                f"invalid `include` entry {item!r}: expected a non-empty string"
            )
        names.append(normalize_dist_name(item.strip()))
    return tuple(dict.fromkeys(names))


@dataclass(frozen=True, kw_only=True)
class Prerender:
    """Render a static GET response at build time."""


@dataclass(frozen=True, init=False)
class Revalidate:
    """Cache a GET response and revalidate it after an interval in seconds."""

    after: timedelta
    bypass_token: str | None

    def __init__(
        self, *, after: float | timedelta, bypass_token: str | None = None
    ) -> None:
        if bypass_token is not None and (
            not isinstance(bypass_token, str) or not bypass_token.strip()
        ):
            raise _SettingError("invalid `bypass_token`: expected a non-empty string")
        object.__setattr__(self, "after", _positive_interval(after, "after"))
        object.__setattr__(self, "bypass_token", bypass_token)


@dataclass(frozen=True, init=False)
class RouteConfig(_FunctionSettings):
    """Settings exported as `route` beside the HTTP handlers in route.py."""

    include: tuple[str, ...]
    isolate: bool
    cache: Prerender | Revalidate | None

    def __init__(
        self,
        *,
        max_duration: int | timedelta | None = None,
        memory: int | None = None,
        regions: Sequence[str] | None = None,
        include: Sequence[str] = (),
        isolate: bool = False,
        cache: Prerender | Revalidate | None = None,
    ) -> None:
        super().__init__(max_duration, memory, regions)
        if not isinstance(isolate, bool):
            raise _SettingError("invalid `isolate`: expected a bool")
        if cache is not None and not isinstance(cache, (Prerender, Revalidate)):
            raise _SettingError(
                "invalid `cache`: expected Prerender, Revalidate, or None"
            )
        object.__setattr__(self, "include", _includes(include))
        object.__setattr__(self, "isolate", isolate)
        object.__setattr__(self, "cache", cache)


VQS_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
# Vercel static schedule names: 1-256 chars, ASCII alnum start, only [A-Za-z0-9._-].
SCHEDULE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,255}$")
_CRON_TOKEN_RE = re.compile(r"^[0-9*,/-]+$")
_CRON_FIELD_BOUNDS: tuple[tuple[str, int, int], ...] = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day-of-month", 1, 31),
    ("month", 1, 12),
    ("day-of-week", 0, 7),
)


def _validate_queue_topic(topic: object) -> str:
    """Validate a Vercel Queues topic name or wildcard pattern."""
    if not isinstance(topic, str) or not topic.strip():
        raise _SettingError(
            f"invalid `topic`: expected a non-empty string, got {topic!r}"
        )
    cleaned = topic.strip()
    if cleaned != "*":
        prefix = cleaned.removesuffix("*")
        if not prefix or not VQS_NAME_PATTERN.fullmatch(prefix):
            raise _SettingError(
                f"invalid `topic`: {cleaned!r} must contain only "
                "ASCII letters, digits, '_' and '-' (optionally ending with '*')"
            )
    return cleaned


def _validate_cron_field(field: str, label: str, minimum: int, maximum: int) -> None:
    if not field or not _CRON_TOKEN_RE.fullmatch(field):
        raise _SettingError(f"invalid `cron`: invalid {label} field {field!r}")
    for item in field.split(","):
        if not item:
            raise _SettingError(
                f"invalid `cron`: empty item in {label} field {field!r}"
            )
        if "/" in item:
            parts = item.split("/")
            if len(parts) != 2 or not parts[0] or not parts[1].isdigit():
                raise _SettingError(
                    f"invalid `cron`: invalid step in {label} field {item!r}"
                )
            base, step_str = parts
            step = int(step_str)
            if step < 1:
                raise _SettingError(
                    f"invalid `cron`: step must be >= 1 in {label} field {item!r}"
                )
        else:
            base = item

        if base == "*":
            continue
        if "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise _SettingError(
                    f"invalid `cron`: invalid range in {label} field {item!r}"
                )
            start, end = int(bounds[0]), int(bounds[1])
            if start < minimum or end > maximum or start > end:
                raise _SettingError(
                    f"invalid `cron`: {label} range {base!r} out of "
                    f"bounds ({minimum}-{maximum})"
                )
        elif base.isdigit():
            value = int(base)
            if value < minimum or value > maximum:
                raise _SettingError(
                    f"invalid `cron`: {label} value {value} out of "
                    f"bounds ({minimum}-{maximum})"
                )
        else:
            raise _SettingError(f"invalid `cron`: invalid {label} token {item!r}")


def _validate_cron(cron: object) -> str:
    """Validate a 5-field Vercel cron expression (syntax, ranges, and DOM/DOW)."""
    if not isinstance(cron, str) or not cron.strip():
        raise _SettingError(
            f"invalid `cron`: expected a 5-field cron expression, got {cron!r}"
        )
    fields = cron.split()
    if len(fields) != 5:
        raise _SettingError(
            f"invalid `cron`: expected a 5-field cron expression, got {cron!r}"
        )
    for field, (label, minimum, maximum) in zip(
        fields, _CRON_FIELD_BOUNDS, strict=True
    ):
        _validate_cron_field(field, label, minimum, maximum)
    # Vercel rejects cron expressions that constrain both day-of-month and day-of-week.
    if fields[2] != "*" and fields[4] != "*":
        raise _SettingError(
            f"invalid `cron`: cron expression cannot constrain both "
            f"day-of-month ({fields[2]!r}) and day-of-week ({fields[4]!r})"
        )
    return " ".join(fields)


def _validate_timezone(timezone: object) -> str:
    """Validate an IANA timezone name."""
    if not isinstance(timezone, str) or not timezone.strip():
        raise _SettingError(
            f"invalid `timezone`: expected a non-empty IANA timezone "
            f"string, got {timezone!r}"
        )
    tz = timezone.strip()
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise _SettingError(
            f"invalid `timezone`: unknown IANA timezone {tz!r}"
        ) from exc
    return tz


def _validate_schedule_name(name: object) -> str:
    """Validate a Vercel static schedule identifier (1-256 chars, alnum start,
    only ``[A-Za-z0-9._-]``)."""
    if not isinstance(name, str) or not SCHEDULE_NAME_RE.fullmatch(name):
        raise _SettingError(
            f"invalid schedule name {name!r}: must be 1-256 characters, "
            "start with an ASCII letter or digit, and contain only ASCII letters, "
            "digits, '.', '_', and '-'"
        )
    return name


@dataclass(frozen=True, init=False)
class QueueConfig(_FunctionSettings):
    """Settings exported as `queue` beside CONSUME in queue.py."""

    include: tuple[str, ...]
    topic: str
    consumer: str
    retry_after: timedelta | None
    initial_delay: timedelta | None
    max_concurrency: int | None

    def __init__(
        self,
        *,
        topic: str,
        consumer: str = "default",
        retry_after: int | timedelta | None = None,
        initial_delay: int | timedelta | None = None,
        max_concurrency: int | None = None,
        max_duration: int | timedelta | None = None,
        memory: int | None = None,
        regions: Sequence[str] | None = None,
        include: Sequence[str] = (),
    ) -> None:
        super().__init__(max_duration, memory, regions)
        topic = _validate_queue_topic(topic)
        if not isinstance(consumer, str) or not consumer.strip():
            raise _SettingError("invalid `consumer`: expected a non-empty string")
        if max_concurrency is not None and (
            type(max_concurrency) is not int or max_concurrency < 1
        ):
            raise _SettingError(
                "invalid `max_concurrency`: expected a positive integer"
            )
        if retry_after is not None:
            retry_after = _integral_duration(
                retry_after, "retry_after", minimum=_SECOND, maximum=_DAY
            )
        if initial_delay is not None:
            initial_delay = _integral_duration(
                initial_delay, "initial_delay", minimum=_ZERO, maximum=_DAY
            )
        object.__setattr__(self, "include", _includes(include))
        object.__setattr__(self, "topic", topic)
        object.__setattr__(self, "consumer", consumer.strip())
        object.__setattr__(self, "retry_after", retry_after)
        object.__setattr__(self, "initial_delay", initial_delay)
        object.__setattr__(self, "max_concurrency", max_concurrency)


@dataclass(frozen=True, init=False)
class ScheduleConfig(_FunctionSettings):
    """Settings exported as `schedule` beside RUN in schedule.py."""

    include: tuple[str, ...]
    cron: str
    timezone: str | None
    name: str | None

    def __init__(
        self,
        *,
        cron: str,
        timezone: str | None = None,
        name: str | None = None,
        max_duration: int | timedelta | None = None,
        memory: int | None = None,
        regions: Sequence[str] | None = None,
        include: Sequence[str] = (),
    ) -> None:
        super().__init__(max_duration, memory, regions)
        object.__setattr__(self, "include", _includes(include))
        object.__setattr__(self, "cron", _validate_cron(cron))
        object.__setattr__(
            self,
            "timezone",
            _validate_timezone(timezone) if timezone is not None else None,
        )
        object.__setattr__(
            self, "name", _validate_schedule_name(name) if name is not None else None
        )
