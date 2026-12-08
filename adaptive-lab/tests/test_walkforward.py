import json

import numpy as np
import pandas as pd
import pytest

from adaptive_lab import models as zoo
from adaptive_lab.features import make_samples
from adaptive_lab.ledger import Ledger
from adaptive_lab.models.batch import _Base
from adaptive_lab.walkforward import ENSEMBLE, Config, _folds, run_experiment, training_mask


@pytest.fixture(scope="module")
def experiment(tmp_path_factory, bars):
    from conftest import FAST
    d = tmp_path_factory.mktemp("wf")
    cfg = Config.from_dict(dict(FAST, since=str(bars.index[0])))
    L = Ledger(d / "l.sqlite")
    res = run_experiment(bars, cfg, L, d / "runs", run_id="e2e", log=lambda *a: None)
    return dict(res=res, ledger=L, dir=d, cfg=cfg)


def test_folds_are_chronological_and_holdout_is_last(bars, fast_cfg):
    S = make_samples(bars, horizon=15)
    F = _folds(S, fast_cfg)
    assert [f[3] for f in F][-1] == "holdout" and all(f[3] == "validation" for f in F[:-1])
    for (_, a1, b1, _), (_, a2, b2, _) in zip(F, F[1:]):
        assert b1 == a2 and a1 < b1           # contiguous, non-overlapping, in time order
    assert F[0][1] >= S.index.min() + pd.Timedelta(days=fast_cfg.min_train_days)


def test_embargo_training_labels_known_before_fold(bars, fast_cfg):
    S = make_samples(bars, horizon=15)
    for f, a, b, ph in _folds(S, fast_cfg):
        m = training_mask(S, a, fast_cfg)
        assert m.any()
        assert (S.label_time[m] <= a - pd.Timedelta(minutes=15)).all()
        assert not ((S.index >= a) & m).any()            # no test-period row is ever trained on
    cfg2 = Config.from_dict(dict(fast_cfg.to_dict(), embargo_minutes=120))
    a = _folds(S, cfg2)[1][1]
    assert (S.label_time[training_mask(S, a, cfg2)] <= a - pd.Timedelta(minutes=120)).all()


def test_every_prediction_is_recorded(experiment):
    L, res, cfg = experiment["ledger"], experiment["res"], experiment["cfg"]
    counts = L.count_predictions("e2e")
    n_dec = sum(f["n_test"] for f in res["folds"])
    assert set(counts) == set(cfg.models) | {ENSEMBLE}
    assert all(c == n_dec for c in counts.values())
    wrong = L.predictions("e2e", model=ENSEMBLE, correct=False, limit=5000)
    assert len(wrong) > 0                          # incorrect predictions are kept, not filtered
    assert L.run("e2e")["status"] == "done"


def test_selection_uses_validation_only(experiment):
    res = experiment["res"]
    val = res["metrics"]["validation"]
    assert res["selected"]["chosen_on"] == "validation"
    assert res["selected"]["model"] == min(val, key=lambda n: val[n]["logloss"])
    assert "holdout" in res["metrics"]


def test_artifacts_written(experiment):
    d = experiment["dir"] / "runs" / "e2e"
    assert json.loads((d / "results.json").read_text())["run_id"] == "e2e"
    latest = d / "checkpoints" / "latest"
    for n in list(experiment["cfg"].models) + ["ensemble", "context"]:
        assert (latest / f"{n}.joblib").exists() and (latest / f"{n}.json").exists()


def test_no_lookahead_changing_the_future_changes_no_past_prediction(tmp_path, bars, fast_cfg):
    """Rewrite all prices after time T. Every prediction made at or before T must be bit-for-bit identical."""
    T = bars.index[int(len(bars) * 0.6)]
    alt = bars.copy()
    rng = np.random.default_rng(9)
    k = alt.index > T
    shock = np.exp(np.cumsum(rng.normal(0, 0.003, k.sum())))
    for c in ("open", "high", "low", "close"):
        alt.loc[k, c] = alt.loc[k, c] * shock
    L = Ledger(tmp_path / "l.sqlite")
    run_experiment(bars, fast_cfg, L, tmp_path / "r", run_id="a", log=lambda *a: None)
    run_experiment(alt, fast_cfg, L, tmp_path / "r", run_id="b", log=lambda *a: None)
    A = L.prediction_frame("a"); B = L.prediction_frame("b")
    ta = pd.to_datetime(A.time)
    before = ta <= T - pd.Timedelta(minutes=1)
    assert before.sum() > 100
    cols = ["model", "time", "p_up", "regime"]
    pd.testing.assert_frame_equal(A.loc[before, cols].reset_index(drop=True), B.loc[pd.to_datetime(B.time) <= T - pd.Timedelta(minutes=1), cols].reset_index(drop=True))
    assert not np.allclose(A.loc[~before].p_up.to_numpy(), B.loc[pd.to_datetime(B.time) > T - pd.Timedelta(minutes=1)].p_up.to_numpy())


def test_reproducible(tmp_path, bars, fast_cfg):
    L = Ledger(tmp_path / "l.sqlite")
    run_experiment(bars, fast_cfg, L, tmp_path / "r", run_id="x1", log=lambda *a: None)
    run_experiment(bars, fast_cfg, L, tmp_path / "r", run_id="x2", log=lambda *a: None)
    a, b = L.prediction_frame("x1"), L.prediction_frame("x2")
    np.testing.assert_array_equal(a.p_up.to_numpy(), b.p_up.to_numpy())


class Spy(_Base):
    """Online model that records what it has learned at each prediction."""
    kind = "online"
    log = []

    def fit(self, X, y):
        self.seen = []; self.fitted = True; return self

    def predict_proba(self, X):
        Spy.log.append(len(self.seen)); return np.full(len(X), 0.5)

    def update(self, X, y):
        self.seen.extend(np.asarray(y).tolist()); return self


def test_online_models_learn_only_after_label_time(tmp_path, bars, fast_cfg, monkeypatch):
    monkeypatch.setitem(zoo.REGISTRY, "spy", Spy)
    Spy.log = []
    cfg = Config.from_dict(dict(fast_cfg.to_dict(), models=("base_rate", "spy")))
    L = Ledger(tmp_path / "l.sqlite")
    run_experiment(bars, cfg, L, tmp_path / "r", run_id="s", log=lambda *a: None)
    P = L.prediction_frame("s", "spy")
    t = pd.to_datetime(P.time).to_numpy(); lt = pd.to_datetime(P.label_time).to_numpy()
    expected = [int((lt[:k] <= t[k]).sum()) for k in range(len(t))]   # labels resolved strictly by decision time
    assert Spy.log == expected
    assert Spy.log[0] == 0


def test_unknown_config_key_rejected():
    with pytest.raises(ValueError, match="unknown config keys"):
        Config.from_dict({"horizn": 15})


def test_too_little_data(tmp_path, bars, fast_cfg):
    with pytest.raises(ValueError):
        run_experiment(bars.iloc[: 60 * 24 * 3], fast_cfg, Ledger(tmp_path / "l.sqlite"), tmp_path, run_id="tiny", log=lambda *a: None)
    assert Ledger(tmp_path / "l.sqlite").run("tiny")["status"] == "failed"
