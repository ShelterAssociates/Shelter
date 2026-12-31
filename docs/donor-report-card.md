# Donor report card — what it is, and how to run it

The monthly one-page card Shelter sends a donor, and the screen staff use to make it.
Everything is under **Reports → Donor Report** and is for signed-in staff only.

---

## 1. The problem

A donor gets a one-page A4 "Monthly Progress Updates" card: what the project has
delivered against its targets, work progress per slum, who benefited, photos and
remarks.

Until November 2026 the numbers were typed into seven Django admin tables, and the
card was a separate template. Nobody could see which box fed which part of the card,
and the only way to look at the result was to generate a PDF. The reports tables on
production had also never been usable (§8).

Donors asked for changes to the card itself after the January 2026 HDFC Life card:
their own logo, full names instead of "OHOT", icons that were not squashed, photo
captions, and a work progress table that shows outcomes rather than internal steps.

---

## 2. What the feature does

### The Donor Report tab (`/reports/` → Donor Report)

Every donor project is a box: its name, donor, period and slums, and one tile per
month. A tile says where the month stands — **Not started**, **Draft**,
**Ready to check** (filled from the records, §12), **Completed v2**, or
**Draft · v3 in progress** — and opens the month's editor.
There is a search box, and a **New donor project** button.

A new donor project needs an existing sponsor project (one that has no donor report
yet), the first and last month, and at least one slum. Sponsors and sponsor projects
are not created here; the form links to the Sponsor Projects screen in the admin.

### The editor (`/reports/donor-report/<month id>/`)

Fields on the left, the real card on the right.

- Typing in a field changes the card at once. Clicking a number, a caption or the
  remarks **on the card** lets you type there, and the field on the left follows.
- The field you are in is outlined on the card, so it is always clear where a value
  lands.
- Changes save by themselves about a second after you stop typing. If two people
  have the same month open, the second save is refused with a message to reload, so
  nobody overwrites anybody.
- **The numbers are totals so far.** A month nothing has been entered for starts,
  once, from the latest earlier month that has numbers, and each field shows last
  month's value beside it.
- **Every box has a limit that keeps the design whole**: see "Limits" below. A value
  over it is refused with a message that names the box and the limit. Nothing is cut.
- Up to nine photos, each with a caption. They are resized on upload and can be
  dragged into order.
- **The card is always one page, and the page grows to fit.** It is A4 as long as the
  content fits, then 1% larger in width and height at a time, up to 125%. It keeps
  A4's shape, so on paper it prints with "Fit to page" and no blank strips. The
  editor says the size under the card. Only a card too long for 125% cannot be
  finished.
- With **three or more slums** the work progress table has a row per slum and a total
  row; with one or two the slums are columns, as before.
- Deliverables, beneficiary cards and photos have **the same space at the left edge,
  between the boxes and at the right edge**, however many there are. From six, they
  stand in two rows, each centred.
- **History**, at the bottom, lists who changed what and when (§13).

### Project settings

One panel for everything that is the same in every month of a project:

- the period (it can be made longer; months already made are kept) and the slums;
- the donor's logo;
- deliverables — add one from the list, create a new one with its icon, set its
  target and unit, remove it from the project;
- **which work progress rows the donor sees**, and in what order. Rows that are
  switched off are still filled in every month under "Not on the card (internal)"
  and never reach the card;
- which beneficiary indicators show (at most nine; a project that has never chosen
  shows the first four), and their order;
- the name printed for a deliverable, indicator, parameter or slum on this
  project's cards, when it should differ from the name in the list;
- the card's title, section headings and the label of the locations line;
- new work progress parameters and beneficiary indicators, and their icons.

### Adjust layout

A switch above the card. In this mode a block of the card can be dragged up to 40px
from its designed place (less for the wide blocks, the photos and the footer, which
would leave the page), or nudged with the arrow keys (Shift for 5px). Logos and
icons can be resized between 70% and 130%. Holding Alt while dragging a photo
chooses which part of it shows in its frame. A layout belongs to its month; a switch
copies it to the project, and a month without a layout of its own uses the
project's.

### Finishing a month, and versions

**Check PDF** makes the real PDF of the draft and opens it. Nothing is frozen.

**Finish this month** opens a box that lists what is left, each line with a link to
where it is fixed: the project needs a sponsor and a donor logo, every deliverable a
target and an icon, the month at least one photo and every photo a caption, and the
card must fit one page. With auto-fill on, every line filled from the records must be
checked too. Numbers the records could not give are listed first, as a warning: they
do not stop the month, and the card shows a dash for them (§12). Finishing freezes the card as **version N**, marks the month completed,
and then has its PDF made. The page says "Nov 2026 is finished as version 1", with the
PDF beside it.

**The month is finished even when the PDF service is down.** The version then says
"The PDF is not made yet", and its **Make the PDF** link makes it later. Why the
service failed is in `app.log`.

Changing something on a completed month starts the next version; the finished one is
not touched. A save that changes nothing leaves the month completed. A completed month
can also be finished again when only the project's settings changed what it shows.
Every version stays in the **Versions** box with its date, who finished it and an
optional note, and can be downloaded, viewed, or copied back into the draft.

### Limits

| Box | Most |
|---|---|
| any number, and a target | 999,999, whole; `12,345` and `1,23,456` can be typed |
| remarks | 1,000 characters and 12 lines; empty lines around them are dropped |
| a photo caption | 60 characters |
| the name printed for a deliverable, work progress row or beneficiary; a new name in those lists | 40 characters |
| the name printed for a slum | 60 characters |
| the card's title; a section heading; the label of the locations line | 40; 50; 30 characters |
| a deliverable's unit | 100 characters |
| beneficiary cards; photos | 9 each |
| deliverables; work progress rows with three or more slums | 10; 12 |

The admin screens keep the same limits. What was saved before a limit existed still
opens, prints and is brought forward or copied; it is refused only when it is changed
to something else that is too long. Finish asks for a shorter name when a list, donor
or project name has no limit of its own and is too long for the card.

---

## 3. What is public and what is internal

The card is the only thing that leaves Shelter.

| | Where it lives | Who sees it |
|---|---|---|
| The card (PDF) | made on request, kept by the PDF service | the donor |
| Work progress rows switched off for the project | reports tables | staff only |
| Card photos | `media/sponsor_projects/<sponsor project>/<month>/` | staff, and the donor on the card |
| The editor and every address under `/reports/donor-report/` | — | signed-in staff |

Card photos are of people and homes. Their folder is **not** served by nginx
(`location /media/sponsor_project` is a prefix rule, so it covers
`sponsor_projects/` too). The editor shows them through a staff-only view, and the
PDF carries every image inside the HTML it is made from, so the PDF service never
fetches anything from the app.

A project that has never chosen shows every active row. Once it has chosen, only its
choice shows, **even when that is nothing**: switching every row off, or deleting the
chosen rows from the list, leaves the table empty. It never falls back to showing
every row, because that could put an internal row on a donor's card. A row added to
the list later stays off the card until it is switched on.

Under the development server the photo folder is refused too (`PRIVATE_MEDIA` in
`shelter/urls.py`), so a photo is never reachable by its `/media/` address anywhere.

---

## 4. Data (`reports/models.py`)

Existing tables are unchanged except for one new column each.

| Table | Holds |
|---|---|
| `Deliverable`, `WorkProgressParameter`, `BeneficiaryIndicator` | the lists everything is chosen from |
| `SponsorProjectReportDetails` | one donor project: sponsor project, period, slums. **`card_settings`** (JSON) holds what its cards show: `parameters`, `indicators`, `names`, `wording`, `layout` |
| `SponsorProjectDeliverable` | a deliverable of a project, with target and unit |
| `SponsorProjectMonthlyReportDetails` | one month: status (`draft` / `completed`), remarks. **`card_settings`** (JSON) holds the month's `layout`, `photo_order`, `photo_positions` |
| `SponsorProjectMonthlyWorkProgress` | one number per month, slum and parameter |
| `SponsorProjectMonthlyBeneficiaryValue` | one number per month and indicator |
| `SponsorProjectMonthlyDeliverableAchievement` | achieved so far, per month and deliverable |
| `SponsorProjectMonthlyPhoto` | a card photo and its caption |
| **`DonorCardEvent`** | the history: one line per change or step, never changed or deleted; also each reading of the records (`reading`) and each Seen (`seen`) |
| **`SponsorCard`** | the version of a month attached to its sponsor |
| **`MonthlyFigure`** | what the records say for one line of a month, and its check |
| `SponsorProjectMonthlyReportVersion` | a finished card: `number`, `snapshot` (everything the card showed), `note`, who, when |

`card_settings` is not shown in the admin. Everything read from it is checked again
on the way out: ids that no longer exist are ignored, and a layout is reduced to
known blocks with whole-pixel moves within ±40 and sizes within 0.70–1.30.

---

## 5. Code

| File | What it is for |
|---|---|
| `reports/services/donor_card.py` | what a card shows (`card_data`), how it is drawn (`card_html`), project settings, saving a draft, photos, layout, finishing and versions |
| `reports/services/donor_setup.py` | creating a donor project, changing its period, slums and deliverables, creating list entries and their icons, the slum search |
| `reports/services/donor_pdf.py` | sending the card to the PDF service and fetching the file |
| `reports/donor_views.py` | the pages and JSON endpoints |
| `reports/templatetags/donor_card.py` | `block_style`: a layout entry as style text, numbers formatted by the tag |
| `reports/templates/reports/donor_report/monthly_report_pdf.html` | **the card** — the only template that draws it |
| `…/partials/card_styles.html` | the card's styles, inlined into the document |
| `…/editor.html`, `partials/editor_fields.html`, `partials/work_table.html`, `partials/project_settings.html` | the editor |
| `reports/static/reports/donor_card/editor.js` | fields ↔ card, saving, photos, settings, finishing |
| `…/layout.js` | Adjust layout |
| `…/tab.js`, `slum_picker.js` | the Donor Report tab and the slum picker |
| `…/donor.css`, `editor.css` | colours as tokens, and the editor's styles |
| `…/icons/` | the deliverable and beneficiary icons the seed script attaches |
| `reports/services/donor_history.py` | writing and reading the history |
| `reports/services/sponsor_cards.py` | cards attached to sponsors, and who may see them |
| `reports/services/autofill.py`, `donor_figures.py`, `reports/jobs.py` | the numbers from the records, the data team's check, the nightly job |
| `reports/services/donor_readings.py` | each night's reading in the History, filled or read only, the blue marks, Seen, the From the records box |

### One card, drawn once

`card_data(monthly_report)` returns plain data, and `card_html(card, for_pdf)` draws
it. The editor, a finished version and the PDF all go through the same template, so
what is on screen is what is in the PDF. A version is drawn from its stored
snapshot by the same function (`version_card`), which is why an old version can
always be made again if the PDF service no longer has the file. A snapshot keeps how
it was drawn (`look`) and its page size (`page`). Versions from before December 2026
have neither and are drawn as they were sent: slums as columns, on A4.

Every value that can be typed carries `data-field` (`deliverable:<id>`,
`work:<id>`, `beneficiary:<id>`, `caption:<id>`, `remarks`) and every movable block
`data-block`. These two attributes are the whole link between the page and the card.

### Saving

`save_draft` writes whatever is valid and returns the rest as messages: whole
numbers from 0 to 999,999 and texts within their limits (the constants at the top of
`donor_card.py`, §2). The page sends the month's `updated_at` as it last saw it; if the month has been saved
since, nothing is written.

### The PDF service

The card is sent as one HTML document (`PDF_SERVICE_URL`, header `X-PDF-KEY`) under
report type `donor_report`. Report ids are `<month id>-draft` for Check PDF and
`<month id>-v<N>` for a version. The page size is in the card's own `@page` rule.

---

## 6. Addresses

All under `/reports/donor-report/`, all for signed-in staff. Filling a month — numbers,
photos, remarks, layout, finishing — needs nothing more. What decides what a donor
sees needs the rights the admin asks for:

| To | Needs |
|---|---|
| save Project settings (rows shown, names, wording, targets, period, slums, deliverables); attach a card to the sponsor | `reports.change_sponsorprojectreportdetails` |
| check numbers filled from the records | a group in `DONOR_CARD_CHECKERS` ("Data") |
| replace the donor's logo | `sponsor.change_sponsor` |
| create a donor project | `reports.add_sponsorprojectreportdetails` |
| create a deliverable, parameter or indicator; replace an icon | `reports.add_…` / `reports.change_…` of that list |

Without the right, the settings panel can be read but has no Save button.

| Address | Does |
|---|---|
| `<month>/` | the editor |
| `<month>/save/` (POST) | save the draft; answers the redrawn card |
| `<month>/photos/` (POST), `<month>/photos/<photo>/remove/` (POST) | add and remove a photo |
| `<month>/image/?path=` | one of the project's photos |
| `<month>/check-pdf/` (POST), `<month>/draft.pdf` | the draft as a PDF |
| `<month>/ready/` | what is left before the month can be finished |
| `<month>/finish/` (POST) | freeze the next version, then make its PDF |
| `<month>/history/` | the History box's lines |
| `<month>/check/` (POST) | tick a line, or take the records' numbers |
| `<month>/seen/` (POST) | the data team has seen a marked change (`{"field": box or ""}`) |
| `<month>/readings/` | the From the records box |
| `<month>/versions/<n>/attach/` (POST) | attach a version to the sponsor, or take it off |
| `project/<project>/sponsor-preview/` | what the sponsor sees, or will see |
| `<month>/versions/<n>/`, `…/pdf/`, `…/copy/` (POST) | view, download, copy into the draft |
| `project/<project>/settings/` | the settings panel; POST saves settings or uploads the donor logo |
| `projects/new/` (POST) | a new donor project |
| `masters/<kind>/` (POST), `masters/<kind>/<id>/icon/` (POST) | a new deliverable, parameter or indicator; replace an icon |
| `slums/?q=` | slum search, limited to the cities the user may see |

---

## 7. Setting up a server

1. **Apply the schema first.** `python manage.py migrate` cannot run on production
   (§8), so the change of migration `reports.0011_donor_card` is in
   `DBScripts/donor_report_card.sql`:

   ```bash
   psql -h localhost -U shelter -d <database> -f DBScripts/donor_report_card.sql
   ```

   It adds the two `card_settings` columns and the versions table, and records
   migrations `0010` and `0011` as applied. It can be run twice. Without it the
   reports admin and the editor answer 500.

   Then the same way `DBScripts/donor_card_autofill.sql`: three new tables and a
   `rule` column on the three lists. It can also be run twice, and the code already
   live keeps working after it. **Run it before deploying the code of December 2026**;
   without it the Reports page and the editor answer 500.

   Last, the same way, `DBScripts/reports_dates.sql`: the created and last updated dates
   on seven reports tables. Old rows keep empty dates.

2. Deploy the code with **no migration argument** (`bash deploy/deploy.sh`).

3. Fill the lists and their icons once:

   ```bash
   python manage.py shell < reports/donor_reports_seed_data.py
   ```

   It adds what is missing and leaves existing rows and icons alone.

4. In **Reports → Donor Report**, make the donor project, upload the donor's logo in
   Project settings, and open a month.

---

## 8. Production notes

**PostgreSQL 9.3.** Production runs PostgreSQL 9.3.24, older than Django 3.0
supports. `INSERT … ON CONFLICT` does not exist there, so nothing in this feature
uses `bulk_create(ignore_conflicts=True)`; rows that already exist are skipped
instead. `utils/db_compat.py` also stops Django's own many-to-many saves from using
it on servers older than 9.5.

**Migrations.** The production database has a migration history Django refuses to
continue from, and `reports.0009` was recorded there without ever being run. The two
columns it should have added were added by hand in November 2026. Until the history
is repaired, a schema change ships as a hand-run SQL file in `DBScripts/`; migration
files are not kept in the repository. `DBScripts/donor_card_autofill.sql` gives up after
five seconds when another session holds the users table, with nothing changed: run it
again then.

**The PDF service** must be running for Check PDF and for a version's PDF. The editor
and finishing a month do not need it.

**The nightly job's settings.** Run `seed_notification_config` once (deploy menu: "Email
address book, purposes and job definitions") so the `donor_cards` job has its name and
its email switches off. The readings and Seen lines need no SQL: they are new values of
`DonorCardEvent.kind`, which the database does not restrict.

---

## 9. What is deliberately not done

- Sponsors and sponsor projects are not created here.
- A donor has no login to this screen. They receive the PDF, and later their own
  attached cards on the sponsor page (§14).
- The card is not a free-form design: its sections are fixed, and moving means small
  offsets.
- There is no final programme report yet. The rows a project shows are stored per
  project, so a final report can use the same ones.
- A photo removed from a draft keeps its file on disk, because an earlier version
  may still show it.

---

## 10. Tests

```bash
python manage.py test reports --settings=shelter.test_settings --noinput
```

`reports/tests/test_donor_card*.py` and `test_donor_pdf.py`, with fixtures in
`reports/tests/support.py`. They cover what the card shows, that a hidden row never
reaches it, saving and its refusals, photos, layout limits, versions, project setup,
and that every address refuses visitors who are not signed-in staff.
`test_donor_card_random.py` fills cards with random and oversized values from a fixed
seed, and `test_donor_figures_recount.py` counts random records a second time with code
of its own and compares every figure.

The scripts in `reports/static/reports/donor_card/` have no automated tests in this
project.

---

## 11. Still open

- A PDF made by the real PDF service has not been compared with the screen on a
  server.
- "Reset all" in Adjust layout goes back to the project's layout, not to the
  card's designed places, when the project has a layout.
- Two people opening the same untouched month at the same instant can get an error
  page; reloading fixes it.
- The disability icon exists only as a low-quality crop; a clean file is needed
  before that indicator is shown on a card.

---

## 12. Numbers filled from the records (switched off)

`DONOR_CARD_AUTOFILL = False` in the settings. The rules below were written from the
code and have **not yet been compared with real cards**, so a server keeps them off
until somebody has done that.

Every figure is a **running total up to the end of the card's month**, counted again
from the start each time. A line of the card is filled only when its list entry has a
**rule** (admin: Deliverables, Work progress parameters, Beneficiary indicators).

| Rule | Counted |
|---|---|
| `agreements` | houses with an agreement date, not cancelled by then |
| `material` | houses given phase 1: the first of the challan's date and the tracking form's |
| `completed` | houses with a completion date |
| `building` | given phase 1, not completed by the end of the month |
| `factsheets` | houses with a family factsheet |
| `individuals`, `male`, `female`, `disabled`, `over_60`, `under_5` | from the factsheets of the completed homes |
| `activities`, `attended`, `cups` | the slum's records from the project's first month |

**Which project a house belongs to:** the sponsor project's household list; else the
donor picked in AVNI's tracking form, when the work began inside the project's period
and the donor has one project in that slum; else it is left out and the check says how
many were. Activities, attendance and cups carry no donor, so in a slum where another
donor project works at the same time a person types them.

**A typed number is never replaced.** The nightly job (`donor_cards`, after the AVNI
sync) reads every month of a project that is over: on the 1st the month that just ended
gets its numbers, and every night after that every month is read again, until the month
after the project's last month is over. Boxes nobody has typed in take the new number by
themselves. The data team ticks each line; a number that differs from the records needs
a reason. A tick comes off when the number or the records change. A finished month is
left as it was sent; those lines need a new tick before a next version.

**Filled or read only.** A month's first reading decides, once, what the job may do with
it. The month that had just ended, a month nobody had entered anything in, and a month
the job had filled before are **filled**. Any other month, an old month people typed by
hand before the numbers came from the records, is **read only**: its readings are kept
and its boxes are marked, but nothing is ever written on its card, and it gets no check
box, so finishing it works as before. A read-only or finished month also gets no new rows
when a slum or a line is added to the project later.

**What changed is marked until it is seen.** A box the records moved after the month's
first reading is outlined in blue in the editor, with what happened: "Changed from 42 to
45 on 9 Dec" for a box that followed the records, "Records now say 45 (card has 42)" for
a typed box or a read-only month, "Records now say 45; the card was finished with 42" on
a finished month. The first reading on the 1st marks nothing, and nor do records that go
back to what they said when last seen, or that come to the number a person typed. Only
boxes the editor shows are marked. The mark stays until the data team (the
`DONOR_CARD_CHECKERS` groups and superusers) presses **Seen** on the box, **Mark all seen**
at the top, or ticks the line; a later change marks it again, from the number it was
seen at. Seen covers what the page showed: a reading that came after the page was opened
stays marked. Other staff see the marks without the buttons. Seen only writes a History
line, so a finished month stays finished. The month's tile counts the marks: "Ready to check · 2 changes to
see", "Completed v1 · 2 numbers changed since".

**From the records.** Each month has a box with every reading, newest first: when, how
many numbers changed, and each one as "42 → 45" (the first reading lists every number).
A typed box shows the number on the card beside it. Readings are History lines of kind
`reading` (one per box whose number in the records is new or changed, all of one night
at the same time); Seen is a line of kind `seen`. Both can never be changed or deleted.
Readings are kept out of the History box, which would otherwise fill with them; Seen
lines are in it.

**No email.** The job sends none: not for a run, a failure or the 9 AM summary
(`donor_cards` is in `SILENT_JOB_KEYS`, which the 9 AM summary and the nightly status
email both leave out; its job definition has `include_in_digest` and `alert_on_failure`
off; and the nightly script runs it with `--no-email`). A failure shows
in the job console and in `app.log`.

**A number the records cannot give is never shown as 0.** Its box is marked in amber in
the editor with the reason, the check lists it first, the finish box counts it, and the
card shows a dash. That goes for a slum without synced records, activities in a slum
two donors share, and a slum or line added after the last nightly run. Typing a number,
0 included, answers it; emptying the box brings the dash back. A number that is only
partly known (a house with no donor, a home with no factsheet) shows as counted, with
the reason beside it. None of the marks is ever on the donor's card. Missing numbers
warn and do not stop a month from being finished.

To switch it on for a server:

```bash
python manage.py donor_card_rules          # what each line would be filled from
python manage.py donor_card_rules --set    # sets the standard ones
python manage.py donor_card_compare > compare.csv   # typed cards beside the records; writes nothing
```

Go through `compare.csv` with the data team. When the rules are agreed, set
`DONOR_CARD_AUTOFILL = True` in `local_settings.py` and restart.

---

## 13. History

Every change to a number, remark, caption, photo, layout or setting, and every step
(PDF made or downloaded, finished, finish refused, version copied, card attached,
lines checked) is one line in `DonorCardEvent`: who, when, before, after. The line is
saved with the change or not at all. Changes made in the Django admin are logged too.
Lines cannot be changed or deleted, and stay when a project or a user is deleted.

The box joins one person's changes to one number within ten minutes. Only staff see
it. It starts the day it goes live: earlier changes were never kept. Not logged:
opening a page, and changes made straight in the database.

---

## 14. Cards attached to the sponsor (hidden)

Staff attach a finished version in the Versions box, or with the switch in the finish
box. One version per month; a new version does not replace the attached one by itself.
The sponsor is stored with the card.

`SPONSOR_CARDS_VISIBLE = False` in the settings: the sponsor page says nothing about
cards, and `/sponsor/cards/` answers 404. Staff can see the page as the sponsor will.
Set it to `True` in `local_settings.py` to show each sponsor their own attached cards.

Before switching it on, check that no user in the `sponsor` group is marked as staff
(they could open every donor's cards), and that the PDF service refuses a request
without its key.
