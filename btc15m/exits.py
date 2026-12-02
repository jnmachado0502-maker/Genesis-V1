"""Entry and exit rules: when to buy UP (YES) or DOWN (NO), and when to sell.

Entry: at decision minutes k in {0, 5, 10}, buy one contract of the side whose
model probability beats the ask by more than the taker fee + `min_edge`
(first qualifying minute only, one position per window).

Exit rules (checked every minute after entry, k+1 .. 13, on the bid of the held side):
  hold        keep to settlement (pays $1 or $0, no exit fee)
  tp=X        take profit: sell as soon as the bid >= X (e.g. 0.75 = "hold until 75c")
  sl=Y        stop loss: sell as soon as the bid <= Y
  model       sell when the bid, minus the sell fee, exceeds the model's own
              probability for the held side (only at minutes where the model
              has a fresh prediction, k = 5 and 10)

The price path is a PROXY (calibrated random-walk mid +/- half-spread), not
Kalshi's historical order book, which was unavailable. Fills at the proxy bid
are assumed. Selling pays the taker fee at the sell price.

Why take-profit rarely helps: if the market price is a fair probability, the
expected value of selling at X equals the expected value of holding. A fixed
target changes the variance of outcomes, not the mean, and pays a second fee
and spread, so it is expected to LOWER profit unless the model knows the
market is wrong about the path.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .settlement import taker_fee_vec

TICK = 0.01


def _bid(side_mid, hs):
    return np.clip(np.floor((side_mid - hs) / TICK + 1e-9) * TICK, 0.01, 0.99)


def _ask(side_mid, hs):
    return np.clip(np.ceil((side_mid + hs) / TICK - 1e-9) * TICK, 0.01, 0.99)


def simulate(path_mid: np.ndarray, model: np.ndarray, y: np.ndarray, rule: dict,
             entry_ks=(0, 5, 10), min_edge=0.0, hs=0.005, fee_round_up=True) -> pd.DataFrame:
    """path_mid: (n_windows, 14) proxy P(YES) at minutes k=0..13 (NaN allowed).
    model: (n_windows, 14) model P(YES), NaN where no prediction.
    y: (n_windows,) settlement outcome (1 = YES). Returns one row per trade."""
    n = len(y)
    trades = []
    for i in range(n):
        for k in entry_ks:
            p, mid = model[i, k], path_mid[i, k]
            if np.isnan(p) or np.isnan(mid):
                continue
            ya, na = _ask(mid, hs), _ask(1 - mid, hs)
            fy, fn = taker_fee_vec(ya, fee_round_up), taker_fee_vec(na, fee_round_up)
            ev_y, ev_n = p - ya - fy, (1 - p) - na - fn
            if ev_y > min_edge and ev_y >= ev_n:
                side, price, fee = 1, ya, fy
            elif ev_n > min_edge:
                side, price, fee = -1, na, fn
            else:
                continue
            exit_k, exit_px, exit_fee, how = None, None, 0.0, "settle"
            for j in range(k + 1, 14):
                m = path_mid[i, j]
                if np.isnan(m):
                    continue
                smid = m if side == 1 else 1 - m
                bid = float(_bid(smid, hs))
                sf = float(taker_fee_vec(bid, fee_round_up))
                if rule.get("tp") is not None and bid >= rule["tp"]:
                    exit_k, exit_px, exit_fee, how = j, bid, sf, "take_profit"
                elif rule.get("sl") is not None and bid <= rule["sl"]:
                    exit_k, exit_px, exit_fee, how = j, bid, sf, "stop_loss"
                elif rule.get("model") and not np.isnan(model[i, j]):
                    pm = model[i, j] if side == 1 else 1 - model[i, j]
                    if bid - sf > pm:
                        exit_k, exit_px, exit_fee, how = j, bid, sf, "model_exit"
                if exit_k is not None:
                    break
            win = (y[i] == 1) if side == 1 else (y[i] == 0)
            payoff = exit_px if exit_k is not None else float(win)
            trades.append(dict(i=i, entry_k=k, side="UP" if side == 1 else "DOWN", entry=price, entry_fee=fee,
                               exit_k=exit_k, exit=payoff, exit_fee=exit_fee, how=how, settled_win=bool(win),
                               pnl=payoff - exit_fee - price - fee))
            break
    return pd.DataFrame(trades)


RULES = {"hold": {}}
for x in (0.70, 0.75, 0.80, 0.85, 0.90):
    RULES[f"tp{int(x*100)}"] = {"tp": x}
    RULES[f"tp{int(x*100)}_sl30"] = {"tp": x, "sl": 0.30}
RULES["sl30"] = {"sl": 0.30}
RULES["model_exit"] = {"model": True}
RULES["model_exit_tp80"] = {"model": True, "tp": 0.80}


def summarize(t: pd.DataFrame, n_windows: int, day=None) -> dict:
    if t.empty:
        return dict(trades=0, total_pnl=0.0, pnl_per_trade=np.nan)
    out = dict(trades=int(len(t)), trade_rate=len(t) / n_windows, total_pnl=float(t.pnl.sum()),
               pnl_per_trade=float(t.pnl.mean()), win_rate=float((t.pnl > 0).mean()),
               early_exit_rate=float((t.how != "settle").mean()), avg_entry=float(t.entry.mean()))
    if day is not None:
        g = t.assign(day=np.asarray(day)[t.i.to_numpy()]).groupby("day").pnl.sum()
        rng = np.random.default_rng(0)
        b = [g.to_numpy()[rng.integers(0, len(g), len(g))].sum() for _ in range(1000)]
        out["total_pnl_ci95"] = [float(np.quantile(b, .025)), float(np.quantile(b, .975))]
    return out
