"""Build docs/data.json for the GitHub Pages dashboard (docs/index.html).

  python scripts/build_site.py                       # results/ + paper ledger if present
  python scripts/build_site.py --ledger paper/       # include your live paper-trading ledger

Then commit docs/data.json and push; GitHub Pages serves docs/.
"""
import argparse
import json
import pathlib

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
R = ROOT / "results"


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if not np.isfinite(x) else round(float(x), 6)
    if isinstance(x, np.integer):
        return int(x)
    return x


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", help="paper ledger folder (default: paper/ if it exists, else the replay sample)")
    ap.add_argument("--model", default=None)
    ap.add_argument("--out", default=str(ROOT / "docs" / "data.json"))
    a = ap.parse_args()

    sel = json.loads((R / "dev" / "selection.json").read_text())
    model = a.model or sel["selected_1se"]
    ref = sel.get("reference", "baseline_cal2")
    hm = pd.read_csv(R / "holdout" / "holdout_metrics.csv")
    hm = hm[hm.protocol == "monthly"].set_index("model")
    mb = pd.read_csv(R / "holdout" / "monthly_breakdown.csv", index_col=0)
    pnl = pd.read_csv(R / "holdout" / "holdout_pnl.csv")
    p0 = pnl[(pnl.model == model) & (pnl.market_proxy == ref) & (pnl.half_spread == 0.005) & pnl.fee_round_up]
    trades = pd.read_csv(R / "holdout" / f"trades_{model}.csv.gz", parse_dates=["window"])
    daily = trades.groupby(trades.window.dt.strftime("%Y-%m-%d")).pnl.sum().cumsum()
    exits_h = pd.read_csv(R / "exits" / "exit_rules_holdout_2026.csv")
    exits_d = pd.read_csv(R / "exits" / "exit_rules_dev_2025H2.csv")
    rel = pd.read_csv(R / "holdout" / "holdout_reliability.csv")
    rel = rel[rel.protocol == "monthly"]
    lb = pd.read_csv(R / "dev" / "leaderboard.csv")

    last3 = mb.iloc[-4:-1] if len(mb) >= 4 else mb.tail(3)
    m, b = hm.loc[model], hm.loc[ref]
    data = dict(
        generated=str(pd.Timestamp.now(tz="UTC").floor("s")),
        model=model, reference=ref,
        holdout_period=[str(trades.window.min().date()), str(trades.window.max().date())],
        kpi=dict(
            acc_k0_model=m.acc_k0, acc_k0_ref=b.acc_k0,
            months_better=int(m.months_beating_ref), n_months=int(m.n_months),
            logloss_gain=-m.d_vs_ref, logloss_gain_ci=[-m.d_vs_ref_hi, -m.d_vs_ref_lo],
            pnl_total=float(p0[p0.min_edge == 0].total_pnl.iloc[0]),
            trades=int(p0[p0.min_edge == 0].trades.iloc[0]),
            pnl_per_trade=float(p0[p0.min_edge == 0].pnl_per_contract.iloc[0]),
            pnl_total_edge2=float(p0[p0.min_edge == 0.02].total_pnl.iloc[0]),
            pnl_last3=float(last3.hyp_pnl_usd.sum()), last3_months=list(last3.index),
            n_configs=int(sel["n_configs"]), configs_beating_ref=int(sel["configs_beating_ref_ci"]),
        ),
        holdout_table=[dict(model=k, log_loss=r.log_loss, brier=r.brier, accuracy=r.accuracy, ece=r.ece,
                            acc_k0=r.acc_k0, acc_k5=r.acc_k5, acc_k10=r.acc_k10)
                       for k, r in hm.iterrows()],
        monthly=[dict(month=k, **r.to_dict()) for k, r in mb.iterrows()],
        cumulative=dict(dates=list(daily.index), pnl=list(daily.round(2).values)),
        exits=[dict(rule=r.rule, min_edge=r.min_edge, pnl_2026=r.total_pnl, win_2026=r.win_rate,
                    pnl_dev=float(exits_d[(exits_d.rule == r.rule) & (exits_d.min_edge == r.min_edge)].total_pnl.iloc[0]))
               for r in exits_h.itertuples()],
        exit_chosen=json.loads((R / "exits" / "exit_summary.json").read_text()).get("chosen_on_dev"),
        reliability={k: dict(pred=list(g.mean_pred), obs=list(g.freq_yes), n=list(g.n))
                     for k, g in rel[rel.model.isin([model, ref])].groupby("model")},
        leaderboard=[dict(name=r.name, family=r.family, features=r.features, log_loss=r.log_loss,
                          gain=-r.d_vs_ref if pd.notna(r.d_vs_ref) else None, folds=r.folds_beating_ref)
                     for r in lb.head(12).itertuples()]
                    + [dict(name=r.name, family=r.family, features=r.features, log_loss=r.log_loss,
                            gain=-r.d_vs_ref, folds=r.folds_beating_ref)
                       for r in lb[lb.family.str.startswith("baseline")].itertuples()],
    )

    fu_path = R / "dev" / "followup_recency_weighting.csv"
    if fu_path.exists():
        fu = pd.read_csv(fu_path).set_index("name")
        base_gain = -float(fu.loc[model, "d_vs_ref"]) if model in fu.index else None
        data["followups"] = [dict(label=f"recency weighting, half-life {n.split('_hl')[1]} days", gain=-float(r.d_vs_ref), base_gain=base_gain)
                             for n, r in fu.iterrows() if "_hl" in n]
    led = pathlib.Path(a.ledger) if a.ledger else (ROOT / "paper" if (ROOT / "paper" / "predictions.csv").exists()
                                                    else R / "paper_replay")
    sig, src = [], "none"
    if (led / "settlements.csv").exists():
        src = "live paper trading" if "replay" not in led.name else "replay sample (historical data, not live)"
        st = pd.read_csv(led / "settlements.csv")
        pr = pd.read_csv(led / "predictions.csv")
        tr = pr[pr.side.fillna("").isin(["YES", "NO"])][["time", "window", "k", "side", "price", "p_model", "yes_ask", "no_ask"]]
        sm = st[st.side.fillna("").isin(["YES", "NO"])][["window", "exit", "pnl", "outcome"]]
        tr = tr.merge(sm, on="window", how="left").sort_values("time", ascending=False)
        sig = tr.head(60).to_dict("records")
        tt = sm.copy()
        tt["pnl"] = pd.to_numeric(tt.pnl, errors="coerce")
        data["paper_summary"] = dict(trades=int(len(tt)), pnl=float(tt.pnl.sum()), per_trade=float(tt.pnl.mean()) if len(tt) else None,
                                     first=str(pr.time.min()), last=str(pr.time.max()), predictions=int(len(pr)))
        open_ = pr[pr.side.fillna("").isin(["YES", "NO"]) & ~pr.window.isin(st.window)]
        data["open_positions"] = open_.tail(5).to_dict("records")
    data["signals"], data["signals_source"] = sig, src

    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(_clean(data), indent=1, default=str))
    print(f"wrote {out} ({out.stat().st_size/1e3:.0f} kB); signals from: {src}")


if __name__ == "__main__":
    main()
