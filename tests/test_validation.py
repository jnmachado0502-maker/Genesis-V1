import numpy as np
import pandas as pd

from btc15m import backtest, validation as V


def _rows():
    w = pd.date_range("2022-01-01", "2024-12-31", freq="15min", tz="UTC")
    return pd.DataFrame(dict(window=w))


def test_walk_forward_embargo_and_disjoint_tests():
    rows = _rows()
    starts = pd.date_range("2023-01-01", "2024-07-01", freq="6MS", tz="UTC")
    seen = np.zeros(len(rows), bool)
    for window in ("6m", "12m", "expanding"):
        seen[:] = False
        for i, tr, te in V.walk_forward(rows, starts, 6, window):
            t0 = rows.window[te].min()
            assert (rows.window[tr] + pd.Timedelta(minutes=15)).max() < t0 - pd.Timedelta("1D")
            assert not (seen & te).any()
            seen |= te
            assert not (tr & te).any()


def test_bootstrap_sign():
    rng = np.random.default_rng(0)
    day = np.repeat(np.arange(200), 50)
    a = rng.normal(0, 1, len(day))
    d = V.block_bootstrap_diff(a - 0.5, a, day, reps=300)
    assert d["hi"] < 0 and abs(d["mean"] + 0.5) < 1e-9


def test_backtest_no_edge_no_trades_and_fee_math():
    df = pd.DataFrame(dict(window=pd.date_range("2025-01-01", periods=4, freq="15min", tz="UTC"),
                           k_int=0, day=pd.Timestamp("2025-01-01", tz="UTC"), y=[1, 0, 1, 0]))
    t, s = backtest.simulate(df, np.full(4, 0.5), np.full(4, 0.5))
    assert s["trades"] == 0
    t, s = backtest.simulate(df, np.full(4, 0.9), np.full(4, 0.5), half_spread=0.005)
    # buys YES at 0.51 ask, fee ceil(0.07*.51*.49*100)/100 = 0.02
    assert s["trades"] == 4
    assert abs(t.pnl.sum() - (2 * 1 - 4 * 0.51 - 4 * 0.02)) < 1e-9
