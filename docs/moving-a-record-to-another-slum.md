# Moving a record to another slum

A registration in AVNI (a household, a volunteer, a structure, any subject)
belongs to one location, its lowest address level: the slum. The AVNI sync
console can change that slum directly.

## Using it

**One record.** AVNI sync console → Bulk update into AVNI → choose the subject
type → *the subject itself* → *Type in one record*. Enter the record's uuid,
add **Slum** under *What to change*, type the slum name and pick it. Preview,
dry run, then apply.

**Many records.** Upload a spreadsheet with a `uuid` column and an `Address`
column. The address is the full text AVNI uses, top level first:
`City, Ward, Slum` (for example `Pune, Ward 12, Slum X`). Capital letters and
extra spaces do not matter.

The dry run lists the old and the new address of every record and writes
nothing. A record already in that slum is reported as unchanged.

## What moves with the record

- **Its forms.** AVNI points every form under the registration (enrolments,
  encounters, program encounters) to the new slum. Answers, dates and uuids do
  not change.
- **Its members.** A household's Family Member registrations are separate
  records with their own slum. Every live member registered in the same slum
  as the household moves with it, in the same request. The run lists each one
  on its own line, field `Address (member)`.
- **Field workers' phones.** AVNI records the move, so after their next sync
  users whose area does not include the new slum no longer see the record and
  users of the new slum get it with its forms and members.

A member is left where it is, and listed as `not_moved`, when it is registered
in a different slum from its household. Voided members and members whose
membership has ended are not touched.

## How it is done

The move uses AVNI's own subject migration (`api/subjectMigration/bulk`), not
an edit of the record, because an edit changes the slum without telling the
phones. The console reads the members (`api/groupSubjects`), sends one request
for the record and its members, then reads each of them back from AVNI. A
record that is still in its old slum after about half a minute is reported as
failed; run the same change again to retry it.

Other columns in the same row (answers, names, dates) are written first, as a
normal update. If that fails the record is not moved.

## What does not move with it

- **Text typed in a form.** A slum name written as an answer (for example
  *Community/Slum Name* in a Volunteer Encounter) stays as typed.
- **The mastersheet.** Nothing changes locally until the next sync reads the
  record. A household row then moves with its registration, with its toilet
  progress. If the new slum already has a live household with the same number,
  the two are flagged as a duplicate household and the row stays where it is.
- **The map.** A house is drawn from the slum's KML by house number, so the
  household only appears on the new slum's map if that number exists there.

## Limits

- Only slums that are live in AVNI can be chosen, and the record must be in a
  live slum today. The list is read from AVNI and kept for an hour, so a slum
  added in AVNI can take that long to appear.
- The AVNI user the console signs in with needs AVNI's permission for bulk
  changes; without it AVNI refuses the move and nothing changes.
- There is no undo button. To put a record back, change its slum again to the
  old address, which the run's changes.csv lists. Its members come back with
  it.
