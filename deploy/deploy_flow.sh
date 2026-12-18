#!/bin/bash

set -euo pipefail

MODE="${1:-auto}"

CURRENT_BRANCH=$(git symbolic-ref --short HEAD)

# ── AUTO MODE ───────────────────────────────────────────────────

if [ "$MODE" = "auto" ]; then
    if [ "$CURRENT_BRANCH" != "live" ]; then
        exit 0
    fi
    echo "🔁 Post-merge detected on live branch"
fi

# ── MANUAL MODE ─────────────────────────────────────────────────

if [ "$MODE" = "manual" ]; then
    echo "🚀 Manual deploy triggered"

    if [ "$CURRENT_BRANCH" != "live" ]; then
        echo "❌ Switch to live branch and run again"
        exit 1
    fi
fi

echo ""
echo "🚀 Deploy Flow: fork/live → org/master (PR based)"
echo ""

# ── SSH CONFIG ──────────────────────────────────────────────────

SSH_KEY="$HOME/Desktop/server_credentials/ShelterAppsSecurity.pem"
SERVER_USER="ubuntu"
SERVER_HOST="3.90.10.80"
DEPLOY_SCRIPT="/home/ubuntu/deploy/deploy.sh"
PROJECT_DIR="/srv/Shelter"

SSH_OPTS=(
    -i "$SSH_KEY"
    -o IdentitiesOnly=yes
    -o StrictHostKeyChecking=no
    -o PubkeyAcceptedKeyTypes=+ssh-rsa
)

# ── STEP 0: Ask what to run on production ──────────────────────
# Numbered menus (deploy/deploy_menu.py): the apps to migrate, then the seeds from
# deploy/deploy_steps.json. Nothing is pushed until the final "yes".

ORG_REPO_URL="https://github.com/ShelterAssociates/Shelter.git"
BASE=""
if git fetch -q "$ORG_REPO_URL" master 2>/dev/null; then
    BASE=$(git rev-parse FETCH_HEAD)
fi

SELECTION_FILE=$(mktemp)
trap 'rm -f "$SELECTION_FILE"' EXIT

if ! { true </dev/tty; } 2>/dev/null; then
    echo "❌ No terminal to ask which apps to migrate and which seeds to run."
    echo "   Nothing was pushed. Run from a terminal, on the live branch:  bash deploy/deploy_flow.sh manual"
    exit 1
fi

MENU_STATUS=0
python3 deploy/deploy_menu.py --base "$BASE" --out "$SELECTION_FILE" </dev/tty >/dev/tty 2>&1 || MENU_STATUS=$?
if [ "$MENU_STATUS" -ne 0 ]; then
    echo "🛑 Deploy stopped before anything was pushed."
    exit 1
fi

MIGRATE_APPS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))["apps"]))' "$SELECTION_FILE")
SEED_IDS=$(python3 -c 'import json,sys; print(",".join(json.load(open(sys.argv[1]))["seeds"]))' "$SELECTION_FILE")
MIGRATION_ARG="${MIGRATE_APPS:-NONE}"

echo ""
echo "🗃️  Migrations: ${MIGRATE_APPS:-none}"
echo "🌱 Seeds:      ${SEED_IDS:-none}"
echo ""

# ── Helper: get PR number ───────────────────────────────────────

get_pr_number() {
    gh pr list \
        --repo ShelterAssociates/Shelter \
        --state open \
        --limit 20 \
        --json number,headRefName,headRepositoryOwner \
        -q '.[] | select(.headRepositoryOwner.login == "vsonje2102" and .headRefName == "live") | .number' \
        2>/dev/null || true
}

# ── STEP 1: Push to origin/live ─────────────────────────────────

echo "📦 Pushing to origin/live..."
git push origin live || { echo "❌ Push failed"; exit 1; }

# ── STEP 2: Create or reuse PR ──────────────────────────────────

echo "📨 Checking PR..."

PR_NUMBER=$(get_pr_number)

if [ -z "$PR_NUMBER" ]; then
    echo "📨 Creating PR..."
    gh pr create \
        --repo ShelterAssociates/Shelter \
        --base master \
        --head vsonje2102:live \
        --title "Deploy: $(git log -1 --pretty=%s)" \
        --body "Auto deploy PR" || { echo "❌ PR creation failed"; exit 1; }
fi

sleep 3
PR_NUMBER=$(get_pr_number)

if [ -z "$PR_NUMBER" ]; then
    echo "❌ Could not find PR"
    exit 1
fi

PR_URL=$(gh pr view "$PR_NUMBER" --repo ShelterAssociates/Shelter --json url -q '.url')
echo "🔗 PR: $PR_URL"

# ── STEP 3: Wait OR skip if already merged ──────────────────────

STATE=$(gh pr view "$PR_NUMBER" --repo ShelterAssociates/Shelter --json state -q '.state')

if [ "$STATE" = "MERGED" ]; then
    echo "✅ PR already merged — deploying..."
else
    echo "⏳ Waiting for merge..."

    while true; do
        STATE=$(gh pr view "$PR_NUMBER" --repo ShelterAssociates/Shelter --json state -q '.state')

        if [ "$STATE" = "MERGED" ]; then
            echo "✅ PR merged!"
            break
        elif [ "$STATE" = "CLOSED" ]; then
            echo "❌ PR closed without merging"
            exit 1
        fi

        sleep 10
    done
fi

# ── STEP 4: Trigger server deploy ───────────────────────────────

echo ""
echo "🔌 Deploying to server..."

# deploy.sh runs makemigrations then migrate for each app in turn, then collectstatic and the restart.
# Note: when the server already has this code, deploy.sh skips everything, migrations included.
ssh -tt "${SSH_OPTS[@]}" "$SERVER_USER@$SERVER_HOST" "bash  $DEPLOY_SCRIPT '$MIGRATION_ARG'"
DEPLOY_STATUS=$?

# ── STEP 4b: The seeds picked in step 0 ─────────────────────────
# deploy/post_deploy.sh comes with the code, so a new seed needs no change on the server.
# A failure here is a warning: the code is already deployed and running.

POST_DEPLOY_STATUS=0
if [ "$DEPLOY_STATUS" -eq 0 ] && [ -n "$SEED_IDS" ]; then
    echo ""
    echo "🌱 Running seeds: $SEED_IDS"
    ssh -tt "${SSH_OPTS[@]}" "$SERVER_USER@$SERVER_HOST" "bash $PROJECT_DIR/deploy/post_deploy.sh '$SEED_IDS'" || POST_DEPLOY_STATUS=$?
fi

# ── STEP 5: Fetch logs via rsync ────────────────────────────────

echo ""
echo "📥 Fetching deploy logs from server..."

REMOTE_LOG="/home/ubuntu/deploy/latest_deploy.log"
LOCAL_LOG="/tmp/deploy_latest.log"

rsync -avz -e "ssh ${SSH_OPTS[*]}" \
    "$SERVER_USER@$SERVER_HOST:$REMOTE_LOG" \
    "$LOCAL_LOG" || echo "⚠️  Warning: Could not fetch log file"

if [ -f "$LOCAL_LOG" ]; then
    echo ""
    echo "════════════════════════════════════════════════════════════"
    echo "📄 DEPLOY LOG"
    echo "════════════════════════════════════════════════════════════"
    cat "$LOCAL_LOG"
    echo "════════════════════════════════════════════════════════════"
    rm -f "$LOCAL_LOG"
    echo "🧹 Local log deleted"
else
    echo "❌ Log file not available"
fi

# ── FINAL STATUS ────────────────────────────────────────────────

echo ""
if [ "$DEPLOY_STATUS" -eq 0 ]; then
    echo "════════════════════════════════════════════════════════════"
    echo "✅ Deployment successful!"
    if [ "$POST_DEPLOY_STATUS" -ne 0 ]; then
        echo "⚠️  A seed failed (see above). To rerun on the server:"
        echo "    bash $PROJECT_DIR/deploy/post_deploy.sh '$SEED_IDS'"
    fi
    echo "════════════════════════════════════════════════════════════"
else
    echo "════════════════════════════════════════════════════════════"
    echo "❌ Deployment FAILED!"
    echo "════════════════════════════════════════════════════════════"
    exit 1
fi

echo ""
echo "🎉 Deploy flow complete!"
echo ""