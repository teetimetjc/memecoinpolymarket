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
echo "updating $old -> $new"
bash /home/bot/app/vm/startup.sh
