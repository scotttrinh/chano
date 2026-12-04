from __future__ import annotations

import math
from datetime import timedelta

from chano._errors import ProjectError

_SECOND = timedelta(seconds=1)
_MILLISECOND = timedelta(milliseconds=1)
_ZERO = timedelta()
_DAY = timedelta(days=1)


class _SettingError(ProjectError):
    """An invalid author setting, annotated with its source file on import."""


def _duration(
    value: int | float | timedelta, field: str, *, unit: timedelta = _SECOND
) -> timedelta:
    if isinstance(value, timedelta):
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _SettingError(f"invalid `{field}`: expected a number or timedelta")
    if isinstance(value, float) and not math.isfinite(value):
        raise _SettingError(f"invalid `{field}`: expected a finite duration")
    try:
        return (
            timedelta(seconds=value)
            if unit == _SECOND
            else timedelta(milliseconds=value)
        )
    except OverflowError as exc:
        raise _SettingError(f"invalid `{field}`: duration out of range") from exc


def _whole_units(value: timedelta, field: str, *, unit: timedelta = _SECOND) -> int:
    amount, remainder = divmod(value, unit)
    if remainder:
        name = "seconds" if unit == _SECOND else "milliseconds"
        raise _SettingError(f"invalid `{field}`: expected whole {name}")
    return amount


def _integral_duration(
    value: int | timedelta,
    field: str,
    *,
    unit: timedelta = _SECOND,
    minimum: timedelta | None = None,
    maximum: timedelta | None = None,
) -> timedelta:
    if isinstance(value, bool) or not isinstance(value, (int, timedelta)):
        raise _SettingError(f"invalid `{field}`: expected an integer or timedelta")
    duration = _duration(value, field, unit=unit)
    _whole_units(duration, field, unit=unit)
    if minimum is not None and duration < minimum:
        raise _SettingError(f"invalid `{field}`: duration must be at least {minimum}")
    if maximum is not None and duration > maximum:
        raise _SettingError(f"invalid `{field}`: duration must be at most {maximum}")
    return duration


def _positive_interval(value: float | timedelta, field: str) -> timedelta:
    duration = _duration(value, field)
    if duration <= _ZERO:
        raise _SettingError(f"invalid `{field}`: expected a positive duration")
    return duration
