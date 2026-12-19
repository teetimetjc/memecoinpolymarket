"""Pick markets for lip_maker from a fresh scan plus the scan history in the sheet's Rewards Log.

A market is a candidate only if, right now: both sides reach the target, the 7-day price history is
calm, the spread is tight, both reference prices are 0.10-0.90, the market closes in > 30 days.
Then it is ranked by the MEDIAN estimated $/day per $100 over the last 24 h of logged scans (so one
lucky snapshot doesn't win), and shown next to the current value.

    python rewards_scan.py --budget 15 --out scan.csv && python pick.py scan.csv
"""
import csv
import json
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone

import requests

SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"


def f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def log_history():
    from google.auth.transport.requests import Request
    from google.oauth2 import service_account
    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]),
        scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
    creds.refresh(Request())
    rng = requests.utils.quote("'Rewards Log'!A:M", safe="")
    r = requests.get(f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}/values/{rng}",
                     headers={"Authorization": f"Bearer {creds.token}"}, timeout=120)
    r.raise_for_status()
    vals = r.json().get("values", [])
    head = vals[0]
    cut = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    hist, scans = {}, set()
    for row in vals[1:]:
        d = dict(zip(head, row))
        if d.get("scanned_utc", "") < cut:
            continue
        scans.add(d["scanned_utc"])
        hist.setdefault(d["ticker"], []).append(f(d.get("est_usd_per_day_per_100"), 0.0))
    return hist, len(scans)


def main():
    rows = list(csv.DictReader(open(sys.argv[1])))
    try:
        hist, nscans = log_history()
    except Exception as e:
        print("could not read Rewards Log:", repr(e)[:200])
        hist, nscans = {}, 0
    print(f"fresh scan: {len(rows)} markets; Rewards Log scans in last 24h: {nscans}")
    cands = []
    for r in rows:
        yr, nr, sp = f(r["yes_ref"]), f(r["no_ref"]), f(r["spread"])
        if not (r["both_sides_reach_target"] == "1" and r.get("calm") == "1" and sp is not None and sp <= 0.03
                and yr and nr and 0.10 <= yr <= 0.90 and 0.10 <= nr <= 0.90
                and f(r["days_to_market_close"], 0) > 30):
            continue
        h = hist.get(r["ticker"], [])
        # scans where it was absent from the top 200 count as 0
        h = h + [0.0] * max(0, nscans - len(h))
        med = statistics.median(h) if h else 0.0
        cands.append((med, r, len(hist.get(r["ticker"], []))))
    cands.sort(key=lambda x: -(x[0] if nscans else f(x[1]["est_usd_per_day_per_100"], 0)))
    cols = ["ticker", "reward_day_usd", "yes_ref", "no_ref", "spread", "yes_qual_size", "no_qual_size",
            "est_usd_per_day_per_100", "range_7d", "max_hourly_move", "days_to_market_close", "program_end_utc"]
    print("\nmedian24h | in_top200 | " + " | ".join(cols) + " | title")
    for med, r, seen in cands[:30]:
        print(f"{med:.2f} | {seen}/{nscans} | " + " | ".join(str(r[c]) for c in cols), "|", r["title"][:50], r["sub"][:25])
    loose(rows, hist, nscans)
    payout_view(rows)


def payout_view(rows):
    """What a market would pay THIS program week with the scan's --budget, vs Kalshi's $1 floor."""
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        if r["both_sides_reach_target"] != "1" or not r.get("program_end_utc"):
            continue
        left = (datetime.strptime(r["program_end_utc"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc) - now).total_seconds() / 86400
        per_day = f(r["est_usd_per_day"], 0) or 0
        if left <= 0 or per_day <= 0:
            continue
        out.append((per_day * left, left, per_day, r))
    out.sort(key=lambda x: -x[0])
    print("\nPAYOUT THIS WEEK (budget from scan), top 30 calm-ish: proj$ | days left | $/day | ...")
    n = 0
    for proj, left, per_day, r in out:
        rng = f(r.get("range_7d"))
        if rng is None or rng > 0.15 or f(r["spread"], 1) > 0.04 or f(r["days_to_market_close"], 0) < 7:
            continue
        print(f"{proj:6.2f} | {left:4.1f}d | {per_day:5.2f} | {r['ticker']} | ${r['reward_day_usd']}/d | refs {r['yes_ref']}/{r['no_ref']} | "
              f"spr {r['spread']} | rng7d {r.get('range_7d')} | maxhr {r.get('max_hourly_move')} | close {r['days_to_market_close']}d | "
              f"prog end {r['program_end_utc']} | {r['title'][:45]} {r['sub'][:20]}")
        n += 1
        if n >= 30:
            break


def loose(rows, hist, nscans):
    """Top markets by 24h median with the reasons each one fails the strict filter."""
    out = []
    for r in rows:
        if r["both_sides_reach_target"] != "1":
            continue
        h = hist.get(r["ticker"], [])
        med = statistics.median(h + [0.0] * max(0, nscans - len(h))) if nscans else f(r["est_usd_per_day_per_100"], 0)
        why = []
        if r.get("calm") != "1":
            why.append(f"not calm (range {r.get('range_7d')}, max hr {r.get('max_hourly_move')})")
        sp = f(r["spread"])
        if sp is None or sp > 0.03:
            why.append(f"spread {r['spread']}")
        yr, nr = f(r["yes_ref"]), f(r["no_ref"])
        if not (yr and nr and 0.10 <= yr <= 0.90 and 0.10 <= nr <= 0.90):
            why.append(f"refs {r['yes_ref']}/{r['no_ref']}")
        if f(r["days_to_market_close"], 0) <= 30:
            why.append(f"closes in {r['days_to_market_close']}d")
        out.append((med, len(h), r, "; ".join(why) or "OK"))
    out.sort(key=lambda x: -x[0])
    print("\nLOOSE: top 40 by 24h median (both sides at target), with why each fails")
    for med, seen, r, why in out[:40]:
        print(f"{med:.2f} | {seen}/{nscans} | {r['ticker']} | ${r['reward_day_usd']}/d | refs {r['yes_ref']}/{r['no_ref']} | "
              f"spr {r['spread']} | close {r['days_to_market_close']}d | prog end {r['program_end_utc']} | {why} | {r['title'][:45]} {r['sub'][:20]}")


if __name__ == "__main__":
    main()
# rerun 2026-12-16
# rerun 2026-12-18T1549
