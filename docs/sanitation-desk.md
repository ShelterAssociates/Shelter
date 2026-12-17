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

1. Find the slum with the search box. The **Challans** tab is read live from AVNI, newest first.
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

Unsaved edits are kept in the browser tab until saved or discarded; Back and reload return to the same
slum, tab, filters and open challan.

## What is guaranteed

- A challan is fetched from AVNI just before the write. If it changed since the review, nothing is written.
- After the write the challan is read back and every answer is compared with what was meant.
- The log row is written before the first call to AVNI, so a crash leaves a trace ("outcome unknown",
  with a button to check it against AVNI).
- One preview can be saved once. A second click writes nothing.
- A change to the delivery date also moves `Delivery date (locked)`, so the phone app accepts the challan.

A phone that holds an **unsynced** edit of the same challan will overwrite a desk change when it syncs.
The desk warns when a challan was changed in AVNI in the last 24 hours.

## Settings (`shelter/settings.py`, override in `local_settings.py`)

| Setting | Default | Meaning |
|---|---|---|
| `SANITATION_DESK_WRITES_ENABLED` | `False` | Off: every save is a dry run (planned, checked, logged, nothing sent). Development machines talk to production AVNI, so only the production server sets this to `True`. |
| `SANITATION_DESK_INLINE_RECORDS` | `10` | Most challans saved in one go |
| `SANITATION_DESK_MAX_RECORDS` | `200` | Ceiling for queued batches (used from phase 3) |
| `SANITATION_DESK_CALLS_PER_MINUTE` | `100` | AVNI calls the desk may make per minute, counted across all web workers |

## Deploying

1. Deploy the branch as usual, then on the server: `makemigrations sanitation_desk && migrate`.
2. `seed_notification_config` (adds the `form_rule_history` step to the nightly form cache refresh).
3. Run the form cache refresh once (`run_job avni_form_cache_refresh --trigger manual`), so the register
   form's material questions and the first rule snapshot exist.
4. Try a change with writes off and read the change log entry. Then set
   `SANITATION_DESK_WRITES_ENABLED = True` in `local_settings.py` and restart.

## Form rules

**Form rules** (`/sanitation-desk/rules/`) shows the rules of every AVNI form as stored after each nightly
form refresh, and keeps the older text of any rule that changed, with dates. The desk's own checks are
Python copies of the register form's rules (`sanitation_desk/services/register_rules.py`). When one of the
copied rules changes in AVNI the desk shows a notice until `rule_history.PORTED` and the Python copy are
brought back in step.

## Not yet built

The tracking desk (Toilet Material & Construction Tracking entries), the Excel-like grid for bulk changes,
creating or voiding challans, and photos. See sections 13 and 14 of the design.
