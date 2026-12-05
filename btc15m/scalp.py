"""Momentum scalp: buy the cheap side when BTC is moving toward it, sell at a target price.

Rule (tested in scripts/scalp_study.py on 3,193 real Kalshi windows, Nov 1 - Dec 5 2026):
  at a minute close j in 1..12, if a side's ask is in [BAND_LO, BAND_HI] and BTC's 3-minute move toward
  that side is at least MOM_SIGMA (in 3-minute standard deviations) -> buy that side at the ask.
  Rest a limit sell at TP. If it never fills, hold to settlement. No stop (stops tested worse).
Result: about break-even after fees (TP 70c: -0.1c per trade, 95% CI -$23..+$21 over 818 trades). Without
the momentum filter the same 30c->70c scalp lost 3.1c per trade. It is NOT a proven edge; the monitor
paper-trades it every window so the evidence keeps growing.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

BAND_LO, BAND_HI = 0.25, 0.40
MOM_SIGMA = 0.5
TP = 0.70
ENTRY_MINUTES = range(1, 13)
LAST_EXIT = 14


def fee(p):
    return 0.07 * p * (1 - p)


def _px(c, side, which):
    d = c.get(side) or {}
    v = d.get(f"{which}_dollars")
    if v is None and d.get(which) is not None:
        v = d[which] / 100.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return math.nan


def candle_grid(candles, T):
    """Kalshi 1-minute candles -> dict of arrays indexed by minutes since the open (0..15)."""
    g = {k: np.full(16, np.nan) for k in ("bc", "bh", "bl", "ac", "ah", "al")}
    t0 = int(pd.Timestamp(T).timestamp())
    for c in candles:
        j = (int(c["end_period_ts"]) - t0) // 60
        if 0 <= j < 16:
            for side, tag in (("yes_bid", "b"), ("yes_ask", "a")):
                for w in ("close", "high", "low"):
                    g[tag + w[0]][j] = _px(c, side, w)
    for t in range(1, 16):
        for c_, h, l in (("bc", "bh", "bl"), ("ac", "ah", "al")):
            if np.isnan(g[c_][t]):
                g[c_][t] = g[c_][t - 1]; g[h][t] = g[c_][t]; g[l][t] = g[c_][t]
    bad = (g["ac"] - g["bc"] > 0.20) | (g["ac"] <= 0) | (g["bc"] >= 1)
    for k in g:
        g[k][bad] = np.nan
    return g


def momentum3(minutes: pd.DataFrame, T) -> np.ndarray:
    """BTC 3-minute log move in 3-minute sigmas at each minute close T+j (causal; EWM vol, halflife 30)."""
    c = minutes["close"]
    lr = np.log(c).diff()
    vol = lr.ewm(halflife=30, min_periods=30).std()
    out = np.full(16, np.nan)
    for j in range(16):
        t = pd.Timestamp(T) + pd.Timedelta(minutes=j - 1)       # bar starting at T+j-1 closes at T+j
        if t in c.index:
            i = c.index.get_loc(t)
            if i >= 3 and vol.iloc[i] > 0:
                out[j] = math.log(c.iloc[i] / c.iloc[i - 3]) / (vol.iloc[i] * math.sqrt(3))
    return out


def signal(ask_up, ask_dn, m3):
    """'UP', 'DOWN' or '' for one decision."""
    if m3 is None or not np.isfinite(m3):
        return ""
    if BAND_LO <= ask_up <= BAND_HI and m3 >= MOM_SIGMA:
        return "UP"
    if BAND_LO <= ask_dn <= BAND_HI and m3 <= -MOM_SIGMA:
        return "DOWN"
    return ""


def paper_trade(g, m3, result):
    """Simulate the scalp on one window exactly like scripts/scalp_study.py. Returns a dict (empty if no trade)."""
    for j in ENTRY_MINUTES:
        au, ad = g["ac"][j], 1 - g["bc"][j]
        if not (np.isfinite(au) and np.isfinite(ad)):
            continue
        side = signal(au, ad, m3[j])
        if not side:
            continue
        up = side == "UP"
        entry = au if up else ad
        for t in range(j + 1, LAST_EXIT + 1):
            hi = g["bh"][t] if up else 1 - g["al"][t]
            if np.isfinite(hi) and hi >= TP + 0.01:
                return dict(scalp_side=side, scalp_k=j, scalp_entry=round(entry, 4), scalp_exit="tp", scalp_exit_k=t,
                            scalp_pnl=round(TP - fee(TP) - entry - fee(entry), 4))
        win = (result == 1) == up
        return dict(scalp_side=side, scalp_k=j, scalp_entry=round(entry, 4), scalp_exit="settle", scalp_exit_k=15,
                    scalp_pnl=round(float(win) - entry - fee(entry), 4))
    return {}
