"""Fit/predict any named configuration (base model or ensemble)."""
from __future__ import annotations

import pathlib

import numpy as np
from scipy.special import expit
from sklearn.linear_model import LogisticRegression

from . import models


def resolve(name: str) -> dict:
    for c in models.config_grid():
        if c["name"] == name:
            return dict(kind="model", cfg=c)
    names = {c["name"] for c in models.config_grid()}
    for s in models.ensemble_specs(names):
        if s["name"] == name:
            return dict(kind="ensemble", spec=s)
    raise KeyError(name)


class Fitted:
    """A fitted named configuration that can predict new rows."""

    def __init__(self, name, oof_dir=None):
        self.name, self.r, self.oof_dir = name, resolve(name), oof_dir

    def fit(self, train):
        if self.r["kind"] == "model":
            self.m = models.build(self.r["cfg"]).fit(train)
            return self
        spec = self.r["spec"]
        self.members = [Fitted(n).fit(train) for n in spec["members"]]
        if spec["how"] == "stack":
            # stacker weights come from development out-of-sample predictions
            if self.oof_dir is None:
                raise ValueError("stack ensembles need oof_dir with dev predictions")
            d = pathlib.Path(self.oof_dir)
            import pandas as pd
            y = pd.read_pickle(d.parent / "oof_index.pkl")["y"].to_numpy()
            Z = np.column_stack([models._logit(np.load(d / f"{n}.npy").astype(float)) for n in spec["members"]])
            self.stacker = LogisticRegression(C=1.0, max_iter=1000).fit(Z, y)
        return self

    def predict(self, df):
        if self.r["kind"] == "model":
            return self.m.predict(df)
        P = [m.predict(df) for m in self.members]
        how = self.r["spec"]["how"]
        if how == "stack":
            Z = np.column_stack([models._logit(p) for p in P])
            return self.stacker.predict_proba(Z)[:, 1]
        return models.combine(P, how)

    @property
    def window(self):
        if self.r["kind"] == "model":
            return self.r["cfg"]["window"]
        return "12m"
