# Menstrual cup follow-up: the rule, the map filter and the AVNI form

## The rule the team works to

Each follow-up visit asks *"Did you use cup in the previous menstruation?"*.

| Answers so far | Result |
|---|---|
| Yes, Yes | Done. No more follow-ups. |
| No, Yes | A 3rd follow-up is needed. |
| No, No, Yes | A 4th follow-up is needed. |
| No, No, No | **Take the cup back.** |
| No, Yes, No | Keep following up; one more "No" and the cup is taken back. |

Two uses in a row finish it. Three "No" answers **in total** stop it, so a member who alternates is
never followed up for ever. A member who finished is not reopened by a later visit.

## Where it lives

- **Shelter admin → Avni → Follow-up rules.** One row, *Cup follow-up*, seeded by
  `python manage.py seed_map_filters`. The two numbers ("finished after", "stopped after") and the
  labels can be changed there; phones pick the change up at their next sync.
- **Avni app 2.6.0 and later** show it as one map filter, *Cup follow-up*: Take cup back, Follow-up
  overdue, Follow-up due, Follow-up needed, Waiting for next cycle, Done. A house takes its most
  urgent member. Older app builds ignore the rule and show nothing new.
- Only members who were given a cup (an enrolment with *Date of menstrual cup giving*) or who
  already have a follow-up are counted.

## The AVNI form rule (changed on production, 17 Dec 2026)

The *Menstrual hygiene Follow-up Encounter* form used to schedule the next follow-up after every
visit, whatever was answered, so AVNI's own *Scheduled* and *Overdue* lists kept showing members who
were done and members whose cup should come back. Its visit schedule rule now stops scheduling once
the rule above gives a verdict. Timing (28 to 35 days after the period date) and visit names are as
before.

- Changed through the AVNI API on the production organisation; nothing else on the form differs
  (checked by exporting the form again and comparing).
- Run before applying against AVNI's own rule library with 12 answer sequences; not yet seen on a phone.
- Phones use the new rule after their next sync.
- Follow-ups AVNI had already scheduled for finished members stay until someone cancels them.
- Copies of the form before and after are in `~/avni/documentation/form-backups/`. To go back, paste the
  old rule from the "before" file into App Designer → Forms → *Menstrual hygiene Follow-up Encounter*
  → Rules → Visit schedule rule.

The rule now live:

```js
"use strict";
({ params, imports }) => {
  const programEncounter = params.entity;
  const moment = imports.moment;
  const scheduleBuilder = new imports.rulesConfig.VisitScheduleBuilder({ programEncounter });
  const QUESTION = "Did you use cup in the previous menstruation?";
  const DONE_AFTER = 2;   // uses in a row that finish the follow-up
  const STOP_AFTER = 3;   // "No" answers in total after which the cup is taken back

  // Every filled follow-up of this enrolment, this one included, oldest first.
  const visits = programEncounter.programEnrolment.getEncounters()
    .filter(e => e.encounterType.name === "Menstrual hygiene Follow-up" && !e.voided && e.encounterDateTime)
    .filter(e => e.uuid !== programEncounter.uuid)
    .concat([programEncounter])
    .sort((a, b) => new Date(a.encounterDateTime) - new Date(b.encounterDateTime));

  let run = 0, refusals = 0, finished = false;
  for (const visit of visits) {
    const answer = visit.getObservationReadableValue(QUESTION);
    if (answer === undefined || answer === null || answer === "") continue;
    if (answer === "Yes") { run++; } else { run = 0; refusals++; }
    if (run >= DONE_AFTER || refusals >= STOP_AFTER) { finished = true; break; }
  }
  if (finished) return scheduleBuilder.getAll();

  const periodDate = programEncounter.getObservationReadableValue("Last month's period date.");
  const earliestDate = moment(periodDate).add(28, "days").toDate();
  const maxDate = moment(periodDate).add(35, "days").toDate();
  const nameParts = programEncounter.name.split(" ");
  const nextName = "Menstrual hygiene Follow-up " + (parseInt(nameParts[nameParts.length - 1]) + 1).toString();
  const alreadyThere = programEncounter.programEnrolment.getEncounters().some(e => e.name === nextName);
  if (!alreadyThere) {
    scheduleBuilder.add({ name: nextName, encounterType: "Menstrual hygiene Follow-up", earliestDate, maxDate });
  }
  return scheduleBuilder.getAll();
};
```
