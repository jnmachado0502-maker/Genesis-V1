"""Walk-forward splits, metrics and day-block bootstrap."""
from __future__ import annotations

import numpy as np
import pandas as pd

EPS = 1e-6
WINDOWS = {"6m": pd.DateOffset(months=6), "12m": pd.DateOffset(months=12), "expanding": None}


def walk_forward(rows: pd.DataFrame, test_starts, test_months: int, window: str,
                 embargo=pd.Timedelta("1D"), data_start=None):
    """Yield (fold_id, train_mask, test_mask). Training rows must have their
    window END (window + 15 min, when the label is known) strictly before
    test_start - embargo. Test folds are consecutive and never overlap."""
    w = rows["window"]
    data_start = data_start or w.min()
    for i, ts in enumerate(test_starts):
        ts = pd.Timestamp(ts)
        te = ts + pd.DateOffset(months=test_months)
        cut = ts - embargo
        lo = data_start if WINDOWS[window] is None else max(data_start, cut - WINDOWS[window])
        train = (w >= lo) & (w + pd.Timedelta(minutes=15) < cut)
        test = (w >= ts) & (w < te)
        yield i, train.to_numpy(), test.to_numpy()


def log_loss_vec(y, p):
    p = np.clip(p, EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def ece(y, p, bins=10):
    b = np.clip((p * bins).astype(int), 0, bins - 1)
    tot = 0.0
    for i in range(bins):
        s = b == i
        if s.any():
            tot += s.sum() * abs(p[s].mean() - y[s].mean())
    return tot / len(y)


def metrics(y, p) -> dict:
    y = np.asarray(y, float)
    p = np.asarray(p, float)
    return dict(n=int(len(y)), log_loss=float(log_loss_vec(y, p).mean()),
                brier=float(np.mean((p - y) ** 2)), accuracy=float(np.mean((p >= 0.5) == (y == 1))),
                ece=float(ece(y, p)))


def reliability(y, p, bins=10) -> pd.DataFrame:
    b = np.clip((np.asarray(p) * bins).astype(int), 0, bins - 1)
    d = pd.DataFrame(dict(bin=b, p=p, y=y)).groupby("bin").agg(n=("y", "size"), mean_pred=("p", "mean"), freq_yes=("y", "mean"))
    return d.reset_index()


def block_bootstrap_diff(loss_a, loss_b, day, reps=2000, seed=0) -> dict:
    """Mean(loss_a - loss_b) with a 95% CI resampling whole UTC days (keeps
    intraday dependence between overlapping decision rows)."""
    d = pd.DataFrame(dict(diff=np.asarray(loss_a) - np.asarray(loss_b), day=np.asarray(day)))
    g = d.groupby("day")["diff"].agg(["sum", "size"])
    s, n = g["sum"].to_numpy(), g["size"].to_numpy()
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(s), size=(reps, len(s)))
    boots = s[idx].sum(1) / n[idx].sum(1)
    mean = s.sum() / n.sum()
    return dict(mean=float(mean), lo=float(np.quantile(boots, 0.025)), hi=float(np.quantile(boots, 0.975)),
                se=float(boots.std()), p_better=float(np.mean(boots < 0)))
