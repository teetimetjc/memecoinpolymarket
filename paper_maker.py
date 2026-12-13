"""Paper test of resting limit orders on Kalshi 15-minute favourites. NO REAL ORDERS.

Spec: specs/maker_paper.md. Uses only Kalshi's public endpoints (no API key, no account).

For every market of the chosen series, the first time it is seen inside the entry window
(T-9 to T-3 minutes before close) the bot reads the live order book. If the favourite's
midpoint is in the band, it records an imaginary bid on the favourite at the favourite's
current best bid. After close it reads Kalshi's public trades for that market and decides
whether the bid would have filled, under three rules (see FILL RULES), then waits for the
result and logs one row per paper order to the sheet tab "Maker Paper" and a local CSV.

    python paper_maker.py                     # run forever (the VM service)
    python paper_maker.py --minutes 25 --series KXBTC15M,KXETH15M --no-sheet   # quick test
"""
import argparse
import csv
import json
import os
import signal
import sys
import time
from datetime import datetime, timezone

import requests

HOST = "https://api.elections.kalshi.com/trade-api/v2"
SHEET = "1PjtaTxSW1AKZ4rAUeIoHSfrV8Imh6WV_XM9uErXunQc"  # "Meme Coin - Kalshi"
TAB, HEALTH_TAB = "Maker Paper", "Maker Health"

# Frozen in specs/maker_paper.md. A change is a new spec version.
SPEC = "maker-v1"
SERIES = ("KXWTI15M", "KXBRENT15M", "KXNATGAS15M", "KXGOLD15M", "KXSILVER15M", "KXCOPPER15M",
          "KXPLATINUM15M", "KXPALLADIUM15M", "KXEURUSD15M", "KXGBPUSD15M", "KXUSDJPY15M",
          "KXAUDUSD15M", "KXUSDCAD15M")
WIN_LO, WIN_HI = 180, 540        # place when 3..9 minutes are left
BAND_LO, BAND_HI = 0.70, 0.90    # favourite midpoint
CONTRACTS = 5                    # paper size
MAKER_FEE = 0.0175               # per contract x p(1-p); conservative, many markets charge makers 0
TAKER_FEE = 0.07

COLS = ["spec", "ticker", "series", "close_utc", "placed_utc", "secs_left", "side", "bid", "ask",
        "mid", "spread", "queue_ahead", "contracts", "vol_through", "vol_at", "fill_through",
        "fill_queue", "fill_touch", "result", "won", "maker_pnl_c", "taker_pnl_c", "logged_utc"]

S = requests.Session()
S.headers["User-Agent"] = "paper-maker/1"


def now():
    return time.time()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def log(*a):
    print(iso(now()), *a, flush=True)


def kget(path, params=None, tries=4):
    delay = 1.0
    for i in range(tries):
        try:
            r = S.get(HOST + path, params=params, timeout=20)
            if r.status_code == 200:
                return r.json()
            if r.status_code not in (429, 500, 502, 503, 504):
                log("kalshi", path, r.status_code, r.text[:200])
                return None
        except requests.RequestException as e:
            if i == tries - 1:
                log("kalshi", path, repr(e)[:200])
        time.sleep(delay)
        delay *= 2
    return None


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- market data

def open_markets(series):
    d = kget("/markets", {"series_ticker": series, "status": "open", "limit": 200})
    return (d or {}).get("markets", [])


def book(ticker):
    """Best YES bid and best NO bid with their sizes, from the live order book."""
    d = kget(f"/markets/{ticker}/orderbook")
    ob = (d or {}).get("orderbook_fp") or {}
    out = {}
    for side in ("yes", "no"):
        levels = [(f(p), f(q)) for p, q in ob.get(f"{side}_dollars") or []]
        levels = [(p, q) for p, q in levels if p is not None and q]
        out[side] = max(levels) if levels else (None, 0.0)
    return out


def trades(ticker, t0, t1):
    out, cursor = [], None
    while True:
        p = {"ticker": ticker, "min_ts": int(t0), "max_ts": int(t1) + 1, "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        d = kget("/markets/trades", p)
        if d is None:
            return None
        out += d.get("trades", [])
        cursor = d.get("cursor")
        if not cursor:
            return out


def result_of(ticker):
    d = kget(f"/markets/{ticker}")
    m = (d or {}).get("market") or {}
    r = str(m.get("result") or "").lower()
    return r if r in ("yes", "no") else None


# ---------------------------------------------------------------- the rules

def place(m, t):
    """Decide a paper bid for market m, or None. Reads the live book (listings can lag)."""
    b = book(m["ticker"])
    yb, ybq = b["yes"]
    nb, nbq = b["no"]
    if yb is None or nb is None:
        log(f"skip {m['ticker']}: one side of the book is empty")
        return None
    ya = round(1 - nb, 4)
    if ya <= yb:
        log(f"skip {m['ticker']}: crossed or locked book")
        return None
    mid = (yb + ya) / 2
    if mid >= 0.5:
        side, fav_mid, bid, ask, q = "yes", mid, yb, ya, ybq
    else:
        side, fav_mid, bid, ask, q = "no", 1 - mid, nb, round(1 - yb, 4), nbq
    if not (BAND_LO <= fav_mid < BAND_HI):
        log(f"skip {m['ticker']}: favourite mid {fav_mid:.3f} outside band")
        return None
    close = parse_ts(m["close_time"])
    return {"spec": SPEC, "ticker": m["ticker"], "series": m.get("series_ticker") or m["ticker"].split("-")[0],
            "close": close, "placed": t, "secs_left": round(close - t), "side": side,
            "bid": bid, "ask": ask, "mid": round(fav_mid, 4), "spread": round(ask - bid, 4),
            "queue_ahead": q, "contracts": CONTRACTS}


# FILL RULES, for a resting bid on `side` at price b, using trades after placement and
# before close in which a taker SOLD our side (taker_outcome_side is the other side):
#   through: some trade printed strictly better than b for the seller-taker (price < b).
#            Certain fill: the price traded through our level.
#   queue:   through, or contracts traded AT b exceed the size resting ahead of us at
#            placement plus our own size. The headline rule.
#   touch:   any such trade at b or better. Optimistic upper bound.
def judge_fill(o, tr):
    b, side = o["bid"], o["side"]
    other = "no" if side == "yes" else "yes"
    through = at = 0.0
    for x in tr:
        ts = parse_ts(x["created_time"])
        if not (o["placed"] <= ts < o["close"]):
            continue
        taker = str(x.get("taker_outcome_side") or x.get("taker_side") or "").lower()
        if taker != other:
            continue
        price = f(x.get(f"{side}_price_dollars"))
        n = f(x.get("count_fp")) or f(x.get("count")) or 0.0
        if price is None:
            continue
        if price < b - 1e-9:
            through += n
        elif abs(price - b) < 1e-9:
            at += n
    return {"vol_through": through, "vol_at": at,
            "fill_through": int(through > 0),
            "fill_queue": int(through > 0 or at > o["queue_ahead"] + o["contracts"]),
            "fill_touch": int(through + at > 0)}


def pnl_c(won, price, rate):
    return round(100 * (won - price - rate * price * (1 - price)), 3)


# ---------------------------------------------------------------- output

class Sheet:
    def __init__(self, enabled):
        self.ok = False
        if not enabled:
            return
        try:
            import google.auth
            from google.auth.transport.requests import Request
            scopes = ["https://www.googleapis.com/auth/spreadsheets"]
            raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
            if raw:
                from google.oauth2 import service_account
                self.creds = service_account.Credentials.from_service_account_info(json.loads(raw), scopes=scopes)
            else:  # on the VM: the VM's own service account
                self.creds, _ = google.auth.default(scopes=scopes)
            self.Request = Request
            self._ensure_tabs()
            self.ok = True
            log("sheet: ready")
        except Exception as e:
            log("sheet: DISABLED,", repr(e)[:300])

    def _h(self):
        if not self.creds.valid:
            self.creds.refresh(self.Request())
        return {"Authorization": f"Bearer {self.creds.token}"}

    def _api(self, method, path, **kw):
        r = requests.request(method, f"https://sheets.googleapis.com/v4/spreadsheets/{SHEET}{path}",
                             headers=self._h(), timeout=60, **kw)
        r.raise_for_status()
        return r.json()

    def _ensure_tabs(self):
        have = {s["properties"]["title"] for s in self._api("GET", "", params={"fields": "sheets.properties.title"})["sheets"]}
        for tab in (TAB, HEALTH_TAB):
            if tab not in have:
                self._api("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": tab}}}]})
                if tab == TAB:
                    self.append([COLS])

    def append(self, rows, tab=None):
        tab = tab or TAB
        rng = requests.utils.quote(f"'{tab}'!A1", safe="")
        self._api("POST", f"/values/{rng}:append", params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                  json={"values": rows})

    def put(self, rows, tab=None):
        tab = tab or HEALTH_TAB
        rng = requests.utils.quote(f"'{tab}'!A1", safe="")
        self._api("PUT", f"/values/{rng}", params={"valueInputOption": "RAW"}, json={"values": rows})


def summary(rows):
    out = [["Updated UTC", iso(now()), ""], ["Spec", SPEC, "specs/maker_paper.md"],
           ["Rule", "orders", "fills", "fill rate", "avg maker P&L c/contract", "95% +/- c", "win rate"]]
    for rule in ("fill_queue", "fill_through", "fill_touch"):
        x = [r for r in rows if int(r[rule]) == 1]
        n = len(x)
        if n:
            v = [float(r["maker_pnl_c"]) for r in x]
            m = sum(v) / n
            sd = (sum((a - m) ** 2 for a in v) / max(n - 1, 1)) ** 0.5
            out.append([rule, len(rows), n, round(n / len(rows), 3), round(m, 3),
                        round(1.96 * sd / n ** 0.5, 3), round(sum(int(r["won"]) for r in x) / n, 4)])
        else:
            out.append([rule, len(rows), 0, 0, "", "", ""])
    if rows:
        t = [float(r["taker_pnl_c"]) for r in rows]
        out.append(["taker at ask (comparison)", len(rows), len(rows), 1, round(sum(t) / len(t), 3), "", ""])
    return out


# ---------------------------------------------------------------- main loop

def main():
    global TAB, HEALTH_TAB
    ap = argparse.ArgumentParser()
    ap.add_argument("--series", default=",".join(SERIES))
    ap.add_argument("--minutes", type=float, default=0, help="stop after this long (0 = forever)")
    ap.add_argument("--state", default="maker_state.json")
    ap.add_argument("--csv", default="maker_paper.csv")
    ap.add_argument("--no-sheet", action="store_true")
    ap.add_argument("--poll", type=float, default=20)
    ap.add_argument("--tab", default=TAB, help="sheet tab for results (tests use a separate one)")
    a = ap.parse_args()
    if a.tab != TAB:
        TAB, HEALTH_TAB = a.tab, a.tab + " Health"
    series = [s for s in a.series.split(",") if s]

    st = {"seen": {}, "open": {}}
    if os.path.exists(a.state):
        st = json.load(open(a.state))
    done_rows = list(csv.DictReader(open(a.csv))) if os.path.exists(a.csv) else []
    sheet = Sheet(not a.no_sheet)

    def save():
        tmp = a.state + ".tmp"
        json.dump(st, open(tmp, "w"))
        os.replace(tmp, a.state)

    stop = {"now": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    t_end = now() + a.minutes * 60 if a.minutes else None
    last_list = last_beat = 0.0
    listed = []
    log(f"start: {SPEC}, {len(series)} series, {len(st['open'])} open paper orders from state")

    while not stop["now"] and (t_end is None or now() < t_end):
        t = now()
        # 1. place: list each series every minute, then read books for markets entering the window
        if t - last_list > 60:
            listed = [m for s in series for m in open_markets(s)]
            last_list = t
        for m in listed:
            tk = m["ticker"]
            if tk in st["seen"] or not m.get("close_time"):
                continue
            left = parse_ts(m["close_time"]) - t
            if WIN_LO <= left <= WIN_HI:
                o = place(m, t)
                st["seen"][tk] = round(t)
                if o:
                    st["open"][tk] = o
                    log(f"PAPER BID {tk} {o['side']} @ {o['bid']:.3f} (ask {o['ask']:.3f}, mid {o['mid']:.3f}, ahead {o['queue_ahead']:.0f}, {o['secs_left']}s left)")
            elif left < WIN_LO:
                st["seen"][tk] = round(t)  # entered too late to place; never place late
        # 2. resolve: after close, judge fills from trades, then wait for the result
        for tk, o in list(st["open"].items()):
            if t < o["close"] + 60:
                continue
            if "fill" not in o:
                tr = trades(tk, o["placed"], o["close"])
                if tr is None:
                    continue
                o["fill"] = judge_fill(o, tr)
            res = result_of(tk)
            if res is None:
                if t > o["close"] + 6 * 3600:
                    log(f"no result after 6h, dropping {tk}")
                    del st["open"][tk]
                continue
            won = int(res == o["side"])
            row = {**{k: o[k] for k in ("spec", "ticker", "series", "secs_left", "side", "bid", "ask", "mid",
                                         "spread", "queue_ahead", "contracts")},
                   **o["fill"], "close_utc": iso(o["close"]), "placed_utc": iso(o["placed"]),
                   "result": res, "won": won, "maker_pnl_c": pnl_c(won, o["bid"], MAKER_FEE),
                   "taker_pnl_c": pnl_c(won, o["ask"], TAKER_FEE), "logged_utc": iso(t)}
            new = not os.path.exists(a.csv)
            with open(a.csv, "a", newline="") as fh:
                w = csv.DictWriter(fh, COLS)
                if new:
                    w.writeheader()
                w.writerow(row)
            done_rows.append({k: str(v) for k, v in row.items()})
            if sheet.ok:
                try:
                    sheet.append([[row[c] for c in COLS]])
                except Exception as e:
                    log("sheet append failed (row is in the CSV):", repr(e)[:200])
            log(f"RESOLVED {tk} {o['side']}@{o['bid']:.3f} result={res} fill q/t/t="
                f"{row['fill_queue']}/{row['fill_through']}/{row['fill_touch']} maker {row['maker_pnl_c']}c")
            del st["open"][tk]
        # forget old 'seen' entries
        st["seen"] = {k: v for k, v in st["seen"].items() if t - v < 3 * 3600}
        save()
        # 3. heartbeat
        if t - last_beat > 600:
            last_beat = t
            s = summary(done_rows)
            s.insert(1, ["Open paper orders", len(st["open"]), ""])
            log("heartbeat:", json.dumps(s[3:]))
            if sheet.ok:
                try:
                    sheet.put(s)
                except Exception as e:
                    log("sheet heartbeat failed:", repr(e)[:200])
        time.sleep(a.poll)
    save()
    log("stopped;", json.dumps(summary(done_rows)[2:]))


if __name__ == "__main__":
    sys.exit(main())
