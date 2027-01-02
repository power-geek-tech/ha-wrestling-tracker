"""Independent and custom event sources: reading, caching and status.

This runs beside TheSportsDB's scanner and never uses its request budget.

* **Manual** events live in the promotion's config subentry: they are not a
  cache, so no refresh, failure or pruning can remove them.
* **ICS** and **JSON** feeds are read as whole snapshots, at most every
  6 hours (``REMOTE_MIN_INTERVAL``), with ETag/Last-Modified, a Retry-After
  honored up to 24 h, and a refresh request debounced to 15 minutes.
* **Home Assistant calendars** of other integrations are read (never
  written) through their calendar entity every 15 minutes.

Each source has its own cache in ``.storage/wrestling_events.<entry>.sources``
and its own status. A failed or invalid read keeps the last good snapshot and
marks it stale; it never touches another source. An event that disappears
from a valid snapshot must be missing twice in a row before it is removed
(the same guard as TheSportsDB's empty answers). A changed source
configuration (another URL or calendar) starts a new cache.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import logging
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CALENDAR_INTERVAL,
    DOMAIN,
    EMPTY_ANSWERS_BEFORE_REMOVAL,
    KEEP_DAYS,
    REMOTE_MIN_INTERVAL,
    REMOTE_REFRESH_DEBOUNCE,
    REMOTE_RETRY_AFTER_ERROR,
    SOURCE_CALENDAR,
    SOURCE_ICS,
    SOURCE_JSON,
    SOURCE_MANUAL,
    SOURCE_STALE_AFTER,
    SOURCE_STATE_INVALID,
    SOURCE_STATE_INVALID_DATA,
    SOURCE_STATE_MANUAL,
    SOURCE_STATE_NO_EVENTS,
    SOURCE_STATE_OK,
    SOURCE_STATE_PENDING,
    SOURCE_STATE_RATE_LIMITED,
    SOURCE_STATE_STALE,
    SOURCE_STATE_UNAVAILABLE,
    SOURCES_TICK,
    STORAGE_VERSION,
)
from .feed import FeedError, parse_feed
from .fetch import FeedFetcher, FetchError, redact_url
from .ics import IcsError, parse_ics
from .independent import (
    CalendarItem,
    ics_show_id,
    show_from_calendar,
    show_from_feed,
    show_from_ics,
    show_from_manual,
)
from .models import Show
from .registry import PromotionInfo, PromotionRegistry

_LOGGER = logging.getLogger(__name__)

SOURCE_TYPES_READ = (SOURCE_ICS, SOURCE_JSON, SOURCE_CALENDAR)
_INVALID_CONFIG_REASONS = {"invalid_url", "forbidden_address", "calendar_missing", "self_calendar"}
MAX_PROBLEMS = 5


class SourceReadError(Exception):
    """A source could not be read; ``reason`` is a stable code."""

    def __init__(self, reason: str, retry_after: float = 0) -> None:
        """Init with the reason."""
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


@dataclass(slots=True)
class Snapshot:
    """What one successful read returned."""

    shows: list[Show]
    # Ids whose event was invalid in this snapshot: their old version stays.
    keep_ids: set[str] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False


@dataclass(slots=True)
class SourceState:
    """Cache and status of one promotion's source."""

    key: str
    source_type: str
    fingerprint: str
    shows: dict[str, Show] = field(default_factory=dict)
    missing: dict[str, int] = field(default_factory=dict)
    last_success: datetime | None = None
    last_attempt: datetime | None = None
    last_error: str | None = None
    retry_until: datetime | None = None
    due_now: bool = False
    etag: str | None = None
    last_modified: str | None = None
    problems: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)

    def to_storage(self) -> dict[str, Any]:
        """Serialize (no URLs: the fingerprint is a hash)."""
        return {
            "source_type": self.source_type,
            "fingerprint": self.fingerprint,
            "shows": {sid: show.to_storage() for sid, show in self.shows.items()},
            "missing": self.missing,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_attempt": self.last_attempt.isoformat() if self.last_attempt else None,
            "last_error": self.last_error,
            "retry_until": self.retry_until.isoformat() if self.retry_until else None,
            "etag": self.etag,
            "last_modified": self.last_modified,
            "problems": self.problems,
            "skipped": self.skipped,
        }

    @classmethod
    def from_storage(cls, key: str, data: dict[str, Any]) -> SourceState | None:
        """Deserialize; None when unusable."""
        try:
            state = cls(key, str(data["source_type"]), str(data["fingerprint"]))
        except KeyError, TypeError:
            return None
        for raw in (data.get("shows") or {}).values():
            if (show := Show.from_storage(raw)) and show.promotion == key:
                state.shows[show.id] = show
        state.missing = {k: int(v) for k, v in (data.get("missing") or {}).items()}
        for name in ("last_success", "last_attempt", "retry_until"):
            value = data.get(name)
            setattr(state, name, dt_util.parse_datetime(value) if isinstance(value, str) else None)
        state.last_error = data.get("last_error")
        state.etag = data.get("etag")
        state.last_modified = data.get("last_modified")
        state.problems = list(data.get("problems") or [])[:MAX_PROBLEMS]
        state.skipped = dict(data.get("skipped") or {})
        return state


def source_fingerprint(info: PromotionInfo) -> str:
    """Identifies a source instance; changes when its target changes."""
    source = info.source
    parts = [
        info.source_type,
        str(source.get("url") or ""),
        str(source.get("entity_id") or ""),
        str(source.get("feed_promotion_key") or ""),
        str(info.time_zone or ""),
    ]
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24]


def own_calendar(hass: HomeAssistant, entity_id: str) -> bool:
    """Whether a calendar belongs to Wrestling Tracker (reading it would loop)."""
    entry = er.async_get(hass).async_get(entity_id)
    return entry is not None and entry.platform == DOMAIN


async def async_read_calendar(
    hass: HomeAssistant, info: PromotionInfo, start: datetime, end: datetime
) -> Snapshot:
    """Read the events of another integration's calendar (read-only)."""
    from homeassistant.components.calendar import DATA_COMPONENT  # noqa: PLC0415

    entity_id = str(info.source.get("entity_id") or "")
    if not entity_id.startswith("calendar.") or own_calendar(hass, entity_id):
        raise SourceReadError("self_calendar" if own_calendar(hass, entity_id) else "invalid_url")
    component = hass.data.get(DATA_COMPONENT)
    entity = component.get_entity(entity_id) if component else None
    if entity is None:
        raise SourceReadError("calendar_missing")
    try:
        events = await entity.async_get_events(hass, start, end)
    except Exception as err:
        _LOGGER.debug("%s: calendar read failed: %s", info.key, type(err).__name__)
        raise SourceReadError("unavailable") from None
    zone = info.time_zone or str(dt_util.get_default_time_zone())
    shows = []
    seen: set[str] = set()
    for event in events[:1000]:
        item = CalendarItem(
            start=event.start,
            end=event.end,
            summary=str(event.summary or "")[:200],
            location=event.location,
            uid=event.uid,
            recurrence_id=event.recurrence_id,
        )
        if (show := show_from_calendar(item, info.key, zone)) and show.id not in seen:
            seen.add(show.id)
            shows.append(show)
    return Snapshot(shows)


def snapshot_from_ics(info: PromotionInfo, body: bytes) -> Snapshot:
    """Validate an ICS document into a snapshot."""
    try:
        calendar = parse_ics(body, default_zone=info.time_zone)
    except IcsError as err:
        raise SourceReadError("invalid_data") from err
    shows: list[Show] = []
    ids: set[str] = set()
    for event in calendar.events:
        show_id = ics_show_id(info.key, event.uid, event.recurrence_id)
        if show_id in ids:
            raise SourceReadError("duplicate_ids")
        ids.add(show_id)
        shows.append(show_from_ics(event, info.key, info.time_zone))
    return Snapshot(
        shows,
        skipped={
            "recurring": calendar.skipped_recurring,
            "invalid": calendar.skipped_invalid,
            "time_unknown": calendar.time_unknown,
        },
    )


def snapshot_from_json(info: PromotionInfo, body: bytes) -> Snapshot:
    """Validate a feed v1 document into a snapshot for one promotion."""
    try:
        feed = parse_feed(body)
    except FeedError as err:
        raise SourceReadError("invalid_data") from err
    wanted = info.source.get("feed_promotion_key")
    shows = [
        show_from_feed(event, info.key, feed.feed_id)
        for event in feed.events
        if not wanted or event.promotion_key == wanted
    ]
    keep = {f"json:{info.key}:{feed.feed_id}:{event_id}" for event_id in feed.invalid_ids}
    return Snapshot(
        shows,
        keep_ids=keep,
        problems=feed.problems[:MAX_PROBLEMS],
        skipped={"invalid": len(feed.invalid_ids)},
    )


class IndependentSources:
    """Reads, caches and reports every independent source of one entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        registry: PromotionRegistry,
        fetcher: FeedFetcher,
        *,
        horizon_days: int,
        on_card_change: Callable[[Show, Show, datetime], None] | None = None,
    ) -> None:
        """Init; nothing is read until the background task runs."""
        self.hass = hass
        self.registry = registry
        self.fetcher = fetcher
        self.horizon_days = horizon_days
        self._on_card_change = on_card_change
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.sources"
        )
        self._states: dict[str, SourceState] = {}
        self._wake = asyncio.Event()

    # --- configuration -------------------------------------------------------

    def _read_promotions(self) -> list[PromotionInfo]:
        return [
            info for info in self.registry.enabled_extra() if info.source_type in SOURCE_TYPES_READ
        ]

    def set_card_change_callback(self, callback_: Callable[[Show, Show, datetime], None]) -> None:
        """Where card changes of remote events are reported."""
        self._on_card_change = callback_

    @property
    def has_remote(self) -> bool:
        """Whether a source needs the background task."""
        return bool(self._read_promotions())

    def _state_for(self, info: PromotionInfo) -> SourceState:
        fingerprint = source_fingerprint(info)
        state = self._states.get(info.key)
        if state is None or state.fingerprint != fingerprint:
            state = SourceState(info.key, info.source_type, fingerprint)
            self._states[info.key] = state
        return state

    # --- cache ---------------------------------------------------------------

    async def async_load(self) -> None:
        """Load the cached snapshots of current sources (no network)."""
        stored = await self._store.async_load() or {}
        wanted = {info.key: info for info in self._read_promotions()}
        for key, raw in (stored.get("sources") or {}).items():
            info = wanted.get(key)
            state = SourceState.from_storage(key, raw) if info else None
            if state and info and state.fingerprint == source_fingerprint(info):
                self._states[key] = state
        for info in wanted.values():
            self._state_for(info)
        self._prune(dt_util.utcnow())

    def _data_to_save(self) -> dict[str, Any]:
        return {"sources": {key: state.to_storage() for key, state in self._states.items()}}

    async def async_flush(self) -> None:
        """Write the cache now."""
        await self._store.async_save(self._data_to_save())

    async def async_remove(self) -> None:
        """Delete the cache (entry removed)."""
        await self._store.async_remove()

    def _prune(self, now: datetime) -> None:
        oldest = dt_util.as_local(now).date() - timedelta(days=KEEP_DAYS)
        latest = dt_util.as_local(now).date() + timedelta(days=self.horizon_days + 1)
        for state in self._states.values():
            state.shows = {
                sid: show
                for sid, show in state.shows.items()
                if oldest <= show.local_date <= latest
            }
            state.missing = {k: v for k, v in state.missing.items() if k in state.shows}

    # --- reading -------------------------------------------------------------

    def _interval(self, state: SourceState) -> timedelta:
        return CALENDAR_INTERVAL if state.source_type == SOURCE_CALENDAR else REMOTE_MIN_INTERVAL

    def is_due(self, state: SourceState, now: datetime) -> bool:
        """Whether a source should be read now."""
        if state.retry_until and now < state.retry_until:
            return False
        if state.due_now or state.last_attempt is None:
            return True
        return now - state.last_attempt >= self._interval(state)

    async def _async_read(self, info: PromotionInfo, state: SourceState, now: datetime) -> Snapshot:
        if info.source_type == SOURCE_CALENDAR:
            start = now - timedelta(days=KEEP_DAYS)
            return await async_read_calendar(
                self.hass, info, start, now + timedelta(days=self.horizon_days)
            )
        url = str(info.source.get("url") or "")
        try:
            result = await self.fetcher.async_fetch(
                url,
                etag=state.etag,
                last_modified=state.last_modified,
                accept="text/calendar, */*;q=0.5"
                if info.source_type == SOURCE_ICS
                else "application/json",
            )
        except FetchError as err:
            raise SourceReadError(err.reason, err.retry_after) from None
        if result.not_modified:
            return Snapshot([], not_modified=True)
        assert result.body is not None
        snapshot = await self.hass.async_add_executor_job(
            snapshot_from_ics if info.source_type == SOURCE_ICS else snapshot_from_json,
            info,
            result.body,
        )
        snapshot.etag, snapshot.last_modified = result.etag, result.last_modified
        return snapshot

    def _apply(self, state: SourceState, snapshot: Snapshot, now: datetime) -> bool:
        """Merge a valid snapshot into the cache; True when shows changed."""
        today = dt_util.as_local(now).date()
        oldest = today - timedelta(days=KEEP_DAYS)
        latest = today + timedelta(days=self.horizon_days + 1)
        incoming = {show.id: show for show in snapshot.shows if oldest <= show.local_date <= latest}
        previous = state.shows
        merged: dict[str, Show] = {}
        missing: dict[str, int] = {}
        for sid, show in previous.items():
            if sid in incoming:
                continue
            strikes = state.missing.get(sid, 0) + (0 if sid in snapshot.keep_ids else 1)
            if sid in snapshot.keep_ids or strikes < EMPTY_ANSWERS_BEFORE_REMOVAL:
                merged[sid] = show
                missing[sid] = strikes
        for sid, show in incoming.items():
            merged[sid] = show
            old = previous.get(sid)
            if old and old.card != show.card and self._on_card_change:
                self._on_card_change(old, show, now)
        changed = merged.keys() != previous.keys() or any(
            previous.get(sid) != show for sid, show in merged.items()
        )
        state.shows = merged
        state.missing = missing
        state.problems = snapshot.problems[:MAX_PROBLEMS]
        state.skipped = {k: v for k, v in snapshot.skipped.items() if v}
        return changed

    async def async_run_due(self) -> bool:
        """Read every due source, one at a time. True when shows changed."""
        changed = False
        now = dt_util.utcnow()
        self._prune(now)
        for info in self._read_promotions():
            state = self._state_for(info)
            if not self.is_due(state, now):
                continue
            state.due_now = False
            state.last_attempt = now
            try:
                snapshot = await self._async_read(info, state, now)
            except SourceReadError as err:
                state.last_error = err.reason
                wait = err.retry_after or REMOTE_RETRY_AFTER_ERROR.total_seconds()
                state.retry_until = now + timedelta(seconds=wait)
                _LOGGER.warning(
                    "%s: %s source not read (%s); cached events are kept",
                    info.key,
                    info.source_type,
                    err.reason,
                )
                continue
            except Exception:
                _LOGGER.exception("%s: unexpected error reading its source", info.key)
                state.last_error = "unexpected"
                state.retry_until = now + REMOTE_RETRY_AFTER_ERROR
                continue
            state.last_error = None
            state.retry_until = None
            state.last_success = now
            if not snapshot.not_modified:
                state.etag, state.last_modified = snapshot.etag, snapshot.last_modified
                changed |= self._apply(state, snapshot, now)
        self._store.async_delay_save(self._data_to_save, 10)
        return changed

    async def async_run_forever(self, publish: Callable[[], None]) -> None:
        """Background loop (cancelled with the config entry)."""
        while True:
            try:
                await self.async_run_due()
            except Exception:
                _LOGGER.exception("Unexpected error while reading independent sources")
            # Publish every tick: sources with no new data still age (stale).
            publish()
            self._wake.clear()
            try:
                async with asyncio.timeout(SOURCES_TICK.total_seconds()):
                    await self._wake.wait()
            except TimeoutError:
                pass

    @callback
    def async_request_refresh(self) -> None:
        """Read sources again soon, within the debounce and any Retry-After."""
        now = dt_util.utcnow()
        for info in self._read_promotions():
            state = self._state_for(info)
            recent = state.last_attempt and now - state.last_attempt < REMOTE_REFRESH_DEBOUNCE
            if info.source_type == SOURCE_CALENDAR or not recent:
                state.due_now = True
        self._wake.set()

    # --- snapshot ------------------------------------------------------------

    def shows(self) -> list[Show]:
        """Every independent show: manual ones, then cached snapshots."""
        result: list[Show] = []
        for info in self.registry.enabled_extra():
            if info.uses_sportsdb:
                continue
            for data in info.manual_events:
                if show := show_from_manual(dict(data), info.key):
                    result.append(show)
            state = self._states.get(info.key)
            if (
                info.source_type in SOURCE_TYPES_READ
                and state
                and state.fingerprint == source_fingerprint(info)
            ):
                result.extend(state.shows.values())
        return result

    def is_stale(self, info: PromotionInfo, now: datetime) -> bool:
        """Whether a promotion's read source has not succeeded recently."""
        if info.source_type not in SOURCE_TYPES_READ:
            return False
        state = self._states.get(info.key)
        last = state.last_success if state else None
        return last is None or now - last > SOURCE_STALE_AFTER

    def last_success(self, info: PromotionInfo) -> datetime | None:
        """Last successful read of a promotion's source (None for manual)."""
        state = self._states.get(info.key)
        return state.last_success if state else None

    def status(self, now: datetime) -> list[dict[str, Any]]:
        """Per-promotion source status for the status sensor (no secrets)."""
        rows = []
        for info in self.registry.enabled_extra():
            if info.uses_sportsdb:
                continue
            state = self._states.get(info.key)
            manual = len(info.manual_events)
            row: dict[str, Any] = {
                "promotion": info.key,
                "source_type": info.source_type,
                "manual_events": manual,
            }
            if info.source_type == SOURCE_MANUAL or state is None:
                row.update(state=SOURCE_STATE_MANUAL, stale=False)
                rows.append(row)
                continue
            row.update(
                state=self._state_label(state, now),
                stale=self.is_stale(info, now),
                last_success=state.last_success.isoformat() if state.last_success else None,
                last_attempt=state.last_attempt.isoformat() if state.last_attempt else None,
                last_error=state.last_error,
                retry_until=state.retry_until.isoformat() if state.retry_until else None,
                cached_events=len(state.shows),
                skipped=state.skipped,
                problems=state.problems,
                source=(
                    info.source.get("entity_id")
                    if info.source_type == SOURCE_CALENDAR
                    else redact_url(info.source.get("url"))
                ),
            )
            rows.append(row)
        return rows

    @staticmethod
    def _state_label(state: SourceState, now: datetime) -> str:
        if state.last_error:
            if state.last_error == "rate_limited":
                return SOURCE_STATE_RATE_LIMITED
            if state.last_error in _INVALID_CONFIG_REASONS:
                return SOURCE_STATE_INVALID
            if state.last_success:
                return SOURCE_STATE_STALE
            if state.last_error in ("invalid_data", "duplicate_ids"):
                return SOURCE_STATE_INVALID_DATA
            return SOURCE_STATE_UNAVAILABLE
        if state.last_success is None:
            return SOURCE_STATE_PENDING
        if now - state.last_success > SOURCE_STALE_AFTER:
            return SOURCE_STATE_STALE
        return SOURCE_STATE_OK if state.shows else SOURCE_STATE_NO_EVENTS


def preview(shows: list[Show], now: datetime, limit: int = 3) -> tuple[int, str]:
    """Count of upcoming events and their first dates, for a setup preview."""
    today = dt_util.as_local(now).date()
    upcoming = sorted(
        (show for show in shows if show.local_date >= today), key=lambda s: s.local_date
    )
    first = ", ".join(
        f"{show.local_date.isoformat()} {show.name}"[:80] for show in upcoming[:limit]
    )
    return len(upcoming), first
