"""Model zoo. Every model exposes:

    kind            "batch" (refit at each walk-forward fold) or "online" (keeps learning from resolved labels)
    fit(X, y)       train on data whose labels were known before the fold started
    predict_proba(X) -> P(up) as a 1-D array
    update(X, y)    online learning from newly RESOLVED labels (no-op for batch models)
"""
from .batch import BaseRate, LogisticBaseline, MomentumLogit, GradientBoosting, NeuralNet, OPTIONAL_GBMS
from .online import OnlineLogistic, OnlineNeuralNet, SlidingWindowGBM

REGISTRY = {
    "base_rate": BaseRate,
    "momentum_logit": MomentumLogit,
    "logistic": LogisticBaseline,
    "gbm": GradientBoosting,
    "mlp": NeuralNet,
    "online_logistic": OnlineLogistic,
    "online_mlp": OnlineNeuralNet,
    "sliding_gbm": SlidingWindowGBM,
    **OPTIONAL_GBMS,
}


def build(name, features, seed=0, **params):
    if name not in REGISTRY:
        raise KeyError(f"unknown model {name!r}; available: {sorted(REGISTRY)}")
    return REGISTRY[name](features=features, seed=seed, **params)
