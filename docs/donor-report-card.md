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
**Completed v2**, or **Draft · v3 in progress** — and opens the month's editor.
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
- **The numbers are totals so far.** A month nothing has been entered for starts
  from the latest earlier month that has numbers, and each field shows last month's
  value beside it.
- Up to four photos, each with a caption. They are resized on upload and can be
  dragged into order.
- The card must fit one page. If it grows too long the editor says so under the
  card, and the month cannot be finished until it fits.

### Project settings

One panel for everything that is the same in every month of a project:

- the period (it can be made longer; months already made are kept) and the slums;
- the donor's logo;
- deliverables — add one from the list, create a new one with its icon, set its
  target and unit, remove it from the project;
- **which work progress rows the donor sees**, and in what order. Rows that are
  switched off are still filled in every month under "Not on the card (internal)"
  and never reach the card;
- which beneficiary indicators show (at most four), and their order;
- the name printed for a deliverable, indicator, parameter or slum on this
  project's cards, when it should differ from the name in the list;
- the card's title, section headings and the label of the locations line;
- new work progress parameters and beneficiary indicators, and their icons.

### Adjust layout

A switch above the card. In this mode a block of the card can be dragged up to 40px
from its designed place, or nudged with the arrow keys (Shift for 5px). Logos and
icons can be resized between 70% and 130%. Holding Alt while dragging a photo
chooses which part of it shows in its frame. A layout belongs to its month; a switch
copies it to the project, and a month without a layout of its own uses the
project's.

### Finishing a month, and versions

**Check PDF** makes the real PDF of the draft and opens it. Nothing is frozen.

**Finish this month** first checks that the card is ready: the project has a sponsor
and a donor logo, every deliverable has a target and an icon, there is at least one
photo and every photo has a caption, and the card fits one page. It then freezes the
card as **version N** with its own PDF and marks the month completed.

Editing a completed month starts the next version; the finished one is not touched.
Every version stays in the **Versions** box with its date, who finished it and an
optional note, and can be downloaded, viewed, or copied back into the draft.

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
| **`SponsorProjectMonthlyReportVersion`** (new) | a finished card: `number`, `snapshot` (everything the card showed), `note`, who, when |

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

### One card, drawn once

`card_data(monthly_report)` returns plain data, and `card_html(card, for_pdf)` draws
it. The editor, a finished version and the PDF all go through the same template, so
what is on screen is what is in the PDF. A version is drawn from its stored
snapshot by the same function (`version_card`), which is why an old version can
always be made again if the PDF service no longer has the file.

Every value that can be typed carries `data-field` (`deliverable:<id>`,
`work:<id>`, `beneficiary:<id>`, `caption:<id>`, `remarks`) and every movable block
`data-block`. These two attributes are the whole link between the page and the card.

### Saving

`save_draft` writes whatever is valid and returns the rest as messages: whole
numbers from 0 to 9,999,999, captions up to 60 characters, remarks up to 1,000. The
page sends the month's `updated_at` as it last saw it; if the month has been saved
since, nothing is written.

### The PDF service

The card is sent as one HTML document (`PDF_SERVICE_URL`, header `X-PDF-KEY`) under
report type `donor_report`. Report ids are `<month id>-draft` for Check PDF and
`<month id>-v<N>` for a version. If the service does not answer when a month is
being finished, no version is created and the month stays a draft.

---

## 6. Addresses

All under `/reports/donor-report/`, all for signed-in staff. Filling a month — numbers,
photos, remarks, layout, finishing — needs nothing more. What decides what a donor
sees needs the rights the admin asks for:

| To | Needs |
|---|---|
| save Project settings (rows shown, names, wording, targets, period, slums, deliverables) | `reports.change_sponsorprojectreportdetails` |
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
| `<month>/finish/` (POST) | freeze the next version |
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
is repaired, schema changes ship as a migration file **and** a hand-run SQL file.

**The PDF service** must be running for Check PDF and Finish this month. The editor
itself does not need it.

---

## 9. What is deliberately not done

- Sponsors and sponsor projects are not created here.
- A donor has no login to this screen. They receive the PDF.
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

The scripts in `reports/static/reports/donor_card/` have no automated tests in this
project; they were checked in a browser.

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
