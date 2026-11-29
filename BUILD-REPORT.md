# Build report — btc-race-24h-20261130-0200

## Diagnosis

The race is 24 hours on 1-minute cbBTC bars, $1,000 paper, long only, fills
at the next bar's open, 4 bps fee + 2 bps slippage + price impact, at least
**1 trade** on the race window (not 20, as in the 4-hour race), max drawdown
25%, ranked by net PnL, top 50 paid. The dev gate is a net PnL above $0 on
the published dev window (1,440 bars, 28–29 Nov 2026 21:48 UTC). The dev
window is near-flat overall (+15.4 bps over 24 h) but more volatile than
the 4-hour race's (+104 bps trend, 5.66 bps 1-minute std vs 6.84 here, 348
flat bars vs 430).

The 4-hour bot, run as-is on this kit's harness, scores **−$0.07, 48
trades** — it FAILS the gate here. Its parameters do not transfer, so the
strategy was re-measured and re-tuned on this window (Python backtester
with the exact fill model, validated against grade-local: the backtest
reads ~$0.2–0.4 high and one trade high — float-vs-integer fill rounding).

Conditional returns measured on this window (and the 4-hour window):

- Dip reversion: after a close 20+ bps below EMA(10), the next 5 bars
  return +8 to +31 bps on average (n is small, ~25 bars per window, so
  this edge is real but rare).
- Momentum continuation: after a 30-bar rise of 40–50 bps, the next 30
  bars return +26/+33 bps; 50–60 bps: +13/+13; 60–100: +16/+27; above
  100 bps: −10/−8 (exhaustion — the move reverses).
- A trend filter (block dip-buys while the 30-bar return is below −50/−100
  bps) was tested and REJECTED: it cuts the winners — dips bought during
  downtrends still revert on this data. A "last bar up" requirement was
  also tested and rejected (costs money on both windows).
- A trade-forcing filler was NOT re-tested: the race needs only 1 trade,
  and the bot makes 16–18 per window anyway.

## Strategy

- **Mean-reversion ladder**: EMA(10); three $200 legs at 40 / 50 / 60 bps
  below it; take-profits +45 / +55 / +65 bps from the decision close; exit
  on the close crossing back above the EMA, on a −40 bps stop, or after 30
  bars. In practice the legs exit on the EMA cross — the take-profit, stop
  and max hold almost never bind.
- **Momentum leg**: one $200 leg when the 30-bar return is in (40, 100]
  bps, held exactly 60 bars (was 30 in the 4-hour bot — the longer hold
  earns roughly twice as much), no stop, no EMA exit.
- **Size**: $200 legs, $800 max position (was $120/$480). PnL scales
  almost linearly with size here (impact at $200 is ~3 bps) while max DD
  stays under 0.3%. A $200 leg stays above the $100 minimum a partial
  sell must be worth even after its −40 bps stop, so no leg can get stuck
  unsellable.
- **Slippage cap**: 150 bps (largest 1-minute move in either dev window
  is ~102 bps).

## Results

| Check | Net PnL | Trades | Max DD |
|---|---:|---:|---:|
| Python backtest, NEW dev window | +$4.16 | 18 | 0.17% |
| Python backtest, OLD (4h) dev window | +$2.22 | 16 | 0.28% |
| `grade-local --driver process`, NEW window (real harness) | **+$3.73** | **17** | **0.17%** |

Win rate 71.4% on the real harness; per-hour blocks mostly positive
(−$0.45 worst hour). Two executions reproduce byte-identical action logs
(L1 reproduced: true). The dev gate passes with a wide margin.

## Robustness

19 parameter perturbations, all positive on BOTH dev windows:

| Perturbation | NEW | OLD |
|---|---:|---:|
| dev 35/45/55 | +$4.16 | +$2.22 |
| dev 45/55/65 | +$4.11 | +$1.73 |
| TP 35/45/55 or 55/65/75 | +$4.16 | +$2.22 |
| stop 30 / 60 / 100 | +$4.16 | +$2.22 |
| MR hold 20 / 45 | +$4.16 | +$2.22 |
| mom rise 35 | +$3.56 | +$1.99 |
| mom rise 45 | +$3.26 | +$2.88 |
| mom max 80 / 150 | +$4.16 | +$2.22 |
| mom hold 45 | +$3.17 | +$1.37 |
| mom hold 75 | +$3.37 | +$3.24 |
| EMA 8 | +$3.10 | +$1.17 |
| EMA 12 | +$4.02 | +$2.22 |
| leg $150 / $180 / $220 | +$3.32–4.46 | +$1.86–2.33 |

The dead parameters (TP, stop, MR hold, mom max) are flat — the live
knobs are dip depth, mom rise, mom hold, EMA span and leg size. One
knife-edge is documented, not hidden: the mom-rise threshold MUST stay at
40 — at 30 the OLD window goes negative (−$0.25) and at 50/60 both windows
go negative, because 50 skips the best (40–50) continuation bucket and
enters later in the move. Caveat: the two dev windows overlap ~76%, so
the cross-window check is partial, not independent; the race window is a
third, unseen 24 hours.

## Why it wins

Most entries will be plain trend bots that lose on the dev window and fail
the gate (the house EMA-cross loses −$91 on the 4-hour window). This bot
only trades the two measured edges — deep-dip reversion and moderate-rise
continuation — and sizes them so the cost stays below the edge. On the
race window it trades when the market moves (16–18 trades per 24 h in the
dev windows) and sits out dead-flat stretches rather than churning away
its edge.
