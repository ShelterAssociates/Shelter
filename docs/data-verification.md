# Data verification

Internal tool at `/verification/` (menu: Tools → Data verification). The data team checks every
challan, every household on it, each household's agreement and its family factsheet before the
household can be allocated to a donor. Each decision is kept with the name of the person, the time, the
photos and answers that were on screen, and the reason when something was sent back or passed as an
exception. Nothing in the history is ever edited or deleted.

## What is checked

| Paper | One per | What the checker confirms |
|---|---|---|
| Challan | Material Delivery Register entry | Photo clear, number / date / phase / materials match the paper, vendor visible, one challan per entry |
| Household on a challan | challan and household | The house number or head of household is written on the challan, the quantity is readable |
| Agreement | household | Both sides clear, head of household's name, house and slum, signed or thumb-marked, date |
| Family factsheet | household | Family photo shows the family, toilet photo shows this completed toilet, name right |
| Monitoring visit | toilet visit of the Monitoring Form (project OHOT) on or after the start day | The photo shows this household's toilet, the phases ticked fit what was given, the answers on use and repair look right |

When a paper is sent back, the checker switches on what is wrong from a fixed list. Every paper with a
photo starts with *Blank photo* and *Invalid photo*, then the problems specific to it (*Number on the
challan differs from the number entered*, *Not signed or thumb-marked by the family*, …). A note for the
team is optional when a problem is switched on and needed (ten characters or more) when none fits. The reasons
are editable in **Admin → Data verification → Check points** (English and Marathi; the Marathi text goes
into the field team's email). `seed_verification --reword` puts the wording and order back to the defaults.

What is in scope: every challan dated on or after the city's start day (1 December 2026 for every city at
first; **Admin → City settings**), every household on such a challan, and every household whose agreement
is on or after that day.

### What the system checks by itself

Before anyone looks, each paper is checked and the result is shown on it. A check marked *stops* means
the paper cannot be verified as it is: it is sent back, or passed as an exception.

| Code | Paper | Check |
|---|---|---|
| S1 (stops) | Challan | No photo |
| S2 | Challan | The number has no digits in it (a name), or holds two numbers ("008,003") |
| S3 | Challan | No delivery date, or a date in the future |
| S4 / S5 | Challan | Another challan of the slum has the same number for the same phase / the same photo (the entries of one paper challan entered once per phase are not flagged; each names the other phase. The number is compared whole, without case, spaces or leading zeros; a number with no digit other than zero, such as 0000, NA or -, is never taken as one paper challan) |
| S6, S7 (stop) | Challan | No phase / no household |
| S10 (stops) | Household on a challan | Household not in the synced copy, voided, or of another slum |
| S11 | Household on a challan | No agreement, the agreement is cancelled, or the house is written off |
| S12 | Household on a challan | The toilet form does not mark this phase as given |
| S13 | Household on a challan | The challan's date and the toilet form's date differ by more than `VERIFICATION_DATE_TOLERANCE_DAYS` (2). The challan of extra material is compared with the extra delivery's date |
| S14 | Household on a challan | The household is on another challan for the same phase and the same delivery (extra material has its own challan) |
| S15 | Household on a challan | The toilet form says material was shifted to another house |
| S20 (stops when none) | Agreement | No photo; only one side photographed |
| S21–S24 | Agreement | No date or a future date; photo used for another household; no head of household; cancelled or written off |
| S30 (stops) | Factsheet | Family photo or toilet photo missing |
| S40 (stops) | Monitoring visit | No photo |
| S41 | Monitoring visit | No phase ticked (link it to the phases it covered) |
| S42, S43 | Monitoring visit | Dated in the future; ticks a phase but is dated before that phase was given |
| S46 | Monitoring visit | An earlier visit's form, updated after the phase it ticks was given: do the photos show it? |
| S44, S45 | Monitoring visit | Repair required (with the issue); toilet not in use |
| S25, S35 | Agreement, factsheet | The house has another, older entry of the form that was saved later and says something else. The newest entry is the one read; correct it, or void the wrong one |
| S31–S34 | Factsheet | Toilet not completed; photo reused; house number inside differs; head of family differs from the registration |

One challan often covers households of several slums, and each slum's register has its own entry for it. When
the same number on the same day, or the same photo, is entered in another slum of the city, the challan shows
**Also entered in** with those slums. This is information, not a remark: nothing needs ticking and nothing is held
up. The same number twice in **one** slum for the **same phase** is still a remark (S4); since 24-12-2026 one paper challan with two phases is entered once per phase, with the same number.

### Moving Daily Reporting to the Tracking form

Once a house has a Tracking entry, the sync no longer takes toilet dates from its Daily Reporting entry. If someone still
saves the old form for such a house, the 9 AM summary names the house, so that anything new (a completion date, for
example) is copied into the Tracking form. If the Tracking entry is voided in AVNI, the old entry is used again.

A challan photo in Daily Reporting keeps counting as *Challan came in the old Daily Reporting form* after the house has a
Tracking entry. Notes and accepted exceptions stay (they belong to the household and the phase). The row closes by
itself the night the Material Delivery Register has a challan for that phase with the house on it; that challan is then
checked like any other. Order of the move: register challans first, then the Tracking entries, and void the Daily
Reporting entries last. A voided entry's photo does not count, so voiding first would put the house back under
*Material given, no challan* and in the team's email.

### Things that are missing

A **gap** is something that should exist and does not. Gaps open by themselves, close by themselves
when the data is corrected, go to the city team every week and hold the household back from donors.

| Gap | Meaning |
|---|---|
| Material given, no challan | The toilet form (or Daily Reporting) gives a date for Phase 1, Phase 2, door or septic tank on or after the start day, and no challan lists the house for that phase |
| Challan, not marked as given | A challan lists the house for a phase the toilet form does not mark as given |
| Dates differ | See S13 |
| No photo | A challan, agreement or factsheet without a photo |
| No factsheet | Toilet completed more than `VERIFICATION_FACTSHEET_DAYS` (15) days ago and no family factsheet |
| Material given, not monitored | Phase 1, Phase 2 or the door given on or after the start day and no monitoring visit covers it (in the team's daily email after `VERIFICATION_MONITORING_DAYS`, 7) |

A gap that cannot be corrected (the vendor never gave a challan) can be **accepted as an exception**,
with a reason, from the household file, the slum page or Tasks → Missing.

## Levels

Each kind of paper passes through its own levels, in order (**Admin → Data verification → Levels**):

| Paper | Seeded levels |
|---|---|
| Challan | 1 Data team (group `Data`), 2 Accounts (group `Account`) |
| Household on a challan, agreement, factsheet, monitoring visit | 1 Data team |

A level names the group that may decide at it, the days before it is overdue, and whether *Verify with
exception* is offered. A city can have levels of its own; it then uses only those. One person never
passes two levels of the same paper. Removing a level in admin lets papers already past it finish;
adding one applies to what is still waiting.

**Responsible people** (on each level in admin) get that level's emails; a level with nobody named goes
to the email purpose's To contacts. `seed_verification` names the first ones on a level that has nobody
yet, and puts them in the level's group: Pratik and Anita (data@) on every Data team level, Sunita
(sunita@) on Accounts. A level is checked only by people in its group (Data or Account); being a superuser is not enough. A superuser
outside both groups sees every page and list (the check screen opens on *Open* instead of *Waiting for me*) but is
offered no Verify, Reject, Exception, Reopen, Accept-as-exception or Link button, and the server refuses them. They can write a note to the city team on a missing paper. Only
the first level of household checks (Data) accepts a missing paper. Nobody checks two levels of the same paper, also
through Accounts' **Check now**.

## Monitoring

Every phase of material given (Phase 1, Phase 2, the door) needs a toilet monitoring visit. The septic tank is
not asked on the Monitoring Form, so it needs none. A visit **covers** a phase when it ticks it ("1st / 2nd / 3rd
phase") and is dated on or after the day the phase was given; one visit can cover several phases.

An **earlier form that was updated** counts too, for any phase, when something in it **really changed** on or after the day
the phase was given: the phase was ticked, a photo was added or an answer changed (`services/form_history.py`). AVNI only
says when a form was last saved, so each nightly reading is compared with the one before and the day of each change is kept.
The checker sees remark S46, which says what changed; reject it when the photos do not show the phase.

| The form was saved again and | Result |
|---|---|
| the phase was ticked, or a photo or answer changed | counts, with remark S46 |
| nothing changed | still missing; the list says "saved again, but its ticks, photos and answers did not change" |
| the phase is not ticked | still missing; the list says "updated, but this phase is not ticked in it" |
| we hold no version from before the phase was given | counts, with remark S46 "what changed then is not known" |

The notes show on the Missing page, in its Excel and in the team's Excel. A form from before the start day is read when it
was updated for a phase given on or after it.

- **Not a condition of verifying a challan:** Data and Accounts verify a challan whether or not its houses are
  monitored (the level setting *needs monitoring* still exists in admin, off by default, and would hold a challan
  back if switched on). Monitoring is checked when the challan is added to a vendor's bill (check A31 in
  `docs/invoices.md`): a house with no visit, nor an exception, keeps the whole challan under *Check before adding*
  until the data team links a visit or accepts it without one. On a server that had the old rule, pick the deploy
  step **verification-no-monitoring-gate** once: it switches *needs monitoring* off on every challan level.
- **Before a donor:** each monitored phase must have a covering visit that is itself verified.
- **Linking a visit** (household file → *Monitoring by phase* → *Link a monitoring visit*, first level of
  monitoring checks): when one visit saw two phases but ticked one, a phase was not ticked, or the visit was
  entered under another house. Pick the visit, tick the phases, write why. It counts at once and is kept with
  the name, time and reason; *Remove this link* takes it back, with a reason, and both stay in the history.
- **No visit at all** (seen by phone, visit not entered): *Accept without a visit* on the household file,
  with a category and a reason. It counts as an exception and is listed in the weekly status email.
- Cup (MHM) visits are not counted yet.

## Using it

**Check** (`/verification/`): the list of what waits for you on the left (Challans, Agreements,
Monitoring, Factsheets; filter by city, state and, for challans and monitoring visits, phase), the selected paper on the right: the challan photo and a card per
household with its agreement's photos and where its line and agreement stand. The list counts a challan while it or one of its houses waits
for you; a house of a challan that is sent back waits for the challan to come again and is not counted, overdue or
waiting anywhere (lists, Overview, emails). *Waiting
for me* holds the levels of your groups (an administrator in none of them sees nothing), and never a paper
you passed at another level. **Check this challan** (Enter) opens the review.

**The review** shows the photos large, two side by side, with the phase and slum above them. Steps:

1. The challan and the houses written on it: one **Verify** passes the challan and every house on it at once. A house that is
   not on the paper: **Not on it** next to it. **Reject** sends back the challan itself; its houses then wait for
   it, and the review moves on to the agreements.
2. Each household's agreement, front and back, with its own **Verify** and **Reject**. These are also in the
   Agreements list, which is where they are counted; the challan's count is the challan and its houses only.

**Verify all** (A) first lists every paper of the challan still waiting for you (the challan, each house, each
agreement), each with a switch already on. Switch off any you do not want to verify now, then **Verify N switched
on** (Enter).

Every photo of a step must have been shown large before it can be verified. Anything the system found
is listed; tick *I have read the remarks above* to verify anyway. **Reject**
(R) shows who filled the paper and opens *What is wrong?*: switch on the problems, type anything else, **Send back**. The three dots hold *Verify with
exception*, *Add a note*, *Reopen* and the household file. Keys: ← → photos, V verify,
R reject, L remarks seen, N note, + − 0 T zoom and turn, Esc close.

Photos are signed by AVNI a few at a time (`VERIFICATION_PHOTO_CALLS_PER_MINUTE`, 60 across all
users); each tile shows a loader, and a tile that fails offers *Try again*. Nothing waits for a photo.

**All challans** (`/verification/challans/`): every challan of your cities in one list, newest delivery first, also
those from before verification started (*Not in verification*). Search by challan number; filter by slum, city,
phase, sponsor, vendor, check and bill. Each row shows its houses, where the check stands (with the level it waits
at and how many of its houses are verified) and the bill it is on. **Open** shows the photos and history; a challan
outside verification opens in the Sanitation desk for those who may use it. Sponsor and vendor are not written on a
challan: they come from the toilet tracking form of its houses (Daily Reporting when there is none; the vendor
from the bill when neither names one), so a challan can have several. *Not given* finds the challans where a house
has no sponsor, or no vendor is named. Trial and cancelled bills, and bills of the old invoice screen, are not shown.

**Household file** (`/verification/household/<slum>/<house>/`): what the household still needs before a
donor, every paper with its photos, what is missing, donor allocations and the full history.
**Missing and to check** (the yellow button beside the breadcrumb on every Data verification page, with the number
of households missing papers and of papers to check; `/verification/missing/`): opens on everything missing,
household by household (each household's missing papers with what the city team must do). Search by city, slum
name, house and kind of paper, and by date: pick a **billing cycle** (6th to 20th, 21st to 5th) or **Custom dates** with
From, To or both. The date is the day the material was given, or the date on the paper (a house on a challan has the
challan's date, a missing factsheet the day the toilet was completed). The counts, the pages and the Excel all follow the
same filters. **Export to Excel** downloads everything the filters show, all pages, one line per paper
(also on *To check*); its second sheet names the filters used. Tick papers (or *Tick all on this page*), write a note and press **Tell the team**: the note goes in the city team's next email with each ticked paper (people who may accept a missing paper, and superusers; the paper stays open). The page, its Excel, the household file and Tasks show who wrote what and whether it was sent. Or pick why and write a reason to accept
them as exceptions in one go: each is its own decision with the same rules as one at a time (the first level of
household checks; a reason of 10 characters or more). *To check* lists every paper waiting for a check, each
with *Open*.
**Slum page** (`/verification/slum/<id>/`): one row per household: agreement, each phase's challan, factsheet,
monitoring of Phase 1, Phase 2 and the door (one column each), ready or not; filters for not ready,
something missing, sent back and *Monitoring not done*; CSV. **Tasks and history**: waiting for me, sent back, done by me, with exception, missing,
everything (CSV). A challan and its houses share one row (when only a house matched, the row shows the house's
state); the history joins verifications one person made on a challan and its houses at the same level within two
minutes, while rejections and notes stay one line each with their own reasons; *One line each* lists every paper on
its own, a house as "House 42 on challan 351". **Overview**: per city, what waits at each level, overdue, sent back, missing,
households ready or not, exceptions, **sent back most** (by who filled it and by slum, with the reasons given
most; a challan counts once), and the full **report** (Excel: households, papers, history,
missing, donor allocations).

## When something changes in AVNI

The nightly sync brings AVNI's records in; the last step of the nightly job (`verification`) compares
each paper with what was checked:

| Was | Now | Becomes |
|---|---|---|
| Waiting, nobody decided | changed | Updated quietly |
| Sent back | changed (a new photo) | **Re-check**, first level: the review says when and why it was sent back, when it first came again and everything that changed since (the *Uploaded again, to re-check* filter lists them). Its houses, held while it was sent back, are due from that day and go back to the first level |
| Sent back | saved again, nothing we check changed | Stays sent back. *Saved again in AVNI on …, but nothing that is checked changed* shows on the paper, in Tasks → Sent back, and in the team's email and Excel |
| Verified or part-way | changed | **Changed**, first level, with before → after |
| Any | voided, taken off the challan, out of scope | **Withdrawn** |
| Withdrawn | back, unchanged | Its earlier decisions stand |
| Withdrawn | back, changed | Checked again from the first level |

Who uploaded a record is AVNI's *Created by*; the field team corrects a paper by opening the same entry
in the AVNI app.

## With the Sanitation desk

The desk corrects wrong data in AVNI; verification checks papers before a donor. They work on the same records:

- A correction saved in the desk changes what was checked, so that paper comes back to the first level the next
  night ("Changed in AVNI", with before and after). If the desk's **Undo** later puts the data back exactly as it
  was verified, and nobody decided anything in between, the earlier decisions stand again.
- The desk's challan list has a **Photo and check** column, and each challan open in the desk's editor shows the
  same block: the challan's photos, its verification state and **Check**, which opens this review window. A
  decision made there is the same decision, with the same levels, rules and history. People without verification
  access do not see the column. Photos load as their rows come into view, and only the first 40 on their own;
  later rows' tiles say *Show photos*, and one click loads that row and the next 29, so a long list never asks
  AVNI for every photo at once.
- The three dots of a paper offer **Correct in the Sanitation desk** (for people who may open the desk); the
  household file shows the desk's **notes** on that household.
- Photos are signed within the same server-wide AVNI limit the desk and the syncs use (`AVNI_CALLS_PER_MINUTE_ALL`),
  and within verification's own `VERIFICATION_PHOTO_CALLS_PER_MINUTE`.
- Challans come into the synced copy through the desk's nightly step `material_challans`.

## Donors

A household in scope is ready for a donor when its agreement is verified, every phase the toilet form
marks as given has a challan verified at every level with this house verified on it (or a missing challan
accepted as an exception), its factsheet is verified, and nothing of it is sent back, changed or missing.
The mastersheet's column *Data verification* shows it per household.

**Admin → City settings → donor rule**: *off* (allocation as before), *warn* (allowed; the missing
points are shown), *block* (refused with the list). It applies to the mastersheet's *Assign sponsor*
(superusers only, cities they cover) and to the sponsor project pages in admin. Every allocation through
these records what it rested on (**Clearance**); a household whose papers change afterwards is listed as
*changed after going to a donor*.

## Emails

All go at 9 AM from `deploy/MORNING_DIGEST.sh` (the summary email's cron line; no cron line of their own),
**Monday to Friday only**: nothing for verification on Saturday and Sunday, and Monday's emails list everything
since Friday's. The weekly overview goes on Mondays. Each can be switched off in **Admin → Email purposes**.
developer is copied on every verification email (`VERIFICATION_ALWAYS_CC`). The emails carry their colours and
table lines as inline styles, so mail apps show them as designed.

| Email | Job | Goes to |
|---|---|---|
| **Waiting to check**, daily, on: per city one email for each level's people (Accounts get only the challans the data team passed), whenever something waits for them. It opens with a link to *your list*, then the city's challans not checked yet / checked and waiting for Accounts / sent back / verified (each a link to that list), then what came in since the last email | `verification_daily` | Only the responsible people of the level (Anita and Pratik at data@ for the Data team, Sunita for Accounts), CC developer. A level with nobody named goes to the purpose `verification_daily` (data, CC dhana and developer) |
| **Weekly overview**, on: every city's challans and agreements of the week (came in, checked by the data team, verified, with exception, sent back, waiting, with the field team, verified so far), what waits at each level, **sent back most** by who filled it and by slum with the reasons given most, exceptions, households held back, changed after going to a donor | `verification_weekly`, Mondays | Purpose `verification_status`: developer, dhana, data |
| **Upload again**, daily, one per city, **only when something came in since the last one** (a paper sent back or something found missing; nothing new, no email, the older items were in the earlier one): what to do today (sent back since the last email, and still to correct from before with the days waited and how many emails listed it), a thank-you count of papers already uploaded again and back with the data team, a gentle line on who filled most of the papers to correct and where most of them are (only with 3 or more, and 2 or more by the same person or in the same slum), then missing challans and other gaps (Marathi and English). Every email carries the Excel **to-do-<city>-<date>.xlsx**, and opens by pointing to it: one sheet *To do* with every paper still to do, new and from before, sent back and missing, one row each, by slum and house number, with the columns Slum, City, Household number, What to update, काय करायचे, Paper, Phase, Why it is listed, Checker's comment, Date, Days waiting, New or from before, In emails so far (a challan names its households). A challan whose photo is in Daily Reporting for that phase (*Chalan Photo(s) Phase 1, 2, 3*) is not listed as missing: the team already uploaded it. It is marked by itself as **Came in the old form** (green) on the slum page, the household file and the report, and is left out of the Missing list, its Excel, Tasks and every count of missing papers; the Missing page says how many there are and lists them under *Challan came in the old Daily Reporting form*. Nobody has checked that photo, so the household is not ready for a donor and its bill waits until a register challan lists the house; Daily Reporting with no photo for the phase is listed. A note the data team wrote on a missing paper (Missing page) is in the email and in the Excel's *Checker's comment*, makes the paper count as new once, and also lists a paper that is otherwise left out. The email body shows the first 15 of each list. A paper uploaded again leaves the list once the nightly sync sees the new photo; it goes back to the data team as *Re-check* | `verification_daily`, step `team_corrections` | Purpose `verification-team-<city>`: the same city team as the duplicates email (pmc, nmmc, arvind, imc); dhana, developer, data and the city's checkers in CC |

An email with nobody to go to is not sent and fails that city on the run (shown in the 9 AM job status).
A paper sent back and listed in `VERIFICATION_ESCALATE_AFTER` (5, a working week) team emails without a
correction is **escalated** in the status email. `python manage.py run_job verification_daily --trigger manual --params
'{"test_to": "someone@shelter-associates.org"}'` sends everything to that address only, marked [TEST], and
records nothing.

## Challans in the sync

The Material Delivery Register is synced every night (step `material_challans` of `avni_daily_sync`, from the Sanitation desk)
and on demand (console card *Material delivery challans*, job `material_delivery_sync`). A challan's
number is no longer stored as a household number, so a challan numbered like a house no longer collides
with that household.

## Deploying

1. Deploy, then on the server: `makemigrations survey verification && migrate`.
2. `python manage.py seed_verification` (levels, check points, every city from 1 Dec 2026) and
   `python manage.py seed_notification_config` (jobs, steps, email purposes; created switched on).
3. Turn on the Material Delivery Register sync switch if it is off; run *Material delivery challans* from
   the console with from date 2026-12-01.
4. `python manage.py verification_backfill --since 2026-12-01 --apply` (who uploaded records synced
   before this was kept; reads AVNI one request at a time).
5. `python manage.py verification_refresh`.
6. Admin: people into the `Data` and `Account` groups (with their city groups); responsible people on
   each level. Check, then set the donor rule to *warn* per city, later *block*.
7. The emails go at 9 AM, Monday to Friday, with the summary email. Team emails created before they became daily are
   switched on with `python manage.py verification_team_emails` (deploy menu: *verification-team-emails*); a city
   with no team contact stays off and is named.

## Settings (`shelter/settings.py`)

| Setting | Default |
|---|---|
| `VERIFICATION_PHOTO_CALLS_PER_MINUTE` | 60 |
| `VERIFICATION_DATE_TOLERANCE_DAYS` | 2 |
| `VERIFICATION_FACTSHEET_DAYS` | 15 |
| `VERIFICATION_ESCALATE_AFTER` | 3 |
| `VERIFICATION_MONITORING_DAYS` | 7 |

## Limits

- Everything is read from last night's sync, not live from AVNI; each page says when that was.
- Photos stay in AVNI; a photo AVNI no longer has cannot be shown.
- Daily Reporting challan photos inside a household's own visit, from before the start day, are not checked.
- Internal only: names and photos are shown to signed-in staff of the city only; Aadhaar and SBM photos are never shown.
