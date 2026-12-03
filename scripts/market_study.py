"""Market-aware study on the live ledger (real Kalshi quotes + real Kalshi results).

Questions, each answered walk-forward by day (fit only on earlier days, score the next day):
  E1  Does blending the model with Kalshi's own price beat Kalshi's price alone (log loss)?
  E2  Which minimum edge (in cents, after the taker fee) should a trade need? Chosen on past days only.
  E3  Would resting a limit order (maker, no taker fee) beat paying the ask? Fill proxy is conservative:
      a k=5 limit counts as filled only if the k=10 quote trades through it by at least 1 cent.

Writes docs/market_study.json and prints a report. No result here is tuned on the day it is scored.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m.settlement import taker_fee  # noqa: E402

KS = (5, 10)
EDGES = (0.0, 0.02, 0.04, 0.06, 0.08, 0.10, 0.15)
MIN_TRAIN_DAYS = 10
EPS = 1e-4


def logit(p):
    p = np.clip(np.asarray(p, float), EPS, 1 - EPS)
    return np.log(p / (1 - p))


def ll(y, p):
    p = np.clip(np.asarray(p, float), EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def load(path=ROOT / "monitor" / "ledger.csv") -> pd.DataFrame:
    d = pd.read_csv(path, parse_dates=["window"])
    d = d[d.k.isin(KS) & d.result.notna() & d.yes_bid.notna() & d.yes_ask.notna()].copy()
    d = d[(d.yes_ask > 0) & (d.yes_ask < 1) & (d.yes_bid > 0) & (d.yes_bid < 1)]
    d["y"] = d.result.astype(int)
    d["mid"] = (d.yes_bid + d.yes_ask) / 2
    d["no_ask"] = (1 - d.yes_bid).round(2)
    d["day"] = d.window.dt.tz_convert("America/New_York").dt.date
    return d.sort_values(["window", "k"]).reset_index(drop=True)


def fit_blend(tr: pd.DataFrame, cols) -> dict:
    out = {}
    for k in KS:
        t = tr[tr.k == k]
        X = np.column_stack([logit(t[c]) for c in cols])
        out[k] = LogisticRegression(C=1.0).fit(X, t.y)
    return out


def apply_blend(models, te, cols):
    p = np.full(len(te), np.nan)
    for k in KS:
        m = (te.k == k).to_numpy()
        if m.any():
            X = np.column_stack([logit(te.loc[m, c]) for c in cols])
            p[m] = models[k].predict_proba(X)[:, 1]
    return p


def taker_trades(df, p, edge):
    """One trade per row at most. Returns per-row P&L (NaN = no trade)."""
    pnl = np.full(len(df), np.nan)
    ya, na, y = df.yes_ask.to_numpy(), df.no_ask.to_numpy(), df.y.to_numpy()
    for i in range(len(df)):
        fu, fd = taker_fee(ya[i]), taker_fee(na[i])
        evu, evd = p[i] - ya[i] - fu, (1 - p[i]) - na[i] - fd
        if evu > edge and evu >= evd:
            pnl[i] = (1 - ya[i] - fu) if y[i] == 1 else -(ya[i] + fu)
        elif evd > edge:
            pnl[i] = (1 - na[i] - fd) if y[i] == 0 else -(na[i] + fd)
    return pnl


def first_trade_per_window(df, pnl):
    """A real session takes at most one position per window: keep the earliest trade (k=5 before k=10)."""
    s = pd.Series(pnl, index=df.index)
    took = s.notna()
    first = df[took].groupby("window").head(1).index
    out = pd.Series(np.nan, index=df.index)
    out.loc[first] = s.loc[first]
    return out.to_numpy()


def maker_trades(d5, d10, p5, edge):
    """Post at the k=5 bid of the cheaper side; filled only if k=10 trades through by >=1c. No fee (maker)."""
    j = d5.assign(p_src=np.asarray(p5)).merge(d10[["window", "yes_bid", "yes_ask"]], on="window", suffixes=("", "_10"))
    p = j.p_src.to_numpy()
    pnl = np.full(len(j), np.nan)
    for i, r in enumerate(j.itertuples()):
        yb, nb = r.yes_bid, round(1 - r.yes_ask, 2)          # our resting prices
        evu, evd = p[i] - yb, (1 - p[i]) - nb
        if evu > edge and evu >= evd:
            if r.yes_ask_10 <= yb - 0.01:
                pnl[i] = (1 - yb) if r.y == 1 else -yb
        elif evd > edge:
            if (1 - r.yes_bid_10) <= nb - 0.01:
                pnl[i] = (1 - nb) if r.y == 0 else -nb
    return j, pnl


def day_boot(days, x, n=4000, seed=7):
    """95% CI of the sum of x by resampling whole days."""
    s = pd.Series(x).groupby(np.asarray(days)).sum()
    rng = np.random.default_rng(seed)
    v = s.to_numpy()
    sums = np.array([rng.choice(v, len(v)).sum() for _ in range(n)])
    return float(np.percentile(sums, 2.5)), float(np.percentile(sums, 97.5))


def main():
    d = load()
    days = sorted(d.day.unique())
    test_days = days[MIN_TRAIN_DAYS:]
    print(f"ledger rows {len(d)}  windows {d.window.nunique()}  days {len(days)}  test days {len(test_days)} ({test_days[0]} .. {test_days[-1]})")

    sources = {"kalshi": None, "model": None, "kalshi_recal": ["mid"], "blend": ["mid", "p_model"]}
    preds = {s: np.full(len(d), np.nan) for s in sources}
    edge_pick = {s: [] for s in sources}
    taker_wf = {s: np.full(len(d), np.nan) for s in sources}
    blend_coefs = []
    for day in test_days:
        tr, te_m = d[d.day < day], (d.day == day).to_numpy()
        te = d[te_m]
        preds["kalshi"][te_m] = te.mid
        preds["model"][te_m] = te.p_model
        for s, cols in sources.items():
            if cols:
                mdl = fit_blend(tr, cols)
                preds[s][te_m] = apply_blend(mdl, te, cols)
                if s == "blend":
                    blend_coefs.append({k: [round(float(c), 3) for c in mdl[k].coef_[0]] for k in KS})
        # E2: pick the edge on past days only (past days scored with past-only predictions where available)
        for s in sources:
            hist = (d.day < day).to_numpy() & ~np.isnan(preds[s])
            if s in ("kalshi", "model"):
                hist = (d.day < day).to_numpy()
                ph = d.mid.to_numpy() if s == "kalshi" else d.p_model.to_numpy()
            else:
                ph = preds[s]
            best, best_v = None, -1e9
            if hist.sum() > 200:
                for e in EDGES:
                    v = np.nansum(first_trade_per_window(d[hist], taker_trades(d[hist], ph[hist], e)))
                    if v > best_v:
                        best, best_v = e, v
            e = best if best is not None else 0.02
            edge_pick[s].append(e)
            taker_wf[s][te_m] = first_trade_per_window(te, taker_trades(te, preds[s][te_m], e))

    m = ~np.isnan(preds["blend"])
    T = d[m].copy()
    res = {"rows": int(m.sum()), "windows": int(T.window.nunique()), "test_days": [str(test_days[0]), str(test_days[-1])], "logloss": {}, "taker_fixed": {}, "taker_walkforward": {}, "maker": {}}
    base = ll(T.y.to_numpy(), preds["kalshi"][m])
    print("\nE1  log loss on walk-forward test days (lower is better)")
    for s in sources:
        l = ll(T.y.to_numpy(), preds[s][m])
        diff = l - base
        lo, hi = day_boot(T.day, diff / len(diff))
        byk = {int(k): round(float(l[(T.k == k).to_numpy()].mean()), 4) for k in KS}
        res["logloss"][s] = {"all": round(float(l.mean()), 4), "by_k": byk, "minus_kalshi": round(float(diff.mean()), 5), "ci95": [round(lo, 5), round(hi, 5)]}
        print(f"  {s:13s} {l.mean():.4f}  k5 {byk[5]:.4f}  k10 {byk[10]:.4f}   vs Kalshi {diff.mean():+.5f}  (95% CI {lo:+.5f} .. {hi:+.5f})")

    print("\nE2a taker P&L by fixed edge on the same test days ($ per 1 contract, one position per window)")
    for s in sources:
        res["taker_fixed"][s] = {}
        row = []
        for e in EDGES:
            pnl = first_trade_per_window(T, taker_trades(T, preds[s][m], e))
            n = int(np.sum(~np.isnan(pnl)))
            res["taker_fixed"][s][str(e)] = {"n": n, "pnl": round(float(np.nansum(pnl)), 2)}
            row.append(f"{int(e*100)}c:{np.nansum(pnl):+.2f}/{n}")
        print(f"  {s:13s} " + "  ".join(row))

    print("\nE2b taker P&L with the edge chosen on past days only (honest)")
    for s in sources:
        pnl = taker_wf[s][m]
        n = int(np.sum(~np.isnan(pnl)))
        lo, hi = day_boot(T.day, np.nan_to_num(pnl))
        res["taker_walkforward"][s] = {"n": n, "pnl": round(float(np.nansum(pnl)), 2), "ci95": [round(lo, 2), round(hi, 2)],
                                       "win_rate": round(float(np.nanmean(pnl > 0)), 3) if n else None, "edges_used": sorted(set(edge_pick[s]))}
        print(f"  {s:13s} trades {n:4d}  P&L {np.nansum(pnl):+7.2f}  95% CI {lo:+.2f} .. {hi:+.2f}  edges used {sorted(set(edge_pick[s]))}")

    print("\nE3  maker (rest at the k=5 bid, filled only if k=10 trades through)")
    d5, d10 = T[T.k == 5], T[T.k == 10]
    p5 = {s: preds[s][m][(T.k == 5).to_numpy()] for s in sources}
    for s in sources:
        res["maker"][s] = {}
        row = []
        for e in (0.02, 0.04, 0.06, 0.08):
            j, pnl = maker_trades(d5, d10, p5[s], e)
            n = int(np.sum(~np.isnan(pnl)))
            res["maker"][s][str(e)] = {"n": n, "pnl": round(float(np.nansum(pnl)), 2)}
            row.append(f"{int(e*100)}c:{np.nansum(pnl):+.2f}/{n}")
        print(f"  {s:13s} " + "  ".join(row))

    # Kalshi's own calibration by price bucket (is there a favourite/long-shot bias?)
    T["bucket"] = pd.cut(T.mid, [0, .1, .2, .35, .5, .65, .8, .9, 1])
    cal = T.groupby("bucket", observed=True).agg(n=("y", "size"), price=("mid", "mean"), hit=("y", "mean"))
    print("\nKalshi calibration (test days, k=5 and k=10):\n", cal.round(3).to_string())
    res["kalshi_calibration"] = [{"bucket": str(i), "n": int(r.n), "price": round(float(r.price), 3), "hit": round(float(r.hit), 3)} for i, r in cal.iterrows()]
    res["blend_coef_last"] = blend_coefs[-1] if blend_coefs else None
    (ROOT / "docs" / "market_study.json").write_text(json.dumps(res, indent=1, default=str))
    print("\nblend coefficients (last day) [logit kalshi, logit model] per k:", res["blend_coef_last"])


if __name__ == "__main__":
    main()
