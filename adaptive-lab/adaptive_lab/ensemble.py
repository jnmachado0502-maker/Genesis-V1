"""Reliability-weighted ensemble.

Weights follow the exponentially weighted forecaster ("Hedge"): w_m ∝ exp(-eta * L_m), where L_m is member m's
discounted cumulative log loss on RESOLVED predictions only. Reliability of each member is tracked as its
recent log loss, accuracy and calibration error (ECE) on resolved predictions. Uncertainty of the ensemble is the
weighted spread (standard deviation) of the members' probabilities.
"""
from __future__ import annotations

import collections

import numpy as np

EPS = 1e-4


def logloss(p, y):
    p = np.clip(p, EPS, 1 - EPS)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


class ReliabilityEnsemble:
    def __init__(self, members, eta=2.0, discount=0.995, window=500):
        self.members = list(members)
        self.eta, self.discount, self.window = eta, discount, window
        self.L = np.zeros(len(self.members))
        self.hist = {m: collections.deque(maxlen=window) for m in self.members}   # (p, y) resolved
        self.n_resolved = 0

    def weights(self):
        z = -self.eta * (self.L - self.L.min())
        w = np.exp(z)
        return w / w.sum()

    def combine(self, P: dict):
        """P: member -> probability (scalar). Returns (p_ensemble, uncertainty, weights dict)."""
        w = self.weights()
        p = np.array([P[m] for m in self.members])
        mean = float(np.dot(w, p))
        sd = float(np.sqrt(np.dot(w, (p - mean) ** 2)))
        return mean, sd, dict(zip(self.members, w.round(4)))

    def resolve(self, P: dict, y: float):
        """Called once the label of a past prediction is known."""
        losses = np.array([logloss(P[m], y) for m in self.members])
        self.L = self.discount * self.L + losses
        for m in self.members:
            self.hist[m].append((P[m], y))
        self.n_resolved += 1

    def reliability(self):
        out = {}
        for m in self.members:
            h = np.array(self.hist[m])
            if len(h) < 20:
                out[m] = dict(n=len(h)); continue
            p, y = h[:, 0], h[:, 1]
            out[m] = dict(n=len(h), logloss=float(logloss(p, y).mean()), accuracy=float(((p >= 0.5) == (y == 1)).mean()),
                          ece=float(ece(p, y)))
        return out

    def state(self):
        return dict(members=self.members, eta=self.eta, discount=self.discount, L=self.L.tolist(), n_resolved=self.n_resolved)


def ece(p, y, bins=10):
    p, y = np.asarray(p), np.asarray(y)
    edges = np.linspace(0, 1, bins + 1)
    idx = np.clip(np.digitize(p, edges) - 1, 0, bins - 1)
    tot = 0.0
    for b in range(bins):
        m = idx == b
        if m.any():
            tot += m.mean() * abs(p[m].mean() - y[m].mean())
    return tot
