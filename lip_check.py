"""Read-only check of one market's liquidity program and order book (public endpoints, no key).

Answers: is the program live, how big is it, does the book reach the Target on both sides
(snapshots only pay when it does), and what share would N contracts at given prices get?

    python lip_check.py KXGTAONLINE-GTA6ONLINE-28 --yes 0.73 --no 0.24 --n 35
"""
import argparse
import json
from datetime import datetime, timezone

from rewards_scan import get, f, side_score, tick_of


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("ticker")
    ap.add_argument("--yes", type=float, help="your YES bid price")
    ap.add_argument("--no", type=float, help="your NO bid price")
    ap.add_argument("--n", type=float, default=35, help="your contracts per side (already in the book)")
    a = ap.parse_args()

    progs, cursor = [], None
    for status in ("active", "upcoming", "closed", "paid_out"):
        cursor = None
        while True:
            p = {"status": status, "type": "liquidity", "limit": 10000}
            if cursor:
                p["cursor"] = cursor
            d = get("/incentive_programs", p)
            if not d:
                break
            progs += [dict(x, _status=status) for x in d.get("incentive_programs", [])
                      if x.get("market_ticker") == a.ticker]
            cursor = d.get("next_cursor")
            if not cursor:
                break
    print(f"== programs for {a.ticker}: {len(progs)}")
    for x in sorted(progs, key=lambda x: x["start_date"]):
        print(f"  {x['_status']:9} {x['start_date'][:16]} -> {x['end_date'][:16]}  ${(x.get('period_reward') or 0)/10000:,.0f}  paid_out={x.get('paid_out')}")
    act = [x for x in progs if x["_status"] == "active"]
    if not act:
        print("NO ACTIVE PROGRAM")
        return
    x = max(act, key=lambda x: x.get("period_reward") or 0)
    st = datetime.fromisoformat(x["start_date"].replace("Z", "+00:00"))
    en = datetime.fromisoformat(x["end_date"].replace("Z", "+00:00"))
    days = max((en - st).total_seconds() / 86400, 1 / 24)
    usd = (x.get("period_reward") or 0) / 10000
    target, df = f(x.get("target_size_fp")), (x.get("discount_factor_bps") or 10000) / 10000
    print(f"program: ${usd:,.2f} over {days:.1f} days = ${usd / days:.2f}/day, target {target}, discount {df}")

    m = (get(f"/markets/{a.ticker}") or {}).get("market", {})
    tick = tick_of(m)
    ob = (get(f"/markets/{a.ticker}/orderbook") or {}).get("orderbook_fp") or {}
    yes = sorted(((f(p, 0), f(q, 0)) for p, q in ob.get("yes_dollars") or []), reverse=True)
    no = sorted(((f(p, 0), f(q, 0)) for p, q in ob.get("no_dollars") or []), reverse=True)
    print(f"\nstatus {m.get('status')}, tick {tick}")
    for name, lv in (("YES bids", yes), ("NO bids", no)):
        print(f"{name} (best first), total {sum(q for _, q in lv):,.0f}:")
        for p, q in lv[:15]:
            print(f"   {p:.2f}  {q:,.0f}")

    total = 0.0
    for name, lv, mine in (("YES", yes, a.yes), ("NO", no, a.no)):
        ok, ref, raw, best, ahead = side_score(lv, target, df, tick)
        cum = sum(q for _, q in lv)
        line = f"\n{name}: reaches target {ok} (book {cum:,.0f} vs target {target:,.0f}), ref {ref}, qualifying score {raw:,.1f}"
        if mine is not None and ref is not None:
            ticks = max(0, round((ref - mine) / tick))
            my = a.n * df ** ticks
            # only counts if your level is inside the first `target` contracts
            above = sum(q for p, q in lv if p > mine + 1e-9)
            inside = above < target
            share = my / raw if (raw and inside) else 0.0
            total += share
            line += f"\n   you: {a.n:.0f} @ {mine:.2f}, {ticks} tick(s) below ref -> score {my:.1f}, within target: {inside}, side share {share:.1%}"
        print(line)
    print(f"\nestimated share of pot (if both sides reach target): {total / 2:.1%}"
          f"  ->  about ${total / 2 * usd / days:.2f}/day")


if __name__ == "__main__":
    main()
