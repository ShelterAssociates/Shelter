# Sanitation desk

Internal tool at `/sanitation-desk/` for correcting **Material Delivery Register** challans in AVNI:
households, phase, materials, challan number and delivery date. Every change asks for a reason and is kept
in a change log that cannot be edited. Design: `docs/superpowers/specs/2026-12-17-sanitation-desk-design.md`.

## Who can use it

| Action | Who |
|---|---|
| Open the desk, read lists, the change log, notes | Superusers and members of `AVNI_SYNC_GROUPS` or `AVNI_WRITE_GROUPS`, for the slums of their cities |
| Save a change to AVNI | Superusers and members of `AVNI_WRITE_GROUPS`, for the slums of their cities |

## Using it

1. Find the slum with the search box. The **Challans** tab lists them newest first from the web app's own copy
   of AVNI; a challan is read from AVNI itself when it is opened, and again before anything is saved.
2. Click a challan to edit it, or tick several and press **Edit ticked**.
3. Change the number, date, phase or materials; remove a household with **remove**; add households by
   ticking them in the lists or by pasting house numbers.
4. **Review changes** reads everything from AVNI again and shows before → after for each challan.
   Each check the AVNI form would make appears as a warning to tick. Nothing is blocked by a form rule;
   only faults that would corrupt data are refused (an unknown or voided household, a household of another
   slum, removing a mandatory answer).
5. Choose why the change is needed, write the reason (10 characters or more), and save.
6. The result says, per challan: saved and checked, changed by someone else (nothing written), failed, or
   written but not matching the read-back. Only "saved and checked" means AVNI holds the new values.

Unsaved edits, on a challan or on a household's entry (one or in the grid), are kept in the browser tab
until saved or discarded, tied to the version of the record they were typed on: if the record was changed in
AVNI since, they are dropped and the page says so. Back and reload return to the same slum, tab, filters, open
challan and open household entry. The grid has no address of its own; Back keeps it open while it holds
corrections. While a review is open the edits under it are locked, so what is reviewed is what is saved.

House and challan numbers are compared whole everywhere (search, pasting, notes, the change log): spaces and
leading zeros do not count and letters are compared in capitals, so 42 is 0042 and never 142 or 420; a short
letter typed apart belongs to the number before it (12 A is 12A). Every date is shown DD-MM-YYYY.

One paper challan with two phases is entered once per phase with the same number (since 24-12-2026). The
challan list and the card name the other phase ("also entered for Phase 2"), comparing the number as data
verification does (0367 and 367 are one paper); a number with no digit other than zero (0000, NA, -) names none.
A number with a comma is flagged: the app refuses to save it, one challan number goes in each entry. A household
whose phase came by shifting from another household is not eligible for a new challan of that phase (W11, the form's
check of 18-12-2026): that phase is on the giving household's challan. Since the form of 31-12-2026 that original
challan does accept it, and so does one challan per extra delivery ("Phase N extra deliveries" of its entry).
Extra material can come to **any** household, with or without a shift, and is always on a challan of its own: the household's
own delivery takes one challan and each extra delivery of a material takes one more. The date nearest to the challan's says
which delivery it is for. A challan beyond those gets the warning that the household is already served (W7).
`python -m sanitation_desk.tests.register_rule.compare <form export.json>` compares the desk's copy of this rule with
the rule itself on made-up cases; run it again, with `--keep 150`, whenever the rule changes.

## What is guaranteed

- A challan is fetched from AVNI just before the write. If it changed since the review, nothing is written.
- After the write the challan is read back and every answer is compared with what was meant.
- The log row is written before the first call to AVNI, so a crash leaves a trace ("outcome unknown",
  with a button to check it against AVNI).
- One preview can be saved once. A second click writes nothing.
- A change to the delivery date also moves `Delivery date (locked)`, so the phone app accepts the challan.

A phone that holds an **unsynced** edit of the same challan will overwrite a desk change when it syncs.
The desk warns when a challan was changed in AVNI in the last 24 hours by anyone but itself (its own logged and checked
saves do not count; a phone's change just before such a save still does).

## Settings (`shelter/settings.py`, override in `local_settings.py`)

| Setting | Default | Meaning |
|---|---|---|
| `SANITATION_DESK_WRITES_ENABLED` | `False` | Off: every save is a dry run (planned, checked, logged, nothing sent). Development machines talk to production AVNI, so only the production server sets this to `True`. |
| `SHIFTED_CHALLANS_AUTOMATIC` | `False` | On: after the nightly sync the lines of "Shifted houses" without any doubt are changed by themselves. Needs `SANITATION_DESK_WRITES_ENABLED` and the next setting. |
| `SHIFTED_CHALLANS_USER` | `""` | Username the automatic changes are made and logged under; it must be a user who may save from the desk |
| `SANITATION_DESK_INLINE_RECORDS` | `15` | Most records saved in one go (each costs about 5 AVNI calls) |
| `SANITATION_DESK_MAX_RECORDS` | `100` | Ceiling for queued batches |
| `SANITATION_DESK_CALLS_PER_MINUTE` | `90` | AVNI calls the desk may make per minute, counted across all web workers |
| `SANITATION_DESK_BATCH_CALLS` | calls per minute − 10 | AVNI calls one save request may plan for; a large change is split into batches of about this size |

## Deploying

The deploy script (`deploy/deploy.sh`) runs with migrations set to `NONE`, so after the code is live:

1. `cd /srv/Shelter && source ENV3/bin/activate`
2. `python manage.py makemigrations sanitation_desk && python manage.py migrate sanitation_desk`
   (the desk's tables, `SlumSync`, and the new statuses). Do it right away: the 9 AM email job reads them.
3. `python manage.py seed_notification_config` (the `form_rule_history` step of the form cache refresh).
4. `python manage.py run_job avni_form_cache_refresh --trigger manual` (the register form and the first rule
   snapshot; the slum pages say to do this if it was missed).
5. The challan lists fill at the next nightly sync (its new step `material_challans` also repairs challans
   stored with a house number before), or at once for one slum with **Sync now**.
6. AVNI calls: every process shares one count in a small file (`AVNI_CALLS_FILE`, default in the system's
   temporary folder), at most `AVNI_CALLS_PER_MINUTE_ALL` (240) in any 60 seconds. The web server and the cron
   jobs must be able to write that file; if one cannot, it logs a warning and counts per process only.
7. `python manage.py seed_sanitation_desk` creates the group "Sanitation desk editors". In Django admin
   (Authentication and Authorization > Groups) add the people who may save to AVNI from the desk.
8. Try a change: it is a dry run. When ready, set `SANITATION_DESK_WRITES_ENABLED = True` in `local_settings.py`
   and restart (`sudo service shelter restart`). To stop all saving, set it back to `False` and restart.

## The copy and "Sync now"

Opening a slum asks AVNI nothing. The copy is refreshed every night by `avni_daily_sync` (the step
`material_challans` brings every challan), and by hand:

- **Sync now from AVNI** (above both lists) brings this slum up to date in five steps: challans, households,
  tracking, daily reporting, factsheets. It reads what changed since the last nightly sync. Who synced and when
  is shown beside the button.
- **Get latest from AVNI** in an open challan, entry or grid reads those records again and updates the copy.

## Form rules

**Form rules** (`/sanitation-desk/rules/`) shows the rules of every AVNI form as stored after each nightly
form refresh, and keeps the older text of any rule that changed, with dates. The desk's own checks are
Python copies of the register form's rules (`sanitation_desk/services/register_rules.py`). When one of the
copied rules changes in AVNI the desk shows a notice until `rule_history.PORTED` and the Python copy are
brought back in step.

## Tracking entries (Households tab)

The **Households** tab lists every household of the slum with its newest Toilet Material & Construction
Tracking entry, most recently changed first, from the web app's synced copy. Under each phase date it
says which challan lists the house for that phase, or "not on any challan".

- **One household:** click a row. The entry is read from AVNI and shown page by page as in the app. Change
  any answer, or tick **remove value** on an optional one, then **Review changes**.
- **Many households:** tick them and press **Edit ticked in the grid**. Add the questions to correct; each
  becomes a column. An empty cell changes nothing. "Fill every row" sets a whole column, and a block copied
  from Excel can be pasted in. Up to `SANITATION_DESK_INLINE_RECORDS` entries (15) are saved together.

What is different from a challan:

- A tracking entry is written whole (AVNI has no partial update for program encounters), then read back and
  compared answer by answer, including the answers that were not touched.
- The form's lock fields are kept in step automatically: the agreement date lock, each page's saved-dates
  lock, and for Phase 1 and 2 the delivery version list and the history text. A correction replaces the
  latest delivery version; it never adds a delivery. The real AVNI lock rules were run against the text the
  web app writes and return the same text.
- Mandatory means mandatory **while the app shows the question**. Whether it is shown is read from the form's
  own rules as stored from AVNI (`services/visibility.py`), so it follows the form without re-copying. An answer
  whose question the app hides can be removed, in the same save that hides it: for example, set the status
  back to "Under construction" and tick "remove" on the cancellation date. When the rule cannot be read with
  certainty the question counts as shown and stays protected. The editor tags questions "hidden in the app
  now", and setting one warns that the field team will not see it. Photos, lock fields and the history are
  not editable.
- Taking a phase off entirely (untick it, remove its date, items and quantities) also empties that phase's
  delivery versions and history in the lock; the real AVNI rule returns the same text.
- The form's field-team locks (today or the previous working day, saved on an earlier day) are not applied:
  correcting those is what the desk is for. Checks on the data itself are warnings to tick: future dates,
  dates out of order, 60 and 45 day windows, quantity ranges and standards, a delivery without a vendor.
  Quantities fixed per city are not checked.
- After a save the household is queued for a sync (`subject_sync`), so the mastersheet catches up in minutes.

Each household has a **notes** thread in its panel and on the Notes tab.

## Daily reporting and the family factsheet

A household's panel has a tab for each record it has: **Toilet tracking**, **Daily reporting** (the older
Household Level Daily Reporting form) and **Family factsheet**. All three are corrected, reviewed, saved and
logged the same way, and the grid works for each ("Grid for" beside the grid button chooses the form).

**Daily reporting** keeps one date per material, each with its own quantity, challan number and bill number.
"Fill a phase in one go" at the top of the editor does this in one step: choose the phase, tick the materials,
give the date once (and a challan or bill number if they are the same), and press **Fill these in**. Every
ticked material gets that date and the phase is marked as given. In the grid the same box adds those columns
and fills every row. Nothing is saved until the review.

Checks made on a daily reporting correction, as warnings: a date in the future or before the agreement, a
material dated while its phase is not marked as given, an empty quantity or challan number that the app will
ask for, completion before the start. The form's other rules are not copied. Its saved-dates lock is kept in
step; the real AVNI lock rule returns the same text.

**Family factsheet:** the answers the form copies from the Household form and the member list (house number,
head of family, type of house, ownership, member counts) are read-only here too; correct those at their
source. The other answers can be corrected. The form's three-month lock is for the field team and does not
apply on the desk. No checks of the factsheet form are copied.

## Undo, void, large batches, the summary email

- **Undo:** a change that was saved and checked has an "Undo this change" button on its page in the change
  log. It opens a review of the opposite change, built from what AVNI held before and after, and is saved and
  logged as a new change with its own reason. It is refused if the record has moved on in a way that cannot
  be reviewed.
- **Void a challan:** at the bottom of the challan editor, for a challan entered twice or by mistake. It goes
  alone, through the same review with a warning to tick and a reason, and can be undone from the change log.
  The desk never voids anything by itself.
- **Large batches:** the grid takes up to `SANITATION_DESK_MAX_RECORDS` households (100), and up to
  `SANITATION_DESK_INLINE_RECORDS` (15) challans can be edited together. Before reading anything from AVNI, the
  page asks the server how to split the change (`batches.json`): each batch holds at most 15 records and about a
  minute of AVNI calls (`SANITATION_DESK_BATCH_CALLS`), worked out from the synced copy. A challan costs one read,
  plus, for each household it judges, the household, its enrolments and its sanitation visits; a date, phase,
  materials or unvoid change judges every household on the challan, adding a household judges only that one. Saving
  adds a last read, the write and its read-back. The batches are reviewed and saved one after the other, shown as one
  review with one reason, and the review says about how many minutes it takes in all. Each batch is its own entry
  in the change log; if one fails, the ones before it stay saved and the page says how many. A challan that alone
  needs more than a minute gets a batch of its own.
- **9 AM summary email:** changes saved from the desk are listed with the other AVNI updates, with the
  reason and a link to the change. Dry runs are left out. This is a scheduled email, and all scheduled emails are switched
  off at present (**Admin → Email purposes → All scheduled emails**); the change log has the same.
- **The change log** (`/sanitation-desk/changes/`) is filtered by **Date of the change** (billing cycle, financial year, or from
  and to dates) with its other filters. **Download CSV** and **Download Excel** give one line per changed answer, for everything the
  filters show. In a slum's list of challans, **Delivery date** fills *From* and *To* with a cycle or a year.
- **From the new mastersheet:** a household's drawer has "Correct in the Sanitation desk", for those who can
  open the desk.
- Previews that were never confirmed are dropped after a day.

## Old-date corrections (since 2026-12-28)

Tracking, Daily reporting and the Family factsheet each have a read-only AVNI question "Old-date limits lifted until"
(concept `208713de-5fce-4697-8a2c-48fda3dfb2c2`, same uuids on UAT and production; the forms' rules are built by
`avni-form-mcp/tools/gen-old-date-flag.mjs`). While that day is today or later (India time, included), the field team
can correct the entry in the app although it is old: on Tracking and Daily reporting the time limits and the "saved
on an earlier day" locks are lifted and the locked copies are written again from the corrected values on save; on the
factsheet the 3-month lock is lifted (copied answers are not copied again: what was saved is kept). After that day the
entry is locked as before. While the flag is on, the phone fills the read-only question "Old-date accepted values"
(Text, concept `24ee7f7d-baaf-4211-b7a7-e6ee0b347473`, Tracking and Daily reporting) with the old dates it accepted;
the desk never writes or clears it, and every desk write carries it through unchanged.

- **One entry:** open the house; the box "Old-date corrections" on the entry says whether they are allowed and until
  when. "Allow old-date corrections…" takes a number of days (1 to 30, 7 by default) and sets today + days; while it
  is on, "Change the day…" and "End early…" (removes the day). Each goes through the usual review with the reason
  "Allow old-date corrections" and a written reason, and is logged like every other change (who, when, why, before
  and after, read back from AVNI). It is saved on its own, never together with other corrections.
- **Many entries:** the page "Old-date corrections" (desk header; only for those who can save) takes a CSV or XLSX
  with the columns slum (name or id), household number, form (tracking, daily or factsheet), days, reason. Every row
  is checked against the web app's copy first and shown (ready, slum or household not found, several households
  with the number, several entries, no entry, invalid days, unknown form, reason too short, repeated row); nothing is
  sent until "Apply" is confirmed. Ready rows are then saved five at a time, each as its own logged change with its
  row's reason. A row whose live reading has a warning (for example a change in AVNI in the last 24 hours) or an
  error is not written; allow it from the entry, where the warning can be read and ticked. House numbers are matched
  as everywhere on the desk (whole numbers; leading zeros, spaces and case ignored).
- The write does not need the form cache to know the new question: the entry is sent back whole with the answer
  under its concept name and the read-back compares it as a day. Writes off (`SANITATION_DESK_WRITES_ENABLED`) makes
  both a dry run, as for every other save.
- The forms' rules were wrapped once more for this flag (marker "Old-date flag v2 (2026-12-28)"); the desk's reading
  of which questions the app hides sees through every wrapper (checked against the production and UAT exports of
  2026-12-28 for all three forms: the same conditions before and after). The copied-rule fingerprints
  (`rule_history.PORTED`) cover only the Material Delivery Register, so nothing there changed.

Verifying an agreement in Data verification can set the same switch for 1 to 5 days (see *Agreement check in AVNI* in
`data-verification.md`).

## On a phone

Up to 700 px wide each challan and household is a card: tap it to open it, tick its box to correct several together. The
editor fills the screen, its questions stand one under the other, and **Discard changes** and **Review changes** stay at the
bottom. The grid for many households scrolls sideways.

## Shifted houses

When house 43's material is shifted to 161 on the Tracking form, the original challan still names 43. The page
"Shifted houses" (desk header, `/sanitation-desk/shifted/`) lists those challans, one line each, with a button
"Change 43 to 161" or the reason why a person must look. Code: `services/shifted_challans.py`.

- **When there is a button:** both houses' own entries record the shift (same phase, original date and shift date);
  the challan is live, of that phase, lists the giving house, is within `VERIFICATION_DATE_TOLERANCE_DAYS` (2) of the
  original delivery date and not after the shift; its materials are all in the receiving house's entry; the receiving
  house is on no other challan for that material and did not shift the phase on; the receiving house is on no bill
  for that phase (drafts and trial bills count, cancelled ones do not); neither house is written off, in its entry or in the
  mastersheet (old write-offs too). A phase split over two houses puts both on. A receiving house that also has extra
  deliveries may be on their challans as well; when the dates do not say which challan is which, or when the giving
  house has extra deliveries, a person decides.
- **What it does:** the desk's usual checked and logged save. The giving house comes off, the receiving house(s) go
  on, and the line "House 43 changed to 161: Phase 1 material shifted on 26-12-2026" is added under the comment. The
  shift, and whether the giving house is on a second challan, is read again from AVNI at the review and right before the write. With any
  warning of the form's checks nothing is sent. Undo in the change log
  restores the houses and takes out only its own comment line.
- **Bills:** a bill of the giving house does not stop the button, because the bill follows the shift (*A bill follows a shift*
  in `docs/invoices.md`): right after the save it names the receiving house for the same money, and a paid bill waits for
  Accounts. A bill still stops it when the phase went to two houses, when the shift is from before `SHIFTED_BILLS_FROM`, or
  when an old-screen bill has no phase or no copy on the new page.
- **Left alone:** a challan dated after the shift is the giving house's own new material. While the giving
  house is on any other challan of that phase with the same material (that new one, or one of an earlier agreement), the
  form refuses the receiving house on the original challan (W11), so the line is for a person. A shift corrected or
  removed after the change is listed with a link to that change, never reversed. A change that was undone is not made
  again.
- **Automatic run** (`SHIFTED_CHALLANS_AUTOMATIC`): at most 25 changes a night (`CHANGES_A_NIGHT`), the rest the next night. It
  does nothing while the desk shows "The form's rules changed in AVNI", and it stops when AVNI does not answer or after 3
  errors in a row. In each of these cases, and when `SHIFTED_CHALLANS_USER` may not save, the step `shifted_challans` is not a
  success in the nightly job status (Admin → Job runs, and its mail when the scheduled emails are on) and gives the cause. A
  single change that failed or was not confirmed is told there too.
- **A save AVNI did not confirm** keeps its line with that reason: open the change and use "Check against AVNI".
- **The list** is made after the nightly sync, after "Sync now" of a slum, after a change, and by "Check again" (from the
  web app's copy; AVNI is not asked). Filter it by **Delivery date**; **Download Excel** gives the lines the filters show.
  `python manage.py shifted_challans --list` prints it without writing;
  `--apply --user <name>` changes the lines without any doubt. Both take `--slum <id>`.
- **Data verification:** a verified challan stays verified. The giving house's line on it is withdrawn and the
  receiving house's line arrives at the first level. The giving house is not reported as "Material given, no challan".
- **Before using it:** `makemigrations sanitation_desk` and `migrate` (table `ShiftedChallan`; until then the page says the
  list could not be read, the rest of the desk works), and the Material Delivery Register rule that accepts a
  receiving house on the original challan must be live, or the phone app refuses to save such a challan.

## Who may save, and the switch

- **Who:** administrators (superusers) and members of the group "Sanitation desk editors". Anyone else who can
  open the desk (the AVNI sync console's groups) reads, reviews and leaves notes, but cannot save; the AVNI write
  group of the console alone is not enough. The group is created by `manage.py seed_sanitation_desk`; members are
  added in Django admin.
- **The switch:** `SANITATION_DESK_WRITES_ENABLED` in `local_settings.py`, one for everyone. False (the default):
  every save is a dry run, checked and logged but not sent, and every page says so. True: saves reach AVNI.
  Restart the web app after changing it.

After switching on, correct one challan and one tracking entry first, read both in the change log, and open them
in the app as a field user who is not in `MasterUpdate(sanitation)`: the entry must open and save without an error.

## Not yet built

Creating a challan or a tracking entry, photos, and a background queue for saves (batches run from the open
page, so the page must stay open until they finish). See section 14 of the design.
