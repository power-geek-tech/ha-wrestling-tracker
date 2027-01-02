# Independent and custom promotions

[Back to Wrestling Tracker](../README.md)

Wrestling Tracker can follow your local promotions next to the ones it reads from
TheSportsDB. Each one gets the same entities as a built-in promotion: a calendar, a
next-show sensor, a start-time sensor and an upcoming-shows sensor. Dashboards and
automations work the same way, with one difference explained under
[How events get in](#how-events-get-in).

Nothing is added unless you add it. An existing setup keeps its entities, its requests to
TheSportsDB and its dashboard exactly as they were.

## Add a promotion

**Settings → Devices & services → Wrestling Tracker → Add promotion**, then choose:

- **From the community catalog:** promotions someone has already described: their name,
  region, time zone and website. The bundled catalog currently lists six promotions from the
  Ottawa–Gatineau area (see [Catalog](#the-community-catalog)).
- **A custom promotion:** any promotion in the world. Give it a name, and optionally a short
  name, region, country, venue time zone and website.

Next, choose where its events come from. You can change this at any time.

You can follow up to 50 catalog and custom promotions.

You don't need TheSportsDB to follow only local promotions. During setup, leave **Promotions**
empty and tick **Only independent or custom promotions**. Setup then makes no request to
TheSportsDB. If you add built-in promotions later, the integration starts reading them then.

## How events get in

| Source | Updates | What you do |
| ------ | ------- | ----------- |
| **Entered manually** | **Manually maintained.** Nothing updates by itself. | Add, edit or delete events from the promotion's **Manage promotion and events** menu. |
| **Public calendar link (iCalendar/ICS)** | Automatic: read every 6 hours | Paste an `https://` link to an `.ics` calendar the promotion publishes. |
| **Wrestling Tracker event feed (JSON)** | Automatic: read every 6 hours | Paste an `https://` link to a feed in the [documented format](FEED_FORMAT.md). |
| **Home Assistant calendar** | Automatic: read every 15 minutes | Choose a calendar another integration already provides, such as a Google or CalDAV calendar. It is only ever read, never written. |
| **TheSportsDB league** | Same rules as the built-in promotions | Only for a league TheSportsDB lists that isn't built in. The ID is checked before it is saved. |

Run a promotion, or keep its listings? [Put your shows in Wrestling Tracker](PUBLISH_YOUR_EVENTS.md)
explains how to publish a calendar fans can follow.

Manually entered events stay when a promotion also has a feed or calendar. Both appear, and
they are never merged automatically.

When you set up a link or a calendar, Wrestling Tracker reads it once and shows how many
events it found and the first few dates. Nothing is saved until you confirm. If the link
fails or the feed is invalid, your settings stay as they were.

None of the six catalog promotions publishes a calendar or feed we could verify, so each one
starts as **manually maintained**. This is stated in the catalog and in the setup screens. If
a promotion publishes a calendar later, you can add its link yourself.

### Entering an event

The event form asks for the name and the date at the venue. Everything else is optional:
bell time, doors, end time, the venue's time zone (the promotion's by default), status
(scheduled, postponed or cancelled), kind, venue, city, country, ticket link, where to watch,
event page and the announced card.

- **Times are venue times.** A 7:30 PM show in Tokyo stays 7:30 PM Tokyo time. Dashboards show
  it in Home Assistant's time zone, and the show's details also give the venue time.
- **No bell time means "time to be announced".** The show appears as an all-day calendar event
  and its start sensor stays empty.
- **Daylight-saving changes are never guessed.** A time that doesn't exist, such as 2:30 AM
  on the spring-forward night, is refused. For a time that happens twice in the fall-back hour,
  you choose the first or the second.
- **An end time before the bell time means after midnight.**
- **The card:** one match per line as `A vs. B` (or `A vs. B vs. C`, `A & B vs. C & D`),
  with an optional title line and a blank line between blocks. Leave it empty if nothing is
  announced. Match results typed here are hidden by spoiler protection like any other result.
- Links must be `https://`.

Each promotion holds up to 200 manual events. Past events stay stored but aren't listed.

## Time zones, calendars and broadcast times

- The bell time is the live event at the venue. Independent shows have no broadcast time
  unless their feed publishes one with a source. One is never estimated.
- Cancelled and postponed events stay in the upcoming list with a status chip, and leave the
  calendars and start sensors, just like the built-in promotions.
- Calendar events show the venue time, doors and the source (for example "Entered manually in
  Wrestling Tracker" or the feed's host).
- Automatic sources look ahead 90 days by default. Change this under **Configure → Days ahead
  for independent and custom promotions** (30 to 365 days). It doesn't affect TheSportsDB limits or requests.

## Renaming, pausing and removing

- **Rename or change details** (Manage promotion and events → Edit name and details): entity IDs, unique IDs,
  automations and dashboard filters keep working. The promotion's key never changes.
- **Pause** (Manage promotion and events → Follow or pause): removes its entities but keeps its settings and manual
  events. Turning it back on restores the same entities.
- **Delete** (the promotion's ⋮ menu in the integration page): removes the promotion, its
  manual events, its cached feed data and its entities. Home Assistant asks for confirmation.

## Status and problems

The **Data status** sensor keeps its usual states for TheSportsDB. Its `sources` attribute adds
one row per catalog or custom promotion, with `state` set to one of:

- `manual`
- `ok`
- `no_events`
- `pending`
- `stale`
- `rate_limited`
- `unavailable`
- `invalid_config`
- `invalid_data`

Each row also includes the last success, the last error, the number of cached events and the
feed host (never the full link). Each promotion's sensors set `data_stale` when its feed hasn't
been read successfully for two days.

A failing or invalid source never removes anything:

- The last good events stay until the source works again.
- A single bad event in a feed is skipped, and the rest of the feed is used.
- An event must be missing from two successive reads of its feed before it is removed.
- A problem with one promotion's source never affects another promotion or TheSportsDB.

Refreshes are polite:

- At most one read every 6 hours per feed.
- **Refresh schedule** reads due sources again, at most every 15 minutes.
- Feeds that answer with `ETag` or `Last-Modified` are only downloaded when they change.
- `Retry-After` is honoured.

## Privacy and safety

- Feeds must be public `https://` links on port 443. Links to local network, loopback,
  link-local or other private addresses are refused, including through redirects (at most 3)
  and DNS answers.
- Downloads are limited to 1 MiB, 1,000 events and 20 seconds. No cookies or credentials are
  sent.
- Private calendar links often contain a secret. Only the host name appears in sensor
  attributes, diagnostics, logs and the status sensor.
- Feed text is treated as plain text. HTML or script content makes an event invalid.
- Custom promotions have no logo, and nothing is downloaded for one.

## Limitations

- **Catalog promotions are manually maintained.** No calendar, feed or TheSportsDB league was
  verified for the six catalog promotions. Wrestling Tracker doesn't scrape websites, social
  networks, ticketing services or CAGEMATCH, and doesn't invent cards, times or results.
- **Repeating ICS events** (with `RRULE` or `RDATE`) are skipped and counted in the status
  sensor. Individual dated events and moved occurrences (`RECURRENCE-ID`) are read.
- ICS descriptions aren't read, so results can't leak from them. Summary, location, times,
  status and URL are used.
- A calendar time zone Wrestling Tracker doesn't recognise makes the event date-only rather
  than guessing a time.
- One automatic source per promotion, plus manual events.
- The bundled catalog updates with the integration. There is no online catalog yet.
- Dashboard text is in English.

## The community catalog

| Promotion | Region |
| --------- | ------ |
| C*4 Wrestling | Ottawa, Ontario |
| Acclaim Pro Wrestling | Ottawa, Ontario |
| Mystery Wrestling | Gatineau, Quebec |
| Remix Wrestling | Orléans, Ontario |
| Premier Canadian Wrestling | Ottawa–Gatineau |
| Gatineau Pro Wrestling | Gatineau, Quebec |

A catalog entry is a name, aliases, region, time zone, website and the evidence it was
checked against. It contains no events, logos or artwork. To add your local promotion, see
[Contributing to the catalog](CONTRIBUTING_CATALOG.md).

## Going back to an earlier version

Catalog and custom promotions are stored as part of the Wrestling Tracker entry, and their
feed data in a separate cache (`.storage/wrestling_events.<entry id>.sources`). Version 0.5.2
ignores both and keeps working with its built-in promotions. The entities of your custom
promotions stay in the entity registry without data until you remove them or upgrade again. One difference:
0.5.2 has no "only independent promotions" setting, so an entry without built-in promotions
follows WWE there, as 0.5.2 always did.

To remove everything 0.6.0 added, delete the promotions you added before downgrading. Each one
removes its entities, events and cache.
