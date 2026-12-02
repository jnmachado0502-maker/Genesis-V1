"""Month-by-month view of the holdout: is the edge stable or decaying?

  python scripts/monthly_breakdown.py --holdout results/holdout --model hgb_all_h1_exp
"""
import argparse
import pathlib
import sys

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import validation as V  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout", default="results/holdout")
    ap.add_argument("--model", default="hgb_all_h1_exp")
    ap.add_argument("--ref", default="baseline_cal2")
    a = ap.parse_args()
    d = pathlib.Path(a.holdout)
    p = pd.read_csv(d / "holdout_predictions.csv.gz", parse_dates=["window"])
    t = pd.read_csv(d / f"trades_{a.model}.csv.gz", parse_dates=["window"])
    y = p.y.to_numpy()
    mon = p.window.dt.strftime("%Y-%m")
    pm, pr = p[f"{a.model}|monthly"], p[f"{a.ref}|monthly"]
    gain = -(V.log_loss_vec(y, pm) - V.log_loss_vec(y, pr))
    k0 = (p.k == 0).to_numpy()
    out = pd.DataFrame({
        "logloss_gain_x1000": gain.groupby(mon).mean() * 1000,
        "acc_k0_model": ((pm >= .5) == (y == 1))[k0].groupby(mon[k0]).mean(),
        "acc_k0_ref": ((pr >= .5) == (y == 1))[k0].groupby(mon[k0]).mean(),
    })
    tm = t.window.dt.strftime("%Y-%m")
    out["paper_trades"] = t.groupby(tm).size()
    out["hyp_pnl_usd"] = t.groupby(tm).pnl.sum()
    out["hyp_pnl_per_trade"] = t.groupby(tm).pnl.mean()
    out = out.round(4)
    out.to_csv(d / "monthly_breakdown.csv")
    print(out.to_string())


if __name__ == "__main__":
    main()
