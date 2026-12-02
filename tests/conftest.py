import pathlib
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))


def synthetic_minutes(n=6000, seed=0, start="2025-01-01"):
    """Random-walk candles for SOFTWARE tests only (not market evidence)."""
    rng = np.random.default_rng(seed)
    t = pd.date_range(start, periods=n, freq="min", tz="UTC")
    c = 60000 * np.exp(np.cumsum(rng.normal(0, 5e-4, n)))
    o = np.r_[c[0], c[:-1]]
    h = np.maximum(o, c) * (1 + rng.uniform(0, 3e-4, n))
    l = np.minimum(o, c) * (1 - rng.uniform(0, 3e-4, n))
    v = rng.exponential(1.0, n)
    return pd.DataFrame(dict(timestamp=t, open=o, high=h, low=l, close=c, volume=v))


@pytest.fixture
def minutes():
    from btc15m import data
    return data.normalize(synthetic_minutes())
