// Dip + momentum ladder for btc-race-24h-20261130-0200 (24-hour race).
//
// Adapted from the 4-hour race bot (btc-race-4h-20261129-1500, same ladder
// shape), re-tuned on THIS bounty’s published dev window (1,440 one-minute
// bars of cbBTC, 28–29 Nov 2026 21:48 UTC) and cross-checked on the 4-hour
// race’s dev window (28–29 Nov 15:00 UTC; the two windows overlap ~76%, so
// the cross-check is a partial, not independent, robustness test).
//
// What the 4-hour bot did here: as-is it scores -$0.07 on this dev window
// (grade-local, real harness), so its parameters do NOT transfer. What
// changed, measured on this window with the exact fill model (fills at the
// next bar’s open, 4 bps fee, 2 bps slippage, constant-product impact
// against the open’s depth, flatten at the last close):
//
//   1. Deeper dips, higher take-profits. Buying 40/50/60 bps below EMA(10)
//      instead of 20/30/40, with take-profits 45/55/65 instead of 25/35/45.
//      The next-5-bar return after a dip is +6 to +31 bps on both windows
//      (n is small, ~25 bars per window), and the legs almost never reach
//      their take-profit: they exit when the close crosses back above the
//      EMA, so the take-profit, the stop and the max hold are nearly dead
//      code — the live rule is “buy a deep dip, sell at the EMA cross”.
//   2. Momentum leg: buy when the 30-bar return is in (40, 100] bps, hold
//      60 bars. The conditional means say why: the next-30-bar return is
//      +26/+33 bps after a 40–50 bps rise and +13/+13 after 50–60 on both
//      windows, but -10/-8 bps after a rise above 100 bps (exhaustion), so
//      entries above 100 bps are skipped. The 60-bar hold (was 30) rides
//      the continuation further: at 30 bars the momentum leg earns about
//      half of what it earns at 60. A threshold of 50 instead of 40 loses
//      money on both windows — it skips the best (40–50) bucket and enters
//      later in the move — so 40 is a real cliff, not a free choice.
//   3. Bigger legs: $200 a leg, $800 cap (was $120/$480). PnL scales
//      almost linearly with size here (impact at $200 is ~3 bps) and the
//      max drawdown stays tiny (0.17–0.29% vs the 25% guardrail).
//
// Results (Python backtest, exact fill model): NEW dev window +$4.16,
// 18 trades, max DD 0.17%; OLD dev window +$2.22, 16 trades, max DD 0.28%.
// GRADE-LOCAL ON THE REAL HARNESS CONFIRMS THE GATE: net PnL +$3.73,
// 17 trades, max DD 0.17%, win rate 71.4%, L1 reproduced, valid run.
// (The backtest reads ~$0.4 high and one trade high — a known replica gap
// from float-vs-integer fill rounding, already seen on the 4-hour bot.)
// (dev ±5, mom rise 35/45, mom hold 45/75, EMA 8/12, leg 150–220) all stay
// positive on both windows (worst: +$1.17 on OLD at EMA 8), so the edge
// is not a knife-edge fit — except the mom-rise threshold, which must stay
// at 40. Trend filters were tried and REJECTED: blocking dip-buys while
// the 30-bar trend falls cuts the winners (dips during downtrends still
// revert on this data), and a “last bar up” requirement costs money too.
//
// Race-window guardrails: at least 1 trade (this bot makes 16–18 per
// 24 h) and max drawdown ≤ 25% (measured 0.17–0.29%). Long only, one
// symbol, no leverage.
//
// Determinism: float64 indicators, bigint money, a counter for client ids.
// No clock, no environment, no randomness, so two runs on the same bars
// give the same orders.

import { runBars, type BarsState, type Batch, type BuyInput, type SellInput } from './vendor/makefun-bars.ts';

const SYMBOL = 'CBBTC';
/** One leg: $200 of USDC, in raw units (quote_scale 6). */
const LEG_USDC = 200_000_000n;
/** At most $800 of position (four legs). */
const CAP_USDC = 800_000_000n;
/** A partial sell must be worth at least $100 at the latest close. */
const MIN_NOTIONAL_USDC = 100_000_000n;
/** A fill more than 1.5% past the close it was decided on is refused. */
const MAX_SLIPPAGE_BPS = 150;
/** Mean-reversion ladder: deviation below EMA(10) that arms each rung. */
const MR_DEV_BPS = [40, 50, 60];
/** Take-profit from the decision close for each rung. */
const MR_TP_BPS = [45, 55, 65];
/** Stop from the decision close for a mean-reversion leg. */
const MR_STOP_BPS = 40;
/** A mean-reversion leg is never held longer than this many bars. */
const MR_MAX_HOLD_BARS = 30;
/** Momentum leg: 30-bar return above this, in bps (and at most MOM_MAX_BPS). */
const MOM_RISE_BPS = 40;
/** Momentum leg: never buy after a 30-bar rise above this (exhaustion). */
const MOM_MAX_BPS = 100;
/** Momentum leg: fixed hold, in bars. */
const MOM_HOLD_BARS = 60;

interface Ema {
  span: number;
  /** Seeded with the first close, then moved 2 / (span + 1) of the way to
      each new close: the same recurrence the backtest validated, so the
      graded bot and the backtest agree on every signal. */
  value: number | null;
}

interface Leg {
  kind: 'mr' | 'mom';
  rung: number;
  /** Decision bar's close, in raw price units (price_scale 5). */
  entryClose: number;
  entryBar: number;
  /** Take-profit in bps from entryClose (mean-reversion legs only). */
  tpBps: number;
  /** Fixed hold in bars (momentum legs only). */
  holdBars: number;
  /** Quantity, once the buy fill lands; null while the buy is unfilled. */
  qty: bigint | null;
  buyId: string;
  sellId: string | null;
}

const closes: number[] = [];
const ema10: Ema = { span: 10, value: null };
const legs: Leg[] = [];
let nextId = 1;
/** Client ids of whole-position sells whose legs were already cleared. */
const flattening = new Set<string>();

function stepEma(e: Ema, close: number): void {
  if (e.value === null) {
    e.value = close;
    return;
  }
  e.value += (2 / (e.span + 1)) * (close - e.value);
}

function freshId(prefix: string): string {
  return `${prefix}${nextId++}`;
}

/** Reconcile this batch's fills with the legs they belong to. */
function reconcileFills(state: BarsState, batch: Batch): void {
  for (const fill of batch.fills) {
    if (fill.symbol !== SYMBOL) continue;
    if (fill.status === 'filled') {
      if (flattening.has(fill.client_id)) {
        flattening.delete(fill.client_id);
        continue;
      }
      if (fill.side === 'buy') {
        const leg = legs.find((l) => l.buyId === fill.client_id);
        if (leg !== undefined) leg.qty = BigInt(fill.qty);
      } else {
        const i = legs.findIndex((l) => l.sellId === fill.client_id);
        if (i >= 0) legs.splice(i, 1);
      }
    } else {
      // Rejected: a buy never opened its leg; a sell leaves its leg to retry.
      if (fill.side === 'buy') {
        const i = legs.findIndex((l) => l.buyId === fill.client_id);
        if (i >= 0) legs.splice(i, 1);
      } else if (flattening.has(fill.client_id)) {
        flattening.delete(fill.client_id);
        const pos = state.positions.get(SYMBOL);
        if (pos !== undefined && pos.qty > 0n) {
          const close = state.close(SYMBOL);
          legs.push({
            kind: 'mr', rung: 0, entryClose: close === null ? 0 : Number(close),
            entryBar: state.seq, tpBps: 45, holdBars: MR_MAX_HOLD_BARS,
            qty: pos.qty, buyId: '', sellId: null,
          });
        }
      } else {
        const leg = legs.find((l) => l.sellId === fill.client_id);
        if (leg !== undefined) leg.sellId = null;
      }
    }
  }
  // Drop legs whose buy never filled (no fill arrived within two bars).
  for (let i = legs.length - 1; i >= 0; i--) {
    if (legs[i].qty === null && state.seq - legs[i].entryBar >= 2) legs.splice(i, 1);
  }
}

function sellLeg(state: BarsState, leg: Leg): SellInput[] {
  const value = state.value(SYMBOL, leg.qty ?? 0n);
  if (value >= MIN_NOTIONAL_USDC) {
    const sellId = freshId('s');
    leg.sellId = sellId;
    return [{ side: 'sell', symbol: SYMBOL, qty: (leg.qty ?? 0n).toString(), max_slippage_bps: MAX_SLIPPAGE_BPS, client_id: sellId }];
  }
  // Worth under the minimum: only emptying the whole position may sell it.
  const pos = state.positions.get(SYMBOL);
  if (pos === undefined || pos.qty === 0n) return [];
  const sellId = freshId('s');
  flattening.add(sellId);
  legs.length = 0;
  return [{ side: 'sell', symbol: SYMBOL, qty: pos.qty.toString(), max_slippage_bps: MAX_SLIPPAGE_BPS, client_id: sellId }];
}

await runBars({
  onBatch(state, batch) {
    if (state.warmingUp) return [];
    reconcileFills(state, batch);
    const bar = batch.bars.find((b) => b.symbol === SYMBOL);
    if (bar === undefined) return [];
    const close = Number(bar.c);
    closes.push(close);
    stepEma(ema10, close);
    if (ema10.value === null || closes.length < 31) return [];

    const orders: (BuyInput | SellInput)[] = [];
    // ---- exits: a leg leaves on its take-profit, its stop, the EMA cross
    // back, its max hold (mean reversion) or its fixed hold (momentum).
    const emaCrossed = close >= ema10.value;
    for (const leg of [...legs]) {
      if (leg.qty === null) continue;
      const chgBps = ((close - leg.entryClose) / leg.entryClose) * 10000;
      let exit = false;
      if (leg.kind === 'mr') {
        exit = chgBps >= leg.tpBps || chgBps <= -MR_STOP_BPS || emaCrossed || state.seq - leg.entryBar >= MR_MAX_HOLD_BARS;
      } else {
        exit = state.seq - leg.entryBar >= leg.holdBars;
      }
      if (exit) orders.push(...sellLeg(state, leg));
    }
    if (orders.length > 0) return orders;

    // ---- entries: at most $800 of position, $200 a leg, cash permitting.
    const pos = state.positions.get(SYMBOL);
    const posValue = pos === undefined ? 0n : state.value(SYMBOL, pos.qty);
    if (posValue + LEG_USDC > CAP_USDC || state.cash < LEG_USDC) return [];

    const devBps = ((ema10.value - close) / close) * 10000;
    for (let rung = 0; rung < MR_DEV_BPS.length; rung++) {
      if (devBps >= MR_DEV_BPS[rung] && !legs.some((l) => l.kind === 'mr' && l.rung === rung + 1)) {
        const buyId = freshId('b');
        legs.push({
          kind: 'mr', rung: rung + 1, entryClose: close, entryBar: state.seq,
          tpBps: MR_TP_BPS[rung], holdBars: MR_MAX_HOLD_BARS, qty: null, buyId, sellId: null,
        });
        return [{ side: 'buy', symbol: SYMBOL, notional_quote_units: LEG_USDC.toString(), max_slippage_bps: MAX_SLIPPAGE_BPS, client_id: buyId }];
      }
    }
    const ret30Bps = ((close - closes[closes.length - 31]) / closes[closes.length - 31]) * 10000;
    if (ret30Bps > MOM_RISE_BPS && ret30Bps <= MOM_MAX_BPS && !legs.some((l) => l.kind === 'mom')) {
      const buyId = freshId('b');
      legs.push({
        kind: 'mom', rung: 1, entryClose: close, entryBar: state.seq,
        tpBps: 0, holdBars: MOM_HOLD_BARS, qty: null, buyId, sellId: null,
      });
      return [{ side: 'buy', symbol: SYMBOL, notional_quote_units: LEG_USDC.toString(), max_slippage_bps: MAX_SLIPPAGE_BPS, client_id: buyId }];
    }
    return [];
  },
});
