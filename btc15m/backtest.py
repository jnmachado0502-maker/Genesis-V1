"""Hypothetical, fee-aware trading simulation. Nothing here places orders.

We have no historical Kalshi order-book prices, so the "market" is a stand-in:
a probability series supplied by the caller (by default the calibrated
random-walk baseline), quoted with a half-spread. This answers a narrow
question: would the model have beaten a market that is at least as smart as a
calibrated random walk, after spread and Kalshi taker fees? The real KXBTC15M
book also prices in order flow and other exchanges, so a profit here is
necessary, not sufficient, for a real edge.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .settlement import taker_fee_vec

TICK = 0.01


def quote(p_mkt, half_spread=0.005):
    """YES ask and NO ask (dollars) around a market mid, rounded to the tick
    in the trader's disfavour and clipped to [0.01, 0.99]."""
    yes_ask = np.ceil((np.asarray(p_mkt) + half_spread) / TICK - 1e-9) * TICK
    no_ask = np.ceil(((1 - np.asarray(p_mkt)) + half_spread) / TICK - 1e-9) * TICK
    return np.clip(yes_ask, 0.01, 0.99), np.clip(no_ask, 0.01, 0.99)


def simulate(df: pd.DataFrame, p_model, p_mkt, half_spread=0.005, min_edge=0.0,
             fee_round_up=True, one_per_window=True) -> tuple[pd.DataFrame, dict]:
    """Buy 1 contract of the side whose expected value net of fee exceeds
    min_edge. With one_per_window, only the earliest qualifying decision per
    window trades (avoids stacking correlated bets on one outcome)."""
    y = df["y"].to_numpy(float)
    p = np.asarray(p_model, float)
    ya, na = quote(p_mkt, half_spread)
    fy, fn = taker_fee_vec(ya, fee_round_up), taker_fee_vec(na, fee_round_up)
    ev_yes = p - ya - fy
    ev_no = (1 - p) - na - fn
    side = np.where((ev_yes > min_edge) & (ev_yes >= ev_no), 1, np.where(ev_no > min_edge, -1, 0))
    t = pd.DataFrame(dict(window=df["window"].to_numpy(), k=df["k_int"].to_numpy(), day=df["day"].to_numpy(),
                          side=side, price=np.where(side == 1, ya, na), fee=np.where(side == 1, fy, fn),
                          p_model=p, y=y))
    t = t[t.side != 0]
    if one_per_window:
        t = t.sort_values(["window", "k"]).drop_duplicates("window", keep="first")
    win = np.where(t.side == 1, t.y == 1, t.y == 0)
    t["pnl"] = win.astype(float) - t.price - t.fee
    summ = dict(trades=int(len(t)), windows=int(df["window"].nunique()),
                hit_rate=float(win.mean()) if len(t) else float("nan"),
                avg_price=float(t.price.mean()) if len(t) else float("nan"),
                avg_fee=float(t.fee.mean()) if len(t) else float("nan"),
                pnl_per_contract=float(t.pnl.mean()) if len(t) else 0.0,
                total_pnl=float(t.pnl.sum()))
    if len(t) > 1:
        g = t.groupby("day")["pnl"].sum()
        rng = np.random.default_rng(1)
        boots = [g.sample(len(g), replace=True, random_state=int(s)).sum() for s in rng.integers(0, 1e9, 1000)]
        summ["total_pnl_ci95"] = [float(np.quantile(boots, 0.025)), float(np.quantile(boots, 0.975))]
    return t, summ
