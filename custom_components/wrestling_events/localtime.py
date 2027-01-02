"""Venue wall-clock times to UTC, refusing to guess around DST changes.

Pure Python (no Home Assistant imports).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class LocalTimeError(ValueError):
    """A wall-clock time that cannot be converted without a guess."""

    def __init__(self, reason: str) -> None:
        """reason: unknown_zone, nonexistent or ambiguous."""
        super().__init__(reason)
        self.reason = reason


def zone(name: str | None) -> ZoneInfo | None:
    """An IANA zone, or None when the name is empty or unknown."""
    if not name or not isinstance(name, str) or len(name) > 80:
        return None
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return None


def local_to_utc(day: date, clock: time, zone_name: str, fold: int | None = None) -> datetime:
    """Convert a venue date and time in an IANA zone to UTC.

    A time skipped by a DST change raises ``nonexistent``. A time that happens
    twice raises ``ambiguous`` unless ``fold`` says which one (0: the first,
    1: the second). Nothing is picked silently.
    """
    tz = zone(zone_name)
    if tz is None:
        raise LocalTimeError("unknown_zone")
    naive = datetime.combine(day, clock.replace(tzinfo=None))
    first = naive.replace(tzinfo=tz, fold=0)
    second = naive.replace(tzinfo=tz, fold=1)
    if first.utcoffset() == second.utcoffset():
        return first.astimezone(UTC)

    def round_trips(value: datetime) -> bool:
        return value.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == naive

    if not (round_trips(first) and round_trips(second)):
        raise LocalTimeError("nonexistent")
    if fold not in (0, 1):
        raise LocalTimeError("ambiguous")
    return (second if fold else first).astimezone(UTC)


def parse_offset_datetime(value: object) -> datetime | None:
    """An ISO 8601 date-time with an explicit offset, as UTC; else None."""
    if not isinstance(value, str) or "T" not in value or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)
