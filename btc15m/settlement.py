"""Kalshi KXBTC15M settlement rule and fee model.

Contract rule (Kalshi KXBTC15M market rules, checked 2026-12-02):
    Resolves YES if the simple average of the 60 one-second CF Benchmarks BRTI
    values before the window CLOSE is AT LEAST the simple average of the 60
    BRTI values before the window OPEN. Both values are rounded to 2 decimals.
    Ties resolve YES. Missing index data at expiration resolves NO.

The "target price" (strike) is therefore the 60-second average over the last
minute of the PREVIOUS window, not the first trade/open of this window.

Proxy used here (we do not have historical BRTI):
    60-second BRTI average over [t, t+60s)  ~=  (open+high+low+close)/4 of the
    one-minute exchange bar whose open time is t.
So for a window [T, T+15min):
    strike K = ohlc4(bar T-1min),  final F = ohlc4(bar T+14min),  YES iff F >= K.
This proxy is noisy near ties (single exchange vs multi-exchange index, OHLC4 vs
60 one-second samples). See README "Limitations".
"""
from __future__ import annotations

import math

import numpy as np

TAKER_FEE_RATE = 0.07  # KXBTC15M quadratic fee: 0.07 * contracts * P * (1 - P)


def bar_average(o, h, l, c):
    """OHLC4 proxy for the 60-second average of the index over one minute."""
    return (np.asarray(o, float) + np.asarray(h, float) + np.asarray(l, float) + np.asarray(c, float)) / 4.0


def settle(final_avg, strike_avg):
    """Kalshi rule: YES (1) iff round(final,2) >= round(strike,2). NaN -> NaN."""
    f = np.round(np.asarray(final_avg, float), 2)
    k = np.round(np.asarray(strike_avg, float), 2)
    out = (f >= k).astype(float)
    out[np.isnan(f) | np.isnan(k)] = np.nan
    return out


def taker_fee(price, contracts: int = 1, round_up_cent: bool = True) -> float:
    """Kalshi taker fee in dollars for buying `contracts` at `price` (dollars).

    round_up_cent=True rounds the total fee up to the next cent (the
    conservative convention in Kalshi's published fee schedule). Kalshi
    currently accrues fees to $0.0001 for direct members; use False for that.
    Resting (maker) orders on KXBTC15M pay no fee, but fills are not
    guaranteed, so backtests here assume taker fills only.
    """
    raw = TAKER_FEE_RATE * contracts * price * (1.0 - price)
    if round_up_cent:
        return math.ceil(round(raw * 100, 9)) / 100.0
    return raw


def taker_fee_vec(price, round_up_cent: bool = True):
    p = np.asarray(price, float)
    raw = TAKER_FEE_RATE * p * (1.0 - p)
    if round_up_cent:
        return np.ceil(np.round(raw * 100, 9)) / 100.0
    return raw


def remaining_variance_minutes(k):
    """Variance (in one-minute variance units) between the price after k
    completed minutes and the final 60-second average over minute 14.

    Brownian approximation: (14 - k) full minutes plus 1/3 of a minute for the
    average of a Brownian path over the last minute. Valid for k in 0..14.
    """
    k = np.asarray(k, float)
    return np.maximum(14.0 - k, 0.0) + 1.0 / 3.0
