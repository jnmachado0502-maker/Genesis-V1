"""Leakage tests: changing the future must not change any feature of a row
whose information set ends before the change."""
import numpy as np
import pandas as pd

from btc15m import data, features
from tests.conftest import synthetic_minutes

FEATS = sorted(set(features.FEATURE_SETS["all"]) | {"p_base", "strike"})


def _rows(raw):
    m = data.normalize(raw)
    return features.build_rows(m, features.minute_features(m), ks=(0, 5, 10))


def test_future_perturbation_does_not_change_past_features():
    raw = synthetic_minutes(n=5000, seed=1)
    cut = 4000
    alt = raw.copy()
    alt.loc[cut:, ["open", "high", "low", "close"]] *= 1.03
    alt.loc[cut:, "volume"] *= 7
    a, b = _rows(raw), _rows(alt)
    t_cut = raw.timestamp.iloc[cut]
    asof = a["window"] + pd.to_timedelta(a["k_int"] - 1, unit="min")
    keep = (asof < t_cut).to_numpy()
    assert keep.sum() > 100
    pd.testing.assert_frame_equal(a.loc[keep, FEATS].reset_index(drop=True), b.loc[keep, FEATS].reset_index(drop=True))
    # the label of a window that ends after the cut is allowed to change, features are not
    ends_after = (a["window"] + pd.Timedelta(minutes=15) > t_cut).to_numpy()
    assert (keep & ends_after).sum() > 0


def test_one_row_per_window_and_k():
    r = _rows(synthetic_minutes(n=4000, seed=2))
    assert not r.duplicated(["window", "k_int"]).any()
    assert set(r.k_int.unique()) == {0, 5, 10}


def test_live_row_matches_research_row():
    """The paper trader's single-row path must equal the batch path."""
    m = data.normalize(synthetic_minutes(n=4000, seed=3))
    batch = features.build_rows(m, features.minute_features(m), ks=(5,))
    T = batch["window"].iloc[-3]
    upto = m[m.index <= T + pd.Timedelta(minutes=4)]
    live = features.build_rows(upto, features.minute_features(upto), ks=(5,), require_label=False)
    live = live[live["window"] == T]
    exp = batch[batch["window"] == T]
    np.testing.assert_allclose(live[FEATS].to_numpy(float), exp[FEATS].to_numpy(float), rtol=1e-5, atol=1e-5)
