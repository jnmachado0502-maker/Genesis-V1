import numpy as np
import pandas as pd

from btc15m import scalp

T = pd.Timestamp("2026-12-05T15:00:00Z")


def candles(path_bid, spread=0.01, spike=None):
    """path_bid: yes bid close per minute 1..15; spike: {minute: bid high}."""
    out = []
    for j, b in enumerate(path_bid, start=1):
        hi = (spike or {}).get(j, b)
        out.append(dict(end_period_ts=int(T.timestamp()) + 60 * j,
                        yes_bid=dict(close_dollars=f"{b:.2f}", high_dollars=f"{hi:.2f}", low_dollars=f"{b:.2f}"),
                        yes_ask=dict(close_dollars=f"{b + spread:.2f}", high_dollars=f"{hi + spread:.2f}", low_dollars=f"{b + spread:.2f}")))
    return out


def test_take_profit_fills_when_bid_trades_through():
    g = scalp.candle_grid(candles([0.29] * 3 + [0.40, 0.55, 0.65, 0.66] + [0.6] * 8, spike={6: 0.72}), T)
    m3 = np.full(16, 0.0); m3[2] = 0.8                     # BTC up-move at minute 2 -> UP, ask 0.30
    r = scalp.paper_trade(g, m3, result=0)
    assert r["scalp_side"] == "UP" and r["scalp_k"] == 2 and r["scalp_exit"] == "tp" and r["scalp_exit_k"] == 6
    assert abs(r["scalp_pnl"] - (0.70 - scalp.fee(0.70) - 0.30 - scalp.fee(0.30))) < 1e-4   # profit even though UP lost


def test_holds_to_settlement_without_target():
    g = scalp.candle_grid(candles([0.62] * 15), T)          # No ask = 1 - 0.62 = 0.38
    m3 = np.full(16, 0.0); m3[4] = -0.9
    r = scalp.paper_trade(g, m3, result=0)
    assert r["scalp_side"] == "DOWN" and r["scalp_exit"] == "settle"
    assert abs(r["scalp_pnl"] - (1 - 0.38 - scalp.fee(0.38))) < 1e-4


def test_no_trade_without_momentum_or_outside_band():
    g = scalp.candle_grid(candles([0.29] * 15), T)
    assert scalp.paper_trade(g, np.full(16, 0.2), 1) == {}
    g2 = scalp.candle_grid(candles([0.50] * 15), T)
    assert scalp.paper_trade(g2, np.full(16, 2.0), 1) == {}
