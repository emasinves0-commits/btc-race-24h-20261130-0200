#!/usr/bin/env python3
"""Backtester for btc-race-24h-20261130-0200, mirroring sim/bars/engine.ts fill math.

Prices raw int (price_scale 5), qty raw int (qty_scale 8), USDC raw (quote_scale 6).
buy:  spend = N*(10000-4)/10000; price = open*(10000+2)/10000 * (1+spend/D);
      qty = spend / price  (in units, via raw scales)
sell: price = open*(10000-2)/10000 / (1+value/D); proceeds = gross*(10000-4)/10000
max_slippage: fill price vs latest close (decision bar close), default cap 150 bps.
Final flatten at last close vs c_depth. Equity marked at latest close (no costs).
"""
import gzip, json, math, statistics

KIT = "/home/hatch/workspace/makefun/btc-race-24h-20261130-0200-kit/btc-race-24h-20261130-0200-kit/btc-race-24h-20261130-0200-kit"
FEE_BPS = 4
SLIP_BPS = 2
MAX_SLIP_BPS = 150
START_CASH = 1_000_000_000  # raw USDC = $1000


def load_bars():
    bars = [json.loads(l) for l in gzip.open(f"{KIT}/dataset/bars/CBBTC.ndjson.gz", 'rt')]
    return bars


class Sim:
    def __init__(self, bars, max_slip_bps=MAX_SLIP_BPS):
        self.bars = bars
        self.max_slip = max_slip_bps
        self.cash = START_CASH
        self.qty = 0  # raw qty units (1e8 per BTC)
        self.trades = 0
        self.buys = 0
        self.sells = 0
        self.rejected = 0
        self.equity_curve = []
        self.fill_bars = []  # (bar index, side) of each fill, incl. final flatten
        self.peak = START_CASH
        self.max_dd = 0.0
        self.pnl = 0.0

    def _buy_fill(self, notional, fill_bar, ref_close):
        D = int(fill_bar['o_depth'][0])
        spend = notional * (10000 - FEE_BPS) // 10000
        M = 1.0 + spend / D
        price = int(fill_bar['o']) * (10000 + SLIP_BPS) / 10000 * M
        # max slippage vs latest close
        if price > ref_close * (1 + self.max_slip / 10000):
            self.rejected += 1
            return 0
        qty = int(spend * 10_000_000 / price)  # spend*1e7/price
        if qty <= 0:
            self.rejected += 1
            return 0
        self.cash -= notional
        self.qty += qty
        self.trades += 1
        self.buys += 1
        self.fill_bars.append((self._cur_bar, 'buy'))
        return qty

    def _sell_fill(self, qty, fill_bar, ref_close):
        D = int(fill_bar['o_depth'][0])
        op = int(fill_bar['o'])
        value = qty * op / 10_000_000  # raw USDC at open
        M = 1.0 + value / D
        price = max(1.0, op * (10000 - SLIP_BPS) / 10000 / M)
        if price < ref_close * (1 - self.max_slip / 10000):
            self.rejected += 1
            return 0
        gross = qty * price / 10_000_000
        proceeds = int(gross * (10000 - FEE_BPS) // 10000)
        self.cash += proceeds
        self.qty -= qty
        self.trades += 1
        self.sells += 1
        self.fill_bars.append((self._cur_bar, 'sell'))
        return proceeds

    def equity(self, close_raw):
        return self.cash + self.qty * close_raw / 10_000_000

    def run(self, decide):
        """decide(i, closes, sim) -> list of ('buy', notional_raw) / ('sell', qty_raw) decided on bar i.
        Fills at bar i+1 open. Orders on last bar are rejected (after_end)."""
        bars = self.bars
        closes = [int(b['c']) for b in bars]
        n = len(bars)
        pending = []
        for i in range(n):
            self._cur_bar = i
            # apply fills decided on bar i-1, at bar i open
            if pending:
                for side, amt in pending:
                    if side == 'buy':
                        self._buy_fill(amt, bars[i], closes[i - 1])
                    else:
                        self._sell_fill(amt, bars[i], closes[i - 1])
                pending = []
            if i == n - 1:
                break
            orders = decide(i, closes, self) or []
            # cash check for buys (spend <= cash at decision)
            for side, amt in orders:
                if side == 'buy' and amt > self.cash:
                    self.rejected += 1
                    continue
                if side == 'sell' and amt > self.qty:
                    self.rejected += 1
                    continue
                pending.append((side, amt))
            eq = self.equity(closes[i])
            self.equity_curve.append(eq)
            if eq > self.peak:
                self.peak = eq
            dd = (self.peak - eq) / self.peak
            if dd > self.max_dd:
                self.max_dd = dd
        # final flatten at last close vs c_depth
        if self.qty > 0:
            D = int(bars[-1]['c_depth'][0])
            op = int(bars[-1]['c'])
            value = self.qty * op / 10_000_000
            M = 1.0 + value / D
            price = max(1.0, op * (10000 - SLIP_BPS) / 10000 / M)
            gross = self.qty * price / 10_000_000
            proceeds = int(gross * (10000 - FEE_BPS) // 10000)
            self.cash += proceeds
            self.qty = 0
            self.trades += 1
            self.sells += 1
            self.fill_bars.append((n - 1, 'sell-flatten'))
        self.pnl = (self.cash - START_CASH) / 1e6
        return self

    def block_report(self, block=240):
        """PnL per block of `block` bars, using equity curve (approx: cash+qty at close)."""
        out = []
        eq = self.equity_curve
        prev = START_CASH
        for i in range(0, len(eq), block):
            blk = eq[i:i + block]
            if not blk:
                break
            out.append((blk[-1] - prev) / 1e6)
            prev = blk[-1]
        return out


def ema(series, period):
    k = 2 / (period + 1)
    out = []
    e = series[0]
    for v in series:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def sma(series, period):
    out = [None] * len(series)
    s = 0.0
    for i, v in enumerate(series):
        s += v
        if i >= period:
            s -= series[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def stdev(series, period):
    out = [None] * len(series)
    for i in range(period - 1, len(series)):
        w = series[i - period + 1:i + 1]
        out[i] = statistics.pstdev(w)
    return out


def rsi(closes, period=14):
    out = [None] * len(closes)
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
        if i >= period:
            ag = sum(gains[-period:]) / period
            al = sum(losses[-period:]) / period
            rs = ag / al if al > 0 else 100.0
            out[i] = 100 - 100 / (1 + rs)
    return out


if __name__ == '__main__':
    bars = load_bars()
    closes = [int(b['c']) / 1e5 for b in bars]
    rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
    # lag autocorrelations
    for lag in (1, 2, 3, 5, 10):
        a = rets[:-lag]
        b = rets[lag:]
        ma, mb = statistics.mean(a), statistics.mean(b)
        cov = sum((x - ma) * (y - mb) for x, y in zip(a, b)) / len(a)
        ac = cov / (statistics.pstdev(a) * statistics.pstdev(b))
        print(f"lag-{lag} autocorr of 1m returns: {ac:+.3f}")
    # after a big move, next-minute mean reversion?
    big_up = [rets[i + 1] for i in range(len(rets) - 1) if rets[i] > 0.001]
    big_dn = [rets[i + 1] for i in range(len(rets) - 1) if rets[i] < -0.001]
    print(f"after +10bps minute: next mean {statistics.mean(big_up)*1e4:+.2f} bps (n={len(big_up)})")
    print(f"after -10bps minute: next mean {statistics.mean(big_dn)*1e4:+.2f} bps (n={len(big_dn)})")
    # flat-bar runs
    runs, cur = [], 1
    for i in range(1, len(bars)):
        if bars[i]['o'] == bars[i - 1]['c'] and bars[i]['c'] == bars[i]['o']:
            cur += 1
        else:
            runs.append(cur)
            cur = 1
    print(f"flat-run length: mean {statistics.mean(runs):.1f}, max {max(runs)}")
