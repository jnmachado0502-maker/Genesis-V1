"""Command line: run a reproducible experiment.

  python -m adaptive_lab.run --config configs/default.yaml --source bitstamp_mirror
  python -m adaptive_lab.run --config configs/quick.yaml --source csv --csv path/to/minutes.csv
  python -m adaptive_lab.run --config configs/quick.yaml --source synthetic        # plumbing check only
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from . import data
from .ledger import Ledger
from .walkforward import Config, run_experiment


def load_config(path) -> Config:
    p = Path(path)
    if not p.exists():
        raise SystemExit(f"config not found: {p}")
    return Config.from_dict(yaml.safe_load(p.read_text()) or {})


def load_data(args):
    if args.source == "bitstamp_mirror":
        return data.load_bitstamp_mirror(args.mirror_dir, since=args.since)
    if args.source == "csv":
        if not args.csv:
            raise SystemExit("--csv is required with --source csv")
        return data.load_csv(args.csv)
    if args.source == "synthetic":
        print("WARNING: synthetic data - for testing the pipeline only; results mean nothing.", file=sys.stderr)
        return data.synthetic()
    raise SystemExit(f"unknown source {args.source}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="configs/default.yaml")
    ap.add_argument("--source", default="bitstamp_mirror", choices=["bitstamp_mirror", "csv", "synthetic"])
    ap.add_argument("--csv"); ap.add_argument("--mirror-dir", default="data/mirror"); ap.add_argument("--since", default="2022-01-01")
    ap.add_argument("--db", default="runs/ledger.sqlite"); ap.add_argument("--runs", default="runs")
    ap.add_argument("--run-id")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    try:
        m = load_data(a)
    except data.DataError as e:
        raise SystemExit(f"data error: {e}")
    print("data:", json.dumps(data.quality_report(m)))
    if a.source == "synthetic":
        cfg.since = str(m.index[0])
    res = run_experiment(m, cfg, Ledger(a.db), a.runs, run_id=a.run_id)
    sel = res.get("selected", {})
    print(json.dumps(dict(run_id=res["run_id"], seconds=res.get("seconds"), selected=sel), indent=1, default=float))


if __name__ == "__main__":
    main()
