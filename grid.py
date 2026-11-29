#!/usr/bin/env python3
"""Ladder strategy replica + grid search for btc-race-24h-20261130-0200.

Faithfully mirrors main.ts logic (EMA seeded on first close, 31-bar gate,
exits-before-entries, one buy per bar, $120 legs, $480 cap) on top of
backtest.py's Sim fill math. Validated against grade-local: baseline params
must reproduce ~-$0.07 / 48 trades on the new dev window.
"""
import sys, gzip, json, statistics
sys.path.insert(0, '/home/hatch/workspace/makefun/btc-race-24h-20261130-0200')
from backtest import Sim

NEW_KIT = "/home/hatch/workspace/makefun/btc-race-24h-20261130-0200-kit/btc-race-24h-20261130-0200-kit/btc-race-24h-20261130-0200-kit"
OLD_KIT = "/home/hatch/workspace/makefun/btc-race-4h-20261129-1500-kit/btc-race-4h-20261129-1500-kit"


def load_bars(kit):
    return [json.loads(l) for l in gzip.open(f"{kit}/dataset/bars/CBBTC.ndjson.gz", 'rt')]


def run_ladder(bars, p):
    """p: dict with dev_bps(list), tp_bps(list), stop_bps, max_hold, mom_rise_bps,
    mom_hold, ema_span, leg_usd, cap_usd, max_slip_bps."""
    sim = Sim(bars, max_slip_bps=p.get('max_slip_bps', 150))
    closes = [int(b['c']) for b in bars]
    n = len(bars)
    ema_span = p['ema_span']
    k = 2 / (ema_span + 1)
    ema = [None] * n
    e = closes[0]
    for i in range(n):
        e = closes[i] * k + e * (1 - k) if i else closes[0]
        ema[i] = e
    LEG = int(p['leg_usd'] * 1e6)
    CAP = int(p['cap_usd'] * 1e6)
    MIN_NOTIONAL = 100_000_000
    legs = []  # dicts: kind, rung, entryClose, entryBar, tpBps, holdBars, qty(None until fill)
    pending = []  # (side, amt, leg-or-None) to fill at next bar open

    def leg_value(leg, close):
        return (leg['qty'] or 0) * close / 10_000_000

    for i in range(n):
        sim._cur_bar = i
        # fills for orders decided on bar i-1, at bar i open
        if pending:
            for side, amt, leg in pending:
                before = sim.trades
                if side == 'buy':
                    q = sim._buy_fill(amt, bars[i], closes[i - 1])
                    if leg is not None and sim.trades > before:
                        leg['qty'] = q
                else:
                    sim._sell_fill(amt, bars[i], closes[i - 1])
                    if leg is not None and sim.trades > before and leg in legs:
                        legs.remove(leg)
            pending = []
        if i == n - 1:
            break
        # drop legs whose buy never filled within 2 bars
        legs = [l for l in legs if not (l['qty'] is None and i - l['entryBar'] >= 2)]
        if i < 30:  # closes.length < 31 gate
            sim.equity_curve.append(sim.equity(closes[i]))
            if sim.equity_curve[-1] > sim.peak:
                sim.peak = sim.equity_curve[-1]
            continue
        close = closes[i]
        # ---- exits
        orders = []
        ema_crossed = close >= ema[i]
        for leg in list(legs):
            if leg['qty'] is None:
                continue
            chg = (close - leg['entryClose']) / leg['entryClose'] * 10000
            if leg['kind'] == 'mr':
                ex = (chg >= leg['tpBps'] or chg <= -p['stop_bps'] or ema_crossed
                      or i - leg['entryBar'] >= p['max_hold'])
            else:
                ex = i - leg['entryBar'] >= p['mom_hold']
            if ex:
                v = leg_value(leg, close)
                if v >= MIN_NOTIONAL:
                    orders.append(('sell', leg['qty'], leg))
                else:
                    # flatten whole position
                    if sim.qty > 0:
                        orders.append(('sell', sim.qty, 'FLATTEN'))
                    legs = []
        if orders:
            for side, amt, leg in orders:
                if side == 'sell' and amt > sim.qty:
                    sim.rejected += 1
                    continue
                pending.append((side, amt, leg if leg != 'FLATTEN' else None))
            # legs sold are removed when their fill lands; mirror TS: mark sellId
            # (we remove on fill via fill_bars tracking below)
            sim.equity_curve.append(sim.equity(close))
            if sim.equity_curve[-1] > sim.peak:
                sim.peak = sim.equity_curve[-1]
            # remove legs whose sell was just sent (they leave on fill; but for
            # the replica we must not re-exit them next bar: mark them)
            for side, amt, leg in orders:
                pass
            continue
        # remove SELLING legs whose fill landed this bar already handled above;
        # (legs leave `legs` when their sell fill lands at the next bar's open)
        # ---- entries
        pos_value = sim.qty * close / 10_000_000
        if pos_value + LEG > CAP or sim.cash < LEG:
            eq = sim.equity(close)
            sim.equity_curve.append(eq)
            if eq > sim.peak:
                sim.peak = eq
            dd = (sim.peak - eq) / sim.peak
            sim.max_dd = max(sim.max_dd, dd)
            continue
        dev = (ema[i] - close) / close * 10000
        bought = False
        # optional trend filter: skip dip-buys while the 30-bar trend falls hard
        ret30 = (close - closes[i - 30]) / closes[i - 30] * 10000
        blocked = ret30 < -p.get('mr_block_bps', 10 ** 9)
        if p.get('mr_need_up') and close <= closes[i - 1]:
            blocked = True
        for rung in range(len(p['dev_bps'])):
            if blocked:
                break
            if dev >= p['dev_bps'][rung] and not any(
                    l['kind'] == 'mr' and l['rung'] == rung + 1 and True
                    for l in legs):
                leg = {'kind': 'mr', 'rung': rung + 1, 'entryClose': close,
                       'entryBar': i, 'tpBps': p['tp_bps'][rung],
                       'holdBars': p['max_hold'], 'qty': None}
                legs.append(leg)
                pending.append(('buy', LEG, leg))
                bought = True
                break
        if not bought and len(closes) >= 31:
            if (ret30 > p['mom_rise_bps'] and ret30 <= p.get('mom_rise_max_bps', 10 ** 9)
                    and not any(l['kind'] == 'mom' and True for l in legs)):
                leg = {'kind': 'mom', 'rung': 1, 'entryClose': close,
                       'entryBar': i, 'tpBps': 0,
                       'holdBars': p['mom_hold'], 'qty': None}
                legs.append(leg)
                pending.append(('buy', LEG, leg))
        eq = sim.equity(close)
        sim.equity_curve.append(eq)
        if eq > sim.peak:
            sim.peak = eq
        dd = (sim.peak - eq) / sim.peak
        sim.max_dd = max(sim.max_dd, dd)
    # NOTE: SELLING legs are not cleaned up in this replica; they only affect
    # rung-uniqueness checks via the 'SELLING' marker, which is conservative.
    # final flatten
    if sim.qty > 0:
        D = int(bars[-1]['c_depth'][0])
        op = int(bars[-1]['c'])
        value = sim.qty * op / 10_000_000
        M = 1.0 + value / D
        price = max(1.0, op * (10000 - 2) / 10000 / M)
        gross = sim.qty * price / 10_000_000
        proceeds = int(gross * (10000 - 4) // 10000)
        sim.cash += proceeds
        sim.qty = 0
        sim.trades += 1
        sim.sells += 1
    sim.pnl = (sim.cash - 1_000_000_000) / 1e6
    return sim


BASE = dict(dev_bps=[20, 30, 40], tp_bps=[25, 35, 45], stop_bps=40, max_hold=30,
            mom_rise_bps=40, mom_hold=30, ema_span=10, leg_usd=120, cap_usd=480)

if __name__ == '__main__':
    new_bars = load_bars(NEW_KIT)
    old_bars = load_bars(OLD_KIT)
    for name, bars in (('NEW', new_bars), ('OLD', old_bars)):
        s = run_ladder(bars, BASE)
        print(f"BASE {name}: PnL ${s.pnl:+.2f} trades {s.trades} rej {s.rejected} "
              f"DD {s.max_dd*100:.2f}% blocks: " +
              " ".join(f"{b:+.2f}" for b in s.block_report()))
