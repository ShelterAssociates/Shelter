# Household rows and AVNI registrations

How the sync treats a household's row when its registration is voided,
renumbered or moved in AVNI.

## One row, several registrations

`graphs.HouseholdData` keeps one row per slum and household number, and the row
remembers one AVNI registration (`rhs_data["rhs_uuid"]`). AVNI is keyed by
registration, so it can hold a voided and a live registration with the same slum
and number.

## The rule

A row is removed only when AVNI confirms that no other live registration holds
its slum and number (`avni/sync/holders.py`).

| In AVNI | The row |
|---|---|
| Registration voided, another one live on the same number | Passes to the live registration and holds only its answers. |
| Registration voided, nobody else on the number | Removed, with its members and follow-ups. |
| Registration voided, AVNI cannot be asked | Stays; the nightly sync checks it again. |
| Household renumbered or moved | Moves with it, and so does its toilet progress. |
| Saved onto a row whose registration is still live there | Left alone; the two are flagged as a duplicate household. |

`settings.AVNI_VOID_REMOVES_ALL_FROM` is a date. A registration voided on or
after it also takes the factsheet and toilet progress saved from its own AVNI
records; an earlier void loses its RHS only. Records with no AVNI id are never
removed by a void.

## Commands

| Command | What it does |
|---|---|
| `restore_households --find --slum ID,ID` | Lists households AVNI holds live that have no row. |
| `export_removed_households --report FILE --out ROWS` | Writes their rows and members from an older database copy. |
| `restore_households --rows ROWS [--apply]` | Puts back the rows and members still missing. |
| `move_renumbered_toilets [--apply]` | Moves toilet records left under a household's old number. |

Without `--apply` a command only lists or counts. The rows file holds
mastersheet answers: it is internal data and must stay out of the repository and
off public storage.

## Dates in AVNI that the mastersheet does not have

The sync skips an entry that did not change. A date that leaves the mastersheet
afterwards, because another entry of the house was voided or an empty one was
saved, therefore stays away and no step fails. The last step of the nightly sync,
`missing_dates` (`avni/sync/missing_dates.py`), looks for these houses.

- It compares the toilet entries in our copy with the toilet table: agreement,
  1st material, 2nd material, door and completion. It makes no AVNI call and
  changes no toilet row.
- Left out: cancelled agreements, shifted material, write-offs, an old form entry
  of a house on the Tracking form, and slums whose sync is off. A renumbered house
  is looked up under its number of today.
- The nightly sync email (9 AM) names a house with its dates when it is first
  found. The first check only gives the number of houses.
- The full list is in Django admin, "Houses with a date missing in the
  mastersheet". A house leaves it once the dates are in.

An entry that never reached our copy, or a date that is filled in both places
but differs, is not found this way.

To bring the dates back, `resync_households --city ID --slum ID [--apply]` reads
the whole slum from AVNI again, unchanged entries included. Look at the entries
first: with two Daily Reporting entries for one house, the one saved last counts,
even when it is empty.
