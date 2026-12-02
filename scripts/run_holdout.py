"""One-time evaluation on the untouched holdout period (default 2026-01-01 on).

Pre-declared protocol (written before the holdout was first run):
  * Models: baseline_rw, baseline_cal, baseline_cal2, the 1-SE selected config,
    and the best raw dev config. Nothing else is evaluated, and nothing is tuned here.
  * Production protocol "monthly": retrain at the start of every calendar month
    on the config's trailing window ending 1 day before the month; predict
    that month. Also "frozen": one fit ending 1 day before the holdout.
  * Primary metric: log loss vs baseline_cal2 (de-noised calibrated random
    walk), 95% day-block bootstrap CI.
    An improvement is retained only if the CI is entirely below zero.
  * Hypothetical PnL: buy at a quoted ask around a market-proxy mid
    (baseline_cal2; sensitivity: baseline_cal, baseline_rw), one contract per window, Kalshi taker fee, with
    half-spread {0.5c, 1c}, fee rounding {up to cent, exact}, min edge {0, 2c}.

A lock file records the first run; rerunning with a different model list is
refused unless --allow-reuse is given (and that fact is written to the output).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import backtest, pipeline, validation as V  # noqa: E402


def predict_protocol(name, rows, hs, end, protocol, oof_dir):
    f = pipeline.Fitted(name, oof_dir)
    w = rows["window"]
    out = pd.Series(np.nan, index=rows.index)
    months = [hs] if protocol == "frozen" else list(pd.date_range(hs, end, freq="MS"))
    for i, ms in enumerate(months):
        me = end if (protocol == "frozen" or i == len(months) - 1) else months[i + 1]
        cut = ms - pd.Timedelta("1D")
        win = V.WINDOWS[f.window]
        lo = w.min() if win is None else cut - win
        tr = rows[(w >= lo) & (w + pd.Timedelta(minutes=15) < cut)]
        te = (w >= ms) & (w < me)
        if te.sum() == 0:
            continue
        f.fit(tr)
        out[te] = f.predict(rows[te].reset_index(drop=True))
    return out.to_numpy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", required=True)
    ap.add_argument("--dev", required=True, help="dev results dir (selection.json, oof/)")
    ap.add_argument("--holdout-start", default="2026-01-01")
    ap.add_argument("--out", default="results/holdout")
    ap.add_argument("--allow-reuse", action="store_true")
    a = ap.parse_args()
    dev = pathlib.Path(a.dev)
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    sel = json.loads((dev / "selection.json").read_text())
    names = list(dict.fromkeys(["baseline_rw", "baseline_cal", "baseline_cal2", sel["selected_1se"], sel["best_raw"]]))
    lock = out / "HOLDOUT_LOCK.json"
    if lock.exists():
        prev = json.loads(lock.read_text())
        if prev["models"] != names and not a.allow_reuse:
            sys.exit(f"holdout already used for {prev['models']}; refusing to evaluate {names}")
    rows = pd.read_pickle(a.rows)
    rows = rows[rows["label_ok"] & rows["y"].notna()].reset_index(drop=True)
    rows["y"] = rows["y"].astype(int)
    hs = pd.Timestamp(a.holdout_start, tz="UTC")
    end = rows["window"].max() + pd.Timedelta(minutes=15)
    runs = (json.loads(lock.read_text()).get("runs", []) if lock.exists() else []) + [str(pd.Timestamp.now(tz="UTC"))]
    lock.write_text(json.dumps(dict(models=names, runs=runs, holdout=[str(hs), str(end)],
                                    note="runs > 1 means the holdout was re-evaluated (same models only unless --allow-reuse)"), indent=1))

    H = rows["window"] >= hs
    test = rows[H].reset_index(drop=True)
    y = test["y"].to_numpy()
    preds = {}
    for proto in ("monthly", "frozen"):
        for n in names:
            print("fitting", n, proto, flush=True)
            preds[(n, proto)] = predict_protocol(n, rows, hs, end, proto, dev / "oof")[H.to_numpy()]
    ref = V.log_loss_vec(y, preds[("baseline_cal2", "monthly")])
    recs, rel = [], []
    for (n, proto), p in preds.items():
        r = dict(model=n, protocol=proto, **V.metrics(y, p))
        ll = V.log_loss_vec(y, p)
        for k in sorted(test.k_int.unique()):
            s = test.k_int.to_numpy() == k
            r[f"ll_k{k}"] = float(ll[s].mean())
            r[f"acc_k{k}"] = float(np.mean((p[s] >= .5) == (y[s] == 1)))
            r[f"brier_k{k}"] = float(np.mean((p[s] - y[s]) ** 2))
        d = V.block_bootstrap_diff(ll, ref, test["day"].to_numpy(), reps=2000)
        r.update(d_vs_ref=d["mean"], d_vs_ref_lo=d["lo"], d_vs_ref_hi=d["hi"], p_better=d["p_better"])
        months = test["window"].dt.strftime("%Y-%m").to_numpy()
        r["months_beating_ref"] = int(sum(ll[months == mo].mean() < ref[months == mo].mean() for mo in np.unique(months)))
        r["n_months"] = int(len(np.unique(months)))
        recs.append(r)
        rr = V.reliability(y, p)
        rr.insert(0, "protocol", proto)
        rr.insert(0, "model", n)
        rel.append(rr)
    res = pd.DataFrame(recs)
    res.to_csv(out / "holdout_metrics.csv", index=False)
    pd.concat(rel).to_csv(out / "holdout_reliability.csv", index=False)

    # hypothetical PnL vs market proxy
    mkt = preds[("baseline_cal2", "monthly")]
    pnl = []
    trade_logs = {}
    for n in names:
        p = preds[(n, "monthly")]
        for hsp in (0.005, 0.01):
            for fr in (True, False):
                for me in (0.0, 0.02):
                    t, s = backtest.simulate(test, p, mkt, half_spread=hsp, min_edge=me, fee_round_up=fr)
                    pnl.append(dict(model=n, market_proxy="baseline_cal2", half_spread=hsp, fee_round_up=fr, min_edge=me, **s))
                    if hsp == 0.005 and fr and me == 0.0:
                        trade_logs[n] = t
        # sensitivity: weaker markets priced at the calibrated / raw random walk
        for proxy, pm in (("baseline_cal", preds[("baseline_cal", "monthly")]), ("baseline_rw", test["p_base"].to_numpy())):
            t, s = backtest.simulate(test, p, pm, half_spread=0.005, min_edge=0.0, fee_round_up=True)
            pnl.append(dict(model=n, market_proxy=proxy, half_spread=0.005, fee_round_up=True, min_edge=0.0, **s))
    pd.DataFrame(pnl).to_csv(out / "holdout_pnl.csv", index=False)
    for n, t in trade_logs.items():
        t.to_csv(out / f"trades_{n}.csv.gz", index=False)
    pd.DataFrame({f"{n}|{proto}": p for (n, proto), p in preds.items()}).assign(
        window=test["window"], k=test["k_int"], y=y).to_csv(out / "holdout_predictions.csv.gz", index=False)

    try:
        _plots(test, y, preds, names, trade_logs, out)
    except Exception as e:  # plotting is optional
        print("plot skipped:", e)
    cols = ["model", "protocol", "n", "log_loss", "brier", "accuracy", "ece", "d_vs_ref", "d_vs_ref_lo", "d_vs_ref_hi",
            "months_beating_ref", "acc_k0", "acc_k5", "acc_k10"]
    print(res[cols].to_string())
    print(pd.DataFrame(pnl).to_string())


def _plots(test, y, preds, names, trade_logs, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(1, 2, figsize=(11, 4.5))
    ax[0].plot([0, 1], [0, 1], color="#999", lw=1, ls="--")
    for n in names:
        rr = V.reliability(y, preds[(n, "monthly")])
        ax[0].plot(rr.mean_pred, rr.freq_yes, marker="o", ms=3, label=n)
    ax[0].set(xlabel="predicted P(YES)", ylabel="observed YES frequency", title="Holdout reliability (monthly retrain)")
    ax[0].legend(fontsize=8)
    for n, t in trade_logs.items():
        if len(t):
            ax[1].plot(pd.to_datetime(t.window), t.pnl.cumsum(), label=f"{n} ({len(t)} trades)")
    ax[1].axhline(0, color="#999", lw=1)
    ax[1].set(title="Hypothetical cumulative PnL, $ per 1-contract trades\n(market proxy = baseline_cal2, 0.5c half-spread, taker fee)",
              ylabel="$")
    ax[1].legend(fontsize=8)
    ax[1].tick_params(axis="x", rotation=30)
    fig.tight_layout()
    fig.savefig(out / "holdout_plots.png", dpi=130)


if __name__ == "__main__":
    main()
