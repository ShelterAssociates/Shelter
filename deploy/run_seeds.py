"""Runs the seeds picked for a deploy, on the server, in the order picked.

    python deploy/run_seeds.py map-filter-menu,notification-config

Each id is looked up in deploy/deploy_steps.json and run as `python manage.py <args>`, never through
a shell. An unknown id or a failing seed is reported; the rest still run; the exit status is 1 if
anything went wrong.
"""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def run(ids, seeds, say, python=sys.executable):
    by_id = {seed["id"]: seed for seed in seeds}
    status = 0
    for seed_id in ids:
        seed = by_id.get(seed_id)
        if seed is None:
            say("⚠️  seed '{}' is not in deploy/deploy_steps.json; nothing run for it\n".format(seed_id))
            status = 1
            continue
        say("\n▶ seed: {} (manage.py {})\n".format(seed["label"], " ".join(seed["args"])))
        code = subprocess.call([python, "manage.py"] + list(seed["args"]), cwd=ROOT)
        if code == 0:
            say("✅ seed {} done\n".format(seed_id))
        else:
            say("⚠️  seed {} FAILED (exit {})\n".format(seed_id, code))
            status = 1
    return status


def main(argv):
    ids = [part.strip() for part in (argv[1] if len(argv) > 1 else "").split(",") if part.strip()]
    if not ids:
        print("No seeds picked.")
        return 0
    seeds = json.load(open(os.path.join(HERE, "deploy_steps.json")))["seeds"]
    return run(ids, seeds, say=sys.stdout.write)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
