"""Offline test of scripts/monitor.py with a fake (read-only) Kalshi API."""
import json
import pathlib
import sys

import numpy as np
import pandas as pd

from btc15m import data, features, retrain
from btc15m.settlement import bar_average
from tests.conftest import synthetic_minutes

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


class FakeKalshi:
    """Markets and 1-minute candlesticks shaped like Kalshi's public API."""

    def __init__(self, m):
        self.m = m
        self.avg = pd.Series(bar_average(m.open, m.high, m.low, m.close), index=m.index)

    def cutoff(self):
        return None

    def markets_closing(self, start, end, historical=False):
        out = []
        for T in pd.date_range(pd.Timestamp(start).ceil("15min") - pd.Timedelta(minutes=15), end, freq="15min"):
            close = T + pd.Timedelta(minutes=15)
            if not (pd.Timestamp(start) <= close < pd.Timestamp(end)):
                continue
            if T - pd.Timedelta(minutes=1) not in self.avg.index or close - pd.Timedelta(minutes=1) not in self.avg.index:
                continue
            K = round(float(self.avg[T - pd.Timedelta(minutes=1)]), 2)
            F = round(float(self.avg[close - pd.Timedelta(minutes=1)]), 2)
            tk = f"KXBTC15M-{close:%y%b%d%H%M}".upper()
            out.append(dict(ticker=tk, status="finalized", open_time=T.isoformat(), close_time=close.isoformat(),
                            floor_strike=K, result="yes" if F >= K else "no", expiration_value=str(F)))
        return out

    def candles(self, ticker, start, end, historical=False):
        cs = []
        for t in pd.date_range(pd.Timestamp(start).ceil("min") + pd.Timedelta(minutes=1), end, freq="min"):
            cs.append(dict(end_period_ts=int(t.timestamp()),
                           yes_bid={"open_dollars": "0.4900", "close_dollars": "0.4800"},
                           yes_ask={"open_dollars": "0.5100", "close_dollars": "0.5200"}))
        return cs


def test_monitor_end_to_end(tmp_path, monkeypatch):
    import monitor
    m = data.normalize(synthetic_minutes(n=12000, seed=21, start="2026-01-01"))
    rows = features.build_rows(m, features.minute_features(m), ks=(0, 5, 10))
    art = retrain.train_artifact("lr_all_C0.01", rows, m.index[8000], ks=(0, 5, 10))
    art["_path"] = "models/test.joblib"
    fake = FakeKalshi(m)
    end = m.index[-1] - pd.Timedelta(minutes=5)
    mk = fake.markets_closing(m.index[9000], end)
    recs = monitor.process(mk, m, [art], fake)
    led = pd.DataFrame(recs)
    assert len(led) == len(monitor.KS) * led.window.nunique() and led.window.nunique() > 30
    assert (led.proxy_label.astype(int) == led.result).mean() == 1.0  # fake results come from the same proxy
    assert led.yes_ask.notna().all() and set(led.k) == set(monitor.KS)
    s = monitor.summarize(led)
    assert s["windows"] == led.window.nunique() and "kalshi" in s["scores"]
    json.dumps(s, default=str)
    # out-of-sample guard: windows before train_end + 1 day get no model
    early = fake.markets_closing(m.index[6000], m.index[6500])
    assert monitor.process(early, m, [art], fake) == []
