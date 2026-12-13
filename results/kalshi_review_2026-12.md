# Kalshi review, 2026-12-13

Data: full dump of the "Meme Coin - Kalshi" sheet (`data` branch, `kalshi_sheet/`), 149,244 settled
15-minute markets, 2026-07-19 to 2026-11-24, quotes at T-14/12/9/6/3/1, plus the live bot's Scorecard.
Periods: A = Jul 19 - Sep 30, B = Oct, C = Nov 1 - 24. Taker fee 0.07 p(1-p) per contract.

## Live bot (Scorecard), YES 90-96c at T-9
798 bets, Oct 7 - Nov 9: win 91.35% vs break-even 91.97%, P&L -$55.51 on $3,740 staked (-1.5%).
XRP alone -$52. Halted; balance $75.28.

## Taker scan (buy at the ask)
Every series x T x side x 5c bucket with enough data (319 cells): 6 positive in all three periods,
fewer than chance would give. No cell is positive across all series. Buying at the ask does not pay.

## Favourite bias vs the midpoint (favourite = side priced 70-90c)
- Crypto: +1 to +2c vs mid in Jul-Sep at T-6..12, gone from October (-0.5 to -0.8c). This is why
  the live bot stopped winning.
- Non-crypto (commodities, FX, rates): +1.2 to +2.8c vs mid in all three periods at T-3/6/9.
  But spreads are 2.5-4c, so the taker result is -0.6 to -1.8c per contract. Only resting limit
  orders (maker) could capture it; fills cannot be backtested from quotes, so it needs a small
  live test. Natural gas looked positive as a taker in Oct/Nov but was negative Jul-Sep: noise.

## Other tabs
- NBA/NFL vs sportsbooks: Kalshi ask beat the devigged sharp price on 0.4% / 0.9% of snapshots,
  median -2.5 pts. Nothing there.
- Pump.fun graduates bought at graduation: median token worth 0.16x at the last check,
  66% lost more than half. Nothing there.
