import copy

import numpy as np
import pytest

from adaptive_lab.features import FEATURES, make_samples
from adaptive_lab.models import REGISTRY, build

FAST = {"mlp": {"epochs": 3}, "online_mlp": {"warm_epochs": 1}, "sliding_gbm": {"window": 500, "every": 50}, "gbm": {"max_iter": 20}}


@pytest.fixture(scope="module")
def S(bars):
    return make_samples(bars, horizon=15)


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_fit_predict_update(name, S):
    m = build(name, FEATURES, seed=0, **FAST.get(name, {}))
    with pytest.raises(RuntimeError):
        m.predict_proba(S[FEATURES].iloc[:5])
    tr, te = S.iloc[:600], S.iloc[600:700]
    m.fit(tr[FEATURES], tr.y.to_numpy())
    p = m.predict_proba(te[FEATURES])
    assert p.shape == (100,) and np.all((p > 0) & (p < 1))
    # same answer from a numpy array in FEATURES order (used by the online loop)
    np.testing.assert_allclose(m.predict_proba(te[FEATURES].to_numpy()), p, rtol=1e-9)
    m.update(te[FEATURES].to_numpy()[:60], te.y.to_numpy()[:60])
    assert m.predict_proba(te[FEATURES].to_numpy()[:3]).shape == (3,)


def test_online_logistic_actually_adapts(S):
    m = build("online_logistic", FEATURES, seed=0)
    m.fit(S[FEATURES].iloc[:300], S.y.iloc[:300].to_numpy())
    before = copy.deepcopy(m.w)
    X = S[FEATURES].to_numpy()[300:400]
    for x in X:
        m.update(x[None, :], [1.0])          # a long run of up-moves
    assert not np.allclose(before, m.w)
    assert m.predict_proba(X[:20]).mean() > 0.5


def test_unknown_model():
    with pytest.raises(KeyError):
        build("nope", FEATURES)


def test_seeded_models_are_reproducible(S):
    a = build("mlp", FEATURES, seed=3, epochs=3).fit(S[FEATURES].iloc[:600], S.y.iloc[:600].to_numpy())
    b = build("mlp", FEATURES, seed=3, epochs=3).fit(S[FEATURES].iloc[:600], S.y.iloc[:600].to_numpy())
    np.testing.assert_array_equal(a.predict_proba(S[FEATURES].iloc[600:650]), b.predict_proba(S[FEATURES].iloc[600:650]))
