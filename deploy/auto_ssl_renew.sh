#!/bin/bash
# Renews the site's certificate when it has 15 days or less left. AVNI_DAILY_SYNC.sh runs it every night as root,
# so a renewal that fails is tried again the next night. The site is down for about a minute while it renews.
# A renewal is recorded in Admin -> Job runs (ssl_renewal); a failed one is emailed like any failed job.
#
#   sudo bash deploy/auto_ssl_renew.sh --check    says how many days are left, changes nothing
#   sudo bash deploy/auto_ssl_renew.sh            renews when it is due

CERT_PATH="${CERT_PATH:-/etc/letsencrypt/live/app.shelter-associates.org-0002/fullchain.pem}"
PROJECT_DIR="${PROJECT_DIR:-/srv/Shelter}"
UPDATE_SCRIPT="${UPDATE_SCRIPT:-$PROJECT_DIR/deploy/update_cert.bash}"
LOG_FILE="${LOG_FILE:-/var/log/auto_ssl_check.log}"
RENEW_DAYS=15
LONGEST_RENEWAL=900

expires() {
	local text
	text=$(openssl x509 -enddate -noout -in "$CERT_PATH" 2>/dev/null | cut -d= -f2)
	[ -n "$text" ] && date -d "$text" +%s
}

say() {
	echo "$(date "+%Y-%m-%d %H:%M:%S") $*" | tee -a "$LOG_FILE"
}

report() {
	(cd "$PROJECT_DIR" && sudo -u "${SUDO_USER:-ubuntu}" "$PROJECT_DIR/ENV3/bin/python" manage.py report_external_job ssl_renewal \
		--exit-code "$1" --started-on "$STARTED" --log-tail-file "$LOG_FILE") >>"$LOG_FILE" 2>&1 || say "The result could not be recorded"
}

fail() {
	say "FAILED: $*"
	report 1
	exit 1
}

STARTED=$(date "+%Y-%m-%dT%H:%M:%S")
BEFORE=$(expires)

if [ "$1" = "--check" ]; then
	[ -n "$BEFORE" ] || { echo "Cannot read $CERT_PATH"; exit 1; }
	echo "$(((BEFORE - $(date +%s)) / 86400)) days left; renewed at $RENEW_DAYS or less"
	exit 0
fi

[ -n "$BEFORE" ] || fail "cannot read the certificate $CERT_PATH"
DAYS=$(((BEFORE - $(date +%s)) / 86400))
say "$DAYS days left"
[ "$DAYS" -le "$RENEW_DAYS" ] || exit 0

say "Renewing"
timeout "$LONGEST_RENEWAL" bash "$UPDATE_SCRIPT" >>"$LOG_FILE" 2>&1
if ! pgrep -x nginx >/dev/null; then
	say "nginx was left stopped, starting it"
	service nginx start >>"$LOG_FILE" 2>&1
fi

AFTER=$(expires)
[ "${AFTER:-0}" -gt "$BEFORE" ] || fail "the certificate still ends on $(date -d "@$BEFORE" "+%d-%m-%Y")"
say "Renewed, now ends on $(date -d "@$AFTER" "+%d-%m-%Y")"
report 0
