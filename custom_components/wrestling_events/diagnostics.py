"""Diagnostics of Wrestling Tracker.

The API key is redacted, feed URLs are reduced to their host (they can carry
private tokens), and no card, note or result text is included.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_API_KEY, SUBENTRY_PROMOTION
from .coordinator import WrestlingConfigEntry
from .fetch import redact_url

TO_REDACT = {CONF_API_KEY}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: WrestlingConfigEntry
) -> dict[str, Any]:
    """Return diagnostics: options, scan status, the cached shows (no results)."""
    coordinator = entry.runtime_data
    status = coordinator.data.status
    now = dt_util.utcnow()
    promotions = []
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_PROMOTION:
            continue
        data = subentry.data
        source = dict(data.get("source") or {})
        if "url" in source:
            source["url"] = redact_url(source["url"])
        promotions.append(
            {
                "key": data.get("key"),
                "origin": data.get("origin"),
                "catalog_key": data.get("catalog_key"),
                "enabled": data.get("enabled", True),
                "timezone": data.get("timezone"),
                "source": source,
                "manual_events": len(data.get("events") or []),
            }
        )
    return {
        "data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "status": {
            "state": status.state,
            "last_success": status.last_success.isoformat() if status.last_success else None,
            "last_error": status.last_error,
            "pending_days": status.pending_days,
            "total_days": status.total_days,
            "days_at_free_limit": status.days_at_free_limit,
            "premium": coordinator.client.premium,
        },
        "promotions": promotions,
        "sources": coordinator.sources.status(now) if coordinator.sources else [],
        "shows": [
            {
                "id": show.id,
                "promotion": show.promotion,
                "name": show.name,
                "kind": show.kind,
                "date": show.date.isoformat(),
                "start": show.start.isoformat() if show.start else None,
                "card_length": len(show.card),
                "source_provider": show.source_provider or "thesportsdb",
                "event_status": show.event_status,
            }
            for show in coordinator.data.shows
        ],
    }
