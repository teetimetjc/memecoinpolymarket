#!/bin/bash
# (rev 2026-12-20b: re-run after VM reset)
# Google Cloud VM startup script. Runs as root on every boot: installs/updates the code and
# (re)starts the services. Nothing here holds a secret; the Kalshi key lives only in
# /home/bot/kalshi.key and /home/bot/lip.env, which you create once (vm/SETUP.md).
set -euo pipefail
REPO=https://github.com/teetimetjc/memecoinpolymarket
BRANCH=claude/wonderful-carson-sjjqcy

apt-get update -qq && apt-get install -y -qq python3-venv git >/dev/null
id bot >/dev/null 2>&1 || useradd -m bot
if [ -d /home/bot/app/.git ]; then
  sudo -u bot git -C /home/bot/app fetch -q origin "$BRANCH"
  sudo -u bot git -C /home/bot/app reset -q --hard "origin/$BRANCH"
else
  sudo -u bot git clone -q --branch "$BRANCH" "$REPO" /home/bot/app
fi
[ -x /home/bot/venv/bin/python ] || sudo -u bot python3 -m venv /home/bot/venv
sudo -u bot /home/bot/venv/bin/pip install -q requests google-auth cryptography
sudo -u bot mkdir -p /home/bot/data /home/bot/scans

# 1. paper test of resting bids on 15-minute markets (no orders)
cat > /etc/systemd/system/paper-maker.service <<'UNIT'
[Unit]
Description=Kalshi paper maker test (no real orders)
After=network-online.target
Wants=network-online.target
[Service]
User=bot
WorkingDirectory=/home/bot/data
ExecStart=/home/bot/venv/bin/python -u /home/bot/app/paper_maker.py
Restart=always
RestartSec=30
[Install]
WantedBy=multi-user.target
UNIT

# 2. rewards scanner every 30 minutes (read-only), logs to the sheet and /home/bot/scans
cat > /etc/systemd/system/rewards-scan.service <<'UNIT'
[Unit]
Description=Kalshi rewards scan (read-only)
[Service]
Type=oneshot
User=bot
WorkingDirectory=/home/bot/data
ExecStart=/home/bot/venv/bin/python -u /home/bot/app/rewards_scan.py --budget 40 --history-top 300 --sheet --log-dir /home/bot/scans --out /home/bot/data/rewards_scan.csv
UNIT
cat > /etc/systemd/system/rewards-scan.timer <<'UNIT'
[Unit]
Description=Run the rewards scan every 30 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=30min
[Install]
WantedBy=timers.target
UNIT

# 2b. read-only bucket-arbitrage scan every 20 minutes, logs to the sheet's "Arb Log" tab
cat > /etc/systemd/system/arb-scan.service <<'UNIT'
[Unit]
Description=Kalshi bucket arbitrage scan (read-only)
[Service]
Type=oneshot
User=bot
WorkingDirectory=/home/bot/data
Nice=19
MemoryMax=250M
TimeoutStartSec=15min
ExecStart=/home/bot/venv/bin/python -u /home/bot/app/arb_scan.py --sheet
UNIT
cat > /etc/systemd/system/arb-scan.timer <<'UNIT'
[Unit]
Description=Run the arbitrage scan every 20 minutes
[Timer]
OnBootSec=4min
OnUnitActiveSec=20min
[Install]
WantedBy=timers.target
UNIT

# 3. rewards market maker. Runs only once /home/bot/lip.env exists. DRY unless LIP_ARGS has --live.
cat > /etc/systemd/system/lip-maker.service <<'UNIT'
[Unit]
Description=Kalshi rewards market maker
After=network-online.target
Wants=network-online.target
ConditionPathExists=/home/bot/lip.env
[Service]
User=bot
WorkingDirectory=/home/bot/data
EnvironmentFile=/home/bot/lip.env
EnvironmentFile=-/home/bot/app/vm/lip_settings.env
ExecStart=/home/bot/venv/bin/python -u /home/bot/app/lip_maker.py $LIP_ARGS
Restart=always
RestartSec=60
[Install]
WantedBy=multi-user.target
UNIT

# 4. self-update: every 5 minutes pull the branch; on any change re-run this script
cat > /etc/systemd/system/lip-update.service <<'UNIT'
[Unit]
Description=Pull new code/settings from GitHub and restart the bots if anything changed
[Service]
Type=oneshot
ExecStart=/bin/bash /home/bot/app/vm/update.sh
UNIT
cat > /etc/systemd/system/lip-update.timer <<'UNIT'
[Unit]
Description=Check GitHub for bot updates every 5 minutes
[Timer]
OnBootSec=5min
OnUnitActiveSec=5min
[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable paper-maker rewards-scan.timer arb-scan.timer lip-update.timer lip-maker >/dev/null 2>&1
systemctl restart paper-maker
systemctl start rewards-scan.timer arb-scan.timer lip-update.timer
systemctl restart lip-maker || true
