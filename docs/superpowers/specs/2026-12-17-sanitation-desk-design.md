# Sanitation desk: design

Date: 2026-12-17. Branch: `feature/sanitation-desk` (from `live`). Status: approved by the owner on 2026-12-17 (answers in section 17).

**As built on 2026-12-17** (phases 0 to 3). Differences from the text below:
- A mandatory answer cannot be removed (owner's decision), and every date the nightly sync copies into
  `ToiletConstruction` is mandatory, so "remove a phase" (section 8) and the `ToiletConstruction` mirror were not needed.
- The grid saves up to 25 entries inside the request; queued batches and the progress page are not built.
- Quantity standards that differ per city are not copied; the form's other data checks are (section 7.2).
- The challan and household lists are filtered in the browser, not paged on the server.
- Drafts in `sessionStorage` exist for the challan editor only.
- Added after the design, at the owner's request: the Household Level Daily Reporting form and the Family
  factsheet are corrected through the same editor and grid (`services/entries.py` holds one profile per form),
  with a "fill a phase in one go" tool for daily reporting's date-per-material layout (`services/daily_rules.py`).
- The golden cases for the lock table were run by hand against the real form rules (same text returned in
  all cases) and are pinned as expected strings in `avni_console/tests/test_locks.py`; no Node script is kept in the repo.

## 1. Why

The field team fills two AVNI forms for toilet material:

- **Material Delivery Register** (a subject, one per challan): challan number, delivery date, phase, materials, households served, challan photos.
- **Toilet Material & Construction Tracking** (a program encounter in the Sanitation program, normally one per household): agreement, the four material phases, construction, cancellation.

The forms lock what the field team filled. A challan cannot be saved from the app more than 2 days after its
delivery date, and tracking dates are frozen the day after they are entered. That is intended: **the field team
must not change old data.** But old data is sometimes wrong or incomplete (a household missed on a challan, a
wrong material, a wrong date), and today the only ways to correct it are the phone app with the
`MasterUpdate(sanitation)` group, or the spreadsheet upload in the AVNI console, which works by uuid.

The data team needs one place in the Shelter web app to make these corrections quickly and safely, and the
organisation needs to know afterwards **who changed what, when and why**.

Data integrity and accuracy come first. Where safety and speed pull apart, this design picks safety.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Add or remove households on a challan, and change its phase, materials, number and date. Several challans in one sitting.
2. Correct a household's tracking entry, one household at a time or many at once.
3. An Excel-like grid: pick records, pick questions, type values. An empty cell changes nothing; removing a value is a separate, explicit act.
4. Every check the forms make is re-checked by the web app, in plain words, before anything is sent.
5. Every change is logged in our own database: user, time, reason, before, after, result. The log cannot be edited.
6. Suggestions after a slum is picked: latest challans, recently updated tracking entries, households that fit a challan.
7. Notes against a household, so the team can tell each other what they found or did.
8. The page remembers where you were: search, filters, tab, page and open record survive Back and reload.

**Non-goals for this version**

- Creating a new challan or a new tracking entry (both need photos taken in the field).
- Adding, replacing or removing photos.
- Voiding records, undoing a change with one click, a "further delivery" on a phase (see section 14).
- Changing any AVNI form or rule. The forms stay exactly as they are.
- Any change to the phone app.

**Anti-goals: these would make the tool a failure even if it works**

- A change reaches AVNI without a reason and a log row.
- A save silently changes a field the user did not touch.
- The page shows stale data as if it were current.
- The desk's own bookkeeping (lock and history fields) leaves a record the phone app refuses to save.
- A value the phone app will refuse is saved without the user being told so first.
- The field team can use it to get around their locks.

## 3. What exists today (findings)

**AVNI external API** (read from the avni-server source and tried read-only against production):

| Fact | Consequence |
|---|---|
| `GET/PATCH /api/subject/{uuid}`. PATCH merges observations; a `null` removes one. | A challan can be changed field by field. |
| `GET/PUT /api/programEncounter/{uuid}`. No PATCH; PUT replaces every observation. | A tracking entry is fetched whole, changed, and sent back whole. |
| A Subject-type answer ("Households served") is stored exactly as sent: a list of household subject uuids. AVNI does not check them. | The web app must check every uuid itself. |
| Coded answers are sent by answer name; an unknown name is rejected (400). | Use the form's own answer names. |
| The API runs **no form rules**. | Every rule must be re-implemented in the web app. |
| No parameter says who made the change; AVNI records the API account. | Our own log is the only record of the real person. |
| `GET /api/subjects?subjectType=&locationIds=` lists subjects of a slum. Program encounters can be listed only by enrolment, not by subject or slum. | Challans can be listed live. Tracking entries per slum must come from our synced copy. |
| The app stores a date as the UTC instant of India midnight (`2026-12-15T18:30:00.000Z` is 16 Dec). The console writes a bare `YYYY-MM-DD`, which AVNI stores as sent. | Days are shown and compared in India time, and both forms count as the same day everywhere (rules, read-back, locks). The desk writes dates the way the console already does. |

**The web app** already has most of the plumbing:

- `avni.client.AvniClient`: token handling, timeouts, and a throttle (pause after every 100 requests) that is
  **per process**. Production runs 4 web workers plus the queue runner, so nothing enforces the agreed ceiling
  of 250 calls a minute across them today.
- `avni_console`: spreadsheet and single-record updates. `services/payload.py` builds the PATCH/PUT bodies,
  `services/values.py` reads cells (blank = no change, a clear token = remove), `services/locks.py` keeps the
  forms' lock fields in step, the job queue runs writes in the background, and each run keeps a before/after CSV.
- `survey.Record` / `survey.Answer`: a synced copy of every AVNI record per slum, with `last_modified_at` and
  `synced_on`. `survey.connector.sync_subject(uuid)` refreshes one subject and everything under it.
- `mastersheet/sheet/challans.py` and `visits.py` already read challans and tracking entries from that copy.
  Where a household has several tracking entries they use the newest done one, as the form's own rule does.
- `avni/sync/program_encounters.py::save_tracking` copies tracking dates into `mastersheet.ToiletConstruction`,
  the table behind the mastersheet, the dashboards and the sponsor checks. By design it **never blanks a date
  it already holds**.
- The job queue is claimed by cron every two minutes, one request at a time, oldest first. A queued batch can
  wait behind a long sync.
- `avni.AvniForm.definition` holds each form's full export, rules included, refreshed by a scheduled job.
- UI conventions: templates extend `admin/base_site.html`, jQuery and DataTables, the `ph-`/`ac-` styles, the
  shared slum search (`static/js/slum_search.js`), a CSP nonce on every inline script, no inline handlers.

**Gaps**

1. The console cannot set a Subject-type answer, so it cannot change "Households served".
2. It works by uuid and spreadsheet. There is no slum, challan or household screen.
3. It asks for no reason, and its log is a CSV per run, not something you can search by household.
4. `locks.py` writes only the plain key of the Phase 1 / Phase 2 lock. The forms also keep `_on` and a version
   list `_v` there (since 2026-12-04). A console change to a Phase 1 or 2 date, item or quantity therefore
   leaves the lock stale, and the phone app then shows the field team an error on that entry. This is an
   existing defect, fixed as part of this work (section 8).
5. Nothing checks that the record did not change in AVNI between preview and write.

**The two forms' rules** were read from production on 2026-12-17: 7 eligibility checks and 2 save checks on
the delivery register, 45 distinct checks on the tracking form. Section 7 sorts them.

## 4. Approaches

**A. Extend the AVNI console.** Add Subject answers and a reason field to the existing bulk update.
Cheapest, but the console is built around "upload a sheet of uuids". It would still have no slum or challan
view, no suggestions, no searchable log. It does not meet the main aim, an easy UI for the data team.

**B. A new app, `sanitation_desk`, built on the console's services.** New screens organised the way the team
thinks (slum, then challan or household), a new change log, and one shared "safe write" pipeline. It reuses
`AvniClient`, `payload`, `values`, `locks` and the job queue instead of copying them, and the console's bulk
update gets the lock fix for free. **Chosen.**

**C. Run the forms' real JavaScript rules on the server through Node.** One source of truth for the rules, but
it needs AVNI's model and rule libraries on the server and a faithful imitation of the phone's database for
every rule. Too fragile for a solo-maintained Django 3.0 / Python 3.6 server.

With B the rules exist twice (JavaScript on the form, Python in the web app). Two guards keep them honest:
golden test cases produced by running the real rules (section 12), and a drift alarm that fires when a ported
rule's text changes in AVNI (section 7.4).

**Rule checks on the desk: block or warn?** The form locks exist to stop the field team; the desk exists so the
data team can correct. So the desk blocks only what would corrupt data, and turns every other form check into
a warning that must be acknowledged one by one, with the reason logged. This mirrors what
`MasterUpdate(sanitation)` already means on the forms.

## 5. Overview

```
Browser (jQuery, server-rendered pages + JSON)
   │
sanitation_desk  views ── permissions (write group + city) ── CSRF, CSP
   │
   ├─ read side:  survey copy (lists, suggestions)  +  live AVNI fetch (the record being edited)
   ├─ rules:      Python ports of the form checks  → hard errors / warnings
   ├─ safe write: plan → preview → confirm+reason → re-fetch → write → read back → log → refresh copy
   └─ log:        ChangeSet / RecordChange / FieldChange / HouseholdNote   (our PostgreSQL)
   │
avni_console.services (payload, values, locks)  →  avni.client.AvniClient  →  AVNI
```

URL prefix `/sanitation-desk/`. Internal only: nothing here is linked from or readable by public pages.

## 6. Data model (new, in `sanitation_desk`)

Production runs PostgreSQL 9.3: `jsonfield.JSONField` (text), no `ON CONFLICT`, no JSONB queries. Migrations
are generated on the server after deploy, as for every app here.

**`ChangeSet`**: one confirmed save by one user.

| Field | Notes |
|---|---|
| `user`, `created_on` | who and when |
| `slum`, `city` | where (null for a multi-slum grid) |
| `source` | `challan`, `tracking`, `grid` |
| `reason_category` | `missed_household`, `wrong_material`, `wrong_phase`, `wrong_date`, `wrong_number`, `duplicate_cleanup`, `other` |
| `reason` | free text, required, at least 10 characters |
| `status` | `pending`, `running`, `done`, `partly_failed`, `failed` |
| `record_count`, `summary` | totals for lists |
| `job_request` | set when the batch ran in the queue |
| `token` | the one-time confirmation token (stops double submits) |

**`RecordChange`**: one AVNI record inside a change set.

| Field | Notes |
|---|---|
| `change_set` | parent |
| `kind` | `subject` or `program_encounter` |
| `record_uuid`, `form_uuid`, `label` | e.g. "Challan 0366" or "Tracking, house 0578" |
| `household_uuid`, `household_number`, `slum` | for per-household history |
| `before` | the full record as fetched just before the write |
| `after` | the full record as read back after the write |
| `avni_modified_before`, `avni_modified_after` | AVNI's own "last modified" stamps |
| `warnings` | the warnings shown and acknowledged, as text |
| `status` | `pending`, `written`, `verified`, `unchanged`, `conflict`, `failed`, `unverified` |
| `error`, `started_on`, `finished_on` | |

**`FieldChange`**: one question on one record.

| Field | Notes |
|---|---|
| `record_change` | parent |
| `concept_name`, `concept_uuid` | |
| `old_value`, `new_value` | JSON; household uuids are stored together with their numbers so the log reads without lookups |
| `action` | `set`, `clear`, `add`, `remove` (the last two for list answers) |
| `automatic` | true for lock fields the system moved along |

**`HouseholdNote`**: a message against a household.

| Field | Notes |
|---|---|
| `slum`, `household_uuid`, `household_number` | |
| `author`, `created_on`, `text` | |
| `record_uuid` | optional: the challan or tracking entry it is about |
| `change_set` | optional: written while saving a change |
| `status` | `open` or `done`; `closed_by`, `closed_on` |

Rules for these tables:

- **Append-only.** No view edits or deletes a `ChangeSet`, `RecordChange` or `FieldChange`. In Django admin
  they are registered read-only with add, change and delete permissions off. A note's text is never edited;
  only its status changes.
- **Write-ahead.** The `ChangeSet` and its `RecordChange` rows are saved as `pending` *before* the first call
  to AVNI. If the server dies mid-write, the row stays `pending` or `written` and is shown as "outcome
  unknown" with a button to re-check it against AVNI.
- Indexes on `record_uuid`, `household_uuid`, `(slum, created_on)`, `(user, created_on)`.
- Notes and logs hold household numbers and uuids, no names, phones or photos.

## 7. Rules

### 7.1 Hard checks: the desk refuses, no override

These protect the data itself. They apply to every screen.

**Scope.** H1, H2 and H10 judge the record. The others judge **what the change touches**: the households being
added, the fields being set or cleared. A fault that was already there in a field the change does not touch
(a challan with no materials, a household voided since) is shown as "already so before this change" with an
offer to fix it, and never blocks an unrelated correction.

| # | Check |
|---|---|
| H1 | The record exists in AVNI, is not voided, and is of the expected type and form. |
| H2 | The record's AVNI "last modified" stamp is the one the user was shown (section 8, step 6). |
| H3 | Every household uuid is a live, non-voided subject of type `Household`. |
| H4 | Every household is in the same AVNI location as the challan. |
| H5 | A coded value is one of the form's own answers; a number is a number; a date is a real date. |
| H7 | The change does not clear a mandatory question (the app could not save the record afterwards). |
| H8 | The change does not remove a challan's last household, its phase or, for Phase 1 and 2, its last material. |
| H9 | Lock fields, history fields and photos cannot be chosen for editing. |
| H10 | The user may write to AVNI and has access to the record's city. |
| H11 | A challan whose phase changes must have its materials re-chosen (Phase 1 and Phase 2 use different lists). |

### 7.2 Warnings: shown per record, each must be ticked, logged with the reason

**Delivery register** (same wording as the form):

| # | Check |
|---|---|
| W1 | Household has no tracking entry / is not in the Sanitation program. |
| W2 | Its agreement is cancelled. |
| W3 | The challan's phase is not ticked in "Material given so far". |
| W4 | Phase 2 or door without Phase 1. |
| W5 | A material of the challan is not ticked in the household's tracking entry. |
| W6 | The phase date is missing, or more than 30 days from the challan's delivery date. |
| W7 | Household is already on another challan for the same phase and material. |
| W8 | Another challan in the slum has the same number (compared without case and spaces). |
| W9 | Changing the delivery date of a saved challan. |
| W10 | A delivery date in the future, or (for a date being changed) more than 2 days back at the time of entry is **not** checked: that window is a field-team lock. |
| W11 | The challan's phase came to the household by shifting from another household (it is in that household's challan). Form rule of 2026-12-18: "Shifted material (locked)" of the newest tracking entry names the phase with its original delivery day, and the entry's date of that phase is still that day. Checked after W2, before W3. |

A warning is raised only for what the change touches: households being **added**, or every household when the
phase, materials or date change. Households already on the challan and untouched are not re-judged, so an old
challan can be corrected without first clearing unrelated history.

**Tracking form**, sorted by kind:

| Kind | Checks | On the desk |
|---|---|---|
| Field-team locks: "today or the previous working day", "saved on an earlier day so it cannot be changed / unticked / lowered", "cannot be changed once saved" | 20 | Not applied. This is what the desk is for. The log marks the change as "lock overridden". |
| Date order: before the agreement, before the Phase 1 delivery, completion before start, completion before the latest delivery | 5 | Warning |
| Windows: first material within 60 days of the agreement, later material within 45 days of the first, cancellation within 45 days of the agreement | 3 | Warning |
| Ranges and standards: bricks 1–670, cement 1–8, sand 1–64, tile boxes 1–6, quantity fixed by the support type | 12 | Warning |
| Consistency: a delivery date without a vendor, a completion date without a start date, a phase ticked without its date or items (or the reverse) | 4 | Warning, with a one-click "also clear the fields of this phase" where that applies |
| Future date | 1 | Warning (owner, 2026-12-17: no form rule blocks on the desk) |

**What the phone will do afterwards.** The app re-checks an entry whenever the field team opens it. Field-team
locks are kept satisfied by the lock fields (section 8), so they never block. But a range, order, window or
consistency check, and W1 to W7 on a challan still inside its 2 days, will block a field worker who opens that
record later, exactly as it does today after a `MasterUpdate(sanitation)` member saves such a value in the
app. Every warning of this kind therefore carries a second line in the review: **"The field team will not be
able to save this entry in the app until this is corrected."** It stays overridable (open question 1).

### 7.3 What the desk does not copy

The forms also *hide* questions by rule (items by city, vendors by city, pages by phase). The desk ports only
the page-by-phase rule. Other hidden questions are shown on the desk, tagged "not shown in the app for this
record" where the port knows it, and editing one raises a warning. Builder: list the visibility rules found
and port the cheap ones; do not block on the rest.

### 7.4 Rule history and drift alarm

**Rule history (owner, 2026-12-17).** The daily form cache refresh already stores each form's export. After it,
a step stores the rules of the two forms in `FormRuleSnapshot`: one row per rule (form, where it sits, the
question's name, the rule text, its SHA-256, first seen, last seen). A rule whose text changed gets a new row,
so the table is the history of every rule change, with dates. The desk shows it on a "Form rules" page with
the old and new text side by side, and every change set records which snapshot of each form was current.

**Drift alarm.**

Each ported rule records the SHA-256 of the AVNI rule text it was ported from. After every form cache refresh
a check compares them with `AvniForm.definition`. On a mismatch:

- the desk shows a banner on the affected screen: "The form's rules changed in AVNI on <date>. These checks
  may be out of date.";
- saving still works, but the banner text is written into the change set;
- the developer is told through the existing job-failure notification.

The hashes are updated only by a developer, in code, after re-porting.

## 8. Safe write: one pipeline for every screen

1. **Load live.** Fetch the record(s) from AVNI now. The synced copy is never the basis of an edit.
2. **Plan.** Turn the user's input into field changes. Drop changes equal to the current value.
3. **Add lock fields** (table below), marked `automatic`.
4. **Check.** Run hard checks and warnings on the planned result.
5. **Preview.** Show before → after for every field of every record, hard errors, warnings, and the exact
   count: "This will change 3 records in AVNI." A one-time token ties the preview to the plan.
6. **Confirm.** The user ticks each warning, picks a reason category, writes the reason, presses Save. The
   server then:
   1. spends the token (a second submit does nothing);
   2. saves the `ChangeSet` and `RecordChange` rows as `pending`;
   3. for each record: re-fetches it and compares AVNI's "last modified" stamp with the previewed one. If it
      differs, the record is marked `conflict`, nothing is written, and the user is shown what changed;
   4. writes (PATCH for a challan, PUT for a tracking entry) → `written`;
   5. reads the record back and compares **every** observation: changed fields must equal the new values, all
      other fields must equal `before` → `verified`. Any difference → `unverified`, shown in red, never hidden;
   6. saves `after` and the `FieldChange` rows;
   7. refreshes our copy (a failure here is reported but does not undo the change). A challan is refreshed at
      once with `sync_subject` (one call). A tracking entry belongs to a household whose whole tree
      `sync_subject` would fetch, so its households go into one `subject_sync` job instead; until that runs,
      lists tag the household "changed on the desk, copy updating" and show the verified values from the log.
   8. mirrors removals into `ToiletConstruction` (see "The web app's own toilet table" below).
7. **Result.** Per record: saved and checked, unchanged, conflict, failed, not verified. Failed and conflict
   records can be reopened with the same input.

**Where it runs.** Up to 10 records: inside the request, about 3 AVNI calls per record (re-fetch, write, read
back) on top of the fetches made for the preview. More: one job in the existing queue. The queue starts a job
within two minutes but one at a time, so the progress page says honestly "waiting to start, N jobs ahead"
before it lists records as they finish; the user can leave and come back. The batch ceiling is
`SANITATION_DESK_MAX_RECORDS` (default 200).

**Call budget.** Because the client's throttle is per process, the desk counts its own AVNI calls in a small
database counter per minute, shared by all workers and the queue, capped at
`SANITATION_DESK_CALLS_PER_MINUTE` (default 100, leaving room for a running sync). At the cap, reads wait
briefly and say "AVNI is busy"; a write never starts unless the budget covers the whole record.

**Never partial inside a record.** A record is written with one call. Across records there is no transaction
in AVNI, so a batch can end partly done; the result page and the log say exactly which.

**Two people, one record.** Step 6.3 catches it: the second save is a conflict. In addition a record counts
as busy while it has a `RecordChange` in `pending` or `written` younger than 10 minutes; a second write to it
is refused with the name of the person saving. (The console has no such per-record mark; this is new.)

**Phones.** A phone that syncs after a desk change gets the new values. A phone holding an **unsynced** edit
of the same record will overwrite the desk change when it syncs; AVNI keeps the last write. The desk cannot
prevent this. It reduces the risk by showing "last changed in AVNI <when> by <whom>" on every record and
warning when that is within the last 24 hours.

**Lock fields the pipeline maintains**

| Form | When this changes | The pipeline also writes |
|---|---|---|
| Delivery register | Delivery date | `Delivery date (locked)` = the same value |
| Tracking | Date of agreement | `Date of agreement (locked)` = the same value (exists today) |
| Tracking | Door, septic tank, construction start / complete / drainage, cancellation, shifting dates | In that page's JSON lock: `lock[key]` = the day and `lock._on[key]` = `"earlier"`, which is exactly what the app itself writes for a date saved on an earlier day, so the date stays locked for the field team. Date cleared: both removed. |
| Tracking | Phase 1 or Phase 2 date, items or quantities | In `Saved dates (locked) - Phase N`: the **latest version** in `_v` is replaced by the corrected date, items (sorted, as the app stores them) and quantities, keeping its `on`; `lock[key]` and `_on[key]` follow it. `Phase N delivery history` is rewritten in the form's own wording. A lock that has no `_v` yet gets only `lock[key]`; the app builds the first version itself. |
| Any | Lock missing or empty | Left missing; the app builds it from the saved values when the entry is next opened. |

A desk change to Phase 1 or 2 is always a **correction of the latest delivery**, never a further delivery.

**Removing a phase.** Unticking Phase 1 or 2 with "also clear this phase's fields" removes the phase
**entirely**: its date, items, quantities and vendors are cleared, the lock's key and `_on` entry are removed,
its version list becomes empty and the history text is cleared. The review lists every delivery version that
will be dropped; they stay in our log's `before`. The desk does not "roll back to the previous delivery"; to
do that, correct the fields to the earlier values.
For each row of this table the builder proves, with the real form rule (section 12), that after the write the
app shows a non-`MasterUpdate` user no error and recomputes the same lock text. Both were checked by reading
the production rules on 2026-12-17; the tests make it permanent.

One known edge: the form compares a delivery entered **today** with the delivery before it. If the desk
corrects such a same-day delivery to something the earlier one contradicts (an earlier date, fewer items, a
lower quantity), the field team sees the form's error on that entry until midnight. The desk raises a warning
for exactly this case and names the earlier delivery.

This fix lives in `avni_console/services/locks.py`, so the console's bulk update gains it too.

**The web app's own toilet table.** The nightly sync never blanks a date in `ToiletConstruction`, so a date
removed on the desk would stay on the mastersheet and dashboards for ever. When a desk change **removes** a
tracking value that `tracking_fields` maps to a `ToiletConstruction` column, the pipeline blanks that column
for that household in the same step, and logs it as a `FieldChange` marked "web app table". Values that are
set or changed reach the table through the normal sync. The nightly sync itself is not changed (open
question 2).

**Dry run.** `SANITATION_DESK_WRITES_ENABLED` is `False` by default. With it off, the pipeline does everything
except step 6.4, marks the change set as a dry run, and the page says so in a banner. Development machines
talk to production AVNI, so writes stay off there; production turns it on.

## 9. Screens

All pages share one header: slum search, the chosen slum with its city and ward, tabs, and a freshness line.

### 9.1 Home: `/sanitation-desk/`

```
┌──────────────────────────────────────────────────────────────────────────────┐
│ Sanitation desk                                   [ Find a slum by name    ] │
├──────────────────────────────────────────────────────────────────────────────┤
│ Your recent slums            Your recent changes            Open notes       │
│  Katkari Pada   (2 h ago)     Challan 0366, +2 houses  ✔     0578 "check…"   │
│  Panchasheel    (yesterday)   Tracking 0581, P1 date   ✔     12A  "photo…"   │
│  …                            Grid, 14 records     1 failed   …              │
└──────────────────────────────────────────────────────────────────────────────┘
```

Empty state: "Pick a slum to start." The last slum opened is remembered per user.

### 9.2 Slum page: `/sanitation-desk/slum/<id>/`

```
Katkari Pada, Airoli, Navi Mumbai        [Challans 12] [Households 86] [Grid] [Changes] [Notes 3]
Challans: live from AVNI just now · Households: copy synced 3 h ago  [Refresh this slum]
```

**Challans tab** (default). Live list from AVNI, newest first.

```
[ Search challan or house no ]  Phase [All ▾]  Flag [All ▾]  From [ ] To [ ]         [Edit ticked (0)]
☐ No.    Delivered    Phase    Materials               Houses   Flags              Last changed
☐ 0366   16-12-2026   Phase 1  Bricks, River sand…     4        —                  16 Dec, in the app
☐ 366    16-12-2026   Phase 1  Bricks, River sand…     1        Same number: 0366  16 Dec, in the app
☐ 0926   15-12-2026   Phase 2  Pan, Tiles, Hardware    8        1 house: P2 date   15 Dec, in the app
☐ 361    09-12-2026   Phase 1  not recorded            3        No materials       9 Dec, in the app
```

Below it, a suggestions panel: **"Households that may be missing a challan"**. These are households whose
tracking entry has a phase ticked and dated, with no challan for it, grouped by phase and date, each with
"Add to a challan ▸" listing the challans it fits (same phase, date within 30 days, materials covered).

**Households tab** (the tracking desk).

```
[ Search house no ]  Status [All ▾]  Phase given [All ▾]  Flag [All ▾]  Updated [Any time ▾]   [Edit ticked in grid (0)]
☐ House  Status              P1          P2          Door   Septic   Challans        Updated      Notes
☐ 0578   Not started yet     16-12 ✔     —           —      —        0366            16 Dec       —
☐ 0581   Under construction  10-12 ✔     14-12 ✖     —      —        0364            15 Dec       2 open
☐ 12A    Agreement cancelled 02-12 ✔     —           —      —        0357            12 Dec       —
```

One row per household. If a household has several tracking entries the row shows the newest done one, a
"2 entries" tag, and its panel lists the others; the user picks which to open. ✔ / ✖ says whether a challan covers that phase. Sorted by "Updated", newest first, so the most recently
filled entries are on top. Flags: phase without a challan, challan without the phase ticked, dates in the
wrong order, cancelled but on a challan.

Lists are paged and filtered on the server.

### 9.3 Challan editor

Opens as a wide panel over the list (its own URL, so Back closes it and the list is as it was).

```
Challan 0366 · Phase 1 · delivered 16-12-2026             last changed in AVNI: 16 Dec 17:59, in the app
───────────────────────────────────────────────────────────────────────────────────────────────────────
Challan number  [0366      ]      Delivery date  [16-12-2026]  (changing it needs a reason)
Phase           (•) Phase 1  ( ) Phase 2  ( ) Phase 3 (door)  ( ) Septic tank
Materials       [✓ Bricks] [✓ River sand] [✓ Cement] [ Crush sand] [ Fine sand] [ Sanala] [ Pre-mix plaster]

Households on this challan (4)
  0578 ✔   0579 ✔   0581 ⚠ P1 date 41 days away   0590 ✔                         [remove] on each

Add households                         [ Type or paste house numbers: 0583, 0584, 12A ]
  Fits this challan (6)                                Needs attention (71)
  ☐ 0583  P1 16-12 · Bricks, River sand, Cement        ☐ 0592  Cement not ticked in tracking
  ☐ 0584  P1 15-12 · Bricks, River sand, Cement        ☐ 0601  already on challan 0364 for Bricks
  ☐ 0588  P1 16-12 · …                                 ☐ 0610  no tracking entry yet   [Open tracking]

Notes for these households (1 open)                                      Photos: 1 (view only)
───────────────────────────────────────────────────────────────────────────────────────────────────────
Changes so far: + 0583, + 0584                                     [Discard]   [Review changes ▸]
```

Details:

- "Fits this challan" comes first and is ticked with one click. "Needs attention" always shows the reason in
  the form's own words, and a link to that household's tracking entry.
- Pasting numbers resolves them against the slum: found, not found, more than one match. Nothing ambiguous is
  added silently. Numbers match the way the mastersheet matches them (leading zeros, alphanumeric).
- Before "Review", the households being added are fetched **live** from AVNI and re-checked; the lists above
  come from the synced copy and say so.
- Changing the phase clears the materials and asks for them again (H11).
- Removing a household is shown in red in the summary line and in the review.
- **Several challans:** tick them in the list and press "Edit ticked". They open as stacked cards with one
  shared review and one reason. A shared action bar applies one change to all of them: "add these households
  to each", "set materials to …".

### 9.4 Household panel and tracking editor

Clicking a household opens its panel:

```
House 0578 · Katkari Pada                                 tracking last changed in AVNI: 16 Dec 17:57
[Tracking entry] [Challans (1)] [History (3)] [Notes (0)]
───────────────────────────────────────────────────────────────────────────────────────────────────
Agreement        Date of agreement 12-12-2026 · Type A · Navi Mumbai · Material given: Phase 1
Phase 1          Items: Bricks, River sand, Cement · Delivered 16-12-2026 · Bricks 180, River sand 28, Cement 4
                 Vendors: …        Delivery history: Version 1 (entered on 16-12-2026) …
Phase 2          not given
Construction     Not started yet
                                                                                   [Edit this entry]
```

"Edit this entry" turns the same layout into inputs, page by page as in the app. Every input shows the
current value; a changed input is highlighted with the old value beside it; each has "undo" and, where the
question is not mandatory, "remove value". Lock, history and photo questions are shown read-only. Unticking a
phase offers "also clear this phase's fields". Then "Review changes ▸".

The **History** tab lists every desk change to this household's records. The **Notes** tab is the thread.

### 9.5 Grid: bulk changes

Three steps on one page.

```
1  Records    Target: (•) Tracking entries  ( ) Challans
              86 in this slum · 14 chosen     [Choose from the list] [Paste house numbers or uuids]
2  Questions  [+ Add question ▾]   Phase 1 delivery date ✕   Construction status ✕   Phase 1 vendors ✕
3  Values     Empty cell = no change.

   House   Phase 1 delivery date        Construction status                Phase 1 vendors
           now          new             now                 new            now          new
   0578    16-12-2026   [          ]    Not started yet     [        ▾]    SMK trading  [       ▾]
   0581    10-12-2026   [12-12-2026]    Under construction  [        ▾]    —            [SMK tr…▾]
   0590    —            [          ]    Not started yet     [ REMOVE  ]    —            [       ▾]
   Fill a whole column: [          ]                        [        ▾]                 [       ▾]

   3 cells changed in 2 records · 1 value will be removed                          [Review changes ▸]
```

- A cell has three states: untouched (empty), a new value, or **remove**. Remove is set from the cell's menu,
  never by typing a blank, and shows as a red tag.
- Inputs match the question: date picker, the form's answer list, number. A coded cell cannot hold free text.
- Paste from Excel fills a block of cells; each pasted value is read like a typed one and bad ones are marked
  in place.
- "Fill a whole column" sets every chosen row and can be undone.
- The current value is always visible beside the input, so the user sees what is being replaced.
- Records can come from several slums when pasted by uuid.
- Above 10 records the save runs in the queue. A progress page lists the records as they finish.

### 9.6 Review and confirm (shared by every screen)

```
Review: 2 records will change in AVNI
───────────────────────────────────────────────────────────────────────────────
Challan 0366
   Households served     + 0583, + 0584                    (4 → 6 households)
   ⚠ 0584: Phase 1 date in its tracking entry (15-11-2026) is more than 30 days
           from this delivery date                              [ ] I have checked this
Tracking, house 0581
   Phase 1 delivery date        10-12-2026 → 12-12-2026
   Saved dates (locked) - Phase 1     updated automatically
   Lock overridden: this date was saved on an earlier day
───────────────────────────────────────────────────────────────────────────────
Why is this change needed?   [Missed household ▾]
[ Challan photo shows 6 houses; two were left out when it was filled.        ]
Add a note to these households (optional)  [                                 ]

                                   [Back to editing]   [Save 2 records to AVNI]
```

- Save is disabled until every warning is ticked and the reason is filled.
- A hard error replaces the Save button with "Fix these first" and lists them.
- The button always states the number of records.
- With writes switched off, the button reads "Dry run: check 2 records" and a banner says nothing will be sent.

### 9.7 Result

Per record: ✔ saved and checked · — unchanged · ⚠ changed by someone else, nothing written · ✖ failed (with
AVNI's message) · ⚠ written but not verified. Buttons: "Reopen the failed ones", "Back to the slum", "See
this in the change log".

### 9.8 Change log: `/sanitation-desk/changes/`

```
Slum [      ]  House [    ]  Challan [    ]  Who [All ▾]  Form [All ▾]  Result [All ▾]  From [ ] To [ ]   [Download CSV]
When           Who      What                              Reason                       Result
17 Dec 15:42   user A   Challan 0366: + 0583, + 0584      Missed household: challan…   ✔ 1 record
17 Dec 15:10   user B   Grid: 14 tracking entries         Wrong date: vendor bill…     13 ✔  1 ✖
```

A row opens the full change set: every record, every field before → after, automatic lock changes, warnings
acknowledged, AVNI stamps, and the result. A change set left `pending` or `written` shows "outcome unknown"
with "Check against AVNI". The same log, filtered, is the slum's Changes tab, the household's History tab and
a challan's history.

### 9.9 Notes

A thread per household: text, author, time, optional link to a challan, a tracking entry or a change set,
status open or done. Written from the household panel, the challan editor, or the review step. The slum's
Notes tab lists open notes first; the Households tab shows the open count. Notes stay in our database and are
never sent to AVNI or shown outside the desk.

## 10. UI behaviour

**State that survives Back and reload**

- Slum, tab, search text, filters, sort, page size and page number live in the URL query string.
- Opening a challan or household pushes a history entry; Back closes it and restores the list's scroll.
- Unsaved input is kept in `sessionStorage` per record and offered back ("You have unsaved changes from 14:02.
  Restore / Discard"). It is cleared on save or discard and is never treated as saved.
- Leaving a page with unsaved input asks first.
- The last slum per user is kept in `localStorage`.

**Honesty about freshness.** Every list says where its data came from and how old it is. Anything used for a
decision is re-fetched live before the review.

**Clarity**

- One primary button per screen. Destructive things are red and named ("Remove 0581 from this challan").
- Messages say what happened and what to do next, in the forms' own words where a form rule is involved.
- Loading shows skeleton rows; a slow AVNI call says "Asking AVNI…" and can be cancelled before the write step.
- Keyboard: Tab and Enter move through the grid, Esc closes a panel, `/` focuses search.
- Works at 1280 px wide and up; lists scroll inside their own area with a fixed header.

**House style.** `admin/base_site.html`, the `ph-`/`ac-` styles, the shared slum search, jQuery and
DataTables with server-side paging, `escapeHtml()` / `.text()` for every stored value, `csrf.js`, a nonce on
inline scripts, no inline handlers, no new external hosts.

## 11. Access

| Action | Who |
|---|---|
| Open the desk, read lists, the log and notes | Superusers and members of `AVNI_SYNC_GROUPS` or `AVNI_WRITE_GROUPS`, limited to their cities (`slum.has_permission`) |
| Write a note | The same |
| Save a change to AVNI | Superusers and members of `AVNI_WRITE_GROUPS`, limited to their cities |

Every view is login-protected and POST-only for writes, with CSRF. Record uuids from the browser are never
trusted: the server re-derives slum and city from the live record before checking access.

## 12. Testing

- **Unit tests** against a fake `AvniClient` (the existing `use_client` pattern): planning, each hard check,
  each warning, the lock table, the pipeline's order, conflict, read-back mismatch, double submit, dry run,
  a crash between "pending" and "written".
- **Golden rule cases.** A small Node script in `developer_scripts/` runs the real form rules, taken from a
  form export, over a set of cases and writes inputs and expected results to JSON fixtures. Python tests run
  the ports over the same fixtures. The script is a developer tool; the server never runs it. It also covers
  the lock table: after a desk write, the real lock rule must return the same text and no error.
- **View tests:** permissions per role and city, CSRF, the VAPT guard tests, paging and filters.
- **By hand, before production writes are switched on:** one case per lock row of section 8 and one challan
  with households added, each opened and saved in the app by a non-`MasterUpdate` user. The phone app and the
  web app both talk to production AVNI, so this needs designated test records on production (open question 3).

## 13. Build order

| Phase | Contents | Result |
|---|---|---|
| 0 | App, models, access, safe write, call budget, dry-run switch, change log screens | A logged, verified write path with no editing screen yet |
| 1 | Home, slum page, Challans tab, challan editor (one and several), delivery register rules, notes | Today's problem is solved |
| 2 | Households tab, household panel, tracking editor, tracking rules, the whole lock fix in `locks.py` (`_on`, Phase 1 / 2 versions, history text) with its golden cases, the `ToiletConstruction` mirror | Single tracking corrections |
| 3 | Grid for tracking entries and challans, queued batches, progress page | Bulk corrections |

Phase 1 needs only the delivery-date lock, which is new code. The change to `locks.py` also changes the live
console's bulk update (there it is a defect fix, with no off switch), so it ships only in phase 2, after its
golden cases and hand tests pass.

Each phase is usable on its own and ships with writes off until its hand tests pass. `content.md` is updated
at the end of each phase.

## 14. Later, not now

- One-click "revert this change" from the log (a new change set restoring `before`, refused on conflict).
- Desk changes in the 9 AM summary email.
- Voiding a duplicate challan.
- Recording a further Phase 1 / 2 delivery (a new version) from the desk.
- Creating a challan from the web with a photo upload.
- A link from the mastersheet's challan tab into the desk.

## 15. Decisions made in conversation

- The delivery register's date rule is **not** fixed; the field team stays locked after 2 days (2026-12-17).
- `MasterUpdate(sanitation)` members skip every check on that form in the app (applied to production and UAT, 2026-12-17).
- Corrections go through this web tool, with a reason and a full log in our system.
- The tracking desk must support bulk updates.
- Each household carries notes for the team to communicate.
- UI ease and data accuracy are the priorities.
- No form rule blocks a change on the desk: each shows as a warning and is logged. A mandatory answer can be changed but not removed.
- The form rules are stored with the daily sync, so rule changes are tracked over time.

## 16. Calls made by the designer (correct any of these)

1. A new app `sanitation_desk` at `/sanitation-desk/`, reusing the console's services.
2. Form rules are ported to Python, guarded by golden cases and a drift alarm.
3. The desk blocks only integrity errors; other form checks are warnings acknowledged one by one.
4. Up to 10 records save inside the request; more go to the queue; 200 is the ceiling.
5. A reason needs a category and at least 10 characters of text.
6. A desk change to Phase 1 / 2 corrects the latest delivery; it never adds a delivery.
7. The delivery date of a challan can be changed on the desk, with a warning.
8. Notes are internal, are not sent to AVNI, and are never edited after posting.
9. Writes are off by default and are switched on per environment.
10. Access reuses `AVNI_SYNC_GROUPS` / `AVNI_WRITE_GROUPS` and city permissions.
11. No new challans, photos, voids or one-click undo in this version.
12. Hard checks judge only what the change touches; older faults are shown, not enforced.
13. Unticking a phase with "also clear" removes the phase and its delivery versions entirely.
14. The desk keeps its own AVNI call budget (100 a minute) across all workers.
15. A household with several tracking entries shows the newest; the user can open the others.
16. After a tracking change the local copy is refreshed by a queued job, not inside the request.

## 17. Open questions for the owner

Answers given on 2026-12-17: (1) no form rule blocks on the desk; each is a warning, logged. A mandatory answer
can be changed but never removed. (2) not answered: the recommendation stands. (3) the phone app talks to
production only and the desk writes to the production server directly; there are no separate test records,
so writes stay off by default and are switched on by the owner. (4) not answered: the reading below stands.
Also asked for: store the form rules with the daily sync so rule changes can be tracked (section 7.4).

1. **Values the app will refuse.** The desk lets the data team save a value the form would reject (bricks
   700, a completion date before the start date) after ticking a warning that says the field team will not be
   able to save that entry in the app. Recommended: keep it overridable, as `MasterUpdate(sanitation)` is in
   the app. Alternative: block ranges and date order outright on the desk.
2. **Removed dates and the mastersheet.** Recommended: when the desk removes a tracking date, blank it in
   `ToiletConstruction` too, logged. Alternative: leave that table alone and show the mismatch.
3. **Hand tests.** Which slum, households and challan on production may be used as test records, and which
   field login (not in `MasterUpdate(sanitation)`) opens them on a phone?
4. **Notes.** Read as: a message thread per household, inside the web app only, visible to everyone who can
   open the desk. Is that what was meant?
