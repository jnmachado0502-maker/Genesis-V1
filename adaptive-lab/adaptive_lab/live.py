"""Simulated (paper) forward loop. SIMULATION ONLY: there is no order routing, no exchange credentials and no
execution code anywhere in this project.

It loads the `latest` checkpoints of a finished experiment, then repeatedly:
  1. pulls new completed 1-minute bars from an allowed source,
  2. makes a prediction for every new decision time after the experiment's data end (features at t only),
  3. records every prediction in the ledger BEFORE its outcome is known (phase = "paper"),
  4. when a label time has passed, fills in the outcome, updates the online models and the ensemble
     (label-delayed - never earlier), and runs the drift detectors,
  5. checkpoints the whole state so a restart resumes exactly where it stopped.

  python -m adaptive_lab.live --run <run_id> --source csv --csv data/minutes.csv --once
  python -m adaptive_lab.live --run <run_id> --source bitstamp_mirror --interval 3600
  python -m adaptive_lab.live --run <run_id> --source coinbase_public --accept-terms --interval 60
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import checkpoints, data, drift
from .ensemble import logloss
from .features import FEATURES, make_samples
from .ledger import Ledger

log = logging.getLogger("adaptive_lab.live")
ENSEMBLE = "ensemble"


class PaperLoop:
    def __init__(self, run_dir, ledger: Ledger, paper_id=None, threshold=0.0):
        self.run_dir = Path(run_dir)
        self.ledger = ledger
        self.run_id = self.run_dir.name
        self.paper_id = paper_id or f"paper-{self.run_id}"
        self.threshold = threshold
        self.state_path = self.run_dir / "checkpoints" / "paper" / "state.joblib"
        if self.state_path.exists():
            self.s, _ = checkpoints.load(self.state_path)
            log.info("resumed paper state at %s", self.s["last_decision"])
        else:
            self.s = self._fresh()
        if not self.ledger.run(self.paper_id):
            self.ledger.start_run(self.paper_id, dict(kind="paper", source_run=self.run_id, horizon=self.s["horizon"],
                                                      models=self.s["names"], cost_bps=self.s["cost_bps"]),
                                  dict(note="simulated forward predictions; outcomes filled after label time"))

    def _fresh(self):
        latest = self.run_dir / "checkpoints" / "latest"
        ctx, _ = checkpoints.load(latest / "context.joblib")
        models = {n: checkpoints.load(latest / f"{n}.joblib")[0] for n in ctx["names"]}
        ens, _ = checkpoints.load(latest / "ensemble.joblib")
        names = ctx["names"]
        return dict(models=models, ens=ens, regime=ctx["regime"], shift=ctx["shift"], horizon=ctx["horizon"], names=names,
                    cost_bps=ctx["cost_bps"], online_batch=ctx["online_batch"],
                    last_decision=pd.Timestamp(ctx["data_end"]), pending=collections.deque(), mlp_buf=[],
                    ph={n: drift.PageHinkley() for n in names + [ENSEMBLE]}, wd=drift.WindowDrift(),
                    recent={n: collections.deque(maxlen=1000) for n in names + [ENSEMBLE]}, n_resolved=0, n_made=0)

    # ------------------------------------------------------------------------------------------------
    def step(self, m: pd.DataFrame) -> dict:
        """m: validated 1-minute bars ending at the latest COMPLETED minute (needs >= 2 days of history)."""
        s = self.s
        H = s["horizon"]
        S = make_samples(m, horizon=H, keep_unlabeled=True)
        now = m.index[-1]
        events = []
        known = S[S.y.notna()]
        outcomes = []

        def resolve(upto):
            """Learn from every pending prediction whose label time is <= upto (and <= now)."""
            while s["pending"] and s["pending"][0][0] <= min(upto, now):
                lt, t, x, P, pe = s["pending"].popleft()
                if t not in known.index:      # label bar missing/stale: drop without learning
                    continue
                y, r = float(known.at[t, "y"]), float(known.at[t, "ret"])
                outcomes.append((t, y, r))
                for n, mdl in s["models"].items():
                    if mdl.kind == "online" and n != "online_mlp":
                        mdl.update(x, [y])
                s["mlp_buf"].append((x, y))
                if "online_mlp" in s["models"] and len(s["mlp_buf"]) >= s["online_batch"]:
                    X = np.vstack([a for a, _ in s["mlp_buf"]]); Y = np.array([b for _, b in s["mlp_buf"]])
                    s["models"]["online_mlp"].update(X, Y); s["mlp_buf"] = []
                s["ens"].resolve(P, y)
                for n, p in list(P.items()) + [(ENSEMBLE, pe)]:
                    L = float(logloss(p, y)); s["recent"][n].append(L)
                    if s["ph"][n].update(L):
                        events.append(dict(time=lt, detector="page_hinkley", model=n, stat=s["ph"][n].last_stat, detail=dict(note="log loss rose")))
                if s["wd"].update(float(logloss(pe, y))):
                    events.append(dict(time=lt, detector="window_drift", model=ENSEMBLE, stat=s["wd"].last_diff, detail={}))
                s["n_resolved"] += 1

        # 2. new decisions (only after the experiment's data end and after the last decision made)
        new = S[S.index > s["last_decision"]]
        rows = []
        last = None
        for t, row in new.iterrows():
            resolve(t)                     # chronological: only labels known at decision time t
            x = row[FEATURES].to_numpy(np.float64)[None, :]
            P = {n: float(mdl.predict_proba(x)[0]) for n, mdl in s["models"].items()}
            pe, unc, w = s["ens"].combine(P)
            reg = s["regime"].predict(row.to_frame().T)[0]
            lt = row["label_time"]
            s["pending"].append((lt, t, x, P, pe))
            for n, p in P.items():
                rows.append(dict(run_id=self.paper_id, model=n, time=t, label_time=lt, phase="paper", fold=-1, regime=reg, p_up=p))
            rows.append(dict(run_id=self.paper_id, model=ENSEMBLE, time=t, label_time=lt, phase="paper", fold=-1, regime=reg, p_up=pe, uncertainty=unc))
            last = dict(time=str(t), label_time=str(lt), p_up=pe, uncertainty=unc, regime=reg, weights=w,
                        signal="up" if pe > 0.5 + self.threshold else "down" if pe < 0.5 - self.threshold else "none")
            s["last_decision"] = t
            s["n_made"] += 1
        self.ledger.add_predictions(rows)
        resolve(now)
        self.ledger.resolve_predictions(self.paper_id, outcomes)   # rows exist now, fill in outcomes
        # 3. feature-distribution shift on the last ~3 weeks of decisions
        psi = s["shift"].shifted(S.iloc[-2000:])
        if psi:
            events.append(dict(time=now, detector="feature_psi", model=None, stat=max(psi.values()), detail=psi))
        if "base_rate" in s["recent"]:
            for n in s["names"] + [ENSEMBLE]:
                if n == "base_rate":
                    continue
                dg = drift.degradation(list(s["recent"][n]), list(s["recent"]["base_rate"]))
                if dg and dg["degraded"]:
                    events.append(dict(time=now, detector="degradation", model=n, stat=dg["diff"], detail=dg))
        self.ledger.add_drift(self.paper_id, events)
        checkpoints.save(s, self.state_path, model="paper_state", run_id=self.run_id, last_decision=str(s["last_decision"]))
        status = dict(mode="simulation-only", paper_run=self.paper_id, source_run=self.run_id, data_end=str(now),
                      data_lag_minutes=float((pd.Timestamp.now(tz="UTC") - now).total_seconds() / 60),
                      new_predictions=len(rows) // (len(s["names"]) + 1), predictions_made=s["n_made"], outcomes_resolved=s["n_resolved"],
                      pending=len(s["pending"]), drift_events=len(events), latest=last,
                      weights=dict(zip(s["names"], s["ens"].weights().round(4).tolist())))
        self.ledger.set_live("status", status)
        return status


def fetch(args, since):
    if args.source == "csv":
        m = data.load_csv(args.csv)
    elif args.source == "bitstamp_mirror":
        m = data.load_bitstamp_mirror(args.mirror_dir, since=str(since.date()))
    elif args.source == "coinbase_public":
        m = data.load_coinbase_recent(minutes=args.history_minutes, accept_terms=args.accept_terms)
    else:
        raise SystemExit(f"unknown source {args.source}")
    return m[m.index >= since]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True, help="run id of a finished experiment (uses its 'latest' checkpoints)")
    ap.add_argument("--runs", default="runs"); ap.add_argument("--db", default="runs/ledger.sqlite")
    ap.add_argument("--source", default="bitstamp_mirror", choices=["bitstamp_mirror", "csv", "coinbase_public"])
    ap.add_argument("--csv"); ap.add_argument("--mirror-dir", default="data/mirror")
    ap.add_argument("--accept-terms", action="store_true", help="required for coinbase_public: you reviewed its API terms")
    ap.add_argument("--history-minutes", type=int, default=4 * 1440)
    ap.add_argument("--interval", type=int, default=3600, help="seconds between polls")
    ap.add_argument("--threshold", type=float, default=0.0)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    loop = PaperLoop(Path(a.runs) / a.run, Ledger(a.db), threshold=a.threshold)
    failures = 0
    while True:
        try:
            since = pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=a.history_minutes) if a.source != "csv" else pd.Timestamp("1970-01-01", tz="UTC")
            st = loop.step(fetch(a, since))
            log.info("paper step: %s", json.dumps({k: st[k] for k in ("data_end", "new_predictions", "outcomes_resolved", "pending", "drift_events")}))
            failures = 0
        except (data.DataError, checkpoints.CheckpointError) as e:
            failures += 1
            log.error("step failed (%d in a row): %s", failures, e)
            loop.ledger.set_live("error", dict(message=str(e), consecutive_failures=failures))
            if a.once or failures >= 10:
                raise SystemExit(1)
        if a.once:
            break
        time.sleep(min(a.interval * (2 ** min(failures, 4)), 6 * 3600))


if __name__ == "__main__":
    main()
