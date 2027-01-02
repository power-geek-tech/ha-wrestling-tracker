"""Shows: parsing TheSportsDB events, classifying, filtering, serializing.

Pure Python (no Home Assistant imports) so it can be tested in isolation.

The normalization rules (unknown-time detection, show kinds guessed from the
name, estimated durations) are adapted from gladys-wrestling-events by William
Deren, licensed under the Apache License 2.0; modified and ported to Python.

What TheSportsDB actually returns (verified against the live API, 2026-12-20):

* ``strTimestamp`` is a UTC instant without offset. ``strTime`` is the UTC
  time, ``dateEventLocal``/``strTimeLocal`` the date and time at the venue.
* A show whose time is not known yet is stored at ``00:00:00`` UTC with an
  empty ``strTimeLocal``; its ``dateEvent`` is then the calendar day of the
  show at the venue, not a real midnight-UTC start.
* ``strDescriptionEN`` holds the announced card, usually blocks of
  "stipulation line / A vs. B line" separated by blank lines, but sometimes
  promotional prose with no matches at all.
* ``strResult`` holds results, and it is filled in for *taped* shows before
  they air (seen for NXT more than a week ahead). It is never read unless the
  user turns results on.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .const import DURATION_HOURS, KIND_SPECIAL, KIND_TOUR, KIND_WEEKLY
from .promotions import promotion_by_key, promotion_by_league
from .show_logos import ShowLogo, logo_for, normalize_series

MAX_TEXT = 4000
MAX_NAME = 200

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Invisible characters TheSportsDB sometimes has in names ("TNA\u200b Thursday Night iMPACT").
_INVISIBLE_RE = re.compile("[\u200b-\u200f\u2060\ufeff\u00ad]")
_MIDNIGHT_RE = re.compile(r"^00:00(:00)?$")
_IMAGE_RE = re.compile(
    r"^https://(r2|www)\.thesportsdb\.com/images/media/[a-z0-9_/\-]+\.(jpg|jpeg|png|webp)$",
    re.IGNORECASE,
)
_VIDEO_RE = re.compile(r"^https://(www\.)?(youtube\.com|youtu\.be)/\S+$", re.IGNORECASE)

# Kinds, guessed from the name (TheSportsDB does not say).
_NUMBERED_RE = re.compile(r"#\s?\d+")
_WEEKDAY_RE = re.compile(
    r"^(lunes|martes|mi[eé]rcoles|jueves|viernes|s[aá]bados?|domingos?|super viernes|"
    r"arena m[eé]xico)\b",
    re.IGNORECASE,
)
# "Night 1" stays special: the two nights of WrestleMania are not a tour.
_TOUR_RE = re.compile(r"\b(day|tag|jour|d[ií]a)\s*\d+\b", re.IGNORECASE)
# Numbered, but a special: WWE's Saturday Night's Main Event is listed as
# "Saturday Nights Main Event #7".
_SPECIAL_SERIES_RE = re.compile(r"^saturday night'?s main event\b", re.IGNORECASE)
_SERIES_RE = re.compile(r"^(.*?)\s*#\s?\d+")

# Card parsing.
_VS_RE = re.compile(r"\s+vs\.?\s+", re.IGNORECASE)
_HAS_VS_RE = re.compile(r"\bvs\.?(\s|$)", re.IGNORECASE)
# Common result wording in otherwise unstructured card descriptions.
_RESULT_HINT_RE = re.compile(
    r"\b(?:defeats?|defeated|retains?|retained|pins|pinned|submitted|"
    r"(?:wins?|won)\s+(?:by|via|(?:the\s+)?(?:match|title|championship))|"
    r"(?:ends?|ended)\s+in\s+(?:a\s+)?(?:draw|no contest))\b"
    r"|\bdef\.(?=\s|$)|\(\d{1,2}:\d{2}\)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
# Extra result and recap wording checked for independent and custom sources
# only (French-language promotions, "Winner:" recaps). The legacy heuristic
# above is unchanged for TheSportsDB shows.
_RESULT_HINT_EXTRA_RE = re.compile(
    r"\b(?:d[ée]fait|a\s+d[ée]fait|l['\u2019]emporte|"
    r"remport(?:e|ent|é|ée)\s+(?:le|la|les|leur|son|sa)?\s*(?:match|combat|titre|ceinture|"
    r"championnat|victoire)|"
    r"conserv(?:e|ent|é|ée)\s+(?:son|sa|leur|le|la|les)\s+(?:titre|ceinture|championnat)|"
    r"victoire\s+(?:de|par|pour|d['\u2019])|"
    r"par\s+(?:tomb[ée]|soumission|d[ée]compte|disqualification|k\.?o)|"
    r"gagnant(?:e|s|es)?\s*:|vainqueur|winners?\s*:|results?\s*:|r[ée]sultats?\s*:)",
    re.IGNORECASE | re.MULTILINE,
)


def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _clean_multiline(value: Any) -> str:
    """Normalize line endings, trim lines, collapse runs of blank lines."""
    text = _clean(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    return "\n".join(out).strip()[:MAX_TEXT]


def kind_of(name: str) -> str:
    """Guess the kind of a show from its name.

    >>> kind_of("RAW #1753")
    'weekly'
    >>> kind_of("Road To Tokyo Dome Day 2")
    'tour'
    >>> kind_of("Royal Rumble")
    'special'
    """
    value = (name or "").strip()
    if _SPECIAL_SERIES_RE.search(value):
        return KIND_SPECIAL
    if _NUMBERED_RE.search(value) or _WEEKDAY_RE.search(value):
        return KIND_WEEKLY
    if _TOUR_RE.search(value):
        return KIND_TOUR
    return KIND_SPECIAL


def series_of(name: str) -> str | None:
    """Return the series of a numbered show ("RAW #1753" -> "RAW")."""
    match = _SERIES_RE.match((name or "").strip())
    if not match:
        return None
    series = match.group(1).strip()
    return series or None


@dataclass(slots=True)
class Match:
    """One announced match, exactly as the card text gives it."""

    title: str | None
    participants: list[str]
    text: str

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly dict."""
        return {"title": self.title, "participants": self.participants, "text": self.text}


@dataclass(slots=True)
class Card:
    """A parsed card: matches where "A vs. B" lines exist, other text as notes."""

    matches: list[Match] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def parse_card(text: str) -> Card:
    """Split a card into matches and notes. Never invents a match.

    A block (separated by blank lines) with an "A vs. B" line becomes a match:
    the "vs." line gives the participants and any other lines of the block
    the title (stipulation, championship). A block without "vs." is a note
    (promo text, segments).
    """
    card = Card()
    if not text:
        return card
    for block in re.split(r"\n\s*\n", text):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        vs_lines = [i for i, line in enumerate(lines) if _HAS_VS_RE.search(line)]
        if not vs_lines:
            card.notes.append(" ".join(lines))
            continue
        # Several "vs." lines in one block: one match each, the lines before
        # the first one are the title of the first.
        start = 0
        for index in vs_lines:
            title_lines = lines[start:index]
            line = lines[index]
            participants = [part.strip() for part in _VS_RE.split(line) if part.strip()]
            card.matches.append(
                Match(
                    title=" ".join(title_lines) or None,
                    participants=participants,
                    text=line,
                )
            )
            start = index + 1
        trailing = lines[start:]
        if trailing:
            card.notes.append(" ".join(trailing))
    return card


def looks_like_results(text: str) -> bool:
    """Whether a card text appears to contain results (spoiler heuristic)."""
    return bool(text) and bool(_RESULT_HINT_RE.search(text))


def looks_like_results_any(text: str) -> bool:
    """The stricter heuristic used for independent and custom sources."""
    return looks_like_results(text) or (bool(text) and bool(_RESULT_HINT_EXTRA_RE.search(text)))


def card_has_results(show: Show) -> bool:
    """Spoiler check of a show's card, by source (legacy shows unchanged)."""
    if show.source_provider is None:
        return looks_like_results(show.card)
    return looks_like_results_any(show.card)


def _image(raw: dict[str, Any], key: str) -> str | None:
    value = _clean(raw.get(key))
    return value if _IMAGE_RE.match(value) else None


@dataclass(slots=True)
class Show:
    """A show, as the integration keeps it (and stores it in the cache)."""

    id: str
    promotion: str
    name: str
    kind: str
    series: str | None
    # UTC start when TheSportsDB knows the time, else None.
    start: datetime | None
    # The day TheSportsDB files the show under (UTC day; for an untimed show
    # this is the day at the venue).
    date: date
    # The day at the venue.
    local_date: date
    venue: str | None
    city: str | None
    country: str | None
    card: str
    thumb: str | None
    poster: str | None
    square: str | None
    fanart: str | None
    banner: str | None
    promotion_logo: str | None
    postponed: bool
    status: str | None
    # Only filled when the user enabled results (spoilers).
    result: str | None = None
    video: str | None = None
    watch_country: str | None = None
    watch_provider: str | None = None
    watch_url: str | None = None
    watch_schedule: str | None = None
    broadcast_start: datetime | None = None
    broadcast_source: str | None = None
    broadcast_country: str | None = None
    broadcast_channels: list[str] = field(default_factory=list)
    venue_time: str | None = None
    venue_source: str | None = None
    venue_status: str | None = None
    ticket_url: str | None = None
    # --- independent and custom sources (0.6.0); all None for TheSportsDB ---
    # Where the show comes from: None is TheSportsDB (the legacy provider).
    source_provider: str | None = None
    # Public page of the event at its source (never a private feed URL).
    source_url: str | None = None
    # IANA time zone of the venue, when the source gives one.
    time_zone: str | None = None
    # Doors open (UTC). Never used as the bell time.
    doors: datetime | None = None
    # End time published by the source (UTC), else the estimate is used.
    explicit_end: datetime | None = None
    # scheduled, postponed, cancelled or rescheduled, as the source says.
    event_status: str | None = None

    @property
    def is_sportsdb(self) -> bool:
        """Whether the show comes from TheSportsDB (legacy behavior applies)."""
        return self.source_provider is None

    @property
    def logo(self) -> ShowLogo | None:
        """The show's branding, including for unnumbered episodes."""
        if not self.is_sportsdb:
            return None
        return logo_for(self.promotion, self.series, self.name)

    @property
    def show_key(self) -> str | None:
        """Stable card filter for a known show or a provider-numbered series."""
        if logo := self.logo:
            return logo.key
        if self.series and (series := normalize_series(self.series)):
            return f"{self.promotion}_{series.replace(' ', '_')}"
        return None

    @property
    def time_confirmed(self) -> bool:
        """Whether the start time is known."""
        return self.start is not None

    @property
    def venue_schedule_on_hold(self) -> bool:
        """Whether the original in-person time should stop driving automations."""
        return (
            self.postponed
            or self.venue_status in ("cancelled", "postponed")
            or self.event_status in ("cancelled", "postponed")
        )

    @property
    def end_confirmed(self) -> bool:
        """Whether the end time was published by the source."""
        return self.start is not None and self.explicit_end is not None

    @property
    def end(self) -> datetime | None:
        """End: the published one, else an estimate (TheSportsDB has none)."""
        if self.start is None:
            return None
        if self.explicit_end is not None and self.explicit_end > self.start:
            return self.explicit_end
        return self.start + timedelta(hours=DURATION_HOURS.get(self.kind, 3))

    @property
    def url(self) -> str | None:
        """Public page of the show: TheSportsDB, else the source's (or None)."""
        if self.is_sportsdb:
            return f"https://www.thesportsdb.com/event/{self.id}"
        return self.source_url

    @property
    def image(self) -> str | None:
        """Best event artwork: the 16:9 thumb, else the poster, else others."""
        return self.thumb or self.poster or self.square or self.fanart or self.banner

    @property
    def location(self) -> str | None:
        """Venue, city, country, joined; None when none is known."""
        parts = [p for p in (self.venue, self.city, self.country) if p]
        # The city often already ends with the country or state.
        return ", ".join(dict.fromkeys(parts)) or None

    def day(self, tz: tzinfo) -> date:
        """The day of the show in a time zone (the venue day when untimed)."""
        if self.start is None:
            return self.local_date
        return self.start.astimezone(tz).date()

    def is_upcoming(self, now: datetime, tz: tzinfo) -> bool:
        """Whether the show is still to come or (estimated) on now."""
        if self.start is None:
            return self.local_date >= now.astimezone(tz).date()
        end = self.end
        assert end is not None
        return end > now

    def is_live(self, now: datetime) -> bool:
        """Whether now is between the start and the *estimated* end."""
        return self.start is not None and self.start <= now < (self.end or self.start)

    # --- storage -----------------------------------------------------------

    def to_storage(self) -> dict[str, Any]:
        """Serialize for the cache."""
        data = asdict(self)
        data["start"] = self.start.isoformat() if self.start else None
        data["broadcast_start"] = self.broadcast_start.isoformat() if self.broadcast_start else None
        data["doors"] = self.doors.isoformat() if self.doors else None
        data["explicit_end"] = self.explicit_end.isoformat() if self.explicit_end else None
        data["date"] = self.date.isoformat()
        data["local_date"] = self.local_date.isoformat()
        return data

    @classmethod
    def from_storage(cls, data: dict[str, Any]) -> Show | None:
        """Deserialize from the cache; None when the record is unusable."""
        try:
            values = dict(data)
            values["start"] = (
                datetime.fromisoformat(values["start"]) if values.get("start") else None
            )
            for key in ("broadcast_start", "doors", "explicit_end"):
                values[key] = datetime.fromisoformat(values[key]) if values.get(key) else None
            values["date"] = date.fromisoformat(values["date"])
            values["local_date"] = date.fromisoformat(values["local_date"])
            known = {f for f in cls.__dataclass_fields__}
            return cls(**{k: v for k, v in values.items() if k in known})
        except KeyError, TypeError, ValueError:
            return None


def normalize_event(
    raw: Any,
    *,
    include_results: bool = False,
    promotion_for_league: Callable[[Any], Any] | None = None,
) -> Show | None:
    """Turn one item of TheSportsDB ``events`` into a Show.

    Returns None for an unusable event (no id, no name, no valid date, or not
    one of our promotions). Missing optional fields become None, never a
    guessed value. ``promotion_for_league`` resolves league ids of custom
    TheSportsDB promotions too (default: the built-in ones).
    """
    if not isinstance(raw, dict):
        return None
    promotion = (promotion_for_league or promotion_by_league)(raw.get("idLeague"))
    event_id = _clean(str(raw.get("idEvent") or ""))
    name = _INVISIBLE_RE.sub("", _clean(raw.get("strEvent")))
    name = re.sub(r"\s+", " ", name).strip()[:MAX_NAME]
    day = _clean(raw.get("dateEvent"))
    if promotion is None or not event_id.isdigit() or not name or not _DATE_RE.match(day):
        return None
    try:
        show_date = date.fromisoformat(day)
    except ValueError:
        return None

    start: datetime | None = None
    timestamp = _clean(raw.get("strTimestamp"))
    time_utc = _clean(raw.get("strTime"))
    time_local = _clean(raw.get("strTimeLocal"))
    if timestamp:
        try:
            parsed = datetime.fromisoformat(timestamp)
        except ValueError:
            parsed = None
        if parsed is not None:
            parsed = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
            # Midnight UTC with no local time is TheSportsDB's "time unknown".
            unknown = bool(_MIDNIGHT_RE.match(time_utc) or not time_utc) and not time_local
            if not unknown:
                start = parsed.astimezone(UTC)

    local_raw = _clean(raw.get("dateEventLocal"))
    try:
        local_date = date.fromisoformat(local_raw) if _DATE_RE.match(local_raw) else show_date
    except ValueError:
        local_date = show_date

    card = _clean_multiline(raw.get("strDescriptionEN"))
    result = _clean_multiline(raw.get("strResult")) if include_results else ""
    video = _clean(raw.get("strVideo")) if include_results else ""
    status = _clean(raw.get("strStatus")) or None

    return Show(
        id=event_id,
        promotion=promotion.key,
        name=name,
        kind=kind_of(name),
        series=series_of(name),
        start=start,
        date=show_date,
        local_date=local_date,
        venue=_clean(raw.get("strVenue")) or None,
        city=_clean(raw.get("strCity")) or None,
        country=_clean(raw.get("strCountry")) or None,
        card=card,
        thumb=_image(raw, "strThumb"),
        poster=_image(raw, "strPoster"),
        square=_image(raw, "strSquare"),
        fanart=_image(raw, "strFanart"),
        banner=_image(raw, "strBanner"),
        promotion_logo=_image(raw, "strLeagueBadge"),
        postponed=_clean(raw.get("strPostponed")).lower() == "yes",
        status=status if include_results else None,
        result=result or None,
        video=video if _VIDEO_RE.match(video) else None,
    )


@dataclass(frozen=True, slots=True)
class Filters:
    """What the user wants to see."""

    promotions: frozenset[str] | None = None
    kinds: frozenset[str] | None = None
    hidden_series: frozenset[str] = frozenset()

    def accepts(self, show: Show) -> bool:
        """Whether a show passes the filters (empty filters accept all)."""
        if self.promotions and show.promotion not in self.promotions:
            return False
        if self.kinds and show.kind not in self.kinds:
            return False
        return not (show.series and show.series.casefold() in self.hidden_series)


def sort_key(show: Show, tz: tzinfo) -> tuple[date, int, float, str]:
    """By day, then timed shows by start, then untimed ones, then by name."""
    if show.start is None:
        return (show.day(tz), 1, 0.0, show.name)
    return (show.day(tz), 0, show.start.timestamp(), show.name)


def upcoming(
    shows: list[Show],
    *,
    now: datetime,
    tz: tzinfo,
    filters: Filters,
    days: int | None = None,
    include_broadcast: bool = False,
) -> list[Show]:
    """The shows still to come (or on now), soonest first."""
    today = now.astimezone(tz).date()
    last = today + timedelta(days=days) if days is not None else None

    def key(show: Show) -> tuple[date, int, float, str]:
        if include_broadcast and (start := show.broadcast_start):
            return start.astimezone(tz).date(), 0, start.timestamp(), show.name
        return sort_key(show, tz)

    result = [
        show
        for show in shows
        if filters.accepts(show)
        and (
            show.is_upcoming(now, tz)
            or (include_broadcast and show.broadcast_start and show.broadcast_start > now)
        )
        and (last is None or key(show)[0] <= last)
    ]
    result.sort(key=key)
    return result


def show_payload(
    show: Show,
    *,
    tz: tzinfo,
    now: datetime,
    show_results: bool,
    include_card: bool = True,
    promotion: Any = None,
    source_status: tuple[datetime | None, bool] | None = None,
) -> dict[str, Any]:
    """The documented, dashboard-friendly view of a show (schema v1).

    Missing values are None (JSON null), never empty strings or guesses.
    ``promotion`` is the runtime promotion (name, badge_url) for promotions
    that are not built in; ``source_status`` the (last success, stale) of the
    show's source.
    """
    promotion = promotion or promotion_by_key(show.promotion)
    logo = show.logo
    card_contains_results = card_has_results(show)
    hidden = not show_results and card_contains_results
    card_text = None if hidden or not show.card else show.card
    payload: dict[str, Any] = {
        "id": show.id,
        "promotion": show.promotion,
        "promotion_name": promotion.name if promotion else show.promotion,
        "name": show.name,
        "kind": show.kind,
        "series": show.series,
        "show_key": show.show_key,
        "show_accent": logo.accent if logo else None,
        "start": show.start.isoformat() if show.start else None,
        "start_local": show.start.astimezone(tz).isoformat() if show.start else None,
        "watch_country": show.watch_country,
        "watch_provider": show.watch_provider,
        "watch_url": show.watch_url,
        "watch_schedule": show.watch_schedule,
        "broadcast_start": show.broadcast_start.isoformat() if show.broadcast_start else None,
        "broadcast_start_local": (
            show.broadcast_start.astimezone(tz).isoformat() if show.broadcast_start else None
        ),
        "broadcast_source": show.broadcast_source,
        "broadcast_country": show.broadcast_country,
        "broadcast_channels": show.broadcast_channels,
        "venue_time": show.venue_time,
        "venue_source": show.venue_source,
        "venue_status": show.venue_status,
        "ticket_url": show.ticket_url,
        "end_estimated": show.end.isoformat() if show.end else None,
        "date": show.day(tz).isoformat(),
        "venue_date": show.local_date.isoformat(),
        "time_confirmed": show.time_confirmed,
        "all_day": not show.time_confirmed,
        "live_estimated": show.is_live(now),
        "venue": show.venue,
        "city": show.city,
        "country": show.country,
        "location": show.location,
        "image": show.image,
        "image_medium": f"{show.image}/medium" if show.image else None,
        "thumb": show.thumb,
        "poster": show.poster,
        "promotion_logo": show.promotion_logo or (promotion.badge_url if promotion else None),
        "show_logo": logo.url if logo else None,
        "show_logo_local": logo.local_url if logo else None,
        "show_logo_credit": logo.credit() if logo else None,
        "url": show.url,
        "postponed": show.postponed,
        "card_available": bool(show.card) and not hidden,
        "card_hidden_spoiler": hidden,
        "card_contains_results": card_contains_results,
        # --- additive keys (0.6.0) ---
        "source_provider": show.source_provider or "thesportsdb",
        "source_url": show.url,
        "source_last_success": (
            source_status[0].isoformat() if source_status and source_status[0] else None
        ),
        "source_stale": bool(source_status and source_status[1]),
        "venue_timezone": show.time_zone,
        "start_venue_local": _in_zone(show.start, show.time_zone),
        "doors_time": show.doors.isoformat() if show.doors else None,
        "doors_time_local": show.doors.astimezone(tz).isoformat() if show.doors else None,
        "end_confirmed": show.end_confirmed,
        "event_status": show.event_status,
    }
    if include_card:
        card = parse_card(card_text or "")
        payload["card"] = card_text
        payload["matches"] = [m.as_dict() for m in card.matches]
        payload["match_count"] = len(card.matches)
        payload["notes"] = card.notes
    if show_results:
        payload["status"] = show.status
        payload["result"] = show.result
        payload["video"] = show.video
    return payload


def _in_zone(instant: datetime | None, zone: str | None) -> str | None:
    """An instant in an IANA zone, ISO; None when either is unknown."""
    if instant is None or not zone:
        return None
    try:
        return instant.astimezone(ZoneInfo(zone)).isoformat()
    except ZoneInfoNotFoundError, ValueError:
        return None


_PROVIDER_SOURCE_TEXT = {
    "manual": "Entered manually in Wrestling Tracker",
    "ics_feed": "Calendar feed (ICS)",
    "json_feed": "Event feed (JSON)",
    "ha_calendar": "Home Assistant calendar",
}


def calendar_description(show: Show, *, show_results: bool, tz: tzinfo = UTC) -> str:
    """Text of a calendar event: the card (spoiler-safe), the kind, the source."""
    if not show.is_sportsdb:
        return _independent_description(show, show_results=show_results, tz=tz)
    lines: list[str] = []
    hidden = not show_results and looks_like_results(show.card)
    if show.card and not hidden:
        lines.append(show.card)
    elif hidden:
        lines.append("Card hidden: it appears to contain results (spoiler protection).")
    else:
        lines.append("No card announced yet.")
    if show_results and show.result:
        lines += ["", "Results:", show.result]
    lines.append("")
    labels = {KIND_WEEKLY: "Weekly TV", KIND_TOUR: "Tour show", KIND_SPECIAL: "Major event"}
    lines.append(f"Type: {labels.get(show.kind, show.kind)}")
    if show.start is None:
        lines.append("Start time not announced yet.")
    else:
        lines.append("End time is an estimate.")
    if show.postponed:
        lines.append("Postponed.")
    if show.broadcast_start:
        airtime = show.broadcast_start.astimezone(tz)
        lines.append(
            f"Broadcast ({show.broadcast_country}): {airtime:%Y-%m-%d %H:%M %Z} "
            f"({show.broadcast_source})"
        )
    if show.broadcast_channels:
        lines.append(f"Listed broadcast channels: {', '.join(show.broadcast_channels)}")
    if show.watch_url:
        lines.append(
            f"Viewing guide ({show.watch_country}): {show.watch_provider} — {show.watch_url}"
        )
    if show.venue_time or show.ticket_url or show.venue_status:
        lines.extend(["", "Attending in person"])
    if show.venue_time:
        lines.append(f"Arena listing: {show.venue_time} ({show.venue_source})")
    if show.ticket_url:
        lines.append(f"Tickets: {show.ticket_url}")
    if show.venue_status:
        lines.append(f"Arena status: {show.venue_status} ({show.venue_source})")
    lines.append(f"Source: {show.url}")
    return "\n".join(lines)


def _independent_description(show: Show, *, show_results: bool, tz: tzinfo) -> str:
    """Calendar text of an independent or custom show: only what its source says."""
    lines: list[str] = []
    hidden = not show_results and card_has_results(show)
    if show.card and not hidden:
        lines.append(show.card)
    elif hidden:
        lines.append("Card hidden: it appears to contain results (spoiler protection).")
    else:
        lines.append("No card announced.")
    lines.append("")
    labels = {KIND_WEEKLY: "Weekly TV", KIND_TOUR: "Tour show", KIND_SPECIAL: "Event"}
    lines.append(f"Type: {labels.get(show.kind, show.kind)}")
    if show.start is None:
        lines.append("Start time not announced.")
    elif not show.end_confirmed:
        lines.append("End time is an estimate.")
    if (
        show.start is not None
        and show.time_zone
        and (local := _in_zone(show.start, show.time_zone))
    ):
        lines.append(f"Local time at the venue: {local[11:16]} ({show.time_zone})")
    if show.doors is not None:
        lines.append(f"Doors: {show.doors.astimezone(tz):%Y-%m-%d %H:%M %Z}")
    if show.event_status and show.event_status != "scheduled":
        lines.append(f"Status: {show.event_status.capitalize()}.")
    if show.broadcast_start:
        lines.append(
            f"Broadcast: {show.broadcast_start.astimezone(tz):%Y-%m-%d %H:%M %Z} "
            f"({show.broadcast_source})"
        )
    if show.watch_url:
        lines.append(f"Watch: {show.watch_url}")
    if show.ticket_url:
        lines.append(f"Tickets: {show.ticket_url}")
    source = _PROVIDER_SOURCE_TEXT.get(show.source_provider or "", "Custom source")
    lines.append(f"Source: {show.url}" if show.url else f"Source: {source}")
    return "\n".join(lines)
