import pathlib
import re

import pandas as pd

from btc15m import data, features, live, paper, retrain
from tests.conftest import synthetic_minutes

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_parse_kalshi_market_dollar_fields():
    m = {"ticker": "KXBTC15M-26DEC021530-30", "status": "active", "open_time": "2026-12-02T20:15:00Z",
         "close_time": "2026-12-02T20:30:00Z", "yes_bid_dollars": "0.5400", "yes_ask_dollars": "0.5500",
         "no_bid_dollars": "0.4500", "no_ask_dollars": "0.4600", "last_price_dollars": "0.5500",
         "yes_sub_title": "Target Price: $59,312.07", "result": ""}
    p = live.parse_market(m)
    assert p["yes_ask"] == 0.55 and p["no_ask"] == 0.46 and p["strike"] == 59312.07
    assert p["result"] is None and p["close_time"] > p["open_time"]
    p2 = live.parse_market({**m, "floor_strike": 60000.5, "result": "yes"})
    assert p2["strike"] == 60000.5 and p2["result"] == "yes"


def test_no_order_or_credential_code():
    """Guard rail: the codebase must stay read-only."""
    pat = re.compile(r"(\.post\(|\.put\(|\.delete\(|/portfolio|/orders|KALSHI-ACCESS|api_key|private_key)", re.I)
    for f in list((ROOT / "btc15m").glob("*.py")) + list((ROOT / "scripts").glob("*.py")):
        assert not pat.search(f.read_text()), f"order/credential code found in {f}"


def test_paper_replay_end_to_end(tmp_path):
    raw = synthetic_minutes(n=9000, seed=5)
    m = data.normalize(raw)
    rows = features.build_rows(m, features.minute_features(m), ks=(0, 5, 10))
    end = m.index[7000]
    art = retrain.train_artifact("lr_base_C0.01", rows, end, ks=(0, 5, 10))
    retrain.save(art, tmp_path / "a.joblib")
    art = retrain.load(tmp_path / "a.joblib")
    t = paper.PaperTrader(art, paper.ReplaySource(m), tmp_path / "ledger", min_edge=0.0)
    t.run_replay(end + pd.Timedelta(hours=1), end + pd.Timedelta(hours=4))
    pred = t.ledger.read("predictions")
    sett = t.ledger.read("settlements")
    clock = pd.date_range(end + pd.Timedelta(hours=1), end + pd.Timedelta(hours=4), freq="min")
    assert len(pred) == int((clock.minute % 15).isin([0, 5, 10]).sum())  # one row per decision minute
    assert set(pred.k) == {0, 5, 10}
    assert len(sett) > 0 and sett.outcome.notna().all()
    s = paper.summarize(tmp_path / "ledger")
    assert s["settled_predictions"] == len(sett)


def test_champion_challenger_runs():
    m = data.normalize(synthetic_minutes(n=20000, seed=6))
    rows = features.build_rows(m, features.minute_features(m), ks=(0, 5, 10))
    rows["day"] = rows["window"].dt.floor("D")
    art = retrain.train_artifact("baseline_cal", rows, m.index[10000], ks=(0, 5, 10))
    new, rep = retrain.champion_challenger(art, rows, m.index[-1], eval_days=4, min_rows=100)
    assert rep["decision"].startswith(("promote", "keep"))
