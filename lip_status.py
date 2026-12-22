"""Read-only: print the bot's LIP Health tab and the last log lines from the sheet."""
import json
import os

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account

SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"
creds = service_account.Credentials.from_service_account_info(
    json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
    scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
creds.refresh(Request())
H = {"Authorization": f"Bearer {creds.token}"}
API = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}/values/"


def get(rng):
    r = requests.get(API + requests.utils.quote(rng, safe=""), headers=H, timeout=60)
    r.raise_for_status()
    return r.json().get("values", [])


print("== LIP Control:", get("'LIP Control'!A1:B2"))
print("== LIP Health")
for row in get("'LIP Health'!A1:P20"):
    print(" | ".join(row))
log = get("'LIP Log'!A:E")
print(f"== LIP Log (last 40 of {len(log)})")
for row in [r for r in log if len(r) > 3 and r[3] not in ("canceled-all", "balances")][-40:]:
    print(" | ".join(row))

try:
    arb = get("'Arb Log'!A:M")
    scans = [r for r in arb if len(r) > 1 and r[1] == "scan"]
    rows = [r for r in arb if len(r) > 1 and r[1].startswith("all-")]
    print(f"== Arb Log: {len(scans)} scans; last: {scans[-1] if scans else '-'}")
    for r in rows[-10:]:
        print(" | ".join(r))
except Exception as e:
    print("== Arb Log: not yet", repr(e)[:80])
picks = [r for r in log if len(r) > 3 and r[3] in ("auto-pick", "program-ended", "exit", "fund", "order-error")]
print(f"== picks/exits/errors (last 15)")
for r in picks[-15:]:
    print(" | ".join(r)[:300])
stops = [r for r in log if len(r) > 4 and ("loss limit" in r[4] or "swung" in r[4] or r[3] in ("exit", "exit-error"))]
print("== loss-limit / volatility events (last 12)")
for r in stops[-12:]:
    print(" | ".join(r)[:300])
