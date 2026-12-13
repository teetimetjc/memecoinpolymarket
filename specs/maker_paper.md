# Maker paper test, spec maker-v1 (frozen 2026-12-13, before any data was collected)

**Paper only.** `paper_maker.py` places no orders and holds no Kalshi key.

## Why
`results/kalshi_review_2026-12.md`: on non-crypto 15-minute markets the favourite (midpoint 70-90c)
beat the midpoint by +1.2 to +2.8c in Jul-Sep, Oct and Nov, but buying at the ask lost ~1c after
the spread and fee. A resting bid avoids the spread. Quotes cannot show whether such bids fill
fairly or mostly before losses, so this test measures it forward.

## Rule (constants in paper_maker.py)
- Series: WTI, Brent, natural gas, gold, silver, copper, platinum, palladium, EUR/USD, GBP/USD,
  USD/JPY, AUD/USD, USD/CAD 15-minute markets.
- The first time a market is seen 9 to 3 minutes before close, read its live book. If the
  favourite's midpoint is in [0.70, 0.90), record a bid for 5 contracts at the favourite's best bid.
  One bid per market, held to close, never placed later than T-3.
- Fill (headline rule `fill_queue`): after placement and before close, takers sold our side
  through our price, or sold more contracts AT our price than were resting ahead of us plus our 5.
  `fill_through` (certain) and `fill_touch` (optimistic) are logged as bounds.
- P&L per filled contract: won - bid - 0.0175 x bid x (1 - bid) (conservative maker fee).

## Pass / fail, decided once, after 21 days or 1,500 `fill_queue` fills, whichever is later
PASS only if all hold:
1. `fill_queue`: mean maker P&L > +1.0c per contract, and the 95% interval lower bound > 0.
2. `fill_through` mean > 0.
3. Positive in both halves of the period, split by date.
Otherwise FAIL: stop, no parameter changes under this spec. A changed rule is a new spec,
committed before its own new data.
