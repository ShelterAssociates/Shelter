#!/bin/bash
# 9 AM emails: monitoring by billing cycle (job monitoring_daily, every day: it rebuilds the list and decides from the
# cycle and the holidays whether a city gets a mail today), invoices (Accounts' answers Mon-Fri, the data team's list of checks holding bills on Mondays) and
# data verification Monday to Friday (job verification_daily: the checkers' lists and the city teams'
# corrections; on Mondays also verification_weekly, the overview), then the summary. Nothing for verification on
# Saturday and Sunday: Monday's email lists everything since Friday's.
# email (job morning_digest):
# yesterday's KML changes and console / shell runs.
# Readers: Admin -> Email purposes kml_change, avni_console_activity, avni_bulk_update. Install as:
#
#0 9 * * * bash /srv/Shelter/deploy/MORNING_DIGEST.sh

set -e

PROJECT_DIR="/srv/Shelter"
VENV_DIR="$PROJECT_DIR/ENV3"

export VIRTUAL_ENV="$VENV_DIR"
export PATH="$VENV_DIR/bin:$PATH"
export DJANGO_SETTINGS_MODULE=shelter.settings

cd "$PROJECT_DIR"

LOG_DIR="$HOME/sync_logs"
LOG_FILE="$LOG_DIR/morning_digest.log"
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

echo "========== $(date "+%Y-%m-%d %H:%M:%S") : monitoring list and cycle mails starting =========="
"$VENV_DIR/bin/python" manage.py run_job monitoring_daily --trigger cron || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - monitoring_daily failed; the morning digest still runs"
if [ "$(date +%u)" -le 5 ]; then
	echo "========== $(date "+%Y-%m-%d %H:%M:%S") : data verification email starting =========="
	"$VENV_DIR/bin/python" manage.py run_job verification_daily --trigger cron || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - verification_daily failed; the morning digest still runs"
fi
"$VENV_DIR/bin/python" manage.py run_job invoices_copy --trigger cron || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - invoices_copy failed; the morning digest still runs"
if [ "$(date +%u)" -le 5 ]; then
	"$VENV_DIR/bin/python" manage.py run_job invoices_daily --trigger cron || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - invoices_daily failed; the morning digest still runs"
fi
if [ "$(date +%u)" = "1" ]; then
	"$VENV_DIR/bin/python" manage.py run_job invoices_weekly --trigger cron || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - invoices_weekly failed; the morning digest still runs"
	"$VENV_DIR/bin/python" manage.py run_job verification_weekly --trigger cron || echo "[ERROR] $(date "+%Y-%m-%d %H:%M:%S") - verification_weekly failed; the morning digest still runs"
fi

echo "========== $(date "+%Y-%m-%d %H:%M:%S") : morning digest starting =========="
"$VENV_DIR/bin/python" manage.py run_job morning_digest --trigger cron
echo "========== $(date "+%Y-%m-%d %H:%M:%S") : morning digest finished =========="
