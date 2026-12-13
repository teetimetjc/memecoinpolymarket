"""Read-only dump of every tab of the "Meme Coin - Kalshi" sheet to gzip CSVs.

Runs in GitHub Actions (sheet_dump.yml), where the service-account secret lives.
Scope is spreadsheets.readonly: this script cannot change the sheet.
"""
import csv
import gzip
import json
import os
import sys

import requests
from google.auth.transport.requests import Request
from google.oauth2 import service_account

SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"
API = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}"


def main(out):
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    creds.refresh(Request())
    h = {"Authorization": f"Bearer {creds.token}"}
    meta = requests.get(API, params={"fields": "sheets.properties"}, headers=h, timeout=120)
    meta.raise_for_status()
    os.makedirs(out, exist_ok=True)
    for s in meta.json()["sheets"]:
        p = s["properties"]
        tab = p["title"]
        rng = requests.utils.quote(f"'{tab}'", safe="")
        r = requests.get(f"{API}/values/{rng}", headers=h, timeout=300)
        r.raise_for_status()
        rows = r.json().get("values", [])
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in tab)
        with gzip.open(f"{out}/{safe}.csv.gz", "wt", newline="") as f:
            csv.writer(f).writerows(rows)
        print(f"== {tab}: {max(len(rows) - 1, 0)} rows", flush=True)
        for row in rows[:3]:
            print("   ", row[:40], flush=True)
        if len(rows) > 3:
            print("   last:", rows[-1][:40], flush=True)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "kalshi_sheet")
