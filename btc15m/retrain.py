"""Model artifacts and periodic retraining (champion / challenger).

Policy (reliability first):
  1. The deployed CONFIG is fixed by research (results/dev/selection.json).
     Retraining refits that config on its trailing window; it never searches.
  2. Challenger = config refit on data ending `eval_days` before now.
     It is compared with the current champion on the most recent rows that
     neither model was trained on.
  3. Promote only if the challenger is not materially worse than the champion
     (log loss within +0.001) AND not worse than baseline_cal2. The
     promoted config is then refit through now (minus 1-day embargo).
  4. Kill switch: if the champion is worse than baseline_cal2 on recent unseen
     data, the paper trader is told to stop opening paper trades.
Artifacts are joblib pickles: only load files you created yourself.
"""
from __future__ import annotations

import json
import pathlib

import joblib
import numpy as np
import pandas as pd
import sklearn

from . import __version__, pipeline, validation as V

EMBARGO = pd.Timedelta("1D")


def _train_rows(rows, end, window):
    w = rows["window"]
    win = V.WINDOWS[window]
    lo = w.min() if win is None else end - EMBARGO - win
    return rows[(w >= lo) & (w + pd.Timedelta(minutes=15) < end - EMBARGO)]


def train_artifact(name: str, rows: pd.DataFrame, end, ks, oof_dir=None) -> dict:
    rows = rows[rows["label_ok"] & rows["y"].notna()].copy()
    rows["y"] = rows["y"].astype(int)
    end = pd.Timestamp(end)
    f = pipeline.Fitted(name, oof_dir)
    tr = _train_rows(rows, end, f.window)
    f.fit(tr)
    base = pipeline.Fitted("baseline_cal2").fit(_train_rows(rows, end, "12m"))
    return dict(model=f, baseline=base, name=name, ks=list(ks),
                train_start=str(tr["window"].min()), train_end=str(tr["window"].max()), n_train=int(len(tr)),
                created=str(pd.Timestamp.now(tz="UTC")), sklearn=sklearn.__version__, btc15m=__version__)


def save(art, path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(art, path)
    meta = {k: v for k, v in art.items() if k not in ("model", "baseline")}
    path.with_suffix(".json").write_text(json.dumps(meta, indent=1))


def load(path):
    return joblib.load(path)  # trusted, self-created artifacts only


def champion_challenger(champion: dict, rows: pd.DataFrame, now, eval_days=28, oof_dir=None,
                        tolerance=0.001, min_rows=1500) -> tuple[dict, dict]:
    now = pd.Timestamp(now)
    lab = rows[rows["label_ok"] & rows["y"].notna()].copy()
    lab["y"] = lab["y"].astype(int)
    split = now - pd.Timedelta(days=eval_days)
    chall = train_artifact(champion["name"], lab, split, champion["ks"], oof_dir)
    after = max(pd.Timestamp(champion["train_end"]), pd.Timestamp(chall["train_end"])) + EMBARGO
    ev = lab[(lab["window"] >= max(split, after)) & (lab["window"] + pd.Timedelta(minutes=15) <= now)].reset_index(drop=True)
    report = dict(now=str(now), eval_rows=int(len(ev)), config=champion["name"])
    if len(ev) < min_rows:
        report["decision"] = "keep_champion_insufficient_eval_rows"
        return champion, report
    y = ev["y"].to_numpy()
    ll = {n: float(V.log_loss_vec(y, a["model"].predict(ev)).mean()) for n, a in (("champion", champion), ("challenger", chall))}
    ll["baseline_cal2"] = float(V.log_loss_vec(y, chall["baseline"].predict(ev)).mean())
    report.update({f"ll_{k}": v for k, v in ll.items()})
    report["kill_switch"] = bool(ll["champion"] > ll["baseline_cal2"])
    if ll["challenger"] <= ll["champion"] + tolerance and ll["challenger"] <= ll["baseline_cal2"]:
        new = train_artifact(champion["name"], lab, now, champion["ks"], oof_dir)
        report["decision"] = "promote_refit_through_now"
        report["kill_switch"] = False
        return new, report
    report["decision"] = "keep_champion"
    return champion, report


def recent_skill(artifact, rows, now, days=28) -> dict:
    """Rolling check used by the kill switch: model vs baseline on recent rows
    after the model's training end."""
    now = pd.Timestamp(now)
    lab = rows[rows["label_ok"] & rows["y"].notna()]
    lo = max(now - pd.Timedelta(days=days), pd.Timestamp(artifact["train_end"]) + EMBARGO)
    ev = lab[(lab["window"] >= lo) & (lab["window"] + pd.Timedelta(minutes=15) <= now)].reset_index(drop=True)
    if len(ev) < 300:
        return dict(rows=int(len(ev)), ok=True, reason="too_few_rows")
    y = ev["y"].astype(int).to_numpy()
    m = V.log_loss_vec(y, artifact["model"].predict(ev))
    b = V.log_loss_vec(y, artifact["baseline"].predict(ev))
    d = V.block_bootstrap_diff(m, b, ev["day"].to_numpy(), reps=500)
    return dict(rows=int(len(ev)), d_vs_baseline=d["mean"], hi=d["hi"], ok=bool(d["mean"] <= 0))


def is_finite(x):
    return x is not None and np.isfinite(x)
