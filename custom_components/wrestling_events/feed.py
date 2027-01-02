"""Validation of Wrestling Tracker event feeds, format v1 (JSON).

The format is documented in docs/FEED_FORMAT.md. A feed is a whole snapshot:
it is validated before it replaces anything. Problems with the feed itself
(not JSON, unknown version, duplicate event ids, too large) reject the whole
snapshot and the last good one is kept. A problem with one event (bad date,
incoherent offset, markup) skips that event only; its previous version, if
any, is kept.

Nothing is inferred: a missing field is unknown. There is no field for
results, recaps or artwork in v1.

Pure Python (no Home Assistant imports).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
import json
import re
from typing import Any
from urllib.parse import urlsplit

from .localtime import parse_offset_datetime, zone

FEED_VERSION = 1
MAX_EVENTS = 1000
MAX_NAME = 200
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_:-]{1,99}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u2060\ufeff\u00ad]")
STATUSES = ("scheduled", "postponed", "cancelled", "rescheduled")
KINDS = ("weekly", "tour", "special")
_TOP_FIELDS = {"feed_version", "feed_id", "updated_at", "events"}
_REQUIRED = {
    "id",
    "promotion_key",
    "name",
    "venue_date",
    "start",
    "timezone",
    "status",
    "source_url",
}
_EVENT_FIELDS = _REQUIRED | {
    "end",
    "doors_time",
    "broadcast_start",
    "broadcast_source",
    "broadcast_country",
    "kind",
    "ticket_url",
    "watch_url",
    "venue",
    "city",
    "country",
    "retrieved_at",
    "announced_matches",
}


class FeedError(ValueError):
    """The snapshot is unusable as a whole."""


@dataclass(slots=True)
class FeedEvent:
    """One validated event."""

    id: str
    promotion_key: str
    name: str
    venue_date: date
    start: datetime | None
    timezone: str | None
    status: str
    source_url: str | None
    end: datetime | None = None
    doors: datetime | None = None
    broadcast_start: datetime | None = None
    broadcast_source: str | None = None
    broadcast_country: str | None = None
    kind: str | None = None
    ticket_url: str | None = None
    watch_url: str | None = None
    venue: str | None = None
    city: str | None = None
    country: str | None = None
    matches: list[tuple[str | None, list[str]]] = field(default_factory=list)


@dataclass(slots=True)
class FeedSnapshot:
    """A validated feed."""

    feed_id: str
    updated_at: datetime
    events: list[FeedEvent]
    # Ids of events skipped because they were invalid (their old version stays).
    invalid_ids: set[str] = field(default_factory=set)
    # Human-readable problems with skipped events (no URLs or secrets).
    problems: list[str] = field(default_factory=list)


class _EventError(ValueError):
    pass


def clean_text(value: Any, limit: int, where: str, *, required: bool = False) -> str | None:
    """Plain text: no control characters, no markup, whitespace collapsed."""
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise _EventError(f"{where} must be text")
    text = re.sub(r"\s+", " ", _CONTROL_RE.sub("", value)).strip()
    if not text:
        if required:
            raise _EventError(f"{where} is empty")
        return None
    if len(text) > limit:
        raise _EventError(f"{where} is longer than {limit} characters")
    if "<" in text or ">" in text:
        raise _EventError(f"{where} contains markup")
    return text


def public_url(value: Any, where: str) -> str | None:
    """A public https URL without credentials, or None."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 2048:
        raise _EventError(f"{where} is not a URL")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as err:
        raise _EventError(f"{where} is not a URL") from err
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise _EventError(f"{where} must be a public https URL without credentials")
    if port not in (None, 443):
        raise _EventError(f"{where} must use the standard https port")
    return value


def _instant(value: Any, where: str) -> datetime | None:
    if value is None:
        return None
    parsed = parse_offset_datetime(value)
    if parsed is None:
        raise _EventError(f"{where} must be an ISO date-time with an offset")
    return parsed


def _event(raw: Any) -> FeedEvent:
    if not isinstance(raw, dict):
        raise _EventError("event is not an object")
    if unknown := set(raw) - _EVENT_FIELDS:
        raise _EventError(f"unknown fields {sorted(unknown)}")
    if missing := _REQUIRED - set(raw):
        raise _EventError(f"missing fields {sorted(missing)}")
    key = raw["promotion_key"]
    if not isinstance(key, str) or not _KEY_RE.match(key):
        raise _EventError("invalid promotion_key")
    name = clean_text(raw["name"], MAX_NAME, "name", required=True)
    assert name is not None
    day_text = raw["venue_date"]
    if not isinstance(day_text, str) or not _DATE_RE.match(day_text):
        raise _EventError("venue_date must be YYYY-MM-DD")
    try:
        day = date.fromisoformat(day_text)
    except ValueError as err:
        raise _EventError("venue_date is not a date") from err
    zone_name = raw["timezone"]
    if zone_name is not None and zone(zone_name) is None:
        raise _EventError("timezone is not a known IANA zone")
    start = _instant(raw["start"], "start")
    if start is not None:
        tz = zone(zone_name)
        if tz is None:
            raise _EventError("a timed event needs its venue timezone")
        posted = datetime.fromisoformat(raw["start"])
        local = start.astimezone(tz)
        if local.date() != day:
            raise _EventError("start is not on venue_date in the venue timezone")
        offset = posted.utcoffset()
        if offset and offset != local.utcoffset():
            raise _EventError("start offset does not match the venue timezone on that date")
    end = _instant(raw.get("end"), "end")
    if end is not None and (start is None or end <= start):
        raise _EventError("end must be after start")
    doors = _instant(raw.get("doors_time"), "doors_time")
    if doors is not None and start is not None and doors > start:
        raise _EventError("doors_time is after the bell time")
    broadcast = _instant(raw.get("broadcast_start"), "broadcast_start")
    broadcast_source = public_url(raw.get("broadcast_source"), "broadcast_source")
    if broadcast is not None and broadcast_source is None:
        raise _EventError("broadcast_start needs a broadcast_source")
    status = raw["status"]
    if status not in STATUSES:
        raise _EventError("unknown status")
    kind = raw.get("kind")
    if kind is not None and kind not in KINDS:
        raise _EventError("unknown kind")
    if raw.get("retrieved_at") is not None:
        _instant(raw["retrieved_at"], "retrieved_at")
    matches: list[tuple[str | None, list[str]]] = []
    items = raw.get("announced_matches") or []
    if not isinstance(items, list) or len(items) > 30:
        raise _EventError("announced_matches must be a list of at most 30 matches")
    for index, item in enumerate(items):
        if not isinstance(item, dict) or set(item) - {"title", "participants"}:
            raise _EventError(f"announced_matches[{index}] is invalid")
        people = item.get("participants")
        if not isinstance(people, list) or not 2 <= len(people) <= 30:
            raise _EventError(f"announced_matches[{index}] needs 2 to 30 participants")
        names = [
            clean_text(person, 120, f"announced_matches[{index}]", required=True) or ""
            for person in people
        ]
        matches.append((clean_text(item.get("title"), 200, "match title"), names))
    return FeedEvent(
        id=raw["id"],
        promotion_key=key,
        name=name,
        venue_date=day,
        start=start,
        timezone=zone_name,
        status=status,
        source_url=public_url(raw["source_url"], "source_url"),
        end=end,
        doors=doors,
        broadcast_start=broadcast,
        broadcast_source=broadcast_source,
        broadcast_country=clean_text(raw.get("broadcast_country"), 80, "broadcast_country"),
        kind=kind,
        ticket_url=public_url(raw.get("ticket_url"), "ticket_url"),
        watch_url=public_url(raw.get("watch_url"), "watch_url"),
        venue=clean_text(raw.get("venue"), 200, "venue"),
        city=clean_text(raw.get("city"), 150, "city"),
        country=clean_text(raw.get("country"), 100, "country"),
        matches=matches,
    )


def parse_feed(body: bytes | str, *, max_events: int = MAX_EVENTS) -> FeedSnapshot:
    """Validate a feed v1 document. Raises FeedError for an unusable snapshot."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError) as err:
        raise FeedError("the feed is not valid JSON") from err
    if not isinstance(data, dict):
        raise FeedError("the feed is not a JSON object")
    if data.get("feed_version") != FEED_VERSION:
        raise FeedError(f"unsupported feed_version {data.get('feed_version')!r}")
    if unknown := set(data) - _TOP_FIELDS:
        raise FeedError(f"unknown top-level fields {sorted(unknown)}")
    feed_id = data.get("feed_id")
    if not isinstance(feed_id, str) or not _KEY_RE.match(feed_id):
        raise FeedError("invalid feed_id")
    updated = parse_offset_datetime(data.get("updated_at"))
    if updated is None:
        raise FeedError("updated_at must be an ISO date-time with an offset")
    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        raise FeedError("events must be a list")
    if len(raw_events) > max_events:
        raise FeedError(f"the feed has more than {max_events} events")
    seen: set[str] = set()
    for raw in raw_events:
        event_id = raw.get("id") if isinstance(raw, dict) else None
        if isinstance(event_id, str):
            if event_id in seen:
                raise FeedError("duplicate event ids in the feed")
            seen.add(event_id)
    snapshot = FeedSnapshot(feed_id=feed_id, updated_at=updated.astimezone(UTC), events=[])
    for index, raw in enumerate(raw_events):
        event_id = raw.get("id") if isinstance(raw, dict) else None
        if not isinstance(event_id, str) or not _ID_RE.match(event_id):
            snapshot.problems.append(f"events[{index}]: invalid or missing id")
            continue
        try:
            snapshot.events.append(_event(raw))
        except _EventError as err:
            snapshot.invalid_ids.add(event_id)
            snapshot.problems.append(f"{event_id}: {err}")
    return snapshot
