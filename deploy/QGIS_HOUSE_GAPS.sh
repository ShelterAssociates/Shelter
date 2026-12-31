#!/bin/bash
# Monthly count of houses and households, and the mail to each city's team (job qgis_house_gaps).
# Recipients: the same Admin -> Email purposes "duplicates-<city>" (to / cc) as the duplicates mail. Install as:
#
#0 9 1 * * bash /srv/Shelter/deploy/QGIS_HOUSE_GAPS.sh

set -e

PROJECT_DIR="/srv/Shelter"
VENV_DIR="$PROJECT_DIR/ENV3"

export VIRTUAL_ENV="$VENV_DIR"
export PATH="$VENV_DIR/bin:$PATH"
export DJANGO_SETTINGS_MODULE=shelter.settings

cd "$PROJECT_DIR"

LOG_DIR="$HOME/sync_logs"
LOG_FILE="$LOG_DIR/qgis_house_gaps.log"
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

echo "========== $(date "+%Y-%m-%d %H:%M:%S") : QGIS house gaps starting =========="
"$VENV_DIR/bin/python" manage.py run_job qgis_house_gaps --trigger cron
echo "========== $(date "+%Y-%m-%d %H:%M:%S") : QGIS house gaps finished =========="
