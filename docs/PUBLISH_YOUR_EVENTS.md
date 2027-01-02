# Put your shows in Wrestling Tracker

*For promotions, and for the fans who keep their listings.*

[Wrestling Tracker](../README.md) is a free add-on for Home Assistant, the smart-home
software. Fans use it to see upcoming wrestling shows on their dashboards, get reminders
before bell time and keep a calendar of shows. It already lists WWE, AEW and other big
promotions. Local and independent promotions can be listed too, and fans can add yours
themselves.

The easiest way to get your shows in front of those fans is a **public online calendar**. You
keep it up to date, fans paste its link once, and every new show, time change or cancellation
then reaches them automatically.

It's free, it takes about ten minutes, and it works with a calendar you may already use.

## What fans see

For each show in your calendar:

- The show name, date and bell time, in each fan's own time zone.
- The venue and city.
- A countdown ("Bell in 3 days") and the show in their Home Assistant calendar.
- Reminders and automations they set up themselves, such as a notification the day before.

Shows without a start time appear as "time TBA" until you add one.

## Set up the calendar

You can use any calendar service that can share a public link. Pick one.

### Google Calendar

1. On a computer, open [Google Calendar](https://calendar.google.com).
2. Next to **Other calendars**, choose **+** → **Create new calendar**. Name it after your
   promotion, for example "Example Pro Wrestling – Shows", and set its **time zone** to where
   you run shows.
3. Open the calendar's **Settings and sharing**.
4. Under **Access permissions for events**, tick **Make available to public** and choose
   **See all event details**.
5. Under **Integrate calendar**, copy the **Public address in iCal format**. It starts with
   `https://calendar.google.com/` and ends in `.ics`.

### Apple iCloud Calendar

1. In the Calendar app, create a new calendar for your shows.
2. Share it and turn on **Public Calendar**, then copy the link.
3. The link starts with `webcal://`. Change that to `https://` before you share it.

### Outlook.com / Microsoft 365

1. Create a calendar for your shows.
2. In **Settings** → **Calendar** → **Shared calendars** → **Publish a calendar**, pick the
   calendar, choose **Can view all details** and **Publish**.
3. Copy the **ICS** link.

## Add your shows

Make **one event per show**:

| Calendar field | What to put |
| -------------- | ----------- |
| Title | The show's name, such as "Winter Rumble" |
| Date and start time | **The bell time at the venue**, not the doors time |
| End time | When the show is expected to end, if you know |
| Location | Venue and city, such as "Example Community Hall, Ottawa" |
| All day | Use this only when the date is set but the time isn't |

**Please:**

- **Don't use repeating events.** Create each show separately, even monthly ones. Wrestling
  Tracker skips repeating events.
- **Keep results out of the title.** Wrestling Tracker hides results to avoid spoilers, and it
  never reads the event description.
- **If a show moves, edit the event** rather than deleting it and making a new one. Fans'
  reminders then keep working.
- **If a show is cancelled,** either delete it, or mark it cancelled if your calendar lets you.
- **Keep the calendar public-only.** Anyone with the link can read it, so don't add private
  meetings or contact details.

Changes reach fans within about six hours.

## Share the link

Post the calendar link wherever your fans look: your website, social media, or the event
pages. Something like:

> **Follow our shows in Home Assistant:** in Wrestling Tracker, choose *Add promotion*, pick
> us from the list (or add a custom promotion), choose **Calendar feed (ICS link)** and paste
> `https://…your link…`

Wrestling Tracker shows fans a preview of what it found before they save, so they can check
that it worked.

## Want match cards and doors times too?

A calendar carries the basics. If you'd like Wrestling Tracker to also show **announced match
cards**, **doors times**, ticket links and event pages, you (or a volunteer with a website) can
publish a small **event feed** file instead. It's described in the
[event feed format](FEED_FORMAT.md). Only announced matches go in it, never results.

## Get your promotion in the setup list

Fans can always add your promotion by typing its name. To have it **offered by name** in
Wrestling Tracker's list, with your region, time zone and website filled in, ask for a catalog
entry:

1. On the project's GitHub page, open **Issues** → **New issue** →
   **Add a promotion to the catalog**. A free GitHub account is needed.
2. Fill in the name, other names, where you run shows, your website and one or two public
   pages showing upcoming shows. If you publish a calendar, include its link.
3. The entry is added in a later Wrestling Tracker update. Fans who already follow you as a
   custom promotion keep working as before.

A catalog entry is identity only: no events, results, logos or artwork. If you'd rather do it
yourself, [Contributing to the catalog](CONTRIBUTING_CATALOG.md) explains the file and the
checker.

## Getting listed on TheSportsDB

Wrestling Tracker's built-in promotions (WWE, AEW and others) come from
[TheSportsDB](https://www.thesportsdb.com), a free sports database edited by volunteers.
A promotion listed there as a *league* can be followed in Wrestling Tracker with **TheSportsDB
league id**. It then updates the same way as the built-ins.

For most local promotions, a public calendar is quicker and more reliable. Consider
TheSportsDB if someone is willing to become a regular contributor there. This is how it
worked when we checked its pages on 2 January 2027. TheSportsDB decides its own rules, so
check the links for changes:

- **Make an account.** [Register](https://www.thesportsdb.com/user_register.php). New free
  accounts are read-only. Ask for editing rights in the forum thread
  [Apply to be an editor](https://www.thesportsdb.com/forum_topic.php?t=5726). Paid
  subscribers get editing rights automatically.
- **Contribute first.** New leagues are requested in the forum thread
  [[REQUESTS] New leagues](https://www.thesportsdb.com/forum_topic.php?t=4163). Its first post
  (2018) says leagues are only added for people with "at least 100 edits". Recent replies
  still ask for "more editing contributions before requesting new leagues". Admins decide each
  request, and requests often include a Wikipedia or similar link about the promotion.
- **Add shows by hand.** Wrestling is in the "Fighting" sport, which volunteers enter manually:
  on the league page, **Add Event**
  ([contribution guide](https://www.thesportsdb.com/contribute_guide)). In a recent forum thread
  an admin said they will upload a **spreadsheet (CSV)** of shows for an active editor, "with
  as many of the fields completed" as on the website
  ([thread](https://www.thesportsdb.com/forum_topic.php?t=6472)). There is no published template.
- **Artwork** such as a league badge (512×512) can be uploaded. Reference sizes are in the
  [artwork guide](https://www.thesportsdb.com/docs_artwork). Only upload artwork you own or have
  permission to use.

Things to know:

- With Wrestling Tracker's free TheSportsDB access, it reads at most 3 events per day per
  league. A new league also appears only for fans who enter its ID. Adding it to the built-in
  list is a Wrestling Tracker code change.
- Keep a public calendar as well. It reaches fans without waiting for TheSportsDB.

### Other wrestling sites

Wrestling Tracker **doesn't read** CAGEMATCH, wrestling.promo, ticketing sites such as
Eventbrite, or social media. Being listed there is good for fans, but it doesn't put your shows
in Wrestling Tracker. A public calendar does.

## Questions

- **Does this cost anything?** No. Wrestling Tracker is free, and so are the calendars above.
- **Do fans need an account with us?** No. They only need the link.
- **Can you use our logo?** Wrestling Tracker doesn't show logos for local promotions, so no
  artwork or permissions are needed.
- **Is my promotion in the list fans pick from?** Fans can add any promotion as a custom one.
  See [Get your promotion in the setup list](#get-your-promotion-in-the-setup-list).

Wrestling Tracker is an independent community project and isn't affiliated with any
promotion.
