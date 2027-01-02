// Tests of the dashboard card's pure logic: node --test tests/card
import { test } from "node:test";
import assert from "node:assert/strict";

// The module defines a custom element at import; give it a minimal DOM.
globalThis.HTMLElement = class {};
globalThis.customElements = { get: () => undefined, define: () => {} };
globalThis.window = {};
// Node has a read-only global navigator (language "en-US"): fine as the fallback.
console.info = () => {};

const {
  attributionText, collectShows, countdown, dayLabel, promotionOptions, renderTile, renderWrestlerProfile, timeLabel,
} = await import(
  "../../custom_components/wrestling_events/www/wrestling-events-card.js"
);

const hass = (states = {}) => ({
  states,
  config: { time_zone: "America/New_York" },
  locale: { language: "en", time_format: "12", time_zone: "server" },
});
const NOW = new Date("2026-12-20T17:00:00Z"); // noon in New York

const show = (extra = {}) => ({
  id: "1", promotion: "wwe", promotion_name: "WWE", name: "RAW #1753", kind: "weekly",
  start: null, date: "2026-12-21", time_confirmed: false, live_estimated: false,
  venue: "Capital One Arena", city: "Washington", country: "United States",
  image: null, image_medium: null, thumb: null, promotion_logo: null,
  url: "https://www.thesportsdb.com/event/1", postponed: false,
  card_hidden_spoiler: false, matches: [], notes: [], ...extra,
});

const sensor = (id, scope, shows) => ({
  entity_id: id, state: String(shows.length),
  attributes: { wrestling_events_schema: 1, role: "upcoming_shows", scope, shows },
});

test("day labels in the HA time zone", () => {
  assert.equal(dayLabel(show({ date: "2026-12-20" }), hass(), NOW), "Today");
  assert.equal(dayLabel(show({ date: "2026-12-21" }), hass(), NOW), "Tomorrow");
  assert.equal(dayLabel(show({ date: "2026-12-23" }), hass(), NOW), "Wednesday");
  assert.equal(dayLabel(show({ date: "2027-01-31" }), hass(), NOW), "Sun, Jan 31");
});

test("time label follows the HA zone and 12/24 h setting, null when untimed", () => {
  const timed = show({ start: "2026-12-24T01:00:00+00:00", date: "2026-12-23" });
  assert.match(timeLabel(timed, hass()), /^08:00\sPM$/);
  const h24 = { ...hass(), locale: { language: "en-GB", time_format: "24", time_zone: "server" } };
  assert.equal(timeLabel(timed, h24), "20:00");
  assert.equal(timeLabel(show(), hass()), null);
});

test("countdowns", () => {
  const at = (iso, date) => show({ start: iso, date });
  assert.equal(countdown(at("2026-12-20T17:35:00Z", "2026-12-20"), hass(), NOW), "Bell in 35 min");
  assert.equal(countdown(at("2026-12-21T01:00:00Z", "2026-12-20"), hass(), NOW), "Bell in 8 hours");
  assert.equal(countdown(at("2026-12-22T01:00:00Z", "2026-12-21"), hass(), NOW), "Bell tomorrow");
  assert.equal(countdown(at("2026-12-24T01:00:00Z", "2026-12-23"), hass(), NOW), "Bell in 3 days");
  assert.equal(countdown(show({ live_estimated: true }), hass(), NOW), "On now");
  assert.equal(countdown(show({ date: "2026-12-21" }), hass(), NOW), "Bell time not announced yet");
  assert.equal(countdown(show({ date: "2026-12-29" }), hass(), NOW), "In 9 days · time TBA");
});

test("finds sensors by attributes, prefers the combined one, filters, dedups, sorts", () => {
  const a = show({ id: "a", date: "2026-12-22", name: "NXT #869" });
  const b = show({ id: "b", date: "2026-12-21" });
  const c = show({ id: "c", promotion: "aew", promotion_name: "AEW", date: "2026-12-23" });
  const states = {
    "sensor.whatever_renamed": sensor("sensor.whatever_renamed", "all", [a, b, c]),
    "sensor.wrestling_wwe_upcoming_shows": sensor("sensor.wrestling_wwe_upcoming_shows", "wwe", [b, a]),
    "sensor.unrelated": { entity_id: "sensor.unrelated", state: "1", attributes: { role: "upcoming_shows" } },
  };
  const all = collectShows(hass(states), { max_shows: 10 });
  assert.deepEqual(all.shows.map((s) => s.id), ["b", "a", "c"]);
  assert.deepEqual(collectShows(hass(states), { promotions: ["aew"] }).shows.map((s) => s.id), ["c"]);
  const one = collectShows(hass(states), { entity: "sensor.wrestling_wwe_upcoming_shows", max_shows: 1 });
  assert.deepEqual(one.shows.map((s) => s.id), ["b"]);
  assert.equal(collectShows(hass({}), {}).sources.length, 0);
});

test("text is escaped and only TheSportsDB https images are used", () => {
  const html = renderTile(
    show({
      name: '<img src=x onerror="alert(1)">',
      promotion_logo: "javascript:alert(1)",
      image: "https://evil.example/x.jpg",
      matches: [{ title: "<b>Title</b>", participants: ["A<script>", "B"], text: "A vs B" }],
    }),
    hass(), { max_matches: 3 }, NOW,
  );
  assert.ok(!html.includes("<img src=x"));
  assert.ok(!html.includes("<script>"));
  assert.ok(!html.includes("javascript:"));
  assert.ok(!html.includes("evil.example"));
  assert.ok(html.includes("&lt;b&gt;Title&lt;/b&gt;"));
});

test("show filters include series outside the capped schedule", () => {
  const raw = show({ id: "raw", show_key: "wwe_raw" });
  const nxt = show({ id: "nxt", show_key: "wwe_nxt", date: "2026-12-22" });
  const smackdown = show({ id: "sd", show_key: "wwe_smackdown", date: "2026-12-25" });
  const combined = sensor("sensor.all", "all", [raw]);
  const wwe = sensor("sensor.wwe", "wwe", [raw, nxt]);
  wwe.attributes.next_by_show = { wwe_smackdown: smackdown };
  const states = hass({ "sensor.all": combined, "sensor.wwe": wwe });
  assert.deepEqual(
    collectShows(states, { shows: ["wwe_raw"], max_shows: 1 }).shows.map((s) => s.id),
    ["raw"],
  );
  assert.deepEqual(
    collectShows(states, { shows: ["wwe_nxt", "wwe_smackdown"] }).shows.map((s) => s.id),
    ["nxt", "sd"],
  );
  assert.deepEqual(collectShows(states, {}).shows.map((s) => s.id), ["raw"]);
});

test("promotion filters check scoped lists and fall back to the combined list", () => {
  const raw = show({ id: "raw" });
  const aew = show({ id: "collision", promotion: "aew", date: "2026-12-22" });
  const tna = show({ id: "impact", promotion: "tna", date: "2026-12-23" });
  const combined = sensor("sensor.all", "all", [raw, tna]);
  const scoped = sensor("sensor.aew", "aew", [aew]);
  const states = hass({ "sensor.all": combined, "sensor.aew": scoped });
  assert.deepEqual(
    collectShows(states, { promotions: ["aew", "tna"] }).shows.map((s) => s.id),
    ["collision", "impact"],
  );
  assert.deepEqual(collectShows(states, { entity: "sensor.all", promotions: ["aew"] }).shows, []);
  assert.deepEqual(collectShows(states, { entity: "sensor.removed" }), { shows: [], sources: [] });
  scoped.state = "unavailable";
  assert.deepEqual(collectShows(states, { entity: "sensor.aew" }), { shows: [], sources: [] });
});

test("matches, notes, hidden spoilers, empty card", () => {
  const matches = [1, 2, 3, 4].map((i) => ({ title: `M${i}`, participants: [`A${i}`, `B${i}`], text: "" }));
  const html = renderTile(show({ matches }), hass(), { max_matches: 2 }, NOW);
  assert.ok(html.includes("A1") && html.includes("A2") && !html.includes("A3"));
  assert.ok(html.includes("+2 more matches"));
  const hidden = renderTile(show({ card_hidden_spoiler: true, matches }), hass(), {}, NOW);
  assert.ok(hidden.includes("Card hidden") && !hidden.includes("A1"));
  assert.ok(renderTile(show(), hass(), {}, NOW).includes("Card not announced yet"));
  assert.ok(renderTile(show({ notes: ["Promo text"] }), hass(), {}, NOW).includes("Promo text"));
  assert.ok(!renderTile(show({ matches }), hass(), { show_matches: false }, NOW).includes("A1"));
});

test("the card never reads result fields", () => {
  const html = renderTile(
    show({ result: "X defeats Y", video: "https://youtube.com/x", status: "FT" }),
    hass(), {}, NOW,
  );
  assert.ok(!html.includes("defeats") && !html.includes("youtube"));
});

test("the card hides detected results when the integration exposes them to other consumers", () => {
  const html = renderTile(show({
    card_contains_results: true,
    matches: [{ participants: ["Spoiler Wrestler", "Opponent"] }],
  }), hass(), {}, NOW);
  assert.match(html, /Card hidden/);
  assert.doesNotMatch(html, /Spoiler Wrestler/);
});

test("puts airtime in the headline and keeps arena times and tickets under attendance", () => {
  const html = renderTile(show({
    start: "2026-12-21T23:30:00Z",
    broadcast_start: "2026-12-22T00:00:00Z",
    broadcast_source: "https://www.tvmaze.com/episodes/123/raw",
    broadcast_channels: ["Test Channel"],
    venue_time: "6:30 PM local",
    watch_provider: "Netflix",
    watch_url: "https://www.netflix.com/",
    ticket_url: "javascript:alert(1)",
  }), hass(), {}, NOW);
  const [headline, attendance] = html.split('<details class="attendance"');
  assert.match(headline, /07:00 PM <small>broadcast/);
  assert.match(headline, /Test Channel/);
  assert.doesNotMatch(headline, /6:30|Capital One Arena/);
  assert.match(attendance, /^ data-event-id="1">/);
  assert.match(attendance, /Attending in person/);
  assert.match(attendance, /Event time · 6:30 PM local/);
  assert.match(html, /href="https:\/\/www\.netflix\.com\/"/);
  assert.doesNotMatch(html, /javascript:/);
});

test("a regular slot is guidance only and never becomes a bell countdown", () => {
  const html = renderTile(show({
    start: "2026-12-21T23:30:00Z",
    live_estimated: true,
    watch_schedule: "Usually Mondays at 8 p.m. ET",
  }), hass(), {}, NOW);
  const headline = html.split('<details class="attendance"')[0];
  assert.match(headline, /BROADCAST TBA/);
  assert.match(headline, /Usually Mondays at 8 p.m. ET/);
  assert.doesNotMatch(headline, /Bell|LIVE|06:30/);
});

test("postponed shows stay visible without outdated times or ticket links", () => {
  const timed = show({
    start: "2026-12-21T23:30:00Z",
    broadcast_start: "2026-12-22T00:00:00Z",
    venue_time: "6:30 PM local",
    ticket_url: "https://ticketmaster.com/event/123",
  });
  const postponed = renderTile({ ...timed, postponed: true }, hass(), {}, NOW);
  assert.match(postponed, /Postponed/);
  assert.doesNotMatch(postponed, /Airs|07:00|6:30 PM|Tickets/);
  const venueOnly = renderTile({ ...timed, venue_status: "cancelled" }, hass(), {}, NOW);
  assert.match(venueOnly, /Venue cancelled/);
  assert.match(venueOnly, /07:00 PM/);
  assert.doesNotMatch(venueOnly, /6:30 PM|Tickets/);
});

test("wrestler profiles link the credited photo, license and directory", () => {
  const html = renderWrestlerProfile({
    status: "ok", name: "Wrestler", aliases: ["Alias"], debut_year: 2001,
    source: "https://wrestlingdb.org/wrestlers/1/",
    portrait: {
      title: "Portrait", url: "https://thumb.wikimedia.org/wikipedia/commons/photo.jpg",
      author: "Artist & Co.", source: "https://commons.wikimedia.org/wiki/File:Photo.jpg",
      license: "CC BY 4.0", license_url: "https://creativecommons.org/licenses/by/4.0/",
    },
  });
  assert.match(html, /Artist &amp; Co/);
  assert.match(html, /CC BY 4\.0/);
  assert.match(html, /Open Wrestling Database profile/);
});

test("special events get the gold chip; tap opens only TheSportsDB pages", () => {
  const html = renderTile(show({ kind: "special", name: "Royal Rumble" }), hass(), { tap_action: "source" }, NOW);
  assert.ok(html.includes('chip special">Major event'));
  assert.ok(html.includes('data-url="https://www.thesportsdb.com/event/1"'));
  const bad = renderTile(show({ url: "https://evil.example" }), hass(), { tap_action: "source" }, NOW);
  assert.ok(!bad.includes("data-url"));
});

test("show logo on the tile, promotion badge beside its name; fallback to the promotion", () => {
  const badge = "https://r2.thesportsdb.com/images/media/league/badge/ywtxyv1453504109.png";
  const raw = "https://commons.wikimedia.org/wiki/Special:FilePath/WWE_RAW_Logo_2025.svg?width=330";
  const html = renderTile(show({ series: "RAW", promotion_logo: badge, show_logo: raw }), hass(), {}, NOW);
  assert.ok(html.includes(`class="logo show" src="${raw}" alt="RAW"`));
  assert.ok(html.includes(`class="badge" src="${badge}"`));
  const local = "/wrestling_events_static/logos/wwe_raw.png";
  const resolved = new URL("../../custom_components/wrestling_events/www/logos/wwe_raw.png", import.meta.url).href;
  const branded = renderTile(show({ promotion_logo: badge, show_logo: raw, show_logo_local: local, show_accent: "#123456" }), hass(), {}, NOW);
  assert.ok(branded.includes(`src="${resolved}"`));
  assert.ok(branded.includes('style="--accent:#123456"'));
  assert.ok(branded.includes(`data-fallback="${badge}"`));

  // No show logo: the promotion's logo, no extra badge.
  const plain = renderTile(show({ promotion_logo: badge, show_logo: null }), hass(), {}, NOW);
  assert.ok(plain.includes(`class="logo" src="${badge}"`));
  assert.ok(!plain.includes('class="badge"'));

  // Turned off in the card options.
  const off = renderTile(show({ promotion_logo: badge, show_logo: raw }), hass(), { show_logos: false }, NOW);
  assert.ok(!off.includes(raw));

  // Only Commons FilePath URLs.
  for (const bad of [
    "https://evil.example/Special:FilePath/x.svg?width=330",
    "https://commons.wikimedia.org/wiki/Special:FilePath/x.svg?width=330&x=\"onerror=",
    "http://commons.wikimedia.org/wiki/Special:FilePath/x.svg?width=330",
  ]) {
    const out = renderTile(show({ promotion_logo: badge, show_logo: bad }), hass(), {}, NOW);
    assert.ok(!out.includes("Special:FilePath"), bad);
  }
});

const indie = (extra = {}) => show({
  id: "manual:c4_ca:abc", promotion: "c4_ca", promotion_name: "C*4 Wrestling", name: "No Time To Die",
  kind: "special", source_provider: "manual", url: null, source_url: null,
  start: "2027-01-23T00:30:00+00:00", date: "2027-01-22", venue_date: "2027-01-22", time_confirmed: true,
  venue: "Saint Brigid's Centre", city: "Ottawa, Ontario", country: "Canada",
  venue_timezone: "America/Toronto", ...extra,
});

test("independent shows show the bell time, an Event chip and no invented broadcast", () => {
  const html = renderTile(indie(), hass(), {}, new Date("2027-01-01T17:00:00Z"));
  const headline = html.split('<details class="attendance"')[0];
  assert.match(headline, /07:30 PM <small>bell/);
  assert.match(headline, /chip">Event</);
  assert.doesNotMatch(headline, /Major event|broadcast|BROADCAST TBA|Airs/);
  assert.doesNotMatch(html, /thesportsdb/i);
  const untimed = renderTile(indie({ start: null, time_confirmed: false }), hass(), {}, NOW);
  assert.match(untimed, /TIME TBA/);
  assert.doesNotMatch(untimed, /BROADCAST TBA/);
});

test("independent attendance: venue time in another zone, doors, event page, no tap to non-TheSportsDB", () => {
  const tokyo = indie({
    name: "Mystery in Tokyo", start: "2027-01-07T10:00:00+00:00", date: "2027-01-07",
    venue_timezone: "Asia/Tokyo", doors_time: "2027-01-07T09:00:00+00:00",
    source_url: "https://example.com/events/tokyo", ticket_url: "https://tickets.example.com/t",
  });
  const html = renderTile(tokyo, hass(), { tap_action: "source" }, NOW);
  assert.match(html, /Venue time · 07:00 PM · Asia\/Tokyo/);
  assert.match(html, /Doors · 04:00 AM/);
  assert.match(html, /href="https:\/\/example\.com\/events\/tokyo"[^>]*>Event page/);
  assert.match(html, />Tickets</);
  assert.ok(!html.includes("data-url"));
  const cancelled = renderTile({ ...tokyo, event_status: "cancelled" }, hass(), {}, NOW);
  assert.match(cancelled, /chip">Cancelled/);
  assert.doesNotMatch(cancelled, /Tickets|Venue time|Doors|07:00 PM/);
});

test("the footer names every source; legacy cards keep Data: TheSportsDB", () => {
  assert.equal(attributionText([show()], false), "Data: TheSportsDB");
  assert.equal(attributionText([], false), "Data: TheSportsDB");
  assert.equal(attributionText([show({ source_provider: "thesportsdb" })], true), "Data: TheSportsDB · not updated recently");
  assert.equal(
    attributionText([show(), indie(), indie({ source_provider: "json_feed" })], false),
    "Data: TheSportsDB · Entered manually · Event feed",
  );
  assert.equal(attributionText([indie({ source_provider: "future_thing" })], false), "Data: Custom source");
});

test("the editor offers followed custom promotions by name", () => {
  const states = {
    "sensor.a": sensor("sensor.a", "all", []),
    "sensor.b": { ...sensor("sensor.b", "c4_ca", []), attributes: { ...sensor("sensor.b", "c4_ca", []).attributes, promotion_name: "C*4 Wrestling" } },
  };
  collectShows(hass(states), {});
  const options = promotionOptions();
  assert.ok(options.some((o) => o.value === "wwe"));
  assert.deepEqual(options.find((o) => o.value === "c4_ca"), { value: "c4_ca", label: "C*4 Wrestling" });
  assert.ok(!options.some((o) => o.value === "all"));
});

test("the logo square fits long custom names; short built-in names stay as they were", async () => {
  const { monogram } = await import("../../custom_components/wrestling_events/www/wrestling-events-card.js");
  assert.equal(monogram("WWE"), "WWE");
  assert.equal(monogram("NJPW"), "NJPW");
  assert.equal(monogram("Example Indie Wrestling"), "EIW");
  assert.equal(monogram("C*4 Wrestling"), "CW");
  assert.equal(monogram("Évolution Lutte Québec"), "ÉLQ");
  assert.equal(monogram(""), "");
  const html = renderTile(indie({ promotion_name: "Example Indie Wrestling" }), hass(), {}, NOW);
  assert.match(html, /title="Example Indie Wrestling">EIW</);
});

test("built-in promotions keep their full name in the logo fallback", () => {
  const html = renderTile(show({ promotion: "stardom", promotion_name: "Stardom" }), hass(), {}, NOW);
  assert.match(html, /title="Stardom">Stardom</);
});
