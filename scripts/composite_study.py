"""Bitstamp alone vs Coinbase alone vs a Bitstamp+Coinbase composite, scored on the live ledger.

Kalshi settles KXBTC15M on CF Benchmarks' BRTI, a multi-exchange index. The model was trained on
Bitstamp. This study keeps the model fixed (the pre-November artifact, so every window is out of
sample) and only changes which exchange's candles feed it, using Kalshi's real strike and result.

  python scripts/composite_study.py --bitstamp B.csv.gz --coinbase C.csv.gz [--history minutes.pkl]
Candles: the manual `research-fetch` workflow pushes them to the research-data branch.
"""
import argparse, json, sys
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
from btc15m import data, features, retrain  # noqa: E402
from btc15m.settlement import bar_average  # noqa: E402
import market_study as MS  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bitstamp", required=True); ap.add_argument("--coinbase", required=True)
    ap.add_argument("--history", help="older Bitstamp minutes (pickle/csv) to extend the warm-up")
    ap.add_argument("--model", default="models/backfill_2026-11.joblib")
    a = ap.parse_args()
    bs = data.load_csv(a.bitstamp); cb = data.load_csv(a.coinbase)
    if a.history:
        h = pd.read_pickle(a.history) if a.history.endswith(".pkl") else data.load_csv(a.history)
        h = h[(h.index >= cb.index.min() - pd.Timedelta(days=3)) & (h.index < bs.index.min())]
        bs = data.normalize(pd.concat([h, bs]).drop(columns="stale").reset_index(names="timestamp"))
    bs = bs[bs.index >= cb.index.min()]
    srcs = {"bitstamp": bs, "coinbase": cb, "composite": data.composite([bs, cb])}
    art = retrain.load(ROOT / a.model)
    L = MS.load()
    W = L.drop_duplicates("window").set_index("window")
    start = cb.index.min() + pd.Timedelta(hours=26)
    res, P = {}, {}
    for n, m in srcs.items():
        rows = features.build_rows(m, features.minute_features(m), ks=(5, 10), strike_override=W.strike_kalshi.astype(float))
        rows = rows[rows.window.isin(W.index) & (rows.window >= start)]
        P[n] = rows.assign(p=art["model"].predict(rows))[["window", "k_int", "p"]].rename(columns={"k_int": "k"})
        avg = pd.Series(np.asarray(bar_average(m.open, m.high, m.low, m.close)), index=m.index)
        fin = avg.reindex(W.index + pd.Timedelta(minutes=14)).to_numpy()
        ok = np.isfinite(fin) & (W.index >= start)
        lab = (np.round(fin[ok], 2) >= W.strike_kalshi.round(2)[ok]).astype(int)
        res[n] = {"label_agreement": round(float((lab == W.result[ok].astype(int)).mean()), 4),
                  "basis_sd_final": round(float(np.nanstd(W.final_kalshi[ok] - fin[ok])), 2)}
    common = None
    for n in P:
        key = set(map(tuple, P[n][["window", "k"]].to_numpy()))
        common = key if common is None else common & key
    for n in P:
        j = L.merge(P[n], on=["window", "k"])
        j = j[[tuple(x) in common for x in j[["window", "k"]].to_numpy()]]
        l = MS.ll(j.y.to_numpy(), j.p.to_numpy())
        res[n].update(n=len(j), logloss=round(float(l.mean()), 5), kalshi_logloss=round(float(MS.ll(j.y.to_numpy(), j.mid.to_numpy()).mean()), 5),
                      by_k={int(k): round(float(l[(j.k == k).to_numpy()].mean()), 5) for k in (5, 10)})
        P[n] = j.assign(ll=l).set_index(["window", "k"])
    for n in ("coinbase", "composite"):
        d = (P[n].ll - P["bitstamp"].ll).dropna()
        days = d.index.get_level_values(0).tz_convert("America/New_York").date
        lo, hi = MS.day_boot(days, d.to_numpy() / len(d))
        res[n]["minus_bitstamp"] = round(float(d.mean()), 5); res[n]["ci95"] = [round(lo, 5), round(hi, 5)]
    print(json.dumps(res, indent=1))
    (ROOT / "docs" / "composite_study.json").write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
