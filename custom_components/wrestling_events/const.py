"""Constants for the Wrestling Tracker integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "wrestling_events"
NAME: Final = "Wrestling Tracker"
CONFIG_ENTRY_MINOR_VERSION: Final = 2
ATTRIBUTION: Final = "Data provided by TheSportsDB (https://www.thesportsdb.com)"

# Version of the attribute contract documented in docs/DATA_CONTRACT.md.
# Dashboards (PG Dash and others) identify this integration's sensors by the
# ``wrestling_events_schema`` attribute instead of by entity ID.
SCHEMA_VERSION: Final = 1

CONF_API_KEY: Final = "api_key"
CONF_PROMOTIONS: Final = "promotions"
CONF_KINDS: Final = "kinds"
CONF_HORIZON_DAYS: Final = "horizon_days"
CONF_SHOW_RESULTS: Final = "show_results"
CONF_HIDDEN_SERIES: Final = "hidden_series"
CONF_NEAR_REFRESH_HOURS: Final = "near_refresh_hours"
CONF_FAR_REFRESH_HOURS: Final = "far_refresh_hours"
CONF_REQUEST_INTERVAL: Final = "request_interval"
CONF_MAX_LISTED: Final = "max_listed"
CONF_VIEWING_COUNTRY: Final = "viewing_country"
CONF_ARENA_LISTINGS: Final = "arena_listings"
# Set up without built-in promotions (independent or custom promotions only).
CONF_INDEPENDENT_ONLY: Final = "independent_only"
# How far ahead independent and custom sources are kept (not TheSportsDB).
CONF_INDEPENDENT_HORIZON_DAYS: Final = "independent_horizon_days"

KIND_WEEKLY: Final = "weekly"
KIND_TOUR: Final = "tour"
KIND_SPECIAL: Final = "special"
KINDS: Final = (KIND_WEEKLY, KIND_TOUR, KIND_SPECIAL)

DEFAULT_PROMOTIONS: Final = ["wwe"]
DEFAULT_KINDS: Final = list(KINDS)
DEFAULT_HORIZON_DAYS: Final = 30
DEFAULT_NEAR_REFRESH_HOURS: Final = 3
DEFAULT_FAR_REFRESH_HOURS: Final = 24
DEFAULT_MAX_LISTED: Final = 10

HORIZON_CHOICES_FREE: Final = (7, 14, 21, 30)
HORIZON_CHOICES_PREMIUM: Final = (7, 14, 21, 30, 60, 90)

MIN_NEAR_REFRESH_HOURS: Final = 1
MIN_FAR_REFRESH_HOURS: Final = 6

# TheSportsDB documents 30 requests/minute for the shared free key "123", but
# the Cloudflare in front of it blocks bursts well below that (observed by the
# Gladys project as "error code: 1015"). One request every 7 s is ~8.5/min.
FREE_API_KEY: Final = "123"
FREE_MIN_REQUEST_INTERVAL: Final = 7.0
PREMIUM_MIN_REQUEST_INTERVAL: Final = 1.0
FREE_RATE_LIMIT_PAUSE: Final = timedelta(minutes=15)
PREMIUM_RATE_LIMIT_PAUSE: Final = timedelta(minutes=2)
# Free key: eventsday.php answers at most 3 events per request.
FREE_DAY_EVENT_LIMIT: Final = 3

# Days from yesterday to the day after tomorrow are "near": times, cards and
# postponements change most there.
NEAR_DAYS: Final = 2
# Shows are kept this many days after their date (calendar history).
KEEP_DAYS: Final = 7
# After a failed request, the same day is not retried for this long.
RETRY_AFTER: Final = timedelta(minutes=15)
# How often the background scanner wakes up to look for due work and to
# refresh time-based states (next show, countdowns).
TICK: Final = timedelta(minutes=1)
# A day that had shows must answer "no shows" this many times in a row before
# its shows are dropped (guards against a transient empty answer).
EMPTY_ANSWERS_BEFORE_REMOVAL: Final = 2
# Data older than this is flagged as stale on the status sensor.
STALE_AFTER: Final = timedelta(days=2)

# Estimated durations: TheSportsDB has no end time.
DURATION_HOURS: Final = {KIND_WEEKLY: 2, KIND_TOUR: 3, KIND_SPECIAL: 4}

STORAGE_VERSION: Final = 1

# --- Independent and custom promotions (0.6.0) ------------------------------

# Config subentry type of a catalog or custom promotion.
SUBENTRY_PROMOTION: Final = "promotion"

ORIGIN_BUILTIN: Final = "builtin"
ORIGIN_CATALOG: Final = "catalog"
ORIGIN_CUSTOM: Final = "custom"

SOURCE_MANUAL: Final = "manual"
SOURCE_ICS: Final = "ics"
SOURCE_JSON: Final = "json"
SOURCE_CALENDAR: Final = "calendar"
SOURCE_SPORTSDB: Final = "thesportsdb"
SOURCE_TYPES: Final = (SOURCE_MANUAL, SOURCE_ICS, SOURCE_JSON, SOURCE_CALENDAR, SOURCE_SPORTSDB)
# Source types whose events the independent source manager reads.
REMOTE_SOURCE_TYPES: Final = (SOURCE_ICS, SOURCE_JSON)

INDEPENDENT_HORIZON_CHOICES: Final = (30, 60, 90, 180, 365)
DEFAULT_INDEPENDENT_HORIZON_DAYS: Final = 90

# Remote feeds (ICS, JSON) are read at most this often; a refresh request
# cannot go below the debounce, and never ignores a Retry-After.
REMOTE_MIN_INTERVAL: Final = timedelta(hours=6)
REMOTE_REFRESH_DEBOUNCE: Final = timedelta(minutes=15)
REMOTE_RETRY_AFTER_ERROR: Final = timedelta(minutes=30)
REMOTE_MAX_RETRY_AFTER: Final = timedelta(hours=24)
# Home Assistant calendars are local: read them more often.
CALENDAR_INTERVAL: Final = timedelta(minutes=15)
SOURCES_TICK: Final = timedelta(minutes=1)
# A remote source whose last success is older than this is flagged stale.
SOURCE_STALE_AFTER: Final = timedelta(days=2)

# Bounds on untrusted input.
FEED_MAX_BYTES: Final = 1024 * 1024
FEED_MAX_EVENTS: Final = 1000
FEED_TIMEOUT_SECONDS: Final = 20
FEED_MAX_REDIRECTS: Final = 3
MAX_MANUAL_EVENTS: Final = 200
MAX_CUSTOM_PROMOTIONS: Final = 50
MAX_URL_LENGTH: Final = 2048

# Source providers published in payloads (``source_provider``).
PROVIDER_SPORTSDB: Final = "thesportsdb"
PROVIDER_MANUAL: Final = "manual"
PROVIDER_ICS: Final = "ics_feed"
PROVIDER_JSON: Final = "json_feed"
PROVIDER_CALENDAR: Final = "ha_calendar"

SOURCE_STATE_OK: Final = "ok"
SOURCE_STATE_NO_EVENTS: Final = "no_events"
SOURCE_STATE_PENDING: Final = "pending"
SOURCE_STATE_STALE: Final = "stale"
SOURCE_STATE_RATE_LIMITED: Final = "rate_limited"
SOURCE_STATE_UNAVAILABLE: Final = "unavailable"
SOURCE_STATE_INVALID: Final = "invalid_config"
SOURCE_STATE_INVALID_DATA: Final = "invalid_data"
SOURCE_STATE_MANUAL: Final = "manual"

SERVICE_GET_SHOWS: Final = "get_shows"
SERVICE_GET_WRESTLER: Final = "get_wrestler"
SERVICE_REFRESH: Final = "refresh"
EVENT_CARD_CHANGED: Final = "wrestling_events_card_changed"

STATUS_LOADING: Final = "loading"
STATUS_OK: Final = "ok"
STATUS_RATE_LIMITED: Final = "rate_limited"
STATUS_ERROR: Final = "error"
STATUS_INVALID_KEY: Final = "invalid_key"
STATUSES: Final = (
    STATUS_LOADING,
    STATUS_OK,
    STATUS_RATE_LIMITED,
    STATUS_ERROR,
    STATUS_INVALID_KEY,
)
