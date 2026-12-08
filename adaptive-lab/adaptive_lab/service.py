"""Read-only query layer behind the API. Plain functions (no web framework) so they are unit-testable anywhere."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .evaluation import equity_curve, reliability_table, rolling_logloss
from .ledger import Ledger


class NotFound(LookupError):
    pass


class BadRequest(ValueError):
    pass


def _clean(x):
    """Make numpy / NaN values JSON-safe."""
    if isinstance(x, dict):
        return {str(k): _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if not np.isfinite(x) else float(x)
    if isinstance(x, np.integer):
        return int(x)
    return x


class Service:
    def __init__(self, db_path, runs_dir):
        self.db_path = Path(db_path)
        self.runs_dir = Path(runs_dir)
        self.ledger = Ledger(self.db_path)

    # --- runs -------------------------------------------------------------------------------------------
    def runs(self):
        out = []
        for r in self.ledger.runs():
            cfg = json.loads(r["config"] or "{}")
            res = self._results(r["run_id"], required=False) or {}
            out.append(dict(run_id=r["run_id"], created=r["created"], status=r["status"], error=r["error"],
                            data=json.loads(r["data_info"] or "{}"), models=cfg.get("models"), horizon=cfg.get("horizon"),
                            selected=res.get("selected"), seconds=res.get("seconds")))
        return _clean(out)

    def _run_row(self, run_id):
        r = self.ledger.run(run_id)
        if not r:
            raise NotFound(f"run {run_id!r} not found")
        return r

    def _results(self, run_id, required=True):
        p = self.runs_dir / run_id / "results.json"
        if not p.exists():
            if required:
                raise NotFound(f"results for run {run_id!r} not found (run status may be 'running' or 'failed')")
            return None
        return json.loads(p.read_text())

    def run(self, run_id):
        r = self._run_row(run_id)
        res = self._results(run_id, required=False) or {}
        return _clean(dict(run_id=run_id, status=r["status"], error=r["error"], created=r["created"],
                           config=json.loads(r["config"] or "{}"), data=json.loads(r["data_info"] or "{}"),
                           samples=res.get("samples"), folds=res.get("folds", []), selected=res.get("selected"),
                           prediction_counts=self.ledger.count_predictions(run_id)))

    # --- metrics ----------------------------------------------------------------------------------------
    def metrics(self, run_id, phase=None):
        self._run_row(run_id)
        rows = self.ledger.metrics(run_id)
        if not rows:                       # paper runs: compute on resolved predictions, on demand
            from .evaluation import evaluate
            cfg = json.loads(self._run_row(run_id)["config"] or "{}")
            base = self.ledger.prediction_frame(run_id, "base_rate")
            for n in self.ledger.count_predictions(run_id):
                df = self.ledger.prediction_frame(run_id, n)
                if df.y.notna().sum() >= 20:
                    ph = str(df.phase.iloc[0])
                    rows.append(dict(model=n, phase=ph, **evaluate(df, None if n == "base_rate" or not len(base) else base,
                                                                   cost_bps=cfg.get("cost_bps", 10), horizon=cfg.get("horizon", 15))))
        if phase:
            rows = [r for r in rows if r["phase"] == phase]
        table = []
        for r in rows:
            s = r.get("strategies", {})
            table.append(dict(model=r["model"], phase=r["phase"], n=r.get("n"), accuracy=r.get("accuracy"), accuracy_ci=r.get("accuracy_ci"),
                              logloss=r.get("logloss"), logloss_vs_base=r.get("logloss_vs_base"), logloss_vs_base_ci=r.get("logloss_vs_base_ci"),
                              brier=r.get("brier"), ece=r.get("ece"), auc=r.get("auc"), base_up_rate=r.get("base_up_rate"),
                              uncertainty_error_corr=r.get("uncertainty_error_corr"), strategies=s, by_regime=r.get("by_regime")))
        table.sort(key=lambda r: (r["phase"], r["logloss"] if r["logloss"] is not None else 9))
        return _clean(table)

    def _frame(self, run_id, model, phase):
        self._run_row(run_id)
        df = self.ledger.prediction_frame(run_id, model, phase)
        if not len(df):
            raise NotFound(f"no predictions for model={model!r} phase={phase!r}")
        return df

    def calibration(self, run_id, model, phase="holdout", bins=10):
        if not 2 <= int(bins) <= 50:
            raise BadRequest("bins must be between 2 and 50")
        df = self._frame(run_id, model, phase).dropna(subset=["y"])
        return _clean(dict(model=model, phase=phase, n=len(df), table=reliability_table(df.p_up.to_numpy(), df.y.to_numpy(), int(bins))))

    def equity(self, run_id, model, phase="holdout", threshold=0.0, cost_bps=None):
        r = self.run(run_id)
        cost = float(r["config"].get("cost_bps", 10) if cost_bps is None else cost_bps)
        if cost < 0 or not 0 <= float(threshold) < 0.5:
            raise BadRequest("cost_bps must be >= 0 and 0 <= threshold < 0.5")
        return _clean(dict(model=model, phase=phase, threshold=float(threshold), cost_bps=cost,
                           points=equity_curve(self._frame(run_id, model, phase), float(threshold), cost)))

    def rolling(self, run_id, model, phase=None, window=500):
        if int(window) < 20:
            raise BadRequest("window must be >= 20")
        return _clean(dict(model=model, phase=phase, window=int(window), points=rolling_logloss(self._frame(run_id, model, phase), int(window))))

    def regimes(self, run_id, model="ensemble", phase="holdout"):
        df = self._frame(run_id, model, phase).dropna(subset=["y"])
        out = []
        for g, x in df.groupby("regime"):
            out.append(dict(regime=g, n=int(len(x)), share=float(len(x) / len(df)), up_rate=float(x.y.mean()),
                            accuracy=float(((x.p_up >= 0.5) == (x.y == 1)).mean()),
                            mean_abs_ret_bps=float(x.ret.abs().mean() * 1e4)))
        return _clean(out)

    def predictions(self, run_id, model=None, phase=None, correct=None, limit=200, offset=0):
        if not 1 <= int(limit) <= 5000 or int(offset) < 0:
            raise BadRequest("limit must be 1..5000 and offset >= 0")
        self._run_row(run_id)
        return _clean(self.ledger.predictions(run_id, model, phase, correct, int(limit), int(offset)))

    def drift(self, run_id):
        self._run_row(run_id)
        out = []
        for e in self.ledger.drift(run_id, limit=5000):
            e = dict(e)
            try:
                e["detail"] = json.loads(e["detail"] or "{}")
            except ValueError:
                pass
            out.append(e)
        return _clean(out)

    def live(self):
        return _clean(self.ledger.live())
