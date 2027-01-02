"""Base entity of Wrestling Tracker."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, tzinfo
from typing import Any
from urllib.parse import urlsplit

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    ATTRIBUTION,
    DOMAIN,
    NAME,
    ORIGIN_CATALOG,
    SCHEMA_VERSION,
    SOURCE_CALENDAR,
    SOURCE_ICS,
    SOURCE_JSON,
)
from .coordinator import WrestlingEventsCoordinator
from .fetch import redact_url
from .models import Filters, Show, show_payload, upcoming
from .promotions import promotion_by_key
from .registry import PromotionInfo

SCOPE_ALL = "all"


def wrestling_device_info(
    entry_id: str, scope: str, info: PromotionInfo | None = None, *, sportsdb: bool = True
) -> DeviceInfo:
    """Use one device for the sensors and images of each promotion.

    Built-in promotions and the combined device keep their original device
    information. Catalog and custom promotions are not credited to TheSportsDB
    unless they are read from a TheSportsDB league.
    """
    if info is not None and not info.is_builtin:
        model = (
            "Community catalog promotion" if info.origin == ORIGIN_CATALOG else ("Custom promotion")
        )
        website = info.website if info.website and info.website.startswith("https://") else None
        return DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_{scope}")},
            name=f"{NAME} {info.name}",
            manufacturer="TheSportsDB" if info.uses_sportsdb else NAME,
            model=model,
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=website,
        )
    promotion = promotion_by_key(scope)
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry_id}_{scope}")},
        name=f"{NAME} {promotion.name}" if promotion else NAME,
        manufacturer="TheSportsDB" if promotion or sportsdb else NAME,
        model=promotion.full_name if promotion else "All followed promotions",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=(
            "https://www.thesportsdb.com/sport/fighting" if promotion or sportsdb else None
        ),
    )


def source_attribution(info: PromotionInfo) -> str:
    """Credit of a catalog or custom promotion's data, by its source."""
    if info.uses_sportsdb:
        return ATTRIBUTION
    if info.source_type == SOURCE_JSON:
        host = urlsplit(str(info.source.get("url") or "")).hostname or "a custom feed"
        return f"Events from an event feed ({host})"
    if info.source_type == SOURCE_ICS:
        host = urlsplit(str(info.source.get("url") or "")).hostname or "a custom feed"
        return f"Events from a calendar feed ({host})"
    if info.source_type == SOURCE_CALENDAR:
        return f"Events from the Home Assistant calendar {info.source.get('entity_id')}"
    if info.origin == ORIGIN_CATALOG:
        return "Community catalog promotion; events entered manually in Wrestling Tracker"
    return "Events entered manually in Wrestling Tracker"


class WrestlingEntity(CoordinatorEntity[WrestlingEventsCoordinator]):
    """An entity of one promotion, or of every followed promotion (scope "all")."""

    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(self, coordinator: WrestlingEventsCoordinator, scope: str, key: str) -> None:
        """Init with the scope (a promotion key or "all") and the entity key."""
        super().__init__(coordinator)
        entry_id = coordinator.config_entry.entry_id
        self.scope = scope
        self._attr_unique_id = f"{entry_id}_{scope}_{key}"
        info = coordinator.promotion(scope)
        self._attr_device_info = wrestling_device_info(
            entry_id, scope, info, sportsdb=bool(coordinator.sportsdb_promotions)
        )
        if info is not None and not info.is_builtin:
            self._attr_attribution = source_attribution(info)
        elif scope == SCOPE_ALL and coordinator.registry.enabled_extra():
            self._attr_attribution = (
                f"{ATTRIBUTION}; independent and custom promotions credit their own sources"
                if coordinator.sportsdb_promotions
                else "Independent and custom promotions; each promotion credits its source"
            )

    @property
    def tz(self) -> tzinfo:
        """Home Assistant's time zone."""
        return dt_util.get_default_time_zone()

    @property
    def scope_filters(self) -> Filters:
        """The user's filters, narrowed to this entity's promotion."""
        filters = self.coordinator.filters
        if self.scope == SCOPE_ALL:
            return filters
        return Filters(
            promotions=frozenset({self.scope}),
            kinds=filters.kinds,
            hidden_series=filters.hidden_series,
        )

    def upcoming_shows(
        self, now: datetime | None = None, *, include_broadcast: bool = False
    ) -> list[Show]:
        """Upcoming shows of this scope, soonest first."""
        now = now or dt_util.utcnow()
        return upcoming(
            list(self.coordinator.data.shows),
            now=now,
            tz=self.tz,
            filters=self.scope_filters,
            include_broadcast=include_broadcast,
        )

    def payload(self, show: Show, now: datetime, *, include_card: bool = True) -> dict[str, Any]:
        """The schema-1 object of a show, with its promotion and source freshness."""
        return show_payload(
            show,
            tz=self.tz,
            now=now,
            show_results=self.coordinator.show_results,
            include_card=include_card,
            promotion=self.coordinator.promotion(show.promotion),
            source_status=self.coordinator.show_freshness(show, now),
        )

    def contract_attributes(self, role: str) -> dict[str, Any]:
        """Attributes every sensor carries (see docs/DATA_CONTRACT.md)."""
        now = dt_util.utcnow()
        info = self.coordinator.promotion(self.scope)
        last_success, stale = self.coordinator.scope_freshness(self.scope, now)
        attrs: dict[str, Any] = {
            "wrestling_events_schema": SCHEMA_VERSION,
            "role": role,
            "scope": self.scope,
            "promotion": None if self.scope == SCOPE_ALL else self.scope,
            "promotion_name": info.name if info else None,
            "promotion_logo": info.badge_url if info else None,
            "spoiler_protection": not self.coordinator.show_results,
            "data_stale": stale,
            "last_success": last_success.isoformat() if last_success else None,
        }
        if info is not None and not info.is_builtin:
            # Additive (0.6.0): only on catalog and custom promotions.
            attrs.update(
                promotion_origin=info.origin,
                source_type=info.source_type,
                source_url=(
                    redact_url(info.source.get("url"))
                    if info.source_type in (SOURCE_ICS, SOURCE_JSON)
                    else None
                ),
            )
        return attrs


def add_scoped_entities(
    coordinator: WrestlingEventsCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[str], Iterable[Entity]],
    *,
    include_all: bool = True,
) -> None:
    """Add a platform's entities: combined and built-in scopes, then one batch
    per catalog or custom promotion, linked to its config subentry."""
    scopes = ([SCOPE_ALL] if include_all else []) + coordinator.builtin_promotions
    async_add_entities([entity for scope in scopes for entity in factory(scope)])
    for info in coordinator.registry.enabled_extra():
        async_add_entities(list(factory(info.key)), config_subentry_id=info.subentry_id)
