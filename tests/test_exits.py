import numpy as np
import pandas as pd

from btc15m import data, exits, features, paper, retrain
from tests.conftest import synthetic_minutes


def test_take_profit_and_settle_math():
    M = np.full((2, 14), 0.5)
    M[0, 6:] = 0.9            # window 0: price runs up after entry
    P = np.full((2, 14), np.nan)
    P[:, 0] = 0.7             # model says YES at k=0
    y = np.array([0, 1])      # window 0 later loses at settlement
    t = exits.simulate(M, P, y, {"tp": 0.80})
    a = t.iloc[0]
    assert a.how == "take_profit" and a.exit_k == 6 and abs(a.exit - 0.89) < 1e-9
    assert abs(a.pnl - (0.89 - 0.01 - 0.51 - 0.02)) < 1e-9   # sell fee ceil(0.07*.89*.11)=0.01
    b = exits.simulate(M, P, y, {}).iloc[0]                  # hold: loses the full stake
    assert b.how == "settle" and abs(b.pnl - (-0.51 - 0.02)) < 1e-9


def test_paper_replay_with_take_profit(tmp_path):
    m = data.normalize(synthetic_minutes(n=9000, seed=8))
    rows = features.build_rows(m, features.minute_features(m), ks=(0, 5, 10))
    end = m.index[7000]
    art = retrain.train_artifact("lr_base_C0.01", rows, end, ks=(0, 5, 10))
    t = paper.PaperTrader(art, paper.ReplaySource(m), tmp_path / "l", min_edge=-1.0, exit_rule={"tp": 0.6})
    t.run_replay(end + pd.Timedelta(hours=1), end + pd.Timedelta(hours=6))
    sig = t.ledger.read("signals")
    st = t.ledger.read("settlements")
    assert sig.signal.str.startswith("ENTER").any()
    assert set(st.exit.dropna()) <= {"settle", "take_profit", ""}
