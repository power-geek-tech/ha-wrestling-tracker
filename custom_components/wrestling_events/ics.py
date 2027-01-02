"""A small, bounded reader of iCalendar (RFC 5545) event feeds.

Only what a wrestling schedule needs is read from each VEVENT: UID,
RECURRENCE-ID, SUMMARY, DTSTART, DTEND, STATUS, LOCATION and URL.

* ``DTSTART;VALUE=DATE`` is an all-day (date-only) event.
* A UTC (``Z``) time, or a time with an IANA ``TZID``, is converted to UTC.
  A ``TZID`` that is not an IANA zone name (custom VTIMEZONE definitions are
  not interpreted) or a local time made ambiguous or impossible by a DST
  change becomes date-only: the time is unknown rather than guessed.
* A floating time (no zone) uses the promotion's time zone when one is set,
  else the event is date-only.
* Recurring events (RRULE/RDATE) are not expanded: they are skipped and
  counted. A RECURRENCE-ID override is kept as its own occurrence.
* DESCRIPTION is never read: free text is not treated as a match card.
* ``STATUS:CANCELLED`` keeps the event listed as cancelled.

Limits: the caller bounds the bytes; at most ``max_events`` events and
``MAX_LINES`` lines are read. Pure Python (no Home Assistant imports).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
import re

from .localtime import LocalTimeError, local_to_utc, zone

MAX_LINES = 50_000
MAX_EVENTS = 1000
_DATE_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_DATETIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})(Z?)$")


class IcsError(ValueError):
    """The document is not a usable calendar."""


@dataclass(slots=True)
class IcsTime:
    """A parsed DTSTART/DTEND."""

    day: date
    # UTC instant; None when the time is unknown (date-only).
    instant: datetime | None
    all_day: bool


@dataclass(slots=True)
class IcsEvent:
    """One VEVENT occurrence."""

    uid: str
    recurrence_id: str | None
    summary: str
    start: IcsTime
    end: IcsTime | None
    status: str | None
    location: str | None
    url: str | None


@dataclass(slots=True)
class IcsCalendar:
    """The events of a calendar and what was skipped."""

    events: list[IcsEvent] = field(default_factory=list)
    skipped_recurring: int = 0
    skipped_invalid: int = 0
    time_unknown: int = 0


def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
        if len(lines) > MAX_LINES:
            raise IcsError("too many lines")
    return lines


def _split(line: str) -> tuple[str, dict[str, str], str] | None:
    """NAME;PARAM=VALUE:VALUE, with quoted parameter values."""
    in_quotes = False
    for index, char in enumerate(line):
        if char == '"':
            in_quotes = not in_quotes
        elif char == ":" and not in_quotes:
            head, value = line[:index], line[index + 1 :]
            break
    else:
        return None
    parts = re.split(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', head)
    name = parts[0].upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        key, _, param = part.partition("=")
        params[key.upper()] = param.strip('"')
    return name, params, value


def _text(value: str, limit: int) -> str:
    text = (
        value.replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _time(value: str, params: dict[str, str], default_zone: str | None) -> tuple[IcsTime, bool]:
    """Returns the time and whether a time was present but had to be dropped."""
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or _DATE_RE.match(value):
        match = _DATE_RE.match(value)
        if not match:
            raise ValueError("bad date")
        return IcsTime(date(*map(int, match.groups())), None, True), False
    match = _DATETIME_RE.match(value)
    if not match:
        raise ValueError("bad date-time")
    year, month, day, hour, minute, second, utc = match.groups()
    local_day = date(int(year), int(month), int(day))
    clock = time(int(hour), int(minute), int(second))
    if utc:
        instant = datetime.combine(local_day, clock, tzinfo=UTC)
        zone_name = params.get("TZID") or default_zone
        tz = zone(zone_name)
        # The venue day is the day in the venue's zone when it is known.
        venue_day = instant.astimezone(tz).date() if tz else local_day
        return IcsTime(venue_day, instant, False), False
    zone_name = params.get("TZID") or default_zone
    if not zone_name or zone(zone_name) is None:
        return IcsTime(local_day, None, True), True
    try:
        return IcsTime(local_day, local_to_utc(local_day, clock, zone_name), False), False
    except LocalTimeError:
        return IcsTime(local_day, None, True), True


def parse_ics(
    body: bytes | str, *, default_zone: str | None = None, max_events: int = MAX_EVENTS
) -> IcsCalendar:
    """Parse a calendar. Raises IcsError when it is not an iCalendar document."""
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    lines = _unfold(text)
    if not any(line.strip().upper() == "BEGIN:VCALENDAR" for line in lines[:20]):
        raise IcsError("not an iCalendar document")
    calendar = IcsCalendar()
    current: dict[str, tuple[dict[str, str], str]] | None = None
    depth = 0
    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VEVENT":
            current, depth = {}, 0
            continue
        if current is None:
            continue
        if upper.startswith("BEGIN:"):
            depth += 1  # VALARM and other nested components: ignored.
            continue
        if upper.startswith("END:") and depth:
            depth -= 1
            continue
        if upper == "END:VEVENT":
            if len(calendar.events) >= max_events:
                raise IcsError(f"the calendar has more than {max_events} events")
            _add_event(calendar, current, default_zone)
            current = None
            continue
        if depth:
            continue
        if parsed := _split(line):
            name, params, value = parsed
            # First occurrence wins; EXDATE and other repeats are not needed.
            current.setdefault(name, (params, value))
    return calendar


def _add_event(
    calendar: IcsCalendar,
    props: dict[str, tuple[dict[str, str], str]],
    default_zone: str | None,
) -> None:
    if "RRULE" in props or "RDATE" in props:
        calendar.skipped_recurring += 1
        return
    uid = _text(props.get("UID", ({}, ""))[1], 255)
    summary = _text(props.get("SUMMARY", ({}, ""))[1], 200)
    if not uid or not summary or "DTSTART" not in props:
        calendar.skipped_invalid += 1
        return
    try:
        start, dropped = _time(props["DTSTART"][1], props["DTSTART"][0], default_zone)
        end = None
        if "DTEND" in props:
            end, _ = _time(props["DTEND"][1], props["DTEND"][0], default_zone)
    except ValueError:
        calendar.skipped_invalid += 1
        return
    if dropped:
        calendar.time_unknown += 1
    recurrence = props.get("RECURRENCE-ID")
    status = props.get("STATUS", ({}, ""))[1].strip().upper() or None
    url = _text(props.get("URL", ({}, ""))[1], 2048) or None
    calendar.events.append(
        IcsEvent(
            uid=uid,
            recurrence_id=recurrence[1].strip()[:64] if recurrence else None,
            summary=summary,
            start=start,
            end=end,
            status=status,
            location=_text(props.get("LOCATION", ({}, ""))[1], 300) or None,
            url=url,
        )
    )
