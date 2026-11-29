# BTC Race Bot — dip + momentum ladder (24-hour race)

[![make.fun · btc-race-24h-20261130-0200](https://make.fun/badge/btc-race-24h-20261130-0200.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![rank](https://make.fun/badge/btc-race-24h-20261130-0200/emasinves0-commits/btc-race-24h-20261130-0200/rank.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)
[![reward](https://make.fun/badge/btc-race-24h-20261130-0200/emasinves0-commits/btc-race-24h-20261130-0200/reward.svg)](https://make.fun/bounty/btc-race-24h-20261130-0200?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261130-0200)

A trading bot for the `btc-race-24h-20261130-0200` bounty: it trades Coinbase
Wrapped BTC (cbBTC) against USDC on 1-minute bars, starting from $1,000 of
paper money, long only, no leverage, no shorts. The race runs 24 hours live
after the deadline; the dev gate is a net PnL above $0 on the published
1,440-bar dev window, and the race window needs at least 1 trade with a max
drawdown of 25% or less.

## Strategy

Adapted from the 4-hour race bot (same ladder shape), re-tuned on this
bounty's own dev window. The 4-hour bot's parameters do NOT transfer: as-is
they score −$0.07 on this window. Two conditional edges survive the
round-trip cost (~26 bps), both measured on the published dev window:

1. **Mean reversion of the dip.** When the close sits 40–60 bps below its
   10-bar EMA, the next 5 bars return +6 to +31 bps on average. The bot
   buys three $200 legs at 40 / 50 / 60 bps below the EMA, with
   take-profits of +45 / +55 / +65 bps. In practice the legs almost never
   reach their take-profit: they exit when the close crosses back above
   the EMA, so the take-profit, the −40 bps stop and the 30-bar max hold
   are nearly dead code — the live rule is "buy a deep dip, sell at the
   EMA cross".
2. **Momentum continuation, in a band.** After a 30-bar rise of 40–100 bps
   the next 30 bars return +26/+33 bps (40–50 bucket) and +13/+13 (50–60)
   on both dev windows — but −10/−8 bps after a rise above 100 bps
   (exhaustion), so entries above 100 bps are skipped. The bot buys one
   $200 leg and holds it exactly 60 bars. A threshold of 50 instead of 40
   loses money on both windows: it skips the best (40–50) bucket and
   enters later in the move.

Legs are $200, at most $800 of position (four legs). A $200 leg stays
above the $100 minimum a partial sell must be worth even after its −40 bps
stop, so no leg can ever get stuck unsellable.

Trend filters were tried and rejected: blocking dip-buys while the 30-bar
trend falls cuts the winners (dips during downtrends still revert here),
and a "last bar up" requirement costs money too.

## Results

Local grade on the published dev window (`grade-local --driver process`,
real harness):

- **Net PnL: +$3.73** (dev gate: above $0, so the entry races)
- **Trades: 17**, max drawdown **0.17%**, win rate **71.4%**
- Two executions reproduce byte-identical action logs (L1 reproduced).

Backtest (exact fill model: fills at the next bar's open, 4 bps fee,
2 bps slippage, constant-product impact against the open's depth): net PnL
+$4.16, 18 trades, max drawdown 0.17%. Cross-check on the 4-hour race's
dev window: +$2.22, 16 trades, max drawdown 0.28% (the two windows overlap
~76%, so this is a partial robustness test, not an independent one). All 19
parameter perturbations tested stayed positive on both windows (worst:
+$1.17 on the older window at EMA 8).

## Files

- `main.ts` — the bot (Node 22, standard library only; the wire shim is
  vendored byte-identical under `vendor/`).
- `backtest.py` + `grid.py` — the fill-model backtester and the strategy
  replica used for the grid search.
- `BUILD-REPORT.md` — diagnosis, backtest, and grading detail.
- `LICENSE` — MIT.

## Run

```sh
node main.ts   # speaks agent-fun/bars-replay/v1 on stdin/stdout
```
