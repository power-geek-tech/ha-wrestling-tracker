"""The promotions of one config entry: built-in, community catalog and custom.

The 14 built-in promotions (promotions.py) are immutable and keep every
legacy behavior. Catalog and custom promotions live in config subentries of
type ``promotion``: their key is minted once, stored, and never derived again
from the display name, so renaming a promotion keeps its entities.

Nothing here mutates the module-level built-in tables.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import re
import secrets
from typing import Any

from .const import (
    ORIGIN_BUILTIN,
    ORIGIN_CATALOG,
    ORIGIN_CUSTOM,
    SOURCE_MANUAL,
    SOURCE_SPORTSDB,
    SOURCE_TYPES,
)
from .promotions import BY_KEY, BY_LEAGUE, PROMOTIONS, Promotion

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
RESERVED_KEYS = frozenset({"all", "status", "custom", "catalog", "manual"})


@dataclass(frozen=True, slots=True)
class PromotionInfo:
    """What the entities and payloads need to know about a promotion."""

    key: str
    name: str
    full_name: str
    origin: str
    league_id: str | None = None
    badge_url: str | None = None
    abbreviation: str | None = None
    country: str | None = None
    region: str | None = None
    time_zone: str | None = None
    website: str | None = None
    source_type: str = SOURCE_SPORTSDB
    source: Mapping[str, Any] = field(default_factory=dict)
    subentry_id: str | None = None
    enabled: bool = True
    catalog_key: str | None = None
    # Manual events stored in the subentry (validated on entry).
    manual_events: tuple[Mapping[str, Any], ...] = ()

    @property
    def is_builtin(self) -> bool:
        """One of the 14 TheSportsDB promotions shipped since 0.1."""
        return self.origin == ORIGIN_BUILTIN

    @property
    def uses_sportsdb(self) -> bool:
        """Whether TheSportsDB's day-by-day scanner reads this promotion."""
        return self.league_id is not None and self.source_type == SOURCE_SPORTSDB


def builtin_info(promotion: Promotion) -> PromotionInfo:
    """A built-in promotion, as the registry exposes it."""
    return PromotionInfo(
        key=promotion.key,
        name=promotion.name,
        full_name=promotion.full_name,
        origin=ORIGIN_BUILTIN,
        league_id=promotion.league_id,
        badge_url=promotion.badge_url,
    )


BUILTIN_INFO: dict[str, PromotionInfo] = {p.key: builtin_info(p) for p in PROMOTIONS}


def subentry_info(subentry_id: str | None, data: Mapping[str, Any]) -> PromotionInfo | None:
    """A catalog or custom promotion from its subentry data; None if unusable."""
    key = data.get("key")
    name = str(data.get("name") or "").strip()
    if not isinstance(key, str) or not KEY_RE.match(key) or key in BY_KEY or not name:
        return None
    source = data.get("source") if isinstance(data.get("source"), Mapping) else {}
    source_type = source.get("type", SOURCE_MANUAL) if source else SOURCE_MANUAL
    if source_type not in SOURCE_TYPES:
        source_type = SOURCE_MANUAL
    league_id = None
    if source_type == SOURCE_SPORTSDB:
        league = str(source.get("league_id") or "")
        # A built-in league keeps its built-in promotion (no double reading).
        league_id = league if league.isdigit() and league not in BY_LEAGUE else None
        if league_id is None:
            source_type = SOURCE_MANUAL
    origin = data.get("origin") if data.get("origin") in (ORIGIN_CATALOG, ORIGIN_CUSTOM) else None
    return PromotionInfo(
        key=key,
        name=name[:100],
        full_name=str(data.get("full_name") or name)[:200],
        origin=origin or ORIGIN_CUSTOM,
        league_id=league_id,
        badge_url=None,
        abbreviation=_text(data.get("abbreviation"), 20),
        country=_text(data.get("country"), 100),
        region=_text(data.get("region"), 150),
        time_zone=_text(data.get("timezone"), 80),
        website=_text(data.get("website"), 2048),
        source_type=source_type,
        source=dict(source),
        subentry_id=subentry_id,
        enabled=bool(data.get("enabled", True)),
        catalog_key=_text(data.get("catalog_key"), 64),
        manual_events=tuple(
            event for event in (data.get("events") or ())[:200] if isinstance(event, Mapping)
        ),
    )


def _text(value: Any, limit: int) -> str | None:
    return value.strip()[:limit] or None if isinstance(value, str) else None


class PromotionRegistry:
    """The promotions known to one config entry."""

    def __init__(self, extra: Iterable[PromotionInfo] = ()) -> None:
        """Built-ins plus the entry's catalog and custom promotions."""
        self._by_key: dict[str, PromotionInfo] = dict(BUILTIN_INFO)
        self._extra: dict[str, PromotionInfo] = {}
        for info in extra:
            if info.key in self._by_key:
                continue
            self._by_key[info.key] = info
            self._extra[info.key] = info
        self._by_league = {
            info.league_id: info for info in self._by_key.values() if info.league_id is not None
        }

    @classmethod
    def from_subentries(cls, subentries: Iterable[Any]) -> PromotionRegistry:
        """Build from config subentries (objects with subentry_id and data)."""
        from .const import SUBENTRY_PROMOTION  # noqa: PLC0415

        infos = []
        for subentry in subentries:
            if getattr(subentry, "subentry_type", SUBENTRY_PROMOTION) != SUBENTRY_PROMOTION:
                continue
            if info := subentry_info(subentry.subentry_id, subentry.data):
                infos.append(info)
        return cls(infos)

    def get(self, key: str) -> PromotionInfo | None:
        """A promotion by key."""
        return self._by_key.get(key)

    def by_league(self, league_id: object) -> PromotionInfo | None:
        """A promotion read from TheSportsDB, by league id."""
        return self._by_league.get(str(league_id))

    @property
    def extra(self) -> list[PromotionInfo]:
        """Catalog and custom promotions, followed or not."""
        return list(self._extra.values())

    def enabled_extra(self) -> list[PromotionInfo]:
        """Catalog and custom promotions the user follows."""
        return [info for info in self._extra.values() if info.enabled]


def mint_key(name: str, taken: Iterable[str]) -> str:
    """A new, stable promotion key: a slug of the name plus a random suffix.

    The suffix keeps two promotions with the same name apart; the key is
    stored and never recomputed from a later name.
    """
    slug = re.sub(r"[^a-z0-9]+", "_", name.casefold()).strip("_")[:24].strip("_")
    if not slug or not slug[0].isalpha():
        slug = f"p_{slug}".strip("_")
    used = set(taken) | set(BY_KEY) | RESERVED_KEYS
    while True:
        key = f"{slug}_{secrets.token_hex(2)}"
        if key not in used and KEY_RE.match(key):
            return key
