# Monitoring by billing cycle

Internal page at `/monitoring/` (side menu: Monitoring, **New**). It answers one question: which households got
material in this billing cycle, and still have no monitoring visit, plus what is still not monitored from earlier
cycles. A mail to each city's team leaders carries the same list every cycle, with an Excel attached. Nothing here is
public; it is staff data. See "Who can open it".

## Billing cycles

| Cycle | Material given | Closing day |
|---|---|---|
| Cycle 1 | 6th to 20th of a month | 21st |
| Cycle 2 | 21st to 5th of the next month | 6th |

The field teams may still type material given up to the 20th (or the 5th) on the closing day, by entering that
date as the material date. So the list is a day or two behind the cycle on purpose, and the mails go on working days
after the closing day (Saturday, Sunday and the days in Admin, Monitoring, Holidays are not working days).

| Cycle | First mail | Second mail | Update window |
|---|---|---|---|
| 6-20 Dec 2026 | Tue 22 Dec | Wed 23 Dec | Thu 24 to Mon 28 Dec |
| 21 Dec 2026-5 Jan 2027 | Thu 7 Jan | Fri 8 Jan | Mon 11 to Wed 13 Jan |
| 6-20 Jan 2027 | Fri 22 Jan | Mon 25 Jan | Wed 27 Jan (26 Jan is a holiday) |

When the closing day is a Friday the mails go on Monday and Tuesday. The pure date rules are in
`monitoring/cycles.py`.

## What is listed

One line per household and phase (Phase 1, Phase 2, Door/phase 3; the septic tank is never monitored). A phase is on
the list when its material was given on or after **1 Dec 2026** (`settings.MONITORING_LIST_FROM`; owner, 28-12-2026; it was
21 Nov 2026, the start of the cycle that holds 1 Dec; the AVNI dashboard card uses the same day) and no monitoring visit ticking that phase was made on or after the day it was given.

- An earlier visit's form really changed on or after that day (phase ticked, new photo or answer) counts for any phase it
  ticks; saving it again with nothing changed does not. The day shown is the day of the update. See "Monitoring" in `docs/data-verification.md`.
- A visit waiting for the data team's check counts as done; a visit the checker sent back does not.
- A visit the data team linked to the household, and a "no monitoring" exception accepted on the desk, count as done.
- Cancelled agreements are not listed.
- A phase whose date is cleared in AVNI leaves the list; the row is kept in the table.
- Cities with Data verification switched on are read with the verification rule from their start day (1 Dec 2026); the
  days from 21 to 30 Nov, and cities without verification, are read the way the mastersheet Monitoring tab reads them.
- A phase dated in the future is shown on the page with a note and left out of the mails.

### Which cycle an entry counts in

An entry counts in the cycle of its material date, unless it was filed after the **first mail day** of that cycle: then
it counts in the cycle of the day it was filed. Material given on 4 Dec and filed on 5, 6 or 7 Dec belongs to
21 Nov-5 Dec (its deadline was Mon 7 Dec); filed on 8 Dec it belongs to 6-20 Dec. Entries already on the list when it
was first built count in the cycle of their date. A phase from an earlier cycle that is still not monitored is shown
**carried forward**, in red.

### Households are grouped by their exact phases

A household appears once, in the group of the phases it still needs: P1, P2, P3, P1+P2, P2+P3, P1+P3 or P1+P2+P3.
Counts never double. A phase in the combination that comes from an earlier cycle is marked red.

## The page

The header has the title with one grey line ("6-20 Dec · closes Mon 21 Dec") and a *How to read this* panel (what To
monitor, Monitored, Earlier cycles and Date changed mean, and the days the team leaders get the mail). On the right are
a small "Updated 20 Dec 19:04" (hover for the AVNI read times), an *Excel* menu and the *Sync from AVNI* button. Four
quiet tiles under it add up the cities listed (filters applied): To monitor, Monitored, From earlier cycles, Date
changed. Data team only: a soft line "3 cities have no team leader" with Show, only when there are such cities.

Cycle, city, slum, phase, challan, Show, "Earlier cycles", "Date changed" and house number are filters kept in the
address; they apply as soon as they change (Enter in the house number box). The list starts with the cities (To monitor,
Monitored, Phases still to do, Earlier, Changed); a city opens to its slums, a slum to its households. The slum heading
reads "Slum name 3 to monitor · 2 monitored · 1 earlier" (houses, not phases).

**Show** has three choices. *Both* (the default) lists the houses still to monitor first, then a grey *Monitored*
section with the houses of the cycle that have nothing left to do. *Still to monitor* and *Monitored* list one of the
two. The counts above do not follow Show; they always count both kinds. A house with one phase done and another not
stays under "to monitor". With a phase filter, a house still to monitor matches on the phases it still needs and a
monitored house on any of its phases; "from earlier cycles only" lists only houses still to monitor.

Every household row has a Status column with one line per phase: "P1 Not monitored" in soft red, "P2 Monitored 12 Dec"
(the visit's day), "P3 Visit waiting for check", "P1 Accepted without a visit"; "Visit sent back" is red like
"Not monitored". Households whose date was changed come first, under "Date changed", with "was 8 Dec, now 23 Dec".

Two Excel downloads in the *Excel* menu. *Everything still to monitor* is the remaining houses only (the whole city or
all cities), whatever the filters and Show say. *Only what is on screen* has every household the filters show, monitored ones too, with a *Status per phase* column
("P1 Monitored 12 Dec; P2 Not monitored") and every phase's date under Given on. The cycle mails and their Excel list
remaining houses only. *Refresh list* (in the Excel menu, one city only) rebuilds the list from the last sync; it
makes no AVNI call. A *Challan* filter (Any, Not checked, Checked, No challan, Sent back) keeps the households that
have a phase in that state (the phases still to monitor; all phases when none is left); the Excel of this view follows
it, the Excel of what remains does not.

## Who can open it

Only superusers, members of the group `Data` and members of the group `Team leader` (any capitals). Other staff,
including people with the mastersheet permission or a Data verification level such as Account, get "forbidden", and
the side-menu entry is hidden for them.

- **Data team (superusers, group Data)** see every city and slum, whatever city groups they hold. They also see the
  section *Cities without a team leader* (each city on the list with nobody assigned, and its houses to monitor) and
  the Excel gets a sheet *No team leader*.
- **Team leaders** are assigned by city (table `TeamCity`). A city may have one leader or several, and a leader may
  hold several cities. A leader sees every slum of their cities: the city list, the figures, the slum list and the
  Excel (both kinds) are cut the same way. They may refresh or sync their cities. A city outside theirs answers 404.
  A team leader with no city sees "No cities are assigned to you yet. Ask the data team."
- Someone who is both Data and Team leader is treated as Data.
- The city mail does not depend on any of this: it goes to the city's team contact, with the data team and the
  developer in CC, and lists the whole city.

### Team cities: how the data team keeps them

Admin, Monitoring, Team cities (data team and superusers only): add a user and a city (search by user or city), filter
by city. A user and city pair is entered once. In bulk:

- `python manage.py monitoring_team_cities --export file.xlsx` writes the sheets *Assignments* (User, City) and
  *No team leader* (cities on the list with nobody assigned, with their houses to monitor).
- `python manage.py monitoring_team_cities --load file.xlsx [--dry-run]` reads the columns User (username) and City
  and adds the assignments (it never removes one; remove in the admin). It names rows it could not match, and users
  who are not in the group `Team leader` and so cannot open the page.

### Check challan

In the Challan column the data team (and superusers) get a small *Check challan* button on every household whose
challan is not checked, missing or sent back. It opens that household's page in Data verification, which lists the
challan line with its challan. The server adds the link only for them, so team leaders never see it. The page itself is
guarded by Data verification: it needs a verification level (the group Data holds the first level) and, for people who
are not superusers, the city's group; a house with nothing under verification shows "Nothing of this household is
being checked". House numbers with a slash or dash get no button.

## Marks

- **Date changed**: the phase date is not the one first seen. The page, the Excel and the mail put these first.
- **Edited after the cycle closed by &lt;name&gt;**: someone other than the person who filled the entry saved it after the
  first mail day. This is a hint, not proof: AVNI's last-modified time covers the whole form, so a save for another
  phase shows too. It is a secondary column.
- **Challan**: the desk's state for the household's challan (checked, not checked, no challan, sent back); blank for
  days read the old way. Secondary column.

AVNI keeps only the latest answer, so "was" dates exist only from the first build onwards.

## The mails

The scheduled mails of the whole site are switched off at present, these included. The switch is **Admin → Email
purposes → All scheduled emails** (see *Emails* in `data-verification.md`). The list and its Excel on the page do not
depend on it. What follows is what goes when the switch is on.

Purpose `monitoring-team-<city>` for every city, seeded switched **off**. English only, same look as the other
notifications. To: users in the group *Team leader* (any case) who are also in the city's group (`city:<City>` or the
city name) and have an email, and the To contacts on the purpose. CC: the purpose's CC (data team, developer) and
`VERIFICATION_ALWAYS_CC`. A city with nobody to send to still mails the CC list, with "(no team leader address)" in the
subject.

| Mail | When | Contents |
|---|---|---|
| First | first mail day, 9 AM | Date changed, then one table per phase group (slum, house numbers, houses), the count carried forward, Excel attached |
| Second | next working day | the same list as it stands, subject "updated 23 Dec" |
| Update | at most once, in the window after the second day, only if the list changed | what changed since the last mail: date changes, newly listed households, how many were monitored since |
| All done | in place of the first, when nothing remains | five lines, no Excel |

A mail the job missed is made good on the next run (one second mail if both days were missed). The body shows at most
40 house numbers in 8 slums per group, then "and 12 more houses in 5 other slums: all in the Excel". It carries slum
names and house numbers only, never names or phone numbers. One data-as-of line says when the last sync was, and
warns when last night's sync did not finish.

Every mail is recorded in `CycleMail` (unique per city, cycle and kind) before it is sent, so running the job twice
sends once; a failed send removes the record and the next run tries again.

## Sync latest from AVNI

Field visits reach the database with the nightly 22:00 sync. To see a visit or a toilet date filled today, press
**Sync latest from AVNI** (top right). The button shows for one city and for All cities (the data
team: every city; a team leader: only the cities assigned to them; a leader without cities has no button). The page
only queues a request; the job queue runner (every 2 minutes) runs registry job `monitoring_sync`, so the button's tooltip says it
starts within about 2 minutes and that the page should stay open. Next to the button only a short status shows while a
sync is active: "Queued 18:09", "Running 18:10", "Done 18:12" (hover: "Monitoring Form 3 new, Toilet construction 2
changed" or "no change"), or "Failed: reason", checking every 10 seconds and reloading the list when it is done. Hover
the "Updated" line for when each kind was last read, e.g. "Monitoring Form 20 Dec 12:00, Toilet construction 19 Dec 22:00".

The job is one request with recorded steps: *check*, then the console's `household_encounter_sync` for the encounter
types Monitoring Form and Toilet Material & Construction Tracking in one pass (the same code the AVNI console uses,
through `avni/client.py` and its request limit; households fetched for one form are reused for the other), then a
refresh of the data verification rows of the cities, then each city's list rebuild (`refresh_city`). A step that fails
stops the chain, so the list stays as it was; the page shows the reason.

- Reads from one day before the older of the last good Monitoring Form read and the last good Toilet construction read
  (by this button or the nightly sync; a read narrowed to one city does not count), never more than 3 days back,
  yesterday when there is none (`pull.from_day`, days in IST).
- AVNI lists encounters for all places at once, so the read is not smaller for one city. A city sync passes the city's
  AVNI locations so only that city's records are saved (a city with no mapped location is refused); an All cities sync
  passes none and then refreshes and rebuilds every city it was queued for.
- Protection: one monitoring sync at a time for the whole system, so a waiting or running All cities sync blocks a city
  sync and the other way round (the message says who and since when); a stale request older than 3 hours is ignored.
  Cooldown after a finished sync (`MONITORING_SYNC_COOLDOWN_MINUTES`, default 10): a city waits after its own sync or
  after an All cities sync that included it; All cities waits only after an All cities sync (a single city sync did
  not read the others). Nothing starts 15 minutes before 22:00 or while `avni_daily_sync` is running (the job checks
  again when it starts).
- Routes: `POST /monitoring/sync/<city_id>.json` (queue; id 0 is All cities) and
  `GET /monitoring/sync_status/<city_id>.json` (id 0 for All cities).

## Running it

- `run_job monitoring_daily` runs every day at 9 AM from `deploy/MORNING_DIGEST.sh`: step *build* rebuilds the list
  for every city, step *mail* sends what is due. Weekends are not skipped by the script; the job decides.
- Test without sending to the team: `python manage.py monitoring_mail --today 2026-12-22 --city Pune --to you@example.org`
  sends the mail as it would go on that day, to that address only, subject starting [TEST], and writes no record.
  The same through the job: `run_job monitoring_daily --params '{"test_to":"you@example.org","today":"2026-12-22","city":"Pune"}'`.
  Without `test_to` a manual run sends for real.
- `python manage.py monitoring_setup` runs every setup seed (see First use); city mails stay off.
- `python manage.py monitoring_refresh [--city Pune]` rebuilds the list from the local database.
- `python manage.py monitoring_team_emails [--dry-run]` switches on the cities that have somebody to send to.
- Holidays: Admin, Monitoring, Holidays. `seed_monitoring_holidays` adds the usual ones (25 Dec, 26 Jan, 14 Apr, 1 May,
  15 Aug, 2 Oct); mail days are worked out from the table on each run.

## Data

Tables (all internal): `Holiday`; `Entry` (one row per household and phase: the date, the cycle it counts in, the
visit state, the challan state, the first date seen and the previous one, who filled and last changed it, flags;
rows are never deleted, a phase that leaves the list gets `is_current` false); `CycleMail`; `TeamCity` (user, city: the cities a team leader sees). The list is built from the
local copy of the AVNI data by `monitoring/services/build.py`; the page and the mails read only `Entry`.

## First use and deploy order

1. Migrate `monitoring`.
2. Run the deploy step `monitoring-setup` once (`python manage.py monitoring_setup`). It runs, in order and each safe
   to repeat: `verification_refresh`, `seed_notification_config` (the jobs `monitoring_daily` and `monitoring_sync`
   and one monitoring mail purpose per city, all switched off), `seed_monitoring_holidays`, `seed_menu` and
   `monitoring_refresh` (the first build marks everything on the list as already there, so nothing is flagged for
   arriving late). It stops with a message at the first step that fails. None of it calls AVNI.
3. The data team assigns cities to team leaders (Admin, Team cities, or `monitoring_team_cities --load`). Team leaders
   see nothing until they have a city.
4. Check the page, send a test mail (`monitoring_mail --to <address>`), then run `monitoring-team-emails` to switch the
   city mails on.
