"""Independent sources without Home Assistant: feeds, ICS, manual events, time zones.

The research facts (tests/fixtures/independent/research-events.json) are dated
public observations used only as test input; they are never a live source.
"""

from __future__ import annotations

import copy
from datetime import UTC, date, datetime, time
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.wrestling_events.feed import FeedError, parse_feed
from custom_components.wrestling_events.ics import parse_ics
from custom_components.wrestling_events.independent import (
    card_from_matches,
    show_from_feed,
    show_from_ics,
    show_from_manual,
)
from custom_components.wrestling_events.localtime import LocalTimeError, local_to_utc
from custom_components.wrestling_events.models import (
    Show,
    calendar_description,
    normalize_event,
    parse_card,
    show_payload,
)

from .conftest import events

FIXTURES = Path(__file__).parent / "fixtures" / "independent"
NOW = datetime(2027, 1, 1, tzinfo=UTC)
TORONTO = ZoneInfo("America/Toronto")


def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def research_feed() -> dict[str, Any]:
    """The research facts rewritten as a feed v1 document (test input only)."""
    keep = {"name", "venue_date", "start", "timezone", "venue", "city", "country", "source_url"}
    items = []
    for fact in _load("research-events.json")["events"]:
        item = {key: fact.get(key) for key in keep}
        item.update(
            id=fact["fixture_id"],
            promotion_key=fact["promotion_key"],
            status="scheduled",
            doors_time=fact.get("doors_time"),
            ticket_url=fact.get("ticket_url"),
        )
        items.append(item)
    return {
        "feed_version": 1,
        "feed_id": "research_fixture",
        "updated_at": "2027-01-01T00:00:00Z",
        "events": items,
    }


def _feed_shows(feed: dict[str, Any], promotion: str = "sample") -> dict[str, Show]:
    snapshot = parse_feed(json.dumps(feed))
    assert not snapshot.problems, snapshot.problems
    return {e.id: show_from_feed(e, promotion, snapshot.feed_id) for e in snapshot.events}


# --- JSON feed v1 ----------------------------------------------------------------


def test_synthetic_feed_is_normalized() -> None:
    """JSON-01: explicit ids, links, dates, times and optional fields."""
    shows = _feed_shows(_load("community-feed-synthetic.json"))
    timed = shows["synthetic-timed-001"]
    assert timed.id == "json:sample:synthetic_fixture:synthetic-timed-001"
    assert timed.source_provider == "json_feed"
    assert timed.start == datetime(2027, 1, 23, 0, 0, tzinfo=UTC)
    assert timed.local_date == timed.date == date(2027, 1, 22)
    assert timed.explicit_end == datetime(2027, 1, 23, 3, 0, tzinfo=UTC)
    assert timed.end == timed.explicit_end and timed.end_confirmed
    assert timed.doors == datetime(2027, 1, 22, 23, 30, tzinfo=UTC)
    assert timed.url == "https://example.invalid/events/synthetic-timed-001"
    assert timed.kind == "special" and timed.series is None and timed.logo is None
    card = parse_card(timed.card)
    assert [(m.title, m.participants) for m in card.matches] == [
        ("Exhibition match", ["Fictional Wrestler A", "Fictional Wrestler B"])
    ]
    untimed = shows["synthetic-tba-002"]
    assert untimed.start is None and untimed.url is None and untimed.card == ""
    cancelled = shows["synthetic-cancelled-003"]
    assert cancelled.event_status == "cancelled" and cancelled.venue_schedule_on_hold


def test_research_facts_convert_to_the_documented_utc_instants() -> None:
    """TIME-01/02/03 and every other dated research fact."""
    facts = {f["fixture_id"]: f for f in _load("research-events.json")["events"]}
    snapshot = parse_feed(json.dumps(research_feed()))
    assert not snapshot.problems
    for event in snapshot.events:
        expected = facts[event.id]["expected_utc"]
        got = event.start.isoformat().replace("+00:00", "Z") if event.start else None
        assert got == expected, event.id
    shows = {e.id: show_from_feed(e, e.promotion_key, "r") for e in snapshot.events}
    # TIME-01: C*4, 19:30 Toronto on Jan 22 is 00:30 UTC on Jan 23.
    c4 = shows["c4-jan22"]
    assert c4.start == datetime(2027, 1, 23, 0, 30, tzinfo=UTC)
    payload = show_payload(c4, tz=TORONTO, now=NOW, show_results=False)
    assert payload["venue_date"] == "2027-01-22" and payload["date"] == "2027-01-22"
    assert payload["start_local"] == "2027-01-22T19:30:00-05:00"
    # TIME-02: Tokyo stays Tokyo time (not Ottawa), no invented card.
    tokyo = shows["mw-tokyo"]
    assert tokyo.start == datetime(2027, 1, 7, 10, 0, tzinfo=UTC)
    payload = show_payload(tokyo, tz=TORONTO, now=NOW, show_results=False)
    assert payload["start_venue_local"] == "2027-01-07T19:00:00+09:00"
    assert payload["venue_timezone"] == "Asia/Tokyo"
    assert payload["matches"] == [] and payload["card_available"] is False
    # Ottawa's date for a Tokyo evening show is the previous day.
    assert payload["date"] == "2027-01-07" and payload["venue_date"] == "2027-01-07"
    # TIME-03: GPW date only.
    gpw = shows["gpw-jan23"]
    payload = show_payload(gpw, tz=TORONTO, now=NOW, show_results=False)
    assert gpw.start is None and payload["all_day"] is True
    assert payload["time_confirmed"] is False and payload["end_estimated"] is None
    # TIME-04: doors and bell stay separate.
    pcw = shows["pcw-apr24"]
    assert pcw.start == datetime(2027, 4, 24, 23, 0, tzinfo=UTC)
    assert pcw.doors == datetime(2027, 4, 24, 22, 0, tzinfo=UTC)
    # SAFE-04: past listings are not upcoming.
    for stale in ("rxw-past", "apw-past"):
        assert not shows[stale].is_upcoming(NOW, TORONTO)
    assert shows["gpw-may29"].is_upcoming(NOW, TORONTO)


def test_feed_broadcast_without_source_is_rejected() -> None:
    """TIME-06: a confirmed broadcast needs a source and never replaces the bell."""
    feed = copy.deepcopy(_load("community-feed-synthetic.json"))
    feed["events"][0]["broadcast_start"] = "2027-01-29T20:00:00-05:00"
    snapshot = parse_feed(json.dumps(feed))
    assert "synthetic-timed-001" in snapshot.invalid_ids
    feed["events"][0]["broadcast_source"] = "https://example.invalid/tv"
    snapshot = parse_feed(json.dumps(feed))
    show = show_from_feed(snapshot.events[0], "sample", snapshot.feed_id)
    assert show.broadcast_start == datetime(2027, 1, 30, 1, 0, tzinfo=UTC)
    assert show.start == datetime(2027, 1, 23, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"feed_version": 2}, "feed_version"),
        ({"feed_id": "Bad Id"}, "feed_id"),
        ({"updated_at": "2027-01-01"}, "updated_at"),
        ({"events": {}}, "events"),
        ({"extra": 1}, "unknown top-level"),
    ],
)
def test_feed_level_problems_reject_the_snapshot(change: dict[str, Any], message: str) -> None:
    """JSON-02: unknown versions and malformed feeds are rejected as a whole."""
    feed = {**_load("community-feed-synthetic.json"), **change}
    with pytest.raises(FeedError, match=message):
        parse_feed(json.dumps(feed))


def test_duplicate_ids_oversized_and_malformed_feeds_are_rejected() -> None:
    feed = _load("community-feed-synthetic.json")
    duplicated = {**feed, "events": [*feed["events"], feed["events"][0]]}
    with pytest.raises(FeedError, match="duplicate"):
        parse_feed(json.dumps(duplicated))
    many = {**feed, "events": [feed["events"][1]] * 1001}
    with pytest.raises(FeedError, match="more than 1000"):
        parse_feed(json.dumps(many))
    for body in (b"", b"not json", b"[1, 2]", b"[" * 100_000):
        with pytest.raises(FeedError):
            parse_feed(body)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("start", "2027-01-22T19:00:00"),  # no offset
        ("start", "2027-01-22T19:00:00-04:00"),  # wrong offset for Toronto in January
        ("start", "2027-01-23T19:00:00-05:00"),  # not on venue_date
        ("timezone", "Mars/Olympus"),
        ("venue_date", "2027-02-30"),
        ("end", "2027-01-22T18:00:00-05:00"),  # before the bell
        ("doors_time", "2027-01-22T19:30:00-05:00"),  # after the bell
        ("status", "live"),
        ("kind", "ppv"),
        ("source_url", "http://example.invalid/e"),
        ("source_url", "https://user:pass@example.invalid/e"),
        ("ticket_url", "javascript:alert(1)"),
        ("name", "<script>alert(1)</script>"),
        ("name", "x" * 201),
        ("announced_matches", [{"participants": ["Only one"]}]),
        ("announced_matches", [{"participants": ["A", "B"], "result": "A won"}]),
    ],
)
def test_invalid_events_are_skipped_alone(field: str, value: Any) -> None:
    """JSON-02/SAFE-02: record-level isolation, the other events stay."""
    feed = copy.deepcopy(_load("community-feed-synthetic.json"))
    feed["events"][0][field] = value
    snapshot = parse_feed(json.dumps(feed))
    assert snapshot.invalid_ids == {"synthetic-timed-001"}
    assert [e.id for e in snapshot.events] == ["synthetic-tba-002", "synthetic-cancelled-003"]
    assert "example.invalid" not in " ".join(snapshot.problems)


def test_explicit_utc_start_is_accepted_when_the_venue_date_matches() -> None:
    feed = copy.deepcopy(_load("community-feed-synthetic.json"))
    feed["events"][0].update(start="2027-01-23T00:00:00Z", end=None, doors_time=None)
    show = _feed_shows(feed)["synthetic-timed-001"]
    assert show.start == datetime(2027, 1, 23, 0, 0, tzinfo=UTC)


def test_explicit_midnight_is_a_real_time() -> None:
    """ICS-01 (feed side): a published midnight is not TheSportsDB's sentinel."""
    feed = copy.deepcopy(_load("community-feed-synthetic.json"))
    feed["events"][0].update(
        venue_date="2027-01-23", start="2027-01-23T00:00:00-05:00", end=None, doors_time=None
    )
    show = _feed_shows(feed)["synthetic-timed-001"]
    assert show.start == datetime(2027, 1, 23, 5, 0, tzinfo=UTC) and show.time_confirmed


# --- time zones and DST ------------------------------------------------------------


def test_dst_gaps_and_overlaps_are_never_guessed() -> None:
    """TIME-05."""
    with pytest.raises(LocalTimeError, match="nonexistent"):
        local_to_utc(date(2027, 3, 14), time(2, 30), "America/Toronto")
    with pytest.raises(LocalTimeError, match="ambiguous"):
        local_to_utc(date(2027, 11, 7), time(1, 30), "America/Toronto")
    first = local_to_utc(date(2027, 11, 7), time(1, 30), "America/Toronto", fold=0)
    second = local_to_utc(date(2027, 11, 7), time(1, 30), "America/Toronto", fold=1)
    assert (second - first).total_seconds() == 3600
    with pytest.raises(LocalTimeError, match="unknown_zone"):
        local_to_utc(date(2027, 1, 1), time(19), "Nowhere/City")
    assert local_to_utc(date(2027, 7, 1), time(19), "America/Toronto") == datetime(
        2027, 7, 1, 23, 0, tzinfo=UTC
    )


# --- ICS -------------------------------------------------------------------------

ICS = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//Test//EN\r
BEGIN:VEVENT\r
UID:all-day@test\r
DTSTART;VALUE=DATE:20270123\r
DTEND;VALUE=DATE:20270124\r
SUMMARY:GPW gala\r
LOCATION:Chevaliers de Colomb\\, Gatineau\r
DESCRIPTION:Winner: someone (never read)\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:zoned@test\r
DTSTART;TZID=America/Toronto:20270122T193000\r
DTEND;TZID=America/Toronto:20270122T223000\r
SUMMARY:No Time To Die\r
URL:https://example.invalid/c4\r
BEGIN:VALARM\r
TRIGGER:-PT1H\r
SUMMARY:Alarm (ignored)\r
END:VALARM\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:midnight@test\r
DTSTART:20270201T050000Z\r
SUMMARY:Midnight special\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:weekly@test\r
DTSTART;TZID=America/Toronto:20270105T200000\r
RRULE:FREQ=WEEKLY\r
SUMMARY:Weekly TV\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:weekly@test\r
RECURRENCE-ID;TZID=America/Toronto:20270112T200000\r
DTSTART;TZID=America/Toronto:20270112T210000\r
SUMMARY:Weekly TV (moved)\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:cancelled@test\r
DTSTART;TZID=America/Toronto:20270130T190000\r
STATUS:CANCELLED\r
SUMMARY:Cancelled show\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:floating@test\r
DTSTART:20270206T190000\r
SUMMARY:Floating time\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:gap@test\r
DTSTART;TZID=America/Toronto:20270314T023000\r
SUMMARY:In the DST gap\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:custom-zone@test\r
DTSTART;TZID=Custom Eastern:20270220T190000\r
SUMMARY:Custom zone\r
END:VEVENT\r
END:VCALENDAR\r
"""


def _ics_shows(default_zone: str | None) -> dict[str, Show]:
    calendar = parse_ics(ICS.encode(), default_zone=default_zone)
    return {
        event.summary: show_from_ics(event, "sample", default_zone) for event in calendar.events
    }


def test_ics_dates_zones_and_midnight() -> None:
    """ICS-01."""
    shows = _ics_shows("America/Toronto")
    gala = shows["GPW gala"]
    assert gala.start is None and gala.local_date == date(2027, 1, 23)
    assert gala.venue == "Chevaliers de Colomb, Gatineau" and gala.card == ""
    zoned = shows["No Time To Die"]
    assert zoned.start == datetime(2027, 1, 23, 0, 30, tzinfo=UTC)
    assert zoned.explicit_end == datetime(2027, 1, 23, 3, 30, tzinfo=UTC)
    assert zoned.url == "https://example.invalid/c4"
    midnight = shows["Midnight special"]
    assert midnight.start == datetime(2027, 2, 1, 5, 0, tzinfo=UTC)
    assert midnight.local_date == date(2027, 2, 1) and midnight.time_confirmed
    assert shows["Floating time"].start == datetime(2027, 2, 7, 0, 0, tzinfo=UTC)
    # DST gap and unknown TZID: date only, never a guessed time.
    assert shows["In the DST gap"].start is None
    assert shows["Custom zone"].start is None
    assert shows["Cancelled show"].event_status == "cancelled"
    assert "Alarm (ignored)" not in shows


def test_ics_recurrence_is_bounded_and_identity_stable() -> None:
    """ICS-02: RRULE masters are skipped and counted; overrides keep their identity."""
    calendar = parse_ics(ICS.encode(), default_zone=None)
    assert calendar.skipped_recurring == 1
    assert calendar.time_unknown == 3  # floating without a zone, DST gap, custom TZID
    moved = next(e for e in calendar.events if e.recurrence_id)
    first = show_from_ics(moved, "sample", None)
    again = show_from_ics(parse_ics(ICS.encode()).events[3], "sample", None)
    assert first.id == again.id and first.id.startswith("ics:sample:")
    assert _ics_shows(None)["Floating time"].start is None


def test_ics_limits() -> None:
    event = "BEGIN:VEVENT\nUID:{0}\nDTSTART;VALUE=DATE:20270101\nSUMMARY:S{0}\nEND:VEVENT\n"
    body = "BEGIN:VCALENDAR\n" + "".join(event.format(i) for i in range(1001)) + "END:VCALENDAR\n"
    with pytest.raises(ValueError, match="more than 1000"):
        parse_ics(body)
    with pytest.raises(ValueError, match="not an iCalendar"):
        parse_ics("<html>nope</html>")


# --- manual events -------------------------------------------------------------


def _manual(**extra: Any) -> dict[str, Any]:
    return {
        "id": "0" * 32,
        "name": "No Time To Die",
        "venue_date": "2027-01-22",
        "start_time": "19:30",
        "timezone": "America/Toronto",
        **extra,
    }


def test_manual_event_is_a_show() -> None:
    show = show_from_manual(_manual(doors_time="18:30", end_time="00:30"), "c4_ca")
    assert show is not None
    assert show.id == "manual:c4_ca:" + "0" * 32
    assert show.source_provider == "manual" and show.url is None
    assert show.start == datetime(2027, 1, 23, 0, 30, tzinfo=UTC)
    assert show.doors == datetime(2027, 1, 22, 23, 30, tzinfo=UTC)
    # An end before the bell is after midnight.
    assert show.explicit_end == datetime(2027, 1, 23, 5, 30, tzinfo=UTC)
    payload = show_payload(show, tz=TORONTO, now=NOW, show_results=False)
    assert payload["url"] is None and payload["source_url"] is None
    assert payload["source_provider"] == "manual"
    assert payload["promotion_logo"] is None and payload["image"] is None
    text = calendar_description(show, show_results=False, tz=TORONTO)
    assert "Source: Entered manually in Wrestling Tracker" in text
    assert "thesportsdb" not in text.casefold()
    assert "Doors: 2027-01-22 18:30 EST" in text


def test_manual_event_without_time_is_all_day() -> None:
    show = show_from_manual(_manual(start_time=None, doors_time="18:00"), "gatineau_pro_ca")
    assert show is not None and show.start is None and show.end is None
    assert show.doors is None or show.doors.date() == date(2027, 1, 22)


def test_unusable_manual_records_are_ignored() -> None:
    assert show_from_manual({"id": "x", "name": "a", "venue_date": "2027-01-01"}, "k") is None
    assert show_from_manual(_manual(venue_date="nope"), "k") is None
    # A stored time that became impossible is shown date-only, not guessed.
    show = show_from_manual(_manual(venue_date="2027-03-14", start_time="02:30"), "k")
    assert show is not None and show.start is None


# --- spoilers and cards ------------------------------------------------------------


@pytest.mark.parametrize(
    "card",
    [
        "Main event\nA vs. B\n\nA defeated B by pinfall",
        "Gala du 23 janvier\nA vs. B\n\nA a défait B par tombé",
        "Résultats : A conserve son titre",
        "Victoire de A par soumission",
        "Winner: A",
    ],
)
def test_result_text_is_hidden_for_independent_shows(card: str) -> None:
    """CARD-02: English and French result wording."""
    show = show_from_manual(_manual(card=card), "k")
    assert show is not None
    payload = show_payload(show, tz=TORONTO, now=NOW, show_results=False)
    assert payload["card_hidden_spoiler"] is True
    assert payload["card"] is None and payload["matches"] == [] and payload["notes"] == []
    assert card.rsplit("\n", maxsplit=1)[-1] not in calendar_description(show, show_results=False)


def test_announced_card_and_unknown_card() -> None:
    """CARD-01: announced matches only; no card is a normal empty state."""
    show = show_from_manual(_manual(card="Title match\nA (c) vs. B\n\nC vs. D vs. E"), "k")
    assert show is not None
    payload = show_payload(show, tz=TORONTO, now=NOW, show_results=False)
    assert payload["match_count"] == 2
    assert payload["matches"][1]["participants"] == ["C", "D", "E"]
    empty = show_from_manual(_manual(), "k")
    assert empty is not None
    payload = show_payload(empty, tz=TORONTO, now=NOW, show_results=False)
    assert payload["card_available"] is False and payload["matches"] == []
    assert card_from_matches([(None, ["A vs. B", "C"])]) == "A / B vs. C"


def test_legacy_payload_gains_only_additive_keys() -> None:
    """LEG-01: TheSportsDB shows keep every value; new keys say where they come from."""
    show = normalize_event(events("day-wwe-2026-12-22.json")[0])
    assert show is not None and show.is_sportsdb
    payload = show_payload(show, tz=TORONTO, now=NOW, show_results=False)
    assert payload["url"] == f"https://www.thesportsdb.com/event/{show.id}"
    assert payload["source_provider"] == "thesportsdb"
    assert payload["source_url"] == payload["url"]
    assert payload["event_status"] is None and payload["end_confirmed"] is False
    assert show.logo is not None  # NXT keeps its show logo.
    assert "Source: https://www.thesportsdb.com/event/" in calendar_description(
        show, show_results=False
    )
    restored = Show.from_storage(json.loads(json.dumps(show.to_storage())))
    assert restored == show
    # A cache written by 0.5.2 (no new fields) still loads.
    old = {k: v for k, v in show.to_storage().items() if k not in {"source_provider", "doors"}}
    assert Show.from_storage(old) == show
