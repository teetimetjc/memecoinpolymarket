"""Read-only scan of Kalshi's liquidity incentive programs, ranked for a SMALL account.

Public endpoints only (no key, no orders). For every market with an active liquidity program:
  1. read the live order book,
  2. score it with Kalshi's published rules (Liquidity Incentive Program help page):
     - per side (YES bids, NO bids), walk down from the best bid; the Reference Price is the first
       level where cumulative size reaches Target/5; orders that help reach the Target qualify;
       raw score = size x DF^(ticks below the Reference Price) (1.0 at or better than it);
     - a snapshot counts only if BOTH sides reach the Target;
     - your snapshot score = your share of the YES side + your share of the NO side (max 2.0 total),
     - reward = your share of all scores x period reward x share of snapshots that counted,
  3. estimate what an order of `--budget` dollars split across both sides, resting AT the
     Reference Price (full credit, usually behind the front of the queue), would earn.

One snapshot is a rough estimate: the book changes every second.

    python rewards_scan.py --budget 70 --out rewards_scan.csv [--sheet]
"""
import argparse
import csv
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests

HOST = "https://api.elections.kalshi.com/trade-api/v2"
SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"  # "Meme Coin - Kalshi"
TAB = "Rewards Scan"
LOG_TAB = "Rewards Log"
S = requests.Session()
S.headers["User-Agent"] = "rewards-scan/1"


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
    return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()


def programs():
    out, cursor = [], None
    while True:
        p = {"status": "active", "type": "liquidity", "limit": 10000}
        if cursor:
            p["cursor"] = cursor
        d = get("/incentive_programs", p)
        if not d:
            return out
        out += d.get("incentive_programs", [])
        cursor = d.get("next_cursor")
        if not cursor:
            return out


def markets(tickers):
    out = {}
    for i in range(0, len(tickers), 100):
        d = get("/markets", {"tickers": ",".join(tickers[i:i + 100])})
        for m in (d or {}).get("markets", []):
            out[m["ticker"]] = m
    return out


def books(tickers):
    out = {}
    chunks = [tickers[i:i + 100] for i in range(0, len(tickers), 100)]

    def one(chunk):
        d = get("/markets/orderbooks", [("tickers", t) for t in chunk])
        return (d or {}).get("orderbooks", [])

    with ThreadPoolExecutor(4) as pool:
        for res in pool.map(one, chunks):
            for ob in res:
                out[ob["ticker"]] = ob.get("orderbook_fp") or {}
    missing = [t for t in tickers if t not in out]
    for t in missing:  # fallback, one at a time
        d = get(f"/markets/{t}/orderbook")
        out[t] = (d or {}).get("orderbook_fp") or {}
    return out


def history(rows, n_top, days=7):
    """Hourly candles for the top rows: how jumpy has the price been? Adds columns in place."""
    end = int(time.time())
    start = end - days * 86400

    def one(r):
        series = r["series"] or r["ticker"].split("-")[0]
        d = get(f"/series/{series}/markets/{r['ticker']}/candlesticks",
                {"start_ts": start, "end_ts": end, "period_interval": 60})
        mids, vol = [], 0.0
        for c in (d or {}).get("candlesticks", []):
            b, a = f(c["yes_bid"].get("close_dollars")), f(c["yes_ask"].get("close_dollars"))
            if b is not None and a is not None and a > b:
                mids.append((b + a) / 2)
            vol += f(c.get("volume_fp"), 0) or 0
        moves = [abs(y - x) for x, y in zip(mids, mids[1:])]
        return {"hours_of_history": len(mids),
                "max_hourly_move": round(max(moves), 3) if moves else "",
                "hours_moved_5c_plus": sum(m >= 0.05 for m in moves) if moves else "",
                "range_7d": round(max(mids) - min(mids), 3) if mids else "",
                "volume_7d": round(vol)}

    top = rows[:n_top]
    with ThreadPoolExecutor(4) as pool:
        for r, h in zip(top, pool.map(one, top)):
            r.update(h)
            calm = (h["hours_of_history"] >= 24 and h["max_hourly_move"] != "" and h["max_hourly_move"] <= 0.05
                    and h["hours_moved_5c_plus"] == 0 and h["range_7d"] <= 0.15)
            r["calm"] = int(calm)
    for r in rows[n_top:]:
        r.update({"hours_of_history": "", "max_hourly_move": "", "hours_moved_5c_plus": "",
                  "range_7d": "", "volume_7d": "", "calm": ""})


def tick_of(m):
    steps = [f(r.get("step")) for r in m.get("price_ranges") or [] if f(r.get("step"))]
    return min(steps) if steps else 0.01


def side_score(levels, target, df, tick):
    """levels: [(price, size)] bids on one side. Returns (reached, ref_price, qualifying raw score,
    best bid, contracts ahead of the reference price)."""
    lv = sorted(((p, q) for p, q in levels if q > 0), reverse=True)
    if not lv:
        return False, None, 0.0, None, 0.0
    cum, ref = 0.0, None
    for p, q in lv:
        cum += q
        if ref is None and cum >= target / 5:
            ref = p
    if cum < target or ref is None:
        return False, ref, 0.0, lv[0][0], 0.0
    raw, cum, ahead = 0.0, 0.0, 0.0
    for p, q in lv:
        if cum >= target:
            break
        ticks = max(0, round((ref - p) / tick))
        raw += q * (df ** ticks)
        if p > ref + 1e-9:
            ahead += q
        cum += q
    return True, ref, raw, lv[0][0], ahead


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=70, help="dollars tied up across both sides")
    ap.add_argument("--out", default="rewards_scan.csv")
    ap.add_argument("--sheet", action="store_true")
    ap.add_argument("--history-top", type=int, default=150, help="read 7-day price history for this many top markets")
    ap.add_argument("--log-dir", default="", help="also save a timestamped gzip copy of every scan here")
    a = ap.parse_args()
    now = time.time()

    progs = programs()
    print(f"active liquidity programs: {len(progs)}", flush=True)
    by = {}
    for x in progs:
        tk = x.get("market_ticker")
        st, en = ts(x["start_date"]), ts(x["end_date"])
        if not tk or en <= now:
            continue
        usd = (x.get("period_reward") or 0) / 10000
        days = max((en - st) / 86400, 1 / 24)
        e = by.setdefault(tk, {"daily": 0.0, "left": 0.0, "end": en, "target": None, "df": None,
                               "cap": None, "series": x.get("series_ticker", ""), "n": 0})
        e["daily"] += usd / days
        e["left"] += usd * (en - max(now, st)) / (en - st)
        e["end"] = min(e["end"], en)
        e["n"] += 1
        tgt, dfb = f(x.get("target_size_fp")), x.get("discount_factor_bps")
        if tgt and (e["target"] is None or tgt > e["target"]):
            e["target"] = tgt
        if dfb is not None:
            e["df"] = dfb / 10000 if e["df"] is None else min(e["df"], dfb / 10000)
        if x.get("max_reward_per_account"):
            e["cap"] = x["max_reward_per_account"] / 10000
    tickers = sorted(by)
    print(f"markets with a live program: {len(tickers)}", flush=True)
    mk = markets(tickers)
    ob = books(tickers)

    rows = []
    for tk in tickers:
        e, m, b = by[tk], mk.get(tk, {}), ob.get(tk, {})
        if not e["target"]:
            continue
        df = e["df"] if e["df"] is not None else 1.0
        tick = tick_of(m)
        yes = [(f(p, 0), f(q, 0)) for p, q in b.get("yes_dollars") or []]
        no = [(f(p, 0), f(q, 0)) for p, q in b.get("no_dollars") or []]
        ry, refy, rawy, besty, aheady = side_score(yes, e["target"], df, tick)
        rn, refn, rawn, bestn, aheadn = side_score(no, e["target"], df, tick)
        both = ry and rn
        # you: N contracts at each side's reference price (full credit)
        py = refy if refy is not None else (besty or 0)
        pn = refn if refn is not None else (bestn or 0)
        pair = py + pn
        n = int(a.budget // pair) if pair > 0 else 0
        share = 0.0
        if both and n > 0:
            share = 0.5 * (n / (rawy + n) + n / (rawn + n))
        est_day = share * e["daily"]
        if e["cap"]:
            est_day = min(est_day, e["cap"] / max((e["end"] - now) / 86400, 1))
        spread = (1 - bestn - besty) if (besty is not None and bestn is not None) else None
        prev = f(m.get("previous_yes_bid_dollars"))
        move = abs(besty - prev) if (besty is not None and prev is not None) else None
        close = m.get("close_time")
        rows.append({
            "ticker": tk, "series": e["series"], "title": (m.get("title") or "")[:80],
            "sub": (m.get("yes_sub_title") or "")[:40], "status": m.get("status", ""),
            "reward_day_usd": round(e["daily"], 2), "reward_left_usd": round(e["left"], 2),
            "program_end_utc": datetime.fromtimestamp(e["end"], timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "target": e["target"], "discount": df, "both_sides_reach_target": int(both),
            "yes_best_bid": besty, "no_best_bid": bestn, "spread": round(spread, 4) if spread is not None else "",
            "yes_ref": refy, "no_ref": refn, "yes_qual_size": round(rawy, 1), "no_qual_size": round(rawn, 1),
            "ahead_of_you_yes": aheady, "ahead_of_you_no": aheadn,
            "your_contracts_each_side": n, "your_capital_usd": round(n * pair, 2),
            "your_share": round(share, 4), "est_usd_per_day": round(est_day, 3),
            "est_usd_per_day_per_100": round(100 * est_day / (n * pair), 3) if n * pair > 0 else 0,
            "yes_bid_move_since_yesterday": round(move, 4) if move is not None else "",
            "volume_24h": m.get("volume_24h_fp", ""), "market_close_utc": (close or "")[:16].replace("T", " "),
            "days_to_market_close": round((ts(close) - now) / 86400, 1) if close else "",
        })
    rows.sort(key=lambda r: -r["est_usd_per_day_per_100"])
    history(rows, a.history_top)
    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M")
    for r in rows:
        r["scanned_utc"] = stamp
    if a.log_dir:
        import gzip
        os.makedirs(a.log_dir, exist_ok=True)
        with gzip.open(os.path.join(a.log_dir, f"scan_{stamp.replace(' ', 'T').replace(':', '')}.csv.gz"), "wt", newline="") as fh:
            w = csv.DictWriter(fh, list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    with open(a.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    ok = [r for r in rows if r["both_sides_reach_target"]]
    print(f"\nscored {len(rows)} markets; {len(ok)} have both sides at target right now")
    print(f"total reward/day on offer: ${sum(r['reward_day_usd'] for r in rows):,.0f}; "
          f"in markets currently counting: ${sum(r['reward_day_usd'] for r in ok):,.0f}")
    cols = ["ticker", "reward_day_usd", "spread", "yes_best_bid", "yes_ref", "no_ref", "yes_qual_size", "no_qual_size",
            "your_contracts_each_side", "est_usd_per_day", "est_usd_per_day_per_100",
            "max_hourly_move", "hours_moved_5c_plus", "range_7d", "volume_7d", "days_to_market_close"]
    for label, sel in (("TOP 40 by estimated $/day per $100 tied up (one snapshot)", rows[:40]),
                       ("CALM markets only (7-day history: no hourly move over 5c, range <= 15c)",
                        [r for r in rows if r.get("calm") == 1][:25])):
        print(f"\n{label}:")
        print(" | ".join(cols))
        for r in sel:
            print(" | ".join(str(r[c]) for c in cols), "|", r["title"][:55], r["sub"][:25])

    if a.sheet:
        from google.auth.transport.requests import Request
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        if os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON"):
            from google.oauth2 import service_account
            creds = service_account.Credentials.from_service_account_info(
                json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]), scopes=scopes)
        else:  # on the VM: the VM's own service account
            import google.auth
            creds, _ = google.auth.default(scopes=scopes)
        creds.refresh(Request())
        h = {"Authorization": f"Bearer {creds.token}"}
        api = f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}"
        have = {s["properties"]["title"] for s in requests.get(api, params={"fields": "sheets.properties.title"}, headers=h, timeout=60).json()["sheets"]}
        if TAB not in have:
            requests.post(api + ":batchUpdate", headers=h, timeout=60,
                          json={"requests": [{"addSheet": {"properties": {"title": TAB}}}]}).raise_for_status()
        rng = requests.utils.quote(f"'{TAB}'", safe="")
        requests.post(f"{api}/values/{rng}:clear", headers=h, timeout=60).raise_for_status()
        top = rows[:500]
        values = [[f"Scanned {datetime.fromtimestamp(now, timezone.utc):%Y-%m-%d %H:%M} UTC, budget ${a.budget:.0f}, one snapshot"],
                  list(top[0])] + [[r[k] for k in top[0]] for r in top]
        requests.put(f"{api}/values/{rng}!A1", params={"valueInputOption": "RAW"}, headers=h, timeout=120,
                     json={"values": values}).raise_for_status()
        print(f"\nsheet tab '{TAB}' updated with top {len(top)}")
        log_cols = ["scanned_utc", "ticker", "reward_day_usd", "both_sides_reach_target", "spread", "yes_best_bid",
                    "yes_qual_size", "no_qual_size", "your_share", "est_usd_per_day_per_100",
                    "max_hourly_move", "range_7d", "calm"]
        if LOG_TAB not in have:
            requests.post(api + ":batchUpdate", headers=h, timeout=60,
                          json={"requests": [{"addSheet": {"properties": {"title": LOG_TAB}}}]}).raise_for_status()
            first = [log_cols]
        else:
            first = []
        lr = requests.utils.quote(f"'{LOG_TAB}'!A1", safe="")
        requests.post(f"{api}/values/{lr}:append", params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                      headers=h, timeout=120,
                      json={"values": first + [[r.get(k, "") for k in log_cols] for r in rows[:200]]}).raise_for_status()
        print(f"appended top 200 to '{LOG_TAB}'")


if __name__ == "__main__":
    main()
