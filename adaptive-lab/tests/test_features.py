import numpy as np
import pandas as pd
import pytest

from adaptive_lab.features import FEATURES, RegimeDetector, make_samples, minute_features


def test_features_are_causal(bars):
    """Changing the future must not change any feature at or before t."""
    t = bars.index[5000]
    f1 = minute_features(bars).loc[:t]
    fut = bars.copy()
    fut.loc[fut.index > t, ["open", "high", "low", "close"]] *= 1.5
    f2 = minute_features(fut).loc[:t]
    pd.testing.assert_frame_equal(f1, f2)


def test_label_alignment(bars):
    S = make_samples(bars, horizon=15)
    t = S.index[10]
    c = bars.close
    expect = np.log(c.loc[t + pd.Timedelta(minutes=15)] / c.loc[t])
    assert S.at[t, "ret"] == pytest.approx(expect)
    assert S.at[t, "y"] == float(expect > 0)
    assert S.at[t, "label_time"] == t + pd.Timedelta(minutes=15)
    assert (S.label_time > S.index).all()
    assert set(FEATURES) <= set(S.columns)


def test_decisions_are_spaced_by_horizon(bars):
    S = make_samples(bars, horizon=15)
    assert (S.index.to_series().diff().dropna() >= pd.Timedelta(minutes=15)).all()


def test_stale_bars_dropped(bars):
    b = bars.copy()
    S0 = make_samples(b, horizon=15)
    t = S0.index[50]
    b.loc[t + pd.Timedelta(minutes=15), "stale"] = True        # a gap-filled bar...
    S1 = make_samples(b, horizon=15)
    # ...removes the decision whose LABEL it is and the decision whose FEATURE time it is
    assert t not in S1.index and t + pd.Timedelta(minutes=15) not in S1.index and len(S1) == len(S0) - 2


def test_keep_unlabeled_rows(bars):
    S = make_samples(bars, horizon=15, keep_unlabeled=True)
    assert S.y.isna().sum() >= 1 and (S[S.y.isna()].label_time > bars.index[-1]).all()
    assert S.y.notna().sum() == len(make_samples(bars, horizon=15))


def test_regime_detector_needs_fit_and_uses_train_thresholds(bars):
    S = make_samples(bars, horizon=15)
    r = RegimeDetector()
    with pytest.raises(RuntimeError):
        r.predict(S)
    tr = S.iloc[: len(S) // 2]
    r.fit(tr)
    assert r.vol_thr == pytest.approx(np.nanquantile(tr.vol60, 0.8))
    lab = r.predict(S)
    assert set(lab) <= {"trending", "sideways", "volatile"}
    assert (lab[(S.vol60 >= r.vol_thr).to_numpy()] == "volatile").all()
