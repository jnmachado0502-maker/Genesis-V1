"""Does Kalshi order flow (who is paying the ask) predict the result beyond Kalshi's own price?

Inputs: monitor/ledger.csv (real quotes + results) and the kalshi-flow backfill (taker-YES vs taker-NO volume
before each decision minute). Walk-forward by day: every day is scored by models fitted on earlier days only.

  python scripts/flow_study.py --flow kalshi_flow.csv.gz
"""
import argparse, json, sys
from pathlib import Path
import numpy as np, pandas as pd
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import market_study as MS  # noqa: E402

FEATS = {
    "kalshi": [],
    "kalshi+flow30": ["imb_30s", "lvol_30s"],
    "kalshi+flow60": ["imb_60s", "lvol_60s"],
    "kalshi+flow120": ["imb_120s", "lvol_120s"],
    "kalshi+flow_all": ["imb_30s", "imb_60s", "imb_120s", "lvol_120s", "lg_vwap60"],
    "kalshi+flow+model": ["imb_30s", "imb_60s", "imb_120s", "lvol_120s", "lg_vwap60", "lg_model"],
}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--flow", required=True); a = ap.parse_args()
    d = MS.load()
    f = pd.read_csv(a.flow, parse_dates=["window"])
    f = f.drop(columns=["ticker"], errors="ignore")
    d = d.drop(columns=[c for c in f.columns if c in d.columns and c not in ("window", "k")])
    d = d.merge(f, on=["window", "k"], how="inner")
    for w in ("30s", "60s", "120s"):
        d[f"lvol_{w}"] = np.log1p(d[f"vol_{w}"].fillna(0))
        d[f"imb_{w}"] = d[f"imb_{w}"].fillna(0)
    d["lg_mid"] = MS.logit(d.mid); d["lg_model"] = MS.logit(d.p_model)
    d["lg_vwap60"] = MS.logit(d.vwap_60s.fillna(d.mid)) - d.lg_mid      # where trades printed vs the quote
    # interactions so flow can matter more when it's heavy
    days = sorted(d.day.unique()); test_days = days[MS.MIN_TRAIN_DAYS:]
    print(f"rows {len(d)} windows {d.window.nunique()} test days {len(test_days)} ({test_days[0]}..{test_days[-1]})")
    print("flow coverage: share of decisions with >=1 trade in last 60s:", round(float((d.vol_60s > 0).mean()), 3))
    P = {n: np.full(len(d), np.nan) for n in FEATS}
    for day in test_days:
        tr, te = (d.day < day).to_numpy(), (d.day == day).to_numpy()
        for n, cols in FEATS.items():
            for k in MS.KS:
                a_ = tr & (d.k == k).to_numpy(); b_ = te & (d.k == k).to_numpy()
                if not b_.any():
                    continue
                X = d.loc[a_, ["lg_mid"] + cols].to_numpy(); Xt = d.loc[b_, ["lg_mid"] + cols].to_numpy()
                m = LogisticRegression(C=1.0, max_iter=500).fit(X, d.y[a_])
                P[n][b_] = m.predict_proba(Xt)[:, 1]
    ok = ~np.isnan(P["kalshi"]); T = d[ok]; y = T.y.to_numpy()
    raw = MS.ll(y, T.mid.to_numpy())
    res = {"rows": int(ok.sum()), "windows": int(T.window.nunique()), "test_days": [str(test_days[0]), str(test_days[-1])], "kalshi_raw_logloss": round(float(raw.mean()), 5), "variants": {}}
    print(f"\nKalshi price as is: {raw.mean():.5f}")
    base = MS.ll(y, P["kalshi"][ok])
    for n in FEATS:
        l = MS.ll(y, P[n][ok]); diff = l - raw
        lo, hi = MS.day_boot(T.day, diff / len(diff))
        byk = {int(k): round(float((l - raw)[(T.k == k).to_numpy()].mean()), 5) for k in MS.KS}
        pnl = MS.first_trade_per_window(T, MS.taker_trades(T, P[n][ok], 0.02))
        plo, phi = MS.day_boot(T.day, np.nan_to_num(pnl))
        res["variants"][n] = dict(logloss=round(float(l.mean()), 5), minus_kalshi=round(float(diff.mean()), 5), ci95=[round(lo, 5), round(hi, 5)], by_k=byk,
                                  trades=int(np.sum(~np.isnan(pnl))), pnl=round(float(np.nansum(pnl)), 2), pnl_ci=[round(plo, 2), round(phi, 2)])
        print(f"{n:20s} {l.mean():.5f}  vs Kalshi {diff.mean():+.5f} (95% CI {lo:+.5f}..{hi:+.5f})  k5 {byk[5]:+.5f} k10 {byk[10]:+.5f} | "
              f"2c-edge trades {np.sum(~np.isnan(pnl)):4d} P&L {np.nansum(pnl):+7.2f} (CI {plo:+.2f}..{phi:+.2f})")
    # simple descriptive: result rate by 60s imbalance bucket, controlling for price bucket
    T = T.assign(ib=pd.cut(T.imb_60s, [-1.01, -0.5, -0.1, 0.1, 0.5, 1.01]), resid=T.y - T.mid)
    tab = T[T.vol_60s > 0].groupby("ib", observed=True).agg(n=("y", "size"), price=("mid", "mean"), hit=("y", "mean"), edge=("resid", "mean"))
    print("\nResult vs Kalshi price, by last-60s taker imbalance (edge = hit rate - price):\n", tab.round(3).to_string())
    res["by_imbalance"] = [{"bucket": str(i), **{c: round(float(v), 4) for c, v in r.items()}} for i, r in tab.iterrows()]
    (ROOT / "docs" / "flow_study.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
