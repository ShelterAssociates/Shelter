#!/bin/bash
# Nightly Avni sync. Install as a cron job:
#
#0 22 * * * bash /srv/Shelter/deploy/AVNI_DAILY_SYNC.sh
#
# Steps (avni/jobs/daily_sync.py): Household, Structure and Detailed Socio
# Economic Survey registrations, Daily Reporting, Family Factsheet, Community
# Mobilization, then every other enabled household form (household_encounters)
# and Family Members (members). Each step also mirrors its records into the
# survey tables; a step whose switch is off (Admin -> Survey -> Sync switches)
# is recorded as disabled. Every step is recorded in Django admin (Job runs)
# and emailed on failure.
# The members step lists members, then their enrolments, then their follow-ups.
# A member's household number is that of the Household subject AVNI lists her
# under ("Groups"); a record that arrives before what it hangs off (a household
# for a member, a member for an enrolment or follow-up) syncs that first, and a
# record the member tables never received is saved again when it is next read.
# Last step: member_summary rebuilds the member summary (MemberDataETL) the
# staff dashboard reads; it can be switched off in the job's admin like any step.
# dashboard_update.sh is NO LONGER chained here -- it runs fortnightly on its
# own cron line (1st and 16th). Chaining it made it run nightly.
# sync_rhs.sh remains for manual Structure / by-IID runs only.

set -e

PROJECT_DIR="/srv/Shelter"
VENV_DIR="$PROJECT_DIR/ENV3"

export VIRTUAL_ENV="$VENV_DIR"
export PATH="$VENV_DIR/bin:$PATH"
export DJANGO_SETTINGS_MODULE=shelter.settings

cd "$PROJECT_DIR"

LOG_DIR="$HOME/sync_logs"
LOG_FILE="$LOG_DIR/avni_daily_sync.log"
MAX_SIZE=$((2 * 1024 * 1024))
mkdir -p "$LOG_DIR"

if [ -f "$LOG_FILE" ]; then
	CURRENT_SIZE=$(stat -c%s "$LOG_FILE" 2>/dev/null || echo 0)
	if [ "$CURRENT_SIZE" -ge "$MAX_SIZE" ]; then
		mv "$LOG_FILE" "${LOG_FILE}.1"
		touch "$LOG_FILE"
	fi
else
	touch "$LOG_FILE"
fi

exec >>"$LOG_FILE" 2>&1

trap 'echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - FAILED at line $LINENO running: $BASH_COMMAND"' ERR

# First, so a night whose sync fails still renews the certificate.
sudo bash /srv/Shelter/deploy/auto_ssl_renew.sh || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - auto_ssl_renew failed"
echo "========== $(date "+%Y-%m-%d %H:%M:%S") : avni daily sync starting =========="
"$VENV_DIR/bin/python" manage.py run_job avni_daily_sync --trigger cron
echo "========== $(date "+%Y-%m-%d %H:%M:%S") : avni daily sync finished =========="
"$VENV_DIR/bin/python" manage.py close_change_requests || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - close_change_requests failed"
# Donor cards take their numbers from what was just synced (does nothing while DONOR_CARD_AUTOFILL is False).
# They send no email; a failure shows in the job console.
"$VENV_DIR/bin/python" manage.py run_job donor_cards --trigger cron --no-email || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - donor_cards failed"
