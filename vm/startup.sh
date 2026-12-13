#!/bin/bash
# Google Cloud VM startup script for the Kalshi paper maker test (specs/maker_paper.md).
# Runs as root on every boot: installs/updates the code and (re)starts the bot as a service.
# The bot reads only Kalshi's public API and writes only to the sheet; it places no orders.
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
sudo -u bot /home/bot/venv/bin/pip install -q requests google-auth
sudo -u bot mkdir -p /home/bot/data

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
systemctl daemon-reload
systemctl enable paper-maker >/dev/null
systemctl restart paper-maker
