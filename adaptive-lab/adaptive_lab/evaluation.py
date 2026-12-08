"""Out-of-sample evaluation: accuracy, calibration, uncertainty, simulated returns after costs, drawdowns,
and day-block bootstrap confidence intervals (resampling whole days keeps intraday dependence intact)."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .ensemble import ece, logloss

EPS = 1e-4


def reliability_table(p, y, bins=10):
    p, y = np.asarray(p), np.asarray(y)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges) - 1, 0, bins - 1)
    return [dict(bin=f"{edges[b]:.1f}-{edges[b+1]:.1f}", n=int((idx == b).sum()), p_mean=float(p[idx == b].mean()), y_mean=float(y[idx == b].mean()))
            for b in range(bins) if (idx == b).any()]


def auc(p, y):
    p, y = np.asarray(p), np.asarray(y)
    pos, neg = p[y == 1], p[y == 0]
    if not len(pos) or not len(neg):
        return float("nan")
    r = pd.Series(np.concatenate([pos, neg])).rank().to_numpy()
    return float((r[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def strategy(p, ret, threshold=0.0, cost_bps=10.0):
    """Long if p > 0.5 + threshold, short if p < 0.5 - threshold, else flat. Each position lasts one horizon;
    `cost_bps` is the round-trip cost (fees + spread) charged on every trade."""
    p, ret = np.asarray(p), np.asarray(ret)
    pos = np.where(p > 0.5 + threshold, 1.0, np.where(p < 0.5 - threshold, -1.0, 0.0))
    pnl = pos * ret - np.abs(pos) * cost_bps / 1e4
    return pos, pnl


def drawdown(pnl):
    eq = np.cumsum(pnl)
    peak = np.maximum.accumulate(np.concatenate([[0.0], eq]))[1:]
    dd = eq - peak
    return eq, dd, float(dd.min()) if len(dd) else 0.0


def day_bootstrap(days, x, stat=np.mean, n=2000, seed=0):
    df = pd.DataFrame({"d": np.asarray(days), "x": np.asarray(x)})
    groups = [g.x.to_numpy() for _, g in df.groupby("d")]
    if len(groups) < 3:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        pick = rng.integers(0, len(groups), len(groups))
        vals.append(stat(np.concatenate([groups[i] for i in pick])))
    return float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))


def evaluate(df: pd.DataFrame, base: pd.DataFrame | None = None, thresholds=(0.0, 0.02, 0.05), cost_bps=10.0, horizon=15) -> dict:
    """df: predictions of ONE model in ONE phase with columns time, p_up, y, ret, regime, uncertainty."""
    d = df.dropna(subset=["y"]).sort_values("time")
    if len(d) == 0:
        return dict(n=0)
    p, y, r = d.p_up.to_numpy(), d.y.to_numpy(), d.ret.to_numpy()
    days = pd.to_datetime(d.time).dt.date.to_numpy()
    ll = logloss(p, y)
    out = dict(n=int(len(d)), start=str(d.time.iloc[0]), end=str(d.time.iloc[-1]),
               accuracy=float(((p >= 0.5) == (y == 1)).mean()), logloss=float(ll.mean()),
               brier=float(np.mean((p - y) ** 2)), ece=float(ece(p, y)), auc=auc(p, y), base_up_rate=float(y.mean()),
               mean_p=float(p.mean()), reliability=reliability_table(p, y))
    out["accuracy_ci"] = day_bootstrap(days, (p >= 0.5) == (y == 1))
    if base is not None:
        b = base.dropna(subset=["y"]).set_index("time").p_up.reindex(d.time).to_numpy()
        ok = np.isfinite(b)
        diff = ll[ok] - logloss(b[ok], y[ok])
        out["logloss_vs_base"] = float(diff.mean())
        out["logloss_vs_base_ci"] = day_bootstrap(days[ok], diff)
    if "uncertainty" in d and d.uncertainty.notna().any():
        u = d.uncertainty.to_numpy(float)
        err = np.abs(p - y)
        out["uncertainty_mean"] = float(np.nanmean(u))
        out["uncertainty_error_corr"] = float(pd.Series(u).corr(pd.Series(err)))
    per_year = 365 * 24 * 60 / horizon
    out["strategies"] = {}
    for th in thresholds:
        pos, pnl = strategy(p, r, th, cost_bps)
        eq, dd, mdd = drawdown(pnl)
        n_tr = int(np.abs(pos).sum())
        sd = pnl.std(ddof=1)
        out["strategies"][str(th)] = dict(
            threshold=th, cost_bps=cost_bps, trades=n_tr, total_return=float(pnl.sum()), mean_per_trade_bps=float(pnl[pos != 0].mean() * 1e4) if n_tr else None,
            hit_rate=float((pnl[pos != 0] > 0).mean()) if n_tr else None, max_drawdown=mdd,
            sharpe=float(pnl.mean() / sd * math.sqrt(per_year)) if sd > 0 else None,
            total_return_ci=day_bootstrap(days, pnl, stat=np.sum),
            gross_return=float((pos * r).sum()))
    if "regime" in d:
        out["by_regime"] = {g: dict(n=int(len(x)), accuracy=float(((x.p_up >= 0.5) == (x.y == 1)).mean()), logloss=float(logloss(x.p_up.to_numpy(), x.y.to_numpy()).mean()))
                            for g, x in d.groupby("regime")}
    return out


def equity_curve(df, threshold=0.0, cost_bps=10.0, max_points=1500):
    d = df.dropna(subset=["y"]).sort_values("time")
    pos, pnl = strategy(d.p_up.to_numpy(), d.ret.to_numpy(), threshold, cost_bps)
    eq, dd, _ = drawdown(pnl)
    step = max(1, len(eq) // max_points)
    return [dict(time=str(t), equity=float(e), drawdown=float(x)) for t, e, x in zip(d.time.to_numpy()[::step], eq[::step], dd[::step])]


def rolling_logloss(df, window=500, max_points=1000):
    d = df.dropna(subset=["y"]).sort_values("time")
    ll = pd.Series(logloss(d.p_up.to_numpy(), d.y.to_numpy())).rolling(window, min_periods=window // 2).mean()
    step = max(1, len(d) // max_points)
    return [dict(time=str(t), logloss=None if not np.isfinite(v) else float(v)) for t, v in zip(d.time.to_numpy()[::step], ll.to_numpy()[::step])]
