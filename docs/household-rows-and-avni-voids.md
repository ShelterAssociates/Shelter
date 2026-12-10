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
