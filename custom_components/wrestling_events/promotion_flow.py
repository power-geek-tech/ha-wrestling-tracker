"""Add and manage catalog and custom promotions (config subentries).

Settings → Devices & services → Wrestling Tracker:

* **Add promotion** → from the community catalog, or a custom one. Then pick
  where its events come from: entered manually (no network), a calendar feed
  (ICS URL), an event feed (JSON v1 URL), another Home Assistant calendar
  (read-only), or a TheSportsDB league id. Feeds, calendars and leagues are
  read once for a preview before anything is saved; a failure changes nothing.
* **Reconfigure** a promotion → edit its details (its key and entities stay
  the same), change its source, add, edit or delete manual events, or stop
  following it. Stopping keeps its events; deleting the promotion (Home
  Assistant asks for confirmation) removes it with its manual events.
"""

from __future__ import annotations

from datetime import date, timedelta
import logging
import re
from typing import Any
import uuid

from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigSubentryFlow, SubentryFlowResult
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    DateSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)
from homeassistant.util import dt as dt_util, ssl as ssl_util
import voluptuous as vol

from .api import SportsDbAuthError, SportsDbClient, SportsDbError, SportsDbRateLimitError
from .catalog import CatalogPromotion, load_catalog
from .const import (
    CONF_API_KEY,
    DOMAIN,
    KINDS,
    MAX_CUSTOM_PROMOTIONS,
    MAX_MANUAL_EVENTS,
    ORIGIN_CATALOG,
    ORIGIN_CUSTOM,
    SOURCE_CALENDAR,
    SOURCE_ICS,
    SOURCE_JSON,
    SOURCE_MANUAL,
    SOURCE_SPORTSDB,
    SUBENTRY_PROMOTION,
)
from .feed import public_url
from .fetch import FeedFetcher, FetchError, validate_url
from .independent import MANUAL_STATUSES, manual_times, parse_clock
from .localtime import LocalTimeError, zone
from .models import MAX_TEXT
from .promotions import BY_LEAGUE, PROMOTIONS
from .registry import RESERVED_KEYS, mint_key, subentry_info
from .sources import (
    SourceReadError,
    async_read_calendar,
    preview,
    snapshot_from_ics,
    snapshot_from_json,
)

_LOGGER = logging.getLogger(__name__)
_CATALOG_KEY = f"{DOMAIN}_catalog"
_FEED_KEY_RE = re.compile(r"^[a-z][a-z0-9_:-]{1,99}$")
_FETCH_ERRORS = {
    "invalid_url": "invalid_url",
    "forbidden_address": "forbidden_address",
    "rate_limited": "rate_limited",
    "too_large": "too_large",
    "tls": "tls_error",
}
_TEXT = TextSelector()
_URL = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))


async def async_catalog(hass) -> list[CatalogPromotion]:
    """The bundled catalog, validated once per run."""
    if _CATALOG_KEY not in hass.data:
        reserved = {p.key for p in PROMOTIONS} | RESERVED_KEYS
        hass.data[_CATALOG_KEY] = await hass.async_add_executor_job(load_catalog, reserved)
    return hass.data[_CATALOG_KEY]


def _md_safe(text: str) -> str:
    """Text from a feed shown in a form description (markdown): inert."""
    return re.sub(r"[\[\]()<>!*_`#|\\~\n\r]", " ", text)[:400]


def _short(value: Any, limit: int) -> str | None:
    return value.strip()[:limit] or None if isinstance(value, str) else None


def _own_calendars(hass) -> list[str]:
    return [
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if entry.platform == DOMAIN and entry.domain == "calendar"
    ]


class PromotionSubentryFlow(ConfigSubentryFlow):
    """Create or manage one catalog or custom promotion."""

    def __init__(self) -> None:
        """Init."""
        self._data: dict[str, Any] = {}
        self._catalog: CatalogPromotion | None = None
        self._pending_source: dict[str, Any] | None = None
        self._event_id: str | None = None

    @property
    def _reconfiguring(self) -> bool:
        return self.source == SOURCE_RECONFIGURE

    def _promotion_subentries(self) -> list[Any]:
        return [
            sub
            for sub in self._get_entry().subentries.values()
            if sub.subentry_type == SUBENTRY_PROMOTION
        ]

    # --- add ---------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Catalog or custom."""
        if len(self._promotion_subentries()) >= MAX_CUSTOM_PROMOTIONS:
            return self.async_abort(reason="too_many_promotions")
        return self.async_show_menu(step_id="user", menu_options=["catalog", "custom"])

    async def async_step_catalog(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Follow a promotion of the community catalog."""
        taken = {sub.data.get("key") for sub in self._promotion_subentries()}
        available = [item for item in await async_catalog(self.hass) if item.key not in taken]
        if not available:
            return self.async_abort(reason="catalog_all_added")
        if user_input is not None:
            item = next(i for i in available if i.key == user_input["catalog_key"])
            self._catalog = item
            self._data = {
                "key": item.key,
                "origin": ORIGIN_CATALOG,
                "catalog_key": item.key,
                "name": item.display_name,
                "full_name": item.full_name,
                "abbreviation": item.abbreviation,
                "country": item.country_code,
                "region": item.region,
                "timezone": item.default_timezone,
                "website": item.website_url,
                "enabled": True,
                "events": [],
            }
            return await self.async_step_source()
        notes = " · ".join(f"{item.display_name}: {item.notes}" for item in available if item.notes)
        return self.async_show_form(
            step_id="catalog",
            data_schema=vol.Schema(
                {
                    vol.Required("catalog_key"): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=item.key, label=item.label)
                                for item in available
                            ],
                            mode=SelectSelectorMode.LIST,
                        )
                    )
                }
            ),
            description_placeholders={"notes": _md_safe(notes)},
        )

    async def async_step_custom(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """A promotion that is not in any list."""
        return await self._async_details("custom", user_input)

    async def _async_details(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            name = _short(user_input.get("name"), 100)
            zone_name = _short(user_input.get("timezone"), 80)
            website = _short(user_input.get("website"), 2048)
            own_key = self._data.get("key")
            names = {p.name.casefold() for p in PROMOTIONS} | {
                p.full_name.casefold() for p in PROMOTIONS
            }
            names |= {
                str(sub.data.get("name", "")).casefold()
                for sub in self._promotion_subentries()
                if sub.data.get("key") != own_key
            }
            if not name:
                errors["name"] = "name_required"
            elif name.casefold() in names and not user_input.get("allow_duplicate_name"):
                errors["name"] = "duplicate_name"
            if zone_name and zone(zone_name) is None:
                errors["timezone"] = "unknown_zone"
            if website:
                try:
                    public_url(website, "website")
                except ValueError:
                    errors["website"] = "invalid_link"
            if not errors:
                assert name is not None
                self._data.update(
                    name=name,
                    full_name=_short(user_input.get("full_name"), 200) or name,
                    abbreviation=_short(user_input.get("abbreviation"), 20),
                    country=_short(user_input.get("country"), 100),
                    region=_short(user_input.get("region"), 150),
                    timezone=zone_name,
                    website=website,
                )
                if self._reconfiguring:
                    return self._async_save()
                taken = [str(sub.data.get("key")) for sub in self._promotion_subentries()]
                self._data.update(
                    key=mint_key(name, taken), origin=ORIGIN_CUSTOM, enabled=True, events=[]
                )
                return await self.async_step_source()
        current = {**self._data, **(user_input or {})}
        current.setdefault("timezone", str(self.hass.config.time_zone))
        schema = vol.Schema(
            {
                vol.Required("name"): _TEXT,
                vol.Optional("full_name"): _TEXT,
                vol.Optional("abbreviation"): _TEXT,
                vol.Optional("country"): _TEXT,
                vol.Optional("region"): _TEXT,
                vol.Optional("timezone"): _TEXT,
                vol.Optional("website"): _URL,
                vol.Optional("allow_duplicate_name", default=False): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                schema, {k: v for k, v in current.items() if v is not None}
            ),
            errors=errors,
        )

    # --- source --------------------------------------------------------------

    def _source_modes(self) -> list[str]:
        if self._data.get("origin") == ORIGIN_CATALOG:
            modes = list(self._catalog.source_modes) if self._catalog else [SOURCE_MANUAL]
            if not self._catalog:
                modes = [SOURCE_MANUAL, SOURCE_ICS, SOURCE_JSON, SOURCE_CALENDAR]
            return modes
        return [SOURCE_MANUAL, SOURCE_ICS, SOURCE_JSON, SOURCE_CALENDAR, SOURCE_SPORTSDB]

    async def async_step_source(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Where the events come from."""
        if user_input is not None:
            kind = user_input["source_type"]
            if kind == SOURCE_MANUAL:
                self._pending_source = {"type": SOURCE_MANUAL}
                return self._async_finish()
            if kind in (SOURCE_ICS, SOURCE_JSON):
                self._pending_source = {"type": kind}
                return await self.async_step_remote()
            if kind == SOURCE_CALENDAR:
                return await self.async_step_calendar()
            return await self.async_step_league()
        current = (self._data.get("source") or {}).get("type", SOURCE_MANUAL)
        return self.async_show_form(
            step_id="source",
            data_schema=vol.Schema(
                {
                    vol.Required("source_type", default=current): SelectSelector(
                        SelectSelectorConfig(
                            options=self._source_modes(),
                            mode=SelectSelectorMode.LIST,
                            translation_key="source_type",
                        )
                    )
                }
            ),
            description_placeholders={"name": _md_safe(str(self._data.get("name", "")))},
        )

    def _probe_info(self, source: dict[str, Any]):
        info = subentry_info(None, {**self._data, "source": source, "events": []})
        assert info is not None
        return info

    async def async_step_remote(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """URL of an ICS or JSON feed: read once for a preview."""
        assert self._pending_source is not None
        kind = self._pending_source["type"]
        errors: dict[str, str] = {}
        if user_input is not None:
            url = str(user_input.get("url") or "").strip()
            feed_key = _short(user_input.get("feed_promotion_key"), 100)
            source = {"type": kind, "url": url}
            if kind == SOURCE_JSON and feed_key:
                if not _FEED_KEY_RE.match(feed_key):
                    errors["feed_promotion_key"] = "invalid_feed_key"
                source["feed_promotion_key"] = feed_key
            if not errors:
                try:
                    validate_url(url)
                except FetchError as err:
                    errors["url"] = _FETCH_ERRORS.get(err.reason, "invalid_url")
            if not errors:
                error, placeholders = await self._async_preview_remote(source)
                if error:
                    errors["base"] = error
                else:
                    self._pending_source = source
                    self._preview = placeholders
                    return await self.async_step_preview()
        schema = vol.Schema({vol.Required("url"): _URL})
        if kind == SOURCE_JSON:
            schema = schema.extend({vol.Optional("feed_promotion_key"): _TEXT})
        return self.async_show_form(
            step_id="remote",
            data_schema=schema,
            errors=errors,
            description_placeholders={"kind": "ICS" if kind == SOURCE_ICS else "JSON"},
        )

    async def _async_preview_remote(
        self, source: dict[str, Any]
    ) -> tuple[str | None, dict[str, str]]:
        fetcher = FeedFetcher(ssl_util.get_default_context())
        try:
            result = await fetcher.async_fetch(source["url"])
        except FetchError as err:
            return _FETCH_ERRORS.get(err.reason, "cannot_fetch"), {}
        finally:
            await fetcher.async_close()
        info = self._probe_info(source)
        parser = snapshot_from_ics if source["type"] == SOURCE_ICS else snapshot_from_json
        try:
            snapshot = await self.hass.async_add_executor_job(parser, info, result.body or b"")
        except SourceReadError as err:
            return ("duplicate_ids" if err.reason == "duplicate_ids" else "invalid_feed"), {}
        count, first = preview(snapshot.shows, dt_util.utcnow())
        skipped = sum(snapshot.skipped.values())
        return None, {
            "count": str(count),
            "first": _md_safe(first) or "—",
            "skipped": str(skipped),
        }

    async def async_step_preview(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Confirm after the preview (nothing is saved before this)."""
        if user_input is not None:
            return self._async_finish()
        return self.async_show_form(
            step_id="preview",
            data_schema=vol.Schema({}),
            description_placeholders=getattr(self, "_preview", {}),
        )

    async def async_step_calendar(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Another integration's calendar, read-only."""
        errors: dict[str, str] = {}
        own = _own_calendars(self.hass)
        if user_input is not None:
            entity_id = user_input["entity_id"]
            source = {"type": SOURCE_CALENDAR, "entity_id": entity_id}
            if entity_id in own:
                errors["entity_id"] = "own_calendar"
            else:
                now = dt_util.utcnow()
                try:
                    snapshot = await async_read_calendar(
                        self.hass,
                        self._probe_info(source),
                        now,
                        now + timedelta(days=90),
                    )
                except SourceReadError as err:
                    errors["base"] = (
                        "calendar_missing" if err.reason == "calendar_missing" else "cannot_fetch"
                    )
                else:
                    count, first = preview(snapshot.shows, now)
                    self._pending_source = source
                    self._preview = {
                        "count": str(count),
                        "first": _md_safe(first) or "—",
                        "skipped": "0",
                    }
                    return await self.async_step_preview()
        return self.async_show_form(
            step_id="calendar",
            data_schema=vol.Schema(
                {
                    vol.Required("entity_id"): EntitySelector(
                        EntitySelectorConfig(domain="calendar", exclude_entities=own)
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_league(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """A TheSportsDB league id, checked with TheSportsDB."""
        errors: dict[str, str] = {}
        if user_input is not None:
            league = str(user_input.get("league_id") or "").strip()
            used = {
                str((sub.data.get("source") or {}).get("league_id"))
                for sub in self._promotion_subentries()
                if sub.data.get("key") != self._data.get("key")
            }
            if not league.isdigit() or len(league) > 10:
                errors["league_id"] = "invalid_league"
            elif league in BY_LEAGUE:
                errors["league_id"] = "league_is_builtin"
            elif league in used:
                errors["league_id"] = "league_in_use"
            else:
                client = SportsDbClient(
                    async_get_clientsession(self.hass),
                    self._get_entry().data.get(CONF_API_KEY) or None,
                )
                try:
                    found = await client.async_lookup_league(league)
                except SportsDbRateLimitError:
                    errors["base"] = "rate_limited"
                except SportsDbAuthError:
                    errors["base"] = "invalid_auth"
                except SportsDbError:
                    errors["base"] = "cannot_connect"
                else:
                    if found is None:
                        errors["league_id"] = "league_not_found"
                    else:
                        self._pending_source = {"type": SOURCE_SPORTSDB, "league_id": league}
                        self._preview = {
                            "count": _md_safe(str(found.get("strLeague") or league)),
                            "first": _md_safe(str(found.get("strSport") or "—")),
                            "skipped": "0",
                        }
                        return await self.async_step_league_preview()
        return self.async_show_form(
            step_id="league",
            data_schema=vol.Schema({vol.Required("league_id"): _TEXT}),
            errors=errors,
        )

    async def async_step_league_preview(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Confirm the league TheSportsDB answered."""
        if user_input is not None:
            return self._async_finish()
        return self.async_show_form(
            step_id="league_preview",
            data_schema=vol.Schema({}),
            description_placeholders=getattr(self, "_preview", {}),
        )

    def _async_finish(self) -> SubentryFlowResult:
        assert self._pending_source is not None
        self._data["source"] = self._pending_source
        if self._reconfiguring:
            return self._async_save()
        return self.async_create_entry(
            title=self._data["name"], data=self._data, unique_id=self._data["key"]
        )

    def _async_save(self) -> SubentryFlowResult:
        """Save a reconfigured promotion; the entry's listener reloads it."""
        return self.async_update_and_abort(
            self._get_entry(),
            self._get_reconfigure_subentry(),
            title=self._data["name"],
            data=self._data,
        )

    # --- reconfigure -----------------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """What to change."""
        subentry = self._get_reconfigure_subentry()
        self._data = {
            **subentry.data,
            "events": [dict(e) for e in subentry.data.get("events") or []],
            "source": dict(subentry.data.get("source") or {"type": SOURCE_MANUAL}),
        }
        if self._data.get("origin") == ORIGIN_CATALOG:
            catalog = await async_catalog(self.hass)
            self._catalog = next(
                (i for i in catalog if i.key == self._data.get("catalog_key")), None
            )
        options = ["details", "source", "add_event"]
        if self._data["events"]:
            options += ["edit_event", "delete_event"]
        options.append("following")
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=options,
            description_placeholders={
                "name": _md_safe(str(self._data.get("name", ""))),
                "events": str(len(self._data["events"])),
                "following": "yes" if self._data.get("enabled", True) else "no",
            },
        )

    async def async_step_details(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit the display details; the key and entities stay the same."""
        return await self._async_details("details", user_input)

    async def async_step_following(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Follow or pause (events are kept either way)."""
        if user_input is not None:
            self._data["enabled"] = bool(user_input["enabled"])
            return self._async_save()
        return self.async_show_form(
            step_id="following",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "enabled", default=bool(self._data.get("enabled", True))
                    ): BooleanSelector()
                }
            ),
        )

    # --- manual events -------------------------------------------------------

    def _event_options(self) -> list[SelectOptionDict]:
        events = sorted(self._data["events"], key=lambda e: (e.get("venue_date", ""), e["name"]))
        return [
            SelectOptionDict(value=e["id"], label=f"{e.get('venue_date')} · {e['name']}"[:120])
            for e in events
        ]

    async def async_step_add_event(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """A new manual event."""
        if len(self._data["events"]) >= MAX_MANUAL_EVENTS:
            return self.async_abort(reason="too_many_events")
        self._event_id = None
        return await self.async_step_event()

    async def async_step_edit_event(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose a manual event to edit."""
        if user_input is not None:
            self._event_id = user_input["event"]
            return await self.async_step_event()
        return self.async_show_form(
            step_id="edit_event",
            data_schema=vol.Schema(
                {
                    vol.Required("event"): SelectSelector(
                        SelectSelectorConfig(
                            options=self._event_options(), mode=SelectSelectorMode.DROPDOWN
                        )
                    )
                }
            ),
        )

    async def async_step_delete_event(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Delete a manual event, after confirmation."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if not user_input.get("confirm"):
                errors["confirm"] = "confirm_delete"
            else:
                self._data["events"] = [
                    e for e in self._data["events"] if e["id"] != user_input["event"]
                ]
                return self._async_save()
        return self.async_show_form(
            step_id="delete_event",
            data_schema=vol.Schema(
                {
                    vol.Required("event"): SelectSelector(
                        SelectSelectorConfig(
                            options=self._event_options(), mode=SelectSelectorMode.DROPDOWN
                        )
                    ),
                    vol.Required("confirm", default=False): BooleanSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_event(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The manual event form (create or edit)."""
        existing = next((e for e in self._data["events"] if e["id"] == self._event_id), None)
        errors: dict[str, str] = {}
        if user_input is not None:
            event, errors = validate_manual_event(
                user_input, self._data.get("timezone") or str(self.hass.config.time_zone)
            )
            if not errors:
                event["id"] = existing["id"] if existing else uuid.uuid4().hex
                events = [e for e in self._data["events"] if e["id"] != event["id"]]
                self._data["events"] = [*events, event]
                return self._async_save()
        current = dict(existing or {})
        if "fold" in current:
            current["repeated_time"] = "second" if current.pop("fold") else "first"
        current.setdefault("timezone", self._data.get("timezone") or self.hass.config.time_zone)
        current.setdefault("status", "scheduled")
        current.setdefault("kind", "special")
        current.update(user_input or {})
        schema = vol.Schema(
            {
                vol.Required("name"): _TEXT,
                vol.Required("venue_date"): DateSelector(),
                vol.Optional("start_time"): TimeSelector(),
                vol.Optional("timezone"): _TEXT,
                vol.Optional("doors_time"): TimeSelector(),
                vol.Optional("end_time"): TimeSelector(),
                vol.Optional("repeated_time"): SelectSelector(
                    SelectSelectorConfig(
                        options=["first", "second"],
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="repeated_time",
                    )
                ),
                vol.Required("status"): SelectSelector(
                    SelectSelectorConfig(
                        options=list(MANUAL_STATUSES),
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="event_status",
                    )
                ),
                vol.Required("kind"): SelectSelector(
                    SelectSelectorConfig(
                        options=list(KINDS),
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="kinds",
                    )
                ),
                vol.Optional("venue"): _TEXT,
                vol.Optional("city"): _TEXT,
                vol.Optional("country"): _TEXT,
                vol.Optional("ticket_url"): _URL,
                vol.Optional("watch_url"): _URL,
                vol.Optional("source_url"): _URL,
                vol.Optional("card"): TextSelector(TextSelectorConfig(multiline=True)),
            }
        )
        return self.async_show_form(
            step_id="event",
            data_schema=self.add_suggested_values_to_schema(
                schema, {k: v for k, v in current.items() if v is not None}
            ),
            errors=errors,
            description_placeholders={"name": _md_safe(str(self._data.get("name", "")))},
        )


def validate_manual_event(
    user_input: dict[str, Any], default_zone: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """Check a manual event form; returns the stored record and errors."""
    errors: dict[str, str] = {}
    name = _short(user_input.get("name"), 200)
    if not name:
        errors["name"] = "name_required"
    try:
        day = date.fromisoformat(str(user_input.get("venue_date")))
    except ValueError:
        errors["venue_date"] = "invalid_date"
        day = None
    zone_name = _short(user_input.get("timezone"), 80) or default_zone
    if zone(zone_name) is None:
        errors["timezone"] = "unknown_zone"
    times = {}
    for key in ("start_time", "doors_time", "end_time"):
        raw = user_input.get(key)
        if raw in (None, ""):
            times[key] = None
        elif (clock := parse_clock(raw)) is None:
            errors[key] = "invalid_time"
        else:
            times[key] = clock.strftime("%H:%M")
    if times.get("end_time") and not times.get("start_time"):
        errors["end_time"] = "end_needs_start"
    repeated = user_input.get("repeated_time")
    event: dict[str, Any] = {
        "name": name,
        "venue_date": day.isoformat() if day else None,
        "timezone": zone_name,
        **times,
        "status": user_input.get("status")
        if user_input.get("status") in MANUAL_STATUSES
        else "scheduled",
        "kind": user_input.get("kind") if user_input.get("kind") in KINDS else "special",
        "venue": _short(user_input.get("venue"), 200),
        "city": _short(user_input.get("city"), 150),
        "country": _short(user_input.get("country"), 100),
    }
    if repeated in ("first", "second"):
        event["fold"] = 1 if repeated == "second" else 0
    for key in ("ticket_url", "watch_url", "source_url"):
        value = _short(user_input.get(key), 2048)
        if value:
            try:
                event[key] = public_url(value, key)
            except ValueError:
                errors[key] = "invalid_link"
        else:
            event[key] = None
    card = user_input.get("card") or ""
    if len(card) > MAX_TEXT:
        errors["card"] = "card_too_long"
    event["card"] = card.strip() or None
    if not errors:
        try:
            start, doors, _end = manual_times(event)
        except LocalTimeError as err:
            field = "start_time" if event.get("start_time") else "doors_time"
            errors[field] = "ambiguous_time" if err.reason == "ambiguous" else "nonexistent_time"
        else:
            if doors and start and doors > start:
                errors["doors_time"] = "doors_after_bell"
    return event, errors
