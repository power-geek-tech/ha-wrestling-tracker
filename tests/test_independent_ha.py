"""Independent and custom promotions in Home Assistant: flows, sources, entities, safety."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
import copy
from datetime import timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import DATA_COMPONENT, CalendarEntity, CalendarEvent
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker
import voluptuous as vol

from custom_components.wrestling_events.api import BASE_URL
from custom_components.wrestling_events.const import (
    CONF_API_KEY,
    CONF_INDEPENDENT_HORIZON_DAYS,
    CONF_INDEPENDENT_ONLY,
    CONF_KINDS,
    CONF_PROMOTIONS,
    CONF_SHOW_RESULTS,
    DOMAIN,
    EVENT_CARD_CHANGED,
)
from custom_components.wrestling_events.diagnostics import async_get_config_entry_diagnostics
from custom_components.wrestling_events.fetch import FeedFetcher, FetchError, FetchResult
from custom_components.wrestling_events.sources import IndependentSources

_real_run_forever = IndependentSources.async_run_forever

FIXTURES = Path(__file__).parent / "fixtures" / "independent"
FREE = f"{BASE_URL}/123/eventsday.php"
SYNTHETIC = json.loads((FIXTURES / "community-feed-synthetic.json").read_text())
FEED_URL = "https://feeds.example.com/indie.json?token=s3cr3t-token"
ICS_URL = "https://calendar.example.org/private/abc.ics"
BASE_OPTIONS = {
    CONF_PROMOTIONS: [],
    CONF_INDEPENDENT_ONLY: True,
    CONF_KINDS: ["weekly", "tour", "special"],
    CONF_SHOW_RESULTS: False,
}


def promo(
    key: str,
    name: str,
    *,
    source: dict[str, Any] | None = None,
    events: list[dict[str, Any]] | None = None,
    origin: str = "custom",
    enabled: bool = True,
    catalog_key: str | None = None,
) -> ConfigSubentryData:
    """A promotion subentry as the flow stores it."""
    return ConfigSubentryData(
        data={
            "key": key,
            "origin": origin,
            "catalog_key": catalog_key,
            "name": name,
            "full_name": name,
            "timezone": "America/Toronto",
            "enabled": enabled,
            "source": source or {"type": "manual"},
            "events": events or [],
        },
        subentry_type="promotion",
        title=name,
        unique_id=key,
    )


def manual_event(event_id: str = "a" * 32, **extra: Any) -> dict[str, Any]:
    """A stored manual event."""
    return {
        "id": event_id,
        "name": "No Time To Die",
        "venue_date": "2027-01-22",
        "start_time": "19:30",
        "timezone": "America/Toronto",
        "venue": "Saint Brigid's Centre for the Arts",
        "city": "Ottawa, Ontario",
        "status": "scheduled",
        "kind": "special",
        **extra,
    }


@pytest.fixture(autouse=True)
def quiet_background() -> Generator[None]:
    """Background loops are driven by the tests (async_run_due)."""
    with (
        patch("custom_components.wrestling_events.api.FREE_MIN_REQUEST_INTERVAL", 0),
        patch(
            "custom_components.wrestling_events.coordinator."
            "WrestlingEventsCoordinator.async_scan_forever",
            return_value=None,
        ),
        patch(
            "custom_components.wrestling_events.sources.IndependentSources.async_run_forever",
            return_value=None,
        ),
    ):
        yield


@pytest.fixture(autouse=True)
async def clock(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    """2027-01-01 noon in Ottawa."""
    await hass.config.async_set_time_zone("America/Toronto")
    freezer.move_to("2027-01-01T17:00:00+00:00")
    return freezer


@pytest.fixture
def api(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """TheSportsDB answers nothing (any request is counted)."""
    aioclient_mock.get(FREE, json={"events": None})
    return aioclient_mock


class Feeds:
    """Stands in for FeedFetcher.async_fetch: answers by URL, counts requests."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.calls: list[tuple[str, str | None]] = []

    async def __call__(self, url: str, **kwargs: Any) -> FetchResult:
        self.calls.append((url, kwargs.get("etag")))
        answer = self.answers[url]
        if answer == "slow":
            await asyncio.sleep(3600)
        if isinstance(answer, Exception):
            raise answer
        if answer == 304:
            return FetchResult(None, kwargs.get("etag"), None)
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        return FetchResult(body, '"etag-1"', None)


@pytest.fixture
def feeds() -> Generator[Feeds]:
    """Patched feed reading."""
    fake = Feeds()

    async def fetch(self: FeedFetcher, url: str, **kwargs: Any) -> FetchResult:
        return await fake(url, **kwargs)

    with patch.object(FeedFetcher, "async_fetch", fetch):
        yield fake


async def setup_entry(
    hass: HomeAssistant,
    subentries: list[ConfigSubentryData],
    options: dict[str, Any] | None = None,
) -> MockConfigEntry:
    """Set up an entry with promotion subentries."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Wrestling Tracker",
        data={CONF_API_KEY: ""},
        options=options or BASE_OPTIONS,
        subentries_data=subentries,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def entity_id(hass: HomeAssistant, entry: MockConfigEntry, scope: str, key: str) -> str | None:
    """Entity id from the unique id (robust to names)."""
    platform = "calendar" if key == "calendar" else "sensor"
    return er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{scope}_{key}"
    )


def state_text(hass: HomeAssistant) -> str:
    """Every state of the integration, as text."""
    return json.dumps(
        [s.as_dict() for s in hass.states.async_all() if "wrestling" in s.entity_id], default=str
    )


async def run_sources(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """One pass of the independent sources, then publish."""
    coordinator = entry.runtime_data
    await coordinator.sources.async_run_due()
    coordinator.async_publish()
    await hass.async_block_till_done()


async def reconfigure(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> dict[str, Any]:
    """Open the reconfigure menu of a promotion."""
    subentry = next(s for s in entry.subentries.values() if s.data["key"] == key)
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, "promotion"),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
    )


async def configure(hass: HomeAssistant, flow: dict[str, Any], data: dict[str, Any]):
    """Submit a subentry flow step."""
    result = await hass.config_entries.subentries.async_configure(flow["flow_id"], data)
    await hass.async_block_till_done()
    return result


# --- setup ----------------------------------------------------------------------


async def test_custom_only_setup_needs_no_thesportsdb(
    hass: HomeAssistant, api: AiohttpClientMocker
) -> None:
    """CFG-01/CFG-05: setup without built-in promotions makes no request at all."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_PROMOTIONS: [],
            CONF_KINDS: ["weekly", "tour", "special"],
            "horizon_days": "30",
            CONF_INDEPENDENT_ONLY: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_PROMOTIONS] == []
    await hass.async_block_till_done()
    assert api.call_count == 0
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    coordinator = entry.runtime_data
    assert coordinator.promotions == [] and coordinator.window_jobs(dt_util.utcnow()) == []
    status = hass.states.get("sensor.wrestling_tracker_data_status")
    assert status.state == "ok"
    assert (
        hass.states.get("sensor.wrestling_tracker_upcoming_shows").attributes["data_stale"] is False
    )


async def test_add_custom_promotion_and_events_through_the_ui(
    hass: HomeAssistant, api: AiohttpClientMocker
) -> None:
    """CFG-01/CFG-03/MAN-01: add a promotion, enter, reschedule and delete an event."""
    entry = await setup_entry(hass, [])
    flow = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "promotion"), context={"source": SOURCE_USER}
    )
    assert flow["type"] is FlowResultType.MENU
    flow = await configure(hass, flow, {"next_step_id": "custom"})
    # CFG-03: a built-in name, an unknown zone, a non-https website.
    flow = await configure(hass, flow, {"name": "WWE", "timezone": "Ottawa"})
    assert flow["errors"] == {"name": "duplicate_name", "timezone": "unknown_zone"}
    flow = await configure(hass, flow, {"name": "Ottawa Indie", "website": "http://x.example.com"})
    assert flow["errors"] == {"website": "invalid_link"}
    flow = await configure(
        hass,
        flow,
        {"name": "Ottawa Indie", "timezone": "America/Toronto", "region": "Ottawa"},
    )
    assert flow["step_id"] == "source"
    flow = await configure(hass, flow, {"source_type": "manual"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    key = flow["data"]["key"]
    assert key.startswith("ottawa_indie_")
    assert api.call_count == 0

    next_show = entity_id(hass, entry, key, "next_show")
    assert next_show is not None
    assert hass.states.get(next_show).state == "unknown"
    attrs = hass.states.get(next_show).attributes
    assert attrs["promotion_name"] == "Ottawa Indie" and attrs["promotion_logo"] is None
    assert attrs["attribution"] == "Events entered manually in Wrestling Tracker"
    assert attrs["promotion_origin"] == "custom" and attrs["data_stale"] is False

    # MAN-01: add an event.
    flow = await reconfigure(hass, entry, key)
    assert flow["type"] is FlowResultType.MENU
    flow = await configure(hass, flow, {"next_step_id": "add_event"})
    base = {
        "name": "Winter Rumble",
        "venue_date": "2027-01-22",
        "start_time": "19:30:00",
        "doors_time": "18:30:00",
        "timezone": "America/Toronto",
        "status": "scheduled",
        "kind": "special",
        "venue": "Dom Polski Hall",
        "ticket_url": "https://tickets.example.com/winter",
        "card": "Title match\nA (c) vs. B",
    }
    bad = await configure(hass, flow, {**base, "doors_time": "20:00:00"})
    assert bad["errors"] == {"doors_time": "doors_after_bell"}
    bad = await configure(hass, bad, {**base, "ticket_url": "http://insecure.example.com"})
    assert bad["errors"] == {"ticket_url": "invalid_link"}
    done = await configure(hass, bad, base)
    assert done["type"] is FlowResultType.ABORT
    show = hass.states.get(next_show).attributes["show"]
    assert show["name"] == "Winter Rumble"
    assert show["start"] == "2027-01-23T00:30:00+00:00"
    assert show["doors_time"] == "2027-01-22T23:30:00+00:00"
    assert show["source_provider"] == "manual" and show["url"] is None
    assert show["matches"][0]["participants"] == ["A (c)", "B"]
    first_id = show["id"]
    assert first_id.startswith(f"manual:{key}:")
    start_state = hass.states.get(entity_id(hass, entry, key, "next_show_start"))
    assert start_state.state == "2027-01-23T00:30:00+00:00"

    # Reschedule: same id, new time; the calendar follows.
    flow = await reconfigure(hass, entry, key)
    flow = await configure(hass, flow, {"next_step_id": "edit_event"})
    flow = await configure(hass, flow, {"event": first_id.rsplit(":", 1)[1]})
    await configure(hass, flow, {**base, "venue_date": "2027-01-29", "start_time": "20:00:00"})
    show = hass.states.get(next_show).attributes["show"]
    assert show["id"] == first_id and show["start"] == "2027-01-30T01:00:00+00:00"
    calendar = entity_id(hass, entry, key, "calendar")
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": calendar, "duration": {"days": 60}},
        blocking=True,
        return_response=True,
    )
    listed = events[calendar]["events"]
    assert [e["summary"] for e in listed] == ["Ottawa Indie – Winter Rumble"]
    assert "Source: Entered manually in Wrestling Tracker" in listed[0]["description"]

    # A date-only event; then delete the first one (confirmation required).
    flow = await reconfigure(hass, entry, key)
    flow = await configure(hass, flow, {"next_step_id": "add_event"})
    await configure(
        hass,
        flow,
        {"name": "Gala", "venue_date": "2027-02-05", "status": "scheduled", "kind": "special"},
    )
    flow = await reconfigure(hass, entry, key)
    flow = await configure(hass, flow, {"next_step_id": "delete_event"})
    flow = await configure(hass, flow, {"event": first_id.rsplit(":", 1)[1], "confirm": False})
    assert flow["errors"] == {"confirm": "confirm_delete"}
    await configure(hass, flow, {"event": first_id.rsplit(":", 1)[1], "confirm": True})
    upcoming = hass.states.get(entity_id(hass, entry, key, "upcoming_shows"))
    assert [s["name"] for s in upcoming.attributes["shows"]] == ["Gala"]
    gala = upcoming.attributes["shows"][0]
    assert gala["all_day"] is True and gala["start"] is None
    assert hass.states.get(entity_id(hass, entry, key, "next_show_start")).state == "unknown"
    assert api.call_count == 0


async def test_dst_times_need_an_explicit_choice(hass: HomeAssistant, api) -> None:
    """TIME-05 in the event form."""
    entry = await setup_entry(hass, [promo("indie_ab12", "Indie")])
    flow = await reconfigure(hass, entry, "indie_ab12")
    flow = await configure(hass, flow, {"next_step_id": "add_event"})
    form = {"name": "Late show", "status": "scheduled", "kind": "special"}
    flow = await configure(hass, flow, {**form, "venue_date": "2027-03-14", "start_time": "02:30"})
    assert flow["errors"] == {"start_time": "nonexistent_time"}
    flow = await configure(hass, flow, {**form, "venue_date": "2027-11-07", "start_time": "01:30"})
    assert flow["errors"] == {"start_time": "ambiguous_time"}
    done = await configure(
        hass,
        flow,
        {**form, "venue_date": "2027-11-07", "start_time": "01:30", "repeated_time": "second"},
    )
    assert done["type"] is FlowResultType.ABORT
    show = hass.states.get(entity_id(hass, entry, "indie_ab12", "next_show")).attributes["show"]
    assert show["start"] == "2027-11-07T06:30:00+00:00"


async def test_rename_keeps_identity_and_unfollow_keeps_events(hass: HomeAssistant, api) -> None:
    """CFG-02/CFG-04: renaming and pausing never change ids or lose manual events."""
    entry = await setup_entry(
        hass, [promo("indie_ab12", "Indie", events=[manual_event()]), promo("other_cd34", "Other")]
    )
    before = entity_id(hass, entry, "indie_ab12", "next_show")
    flow = await reconfigure(hass, entry, "indie_ab12")
    flow = await configure(hass, flow, {"next_step_id": "details"})
    await configure(hass, flow, {"name": "Indie Renamed", "timezone": "America/Toronto"})
    assert entity_id(hass, entry, "indie_ab12", "next_show") == before
    state = hass.states.get(before)
    assert state.attributes["promotion_name"] == "Indie Renamed"
    assert state.attributes["show"]["id"] == "manual:indie_ab12:" + "a" * 32
    devices = {
        d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    }
    assert "Wrestling Tracker Indie Renamed" in devices

    flow = await reconfigure(hass, entry, "indie_ab12")
    flow = await configure(hass, flow, {"next_step_id": "following"})
    await configure(hass, flow, {"enabled": False})
    assert hass.states.get(before) is None
    assert entity_id(hass, entry, "other_cd34", "next_show") is not None
    subentry = next(s for s in entry.subentries.values() if s.data["key"] == "indie_ab12")
    assert len(subentry.data["events"]) == 1
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "get_shows", {"promotions": ["indie_ab12"]}, blocking=True, return_response=True
        )

    flow = await reconfigure(hass, entry, "indie_ab12")
    flow = await configure(hass, flow, {"next_step_id": "following"})
    await configure(hass, flow, {"enabled": True})
    assert entity_id(hass, entry, "indie_ab12", "next_show") == before
    assert hass.states.get(before).attributes["show"]["name"] == "No Time To Die"

    # Deleting the promotion (HA confirms in the UI) removes only what it owns.
    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert entity_id(hass, entry, "indie_ab12", "next_show") is None
    assert entity_id(hass, entry, "other_cd34", "next_show") is not None
    assert "indie_ab12" not in entry.runtime_data.promotions


async def test_catalog_promotions_are_opt_in_and_honest(hass: HomeAssistant, api) -> None:
    """CAT-01: six names, no automatic feed claimed, no research events imported."""
    entry = await setup_entry(hass, [])
    assert entry.runtime_data.promotions == []
    flow = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "promotion"), context={"source": SOURCE_USER}
    )
    flow = await configure(hass, flow, {"next_step_id": "catalog"})
    options = flow["data_schema"].schema["catalog_key"].config["options"]
    assert [o["label"] for o in options] == [
        "C*4 Wrestling · Ottawa, Ontario",
        "Acclaim Pro Wrestling · Ottawa, Ontario",
        "Mystery Wrestling · Gatineau, Quebec",
        "Remix Wrestling · Orléans, Ontario",
        "Premier Canadian Wrestling · Ottawa–Gatineau",
        "Gatineau Pro Wrestling · Gatineau, Quebec",
    ]
    flow = await configure(hass, flow, {"catalog_key": "mystery_wrestling_ca"})
    modes = flow["data_schema"].schema["source_type"].config["options"]
    assert modes == ["manual", "ics", "json", "calendar"]
    flow = await configure(hass, flow, {"source_type": "manual"})
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert flow["data"]["origin"] == "catalog" and flow["data"]["events"] == []
    state = hass.states.get(entity_id(hass, entry, "mystery_wrestling_ca", "upcoming_shows"))
    assert state.state == "0"
    assert state.attributes["attribution"].startswith("Community catalog promotion")
    assert "thesportsdb" not in state.attributes["attribution"].casefold()
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{entry.entry_id}_mystery_wrestling_ca"), entry.entry_id
    )
    assert device.manufacturer == "Wrestling Tracker"
    assert device.configuration_url == "https://www.mysterywrestling.com/"
    # Already added: not offered again; the same catalog key cannot be added twice.
    flow = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "promotion"), context={"source": SOURCE_USER}
    )
    flow = await configure(hass, flow, {"next_step_id": "catalog"})
    keys = [o["value"] for o in flow["data_schema"].schema["catalog_key"].config["options"]]
    assert "mystery_wrestling_ca" not in keys and len(keys) == 5
    assert api.call_count == 0


async def test_a_promotion_removed_from_the_catalog_keeps_working(hass: HomeAssistant, api) -> None:
    """CAT-03: stable key, stored name, events; no unexpected deletion."""
    entry = await setup_entry(
        hass,
        [
            promo(
                "gone_ca",
                "Retired Promotion",
                origin="catalog",
                catalog_key="gone_ca",
                events=[manual_event()],
            )
        ],
    )
    state = hass.states.get(entity_id(hass, entry, "gone_ca", "next_show"))
    assert state.state == "No Time To Die"
    flow = await reconfigure(hass, entry, "gone_ca")
    assert flow["type"] is FlowResultType.MENU


# --- remote sources ---------------------------------------------------------------


def feed_promotions() -> list[ConfigSubentryData]:
    """A JSON feed promotion and a failing ICS promotion."""
    return [
        promo(
            "indie_ab12",
            "Indie",
            source={"type": "json", "url": FEED_URL, "feed_promotion_key": "sample_indie"},
            events=[manual_event()],
        ),
        promo("broken_cd34", "Broken", source={"type": "ics", "url": ICS_URL}),
    ]


async def test_feed_sources_are_isolated_and_polite(
    hass: HomeAssistant, api, feeds: Feeds, clock: FrozenDateTimeFactory
) -> None:
    """JSON-01/JOB-01/JOB-04/JOB-05/MAN-02."""
    feeds.answers = {FEED_URL: SYNTHETIC, ICS_URL: FetchError("unreachable")}
    entry = await setup_entry(hass, feed_promotions())
    # Startup reads only the caches.
    assert feeds.calls == [] and api.call_count == 0
    await run_sources(hass, entry)
    assert [url for url, _ in feeds.calls] == [FEED_URL, ICS_URL]

    upcoming = hass.states.get(entity_id(hass, entry, "indie_ab12", "upcoming_shows"))
    names = [s["name"] for s in upcoming.attributes["shows"]]
    assert names == [
        "Synthetic Showcase (test only)",
        "No Time To Die",  # manual, kept beside the feed
        "Synthetic Cancelled Show (test only)",
        "Synthetic Date-Only Show (test only)",
    ]
    feed_show = upcoming.attributes["shows"][0]
    assert feed_show["source_provider"] == "json_feed"
    assert feed_show["source_url"] == "https://example.invalid/events/synthetic-timed-001"
    assert feed_show["source_stale"] is False and feed_show["source_last_success"]
    assert upcoming.attributes["attribution"] == "Events from an event feed (feeds.example.com)"
    assert upcoming.attributes["source_url"] == "https://feeds.example.com/…"
    status = hass.states.get("sensor.wrestling_tracker_data_status")
    rows = {row["promotion"]: row for row in status.attributes["sources"]}
    assert rows["indie_ab12"]["state"] == "ok" and rows["indie_ab12"]["cached_events"] == 3
    assert rows["broken_cd34"]["state"] == "unavailable"
    assert rows["broken_cd34"]["source"] == "https://calendar.example.org/…"
    assert status.state == "ok"  # The legacy status is not affected.
    broken = hass.states.get(entity_id(hass, entry, "broken_cd34", "upcoming_shows"))
    assert broken.attributes["data_stale"] is True
    assert "s3cr3t" not in state_text(hass) and "private/abc" not in state_text(hass)

    # JOB-01: nothing is read again within the interval.
    await run_sources(hass, entry)
    assert len(feeds.calls) == 2
    # JOB-05: a refresh within 15 minutes of the last read does not read the feed;
    # the failing source keeps its retry delay.
    clock.tick(timedelta(minutes=5))
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await run_sources(hass, entry)
    assert len(feeds.calls) == 2
    clock.tick(timedelta(minutes=40))
    feeds.answers[FEED_URL] = 304
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await run_sources(hass, entry)
    assert feeds.calls[2] == (FEED_URL, '"etag-1"')
    assert len(entity_shows(hass, entry, "indie_ab12")) == 4

    # Rate limited: the Retry-After holds even through a refresh.
    clock.tick(timedelta(hours=7))
    feeds.answers[FEED_URL] = FetchError("rate_limited", retry_after=3600)
    await run_sources(hass, entry)
    calls = len(feeds.calls)
    clock.tick(timedelta(minutes=20))
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await run_sources(hass, entry)
    assert len(feeds.calls) == calls
    rows = {
        r["promotion"]: r
        for r in hass.states.get("sensor.wrestling_tracker_data_status").attributes["sources"]
    }
    assert rows["indie_ab12"]["state"] == "rate_limited"
    # MAN-02: failures and invalid data never remove cached or manual events.
    assert len(entity_shows(hass, entry, "indie_ab12")) == 4
    clock.tick(timedelta(hours=2))
    feeds.answers[FEED_URL] = b"{broken"
    await run_sources(hass, entry)
    assert len(entity_shows(hass, entry, "indie_ab12")) == 4
    rows = {
        r["promotion"]: r
        for r in hass.states.get("sensor.wrestling_tracker_data_status").attributes["sources"]
    }
    assert rows["indie_ab12"]["state"] == "stale"

    # Reload while every source fails: everything comes back from the caches.
    feeds.answers[ICS_URL] = FetchError("unreachable")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(entity_shows(hass, entry, "indie_ab12")) == 4


def entity_shows(hass: HomeAssistant, entry: MockConfigEntry, scope: str) -> list[dict]:
    """The listed shows of a scope."""
    return hass.states.get(entity_id(hass, entry, scope, "upcoming_shows")).attributes["shows"]


async def test_snapshot_changes_reschedules_and_cancellations(
    hass: HomeAssistant, api, feeds: Feeds, clock: FrozenDateTimeFactory
) -> None:
    """MER-03/CARD-04: stable ids, on-hold shows leave calendars, removal needs two misses."""
    feeds.answers = {FEED_URL: SYNTHETIC, ICS_URL: FetchError("unreachable")}
    entry = await setup_entry(hass, feed_promotions())
    await run_sources(hass, entry)
    changed: list[dict] = []
    hass.bus.async_listen(EVENT_CARD_CHANGED, lambda event: changed.append(event.data))

    feed = copy.deepcopy(SYNTHETIC)
    feed["events"][0]["announced_matches"].append(
        {"title": None, "participants": ["Fictional C", "Fictional D"]}
    )
    feed["events"][1]["venue_date"] = "2027-02-08"  # rescheduled, same id
    del feed["events"][2]  # missing once
    feeds.answers[FEED_URL] = feed
    clock.tick(timedelta(hours=7))
    await run_sources(hass, entry)
    names = {s["id"]: s for s in entity_shows(hass, entry, "indie_ab12")}
    date_only = names["json:indie_ab12:synthetic_fixture:synthetic-tba-002"]
    assert date_only["venue_date"] == "2027-02-08"
    assert "json:indie_ab12:synthetic_fixture:synthetic-cancelled-003" in names
    assert changed == [
        {
            "show_id": "json:indie_ab12:synthetic_fixture:synthetic-timed-001",
            "promotion": "indie_ab12",
            "show_name": "Synthetic Showcase (test only)",
            "added_matches": ["Fictional C vs. Fictional D"],
            "removed_matches": [],
            "source": "https://example.invalid/events/synthetic-timed-001",
        }
    ]
    clock.tick(timedelta(hours=7))
    await run_sources(hass, entry)
    names = {s["id"] for s in entity_shows(hass, entry, "indie_ab12")}
    assert "json:indie_ab12:synthetic_fixture:synthetic-cancelled-003" not in names

    # The cancelled show of the original feed stays listed but leaves the calendar.
    feeds.answers[FEED_URL] = SYNTHETIC
    clock.tick(timedelta(hours=7))
    await run_sources(hass, entry)
    calendar = entity_id(hass, entry, "indie_ab12", "calendar")
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": calendar, "duration": {"days": 60}},
        blocking=True,
        return_response=True,
    )
    summaries = [e["summary"] for e in events[calendar]["events"]]
    assert "Indie – Synthetic Cancelled Show (test only)" not in summaries
    assert "Indie – Synthetic Showcase (test only)" in summaries
    cancelled = next(
        s for s in entity_shows(hass, entry, "indie_ab12") if s["event_status"] == "cancelled"
    )
    assert cancelled["name"] == "Synthetic Cancelled Show (test only)"
    uids = {e["uid"] for e in events[calendar]["events"] if "uid" in e}
    assert not any(uid.endswith("@thesportsdb.com") for uid in uids)


async def test_long_independent_horizon_with_the_free_key(
    hass: HomeAssistant, api, feeds: Feeds
) -> None:
    """JOB-03: 365 days for feeds; TheSportsDB stays at its free 30-day ceiling."""
    feed = copy.deepcopy(SYNTHETIC)
    feed["events"][1]["venue_date"] = "2027-09-01"
    feeds.answers = {FEED_URL: feed, ICS_URL: FetchError("unreachable")}
    entry = await setup_entry(
        hass,
        feed_promotions(),
        {
            **BASE_OPTIONS,
            CONF_PROMOTIONS: ["wwe"],
            CONF_INDEPENDENT_ONLY: False,
            "horizon_days": 30,
            CONF_INDEPENDENT_HORIZON_DAYS: 365,
        },
    )
    await run_sources(hass, entry)
    assert "Synthetic Date-Only Show (test only)" in {
        s["name"] for s in entity_shows(hass, entry, "indie_ab12")
    }
    coordinator = entry.runtime_data
    days = {job.day for job in coordinator.window_jobs(dt_util.utcnow())}
    assert max(days) - min(days) == timedelta(days=32)
    assert {job.promotion for job in coordinator.window_jobs(dt_util.utcnow())} == {"wwe"}
    # With 90 days (the default) the September show is not kept.
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_INDEPENDENT_HORIZON_DAYS: 90}
    )
    await hass.async_block_till_done()
    await run_sources(hass, entry)
    assert "Synthetic Date-Only Show (test only)" not in {
        s["name"] for s in entity_shows(hass, entry, "indie_ab12")
    }


class ExternalCalendar(CalendarEntity):
    """Another integration's calendar (records reads, has no write support)."""

    _attr_name = "Club events"
    _attr_unique_id = "external-club-events"

    def __init__(self) -> None:
        self.reads = 0

    @property
    def event(self) -> CalendarEvent | None:
        return None

    async def async_get_events(self, hass, start_date, end_date) -> list[CalendarEvent]:
        self.reads += 1
        tz = dt_util.get_default_time_zone()
        return [
            CalendarEvent(
                start=dt_util.parse_datetime("2027-01-22T19:30:00-05:00").astimezone(tz),
                end=dt_util.parse_datetime("2027-01-22T22:30:00-05:00").astimezone(tz),
                summary="Club show",
                location="Community Hall",
                uid="club-1",
            ),
            CalendarEvent(
                start=dt_util.parse_date("2027-01-30"),
                end=dt_util.parse_date("2027-01-31"),
                summary="Club gala (time TBA)",
                uid="club-2",
            ),
        ]


async def test_home_assistant_calendar_is_imported_read_only(hass: HomeAssistant, api) -> None:
    """ICS-03: only the chosen calendar, never our own, never written."""
    entry = await setup_entry(hass, [promo("indie_ab12", "Indie")])
    external = ExternalCalendar()
    await hass.data[DATA_COMPONENT].async_add_entities([external])
    await hass.async_block_till_done()
    external_id = external.entity_id
    own = entity_id(hass, entry, "indie_ab12", "calendar")

    flow = await reconfigure(hass, entry, "indie_ab12")
    flow = await configure(hass, flow, {"next_step_id": "source"})
    flow = await configure(hass, flow, {"source_type": "calendar"})
    excluded = flow["data_schema"].schema["entity_id"].config["exclude_entities"]
    assert own in excluded and external_id not in excluded
    # Our own calendars are not even accepted by the selector.
    with pytest.raises(InvalidData):
        await configure(hass, flow, {"entity_id": own})
    flow = await configure(hass, flow, {"entity_id": external_id})
    assert flow["step_id"] == "preview"
    assert flow["description_placeholders"]["count"] == "2"
    await configure(hass, flow, {})
    assert external.reads == 1  # the preview

    await run_sources(hass, entry)
    shows = entity_shows(hass, entry, "indie_ab12")
    assert [(s["name"], s["start"]) for s in shows] == [
        ("Club show", "2027-01-23T00:30:00+00:00"),
        ("Club gala (time TBA)", None),
    ]
    assert shows[0]["source_provider"] == "ha_calendar" and shows[0]["end_confirmed"]
    assert external.reads == 2

    # Pointing a source at our own calendar (by editing data) is refused at runtime.
    subentry = next(iter(entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        entry,
        subentry,
        data={**subentry.data, "source": {"type": "calendar", "entity_id": own}},
    )
    await hass.async_block_till_done()
    await run_sources(hass, entry)
    rows = hass.states.get("sensor.wrestling_tracker_data_status").attributes["sources"]
    assert rows[0]["state"] == "invalid_config"


async def test_json_feed_preview_changes_nothing_on_failure(
    hass: HomeAssistant, api, feeds: Feeds
) -> None:
    """CFG-05/SAFE-01: preview before saving; a bad link or feed leaves config unchanged."""
    entry = await setup_entry(hass, [promo("indie_ab12", "Indie")])
    flow = await reconfigure(hass, entry, "indie_ab12")
    flow = await configure(hass, flow, {"next_step_id": "source"})
    flow = await configure(hass, flow, {"source_type": "json"})
    for url, error in (
        ("http://feeds.example.com/x.json", {"url": "invalid_url"}),
        ("https://192.168.1.10/x.json", {"url": "forbidden_address"}),
        ("https://metadata.internal/x", {"url": "forbidden_address"}),
    ):
        flow = await configure(hass, flow, {"url": url})
        assert flow["errors"] == error
    assert feeds.calls == []
    feeds.answers[FEED_URL] = {"feed_version": 9}
    flow = await configure(hass, flow, {"url": FEED_URL})
    assert flow["errors"] == {"base": "invalid_feed"}
    feeds.answers[FEED_URL] = FetchError("unreachable")
    flow = await configure(hass, flow, {"url": FEED_URL})
    assert flow["errors"] == {"base": "cannot_fetch"}
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data["source"] == {"type": "manual"}

    feeds.answers[FEED_URL] = SYNTHETIC
    flow = await configure(hass, flow, {"url": FEED_URL, "feed_promotion_key": "sample_indie"})
    assert flow["step_id"] == "preview"
    assert flow["description_placeholders"]["count"] == "3"
    assert "[" not in flow["description_placeholders"]["first"]
    assert subentry.data["source"] == {"type": "manual"}
    await configure(hass, flow, {})
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data["source"]["url"] == FEED_URL
    assert api.call_count == 0


async def test_thesportsdb_league_source_is_validated(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """CFG-03: built-in, unknown or non-numeric leagues are refused; a real one is read."""
    lookup = f"{BASE_URL}/123/lookupleague.php"
    aioclient_mock.get(lookup, params={"id": "9999"}, json={"leagues": None})
    aioclient_mock.get(
        lookup,
        params={"id": "5555"},
        json={
            "leagues": [{"idLeague": "5555", "strLeague": "Example Pro", "strSport": "Fighting"}]
        },
    )
    aioclient_mock.get(FREE, json={"events": None})
    entry = await setup_entry(hass, [])
    flow = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "promotion"), context={"source": SOURCE_USER}
    )
    flow = await configure(hass, flow, {"next_step_id": "custom"})
    flow = await configure(hass, flow, {"name": "Example Pro", "timezone": "America/Toronto"})
    flow = await configure(hass, flow, {"source_type": "thesportsdb"})
    for league, error in (
        ("abc", "invalid_league"),
        ("4444", "league_is_builtin"),
        ("9999", "league_not_found"),
    ):
        flow = await configure(hass, flow, {"league_id": league})
        assert flow["errors"] == {"league_id": error}
    flow = await configure(hass, flow, {"league_id": "5555"})
    assert flow["step_id"] == "league_preview"
    assert flow["description_placeholders"]["count"] == "Example Pro"
    done = await configure(hass, flow, {})
    key = done["data"]["key"]
    coordinator = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    assert coordinator.sportsdb_promotions == [key]
    assert {job.promotion for job in coordinator.window_jobs(dt_util.utcnow())} == {key}
    info = coordinator.promotion(key)
    assert info.league_id == "5555" and coordinator.registry.by_league("5555") is info


# --- actions, spoilers, diagnostics, lifecycle ---------------------------------------


async def test_get_shows_with_custom_and_built_in_keys(hass: HomeAssistant, api) -> None:
    """API-01/API-03: custom keys work, unknown ones are refused; attribution per source."""
    await setup_entry(
        hass,
        [promo("indie_ab12", "Indie", events=[manual_event()])],
        {**BASE_OPTIONS, CONF_PROMOTIONS: ["wwe"], CONF_INDEPENDENT_ONLY: False},
    )
    response = await hass.services.async_call(
        DOMAIN,
        "get_shows",
        {"promotions": ["indie_ab12", "wwe"], "limit": 5},
        blocking=True,
        return_response=True,
    )
    assert response["wrestling_events_schema"] == 1 and response["total"] == 1
    assert response["shows"][0]["promotion_name"] == "Indie"
    for bad in (["unknown_key"], ["aew"]):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call(
                DOMAIN, "get_shows", {"promotions": bad}, blocking=True, return_response=True
            )
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, "get_shows", {"promotions": ["Bad Key!"]}, blocking=True, return_response=True
        )
    combined = hass.states.get("sensor.wrestling_tracker_upcoming_shows")
    assert combined.attributes["attribution"].startswith("Data provided by TheSportsDB")
    assert [s["promotion"] for s in combined.attributes["shows"]] == ["indie_ab12"]
    wwe = hass.states.get("sensor.wrestling_tracker_wwe_upcoming_shows")
    assert (
        wwe.attributes["attribution"]
        == "Data provided by TheSportsDB (https://www.thesportsdb.com)"
    )
    assert "promotion_origin" not in wwe.attributes


async def test_results_never_leak_from_independent_sources(
    hass: HomeAssistant, api, feeds: Feeds
) -> None:
    """CARD-02/CARD-03: French result text stays out of states, calendars and actions."""
    spoiler = "Gala\nA vs. B\n\nA a défait B par tombé"
    entry = await setup_entry(
        hass, [promo("indie_ab12", "Indie", events=[manual_event(card=spoiler)])]
    )
    assert "défait" not in state_text(hass)
    calendar = entity_id(hass, entry, "indie_ab12", "calendar")
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": calendar, "duration": {"days": 60}},
        blocking=True,
        return_response=True,
    )
    assert "défait" not in json.dumps(events)
    response = await hass.services.async_call(
        DOMAIN, "get_shows", {}, blocking=True, return_response=True
    )
    assert "défait" not in json.dumps(response)
    assert response["shows"][0]["card_hidden_spoiler"] is True
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert "défait" not in json.dumps(diag)


async def test_diagnostics_redact_feed_urls(hass: HomeAssistant, api, feeds: Feeds) -> None:
    """SAFE-03: private feed tokens never reach diagnostics or states."""
    feeds.answers = {FEED_URL: SYNTHETIC, ICS_URL: FetchError("unreachable")}
    entry = await setup_entry(hass, feed_promotions())
    await run_sources(hass, entry)
    diag = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert "s3cr3t" not in diag and "private/abc" not in diag
    assert "https://feeds.example.com/\\u2026" in diag
    assert "s3cr3t" not in state_text(hass)


async def test_unload_cancels_source_tasks(hass: HomeAssistant, api, feeds: Feeds) -> None:
    """JOB-02: repeated reloads under a slow feed leave no task behind."""

    feeds.answers = {FEED_URL: "slow", ICS_URL: "slow"}
    with patch.object(IndependentSources, "async_run_forever", _real_run_forever):
        if True:
            entry = await setup_entry(hass, feed_promotions())
            for _ in range(3):
                await asyncio.sleep(0)
                assert entry._background_tasks
                assert await hass.config_entries.async_unload(entry.entry_id)
                await hass.async_block_till_done()
                assert not entry._background_tasks
                assert await hass.config_entries.async_setup(entry.entry_id)
                await hass.async_block_till_done(wait_background_tasks=False)
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            assert not entry._background_tasks


async def test_legacy_entry_is_unchanged(
    hass: HomeAssistant, api: AiohttpClientMocker, hass_storage: dict[str, Any]
) -> None:
    """LEG-01/LEG-02: a 0.5.2 entry gets the same entities and no new requests."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Wrestling Tracker",
        data={CONF_API_KEY: ""},
        options={
            CONF_PROMOTIONS: ["wwe", "aew"],
            CONF_KINDS: ["weekly", "tour", "special"],
            "horizon_days": 10,
            CONF_SHOW_RESULTS: False,
        },
        minor_version=2,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    assert coordinator.promotions == ["wwe", "aew"]
    assert coordinator.registry.extra == [] and not coordinator.sources.has_remote
    unique_ids = sorted(
        e.unique_id.removeprefix(f"{entry.entry_id}_")
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    )
    assert unique_ids == sorted(
        [
            "all_calendar",
            "all_next_show",
            "all_next_show_start",
            "all_upcoming_shows",
            "all_status",
            *(
                f"{p}_{k}"
                for p in ("wwe", "aew")
                for k in ("calendar", "next_show", "next_show_start", "upcoming_shows")
            ),
            "wwe_company_logo",
            "aew_company_logo",
            "wwe_wwe_raw_logo",
            "wwe_wwe_smackdown_logo",
            "wwe_wwe_nxt_logo",
            "wwe_wwe_main_event_logo",
            "wwe_wwe_wrestlemania_logo",
            "aew_aew_dynamite_logo",
        ]
    )
    await coordinator.async_run_due(max_jobs=3)
    assert {str(call[1].path) for call in api.mock_calls} == {"/api/v1/json/123/eventsday.php"}
    status = hass.states.get("sensor.wrestling_tracker_data_status")
    assert "sources" not in status.attributes
    assert status.attributes["promotions"] == ["wwe", "aew"]
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert {d.manufacturer for d in devices} == {"TheSportsDB"}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_same_name_and_date_stay_separate(hass: HomeAssistant, api) -> None:
    """MER-02: nothing is merged without explicit identity (two promotions, two sessions)."""
    matinee = manual_event("b" * 32, start_time="13:00")
    entry = await setup_entry(
        hass,
        [
            promo("indie_ab12", "Indie", events=[manual_event(), matinee]),
            promo("other_cd34", "Other", events=[manual_event("c" * 32)]),
        ],
    )
    combined = hass.states.get("sensor.wrestling_tracker_upcoming_shows").attributes["shows"]
    assert [(s["promotion"], s["start"]) for s in combined] == [
        ("indie_ab12", "2027-01-22T18:00:00+00:00"),
        ("indie_ab12", "2027-01-23T00:30:00+00:00"),
        ("other_cd34", "2027-01-23T00:30:00+00:00"),
    ]
    assert len({s["id"] for s in combined}) == 3
    assert len(entity_shows(hass, entry, "indie_ab12")) == 2
