"""Scalp model that reads EVERY candle reading and scenario at once.

For every window, minute j (1..12) and side (UP/DOWN) it builds one candidate scalp: buy that side at the
ask, rest a limit sell at the target, hold to settlement if it never fills (same execution as
scripts/scalp_study.py). Features, all oriented toward the side being bought:
  * all 59 chart readings of btc15m.features.minute_features: momentum 1..1440 min, EMA gap, volatility
    regime, volume surprises, taker-flow proxies, wicks/bodies, distance to 15m/1h/4h/1d ceilings and
    floors, range position, ceiling/floor touches, REJECTIONS, FAILED BREAKOUTS, breakouts, round numbers,
    time of day
  * EMA 9/21 gap, RSI 14, flip distance in sigmas, fair value vs ask (from live BTC)
  * Kalshi: the ask, spread, 1/2/3-minute price change, minute of the window
A gradient-boosted model predicts each scalp's profit after fees. Walk-forward by day: each day is scored
by a model trained only on earlier days; the entry threshold is picked on earlier days' out-of-sample
predictions. Trades: the first candidate in a window whose predicted profit clears the threshold.

  python scripts/scalp_ml.py --data DIR [--target 0.70 | --plus 0.15]
"""
from __future__ import annotations

import argparse, json, sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
from btc15m import data, features  # noqa: E402
import scalp_study as S  # noqa: E402
import market_study as MS  # noqa: E402

FLIP = ["mom_1", "mom_3", "mom_5", "mom_15", "mom_30", "mom_60", "mom_240", "mom_1440", "ema_gap", "flow_5", "flow_15", "flow_60",
        "body", "wick_bias_5"]
SWAP = [("to_res_15", "to_sup_15"), ("to_res_60", "to_sup_60"), ("to_res_240", "to_sup_240"), ("to_res_1440", "to_sup_1440"),
        ("res_touch_60", "sup_touch_60"), ("rej_res_60", "rej_sup_60"), ("fail_bo_up_60", "fail_bo_dn_60"), ("bo_up_60", "bo_dn_60"),
        ("res_touch_240", "sup_touch_240"), ("rej_res_240", "rej_sup_240"), ("fail_bo_up_240", "fail_bo_dn_240"), ("bo_up_240", "bo_dn_240"),
        ("upper_wick", "lower_wick")]
POS = ["range_pos_15", "range_pos_60", "range_pos_240", "range_pos_1440"]


def candidate_pnl(arr, res, w, j, up, target, plus):
    bc, bh, bl, ac = S.side_quotes(arr, up)
    a = ac[w, j]
    if not np.isfinite(a):
        return np.nan, np.nan
    T = target if target else min(0.97, a + plus)
    for t in range(j + 1, S.LAST_EXIT + 1):
        if np.isfinite(bh[w, t]) and bh[w, t] >= T + 0.01:
            return T - S.fee(T) - a - S.fee(a), a
    return float(res[w] == (1 if up else 0)) - a - S.fee(a), a


def build(dirs, target, plus, lo, hi):
    wins, arr, meta = S.load(dirs)
    res = meta.result.astype(int).to_numpy()
    strike = meta.strike_kalshi.to_numpy(float)
    F = S.btc_paths(dirs, wins, strike)
    bs = data.load_csv(f"{dirs}/bitstamp.csv.gz"); cb = data.load_csv(f"{dirs}/coinbase.csv.gz")
    m = data.composite([bs, cb])
    mf = features.minute_features(m)
    c = m.close
    e9, e21 = c.ewm(span=9, adjust=False).mean(), c.ewm(span=21, adjust=False).mean()
    d = c.diff(); g = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(); l_ = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + g / l_)
    extra = pd.DataFrame({"ema9_21": (e9 - e21) / c / mf.vol.astype(float), "rsi": rsi - 50})
    mf = mf.join(extra)
    cols = list(mf.columns)
    mid = (arr["bc"] + arr["ac"]) / 2
    rows = []
    for w, T in enumerate(wins):
        for j in S.ENTRY:
            key = T + pd.Timedelta(minutes=j - 1)          # bar closing at T+j
            if key not in mf.index:
                continue
            base = mf.loc[key]
            for up in (True, False):
                pnl, a = candidate_pnl(arr, res, w, j, up, target, plus)
                if not np.isfinite(pnl) or not (lo <= a <= hi):
                    continue
                f = base.copy()
                if not up:
                    for k in FLIP + ["ema9_21", "rsi"]:
                        f[k] = -f[k]
                    for x, y in SWAP:
                        f[x], f[y] = base[y], base[x]
                    for k in POS:
                        f[k] = 1 - f[k]
                sg = 1 if up else -1
                side_mid = mid[w] if up else 1 - mid[w]
                r = dict(f)
                r.update(w=w, j=j, up=int(up), pnl=pnl, ask=a, spread=arr["ac"][w, j] - arr["bc"][w, j],
                         dk1=side_mid[j] - side_mid[j - 1] if j >= 1 else np.nan,
                         dk2=side_mid[j] - side_mid[j - 2] if j >= 2 else np.nan,
                         dk3=side_mid[j] - side_mid[j - 3] if j >= 3 else np.nan,
                         z=sg * F["z"][w, j], mis=(F["fair"][w, j] if up else 1 - F["fair"][w, j]) - a, minute=j)
                rows.append(r)
    D = pd.DataFrame(rows)
    D["day"] = meta.day.to_numpy()[D.w.to_numpy()]
    feats = cols + ["ask", "spread", "dk1", "dk2", "dk3", "z", "mis", "minute"]
    return D, feats, wins, meta


def trade(D, pred, theta):
    """First candidate per window (earliest minute) with predicted profit > theta."""
    sel = D.assign(pred=pred)[pred > theta].sort_values(["w", "j", "pred"], ascending=[True, True, False]).groupby("w").head(1)
    return sel


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--target", type=float, default=0.70)
    ap.add_argument("--plus", type=float, default=None, help="relative target instead (e.g. 0.15 = +15c)")
    ap.add_argument("--lo", type=float, default=0.20); ap.add_argument("--hi", type=float, default=0.60)
    ap.add_argument("--only-kalshi", action="store_true", help="ablation: Kalshi features only, no candle readings")
    a = ap.parse_args()
    target = None if a.plus else a.target
    D, feats, wins, meta = build(a.data, target, a.plus, a.lo, a.hi)
    if a.only_kalshi:
        feats = ["ask", "spread", "dk1", "dk2", "dk3", "minute"]
    tag = (f"plus{int(a.plus*100)}" if a.plus else f"tp{int(a.target*100)}") + ("_kalshionly" if a.only_kalshi else "")
    days = sorted(D.day.unique()); test_days = days[S.MIN_TRAIN_DAYS:]
    print(f"[{tag}] candidates {len(D)}  windows {D.w.nunique()}  features {len(feats)}  test days {len(test_days)}")
    print(f"  every candidate taken blindly: {D.pnl.mean()*100:+.2f}c per scalp")
    pred = np.full(len(D), np.nan)
    for d in test_days:
        tr = (D.day < d).to_numpy(); te = (D.day == d).to_numpy()
        mdl = HistGradientBoostingRegressor(learning_rate=0.05, max_iter=250, max_leaf_nodes=15, min_samples_leaf=200,
                                            l2_regularization=1.0, random_state=0)
        mdl.fit(D.loc[tr, feats], D.loc[tr, "pnl"])
        pred[te] = mdl.predict(D.loc[te, feats])
    ok = np.isfinite(pred)
    # rank quality: do higher predictions really earn more? (out of sample)
    q = pd.qcut(pred[ok], 5, labels=False, duplicates="drop")
    dec = pd.DataFrame({"q": q, "pred": pred[ok], "pnl": D.pnl.to_numpy()[ok]}).groupby("q").agg(n=("pnl", "size"), pred=("pred", "mean"), real=("pnl", "mean"))
    print("  out-of-sample predicted vs real profit by quintile (cents):")
    print((dec.assign(pred=dec.pred * 100, real=dec.real * 100)).round(2).to_string())
    # fixed thresholds (reported for transparency) and the honest walk-forward threshold
    res = {"tag": tag, "candidates": int(len(D)), "blind_per_trade_c": round(float(D.pnl.mean() * 100), 2), "fixed": {}, "quintiles": dec.reset_index().to_dict("records")}
    T_ = D[ok].copy(); p_ = pred[ok]
    for th in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08):
        s = trade(T_, p_, th)
        lo, hi = MS.day_boot(s.day.to_numpy(), s.pnl.to_numpy()) if len(s) else (0, 0)
        res["fixed"][str(th)] = dict(n=int(len(s)), pnl=round(float(s.pnl.sum()), 2), per=round(float(s.pnl.mean() * 100), 2) if len(s) else None,
                                     win=round(float((s.pnl > 0).mean()), 3) if len(s) else None, ci=[round(lo, 2), round(hi, 2)])
        print(f"  threshold {th*100:3.0f}c: scalps {len(s):5d}  win {((s.pnl>0).mean() if len(s) else 0):.0%}  per {s.pnl.mean()*100 if len(s) else 0:+.2f}c  total ${s.pnl.sum():+8.2f}  CI ${lo:+.2f}..${hi:+.2f}")
    picked = []
    wf = []
    for i, d in enumerate(test_days):
        prior = T_[T_.day < d]; pp = p_[(T_.day < d).to_numpy()]
        best, bv = 0.02, -1e9
        if prior.day.nunique() >= 5:
            for th in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08):
                s = trade(prior, pp, th)
                if len(s) >= 30 and s.pnl.sum() > bv:
                    best, bv = th, s.pnl.sum()
        picked.append(best)
        today = (T_.day == d).to_numpy()
        wf.append(trade(T_[today], p_[today], best))
    W = pd.concat(wf)
    lo, hi = MS.day_boot(W.day.to_numpy(), W.pnl.to_numpy()) if len(W) else (0, 0)
    res["walkforward"] = dict(n=int(len(W)), pnl=round(float(W.pnl.sum()), 2), per=round(float(W.pnl.mean() * 100), 2) if len(W) else None,
                              win=round(float((W.pnl > 0).mean()), 3) if len(W) else None, ci=[round(lo, 2), round(hi, 2)], thresholds=sorted(set(picked)))
    print(f"  WALK-FORWARD (threshold picked on earlier days): scalps {len(W)}  win {(W.pnl>0).mean():.0%}  per {W.pnl.mean()*100:+.2f}c  total ${W.pnl.sum():+.2f}  95% CI ${lo:+.2f}..${hi:+.2f}")
    # which readings mattered (permutation importance on the last model, out of sample on the last 5 days)
    if not a.only_kalshi:
        from sklearn.inspection import permutation_importance
        last = days[-5]; tr = (D.day < last).to_numpy(); te = (D.day >= last).to_numpy()
        mdl = HistGradientBoostingRegressor(learning_rate=0.05, max_iter=250, max_leaf_nodes=15, min_samples_leaf=200, l2_regularization=1.0, random_state=0)
        mdl.fit(D.loc[tr, feats], D.loc[tr, "pnl"])
        pi = permutation_importance(mdl, D.loc[te, feats], D.loc[te, "pnl"], n_repeats=3, random_state=0, scoring="neg_mean_squared_error")
        imp = pd.Series(pi.importances_mean, index=feats).sort_values(ascending=False)
        print("  top readings (out-of-sample importance):", ", ".join(f"{k} {v*1e4:.2f}" for k, v in imp.head(10).items()))
        res["importance_top"] = {k: round(float(v * 1e4), 3) for k, v in imp.head(15).items()}
    (ROOT / "docs" / f"scalp_ml_{tag}.json").write_text(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main()
