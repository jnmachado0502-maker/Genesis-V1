"""Model registry. Every model exposes fit(df) / predict(df) -> P(YES).

Families
  baseline      random-walk normal model, no fitting: Phi(z)
  baseline_cal  Platt recalibration of the baseline logit, one per decision k
  logistic      StandardScaler + L2 logistic regression
  hgb           sklearn HistGradientBoostingClassifier (histogram GBDT, the
                LightGBM algorithm family)
  xgb / lgbm    XGBoost / LightGBM, used only if the packages are installed
Wrappers
  calibrated    fit on the first 85% of the training window (by time), Platt
                calibration on the last 15%
  per_k         one model per decision minute k
"""
from __future__ import annotations

import importlib.util
import warnings

import numpy as np
from scipy.special import expit, logit
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .features import FEATURE_SETS

HAS_XGB = importlib.util.find_spec("xgboost") is not None
HAS_LGBM = importlib.util.find_spec("lightgbm") is not None
EPS = 1e-6


def _logit(p):
    return logit(np.clip(p, EPS, 1 - EPS))


def _nearest(fitted: dict, k):
    """Per-k models fall back to the nearest trained minute (used for exit
    checks at minutes the model was not trained on)."""
    return k if k in fitted else min(fitted, key=lambda j: abs(j - k))


class Baseline:
    complexity = 0

    def fit(self, df):
        return self

    def predict(self, df):
        return df["p_base"].to_numpy(np.float64)


class BaselineCal:
    """Per-k Platt scaling of the random-walk logit (2 parameters per k)."""
    complexity = 1

    def fit(self, df):
        self.m = {}
        for k, g in df.groupby("k_int"):
            x = g[["base_logit"]].to_numpy(np.float64)
            self.m[k] = LogisticRegression(C=100.0, max_iter=1000).fit(x, g["y"].to_numpy())
        return self

    def predict(self, df):
        out = np.empty(len(df))
        for k, ix in df.groupby("k_int").indices.items():
            x = df[["base_logit"]].to_numpy(np.float64)[ix]
            out[ix] = self.m[_nearest(self.m, k)].predict_proba(x)[:, 1]
        return out


class BaselineCal2(BaselineCal):
    """Stronger reference: per-k logistic on the random-walk logit AND the
    distance of the de-noised (bar-average) price to the strike. A market that
    watches the smooth BRTI index knows at least this much."""
    complexity = 1
    cols = ["base_logit", "z_avg"]

    def fit(self, df):
        self.m = {}
        for k, g in df.groupby("k_int"):
            self.m[k] = LogisticRegression(C=100.0, max_iter=1000).fit(g[self.cols].to_numpy(np.float64), g["y"].to_numpy())
        return self

    def predict(self, df):
        out = np.empty(len(df))
        X = df[self.cols].to_numpy(np.float64)
        for k, ix in df.groupby("k_int").indices.items():
            out[ix] = self.m[_nearest(self.m, k)].predict_proba(X[ix])[:, 1]
        return out


class SkModel:
    def __init__(self, family, features, params):
        self.family, self.cols, self.params = family, FEATURE_SETS[features], dict(params)
        self.complexity = {"logistic": 2, "hgb": 3, "xgb": 3, "lgbm": 3}[family]

    def _make(self):
        p = self.params
        if self.family == "logistic":
            return make_pipeline(StandardScaler(), LogisticRegression(C=p["C"], max_iter=2000))
        if self.family == "hgb":
            mono = None
            if p.get("monotone"):
                mono = [1 if c in ("base_logit", "z", "dist_raw") else 0 for c in self.cols]
            return HistGradientBoostingClassifier(
                learning_rate=p["lr"], max_iter=p["iters"], max_leaf_nodes=p["leaves"],
                min_samples_leaf=p["min_leaf"], l2_regularization=p.get("l2", 1.0),
                max_features=p.get("max_features", 1.0), monotonic_cst=mono,
                early_stopping=False, random_state=7)
        if self.family == "xgb":
            import xgboost as xgb
            return xgb.XGBClassifier(n_estimators=p["iters"], learning_rate=p["lr"], max_depth=p.get("depth", 3),
                                     min_child_weight=p["min_leaf"] / 10, reg_lambda=p.get("l2", 1.0),
                                     subsample=0.8, colsample_bytree=0.8, tree_method="hist",
                                     eval_metric="logloss", n_jobs=2, random_state=7)
        if self.family == "lgbm":
            import lightgbm as lgb
            return lgb.LGBMClassifier(n_estimators=p["iters"], learning_rate=p["lr"], num_leaves=p["leaves"],
                                      min_child_samples=p["min_leaf"], reg_lambda=p.get("l2", 1.0),
                                      subsample=0.8, subsample_freq=1, colsample_bytree=0.8,
                                      n_jobs=2, random_state=7, verbose=-1)
        raise ValueError(self.family)

    def fit(self, df):
        self.m = self._make()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            kw = {}
            hl = self.params.get("halflife_days")
            if hl:  # recency weighting: a row's weight halves every `hl` days back from the newest row
                age = (df["window"].max() - df["window"]).dt.total_seconds().to_numpy() / 86400.0
                w = 0.5 ** (age / hl)
                kw["sample_weight"] = w / w.mean()
            if self.family == "logistic" and kw:
                kw = {"logisticregression__sample_weight": kw["sample_weight"]}
            self.m.fit(df[self.cols].to_numpy(np.float32), df["y"].to_numpy(), **kw)
        return self

    def predict(self, df):
        return self.m.predict_proba(df[self.cols].to_numpy(np.float32))[:, 1]


class Calibrated:
    """Chronological holdout Platt calibration inside the training window."""

    def __init__(self, inner, frac=0.15):
        self.inner, self.frac = inner, frac
        self.complexity = inner.complexity + 0.5

    def fit(self, df):
        cut = df["window"].quantile(1 - self.frac)
        head, tail = df[df["window"] < cut], df[df["window"] >= cut]
        self.inner.fit(head)
        z = _logit(self.inner.predict(tail)).reshape(-1, 1)
        self.cal = LogisticRegression(C=100.0).fit(z, tail["y"].to_numpy())
        return self

    def predict(self, df):
        return self.cal.predict_proba(_logit(self.inner.predict(df)).reshape(-1, 1))[:, 1]


class PerK:
    def __init__(self, factory):
        self.factory = factory
        self.complexity = factory().complexity + 0.5

    def fit(self, df):
        self.m = {k: self.factory().fit(g) for k, g in df.groupby("k_int")}
        return self

    def predict(self, df):
        out = np.empty(len(df))
        for k, ix in df.groupby("k_int").indices.items():
            out[ix] = self.m[k].predict(df.iloc[ix])
        return out


def build(cfg: dict):
    fam = cfg["family"]
    if fam == "baseline":
        return Baseline()
    if fam == "baseline_cal":
        return BaselineCal()
    if fam == "baseline_cal2":
        return BaselineCal2()
    factory = lambda: SkModel(fam, cfg["features"], cfg["params"])  # noqa: E731
    if cfg.get("per_k"):
        model = PerK(factory)
    else:
        model = factory()
    if cfg.get("calibrated"):
        model = Calibrated(model)
    return model


HGB_GRID = {
    "h1": dict(lr=0.05, iters=200, leaves=7, min_leaf=400, l2=1.0),
    "h2": dict(lr=0.05, iters=300, leaves=15, min_leaf=800, l2=5.0),
    "h3": dict(lr=0.03, iters=400, leaves=31, min_leaf=1500, l2=10.0, max_features=0.5),
    "h4": dict(lr=0.1, iters=100, leaves=4, min_leaf=200, l2=1.0),
}


def config_grid() -> list[dict]:
    """The pre-declared experiment grid (>= 100 configurations incl. ensembles)."""
    cfgs = [dict(name="baseline_rw", family="baseline", features="base", window="12m"),
            dict(name="baseline_cal", family="baseline_cal", features="base", window="12m"),
            dict(name="baseline_cal2", family="baseline_cal2", features="base", window="12m")]
    sets = list(FEATURE_SETS)
    for fs in sets:
        for C in (0.001, 0.01, 0.1, 1.0):
            cfgs.append(dict(name=f"lr_{fs}_C{C}", family="logistic", features=fs, params=dict(C=C), window="12m"))
        cfgs.append(dict(name=f"lr_{fs}_C0.01_exp", family="logistic", features=fs, params=dict(C=0.01), window="expanding"))
        cfgs.append(dict(name=f"lr_{fs}_C0.01_6m", family="logistic", features=fs, params=dict(C=0.01), window="6m"))
        cfgs.append(dict(name=f"lr_{fs}_C0.01_cal", family="logistic", features=fs, params=dict(C=0.01), window="12m", calibrated=True))
        for hk, hp in HGB_GRID.items():
            cfgs.append(dict(name=f"hgb_{fs}_{hk}", family="hgb", features=fs, params=hp, window="12m"))
        cfgs.append(dict(name=f"hgb_{fs}_h1_mono", family="hgb", features=fs, params={**HGB_GRID["h1"], "monotone": True}, window="12m"))
        cfgs.append(dict(name=f"hgb_{fs}_h1_cal", family="hgb", features=fs, params=HGB_GRID["h1"], window="12m", calibrated=True))
        cfgs.append(dict(name=f"hgb_{fs}_h1_6m", family="hgb", features=fs, params=HGB_GRID["h1"], window="6m"))
    for fs in ("base", "levels", "all"):
        cfgs.append(dict(name=f"lr_{fs}_C0.01_perk", family="logistic", features=fs, params=dict(C=0.01), window="12m", per_k=True))
        cfgs.append(dict(name=f"hgb_{fs}_h4_perk", family="hgb", features=fs, params=HGB_GRID["h4"], window="12m", per_k=True))
    cfgs.append(dict(name="hgb_all_h1_exp", family="hgb", features="all", params=HGB_GRID["h1"], window="expanding"))
    # follow-up experiments added AFTER the 2026 holdout was first evaluated (see README "Follow-up")
    for hl in (90, 180, 365):
        cfgs.append(dict(name=f"hgb_all_h1_exp_hl{hl}", family="hgb", features="all",
                         params={**HGB_GRID["h1"], "halflife_days": hl}, window="expanding", followup=True))
    if HAS_XGB:
        for fs in ("base", "levels", "all"):
            cfgs.append(dict(name=f"xgb_{fs}", family="xgb", features=fs, params=dict(lr=0.05, iters=300, depth=3, min_leaf=400), window="12m"))
    if HAS_LGBM:
        for fs in ("base", "levels", "all"):
            cfgs.append(dict(name=f"lgbm_{fs}", family="lgbm", features=fs, params=HGB_GRID["h1"], window="12m"))
    return cfgs


def ensemble_specs(names: set) -> list[dict]:
    """Ensembles are combinations of base configs' out-of-sample predictions."""
    specs = []
    for fs in FEATURE_SETS:
        a, b = f"lr_{fs}_C0.01", f"hgb_{fs}_h1"
        if a in names and b in names:
            specs.append(dict(name=f"ens_mean_{fs}", members=[a, b], how="mean"))
            specs.append(dict(name=f"ens_logit_{fs}", members=[a, b], how="logit_mean"))
    allm = [n for n in names if n.startswith(("lr_", "hgb_")) and n.count("_") == 2]
    specs.append(dict(name="ens_all_lr_hgb", members=sorted(allm), how="logit_mean"))
    specs.append(dict(name="ens_stack_all", members=["baseline_cal2", "lr_all_C0.01", "hgb_all_h1", "hgb_levels_h1"], how="stack"))
    specs.append(dict(name="ens_stack_levels", members=["baseline_cal2", "lr_levels_C0.01", "hgb_levels_h1"], how="stack"))
    return [s for s in specs if all(m in names for m in s["members"])]


def combine(preds: list[np.ndarray], how: str) -> np.ndarray:
    P = np.vstack(preds)
    if how == "mean":
        return P.mean(0)
    if how == "logit_mean":
        return expit(_logit(P).mean(0))
    raise ValueError(how)
