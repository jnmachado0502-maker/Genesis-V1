"""Model degradation and distribution-shift detection.

* PageHinkley    - detects a sustained INCREASE in a stream (e.g. a model's log loss)
* WindowDrift    - ADWIN-style check: mean of the last `w` values vs the previous `w`, Hoeffding bound
* FeatureShift   - Population Stability Index (PSI) of each feature, recent window vs the training reference,
                   with bins from training quantiles; PSI > 0.25 is the usual "significant shift" threshold
* Degradation    - recent log loss of a model vs the base-rate baseline on the same resolved predictions
"""
from __future__ import annotations

import collections
import math

import numpy as np


class PageHinkley:
    def __init__(self, delta=0.005, threshold=8.0, min_n=100):
        self.delta, self.threshold, self.min_n = delta, threshold, min_n
        self.reset()

    def reset(self):
        self.n = 0; self.mean = 0.0; self.cum = 0.0; self.min_cum = 0.0

    def update(self, x) -> bool:
        self.n += 1
        self.mean += (x - self.mean) / self.n
        self.cum += x - self.mean - self.delta
        self.min_cum = min(self.min_cum, self.cum)
        if self.n >= self.min_n and self.cum - self.min_cum > self.threshold:
            stat = self.cum - self.min_cum
            self.reset()
            self.last_stat = stat
            return True
        return False


class WindowDrift:
    def __init__(self, w=300, confidence=0.002, value_range=4.0):
        self.w, self.delta, self.R = w, confidence, value_range
        self.buf = collections.deque(maxlen=2 * w)

    def update(self, x) -> bool:
        self.buf.append(x)
        if len(self.buf) < 2 * self.w:
            return False
        a = np.fromiter(self.buf, float)
        old, new = a[: self.w], a[self.w:]
        eps = self.R * math.sqrt(math.log(2 / self.delta) / self.w)      # Hoeffding bound for two means
        self.last_diff = float(new.mean() - old.mean())
        if abs(self.last_diff) > eps:
            self.buf.clear()
            return True
        return False


class FeatureShift:
    def __init__(self, reference, features, bins=10, threshold=0.25):
        self.features, self.threshold = list(features), threshold
        self.edges = {}
        self.ref = {}
        for f in self.features:
            x = np.asarray(reference[f], float)
            x = x[np.isfinite(x)]
            e = np.unique(np.quantile(x, np.linspace(0, 1, bins + 1)))
            e[0], e[-1] = -np.inf, np.inf
            self.edges[f] = e
            self.ref[f] = np.histogram(x, e)[0] / max(1, len(x))

    def psi(self, recent) -> dict:
        out = {}
        for f in self.features:
            x = np.asarray(recent[f], float); x = x[np.isfinite(x)]
            if len(x) < 50:
                continue
            q = np.histogram(x, self.edges[f])[0] / len(x)
            p = self.ref[f]
            pp, qq = np.clip(p, 1e-4, None), np.clip(q, 1e-4, None)
            out[f] = float(np.sum((qq - pp) * np.log(qq / pp)))
        return out

    def shifted(self, recent):
        return {f: v for f, v in self.psi(recent).items() if v > self.threshold}


def degradation(model_losses, base_losses, min_n=200):
    """Is the model's recent log loss significantly WORSE than the base rate's on the same samples?"""
    a, b = np.asarray(model_losses), np.asarray(base_losses)
    if len(a) < min_n:
        return None
    d = a - b
    se = d.std(ddof=1) / math.sqrt(len(d))
    return dict(diff=float(d.mean()), se=float(se), degraded=bool(d.mean() > 2 * se))
