"""Fit a named configuration on the most recent data and save an artifact.

  python scripts/train_model.py --csv data/btcusd_1m.csv.gz --config <name> --out models/champion.joblib
The default config is the 1-SE selection from results/dev/selection.json.
"""
import argparse
import json
import pathlib
import sys

import pandas as pd

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import data, features, retrain  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv")
    ap.add_argument("--rows")
    ap.add_argument("--config")
    ap.add_argument("--selection", default="results/dev/selection.json")
    ap.add_argument("--ks", type=int, nargs="+", default=[0, 5, 10])
    ap.add_argument("--end", help="train on data before this time (default: end of data)")
    ap.add_argument("--oof-dir", help="dev OOF predictions (only needed for stack ensembles)")
    ap.add_argument("--out", default="models/champion.joblib")
    a = ap.parse_args()
    name = a.config or json.loads(pathlib.Path(a.selection).read_text())["selected_1se"]
    if a.rows:
        rows = pd.read_pickle(a.rows)
    else:
        m = data.load_csv(a.csv)
        rows = features.build_rows(m, features.minute_features(m), ks=tuple(a.ks))
    end = pd.Timestamp(a.end, tz="UTC") if a.end else rows["window"].max() + pd.Timedelta(minutes=15)
    art = retrain.train_artifact(name, rows, end, a.ks, a.oof_dir)
    retrain.save(art, a.out)
    print(json.dumps({k: v for k, v in art.items() if k not in ("model", "baseline")}, indent=1))


if __name__ == "__main__":
    main()
