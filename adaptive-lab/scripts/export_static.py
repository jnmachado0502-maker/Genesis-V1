"""Export one run's API responses as static JSON so the dashboard can be hosted without a server (e.g. GitHub Pages).

  python scripts/export_static.py --run real-15m-v2 --db results/ledger.sqlite --runs results --out ../docs/lab/data

The static dashboard is read-only and limited to what is exported here (see PAGES/OFFSETS below);
run the FastAPI server for everything else.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from adaptive_lab.service import NotFound, Service  # noqa: E402

OFFSETS = range(0, 250, 50)      # first 5 pages of 50 rows per predictions filter


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True); ap.add_argument("--db", required=True); ap.add_argument("--runs", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    svc = Service(a.db, a.runs)
    out = Path(a.out)
    if out.exists():
        shutil.rmtree(out)
    n = 0

    def put(rel, obj):
        nonlocal n
        p = out / rel; p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, separators=(",", ":"))); n += 1

    run = svc.run(a.run)
    put("runs.json", [r for r in svc.runs() if r["run_id"] == a.run])
    put(f"runs/{a.run}/run.json", run)
    put(f"runs/{a.run}/metrics.json", svc.metrics(a.run))
    put(f"runs/{a.run}/drift.json", svc.drift(a.run))
    put("live.json", {})
    models = list(run["config"]["models"]) + ["ensemble"]
    phases = sorted({m["phase"] for m in svc.metrics(a.run)})
    thresholds = [f"{t:g}" for t in run["config"]["thresholds"]]
    for m in models:
        try:
            put(f"runs/{a.run}/rolling/{m}.json", svc.rolling(a.run, m, None, 500))
        except NotFound:
            pass
        for ph in phases:
            try:
                put(f"runs/{a.run}/calibration/{m}__{ph}.json", svc.calibration(a.run, m, ph))
                put(f"runs/{a.run}/regimes/{m}__{ph}.json", svc.regimes(a.run, m, ph))
                for t in thresholds:
                    put(f"runs/{a.run}/equity/{m}__{ph}__{t}.json", svc.equity(a.run, m, ph, float(t)))
            except NotFound:
                pass       # e.g. validation predictions are not in the slim published ledger
    for m in [""] + models:
        for ph in ["", *phases]:
            for c in ["", "true", "false"]:
                for off in OFFSETS:
                    rows = svc.predictions(a.run, m or None, ph or None, None if c == "" else c == "true", 50, off)
                    put(f"runs/{a.run}/predictions/{m or 'all'}__{ph or 'all'}__{c or 'any'}__{off}.json", rows)
                    if len(rows) < 50:
                        break
    print(f"wrote {n} files to {out}")


if __name__ == "__main__":
    main()
