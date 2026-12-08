"""Online (adaptive) models. They learn from each label as soon as it is RESOLVED, never earlier."""
from __future__ import annotations

import copy

import numpy as np
from sklearn.neural_network import MLPClassifier
from sklearn.preprocessing import StandardScaler

from .batch import EPS, GradientBoosting, _Base


class OnlineLogistic(_Base):
    """Logistic regression trained by stochastic gradient descent, one resolved label at a time.

    A constant learning rate gives exponential forgetting (recent observations weigh more), and the feature
    scaling is updated online with exponentially weighted means/variances, so the model follows drifting
    markets. Warm-started on the training fold."""
    kind = "online"

    def fit(self, X, y):
        Xn = self._X(X); y = np.asarray(y, float)
        self.lr = self.params.get("lr", 0.01); self.l2 = self.params.get("l2", 1e-3); self.decay = self.params.get("scale_decay", 1e-3)
        self.mu = Xn.mean(0); self.var = Xn.var(0) + 1e-12
        self.w = np.zeros(Xn.shape[1]); self.b = 0.0
        rng = np.random.default_rng(self.seed)
        for _ in range(self.params.get("warm_epochs", 2)):
            for i in rng.permutation(len(Xn)):
                self._step(Xn[i], y[i], update_scale=False)
        self.n_updates = 0; self.fitted = True
        return self

    def _z(self, x):
        return (x - self.mu) / np.sqrt(self.var)

    def _step(self, x, y, update_scale=True):
        if update_scale:
            d = self.decay
            self.mu = (1 - d) * self.mu + d * x
            self.var = (1 - d) * self.var + d * (x - self.mu) ** 2 + 1e-12
        z = self._z(x)
        p = 1 / (1 + np.exp(-(z @ self.w + self.b)))
        g = p - y
        self.w -= self.lr * (g * z + self.l2 * self.w)
        self.b -= self.lr * g

    def predict_proba(self, X):
        self._check()
        z = (self._X(X) - self.mu) / np.sqrt(self.var)
        return np.clip(1 / (1 + np.exp(-(z @ self.w + self.b))), EPS, 1 - EPS)

    def update(self, X, y):
        for x, t in zip(self._X(X), np.asarray(y, float)):
            self._step(x, t); self.n_updates += 1
        return self


class OnlineNeuralNet(_Base):
    """MLP that keeps training (partial_fit) on mini-batches of newly resolved labels."""
    kind = "online"

    def fit(self, X, y):
        Xn = self._X(X); y = np.asarray(y)
        self.scaler = StandardScaler().fit(Xn)
        self.m = MLPClassifier(hidden_layer_sizes=tuple(self.params.get("hidden", (32, 16))), alpha=self.params.get("alpha", 1e-3),
                               learning_rate_init=self.params.get("lr", 5e-4), batch_size=256, random_state=self.seed)
        Z = self.scaler.transform(Xn)
        rng = np.random.default_rng(self.seed)
        for _ in range(self.params.get("warm_epochs", 8)):
            for chunk in np.array_split(rng.permutation(len(Z)), max(1, len(Z) // 2048)):
                self.m.partial_fit(Z[chunk], y[chunk], classes=np.array([0.0, 1.0]))
        self.n_updates = 0; self.fitted = True
        return self

    def predict_proba(self, X):
        self._check(); return self.m.predict_proba(self.scaler.transform(self._X(X)))[:, 1]

    def update(self, X, y):
        if len(X):
            self.m.partial_fit(self.scaler.transform(self._X(X)), np.asarray(y), classes=np.array([0.0, 1.0]))
            self.n_updates += len(X)
        return self


class SlidingWindowGBM(_Base):
    """Adaptive gradient boosting: refit on the most recent `window` RESOLVED samples every `every` labels."""
    kind = "online"

    def fit(self, X, y):
        self.window = self.params.get("window", 20000); self.every = self.params.get("every", 2880)
        Xn = self._X(X)[-self.window:]; yn = np.asarray(y)[-self.window:]
        self.buf_X, self.buf_y = list(Xn), list(yn)
        self.m = GradientBoosting(range(Xn.shape[1]), seed=self.seed).fit(Xn, yn)
        self.since = 0; self.refits = 0; self.fitted = True
        return self

    def predict_proba(self, X):
        self._check(); return self.m.predict_proba(self._X(X))

    def update(self, X, y):
        Xn = self._X(X)
        self.buf_X.extend(Xn); self.buf_y.extend(np.asarray(y))
        if len(self.buf_X) > self.window:
            del self.buf_X[: len(self.buf_X) - self.window]; del self.buf_y[: len(self.buf_y) - self.window]
        self.since += len(Xn)
        if self.since >= self.every:
            self.m = GradientBoosting(range(len(self.features)), seed=self.seed).fit(np.array(self.buf_X), np.array(self.buf_y))
            self.since = 0; self.refits += 1
        return self

    def __deepcopy__(self, memo):  # buffers can be large; checkpoints keep them
        new = self.__class__.__new__(self.__class__)
        new.__dict__ = {k: copy.deepcopy(v, memo) for k, v in self.__dict__.items()}
        return new
