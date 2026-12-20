"""Read-only "bucket" arbitrage scanner for Kalshi.

In a mutually exclusive event (Kalshi: mutually_exclusive / MECNET) at most one market resolves YES.
  * NO on every bucket: at least n-1 of the NOs pay $1, so buying all n NOs for less than n-1
    (after fees) is a locked-in profit. Needs only mutual exclusivity.
  * YES on every bucket: exactly one pays $1 IF the buckets cover every outcome (exhaustive), so
    buying all n YESes for less than $1 (after fees) is a locked-in profit. Only counted when the
    strikes visibly cover everything; otherwise reported as "check".
Only the offers resting on the book right now are counted (best ask on every leg, its size), so a
hit is something that could actually be bought at that moment, not a hope that someone sells.

    python arb_scan.py [--sheet] [--min-profit 0.01]
"""
import argparse
import json
import math
import os
import time
from datetime import datetime, timezone

import requests

HOST = "https://api.elections.kalshi.com/trade-api/v2"
SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"
TAB = "Arb Log"
S = requests.Session()


def get(path, params=None, tries=5):
    delay = 1.0
    for _ in range(tries):
        try:
            r = S.get(HOST + path, params=params, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code not in (429, 500, 502, 503, 504):
                print("HTTP", r.status_code, path, r.text[:200], flush=True)
                return None
        except requests.RequestException:
            pass
        time.sleep(delay)
        delay *= 2
    return None


def f(x, d=None):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


def events(counter):
    """Yield mutually exclusive events page by page (never holds the whole list: the VM is small)."""
    cursor = None
    while True:
        p = {"status": "open", "with_nested_markets": "true", "limit": 100}
        if cursor:
            p["cursor"] = cursor
        d = get("/events", p)
        if not d:
            break
        cursor = d.get("cursor")
        page = d.get("events", [])
        counter[0] += len(page)
        for e in page:
            if e.get("mutually_exclusive"):
                counter[1] += 1
                yield e
        if not cursor:
            break


def exhaustive(ms):
    """True when the strikes visibly cover every outcome: one 'below', one 'above', contiguous ranges between."""
    lo = [m for m in ms if m.get("strike_type") in ("less", "less_or_equal")]
    hi = [m for m in ms if m.get("strike_type") in ("greater", "greater_or_equal")]
    mid = [m for m in ms if m.get("strike_type") == "between"]
    if len(lo) != 1 or len(hi) != 1 or len(lo) + len(hi) + len(mid) != len(ms):
        return False
    edges = [(None, f(lo[0].get("cap_strike")))] + sorted((f(m.get("floor_strike")), f(m.get("cap_strike"))) for m in mid) \
        + [(f(hi[0].get("floor_strike")), None)]
    for (_, a), (b, _) in zip(edges, edges[1:]):
        if a is None or b is None or b - a > 1 + 1e-9 or b < a - 1e-9:
            return False
    return True


def fee(price, count, rate):
    """Kalshi taker fee for one order: rate x C x P x (1-P), rounded up to the cent."""
    return math.ceil(round(rate * count * price * (1 - price) * 100, 6)) / 100


SERIES_FEE = {}


def fee_rate(ev):
    if ev.get("fee_multiplier_override") is not None:
        return 0.07 * max(1.0, f(ev["fee_multiplier_override"], 1.0))
    st = ev.get("series_ticker")
    if st not in SERIES_FEE:
        d = get(f"/series/{st}") or {}
        mult = f((d.get("series") or {}).get("fee_multiplier"), 1.0)
        SERIES_FEE[st] = 0.07 * max(1.0, mult or 1.0)     # conservative: never below the standard 7%
    return SERIES_FEE[st]


def legs(ms, side):
    """Best ask and its size for each market on `side` ('yes' or 'no'), from the live order book."""
    out = []
    for m in ms:
        d = get(f"/markets/{m['ticker']}/orderbook") or {}
        ob = d.get("orderbook_fp") or {}
        other = ob.get("no_dollars" if side == "yes" else "yes_dollars") or []
        if not other:
            return None
        bp, bq = max(((f(p, 0), f(q, 0)) for p, q in other), key=lambda x: x[0])
        out.append((round(1 - bp, 4), bq))      # buying YES = hitting the best NO bid, and vice versa
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sheet", action="store_true")
    ap.add_argument("--min-profit", type=float, default=0.0, help="report sets whose locked-in profit (after fees) beats this")
    ap.add_argument("--max-sets", type=int, default=100, help="cap the set count used for fees/profit")
    a = ap.parse_args()
    now = time.time()
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M")
    counter = [0, 0]
    hits, near, checked = [], [], 0
    for e in events(counter):
        ms = [m for m in e.get("markets") or [] if m.get("status") == "active"]
        if len(ms) < 2 or len(ms) != len(e.get("markets") or []):
            continue          # a bucket already closed/settled: skip the whole event
        n = len(ms)
        ex = exhaustive(ms)
        quick = {
            "yes": sum(f(m.get("yes_ask_dollars"), 1) or 1 for m in ms),
            "no": sum(f(m.get("no_ask_dollars"), 1) or 1 for m in ms),
        }
        for side, pay in (("no", n - 1), ("yes", 1)):
            if quick[side] >= pay:          # not even close before fees (top-of-book snapshot)
                continue
            checked += 1
            lg = legs(ms, side)
            if not lg:
                continue
            cost = sum(p for p, _ in lg)
            sets = int(min(min(q for _, q in lg), a.max_sets))
            if sets < 1:
                continue
            rate = fee_rate(e)
            fees = sum(fee(p, sets, rate) for p, _ in lg)
            profit = sets * (pay - cost) - fees
            close = max(ts(m.get("close_time")) or 0 for m in ms)
            row = {"scanned_utc": stamp, "kind": f"all-{side.upper()}", "event": e["event_ticker"], "n": n,
                   "cost_per_set": round(cost, 4), "pays_per_set": pay, "fees_total": round(fees, 2),
                   "sets_available": sets, "locked_profit": round(profit, 2),
                   "profit_per_set": round(profit / sets, 4),
                   "guaranteed": "yes" if (side == "no" or ex) else "check: buckets may not cover every outcome",
                   "days_to_close": round((close - now) / 86400, 1) if close else "",
                   "title": (e.get("title") or "")[:70]}
            if row["guaranteed"] != "yes":
                continue        # e.g. a candidate list without "someone else": every leg can lose
            if profit > a.min_profit:
                hits.append(row)
            elif pay - cost > 0:
                near.append(row)
    print(f"{stamp} UTC: {counter[0]} open events, {counter[1]} mutually exclusive", flush=True)
    print(f"checked {checked} candidate sets on the live book: {len(hits)} profitable after fees, "
          f"{len(near)} profitable only before fees", flush=True)
    cols = ["scanned_utc", "kind", "event", "n", "cost_per_set", "pays_per_set", "fees_total", "sets_available",
            "locked_profit", "profit_per_set", "guaranteed", "days_to_close", "title"]
    for label, rows in (("PROFIT AFTER FEES", hits), ("before fees only (fees ate it)", near)):
        print(f"\n{label}:")
        for r in sorted(rows, key=lambda r: -r["locked_profit"])[:30]:
            print(" | ".join(str(r[c]) for c in cols))
    if a.sheet:
        from google.auth.transport.requests import Request
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        if os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_info(
                json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]), scopes=scopes)
        else:
            import google.auth
            creds, _ = google.auth.default(scopes=scopes)
        creds.refresh(Request())
        h = {"Authorization": f"Bearer {creds.token}"}
        api = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}"
        have = {s["properties"]["title"] for s in requests.get(api, params={"fields": "sheets.properties.title"},
                                                                  headers=h, timeout=60).json()["sheets"]}
        first = []
        if TAB not in have:
            requests.post(api + ":batchUpdate", headers=h, timeout=60,
                          json={"requests": [{"addSheet": {"properties": {"title": TAB}}}]}).raise_for_status()
            first = [cols]
        # every scan leaves one summary line, plus one line per hit and near-miss
        summary = [stamp, "scan", f"{counter[1]} ME events", "", "", "", "", "", "", "", f"{len(hits)} hits / {len(near)} near", "", ""]
        body = [summary] + [[r[c] for c in cols] for r in hits + near]
        rng = requests.utils.quote(f"'{TAB}'!A1", safe="")
        requests.post(f"{api}/values/{rng}:append", params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                      headers=h, timeout=60, json={"values": first + body}).raise_for_status()
        print(f"appended {len(body)} rows to '{TAB}'")


if __name__ == "__main__":
    main()
