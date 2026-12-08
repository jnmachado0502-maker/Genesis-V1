"""Batch models: statistical baselines, gradient boosting and a neural network."""
from __future__ import annotations

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.neural_network import MLPClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

EPS = 1e-4


class _Base:
    kind = "batch"

    def __init__(self, features, seed=0, **params):
        self.features, self.seed, self.params = list(features), seed, params
        self.input_features = list(features)     # column order expected for plain arrays
        self.fitted = False

    def _X(self, X):
        if hasattr(X, "loc"):
            return X[self.features].to_numpy(np.float64)
        X = np.asarray(X, np.float64)
        if X.ndim != 2:
            raise ValueError("expected a 2-D feature array")
        if X.shape[1] == len(self.features):
            return X
        if X.shape[1] == len(self.input_features):
            return X[:, [self.input_features.index(f) for f in self.features]]
        raise ValueError(f"{type(self).__name__}: got {X.shape[1]} columns, expected {len(self.features)} or {len(self.input_features)}")

    def update(self, X, y):           # batch models only learn at fold boundaries
        return self

    def _check(self):
        if not self.fitted:
            raise RuntimeError(f"{type(self).__name__} is not fitted")


class BaseRate(_Base):
    """Statistical baseline: the training share of up-moves (close to 50%)."""

    def fit(self, X, y):
        self.p = float(np.clip(np.mean(y), EPS, 1 - EPS)); self.fitted = True; return self

    def predict_proba(self, X):
        self._check(); return np.full(len(X), self.p)


class LogisticBaseline(_Base):
    """Statistical baseline: L2 logistic regression on all standardised features."""

    def fit(self, X, y):
        self.m = make_pipeline(StandardScaler(), LogisticRegression(C=self.params.get("C", 0.1), max_iter=500))
        self.m.fit(self._X(X), y); self.fitted = True; return self

    def predict_proba(self, X):
        self._check(); return self.m.predict_proba(self._X(X))[:, 1]


class MomentumLogit(LogisticBaseline):
    """Statistical baseline: logistic regression on two classic signals (15- and 60-minute momentum)."""

    def __init__(self, features, seed=0, **params):
        super().__init__([f for f in ("r15", "r60") if f in features], seed, **params)
        self.input_features = list(features)


class GradientBoosting(_Base):
    """Gradient-boosted trees (scikit-learn HistGradientBoosting). Fixed iterations: no early stopping, so no
    random validation split inside a time series."""

    def fit(self, X, y):
        p = dict(learning_rate=0.05, max_iter=250, max_leaf_nodes=15, min_samples_leaf=300, l2_regularization=1.0)
        p.update({k: v for k, v in self.params.items() if k in p})
        self.m = HistGradientBoostingClassifier(random_state=self.seed, early_stopping=False, **p)
        self.m.fit(self._X(X), y); self.fitted = True; return self

    def predict_proba(self, X):
        self._check(); return self.m.predict_proba(self._X(X))[:, 1]


class NeuralNet(_Base):
    """Small feed-forward neural network (MLP). Early stopping holds out the LAST 10% of the training data
    in time (not a random split)."""

    def fit(self, X, y):
        Xn = self._X(X); y = np.asarray(y)
        cut = int(len(Xn) * 0.9)
        self.scaler = StandardScaler().fit(Xn[:cut])
        best, best_loss = None, np.inf
        m = MLPClassifier(hidden_layer_sizes=tuple(self.params.get("hidden", (32, 16))), alpha=self.params.get("alpha", 1e-3),
                          learning_rate_init=1e-3, batch_size=256, random_state=self.seed, max_iter=1, warm_start=True)
        import warnings
        from sklearn.exceptions import ConvergenceWarning
        patience = 0
        for epoch in range(self.params.get("epochs", 40)):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", ConvergenceWarning)
                m.fit(self.scaler.transform(Xn[:cut]), y[:cut])
            p = np.clip(m.predict_proba(self.scaler.transform(Xn[cut:]))[:, 1], EPS, 1 - EPS)
            loss = -np.mean(y[cut:] * np.log(p) + (1 - y[cut:]) * np.log(1 - p))
            if loss < best_loss - 1e-5:
                import copy
                best, best_loss, patience = copy.deepcopy(m), loss, 0
            else:
                patience += 1
                if patience >= 5:
                    break
        self.m = best or m; self.epochs_used = epoch + 1; self.fitted = True
        return self

    def predict_proba(self, X):
        self._check(); return self.m.predict_proba(self.scaler.transform(self._X(X)))[:, 1]


# LightGBM / XGBoost are used only if installed (they are optional dependencies).
OPTIONAL_GBMS = {}
try:  # pragma: no cover - depends on the environment
    import lightgbm as _lgb

    class LightGBM(_Base):
        def fit(self, X, y):
            self.m = _lgb.LGBMClassifier(n_estimators=250, learning_rate=0.05, num_leaves=15, min_child_samples=300,
                                         reg_lambda=1.0, random_state=self.seed, verbose=-1)
            self.m.fit(self._X(X), y); self.fitted = True; return self

        def predict_proba(self, X):
            self._check(); return self.m.predict_proba(self._X(X))[:, 1]
    OPTIONAL_GBMS["lightgbm"] = LightGBM
except ImportError:
    pass
try:  # pragma: no cover
    import xgboost as _xgb

    class XGBoost(_Base):
        def fit(self, X, y):
            self.m = _xgb.XGBClassifier(n_estimators=250, learning_rate=0.05, max_depth=4, min_child_weight=50,
                                        reg_lambda=1.0, random_state=self.seed, verbosity=0)
            self.m.fit(self._X(X), y); self.fitted = True; return self

        def predict_proba(self, X):
            self._check(); return self.m.predict_proba(self._X(X))[:, 1]
    OPTIONAL_GBMS["xgboost"] = XGBoost
except ImportError:
    pass
