# Moving Volunteer encounters

When one volunteer has been registered twice in AVNI, their Volunteer
Encounters end up split across two Volunteer Reporting registrations. The AVNI
sync console can move the encounters of the old registration under the correct
one. Volunteer Reporting is not synced into the mastersheet, so this changes
AVNI only.

## Using it

AVNI sync console → **Move Volunteer encounters** (AVNI write group only).

1. Pick the extra registration under **Move FROM** and the correct one under
   **Move TO**. Both lists are read live from AVNI and can be searched. Names
   registered more than once come first, and once the FROM side is picked the
   same name is offered at the top of the TO side. Voided registrations stay
   hidden until *Show voided registrations* is switched on.
2. The next page shows both registrations and every entry (encounter) under the
   FROM one. Untick anything that should stay.
3. **Test first** reads each encounter and writes nothing. **Move in AVNI** does
   the move. Both run in the background and email the developer and data team.
4. The run page lists every encounter with its result.

## Voiding the emptied registration

A registration can be voided once no encounter is left under it. There are
three places to do it:

- on the second page, switch on *also void the registration on the left* before
  moving;
- on the run page of a finished move, **Void the old registration**;
- on the first page, pick a registration with 0 entries under Move FROM and
  press **Void this registration**.

AVNI is asked again each time, and the void is refused while any encounter is
still under the registration.

## How an encounter is moved

AVNI's API does not change the registration of an encounter on an update
(`PUT` or `PATCH api/encounter/<id>`). Creating an encounter (`POST
api/encounter`) does set it, and when the body carries the External ID of an
existing encounter, AVNI updates that encounter instead of making a new one.

So each move is two writes:

1. `PATCH` the encounter to give it an External ID (its own uuid), unless it
   already has one.
2. `POST` the whole encounter back with that External ID and the correct
   registration as `Subject ID`.

The encounter keeps its uuid, date, answers, voided flag and GPS point. Its
slum in AVNI follows the correct registration. The External ID stays on the
encounter afterwards.

## Checks

| When | Check |
|---|---|
| Before anything | Both uuids are Volunteer Reporting registrations, they differ, and the correct one is not voided. |
| Per encounter, before writing | It is a Volunteer Encounter under the old registration, and its grouped answers can be named from the form cache. |
| After the write | AVNI returned the same encounter (not a copy), under the correct registration, with the same answers and dates. AVNI names the answers inside a group (such as *Number of People Reached*) in its reply but gives them by concept uuid on a read, so both are named before they are compared. |

The first encounter that fails a check stops the run; the rest are marked
`not_attempted`. An encounter already under the correct registration is
reported as `already_moved`, so a stopped run can simply be queued again.

If AVNI answers the `POST` with a new encounter instead of the old one, that
copy is voided at once and the run stops: the server does not support this way
of moving.

## Files

`media/avni_bulk_updates/encounter_moves/` (private, never auto-cleaned):

- `moves-run<run id>.csv`: one line per encounter with from, to, status and error.
- `originals-run<run id>.jsonl`: each encounter exactly as AVNI held it before
  it was moved.

## Undoing a move

Run the move the other way: pick the correct registration as *old*, the old one
as *correct*, and tick only the encounters listed in the run's csv. A voided
registration has to be un-voided first (bulk update, `Voided` = no).
