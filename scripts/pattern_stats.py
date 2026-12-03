"""What BTC did in the 15 minutes after each chart pattern (descriptive, 2022-2025).

Writes docs/patterns.json, which the website's Market read panel quotes.
Patterns use the same causal definitions as the model's features (btc15m/features.py).

  python scripts/pattern_stats.py --csv data/btcusd_1m.csv.gz
"""
import argparse
import json
import pathlib
import sys

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m import data, features  # noqa: E402

PATTERNS = {
    "all": ("All minutes", lambda d: d.index == d.index),
    "climb60": ("Strong 1-hour climb", lambda d: d.mom60 > 1.5),
    "drop60": ("Strong 1-hour drop", lambda d: d.mom60 < -1.5),
    "climb15": ("Strong 15-minute climb", lambda d: d.mom15 > 1.5),
    "drop15": ("Strong 15-minute drop", lambda d: d.mom15 < -1.5),
    "rej_ceiling": ("Rejected at the 1-hour ceiling", lambda d: d.rej_res >= 1),
    "rej_ceiling2": ("Rejected at the ceiling 2+ times", lambda d: d.rej_res >= 2),
    "rej_floor": ("Rejected at the 1-hour floor", lambda d: d.rej_sup >= 1),
    "rej_floor2": ("Rejected at the floor 2+ times", lambda d: d.rej_sup >= 2),
    "fb_up": ("Failed breakout above the ceiling", lambda d: d.fb_up == 1),
    "fb_dn": ("Failed breakdown below the floor", lambda d: d.fb_dn == 1),
    "bo_up": ("Broke out above the ceiling", lambda d: d.bo_up == 1),
    "bo_dn": ("Broke down below the floor", lambda d: d.bo_dn == 1),
    "near_ceiling": ("Pressing against the ceiling", lambda d: d.to_res < 0.3),
    "near_floor": ("Pressing against the floor", lambda d: d.to_sup < 0.3),
    "fast": ("Fast market (volatility 2x normal)", lambda d: d.rv > 2),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--start", default="2022-01-01")
    ap.add_argument("--end", default="2026-01-01")
    ap.add_argument("--out", default=str(ROOT / "docs" / "patterns.json"))
    a = ap.parse_args()
    m = data.load_csv(a.csv)
    m = m[(m.index >= a.start) & (m.index < a.end)]
    mf = features.minute_features(m)
    c = m.close
    fwd = np.log(c.shift(-15) / c)
    z = fwd / (mf.vol.astype(float) * np.sqrt(15))
    d = pd.DataFrame(dict(up=(fwd > 0).astype(float), r=fwd * 1e4, big_dn=(z < -1.5).astype(float), big_up=(z > 1.5).astype(float),
                          mom60=mf.mom_60, mom15=mf.mom_15, rej_res=mf.rej_res_60, rej_sup=mf.rej_sup_60, fb_up=mf.fail_bo_up_60,
                          fb_dn=mf.fail_bo_dn_60, bo_up=mf.bo_up_60, bo_dn=mf.bo_dn_60, to_res=mf.to_res_60, to_sup=mf.to_sup_60,
                          rv=mf.rv_ratio)).iloc[1500:-20:3].dropna()
    d = d[fwd.reindex(d.index).abs() > 0]
    out = {}
    for key, (label, f) in PATTERNS.items():
        s = d[f(d)]
        out[key] = dict(label=label, n=int(len(s)), up=round(float(s.up.mean()), 4), big_dn=round(float(s.big_dn.mean()), 4),
                        big_up=round(float(s.big_up.mean()), 4), mean_bps=round(float(s.r.mean()), 2))
    meta = dict(period=f"{a.start}..{a.end}", horizon_minutes=15, big_move="more than 1.5x the usual 15-minute move",
                note="Descriptive history, not a forecast. 'up' = last trade higher 15 minutes later.")
    pathlib.Path(a.out).write_text(json.dumps(dict(meta=meta, patterns=out), indent=1))
    print(pd.DataFrame(out).T.to_string())


if __name__ == "__main__":
    main()
