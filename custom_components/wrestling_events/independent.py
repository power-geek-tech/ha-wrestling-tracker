"""Independent and custom events as Shows: manual entries, feeds, calendars.

Every source keeps only what it states. Date-only events have no start;
the venue date is kept; a doors time is never used as the bell time; there
are no results, images or guessed kinds (the default kind is ``special``).

Event ids are namespaced so they can never collide with TheSportsDB's
numeric ids: ``manual:<promotion>:<uuid>``, ``json:<promotion>:<feed id>:<id>``,
``ics:<promotion>:<hash of UID and RECURRENCE-ID>`` and
``calendar:<promotion>:<hash>``.

Pure Python (no Home Assistant imports).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
import hashlib
import re
from typing import Any
from urllib.parse import urlsplit

from .const import (
    KIND_SPECIAL,
    KINDS,
    PROVIDER_CALENDAR,
    PROVIDER_ICS,
    PROVIDER_JSON,
    PROVIDER_MANUAL,
)
from .feed import FeedEvent, public_url
from .ics import IcsEvent
from .localtime import LocalTimeError, local_to_utc, zone
from .models import MAX_NAME, Show, _clean_multiline

MANUAL_STATUSES = ("scheduled", "postponed", "cancelled")
_TIME_RE = re.compile(r"^(\d{2}):(\d{2})(?::(\d{2}))?$")


def stable_hash(*parts: str) -> str:
    """A short, stable identifier for source-provided ids of any shape."""
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:20]


def _safe_url(value: Any) -> str | None:
    try:
        return public_url(value, "url")
    except ValueError:
        return None


def _host(url: str | None) -> str | None:
    return urlsplit(url).hostname if url else None


def card_from_matches(matches: list[tuple[str | None, list[str]]]) -> str:
    """Structured announced matches as card text that parse_card reads back."""
    blocks = []
    for title, participants in matches:
        line = " vs. ".join(name.replace(" vs. ", " / ") for name in participants)
        blocks.append(f"{title}\n{line}" if title else line)
    return "\n\n".join(blocks)


def _base(
    *,
    show_id: str,
    promotion: str,
    name: str,
    day: date,
    start: datetime | None,
    provider: str,
    status: str | None = None,
    kind: str | None = None,
) -> Show:
    return Show(
        id=show_id,
        promotion=promotion,
        name=re.sub(r"\s+", " ", name).strip()[:MAX_NAME],
        kind=kind if kind in KINDS else KIND_SPECIAL,
        series=None,
        start=start,
        date=day,
        local_date=day,
        venue=None,
        city=None,
        country=None,
        card="",
        thumb=None,
        poster=None,
        square=None,
        fanart=None,
        banner=None,
        promotion_logo=None,
        postponed=status == "postponed",
        status=None,
        source_provider=provider,
        event_status=status or "scheduled",
    )


# --- JSON feed ---------------------------------------------------------------


def show_from_feed(event: FeedEvent, promotion: str, feed_id: str) -> Show:
    """A validated feed v1 event as a Show."""
    show = _base(
        show_id=f"json:{promotion}:{feed_id}:{event.id}",
        promotion=promotion,
        name=event.name,
        day=event.venue_date,
        start=event.start,
        provider=PROVIDER_JSON,
        status=event.status,
        kind=event.kind,
    )
    show.venue, show.city, show.country = event.venue, event.city, event.country
    show.card = _clean_multiline(card_from_matches(event.matches))
    show.source_url = event.source_url
    show.time_zone = event.timezone
    show.doors = event.doors
    show.explicit_end = event.end
    show.ticket_url = event.ticket_url
    show.watch_url = event.watch_url
    show.watch_provider = _host(event.watch_url)
    if event.broadcast_start and event.broadcast_source:
        show.broadcast_start = event.broadcast_start
        show.broadcast_source = event.broadcast_source
        show.broadcast_country = event.broadcast_country
    return show


# --- ICS feed ------------------------------------------------------------------


def ics_show_id(promotion: str, uid: str, recurrence_id: str | None) -> str:
    """Stable id of an ICS occurrence."""
    return f"ics:{promotion}:{stable_hash(uid, recurrence_id or '')}"


def show_from_ics(event: IcsEvent, promotion: str, time_zone: str | None) -> Show:
    """An ICS occurrence as a Show."""
    status = "cancelled" if event.status == "CANCELLED" else "scheduled"
    start = event.start.instant
    show = _base(
        show_id=ics_show_id(promotion, event.uid, event.recurrence_id),
        promotion=promotion,
        name=event.summary,
        day=event.start.day,
        start=start,
        provider=PROVIDER_ICS,
        status=status,
    )
    show.venue = event.location
    show.source_url = _safe_url(event.url)
    show.time_zone = time_zone if zone(time_zone) else None
    if start and event.end and event.end.instant and event.end.instant > start:
        show.explicit_end = event.end.instant
    return show


# --- Home Assistant calendar ---------------------------------------------------


@dataclass(slots=True)
class CalendarItem:
    """What is read from a CalendarEvent of another integration."""

    start: date | datetime
    end: date | datetime | None
    summary: str
    location: str | None
    uid: str | None
    recurrence_id: str | None


def show_from_calendar(item: CalendarItem, promotion: str, time_zone: str | None) -> Show | None:
    """An event of a Home Assistant calendar as a Show (read-only import)."""
    if not item.summary.strip():
        return None
    tz = zone(time_zone)
    begin = item.start
    if isinstance(begin, datetime):
        if begin.tzinfo is None:
            if tz is None:
                return None
            begin = begin.replace(tzinfo=tz)
        start: datetime | None = begin.astimezone(UTC)
        day = begin.astimezone(tz).date() if tz else begin.date()
    else:
        start, day = None, begin
    identity = item.uid or f"{item.summary}|{begin.isoformat()}"
    show = _base(
        show_id=f"calendar:{promotion}:{stable_hash(identity, item.recurrence_id or '')}",
        promotion=promotion,
        name=item.summary,
        day=day,
        start=start,
        provider=PROVIDER_CALENDAR,
    )
    show.venue = (item.location or "").strip()[:300] or None
    show.time_zone = time_zone if tz else None
    if start and isinstance(item.end, datetime):
        end = item.end if item.end.tzinfo else item.end.replace(tzinfo=tz)
        if end.astimezone(UTC) > start:
            show.explicit_end = end.astimezone(UTC)
    return show


# --- manual events -------------------------------------------------------------


def parse_clock(value: Any) -> time | None:
    """HH:MM or HH:MM:SS, else None."""
    if not isinstance(value, str) or not (match := _TIME_RE.match(value.strip())):
        return None
    hour, minute, second = (int(part) if part else 0 for part in match.groups())
    if hour > 23 or minute > 59 or second > 59:
        return None
    return time(hour, minute, second)


def manual_times(
    data: dict[str, Any],
) -> tuple[datetime | None, datetime | None, datetime | None]:
    """Bell, doors and end (UTC) of a manual event; raises LocalTimeError."""
    day = date.fromisoformat(data["venue_date"])
    zone_name = data.get("timezone")
    bell = parse_clock(data.get("start_time"))
    fold = data.get("fold")
    start = local_to_utc(day, bell, zone_name, fold) if bell and zone_name else None
    doors = end = None
    if (clock := parse_clock(data.get("doors_time"))) and zone_name:
        doors = local_to_utc(day, clock, zone_name, fold)
    if (clock := parse_clock(data.get("end_time"))) and zone_name and start:
        end = local_to_utc(day, clock, zone_name, fold)
        if end <= start:  # Ends after midnight.
            end = local_to_utc(date.fromordinal(day.toordinal() + 1), clock, zone_name, fold)
    return start, doors, end


def show_from_manual(data: dict[str, Any], promotion: str) -> Show | None:
    """A manual event (stored in the promotion's subentry) as a Show."""
    try:
        day = date.fromisoformat(str(data["venue_date"]))
        event_id = str(data["id"])
        name = str(data["name"]).strip()
    except KeyError, TypeError, ValueError:
        return None
    if not name or not re.fullmatch(r"[a-f0-9]{32}", event_id):
        return None
    try:
        start, doors, end = manual_times(data)
    except LocalTimeError, ValueError:
        # Stored times are validated on entry; a later zone rule change that
        # makes one impossible leaves the event date-only instead of guessing.
        start = doors = end = None
    status = data.get("status") if data.get("status") in MANUAL_STATUSES else "scheduled"
    show = _base(
        show_id=f"manual:{promotion}:{event_id}",
        promotion=promotion,
        name=name,
        day=day,
        start=start,
        provider=PROVIDER_MANUAL,
        status=status,
        kind=data.get("kind"),
    )
    show.venue = _short(data.get("venue"), 200)
    show.city = _short(data.get("city"), 150)
    show.country = _short(data.get("country"), 100)
    show.card = _clean_multiline(data.get("card") or "")
    show.time_zone = data.get("timezone") if zone(data.get("timezone")) else None
    show.doors = doors
    show.explicit_end = end
    show.source_url = _safe_url(data.get("source_url"))
    show.ticket_url = _safe_url(data.get("ticket_url"))
    show.watch_url = _safe_url(data.get("watch_url"))
    show.watch_provider = _host(show.watch_url)
    return show


def _short(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    return re.sub(r"\s+", " ", value).strip()[:limit] or None
