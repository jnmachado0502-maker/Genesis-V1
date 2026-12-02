"""Walk-forward model search on the DEVELOPMENT period only.

Development period: everything before --holdout-start (default 2026-01-01).
The holdout period is dropped before any modelling and is never read here.

Folds: six-month test blocks from --dev-test-start to the holdout start; each
fold trains on a trailing window (6m / 12m / expanding, per config) that ends
one day (embargo) before the test block.

Outputs (results/):
  leaderboard.csv        every configuration, including failures
  fold_scores.csv        log loss per config x fold
  oof/<name>.npy         out-of-sample predictions on the dev test folds
  selection.json         chosen config (1-SE rule) and the best raw config
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import traceback

import numpy as np
import pandas as pd
from scipy.special import expit
from sklearn.linear_model import LogisticRegression

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import data, features, models, validation as V  # noqa: E402


def load_rows(args):
    if args.rows and pathlib.Path(args.rows).exists():
        return pd.read_pickle(args.rows)
    m = data.load_csv(args.csv)
    rows = features.build_rows(m, features.minute_features(m), ks=tuple(args.ks))
    if args.rows:
        rows.to_pickle(args.rows)
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", help="minute candles CSV (timestamp,open,high,low,close,volume)")
    ap.add_argument("--rows", help="cached feature rows pickle (created if missing)")
    ap.add_argument("--ks", type=int, nargs="+", default=[0, 5, 10])
    ap.add_argument("--dev-test-start", default="2023-01-01")
    ap.add_argument("--holdout-start", default="2026-01-01")
    ap.add_argument("--fold-months", type=int, default=6)
    ap.add_argument("--out", default="results")
    ap.add_argument("--only", nargs="*", help="run only these config names (debug)")
    a = ap.parse_args()

    out = pathlib.Path(a.out)
    (out / "oof").mkdir(parents=True, exist_ok=True)
    rows = load_rows(a)
    rows = rows[rows["label_ok"] & rows["y"].notna()]
    hs = pd.Timestamp(a.holdout_start, tz="UTC")
    rows = rows[rows["window"] < hs].reset_index(drop=True)  # holdout removed here
    rows["y"] = rows["y"].astype(int)
    starts = pd.date_range(pd.Timestamp(a.dev_test_start, tz="UTC"), hs, freq=f"{a.fold_months}MS", inclusive="left")
    print(f"dev rows={len(rows)}  folds={[str(s.date()) for s in starts]}", flush=True)

    # fixed OOF index: union of test folds (identical for every window choice)
    test_mask = np.zeros(len(rows), bool)
    fold_of = np.full(len(rows), -1)
    for i, _, te in V.walk_forward(rows, starts, a.fold_months, "12m"):
        test_mask |= te
        fold_of[te] = i
    oof_rows = rows[test_mask].reset_index(drop=True)
    oof_fold = fold_of[test_mask]
    oof_rows[["window", "k_int", "day", "y", "p_base"]].to_pickle(out / "oof_index.pkl")
    np.save(out / "oof_fold.npy", oof_fold)

    cfgs = models.config_grid()
    if a.only:
        cfgs = [c for c in cfgs if c["name"] in a.only]
    status = {}
    for j, cfg in enumerate(cfgs):
        f = out / "oof" / f"{cfg['name']}.npy"
        if f.exists():
            status[cfg["name"]] = dict(status="ok", seconds=np.nan)
            continue
        t0 = time.time()
        try:
            pred = np.full(len(rows), np.nan)
            for i, tr, te in V.walk_forward(rows, starts, a.fold_months, cfg["window"]):
                mdl = models.build(cfg).fit(rows[tr])
                pred[te] = mdl.predict(rows[te].reset_index(drop=True))
            np.save(f, pred[test_mask].astype(np.float32))
            status[cfg["name"]] = dict(status="ok", seconds=time.time() - t0)
        except Exception as e:  # recorded, never hidden
            status[cfg["name"]] = dict(status="failed", error=repr(e), seconds=time.time() - t0)
            traceback.print_exc()
        print(f"[{j+1}/{len(cfgs)}] {cfg['name']}: {status[cfg['name']]['status']} {time.time()-t0:.1f}s", flush=True)
    (out / "run_status.json").write_text(json.dumps(status, indent=1, default=str))

    # --- ensembles from out-of-sample predictions
    preds = {c["name"]: np.load(out / "oof" / f"{c['name']}.npy") for c in models.config_grid()
             if (out / "oof" / f"{c['name']}.npy").exists()}
    y = oof_rows["y"].to_numpy()
    for spec in models.ensemble_specs(set(preds)):
        P = [preds[m].astype(np.float64) for m in spec["members"]]
        if spec["how"] in ("mean", "logit_mean"):
            preds[spec["name"]] = models.combine(P, spec["how"]).astype(np.float32)
        else:  # walk-forward stacking: stacker for fold i fit on folds < i only
            Z = np.column_stack([models._logit(p) for p in P])
            st = models.combine(P, "logit_mean")
            for i in range(1, oof_fold.max() + 1):
                tr, te = oof_fold < i, oof_fold == i
                lr = LogisticRegression(C=1.0, max_iter=1000).fit(Z[tr], y[tr])
                st[te] = lr.predict_proba(Z[te])[:, 1]
            preds[spec["name"]] = st.astype(np.float32)
        np.save(out / "oof" / f"{spec['name']}.npy", preds[spec["name"]])
        status[spec["name"]] = dict(status="ok", seconds=0.0)

    # --- leaderboard
    meta = {c["name"]: c for c in models.config_grid()}
    meta.update({s["name"]: dict(name=s["name"], family="ensemble", features="+".join(s["members"])[:60],
                                 window="12m", how=s["how"]) for s in models.ensemble_specs(set(preds))})
    # PRIMARY reference (pre-declared): baseline_cal2, the de-noised calibrated random walk
    ref = V.log_loss_vec(y, preds["baseline_cal2"])
    ref1 = V.log_loss_vec(y, preds["baseline_cal"])
    rw = V.log_loss_vec(y, preds["baseline_rw"])
    day = oof_rows["day"].to_numpy()
    recs, fold_recs = [], []
    for name, st in status.items():
        c = meta.get(name, {})
        rec = dict(name=name, family=c.get("family"), features=c.get("features"), window=c.get("window"),
                   calibrated=bool(c.get("calibrated")), per_k=bool(c.get("per_k")), status=st["status"],
                   error=st.get("error", ""), fit_seconds=st.get("seconds"))
        if name in preds and st["status"] == "ok":
            p = preds[name].astype(np.float64)
            rec.update(V.metrics(y, p))
            ll = V.log_loss_vec(y, p)
            for k in sorted(oof_rows["k_int"].unique()):
                s = oof_rows["k_int"].to_numpy() == k
                rec[f"ll_k{k}"] = float(ll[s].mean())
                rec[f"acc_k{k}"] = float(np.mean((p[s] >= .5) == (y[s] == 1)))
            d = V.block_bootstrap_diff(ll, ref, day, reps=1000)
            rec.update(d_vs_ref=d["mean"], d_vs_ref_lo=d["lo"], d_vs_ref_hi=d["hi"])
            rec["d_vs_cal"] = float((ll - ref1).mean())
            rec["d_vs_rw"] = float((ll - rw).mean())
            wins = 0
            for i in range(oof_fold.max() + 1):
                s = oof_fold == i
                fold_recs.append(dict(name=name, fold=i, log_loss=float(ll[s].mean()), baseline_cal2=float(ref[s].mean())))
                wins += ll[s].mean() < ref[s].mean()
            rec["folds_beating_ref"] = int(wins)
        recs.append(rec)
    lb = pd.DataFrame(recs).sort_values("log_loss", na_position="last")
    lb.to_csv(out / "leaderboard.csv", index=False)
    pd.DataFrame(fold_recs).to_csv(out / "fold_scores.csv", index=False)

    # --- selection: 1-SE rule toward the simplest model
    ok = lb[lb.status == "ok"].copy()
    best = ok.iloc[0]["name"]
    lbest = V.log_loss_vec(y, preds[best].astype(np.float64))
    cplx = {"baseline": 0, "baseline_cal": 1, "baseline_cal2": 1, "logistic": 2, "hgb": 3, "xgb": 3, "lgbm": 3, "ensemble": 4}
    cand = []
    for _, r in ok.iterrows():
        d = V.block_bootstrap_diff(V.log_loss_vec(y, preds[r["name"]].astype(np.float64)), lbest, day, reps=500, seed=3)
        c = cplx[r["family"]] + 0.5 * (r["calibrated"] or r["per_k"]) + (0.25 if r["features"] == "all" else 0)
        cand.append(dict(name=r["name"], diff_vs_best=d["mean"], se=d["se"], complexity=c, log_loss=r["log_loss"]))
    cand = pd.DataFrame(cand)
    within = cand[cand.diff_vs_best <= cand.se.where(cand.name != best, 0) + 1e-12]
    sel = within.sort_values(["complexity", "log_loss"]).iloc[0]["name"]
    cand.to_csv(out / "selection_candidates.csv", index=False)
    summary = dict(best_raw=best, selected_1se=sel, n_configs=int(len(lb)), n_ok=int(len(ok)),
                   n_failed=int((lb.status != "ok").sum()), dev_rows=int(len(rows)), oof_rows=int(len(oof_rows)),
                   folds=[str(s.date()) for s in starts],
                   reference="baseline_cal2",
                   configs_beating_ref_ci=int((ok.d_vs_ref_hi < 0).sum()),
                   configs_beating_ref_point=int((ok.d_vs_ref < 0).sum()))
    (out / "selection.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    print(lb.head(25)[["name", "log_loss", "brier", "accuracy", "ece", "d_vs_ref", "d_vs_ref_lo", "d_vs_ref_hi", "folds_beating_ref"]].to_string())


if __name__ == "__main__":
    main()
