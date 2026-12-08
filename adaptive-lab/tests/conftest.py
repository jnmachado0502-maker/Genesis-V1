import sys
import warnings
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore", category=UserWarning)

from adaptive_lab import data  # noqa: E402
from adaptive_lab.walkforward import Config  # noqa: E402

FAST = dict(min_train_days=6, fold_days=2, holdout_days=2, drift_check_every=96, thresholds=(0.0, 0.02),
            model_params={"mlp": {"epochs": 3}, "online_mlp": {"warm_epochs": 1}, "sliding_gbm": {"window": 800, "every": 96},
                          "gbm": {"max_iter": 30}},
            ensemble=dict(eta=2.0, discount=0.99, window=200), online_batch=32)


@pytest.fixture(scope="session")
def bars():
    """14 days of synthetic bars (tests only - never used for reported results)."""
    return data.synthetic(n_minutes=60 * 24 * 14, seed=1)


@pytest.fixture
def fast_cfg(bars):
    return Config.from_dict(dict(FAST, since=str(bars.index[0])))
