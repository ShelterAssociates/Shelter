#!/bin/bash
# Runs on the server after deploy.sh: the seeds picked in deploy_flow.sh's menu, in that order.
#
#   bash /srv/Shelter/deploy/post_deploy.sh map-filter-menu,notification-config
#
# It lives in the repo (not in /home/ubuntu/deploy), so the list of seeds (deploy/deploy_steps.json)
# and how they run arrive with the code that needs them. Each id is run as `python manage.py <args>`
# from deploy_steps.json; an unknown id runs nothing. A failing seed is reported and the others
# still run; the deploy itself has already succeeded.

cd "$(dirname "$0")/.." || exit 1
# shellcheck disable=SC1091
source ENV3/bin/activate || { echo "❌ post-deploy: could not activate the virtualenv ENV3 in $(pwd)"; exit 1; }
# Only after activating: activate scripts read variables that may be unset.
set -u

python deploy/run_seeds.py "${1:-}"
