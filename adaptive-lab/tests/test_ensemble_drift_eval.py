import numpy as np
import pandas as pd
import pytest

from adaptive_lab import drift
from adaptive_lab.ensemble import ReliabilityEnsemble, ece, logloss
from adaptive_lab.evaluation import auc, day_bootstrap, drawdown, evaluate, reliability_table, strategy


# ---------------- ensemble
def test_ensemble_moves_weight_to_the_reliable_member():
    rng = np.random.default_rng(0)
    e = ReliabilityEnsemble(["good", "bad"], eta=2.0, discount=0.995)
    assert np.allclose(e.weights(), [0.5, 0.5])
    for _ in range(400):
        y = float(rng.random() < 0.5)
        e.resolve({"good": 0.7 if y else 0.3, "bad": 0.3 if y else 0.7}, y)
    w = e.weights()
    assert w[0] > 0.99
    p, sd, ws = e.combine({"good": 0.6, "bad": 0.4})
    assert p == pytest.approx(0.6, abs=0.01) and sd >= 0 and set(ws) == {"good", "bad"}
    rel = e.reliability()
    assert rel["good"]["logloss"] < rel["bad"]["logloss"]


def test_ensemble_weights_only_change_on_resolve():
    e = ReliabilityEnsemble(["a", "b"])
    for _ in range(10):
        e.combine({"a": 0.9, "b": 0.1})            # predictions alone never move weights
    assert np.allclose(e.weights(), [0.5, 0.5])


def test_logloss_and_ece():
    assert logloss(0.5, 1) == pytest.approx(np.log(2))
    p = np.full(1000, 0.7); y = np.r_[np.ones(700), np.zeros(300)]
    assert ece(p, y) == pytest.approx(0.0, abs=1e-12)
    assert ece(np.full(1000, 0.9), y) == pytest.approx(0.2)


# ---------------- drift
def test_page_hinkley_fires_on_shift_not_on_noise():
    rng = np.random.default_rng(0)
    ph = drift.PageHinkley()
    assert not any(ph.update(x) for x in rng.normal(0.69, 0.05, 2000))
    ph = drift.PageHinkley()
    for x in rng.normal(0.69, 0.05, 500):
        ph.update(x)
    assert any(ph.update(x) for x in rng.normal(0.80, 0.05, 500))


def test_window_drift():
    rng = np.random.default_rng(1)
    wd = drift.WindowDrift(w=200)
    assert not any(wd.update(x) for x in rng.normal(0.69, 0.1, 1000))
    assert any(wd.update(x) for x in np.r_[rng.normal(0.69, 0.1, 400), rng.normal(1.6, 0.1, 400)])


def test_feature_shift_psi():
    rng = np.random.default_rng(2)
    ref = pd.DataFrame({"a": rng.normal(0, 1, 5000), "b": rng.normal(0, 1, 5000)})
    fs = drift.FeatureShift(ref, ["a", "b"])
    same = pd.DataFrame({"a": rng.normal(0, 1, 1000), "b": rng.normal(0, 1, 1000)})
    moved = pd.DataFrame({"a": rng.normal(2, 1, 1000), "b": rng.normal(0, 1, 1000)})
    assert fs.shifted(same) == {}
    assert list(fs.shifted(moved)) == ["a"]


def test_degradation():
    rng = np.random.default_rng(3)
    base = rng.normal(0.693, 0.05, 500)
    assert drift.degradation(base + 0.05, base)["degraded"]
    assert not drift.degradation(base - 0.01, base)["degraded"]
    assert drift.degradation(base[:50], base[:50]) is None


# ---------------- evaluation
def test_strategy_costs_and_drawdown():
    p = np.array([0.6, 0.4, 0.5, 0.52])
    r = np.array([0.01, 0.01, 0.01, -0.02])
    pos, pnl = strategy(p, r, threshold=0.0, cost_bps=10)
    assert pos.tolist() == [1, -1, 0, 1]
    np.testing.assert_allclose(pnl, [0.01 - 0.001, -0.01 - 0.001, 0.0, -0.02 - 0.001])
    pos2, _ = strategy(p, r, threshold=0.05)
    assert pos2.tolist() == [1, -1, 0, 0]
    eq, dd, mdd = drawdown(pnl)
    np.testing.assert_allclose(eq, [0.009, -0.002, -0.002, -0.023])
    np.testing.assert_allclose(dd, [0.0, -0.011, -0.011, -0.032])
    assert mdd == pytest.approx(-0.032)


def test_auc_and_reliability():
    assert auc([0.1, 0.2, 0.8, 0.9], [0, 0, 1, 1]) == 1.0
    assert auc([0.9, 0.8, 0.2, 0.1], [0, 0, 1, 1]) == 0.0
    t = reliability_table([0.15, 0.15, 0.75], [0, 1, 1])
    assert [r["n"] for r in t] == [2, 1]


def test_day_bootstrap_ci_contains_mean():
    rng = np.random.default_rng(4)
    days = np.repeat(np.arange(60), 50); x = rng.normal(1.0, 1.0, len(days))
    lo, hi = day_bootstrap(days, x)
    assert lo < x.mean() < hi


def test_evaluate_reports_everything():
    rng = np.random.default_rng(5)
    t = pd.date_range("2024-01-01", periods=2000, freq="15min", tz="UTC")
    y = (rng.random(2000) < 0.5).astype(float)
    df = pd.DataFrame(dict(time=t.astype(str), p_up=np.clip(0.5 + rng.normal(0, 0.02, 2000), 0.01, 0.99), y=y,
                           ret=np.where(y == 1, 1, -1) * 0.001, regime="sideways", uncertainty=0.01))
    base = df.assign(p_up=0.5)
    m = evaluate(df, base=base, thresholds=(0.0,), cost_bps=10)
    for k in ("accuracy", "accuracy_ci", "logloss", "brier", "ece", "auc", "logloss_vs_base", "logloss_vs_base_ci",
              "uncertainty_error_corr", "strategies", "by_regime", "reliability"):
        assert k in m, k
    s = m["strategies"]["0.0"]
    assert s["trades"] == 2000
    assert s["total_return"] == pytest.approx(s["gross_return"] - 2000 * 0.001)
    assert s["max_drawdown"] <= 0
