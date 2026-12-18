#!/bin/bash
# Data verification emails (job verification_weekly): papers to upload again (city teams) and weekly status (checkers).
# Nobody gets one until its email purpose is switched on in Admin -> Email purposes. Install as:
#
#0 9 * * 1 bash /srv/Shelter/deploy/VERIFICATION_WEEKLY.sh

set -e

PROJECT_DIR="/srv/Shelter"
VENV_DIR="$PROJECT_DIR/ENV3"

export VIRTUAL_ENV="$VENV_DIR"
export PATH="$VENV_DIR/bin:$PATH"
export DJANGO_SETTINGS_MODULE=shelter.settings

cd "$PROJECT_DIR"

LOG_DIR="$HOME/sync_logs"
LOG_FILE="$LOG_DIR/verification_weekly.log"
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

echo "========== $(date "+%Y-%m-%d %H:%M:%S") : verification weekly starting =========="
"$VENV_DIR/bin/python" manage.py run_job verification_weekly --trigger cron
echo "========== $(date "+%Y-%m-%d %H:%M:%S") : verification weekly finished =========="
