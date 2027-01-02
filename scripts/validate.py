#!/usr/bin/env python3
"""Check a Wrestling Tracker catalog, event feed or ICS file before publishing it.

Usage:
    python3 scripts/validate.py catalog [path/to/catalog.json]
    python3 scripts/validate.py feed path/to/feed.json
    python3 scripts/validate.py ics path/to/calendar.ics [Default/Timezone]

Runs the same validation as the integration, with only the Python standard library
(Home Assistant is not needed). It reads local files only and never goes online.
Exit status: 0 valid, 1 invalid, 2 usage error.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
import sys
import types

_PACKAGE_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "wrestling_events"


def _module(name: str) -> types.ModuleType:
    """Import one integration module without running the integration's __init__."""
    if "wt" not in sys.modules:
        package = types.ModuleType("wt")
        package.__path__ = [str(_PACKAGE_DIR)]
        sys.modules["wt"] = package
    return importlib.import_module(f"wt.{name}")


def _catalog(path: Path) -> int:
    catalog = _module("catalog")
    promotions = _module("promotions")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = catalog.validate_catalog(data, set(promotions.BY_KEY) | {"all"})
    except (OSError, ValueError) as err:
        print(f"INVALID catalog: {err}")
        return 1
    print(f"OK: {len(entries)} promotions")
    for item in entries:
        print(f"  {item.key:24} {item.label}  modes={','.join(item.source_modes)}")
    return 0


def _feed(path: Path) -> int:
    feed = _module("feed")
    try:
        snapshot = feed.parse_feed(path.read_bytes())
    except (OSError, ValueError) as err:
        print(f"INVALID feed: {err}")
        return 1
    print(f"feed_id={snapshot.feed_id}: {len(snapshot.events)} valid events")
    for problem in snapshot.problems:
        print(f"  skipped: {problem}")
    return 1 if snapshot.problems else 0


def _ics(path: Path, default_zone: str | None) -> int:
    ics = _module("ics")
    try:
        calendar = ics.parse_ics(path.read_bytes(), default_zone=default_zone)
    except (OSError, ValueError) as err:
        print(f"INVALID calendar: {err}")
        return 1
    print(f"{len(calendar.events)} events")
    print(f"  repeating events skipped: {calendar.skipped_recurring}")
    print(f"  invalid events skipped:   {calendar.skipped_invalid}")
    print(f"  times shown as date only: {calendar.time_unknown}")
    for event in calendar.events[:5]:
        instant = event.start.instant
        when = instant.isoformat() if instant else f"{event.start.day} (time TBA)"
        print(f"  {when}  {event.summary}")
    return 0


def main(argv: list[str]) -> int:
    """Run the command line."""
    if len(argv) < 2 or argv[1] not in ("catalog", "feed", "ics"):
        print(__doc__)
        return 2
    kind, rest = argv[1], argv[2:]
    if kind == "catalog":
        return _catalog(Path(rest[0]) if rest else _PACKAGE_DIR / "catalog.json")
    if not rest:
        print(__doc__)
        return 2
    if kind == "feed":
        return _feed(Path(rest[0]))
    return _ics(Path(rest[0]), rest[1] if len(rest) > 1 else None)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
