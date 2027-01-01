# Invoices

Internal tool at `/invoices/` (menu: Accounts → Invoices overview **New**, New invoice; the plain *Invoices overview* entry is the old screen's overview, kept as before). Accounts enter each vendor's
paper bill here. The houses, materials, quantities, rates, GST and sponsors come from AVNI and the checked
challans, so the accountant copies only what is printed on the paper: the bill number, the date and the total
(and transport or loading when the paper has them). Every rupee is worked out to the paisa and adds up; one house
is never billed twice for the same material and phase; a paid bill is locked.

Nothing here is public. Vendors, rates, bills and sponsors are staff data.

The old screen (Django admin, `mastersheet.Invoice` / `InvoiceItems`) is untouched. Its bills are copied in
(`copy_old_invoices`), and the old overview at `/mastersheet/accounts/` with its Excel download stays as an
archive until it is switched off.

## Who can do what

| Who | Can |
|---|---|
| Group **Account** (their cities, through the city groups) | Overview, all bills, new bills, mark paid, cancel an unpaid bill, change requests, priority checks, **check a challan directly**, rate cards and kits |
| Group **Data** (their cities) | Answer change requests (corrected in AVNI / reject / note) from Data verification → Tasks → From Accounts; every verification check as before, including all agreements |
| Superuser | All of the above; take a bill out of paid; cancel a paid bill; AVNI name mappings; city stage and challan-from date (Admin → Invoices) |

## The screens

| Screen | Address | What it is for |
|---|---|---|
| Overview | `/invoices/` | Tiles (billed this month, ready to bill, waiting on checks, *Completed, material not given*), *For you today*, billed for 6 months, billed by vendor and by sponsor for the financial year, and every Excel download (plus the old overview). City and month pickers. |
| New invoice (vendor desk) | `/invoices/new/` | "Which vendor's bill is on your desk?": cities on the left, the chosen city's vendor cards on the right: *Ready to bill*, *Waiting for checks* or *Nothing to bill*, with houses ready, challans ready and waiting, the expected amount and the last bill date. |
| The bill (worksheet) | `/invoices/new/<vendor>/`, `/invoices/<id>/` | One vendor's bill laid out like the paper. See below. |
| All bills | `/invoices/bills/` | Every bill of the city, the latest added on top, with filters (status, *From*: this page / trial / old screen, vendor, month) and a search over bill number, vendor, slum, challan number and house number. The last filters come back on the next visit; *Clear filters* drops them. The search box at the top of every Invoices page searches here. |
| Houses to bill | `/invoices/to-bill/` | Every challan with houses not billed yet, by vendor, with what it waits for and how long. |
| Completed, material not given | `/invoices/completed-not-given/` | The houses behind the overview's fourth tile; see *Completed without some material* below. |
| Requests | `/invoices/requests/` | Accounts' change requests: open ones (Withdraw), answered ones (Accept AVNI as it is after a rejection). |
| Vendors and rates | `/invoices/vendors/`, `/invoices/materials/`, `/invoices/rates/`, `/invoices/kits/` | Vendors (on or off, details, AVNI names), materials, vendor rates and kits; see *Vendors and rates* below. |
| Downloads | `/invoices/downloads/` | Excel files, by financial year (see Downloads). |

### Entering a bill

1. **New invoice → pick the city on the left → the vendor's card → Enter this vendor's bill.** The bill page
   has the bill on the left (Bill details, Items, *Ready to enter?* with its ticks and notes, Totals) and the vendor's challans in a
   narrower column on the right (On this bill, Ready to add, Check before adding).
2. A new bill starts empty. The vendor's checked challans are listed under *Ready to add*: click **Add** on each one
   written on this bill (**Remove** takes one off). Challans that are not ready are under *Check before adding*, one
   row each under *Cannot be added yet* (the section is red): one line per reason with who acts (Check now, or ask the data team; the data
   team corrects AVNI; add the kit or the rates), and *All reasons* for the full list. After **Ask data team** the row
   says "Asked the data team on <day>: waiting for them" until they check, also after a reload.
   The three sections (On this bill, Ready to add, Check before adding) open and close by their header; their
   challans sit under a guide line. Under the items, *Ready to enter?* lists the ticks still missing ("When every
   line has a tick, click Enter the bill"); the notes below it are headed *Fix these first* (they stop the bill),
   *Needs a reason* or *For your information* (the bill can still be entered).
   **Items** has one row per material with its totals for the bill (houses, quantity, rate, GST, amount), all closed
   at first. Click a material (or its arrow) to see one row per challan under it, with the houses by case, the
   quantity, rate, GST and amount of that challan. The material row is the total of its challan rows ("Total of 3 challans",
   "= 8 + 2 + 4" under the quantity); the challan rows are its parts and are not added again. **Edit quantities**
   opens every kit item for typing and says that quantities from AVNI cannot be changed here: they are corrected in
   AVNI and come with the sync. The typed total from the vendor's bill goes in **Vendor bill total** under *Totals*.
   While a city is on trial, the bill's label says "trial" (New bill, trial); there is no trial banner.
3. Type the **bill number**, check the **date** (it starts at today; type the paper's date as DD-MM-YYYY),
   type **transport / loading** if the vendor's bill has them and the **Vendor bill total**.
4. **Enter the bill** (Ctrl+S). A draft is saved by itself 5 seconds after the last change.

What fills itself in, and cannot be changed on the bill:

| Value | Comes from |
|---|---|
| Houses | the challan (material given on or after the city's challan-from date, 1 Dec 2026); before that day, the toilet data ("Material given before challans were compulsory") |
| Vendor | AVNI: the tracking form's "Phase N vendors", or the old Daily Reporting "Vendor name for <city> for <material>", through the AVNI vendor names mapping |
| Materials | the vendor's rate card for the phase |
| Quantity per house | the AVNI count, or the kit of the house's type (A–D) for items AVNI does not count |
| Rate, GST % | the vendor's rate card on the bill date; the vendor's GST setting (GST added on top as CGST + SGST, or no GST added) |
| Sponsor | AVNI "Select Sponsor Details" through the sponsor mapping, and the sponsor's project covering the slum (a choice when it has several) |

Material shifted to another house is billed to the house that got it; extra material is billed on its own challan (see
*Shifted and extra material* below). A house already on another bill for the
same material and phase is left out (the database refuses it too).

**A value is wrong?** Click the house (for example `415 (230)`) and send a change request: what is wrong, the right
value, a note. The data team corrects AVNI or says why it is right. The bill can still be entered, but not marked
paid while a request is open. A corrected request closes by itself after the next sync when AVNI shows the asked
value; a rejected one is either accepted on the Requests page or the bill is cancelled.

**A challan says "No monitoring visit"?** A challan can be verified before its houses are monitored, but it cannot be
added to a bill until every house on it has a monitoring visit for the challan's phase (A31). The card names the
houses and offers **Ask data team**: the data team sees "Monitoring visit needed for Phase 1 of house 416" under
Tasks → From Accounts and links the visit or accepts the house without one on its household page. The request closes
by itself once a visit covers the phase (checked whenever the From Accounts list or the morning email is made), and
the challan moves to *Ready to add*. A visit that was sent back reads "its Phase 1 visit was sent back".

Only houses this bill takes are held: a house already on another bill, or left out of every item, does not hold the
rest of its challan. A phase given before the city's verification start day is not held (verification asks no visit
for it). On a bill entered before a visit went missing (a visit sent back later), A31 is only a remark, so the bill
can still be changed. **Check now** verifies the challan; it goes on the bill only if nothing else, such as a
monitoring visit, still holds it, otherwise the page says what still holds it. Check now is offered only to the
Account group, and not to someone who already checked the same challan at the data team's level.

**A challan is waiting for checks?** Its row says why. **Check now** opens the challan: the photos on the left
(the first one large; click each other one to see it large), the houses written on the challan on the right; tick
what the system found as seen, then Verify. A challan verified there is ticked on the bill at once. This passes the challan and the houses on it at every level in
one decision, recorded as *Verified directly by Accounts*. Agreements stay with the data team, but an agreement
not verified yet does not stop a house from being billed: the challan is what the vendor is paid for, and the bill
shows a remark naming the agreement still to check. A cancelled agreement still stops the house. **Ask data team**
puts the papers at the top of the data team's list instead.

**The vendor bill total differs from the system total by more than ₹1?** A reason is needed; the hints under the remarks suggest the
likely cause (one house's share, another GST slab, transport not typed). Up to ₹1 is round-off.

After **Enter the bill** a popup says the bill is entered and offers **Go to New invoice** (the city's vendor cards, to pick the next bill) or **Stay on this bill**.

Marking bills paid is set aside for now: there is no Mark paid button, no paid or unpaid tile, column, filter or
download. The old screen's Paid box had been ticked for 2 of 271 bills in the last year. A bill already paid (copied
from the old screen) still opens locked. Cancelling needs a reason; the houses of a cancelled bill can be billed again. A draft nobody touched for 7 days is thrown away by the
morning job so its houses are free again.

### Checks

Each save re-reads AVNI and verification. *Stops* = cannot be entered; *needs a reason* = a one-line reason is
kept; *holds paid* = can be entered, not paid; *remark* = shown only.

| Code | Kind | Check |
|---|---|---|
| A1 | remark (house left out) | Already on another bill for this material and phase |
| A2 | stops | Material given on or after the challan-from date with no challan |
| A3, A4 | stops | Challan / house on the challan not verified |
| A5 | stops / remark | Agreement cancelled (stops; what was brought is still billed to a house written off in AVNI, to a house whose material left the slum, and as extra to a house whose shifted material went on); agreement not verified yet (remark only, the house is billed) |
| A6 | stops | Toilet data does not mark the phase as given, or dates more than 2 days apart |
| A7, A8 | remark (house left out) | Material shifted away (in the ready list the challan waits when it still names only the giving house); house not in the synced copy, voided or of another slum |
| A9 | stops | Toilet-data line for material given on or after the challan-from date |
| A10, A11 | remark (house left out) | AVNI does not name this vendor; AVNI name not mapped |
| A12 | stops | No rate card for a material |
| A13 | holds paid | Change requests open on the bill |
| A14 | stops | No quantity: no kit row for a kit item, or no AVNI count where the count is compulsory (Phase 1 bricks, cement and sand of a Type A–D house) |
| A16, A17 | stops | GST on a no-GST vendor; quantity or rate zero or below (a zero or blank AVNI count is only a stop where the count is compulsory) |
| A18 | stops | No total on the bill |
| A19 | needs a reason | Total on the bill differs from the system's total by more than ₹1 |
| A20 | stops | Same vendor and bill number already entered |
| A21 | stops / needs a reason | Date in the future / before a challan date |
| A28 | stops | One bill is for one sponsor: houses of several AVNI sponsors on one bill |
| A29 | stops | A challan with houses of several sponsors, while the city keeps one sponsor per challan |
| A32 | stops | A Type A–D house has no count (or 0) in AVNI for bricks, cement or sand (Phase 1): the data team fills it |
| A33 | stops (ready list) | No house of the challan has a count of any of this vendor's items: nothing to bill until the data team checks AVNI |
| A31 | stops | A house on the challan has no monitoring visit (nor an accepted exception) for the challan's phase: the challan waits under *Check before adding* with **Ask data team** |
| A30 | remark (house left out of one item) | An AVNI-counted item the house did not get: its count is blank or 0 on a tracking form of kit type Other, or any item outside bricks, cement and sand, or any later-phase item |
| A34 | remark | Completed houses of the bill's slums that never got the material the bill is for: "Completed, Phase 3 (door) not given: houses 86 (already on bill SK/12), 298. No Phase 3 (door) to bill for them." An item is named only when the bill has a line for it. Never stops a bill |
| A35 | stops | Shifted or extra material the system cannot place by itself. The remark names the action that clears it: see *What A35 asks for* below |
| A37 | question | A house whose material went outside its slum and a house of another slum look like one delivery (see *Outside the slum* below). That house is not on the bill until somebody answers; the rest of the bill can be entered. A bill already entered that would lose the house cannot be saved before the answer |
| A36 | remark | AVNI took a house off a challan of this saved bill: the text names the houses that went and came. The bill changes only when it is saved |
| A22 | stops | No sponsor picked in AVNI for a house: its challan waits until the data team picks it in the tracking form |
| A23, A24 | remark | No project of the sponsor covers the slum (or pick one); AVNI sponsor differs from the allocation |
| A25 | stops, emails the developer | A money rule broken (a bug) |

### Money

All amounts are exact decimals, rounded half up only at two points per line: `taxable = qty × rate` and
`CGST = SGST = taxable × GST% / 200`. Line total = taxable + CGST + SGST. System total = Σ lines + transport +
loading; round-off = total on the paper − system total. Each house's share of a line is split by quantity to the
paisa (largest remainder, ties in house order); transport, loading and round-off are split equally over the
bill's houses. House costs therefore always add up to the bill.

## Cities

The first time, Invoices opens on Pune (or the user's first city when Pune is not theirs). After that it opens on the
last city chosen, even after signing out, until another is picked. Houses to bill and the vendor list on New invoice have
a search box that keeps what was typed for the next visit. Challans, item lines and Houses to bill show the house
numbers, not only how many. A bill page says *New bill* until it is first saved, and *Bill SK/412, entered* (with a
link back to All bills) once it exists.

Every city choice in Invoices lists only the user's cities where the sanitation programme runs: a city with AVNI
Daily Reporting or tracking forms, or toilet construction data (worked out again every 10 minutes).

## Downloads

The files are on the Overview and on the Downloads tab. All counted bills are **entered or paid**; drafts, trial and cancelled bills are never counted.

| File | Holds |
|---|---|
| Purchase register with GST | *Lines*: date, bill no., vendor, GSTIN, slum, material, phase, challan, qty, rate, taxable, GST %, CGST, SGST, line total. *Bills*: taxable, CGST, SGST, GST, transport, loading, round-off, total on the bill, status, GSTIN, reason for a difference. |
| Cost per house and sponsor | Each house's share, its part of transport and round-off, cost, sponsor and project. Old bills whose house numbers could not be read are one row "(not split to houses)". |
| Houses given, not billed | Every house of every challan still to bill, with why it waits (as of today). |
| Reasons and changes (audit) | Every change to every bill with who and when (India time), the reasons typed, the change requests. |
| Completed, material not given | Slum, house, completed on, not given, bill no., comment. From 1 April of the last financial year unless a year is chosen; from the list's own page it holds exactly what the page shows. |

Pick a financial year above the files for an earlier year; the default is this financial year so far.

## Emails

| Email | When | To |
|---|---|---|
| Data verification daily list gets a section **From Accounts** (open change requests, new ones, papers Accounts asked to check first) | Mon–Fri 9 AM, inside `verification_daily` | the Data-level responsible people of the city |
| **Bills waiting for checks** (purpose `invoices_weekly_data`): per city the challans, houses on challans and agreements still to check that hold bills, open and answered requests, priority checks, material given with no challan; Excel of every pending paper | Mondays 9 AM, job `invoices_weekly` | data@ (CC dhana, developer) |
| **Answers from the data team** (purpose `invoices_accounts_daily`): requests answered since the last email | Mon–Fri 9 AM, job `invoices_daily`, only when something was answered | the Accounts people added as To in Admin → Email purposes |

Every job takes `--params '{"test_to": "address"}'` to send to one address only.

## Bills copied from the old screen

Opening a bill copied from the old screen shows it read only: the totals, every item grouped by slum and phase with its
challan, quantity, rate, GST and amount, the houses of each item with their quantity, share and sponsor project, the
old screen's own total when it differs, a link to it in the old screen, and the history. It cannot be saved, cancelled or
changed here while the old screen is open for its city (change it there; the copy brings the change the next
morning).

## Bill entry switch

**Admin → Invoices → Bill entry switch** (superuser) says which screen bills are entered in, for every city. A city
can be set differently in **Admin → Invoices → City settings → stage** (blank = same as the switch). Every change is
logged (Admin → Invoices → City setting changes). The line at the top of every invoices page says the city's mode.

| Mode | Old admin screen | New invoices page | Copy of old bills |
|---|---|---|---|
| New page off | the real one | opens, but saving a bill is refused | — |
| **Old only, new page on trial** (until the switch row is saved, this is the mode) | the real one | bills are saved as **Trial**: they count nowhere and hold no houses | every morning (job `invoices_copy`) |
| Both live | real | real | every morning; a bill entered in both is skipped |
| New only | **read-only** for that city: old bills open for look-up; adding, changing and deleting are refused, and its vendors are left out of *Add invoice* | the only one | off |

- A trial bill is not held by bills copied from the old screen: while a city is on trial, its December challans stay
  billable on the new page even when the old screen already has the bill, so the team can enter the same bill in both
  and compare. Such houses carry the remark *Also on an old-screen bill* (A27) with the old bill's number. Bills entered
  for real on the new page still hold their houses, and a trial bill that repeats an old-screen bill cannot be made
  real (its houses would be left out).
- A bill is trial or real **when it is first saved**; moving the switch later never changes a saved bill.
- **Make this a real bill** (on a trial bill, once its city is Both live or New only) runs every check of a real bill
  again. It is refused when the same vendor and bill number is already entered for real (for example typed in the
  old screen and copied), or when a house was billed meanwhile; then cancel or delete the trial bill.
- **Delete trial bill** (bill page) or **Delete all N trial bills** (All bills → Status Trial, superusers) removes
  trial bills with their lines and history. One line per bill stays in Admin → Invoices → Deleted trial bills. Change
  requests asked from it stay with the data team.

The mastersheet reads invoice numbers and amounts from the old tables until the environment variable
`INVOICES_READ_NEW=1` is set on the server (after the first full copy). Then it reads entered and paid bills from
the new tables (`invoices/billed.py`); the old overview keeps reading the old tables.

## Vendors, materials and kits

Tabs **Vendors** and **Materials and kits** (Accounts users for their cities; superusers for all). Every change is kept
in `SetupChange`.

**Vendors** lists the city's vendors (GST number, GST setting, number of rates, AVNI names, last bill, on or off) with a
search and **+ Add vendor**. AVNI vendor names not matched to any vendor sit behind one line at the bottom. Clicking a
vendor opens everything about it, in tabs:

| Tab | What it does |
|---|---|
| Rates | One row per material: rate, GST, since when, and the change from the rate before (▲ up, ▼ down, highlighted at 10 % or more). Every material has its own start day. **Not locked** rates are used on bills at once and can be corrected with **Edit** (rate, GST %, start day, older days too) or removed. **Lock as Version N** closes the whole card under one number; a locked rate stays as it is, and the next changes make Version N+1. The versions are listed on top, each with its full card, who locked it and when. **Change rate** adds a new rate from a day (with a later rate already there, the message says until which day it counts), **History** shows every rate of the material with *Use again*, **Stop** starts today or later. To correct a locked rate, use **Change rate** with the same start day: the newer one counts. Bills already saved keep their amounts. **Download Excel** / **Upload Excel** for many materials at once (columns Material, Phase, Unit for a new material, Rate before GST or Price with GST, GST %, From; every row is shown before saving, a file with any problem saves nothing; only `.xlsx`, at most 500 rows). **+ Add a material** for one. *Coming later* and *Stopped* below. A new vendor opens here with a popup offering the Excel. |
| Details | Name, GST number, GST setting, phone, email, **on/off** (a switched-off vendor gets no new bills and shows as *Switched off* on New invoice; its bills stay). *No GST added* is refused while current rates carry GST |
| AVNI names | The names AVNI uses for this vendor; match one AVNI uses in the city, or take one off. A supplier who works in several cities is a vendor in each city, with its own rates there; match the same AVNI name once in each city |
| Bills | The vendor's latest 100 bills |
| History | Every change made to the vendor, its names and its rates |

**Materials and kits** lists every material (phase, unit, order on the bill, where its quantity comes from, the vendors
with a rate) with a search, tick boxes and **Switch on** / **Switch off** for the ticked ones, **+ Add a material**, and
**Kits per city** (quantity per house of the items AVNI does not count, per city, case and phase). Materials are
shared by every city: switching, editing and AVNI count questions are for an administrator, or an Accounts user not
limited to some cities. The phase of a material with rates, kits or bills stays; a bill already saved keeps a material
switched off later.

Material names are the name only. The old screen's names carried the phase and the Case 1 figure (Bricks-230 Phase-1,
Cement-4 Bags Phase-1); the deploy step **invoices-tidy-names** (`seed_invoices --tidy-names`) drops both, keeping sizes
(White Cement (1 kg), Pan (16"X20")). Materials copied from the old screen later get the tidy name at once. When two
materials end up with one name in a phase, the one in use keeps it and a switched-off one becomes "Name (old)". The old
screen keeps its own names, and a rate Excel that still has an old name finds the material. Each rename is in the
material's History.

**Cases.** AVNI's "Type of material support provided" (Type A–D) is the case of the house: Case 1 (Type A, 3 walls and
1 door wall), Case 2 (Type B, 2 walls and 1 door wall), Case 3 (Type C, 1 wall and 1 door wall), Case 4 (Type D, door
wall only). On a bill, each Phase 1 item lists its houses by case (Case 1: 415 · Case 2: 849), and a house's tooltip
names its case. Kits are entered per case.

The deploy step **invoices-materials-in-use** (`seed_invoices --materials-in-use`) switches on the materials of the old
screen's bills of the last 12 months, after the copy brought them in switched off.

The **Overview** has every Excel download, with a choice of financial year.

### How a bill picks its items

1. AVNI's tracking form names vendors per phase (*Phase 1 vendors*: bricks, sand, cement; *Phase 2 vendors*: pan,
   pipes, tiles and other hardware; *Phase 3 vendors*: the door). The old Daily Reporting form names a vendor per
   material word, read as its phase.
2. A challan carries one phase. For that challan, a vendor's bill takes the houses where AVNI names this vendor for
   that phase.
3. The items are the materials **of that phase** that the vendor has a rate for on the bill date. A challan whose vendor has no
   rate yet for that phase is listed under *Check before adding* as "Needs rates for Phase N", with **Add rates**; the
   vendor's card on New invoice says "N challans need rates".
4. Each house's quantity is the AVNI count when the material has an AVNI count question, else the city's kit for the
   house's type (A–D) and phase. No count and no kit stops the bill (A14): the challan waits under *Check before
   adding* ("Needs a quantity"), and on the bill the line says **No quantity** for those houses with what to do,
   never 0.

Which AVNI count question fills which material ("Number of bricks given" → Bricks) is linked by the system
itself: every morning (step `link_counts` of the job `invoices_copy`), and whenever a material is added or switched on,
every count question not linked yet is matched by name (the same rules as the setup workbook; among several matches the
one with vendor rates, then the most billed lately). A link made by hand on Materials is kept. A material can take its
quantity from several questions (tick each one on its edit form); a question already used by another material is
refused until it is unticked there. The deploy step
**invoices-avni-counts** does the same at once.

### A house that did not get an item

Every AVNI-counted item (bricks, cement, sand, plaster, sanala, tiles) is read per house from the tracking form.
What a blank or 0 count means depends on the kit type the form records:

| Tracking form says | A blank or 0 count of bricks, cement or sand (Phase 1) | Any other counted item, or any Phase 2/3 item |
|---|---|---|
| Type A–D (Case 1–4) | **A mistake in AVNI: stops** (A32): a Type A–D house is always given bricks, cement and sand. Sand is met by any of its counts (river, sand bags, crush or fine). | The house is left out of that item |
| Other (counts typed by hand) | The house is left out of that item | The house is left out of that item |
| No tracking form (old Daily Reporting), or no kit answer | Stops, as before | Stops, as before |

A house left out of an item is billed its other items. The challan shows **Not given, left out of Bricks: house 417
(Other: counts typed by hand)** in amber on its card (Ready to add, On this bill), and the bill carries remark A30. A
negative count always stops (A17), also when another question of the same material has a count. A house with two
counts of one material (river sand and sand bags) bills their sum. A house that got the other kind of an item (crush
sand instead of river sand) is left out of the kind it did not get without a note. When no house of a challan got
any of the vendor's counted items, the challan waits with A33 instead of disappearing. On the bill, houses of kit
type Other are listed under "Other" beside Case 1–4. Kit items (pan, trap and the like) are not read from AVNI: type 0
with a reason under *Edit quantities* to leave a house out.

### Completed without some material

A toilet can be completed although a door, bricks or another material was never given. One rule
(`mastersheet/sheet/not_given.py`) finds these houses for the overview's tile and list, the note A34 on a bill, and
the new mastersheet (check *Completed, material not given* and column *Not given*):

- The house has a completion date. Cancelled and written-off (status 7) houses are left out.
- **Whole phase** (Phase 1, Phase 2, Phase 3 (door)): no date for it on the toilet data nor on the newest toilet form
  that holds dates, and no challan of the Material Delivery Register lists the house for it. When Phase 1 and the door
  have the same date everything came at once, so Phase 2 is not named. A phase shifted to another house is left out; one received by shifting has
  its date, so it counts as given.
- **Single item** (bricks, cement, any kind of sand, pan, tiles): only for houses saved from the Tracking form, from the
  items ticked on the newest visit. An item that came as extra material counts as given. A phase with nothing ticked says nothing about its items.
- The septic tank is never named.

The tile and the list show houses completed since 1 April of the last financial year; *All years* and single years are in
the list's filter, with phase, with or without a bill, and house number (whole numbers: 42 does not find 142). *Bill for
it* names only entered and paid bills for what was not given (not the placeholders "No Vendor" and "No bill"): a bill for cement is not a bill for the missing bricks. The
filters stay in the address and in the Excel link. The note A34 covers the same two years; an item missing on a house of
the bill's own challan is not repeated there (A30 and A32 say it).

### Shifted and extra material

Each vendor is paid for what that vendor brought. House 161 got the 130 bricks of house 43 by shifting and 40 more later:
the vendor of the 130 is billed 130 on the original challan, the vendor of the 40 is billed 40 on the extra challan. One
vendor of both can have both challans on one bill, as two lines. Nobody is billed 170.

- **Extra challan**: extra deliveries are in the tracking form of the house that received them. A challan of that house and phase is taken as
  the extra one when its date is the extra delivery's date (first the exact day, then up to 2 days apart) and the vendor
  is one named for it. Its houses show **extra** beside the count, and the bill keeps the row as "Extra material of 09-Dec-2026".
- **Shifted**: a phase counts as shifted when the house's Tracking entry says so ("Phase 1 material shifted to", or "Outside
  the Slum") or its toilet row does (old form), unless it was given after "Date material shifted": that is new material of
  the house's own. The mastersheet, data verification and bills all ask `mastersheet.extra_material.shifted_away`.
  When the giving house was already billed for the delivery, the receiving house is left out (A1), whichever
  house the challan names now. When a shift is undone, the first house is billable again only if nobody was billed.
- **Several giving houses**: each one's own count goes to its own vendor, read from the giving house's own entry, on the
  challan of its own day. Two vendors give two rows for the receiving house; the bill keeps such a row as "Material shifted
  from house 44". The counts must add up to the receiving house's own (not asked when one vendor brought everything and nobody
  was billed: then its own count is billed as before).
- **Outside the slum**: the material is billed at the house it was brought to, with a remark not to bill it in the other slum.
  The house that got it can have an entry and a challan of its own in the other slum. The same challan number proves nothing: one
  paper challan often serves several slums. So only a look-alike pair is asked about: the giving house, and a house of another slum
  of the city whose challan has the same number, phase and vendor and a day at most 2 days apart, with the same counts of
  this vendor's items. Every other house of both challans is billed as always. The bill asks (A37) and accounts picks:
  **The same material** (billed once, at the house billed first; the other is left out with A1, which says where it was answered)
  or **Two deliveries** (both billed). The answer is kept in the bill's reasons (`Invoice.reasons`, so in its history and in the
  *Reasons and changes* download) and counts for this vendor's other bills until that bill is cancelled; it is changed on the
  bill that has it. An answer is kept only with a saved bill: when the other house is billed already and nothing else is on this
  bill, *The same material* is answered on that first bill (open it, answer, save). A challan number without a digit above zero
  is not compared, nor are slums of two cities.
- **A second agreement in the same house** (written off, then agreed again): each agreement's material is billed once, with the
  vendor and counts of its own Tracking entry. A challan belongs to the agreement whose entry has that delivery day, else to the
  one that ran on the challan's day. The bill keeps later ones as "Agreement of 10-Dec-2026". An earlier agreement that was only
  cancelled, not written off, still stops (A5). A house whose material left the slum and that has a second Tracking entry is read the same way.
  The first agreement can also be in Daily Reporting, when it is cancelled there or the house's old toilet row is written off,
  and the agreement and deliveries in Tracking are all later than its own. A house whose one agreement was copied from
  Daily Reporting to Tracking stays one house. A new agreement always goes in the Tracking form: entered in Daily Reporting,
  A5 stops the challans and says so.
- **An old form's "shifted to" on the toilet row** no longer hides newer material: answer No to "Is the material is shifted ?" in the
  Tracking entry and the house is billed. Until then its challan waits with A7 and says this.
- **Two extra deliveries on one day** are two payments. When one vendor brought both, every delivery of that day (also
  another vendor's) needs its own challan of that day; with fewer or more challans than deliveries the challan waits (A35).
- **Extra items without a count** (pan, hardware): type the quantity; the kit is not assumed.
- **A person decides** (A35, the challan waits): see below.
- **Written-off houses** (status 7) are billed for the material they got, without a monitoring visit (no A31); a cancelled agreement still stops.

**What A35 asks for**

| The remark says | What clears it |
|---|---|
| The challan fits several deliveries | Correct the challan or delivery dates in AVNI |
| An extra delivery names several vendors | Enter one delivery for each vendor in AVNI |
| The giving houses' counts do not add up | Correct the wrong count in AVNI |
| A giving house's entry does not say it gave | Enter it in AVNI |
| A bill has another vendor's part, or a changed count | Save that bill again, or cancel it |
| A bill has an extra delivery AVNI no longer shows | The same one: save that bill again with this challan. Both came: enter the old one in AVNI again. It never came: cancel that bill |
| A bill has the same material for a house this challan named before, which has none in AVNI now | Cancel that bill or save it again; or enter that house's own material in AVNI |
| A bill has what two houses have together, and this challan named the billed house before | Save that bill again with its challans as they are now, or cancel it; or correct the count in AVNI |
| It cannot be told which agreement a challan is for | Enter the date of agreement in each Tracking entry of the house |
| A house got material twice and a bill of it names no challan | Cancel that bill and enter it again with its challan |
| The first material left the slum and the same entry now has newer material | Put the first delivery back in that entry; enter the new one in a new Tracking entry |
| The giving house is billed for what it gave away and has new material | Save the first bill again with the challan that now names the receiving house; the new material is then billable |
| The giving house was billed for another date | Correct the date; or have both challans in the register |

A paid bill must be taken out of paid by an administrator first; a bill copied from the old screen is changed there. The remark says so.

**Save that bill again**: open the bill. When AVNI took a house off one of its challans, the bill shows the houses as they are now
and says which house went and which came (A36). Look at the total, then *Save changes*. Nothing changes until it is saved, and a
bill is never saved with changed houses the page has not shown. A trial bill is not made real until it was saved again.

A house without a shift, extra material, a write-off or a second agreement is billed exactly as before these rules:
`invoices/tests/test_ordinary_houses.py` compares random ordinary slums with the old rule (`ORDINARY_STORIES=0-200` for more;
`ORDINARY_OUT=file` writes the results, to compare with the same test in a copy of older code).

Five limits. A challan does not name its vendor: when one vendor brought two deliveries on a day another vendor delivered too,
the second one can be offered under the other vendor's challan number (the money is right, the number may not be). And an
extra delivery that is taken out of AVNI before anybody billed it leaves no trace on a bill, so nothing asks about it.
And a bill copied from the old screen does not say whose material it was: when it has what two giving houses gave together and
one of the two shifts is taken back, the giving house is held only after the nightly verification check has seen that its challan
no longer names the receiving house. Billed before that night, it would be paid twice.
A house that was billed, written off and then agreed again needs its first agreement in AVNI (Tracking or Daily Reporting):
without that entry the new material is not on the ready list and a bill for it says "already billed". Enter the first agreement.
And the answer "The same material" (A37) no longer counts when the number or the phase of one of the two challans is corrected
afterwards: then they are two deliveries.

The code is `extra.py` (which delivery a challan is for), `periods.py` (second agreements), `elsewhere.py` (other slums) and
`holding.py` (what other bills already hold, and the parts of several giving houses). `invoices/tests/test_money_stories.py` plays random stories against a model of the truth; run more
of them with `MONEY_STORIES=0-600`.

### One sponsor per bill

A bill holds the houses of one sponsor (the AVNI *Select Sponsor Details* answer). The first challan added sets it:
the bill's header shows **Sponsor: <name>**, *Ready to add* lists only that sponsor's challans, and challans of other
sponsors move to the closed section **Other sponsors, not for this bill**. Removing every challan opens them all again.
A house with no sponsor in AVNI stops its challan (A22).

Admin → Invoices → City settings → **A challan holds houses of one sponsor only** (off by default):

- **On**: a challan is billed whole. A challan whose houses have several sponsors waits (A29) until the data team
  corrects AVNI.
- **Off**: a challan with several sponsors is offered once per sponsor ("House 416 (only this sponsor's)"), and only
  the bill's sponsor's houses can be added from it. A saved bill keeps the houses it took. The challan's other
  sponsors' houses stay ready for another bill (enter BAML's houses on one bill and HDFC's on the next); a house
  already on a bill is never offered again.

The server checks the same (A28), so a bill with two sponsors cannot be entered. In the data of December 2026 every
challan's houses had one sponsor (BAML, or none yet); the old screen kept one sponsor project per bill.

### Changing a kit quantity on a bill

When a house got more or less than its kit (the vendor's bill says 3 pipes, the kit says 2), **Edit quantities** at
the top of the Items card turns the items into one grid: a row per house (grouped by challan), a column per kit item,
the kit figure in grey under each box and a Total row. Type what the house got (Enter moves to the next box); 0 leaves
the house out of that item on this bill. A changed box turns blue, and the bill's totals follow as you type. AVNI items
are not in the grid; the note above it says they are corrected in AVNI. **Cancel** drops the changes; **Save changes**
first asks why: a reason from the list
(Admin → Invoices → Quantity reasons; seeded by the deploy step **invoices-quantity-reasons**) or Other with the
reason typed.

- Only kit items change this way. A quantity AVNI counts (bricks, cement bags, sand, pre-mix plaster, sanala, tile
  boxes) is corrected in AVNI by the data team through *Request a change*; asking that for a kit item points here.
- No approval: the bill shows the house as `415 (3*)`, the remark *Quantity changed on this bill* (A26) names the kit
  value, the new one and the reason, and the history keeps it.
- The change belongs to this bill only; the kit stays as it is. A paid bill keeps its quantities; making a trial bill
  real keeps them.
- Downloads: *Cost per house* has Qty from (AVNI count, Kit, Typed on the bill), Kit qty and the reason; *Audit* has a
  sheet *Quantities changed*.

So a hardware vendor named only in *Phase 2 vendors* is billed only phase 2 materials it has rates for, and a bulk
vendor named in *Phase 1 vendors* only phase 1 ones. When two vendors of the same phase have a rate for the same
material, the first bill takes it and the second is told the house is already billed (A1): give each material's
rate only to the vendor who supplies it, or stop it for the other.

## Setting up (first deploy)

1. Deploy menu, apps to migrate: **invoices**, **verification**, **navigation**.
2. Deploy menu, seeds in this order: **notification-config**, **menu-seed**, **invoices-quantity-reasons**,
   **invoices-vendors** (every city's vendors from the old screen, with the AVNI vendor names that match exactly),
   **invoices-copy** (the old screen's bills). The new page then starts on trial: the old screen stays the real one
   and the morning job copies its new bills every day.
3. Deploy menu: **invoices-materials-in-use** (switches on the materials bought in the last 12 months). On Vendors:
   switch vendors on or off, match the AVNI names left, upload each vendor's rates in Excel. On Materials and kits:
   switch on or add any other material, add the kits per city. **invoices-city-kits** adds Navi Mumbai's Phase 2 and
   door kits (from 1 Dec 2026, every case) and matches AVNI's "New Alfa traders" to New Alfa there, and starts the
   rates of Navkar, New Alfa and M S Buildpro that were typed with a late December day on 1 Oct 2026 (Accounts corrects
   the day with **Edit**); what is already there or corrected is kept. Without a kit, a vendor of items AVNI does not count never shows as ready.
4. Put the Accounts users in the city groups and in the Accounts level group of Data verification (Admin →
   Verification → Levels) so *Check now* works for them; add their address as To on `invoices_accounts_daily`.
5. `deploy/MORNING_DIGEST.sh` runs `invoices_copy`, `invoices_daily` and on Mondays `invoices_weekly`;
   `deploy/AVNI_DAILY_SYNC.sh` runs `close_change_requests` after the nightly sync.
6. Move a city to Both live when its trial bills match the old screen, then New only. Set `INVOICES_READ_NEW=1` when
   the first city goes Both live, so the mastersheet reads bills entered on the new page.

To check the vendors in a workbook first instead: **invoices-seed-proposal** writes `/tmp/invoices-seed-proposal.xlsx`,
loaded with `seed_invoices --load <file> --user <name> --vendors-only --apply`; **invoices-copy-dry-run** shows the copy
without writing.

## Where the code is

`invoices/`: `money.py` (arithmetic), `models.py`, `sources.py` (AVNI copy reads), `compose.py` (what a vendor
can bill), `extra.py`, `holding.py`, `periods.py`, `elsewhere.py` (shifted and extra material, second agreements), `checks.py` (A1–A37), `bills.py` (the only writer of bills), `requests.py`, `rates.py`, `copying.py`,
`seeding.py`, `setup.py` (vendors, materials, AVNI names, rate stops), `switch.py` (bill entry mode), `suggest.py`, `desk.py` (vendor cards, cached a minute per worker), `dashboard.py`, `downloads.py`,
`billed.py` (what the mastersheet reads), `mail.py`, `jobs.py`, `api.py` (JSON for the worksheet), `views.py`,
`templates/invoices/`, `static/invoices/` (`worksheet.js`, `pages.js`, `not_given.js`, `invoices.css`). Tests in
`invoices/tests/` (browser tests run with `INVOICES_E2E=1`).
