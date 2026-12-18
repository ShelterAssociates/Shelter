"""Asks, before a deploy, which apps to migrate and which seeds to run on production.

Run by deploy_flow.sh on the developer's machine, reading the terminal:

    python3 deploy/deploy_menu.py --base <commit production runs> --out <file>

Writes {"apps": [...], "seeds": [...]} to the file, each in the order picked. Exits 3 when the
deploy is called off. Apps are the ones with a migrations package in the code being deployed; those
whose models changed since --base are marked suggested. Seeds come from deploy/deploy_steps.json;
an entry production's copy does not have yet, and marked pick_when_new, is flagged NEW.
"""

import argparse
import json
import os
import re
import subprocess
import sys

ID_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STEPS_FILE = "deploy/deploy_steps.json"


class Cancelled(Exception):
    pass


def pick(title, options, ask, say, marks=None, blocked=None):
    """The values the user picks from [(value, label)], in the order typed. 'yes' ends the list.

    A value in `blocked` ({value: reason}) is listed with its reason and cannot be picked.
    """
    marks = dict(marks or {})
    blocked = blocked or {}
    for value, reason in blocked.items():
        marks[value] = "cannot be picked: {}".format(reason)
    chosen = []
    say("\n{}\n".format(title))
    for number, (value, label) in enumerate(options, start=1):
        note = marks.get(value)
        say("  {:>2}) {}{}\n".format(number, label, "   <- {}".format(note) if note else ""))
    say("Type a number to pick it (again to take it off), several with commas; 'none' clears; 'yes' when done.\n")
    while True:
        try:
            answer = ask("{} picked: {}  > ".format(title, ", ".join(chosen) or "nothing")).strip().lower()
        except EOFError:
            raise Cancelled()
        if answer in ("yes", "y", "done"):
            return chosen
        if answer == "none":
            chosen = []
            continue
        for part in [piece.strip() for piece in answer.split(",") if piece.strip()]:
            if not part.isdigit():
                say("  '{}' is not a number. Type a number from the list, 'none' or 'yes'.\n".format(part))
                continue
            number = int(part)
            if not 1 <= number <= len(options):
                say("  No number {} in the list.\n".format(number))
                continue
            value = options[number - 1][0]
            if value in blocked:
                say("  {} cannot be picked: {}\n".format(value, blocked[value]))
                continue
            if value in chosen:
                chosen.remove(value)
            else:
                chosen.append(value)


def apps_with_model_changes(changed_paths, apps):
    changed = set()
    for path in changed_paths:
        parts = path.split("/")
        if len(parts) > 1 and parts[0] in apps and (parts[1] == "models.py" or parts[1] == "models"):
            changed.add(parts[0])
    return [app for app in apps if app in changed]


def new_seed_ids(seeds, base_text):
    """Ids in this list that production's copy (base_text, or None if it has none) does not have."""
    known = set()
    if base_text:
        try:
            known = {seed.get("id") for seed in json.loads(base_text).get("seeds", [])}
        except (ValueError, AttributeError):
            known = set()
    return [seed["id"] for seed in seeds if seed["id"] not in known]


def choose(apps, seeds, suggested_apps, new_seeds, ask, say, blocked_apps=None):
    blocked_apps = blocked_apps or {}
    app_marks = {app: "suggested: its models changed in this deploy" for app in suggested_apps if app not in blocked_apps}
    chosen_apps = pick("Apps to migrate on production", [(app, app) for app in apps], ask, say, app_marks, blocked_apps)
    seed_marks = {seed["id"]: "NEW: pick this" for seed in seeds if seed["id"] in new_seeds}
    seed_options = [(seed["id"], "{}  [{}]\n        {}".format(seed["label"], seed["id"], seed["when"])) for seed in seeds]
    chosen_seeds = pick("Seeds to run on production", seed_options, ask, say, seed_marks)

    say("\nThis deploy will run on production:\n")
    if chosen_apps:
        for app in chosen_apps:
            say("  - makemigrations {0}, then migrate {0}\n".format(app))
    else:
        say("  - no migrations\n")
    say("  - collectstatic and restart the shelter service\n")
    by_id = {seed["id"]: seed for seed in seeds}
    for seed_id in chosen_seeds:
        say("  - manage.py {}\n".format(" ".join(by_id[seed_id]["args"])))
    for app in suggested_apps:
        if app in blocked_apps:
            say("  ! {} has model changes; it is migrated by hand: {}\n".format(app, blocked_apps[app]))
        elif app not in chosen_apps:
            say("  ! suggested app not picked: {}\n".format(app))
    for seed_id in new_seeds:
        if seed_id not in chosen_seeds:
            say("  ! NEW seed not picked: {}\n".format(seed_id))
    try:
        answer = ask("Type yes to deploy, anything else to stop  > ").strip().lower()
    except EOFError:
        raise Cancelled()
    if answer not in ("yes", "y"):
        raise Cancelled()
    return {"apps": chosen_apps, "seeds": chosen_seeds}


def git(*args):
    try:
        return subprocess.check_output(("git",) + args, cwd=ROOT, stderr=subprocess.DEVNULL).decode("utf-8")
    except (subprocess.CalledProcessError, OSError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="", help="The commit production runs now.")
    parser.add_argument("--out", required=True)
    options = parser.parse_args(argv)

    listed = git("ls-files", "*/migrations/__init__.py") or ""
    apps = sorted({line.split("/")[0] for line in listed.splitlines() if line.count("/") == 2})
    steps = json.load(open(os.path.join(ROOT, STEPS_FILE)))
    seeds = steps["seeds"]
    blocked_apps = steps.get("apps_not_to_migrate", {})
    changed = (git("diff", "--name-only", options.base, "HEAD") or "").splitlines() if options.base else []
    base_text = git("show", "{}:{}".format(options.base, STEPS_FILE)) if options.base else None
    pick_flags = {seed["id"]: seed.get("pick_when_new", False) for seed in seeds}
    new_seeds = [seed_id for seed_id in new_seed_ids(seeds, base_text) if pick_flags.get(seed_id)]
    if not options.base:
        print("(Could not read what production runs; nothing is marked suggested or NEW.)")
        new_seeds = []

    try:
        result = choose(apps, seeds, apps_with_model_changes(changed, apps), new_seeds,
                        ask=input, say=sys.stdout.write, blocked_apps=blocked_apps)
    except (Cancelled, KeyboardInterrupt):
        print("\nDeploy stopped. Nothing was pushed or deployed.")
        return 3
    for value in result["apps"] + result["seeds"]:
        if not re.match(ID_PATTERN, value):
            print("Refusing an unexpected name: {}".format(value))
            return 3
    with open(options.out, "w") as handle:
        json.dump(result, handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
