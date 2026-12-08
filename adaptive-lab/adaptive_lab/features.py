"""Causal features, labels and market regimes.

Every feature at decision time t uses only bars whose close is at or before t (rolling windows that END at t).
The label at t is the sign of the log return from close[t] to close[t + H]; it becomes known at t + H.
Decision times are spaced H minutes apart, so labels never overlap and each label is known before (or
exactly when) the next decision is made.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

FEATURES = [
    "r1", "r5", "r15", "r60", "r240",
    "vol15", "vol60", "vol240", "vol_ratio",
    "range_pos60", "vol_z60", "er60", "er240",
    "tod_sin", "tod_cos", "dow",
]


def minute_features(m: pd.DataFrame) -> pd.DataFrame:
    """Per-minute causal features (row t uses data up to and including bar t)."""
    c = m["close"].astype(float)
    lr = np.log(c).diff()
    f = pd.DataFrame(index=m.index)
    for k in (1, 5, 15, 60, 240):
        f[f"r{k}"] = np.log(c / c.shift(k))
    for k in (15, 60, 240):
        f[f"vol{k}"] = lr.rolling(k, min_periods=max(5, k // 2)).std()
    f["vol_ratio"] = f["vol15"] / f["vol240"]
    hi60, lo60 = m["high"].rolling(60).max(), m["low"].rolling(60).min()
    f["range_pos60"] = (c - lo60) / (hi60 - lo60).replace(0, np.nan)
    v = m["volume"].astype(float)
    f["vol_z60"] = (v - v.rolling(60).mean()) / v.rolling(60).std().replace(0, np.nan)
    for k in (60, 240):   # efficiency ratio: |net move| / path length (1 = straight line, 0 = chop)
        f[f"er{k}"] = (np.log(c / c.shift(k))).abs() / lr.abs().rolling(k).sum().replace(0, np.nan)
    mins = m.index.hour * 60 + m.index.minute
    f["tod_sin"], f["tod_cos"] = np.sin(2 * np.pi * mins / 1440), np.cos(2 * np.pi * mins / 1440)
    f["dow"] = m.index.dayofweek.astype(float)
    # normalise returns by recent volatility so the scale is comparable across years
    for k in (1, 5, 15, 60, 240):
        f[f"r{k}"] = f[f"r{k}"] / (f["vol240"] * np.sqrt(k))
    return f.replace([np.inf, -np.inf], np.nan)


def make_samples(m: pd.DataFrame, horizon=15, step=None, min_history=1440 * 2, keep_unlabeled=False) -> pd.DataFrame:
    """Decision rows every `step` minutes (default = horizon): features at t, label for (t, t+H], label time.

    Rows with stale (gap-filled) bars at t or t+H, or missing features, are dropped.
    keep_unlabeled=True keeps the most recent rows whose label is not yet known (y = NaN) - used by the paper loop."""
    step = step or horizon
    f = minute_features(m)
    c = m["close"].astype(float)
    fut = c.shift(-horizon)
    ret = np.log(fut / c)
    idx = m.index[min_history::step]
    d = f.loc[idx].copy()
    d["ret"] = ret.loc[idx]
    d["y"] = (d["ret"] > 0).astype(float)
    d.loc[d["ret"].isna(), "y"] = np.nan
    d["label_time"] = idx + pd.Timedelta(minutes=horizon)
    st = m["stale"] if "stale" in m else pd.Series(False, index=m.index)
    stale_t = st.loc[idx].astype(bool).to_numpy()
    stale_h = st.reindex(idx + pd.Timedelta(minutes=horizon)).astype("boolean").fillna(True).astype(bool).to_numpy()
    unknown = (d["label_time"] > m.index[-1]).to_numpy()
    if keep_unlabeled:
        d = d[~stale_t & (~stale_h | unknown)]
        d = d.dropna(subset=FEATURES)
        d = d[d["y"].notna() | (d["label_time"] > m.index[-1])]
    else:
        d = d[~stale_t & ~stale_h]
        d = d.dropna(subset=FEATURES + ["y"])
    d.index.name = "time"
    return d


# ---------------------------------------------------------------- regimes
REGIMES = ("trending", "sideways", "volatile")


class RegimeDetector:
    """Rule-based, causal regime labels with thresholds learned on TRAINING data only.

    volatile : 60-min realised vol above the training 80th percentile
    trending : otherwise, 240-min efficiency ratio above the training 60th percentile
    sideways : everything else
    """

    def __init__(self, vol_q=0.8, er_q=0.6):
        self.vol_q, self.er_q = vol_q, er_q
        self.vol_thr = self.er_thr = None

    def fit(self, X: pd.DataFrame):
        self.vol_thr = float(np.nanquantile(X["vol60"], self.vol_q))
        self.er_thr = float(np.nanquantile(X["er240"], self.er_q))
        return self

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        if self.vol_thr is None:
            raise RuntimeError("RegimeDetector.fit must be called on training data first")
        out = np.where(X["er240"].to_numpy() >= self.er_thr, "trending", "sideways").astype(object)
        out[X["vol60"].to_numpy() >= self.vol_thr] = "volatile"
        return out

    def state(self):
        return dict(vol_q=self.vol_q, er_q=self.er_q, vol_thr=self.vol_thr, er_thr=self.er_thr)
