# Event feed format (version 1) and ICS support

[Back to independent promotions](INDEPENDENT_PROMOTIONS.md)

A promotion, a fan or a community site can publish its events as a small JSON file at a public
`https://` link. Wrestling Tracker reads it every 6 hours. This page is the contract. Check a
file before publishing it with:

```sh
python3 scripts/validate.py feed my-feed.json
```

The checker runs the same validation as the integration. It needs no Home Assistant and never
goes online.

## Example

```json
{
  "feed_version": 1,
  "feed_id": "example_indie",
  "updated_at": "2027-01-01T00:00:00Z",
  "events": [
    {
      "id": "2027-01-22-winter",
      "promotion_key": "example_indie",
      "name": "Winter Rumble",
      "venue_date": "2027-01-22",
      "start": "2027-01-22T19:30:00-05:00",
      "end": "2027-01-22T22:30:00-05:00",
      "doors_time": "2027-01-22T18:30:00-05:00",
      "timezone": "America/Toronto",
      "status": "scheduled",
      "kind": "special",
      "venue": "Example Hall",
      "city": "Ottawa, Ontario",
      "country": "Canada",
      "source_url": "https://example.com/events/winter-rumble",
      "ticket_url": "https://tickets.example.com/winter-rumble",
      "announced_matches": [
        { "title": "Championship match", "participants": ["Wrestler A (c)", "Wrestler B"] }
      ]
    }
  ]
}
```

## The feed

| key | required | rules |
| --- | -------- | ----- |
| `feed_version` | yes | `1`. Any other version is refused. |
| `feed_id` | yes | 1 to 100 characters: lowercase letters, digits, `_`, `:` or `-`, starting with a letter. Keep it stable: event identities depend on it. |
| `updated_at` | yes | ISO date-time with an offset, such as `2027-01-01T00:00:00Z`. |
| `events` | yes | A list of at most 1,000 events. |

Unknown top-level keys, invalid JSON, duplicate event IDs and files over 1 MiB reject the
whole file. When that happens, Wrestling Tracker keeps the events it read last time.

## An event

| key | required | rules |
| --- | -------- | ----- |
| `id` | yes | Unique in the feed: letters, digits, `_ . : -`, at most 128 characters. **Keep it stable** when the date, time or card changes. A new ID is a new event. |
| `promotion_key` | yes | A key of your choosing, such as `example_indie`. One feed can cover several promotions. In Home Assistant, set the **Promotion key in the feed** to keep only one of them. |
| `name` | yes | Plain text, at most 200 characters. |
| `venue_date` | yes | `YYYY-MM-DD`, the date at the venue. |
| `start` | yes, may be `null` | The bell time: an ISO date-time **with an offset**, such as `-05:00` or `Z`. It must fall on `venue_date` in `timezone`. An offset other than `Z` must be the zone's offset on that date. Use `null` when the time isn't announced. Midnight is a real time. |
| `timezone` | yes | IANA zone of the venue, such as `America/Toronto` or `Asia/Tokyo`. It may be `null` only for events without a time. |
| `status` | yes | `scheduled`, `postponed`, `cancelled` or `rescheduled`. |
| `source_url` | yes, may be `null` | Public page of the event. |
| `end` | no | ISO date-time with an offset, after `start`. When given, calendars use it instead of an estimated length. |
| `doors_time` | no | ISO date-time with an offset, not after `start`. |
| `broadcast_start` | no | Only for a confirmed broadcast or stream, and only with `broadcast_source`. It never replaces `start`. |
| `broadcast_source` | with `broadcast_start` | Public page that confirms the broadcast time. |
| `broadcast_country` | no | Plain text. |
| `kind` | no | `weekly`, `tour` or `special` (the default). |
| `ticket_url`, `watch_url` | no | Public links. |
| `venue`, `city`, `country` | no | Plain text. |
| `retrieved_at` | no | ISO date-time with an offset: when you checked the listing. |
| `announced_matches` | no | At most 30 matches. Each is `{"title": text or null, "participants": [2 to 30 names]}`. |

- Every link must be `https://` on the standard port, with no user name or password, and must
  point to a public host.
- Text is plain text. Markup such as `<b>` or `<script>` makes the event invalid. Control
  characters are removed.
- **Never put results in a feed.** Match cards are announced matches only. There is no field
  for winners, and unknown fields make an event invalid.

An invalid event is skipped and the rest of the feed is used. The status sensor counts skipped
events and shows the first few problems. An event missing from two successive reads is removed.
It is not removed after one, so a feed that is being edited doesn't make events flicker.

Optional keys may be added to version 1 later. Anything else needs `feed_version: 2`.

## ICS (iCalendar) calendars

An `https://` link to an `.ics` file works the same way. Wrestling Tracker reads it every 6 hours,
at most 1 MiB and 1,000 events. Check a file with
`python3 scripts/validate.py ics calendar.ics America/Toronto`.

| iCalendar | Wrestling Tracker |
| --------- | ----------------- |
| `SUMMARY` | name (required) |
| `DTSTART;VALUE=DATE` | a date without a time ("time TBA") |
| `DTSTART` with `Z` or an IANA `TZID` | the bell time |
| `DTSTART` without a zone | the promotion's time zone, or date only if it has none |
| `DTEND` | the end, when after the start |
| `LOCATION` | the venue |
| `URL` | the event page, when it is a public `https://` link |
| `STATUS:CANCELLED` | cancelled |
| `UID` + `RECURRENCE-ID` | event identity, stable across edits |
| `DESCRIPTION` | **not read** (it often holds results or unrelated text) |
| `RRULE`, `RDATE` | **not expanded.** The repeating event is skipped and counted. |
| unknown `TZID`, or a time in a daylight-saving gap or overlap | date only, never a guessed time |
| `VALARM`, `VTODO`, other components | ignored |

## Home Assistant calendars

A promotion can instead read a calendar another integration provides, such as Google Calendar or
CalDAV. Wrestling Tracker reads it every 15 minutes through Home Assistant and never writes to it.
Wrestling Tracker's own calendars can't be chosen, because that would read its own output back.
