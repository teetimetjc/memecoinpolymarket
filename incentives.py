"""Read-only: list Kalshi's active and upcoming incentive programs (rewards for resting
orders or volume), and summarise them for the 15-minute series the paper maker watches.
Public endpoint, no key."""
import collections
import requests

HOST = "https://api.elections.kalshi.com/trade-api/v2"
WATCH = ("KXWTI15M", "KXBRENT15M", "KXNATGAS15M", "KXGOLD15M", "KXSILVER15M", "KXCOPPER15M",
         "KXPLATINUM15M", "KXPALLADIUM15M", "KXEURUSD15M", "KXGBPUSD15M", "KXUSDJPY15M",
         "KXAUDUSD15M", "KXUSDCAD15M", "KXBTC15M", "KXETH15M", "KXSOL15M", "KXXRP15M", "KXDOGE15M")


def programs(status):
    out, cursor = [], None
    while True:
        p = {"status": status, "limit": 1000}
        if cursor:
            p["cursor"] = cursor
        r = requests.get(HOST + "/incentive_programs", params=p, timeout=30)
        r.raise_for_status()
        d = r.json()
        out += d.get("incentive_programs", [])
        cursor = d.get("next_cursor")
        if not cursor:
            return out


for status in ("active", "upcoming"):
    ps = programs(status)
    print(f"== {status}: {len(ps)} programs")
    by = collections.defaultdict(lambda: [0, 0.0, set()])
    for x in ps:
        s = x.get("series_ticker") or str(x.get("market_ticker", "")).split("-")[0]
        b = by[(s, x.get("incentive_type"))]
        b[0] += 1
        b[1] += (x.get("period_reward") or 0) / 10000  # centi-cents -> dollars
        b[2].add(str(x.get("incentive_description", ""))[:90])
    top = sorted(by.items(), key=lambda kv: -kv[1][1])
    print("  top series by reward ($):")
    for (s, t), (n, usd, desc) in top[:25]:
        print(f"   {s:22s} {t:10s} programs={n:4d} reward=${usd:,.2f}  {sorted(desc)[:1]}")
    print("  watched 15m series:")
    for s in WATCH:
        hits = [(t, v) for (ss, t), v in by.items() if ss == s]
        print(f"   {s:16s}", ", ".join(f"{t}: {v[0]} programs ${v[1]:,.2f}" for t, v in hits) or "none")
    if ps:
        print("  sample:", {k: ps[0].get(k) for k in ("market_ticker", "series_ticker", "incentive_type",
                                                       "period_reward", "start_date", "end_date",
                                                       "target_size_fp", "discount_factor_bps")})
