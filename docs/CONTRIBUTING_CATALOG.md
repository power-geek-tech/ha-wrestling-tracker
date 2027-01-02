# Contributing to the community catalog

[Back to independent promotions](INDEPENDENT_PROMOTIONS.md)

The catalog lets people add a promotion without typing its details. It lives in
[`custom_components/wrestling_events/catalog.json`](../custom_components/wrestling_events/catalog.json)
and ships with each release. Anyone can follow any promotion as a **custom promotion** without
it. The catalog only saves typing and gives everyone the same, checked details.

## What an entry is, and isn't

An entry holds the promotion's identity: name, aliases, region, time zone and website. It
holds **no events, match cards, results, logos or artwork**. Those come from the user or from
a source the user chooses.

```json
{
  "key": "example_pro_ca",
  "display_name": "Example Pro Wrestling",
  "full_name": "Example Pro Wrestling",
  "abbreviation": "EPW",
  "aliases": ["EPW Ottawa"],
  "country_code": "CA",
  "region": "Ottawa, Ontario",
  "default_timezone": "America/Toronto",
  "website_url": "https://example.com/",
  "source_modes": ["manual", "ics", "json", "calendar"],
  "automated_source": null,
  "evidence_urls": ["https://example.com/events"],
  "reviewed_on": "2027-01-01",
  "notes": "Monthly shows; cards are usually announced a week ahead."
}
```

| key | rules |
| --- | ----- |
| `key` | **Permanent.** 2 to 64 characters: lowercase letters, digits and `_`, starting with a letter. Add the country code, as in `example_pro_ca`. It can't be a built-in promotion's key (`wwe`, `aew`…) or a reserved word. Never reuse or rename a key: it becomes part of users' entity unique IDs. |
| `display_name` | Required. The name people use, at most 100 characters. It must not match another entry's name or alias (case-insensitive). |
| `full_name`, `abbreviation` | Optional. |
| `aliases` | Optional. At most 10 other names, such as former names or common misspellings. Each must be unique in the catalog. |
| `country_code` | Required. ISO 3166-1 alpha-2, in capitals (`CA`, `JP`, `GB`…). |
| `region` | Optional. Shown next to the name, such as `Gatineau, Quebec`. |
| `default_timezone` | Optional. IANA zone of most shows, such as `America/Toronto`. |
| `website_url` | Optional. The official site, `https://` only. |
| `source_modes` | Required. A subset of `manual`, `ics`, `json` and `calendar`, always including `manual`. |
| `automated_source` | Must be `null`. |
| `evidence_urls` | Required. One or more public `https://` pages that show the promotion exists and runs shows: its site, an event listing or a news item. |
| `reviewed_on` | Required. `YYYY-MM-DD`, the day you checked the evidence. |
| `notes` | Optional. Plain text, useful to someone adding the promotion. |

No field may contain markup (`<` or `>`).

## Why `automated_source` is always `null`

A catalog entry must never claim that events update by themselves. An automatic source for
every user of a promotion needs a documented, public source that the promotion or provider
allows to be read, and code that has been tested against it. Data alone can't provide that.
The checker refuses any value other than `null`.

Don't propose scrapers for websites, social networks, ticketing pages or CAGEMATCH, or shared
API keys. If a promotion publishes a public calendar (`.ics`) link, say so in `notes`. Users
can then add it themselves as a calendar feed.

## Checklist

1. Confirm the promotion is active, using public pages only. Don't contact the promotion on
   the project's behalf.
2. Add the entry to `catalog.json`. Keep the existing entries and their order.
3. Run `python3 scripts/validate.py catalog`. It must print `OK`.
4. Run the tests: `pytest tests/test_fetch_catalog.py`.
5. In the pull request, link the evidence and say what you checked and when.

## Removing or renaming an entry

When a promotion closes or renames, **keep its key**. Update `display_name` and add the old
name to `aliases`. If you remove an entry, people who follow it keep it: the promotion, its
name and its manual events are stored in their own setup. It just isn't offered to new users.
