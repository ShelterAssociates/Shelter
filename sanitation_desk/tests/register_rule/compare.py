"""Compares the desk's Python copy of the delivery register's "Households served" rule with the rule itself.

    NODE_PATH=~/avni/avni-client/packages/openchs-android/node_modules python -m sanitation_desk.tests.register_rule.compare \
        <register form export.json> [how many cases] [--keep <how many to write to cases.json>]

Made-up slums from a fixed seed; the reasons are compared house by house, word for word. cases.json holds some of them with
the rule's own answers, for the ordinary test (tests/test_register_rule_cases.py). Run this again when the rule changes.
"""

import datetime
import json
import os
import random
import subprocess
import sys

if __name__ == "__main__":        # run by hand: Django's settings, but no database
    import django
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shelter.settings")
    django.setup()

from sanitation_desk.services import register, register_rules

HERE = os.path.dirname(os.path.abspath(__file__))
KEPT = os.path.join(HERE, "cases.json")
BASE = datetime.date(2026, 12, 1)
ITEMS = {"Phase 1": ("Bricks", "Cement", "Sanala"), "Phase 2": ("Pan", "Tiles")}
PHASES = ("Phase 1",) * 6 + ("Phase 2",) * 3 + ("Phase 3 (door)", "Septic tank")
HOUSES = ("receiver", "giver", "second giver", "neighbour")
# Days from BASE: the original delivery and around it, the 30-day limit from both sides, the days of the extras.
NEAR = (-31, -30, -29, -3, -1, 0, 0, 0, 0, 0, 1, 2, 5, 9, 10, 10, 10, 11, 14, 15, 15, 20, 20, 21, 29, 30, 31, 40, 50, 51)


def day(offset):
    return (BASE + datetime.timedelta(days=offset)).isoformat()


def some(rng, values, least=1):
    return rng.sample(list(values), rng.randint(min(least, len(values)), len(values)))


def challan(rng, uuid, phase, houses, **observations):
    held = {register.NUMBER: rng.choice(("366", "367", "", "12A")), register.PHASE: phase, register.DATE: day(rng.choice(NEAR)),
            register.HOUSEHOLDS: list(houses)}
    if phase in ITEMS:
        held[register.items_concept(phase)] = some(rng, ITEMS[phase])
    held.update(observations)
    return {"ID": uuid, "Voided": False, "observations": held}


def entry(rng, phase, shifted, extra):
    if rng.random() < 0.04:
        return None
    held = {register.STATUS: rng.choice(("Under construction",) * 9 + (register.CANCELLED,)),
            register.GIVEN: [phase] + [other for other in register.PHASES if other != phase and rng.random() < 0.6]}
    if rng.random() < 0.05:
        held[register.GIVEN].remove(phase)
    if phase in ITEMS:
        held[register.items_concept(phase)] = list(ITEMS[phase]) if rng.random() < 0.75 else some(rng, ITEMS[phase])
    if rng.random() < 0.95:
        held[register.PHASE_DATE[phase]] = day(rng.choice((0,) * 12 + NEAR))
    if shifted:
        sources = [{"u": uuid, "n": "43", "sd": rng.choice((day(15), day(20), None))}
                   for uuid in rng.choice((["giver"], ["giver"], ["giver", "second giver"], []))]
        record = {"d": day(0), "sole": len(sources) == 1, "src": sources}
        if phase in ITEMS and rng.random() < 0.95:
            record["items"] = list(ITEMS[phase]) if rng.random() < 0.7 else some(rng, ITEMS[phase])
        held[register.SHIFTED] = json.dumps({"v": 1, "ph": {phase if rng.random() < 0.95 else "Septic tank": record}})
    if extra and phase in ITEMS:
        rows = [{"on": day(20), "d": day(rng.choice((0, 1, 5, 10, 10, 15, 20, 20, 21, 50))), "items": some(rng, ITEMS[phase]),
                 "qty": {}, "vendors": []} for number in range(rng.choice((1, 1, 1, 2, 2, 3)))]
        if rng.random() < 0.05:
            rows += rng.choice(([None], [{"d": None, "items": ["Bricks"]}], [{"d": day(10), "items": None}], [{}]))
        held[phase + " extra deliveries"] = json.dumps({"v": 1, "list": rows})
    if rng.random() < 0.03:
        held[rng.choice((register.SHIFTED, phase + " extra deliveries"))] = rng.choice(("", "{", "null", "[]", "7", '{"v":1,"list":{}}', '{"v":1,"ph":[]}'))
    return held


def case(rng):
    phase = rng.choice(PHASES)
    houses = {"receiver": entry(rng, phase, rng.random() < 0.85, rng.random() < 0.6), "giver": entry(rng, phase, False, False),
              "second giver": entry(rng, phase, rng.random() < 0.2, rng.random() < 0.1), "neighbour": entry(rng, phase, False, rng.random() < 0.15)}
    others = []
    for number in range(rng.choice((0, 0, 1, 1, 2, 3))):
        other = challan(rng, "ch-{}".format(number + 2), phase if rng.random() < 0.92 else "Phase 2",
                        rng.choice((["receiver"], ["receiver"], ["receiver", "giver"], ["giver"], ["second giver"], ["neighbour"], [])))
        other["Voided"] = rng.random() < 0.06      # a removed challan
        if rng.random() < 0.05:
            other["observations"].pop(register.DATE)
        others.append(other)
    own = challan(rng, "ch-1", phase, [])
    own["saved"] = rng.random() < 0.8
    return {"challan": own, "others": others, "houses": houses}


def cases(count, seed=20261231):
    rng = random.Random(seed)
    return [case(rng) for number in range(count)]


def by_rule(export, made):
    done = subprocess.run(["node", os.path.join(HERE, "run_rule.js"), export], input=json.dumps(made), stdout=subprocess.PIPE,
                          universal_newlines=True, check=True, env=dict(os.environ, TZ="Asia/Kolkata"))
    return json.loads(done.stdout)


def by_desk(one):
    """{house: reason or None} from the desk's copy."""
    own = one["challan"]["observations"]
    phase = own[register.PHASE]
    concept = register.items_concept(phase)
    materials = own[concept] if concept else []
    others = register_rules.OtherChallans(one["others"], one["challan"]["ID"], phase, materials)
    found = {}
    for uuid, observations in one["houses"].items():
        reason = register_rules.household_reason(None if observations is None else {"observations": observations}, phase, materials,
                                                 own[register.DATE], uuid=uuid, others=others, saved=one["challan"]["saved"])
        found[uuid] = reason.text if reason else None
    return found


def branch(one, reasons):
    """Which way through the rule the receiving house took, so that the kept cases hold every way and not only the common ones."""
    held, phase = one["houses"]["receiver"] or {}, one["challan"]["observations"][register.PHASE]
    listed = any("receiver" in other["observations"][register.HOUSEHOLDS] for other in one["others"])
    told = reasons["receiver"] or "accepted"
    return (phase, listed, register.SHIFTED in held, phase + " extra deliveries" in held, one["challan"]["saved"],
            next((word for word in ("accepted", "already", "came by", "cancelled", "not ticked", "not given", "missing", "more than", "no Toilet")
                  if word in told), told))


def main(export, count=3000, keep=0):
    made = cases(count)
    told, wrong, kinds = by_rule(export, made), 0, {}
    for number, (one, reasons) in enumerate(zip(made, told)):
        ours = by_desk(one)
        for uuid in reasons:
            kind = "accepted" if reasons[uuid] is None else " ".join(word for word in reasons[uuid].split() if word.isalpha())[:48]
            kinds[kind] = kinds.get(kind, 0) + 1
            if ours[uuid] != reasons[uuid]:
                wrong += 1
                if wrong <= 5:
                    print(json.dumps({"case": number, "house": uuid, "rule": reasons[uuid], "desk": ours[uuid], "input": one}, indent=1))
    print("{} cases, {} reasons compared, {} differ".format(count, sum(kinds.values()), wrong))
    for kind, times in sorted(kinds.items(), key=lambda pair: -pair[1]):
        print("  {:6} {}".format(times, kind))
    if keep and not wrong:
        ways = {}
        for one, reasons in zip(made, told):
            ways.setdefault(branch(one, reasons), []).append(dict(one, reasons=reasons))
        turns = [rows[turn] for turn in range(count) for rows in ways.values() if turn < len(rows)]       # one of each way, then a second
        with open(KEPT, "w") as handle:
            handle.write("[\n" + ",\n".join(json.dumps(one, sort_keys=True) for one in turns[:keep]) + "\n]\n")
        print("{} kept, of {} ways through the rule".format(keep, len(ways)))
    return wrong


if __name__ == "__main__":
    kept = int(sys.argv[sys.argv.index("--keep") + 1]) if "--keep" in sys.argv else 0
    plain = [word for index, word in enumerate(sys.argv[1:], 1) if word != "--keep" and sys.argv[index - 1] != "--keep"]
    sys.exit(1 if main(plain[0], int(plain[1]) if len(plain) > 1 else 3000, kept) else 0)
