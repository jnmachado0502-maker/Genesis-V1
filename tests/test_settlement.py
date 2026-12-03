import numpy as np

from btc15m import features
from btc15m.settlement import remaining_variance_minutes, settle, taker_fee


def test_ties_resolve_yes_and_rounding():
    assert settle(np.array([100.004]), np.array([100.0]))[0] == 1  # rounds to 100.00 -> tie -> YES
    assert settle(np.array([99.994]), np.array([100.0]))[0] == 0
    assert np.isnan(settle(np.array([np.nan]), np.array([1.0]))[0])


def test_fee_schedule():
    assert abs(taker_fee(0.50, round_up_cent=False) - 0.0175) < 1e-12
    assert taker_fee(0.50) == 0.02
    assert taker_fee(0.90) == 0.01
    assert taker_fee(0.99) == 0.01
    assert taker_fee(0.50, contracts=10) == 0.18  # 0.175 -> 0.18


def test_remaining_variance():
    assert remaining_variance_minutes(0) == 14 + 1 / 3
    assert remaining_variance_minutes(14) == 1 / 3


def test_strike_and_label_use_kalshi_minutes(minutes):
    mf = features.minute_features(minutes)
    rows = features.build_rows(minutes, mf, ks=(0,))
    r = rows.iloc[5]
    T = r["window"]
    avg = (minutes[["open", "high", "low", "close"]].sum(1) / 4)
    K = avg.loc[T - np.timedelta64(1, "m")]
    F = avg.loc[T + np.timedelta64(14, "m")]
    assert abs(r["strike"] - K) < 1e-9
    assert r["y"] == float(round(F, 2) >= round(K, 2))


def test_normalize_accepts_string_unix_timestamps():
    import pandas as pd
    from btc15m import data
    raw = pd.DataFrame(dict(timestamp=["1796196000", "1796196060"], open=["1", "1"], high=["2", "2"],
                            low=["1", "1"], close=["2", "1"], volume=["0.5", "0.1"]))
    m = data.normalize(raw)
    assert str(m.index[0]) == "2026-12-02 06:40:00+00:00" and len(m) == 2
