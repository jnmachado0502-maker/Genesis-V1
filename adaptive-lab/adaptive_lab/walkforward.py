"""Chronological walk-forward experiment with online learning, an adaptive ensemble, drift monitoring, a locked
final hold-out, a full prediction ledger and checkpoints.

Protocol (no look-ahead):
  * Decisions every H minutes. A label (sign of the next H-minute return) becomes known at t + H.
  * Folds of `fold_days`. Batch models are refit at the start of each fold on samples whose labels were known
    at least `embargo_minutes` before the fold starts. Within the fold their predictions use features at t only.
  * Online models and the ensemble learn ONLY from labels resolved at or before the current decision time.
  * The last `holdout_days` are a hold-out: nothing (model choice, thresholds, ensemble settings) is tuned on
    it. The "selected" model and trading threshold are chosen on the validation folds only, then reported on
    the hold-out.
"""
from __future__ import annotations

import collections
import dataclasses
import hashlib
import json
import time
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

from . import checkpoints, drift
from .ensemble import ReliabilityEnsemble, logloss
from .evaluation import evaluate
from .features import FEATURES, RegimeDetector, make_samples
from .ledger import Ledger
from .models import build

ENSEMBLE = "ensemble"


@dataclasses.dataclass
class Config:
    horizon: int = 15
    since: str = "2023-01-01"
    until: str | None = None
    min_train_days: int = 365
    train_window_days: int | None = None       # None = expanding window
    fold_days: int = 30
    embargo_minutes: int | None = None         # default = horizon
    holdout_days: int = 90
    models: tuple = ("base_rate", "momentum_logit", "logistic", "gbm", "mlp", "online_logistic", "online_mlp", "sliding_gbm")
    model_params: dict = dataclasses.field(default_factory=dict)
    ensemble: dict = dataclasses.field(default_factory=lambda: dict(eta=2.0, discount=0.995, window=500))
    online_batch: int = 96                     # mini-batch size for online neural-net updates (1 day of 15-min labels)
    cost_bps: float = 10.0
    thresholds: tuple = (0.0, 0.02, 0.05)
    drift_check_every: int = 672               # decisions (1 week of 15-min decisions)
    seed: int = 0

    @classmethod
    def from_dict(cls, d):
        known = {f.name for f in dataclasses.fields(cls)}
        unknown = set(d) - known
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        d = dict(d)
        for k in ("models", "thresholds"):
            if k in d:
                d[k] = tuple(d[k])
        return cls(**d)

    def to_dict(self):
        return dataclasses.asdict(self)


def data_fingerprint(m: pd.DataFrame) -> dict:
    c = m["close"].to_numpy()
    h = hashlib.sha256(np.ascontiguousarray(c[:: max(1, len(c) // 10000)]).tobytes()).hexdigest()[:16]
    return dict(rows=int(len(m)), start=str(m.index[0]), end=str(m.index[-1]), close_sample_sha=h,
                stale_share=float(m["stale"].mean()) if "stale" in m else None)


def _folds(S, cfg):
    t = S.index
    hold_start = t.max() - pd.Timedelta(days=cfg.holdout_days)
    start = t.min() + pd.Timedelta(days=cfg.min_train_days)
    if start >= hold_start:
        raise ValueError("not enough data: min_train_days + holdout_days exceed the sample period")
    out, a, f = [], start, 0
    while a < hold_start:
        b = min(a + pd.Timedelta(days=cfg.fold_days), hold_start)
        out.append((f, a, b, "validation")); a, f = b, f + 1
    out.append((f, hold_start, t.max() + pd.Timedelta(minutes=1), "holdout"))
    return out


def training_mask(S, fold_start, cfg):
    """Samples a model may train on for a fold starting at `fold_start`: their label must have been KNOWN at least
    the embargo before the fold starts (label_time <= fold_start - embargo)."""
    emb = pd.Timedelta(minutes=cfg.embargo_minutes if cfg.embargo_minutes is not None else cfg.horizon)
    mask = (S.label_time <= fold_start - emb).to_numpy()
    if cfg.train_window_days:
        mask &= (S.index >= fold_start - pd.Timedelta(days=cfg.train_window_days))
    return mask


def run_experiment(m: pd.DataFrame, cfg: Config, ledger: Ledger, run_dir, run_id=None, log=print) -> dict:
    t0 = time.time()
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S") + "-" + checkpoints.config_hash(cfg.to_dict())
    run_dir = Path(run_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    rng_seed = cfg.seed
    np.random.seed(rng_seed)
    m = m[m.index >= pd.Timestamp(cfg.since, tz="UTC")]
    if cfg.until:
        m = m[m.index < pd.Timestamp(cfg.until, tz="UTC")]
    info = data_fingerprint(m)
    ledger.start_run(run_id, cfg.to_dict(), info)
    try:
        summary = _run(m, cfg, ledger, run_dir, run_id, log)
        summary["seconds"] = round(time.time() - t0, 1)
        (run_dir / "results.json").write_text(json.dumps(summary, indent=1, default=float))
        ledger.finish_run(run_id, "done")
        return summary
    except Exception as e:  # record the failure, then re-raise
        ledger.finish_run(run_id, "failed", f"{e!r}\n{traceback.format_exc()[-3000:]}")
        raise


def _run(m, cfg, ledger, run_dir, run_id, log):
    H = cfg.horizon
    S = make_samples(m, horizon=H)
    if len(S) < 1000:
        raise ValueError(f"too few samples ({len(S)})")
    folds = _folds(S, cfg)
    log(f"[{run_id}] samples {len(S)} ({S.index[0]} .. {S.index[-1]}), folds {len(folds)} (last = hold-out from {folds[-1][1]})")
    names = list(cfg.models)
    models = {n: build(n, FEATURES, seed=cfg.seed, **cfg.model_params.get(n, {})) for n in names}
    ens = ReliabilityEnsemble(names, **cfg.ensemble)
    ph = {n: drift.PageHinkley() for n in names + [ENSEMBLE]}
    wd = drift.WindowDrift()
    recent_loss = {n: collections.deque(maxlen=1000) for n in names + [ENSEMBLE]}
    pending = collections.deque()          # (label_time, x_row(DataFrame 1 row), y, {model: p}, p_ens)
    mlp_buf = []                           # resolved rows waiting for an online mini-batch update
    online_fitted = False
    X_np = S[FEATURES].to_numpy(np.float64)      # online paths use numpy rows (fast); column order = FEATURES
    y_np = S.y.to_numpy()
    fold_info = []
    n_dec = 0

    def resolve_until(t, events):
        nonlocal mlp_buf
        while pending and pending[0][0] <= t:
            lt, i, y, P, pe = pending.popleft()
            xrow = X_np[i:i + 1]
            for n, mdl in models.items():
                if mdl.kind == "online":
                    if n == "online_mlp":
                        continue
                    mdl.update(xrow, [y])
            mlp_buf.append(i)
            if "online_mlp" in models and len(mlp_buf) >= cfg.online_batch:
                idx = mlp_buf; mlp_buf = []
                models["online_mlp"].update(X_np[idx], y_np[idx])
            ens.resolve(P, y)
            for n in names:
                L = float(logloss(P[n], y)); recent_loss[n].append(L)
                if ph[n].update(L):
                    events.append(dict(time=lt, detector="page_hinkley", model=n, stat=ph[n].last_stat, detail=dict(note="log loss rose")))
            Le = float(logloss(pe, y)); recent_loss[ENSEMBLE].append(Le)
            if ph[ENSEMBLE].update(Le):
                events.append(dict(time=lt, detector="page_hinkley", model=ENSEMBLE, stat=ph[ENSEMBLE].last_stat, detail=dict(note="log loss rose")))
            if wd.update(Le):
                events.append(dict(time=lt, detector="window_drift", model=ENSEMBLE, stat=wd.last_diff, detail=dict(note="mean log loss shifted")))

    for f, a, b, phase in folds:
        test_mask = (S.index >= a) & (S.index < b)
        if not test_mask.any():
            continue
        train_mask = training_mask(S, a, cfg)
        tr, te = S[train_mask], S[test_mask]
        reg = RegimeDetector().fit(tr)
        shift = drift.FeatureShift(tr, FEATURES)
        P = {}
        for n, mdl in models.items():
            if mdl.kind == "batch" or not online_fitted:
                mdl.fit(tr[FEATURES], tr.y.to_numpy())
                checkpoints.save(mdl, run_dir / "checkpoints" / f"fold{f:03d}" / f"{n}.joblib", model=n, fold=f, phase=phase,
                                 train_start=str(tr.index[0]), train_end=str(tr.index[-1]), features=FEATURES, run_id=run_id)
            if mdl.kind == "batch":
                P[n] = mdl.predict_proba(te[FEATURES])
        online_fitted = True
        regimes = reg.predict(te)
        events, rows = [], []
        ti = np.where(test_mask)[0]
        for k, i in enumerate(ti):
            t = S.index[i]
            resolve_until(t, events)
            probs = {n: float(P[n][k]) if n in P else float(models[n].predict_proba(X_np[i:i + 1])[0]) for n in names}
            pe, unc, w = ens.combine(probs)
            y, r, lt = float(S.y.iloc[i]), float(S.ret.iloc[i]), S.label_time.iloc[i]
            pending.append((lt, i, y, probs, pe))
            for n in names:
                rows.append(dict(run_id=run_id, model=n, time=t, label_time=lt, phase=phase, fold=f, regime=regimes[k], p_up=probs[n], y=y, ret=r))
            rows.append(dict(run_id=run_id, model=ENSEMBLE, time=t, label_time=lt, phase=phase, fold=f, regime=regimes[k], p_up=pe, y=y, ret=r, uncertainty=unc))
            n_dec += 1
            if n_dec % cfg.drift_check_every == 0:
                lo = max(0, i - 2000)
                shifted = shift.shifted(S.iloc[lo:i + 1])
                if shifted:
                    events.append(dict(time=t, detector="feature_psi", model=None, stat=max(shifted.values()), detail=shifted))
                for n in names + [ENSEMBLE]:
                    if n == "base_rate" or "base_rate" not in names:
                        continue
                    dg = drift.degradation(list(recent_loss[n]), list(recent_loss["base_rate"]))
                    if dg and dg["degraded"]:
                        events.append(dict(time=t, detector="degradation", model=n, stat=dg["diff"], detail=dg))
        ledger.add_predictions(rows)
        ledger.add_drift(run_id, events)
        rel = ens.reliability()
        fold_info.append(dict(fold=f, phase=phase, start=str(a), end=str(b), n_test=int(test_mask.sum()), n_train=int(train_mask.sum()),
                              regime_thresholds=reg.state(), weights=dict(zip(names, ens.weights().round(4).tolist())), reliability=rel,
                              drift_events=len(events)))
        log(f"  fold {f:3d} {phase:10s} {str(a)[:10]}..{str(b)[:10]} train {train_mask.sum():6d} test {test_mask.sum():5d} "
            f"events {len(events):3d} top weight {max(zip(ens.weights(), names))[1]}")
    # final state for live (paper) use
    for n, mdl in models.items():
        checkpoints.save(mdl, run_dir / "checkpoints" / "latest" / f"{n}.joblib", model=n, phase="latest", features=FEATURES, run_id=run_id)
    checkpoints.save(ens, run_dir / "checkpoints" / "latest" / "ensemble.joblib", model=ENSEMBLE, run_id=run_id)
    checkpoints.save(dict(regime=RegimeDetector().fit(S), shift=drift.FeatureShift(S.iloc[-20000:], FEATURES), data_end=str(S.label_time.max()),
                          horizon=H, names=names, cost_bps=cfg.cost_bps, online_batch=cfg.online_batch),
                     run_dir / "checkpoints" / "latest" / "context.joblib", model="context", run_id=run_id)
    return _report(ledger, run_id, cfg, names, fold_info, S)


def _report(ledger, run_id, cfg, names, fold_info, S):
    out = dict(run_id=run_id, config=cfg.to_dict(), samples=int(len(S)), folds=fold_info, metrics={})
    for phase in ("validation", "holdout"):
        base = ledger.prediction_frame(run_id, "base_rate", phase) if "base_rate" in names else None
        for n in names + [ENSEMBLE]:
            df = ledger.prediction_frame(run_id, n, phase)
            if not len(df):
                continue
            met = evaluate(df, base=None if n == "base_rate" else base, thresholds=cfg.thresholds, cost_bps=cfg.cost_bps, horizon=cfg.horizon)
            ledger.put_metrics(run_id, n, phase, met)
            out["metrics"].setdefault(phase, {})[n] = met
    # selection on VALIDATION only, reported on the hold-out
    val = out["metrics"].get("validation", {})
    if val:
        best = min(val, key=lambda n: val[n]["logloss"])
        best_th = max(cfg.thresholds, key=lambda th: val[best]["strategies"][str(th)]["total_return"])
        hold = out["metrics"].get("holdout", {}).get(best, {})
        out["selected"] = dict(model=best, threshold=best_th, chosen_on="validation",
                               validation_logloss=val[best]["logloss"], holdout_logloss=hold.get("logloss"),
                               holdout_logloss_vs_base=hold.get("logloss_vs_base"), holdout_logloss_vs_base_ci=hold.get("logloss_vs_base_ci"),
                               holdout_strategy=hold.get("strategies", {}).get(str(best_th)))
    return out
