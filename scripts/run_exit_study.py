"""Entry/exit rule study (take-profit 70-90c, stop-loss, model exit, hold).

Protocol:
  * Exit-rule SELECTION on the last development fold (2025-07 .. 2025-12),
    using the selected model's out-of-sample walk-forward predictions.
  * CONFIRMATION on the 2026 holdout using the holdout run's monthly-retrained
    predictions. The holdout was already used once for the entry model; the
    exit rules were not tuned on it.
  * Selection rule (pre-declared): highest dev total PnL among rules with >= 100
    trades. If no rule is profitable on dev, the recommendation is NO TRADE.
  * Price path between decision minutes: baseline_cal2 proxy mid, refit monthly
    on a trailing 12-month window, +/- 0.5c half-spread.

  python scripts/run_exit_study.py --csv data/btcusd_1m.csv.gz --paths data/rows_allk.pkl \
      --dev results/dev --holdout results/holdout
"""
import argparse
import json
import pathlib
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import exits, models, validation as V  # noqa: E402


def proxy_paths(rows, start, end):
    """baseline_cal2 mid for every (window, k), refit monthly on trailing 12m."""
    out = pd.Series(np.nan, index=rows.index)
    w = rows["window"]
    months = list(pd.date_range(start, end, freq="MS"))
    for i, ms in enumerate(months):
        me = months[i + 1] if i + 1 < len(months) else end
        cut = ms - pd.Timedelta("1D")
        tr = rows[(w >= cut - pd.DateOffset(months=12)) & (w + pd.Timedelta(minutes=15) < cut) & rows.label_ok]
        te = (w >= ms) & (w < me)
        if te.any():
            out[te] = models.BaselineCal2().fit(tr.assign(y=tr.y.astype(int))).predict(rows[te].reset_index(drop=True))
    return out


def matrices(rows, mid, pred):
    r = rows.assign(mid=mid.to_numpy())
    r = r[r.label_ok]
    wins = r["window"].drop_duplicates().sort_values().to_numpy()
    wi = pd.Series(np.arange(len(wins)), index=wins)
    M = np.full((len(wins), 14), np.nan)
    P = np.full((len(wins), 14), np.nan)
    ii = wi.reindex(r["window"]).to_numpy()
    M[ii, r.k_int.to_numpy()] = r["mid"].to_numpy()
    pk = pred.dropna()
    jj = wi.reindex(pk.index.get_level_values(0)).to_numpy()
    ok = ~np.isnan(jj)
    P[jj[ok].astype(int), pk.index.get_level_values(1).to_numpy()[ok]] = pk.to_numpy()[ok]
    y = r.drop_duplicates("window").set_index("window").reindex(wins)["y"].to_numpy(float)
    day = pd.DatetimeIndex(wins).floor("D")
    return M, P, y, day


def run_grid(M, P, y, day):
    recs = []
    for me in (0.0, 0.02):
        for name, rule in exits.RULES.items():
            t = exits.simulate(M, P, y, rule, min_edge=me)
            recs.append(dict(rule=name, min_edge=me, **exits.summarize(t, len(y), day)))
    return pd.DataFrame(recs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paths", required=True, help="all-minute rows pickle (built from --csv if missing)")
    ap.add_argument("--csv", help="minute candles CSV, used to build --paths when it does not exist")
    ap.add_argument("--dev", required=True)
    ap.add_argument("--holdout", required=True)
    ap.add_argument("--out", default="results/exits")
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    dev, ho = pathlib.Path(a.dev), pathlib.Path(a.holdout)
    name = json.loads((dev / "selection.json").read_text())["selected_1se"]
    if not pathlib.Path(a.paths).exists():
        from btc15m import data, features
        m = data.load_csv(a.csv)
        m = m[m.index >= "2024-05-01"]
        r = features.build_rows(m, features.minute_features(m), ks=tuple(range(14)))
        keep = ["window", "k_int", "day", "y", "label_ok", "p_base", "base_logit", "z_avg", "strike"]
        r[r.window >= "2024-07-01"][keep].to_pickle(a.paths)
    rows = pd.read_pickle(a.paths).reset_index(drop=True)
    rows = rows[rows.y.notna()].reset_index(drop=True)

    # dev period: last walk-forward fold
    ds, de = pd.Timestamp("2025-07-01", tz="UTC"), pd.Timestamp("2026-01-01", tz="UTC")
    idx = pd.read_pickle(dev / "oof_index.pkl")
    oof = pd.Series(np.load(dev / "oof" / f"{name}.npy").astype(float),
                    index=pd.MultiIndex.from_arrays([idx.window, idx.k_int]))
    oof = oof[(oof.index.get_level_values(0) >= ds) & (oof.index.get_level_values(0) < de)]
    rd = rows[(rows.window >= ds) & (rows.window < de)].reset_index(drop=True)
    Md, Pd, yd, dd = matrices(rd, _mid(rows, ds, de, rd), oof)
    gd = run_grid(Md, Pd, yd, dd)
    gd.to_csv(out / "exit_rules_dev_2025H2.csv", index=False)
    elig = gd[gd.trades >= 100].sort_values("total_pnl", ascending=False)
    chosen = elig.iloc[0] if len(elig) and elig.iloc[0].total_pnl > 0 else None

    # holdout
    hp = pd.read_csv(ho / "holdout_predictions.csv.gz", parse_dates=["window"])
    hpred = pd.Series(hp[f"{name}|monthly"].to_numpy(), index=pd.MultiIndex.from_arrays([hp.window, hp.k]))
    hs_, he = pd.Timestamp("2026-01-01", tz="UTC"), rows.window.max() + pd.Timedelta(minutes=15)
    rh = rows[rows.window >= hs_].reset_index(drop=True)
    Mh, Ph, yh, dh = matrices(rh, _mid(rows, hs_, he, rh), hpred)
    gh = run_grid(Mh, Ph, yh, dh)
    gh.to_csv(out / "exit_rules_holdout_2026.csv", index=False)
    summary = dict(model=name, dev_period=[str(ds), str(de)], holdout_period=[str(hs_), str(he)],
                   chosen_on_dev=None if chosen is None else dict(rule=chosen.rule, min_edge=float(chosen.min_edge)),
                   recommendation="NO TRADE (no exit rule profitable on dev)" if chosen is None else "see holdout row")
    if chosen is not None:
        h = gh[(gh.rule == chosen.rule) & (gh.min_edge == chosen.min_edge)].iloc[0].to_dict()
        summary["holdout_result_of_chosen"] = {k: (v if not isinstance(v, np.generic) else v.item()) for k, v in h.items()}
    (out / "exit_summary.json").write_text(json.dumps(summary, indent=2, default=str))
    pd.set_option("display.width", 200)
    print("DEV 2025H2\n", gd.drop(columns=["total_pnl_ci95"], errors="ignore").to_string())
    print("HOLDOUT 2026\n", gh.to_string())
    print(json.dumps(summary, indent=2, default=str))


def _mid(rows, start, end, sub):
    full = proxy_paths(rows, start, end)
    sel = (rows.window >= start) & (rows.window < end)
    return pd.Series(full[sel].to_numpy(), index=sub.index)


if __name__ == "__main__":
    main()
