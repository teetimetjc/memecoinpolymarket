#!/bin/bash
# Runs every 5 minutes (lip-update.timer): if the branch on GitHub moved, pull it and re-run
# startup.sh, which rewrites the services and restarts them with the new code/settings.
set -euo pipefail
BRANCH=claude/wonderful-carson-sjjqcy
cd /home/bot/app
old=$(sudo -u bot git rev-parse HEAD)
sudo -u bot git fetch -q origin "$BRANCH"
new=$(sudo -u bot git rev-parse FETCH_HEAD)
[ "$old" = "$new" ] && exit 0
# Only status pings, GitHub workflows, docs or read-only helper scripts changed: update the files,
# don't restart anything (a restart briefly pulls every resting order).
changed=$(sudo -u bot git diff --name-only "$old" "$new")
if ! echo "$changed" | grep -qvE '^(vm/status_request|\.github/|pick\.py|lip_check\.py|lip_status\.py|.*\.md)'; then
    sudo -u bot git reset -q --hard "$new"
    echo "quiet update $old -> $new (no restart)"
    exit 0
fi
echo "updating $old -> $new"
bash /home/bot/app/vm/startup.sh
