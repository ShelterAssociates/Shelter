# Moving Volunteer encounters

When one volunteer has been registered more than once in AVNI, their Volunteer
Encounters end up split across several Volunteer Reporting registrations. The
AVNI sync console can move the encounters of the extra registrations under the
correct one, in one run. Volunteer Reporting is not synced into the mastersheet, so this changes
AVNI only.

## Using it

AVNI sync console → **Move Volunteer encounters** (AVNI write group only).

1. Tick the extra registrations under **Move FROM** (one or more) and the
   correct one under **Move TO**. Both lists are read live from AVNI and can be
   searched. Names registered more than once come first, and the names ticked
   on the FROM side are offered at the top of the TO side. Voided registrations
   stay hidden until *Show voided registrations* is switched on.
2. The next page shows the registrations and every entry (encounter) under the
   FROM ones, grouped by registration. Untick anything that should stay. An
   entry is tagged when its date would show twice after the move: the TO
   registration already has an entry that day, or an entry of an earlier FROM
   registration has the same date.
3. **Test first** reads each encounter and writes nothing. **Move in AVNI** does
   the move. Both run in the background. A move is listed, with its change
   list attached, in the developer and data team's 9 AM summary email (at once
   if it fails), when the scheduled emails are switched on; a test run is not
   emailed.
4. The run page lists every encounter with its result.

## Voiding the emptied registration

A registration can be voided once no encounter is left under it. There are
three places to do it:

- on the second page, switch on *also void the registrations on the left*
  before moving;
- on the run page of a finished move, **Void the old registrations**;
- on the first page, tick registrations with 0 entries under Move FROM and
  press **Void these registrations**.

AVNI is asked again for each registration, and a registration is left as it is
while any encounter is still under it; the others are voided.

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
| Before anything | Every uuid is a Volunteer Reporting registration, the correct one is not also ticked under Move FROM, and it is not voided. |
| Per encounter, before writing | It is a Volunteer Encounter under one of the ticked FROM registrations, and its grouped answers can be named from the form cache. |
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

Run the move the other way, once per original FROM registration (the
`from_registration` column of the run's csv): tick the correct registration
under Move FROM, that old one under Move TO, and only the encounters the csv
lists for it. A voided
registration has to be un-voided first (bulk update, `Voided` = no).
