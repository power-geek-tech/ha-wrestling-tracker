"""The community catalog: suggested independent promotions, opt-in.

The catalog ships with the integration (catalog.json) and is reviewed through
pull requests. It only describes promotions (names, region, time zone,
evidence links). It never enables a network source by itself and no entry
claims an automatic event feed. Following an entry creates a subentry that
stores its own copy of the name and settings, so a later catalog change or
removal cannot change or delete the user's promotion or its events.

Pure Python (no Home Assistant imports).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import json
import logging
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_LOGGER = logging.getLogger(__name__)

CATALOG_FILE = Path(__file__).parent / "catalog.json"
CATALOG_VERSION = 1
# Only these source modes may be offered for a catalog entry. A remote
# provider type needs evidence of permission and a code change, not data.
ALLOWED_SOURCE_MODES = frozenset({"manual", "ics", "json", "calendar"})
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
_FIELDS = {
    "key",
    "display_name",
    "full_name",
    "abbreviation",
    "aliases",
    "country_code",
    "region",
    "default_timezone",
    "website_url",
    "source_modes",
    "automated_source",
    "evidence_urls",
    "reviewed_on",
    "notes",
}
_REQUIRED = {"key", "display_name", "country_code", "source_modes", "evidence_urls", "reviewed_on"}


class CatalogError(ValueError):
    """The catalog does not follow the format."""


@dataclass(frozen=True, slots=True)
class CatalogPromotion:
    """One reviewed catalog entry."""

    key: str
    display_name: str
    full_name: str
    abbreviation: str | None
    aliases: tuple[str, ...]
    country_code: str
    region: str | None
    default_timezone: str | None
    website_url: str | None
    source_modes: tuple[str, ...]
    evidence_urls: tuple[str, ...]
    reviewed_on: str
    notes: str | None

    @property
    def label(self) -> str:
        """Label in the selection list."""
        region = f" · {self.region}" if self.region else ""
        return f"{self.display_name}{region}"


def _https(value: Any, where: str) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise CatalogError(f"{where}: not a URL")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise CatalogError(f"{where}: only public https URLs without credentials")
    return value


def _string(value: Any, where: str, limit: int, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise CatalogError(f"{where}: a text of 1 to {limit} characters is required")
    if "<" in value or ">" in value:
        raise CatalogError(f"{where}: no markup allowed")
    return value.strip()


def validate_catalog(data: Any, reserved: set[str] | frozenset[str]) -> list[CatalogPromotion]:
    """Validate a whole catalog; raise CatalogError on the first problem.

    ``reserved`` is every key that catalog entries must not use (built-in
    promotion keys and ``all``).
    """
    if not isinstance(data, dict):
        raise CatalogError("the catalog is not an object")
    if data.get("catalog_version") != CATALOG_VERSION:
        raise CatalogError(f"unsupported catalog_version {data.get('catalog_version')!r}")
    items = data.get("promotions")
    if not isinstance(items, list) or len(items) > 500:
        raise CatalogError("promotions must be a list of at most 500 entries")
    result: list[CatalogPromotion] = []
    keys: set[str] = set()
    names: dict[str, str] = {}
    for index, item in enumerate(items):
        where = f"promotions[{index}]"
        if not isinstance(item, dict):
            raise CatalogError(f"{where}: not an object")
        if unknown := set(item) - _FIELDS:
            raise CatalogError(f"{where}: unknown fields {sorted(unknown)}")
        if missing := _REQUIRED - set(item):
            raise CatalogError(f"{where}: missing fields {sorted(missing)}")
        key = item["key"]
        if not isinstance(key, str) or not _KEY_RE.match(key):
            raise CatalogError(f"{where}: invalid key {key!r}")
        if key in reserved:
            raise CatalogError(f"{where}: key {key!r} is reserved")
        if key in keys:
            raise CatalogError(f"{where}: duplicate key {key!r}")
        keys.add(key)
        display = _string(item["display_name"], f"{where}.display_name", 100)
        assert display is not None
        aliases = item.get("aliases") or []
        if not isinstance(aliases, list) or len(aliases) > 10:
            raise CatalogError(f"{where}.aliases: a list of at most 10 names")
        alias_names = tuple(
            alias
            for i, value in enumerate(aliases)
            if (alias := _string(value, f"{where}.aliases[{i}]", 100))
        )
        for label in (display, *alias_names):
            folded = label.casefold()
            if names.get(folded, key) != key:
                raise CatalogError(f"{where}: name {label!r} is ambiguous with {names[folded]!r}")
            names[folded] = key
        country = item["country_code"]
        if not isinstance(country, str) or not _COUNTRY_RE.match(country):
            raise CatalogError(f"{where}.country_code: ISO 3166-1 alpha-2 code required")
        zone = item.get("default_timezone")
        if zone is not None:
            try:
                ZoneInfo(str(zone))
            except (ZoneInfoNotFoundError, ValueError) as err:
                raise CatalogError(f"{where}.default_timezone: unknown zone {zone!r}") from err
        modes = item["source_modes"]
        if (
            not isinstance(modes, list)
            or not modes
            or "manual" not in modes
            or not set(modes) <= ALLOWED_SOURCE_MODES
        ):
            raise CatalogError(f"{where}.source_modes: must include manual and only known modes")
        if item.get("automated_source") is not None:
            raise CatalogError(
                f"{where}.automated_source: automated providers need a reviewed code change"
            )
        evidence = item["evidence_urls"]
        if not isinstance(evidence, list) or not evidence or len(evidence) > 10:
            raise CatalogError(f"{where}.evidence_urls: 1 to 10 public source links")
        reviewed = item["reviewed_on"]
        try:
            date.fromisoformat(reviewed)
        except (TypeError, ValueError) as err:
            raise CatalogError(f"{where}.reviewed_on: YYYY-MM-DD required") from err
        website = item.get("website_url")
        result.append(
            CatalogPromotion(
                key=key,
                display_name=display,
                full_name=_string(item.get("full_name") or display, f"{where}.full_name", 200)
                or display,
                abbreviation=_string(
                    item.get("abbreviation"), f"{where}.abbreviation", 20, optional=True
                ),
                aliases=alias_names,
                country_code=country,
                region=_string(item.get("region"), f"{where}.region", 150, optional=True),
                default_timezone=zone,
                website_url=_https(website, f"{where}.website_url") if website else None,
                source_modes=tuple(modes),
                evidence_urls=tuple(
                    _https(url, f"{where}.evidence_urls[{i}]") for i, url in enumerate(evidence)
                ),
                reviewed_on=reviewed,
                notes=_string(item.get("notes"), f"{where}.notes", 500, optional=True),
            )
        )
    return result


def load_catalog(
    reserved: set[str] | frozenset[str], path: Path = CATALOG_FILE
) -> list[CatalogPromotion]:
    """Read and validate the bundled catalog (blocking: run in the executor).

    An invalid catalog is logged and treated as empty: promotions already
    followed keep working from their own stored settings.
    """
    try:
        return validate_catalog(json.loads(path.read_text(encoding="utf-8")), reserved)
    except (OSError, ValueError) as err:
        _LOGGER.error("The community catalog is invalid and was ignored: %s", err)
        return []
