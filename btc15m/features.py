"""Causal features for KXBTC15M.

Timing convention
-----------------
A window opens at T (multiple of 15 min UTC). Decision point k (0..13) is the
moment T + k minutes, when exactly k bars of the window are complete. The
information set is every bar whose open time is <= T + k - 1min (the "as-of
bar"). For k = 0 the as-of bar is T-1min, the bar that defines the strike, so
the strike is known at the decision time, as it is on Kalshi.

Every feature in `minute_features` at row t uses bars <= t only (rolling
windows ending at t, shifts forward in time never). `tests/test_causality.py`
checks this by perturbing future bars and asserting past features are unchanged.

Order-book imbalance, liquidations and funding are NOT in these historical
features: no free historical source was reachable for them. The live collector
records them going forward (see live.py) so they can be added once enough
history exists.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.special import log_ndtr, ndtr

from .settlement import bar_average, remaining_variance_minutes, settle

WARMUP = 1440 + 30  # bars of history required before a row is usable
VOL_FLOOR = 5e-5     # 0.5 bp per minute


def _roll(s, n, fn, minp=None):
    return getattr(s.rolling(n, min_periods=minp or n), fn)()


def _touch_count(high_or_low, level, tol, n, side):
    """Number of bars among the last n (ending at t) within `tol` of the current
    level[t]. side='res' counts highs >= level - tol, 'sup' lows <= level + tol.
    Chunked sliding window so memory stays bounded."""
    x = np.asarray(high_or_low, np.float64)
    out = np.full(len(x), np.nan, np.float32)
    if len(x) < n:
        return out
    chunk = 200_000
    for s in range(n - 1, len(x), chunk):
        e = min(s + chunk, len(x))
        win = np.lib.stride_tricks.sliding_window_view(x[s - n + 1:e], n)  # rows t = s..e-1
        lv = level[s:e, None]
        tl = tol[s:e, None]
        hit = (win >= lv - tl) if side == "res" else (win <= lv + tl)
        out[s:e] = hit.sum(1)
    return out


def minute_features(m: pd.DataFrame) -> pd.DataFrame:
    """Per-minute causal features, value at row t uses bars <= t."""
    o, h, l, c, v = (m[k].astype(float) for k in ["open", "high", "low", "close", "volume"])
    stale = m["stale"].astype(bool) if "stale" in m else pd.Series(False, index=m.index)
    f = {}
    r1 = np.log(c).diff()
    vol = r1.ewm(halflife=60, min_periods=60).std().clip(lower=VOL_FLOOR)
    f["vol"] = vol
    f["log_vol"] = np.log(vol)
    f["avg_px"] = pd.Series(bar_average(o, h, l, c), index=m.index)

    # --- momentum (vol-normalized log returns)
    for n in (1, 3, 5, 15, 30, 60, 240, 1440):
        f[f"mom_{n}"] = np.log(c / c.shift(n)) / (vol * np.sqrt(n))
    ema15, ema60 = c.ewm(span=15).mean(), c.ewm(span=60).mean()
    f["ema_gap"] = np.log(ema15 / ema60) / vol

    # --- volatility regime
    for n in (15, 60, 240):
        f[f"rv_{n}"] = _roll(r1, n, "std") / vol
    hl = np.log(h / l) ** 2
    f["park_15"] = np.sqrt(_roll(hl, 15, "mean") / (4 * np.log(2))) / vol
    f["rv_ratio"] = _roll(r1, 15, "std") / _roll(r1, 1440, "std").clip(lower=VOL_FLOOR)

    # --- volume / flow (no trade-side data: close-location value as a proxy)
    lv = np.log1p(v)
    f["vz_1"] = lv - _roll(lv, 60, "mean")
    f["vz_15"] = _roll(lv, 15, "mean") - _roll(lv, 1440, "mean")
    span = (h - l)
    clv = (((c - l) - (h - c)) / span.where(span > 0)).fillna(0.0)
    for n in (5, 15, 60):
        f[f"flow_{n}"] = _roll(clv * v, n, "sum") / _roll(v, n, "sum").replace(0, np.nan)
    f["stale_60"] = _roll(stale.astype(float), 60, "mean")

    # --- candle shape / rejection wicks
    sp = span.where(span > 0)
    up_w = ((h - np.maximum(o, c)) / sp).fillna(0.0)
    lo_w = ((np.minimum(o, c) - l) / sp).fillna(0.0)
    f["upper_wick"], f["lower_wick"] = up_w, lo_w
    f["body"] = ((c - o) / sp).fillna(0.0)
    vw = v / _roll(v, 60, "mean").replace(0, np.nan)
    f["wick_bias_5"] = (_roll((lo_w - up_w) * vw.fillna(0), 5, "sum")).fillna(0.0)

    # --- support / resistance, rejections, breakouts, failed breakouts
    tol = (c * vol).to_numpy()
    for n in (15, 60, 240, 1440):
        hmax, lmin = _roll(h, n, "max"), _roll(l, n, "min")
        f[f"to_res_{n}"] = np.log(hmax / c) / (vol * np.sqrt(n))
        f[f"to_sup_{n}"] = np.log(c / lmin) / (vol * np.sqrt(n))
        f[f"range_pos_{n}"] = ((c - lmin) / (hmax - lmin).replace(0, np.nan)).fillna(0.5)
    for n in (60, 240):
        hmax, lmin = _roll(h, n, "max").to_numpy(), _roll(l, n, "min").to_numpy()
        f[f"res_touch_{n}"] = _touch_count(h, hmax, tol, n, "res")
        f[f"sup_touch_{n}"] = _touch_count(l, lmin, tol, n, "sup")
        # single-bar rejection: pierce prior level intrabar, close back inside
        r_prev, s_prev = h.shift(1).rolling(n).max(), l.shift(1).rolling(n).min()
        rej_up = ((h > r_prev) & (c < r_prev)).astype(float)
        rej_dn = ((l < s_prev) & (c > s_prev)).astype(float)
        f[f"rej_res_{n}"] = _roll(rej_up, 5, "sum")
        f[f"rej_sup_{n}"] = _roll(rej_dn, 5, "sum")
        # multi-bar breakout vs level set before the last 15 bars
        r_old, s_old = h.shift(15).rolling(n).max(), l.shift(15).rolling(n).min()
        broke_up = _roll(c, 15, "max") > r_old
        broke_dn = _roll(c, 15, "min") < s_old
        f[f"fail_bo_up_{n}"] = (broke_up & (c < r_old)).astype(float)
        f[f"fail_bo_dn_{n}"] = (broke_dn & (c > s_old)).astype(float)
        f[f"bo_up_{n}"] = (broke_up & (c >= r_old)).astype(float)
        f[f"bo_dn_{n}"] = (broke_dn & (c <= s_old)).astype(float)
    # psychological round-number levels ($1000 grid), signed, in sigma units
    near = np.round(c / 1000.0) * 1000.0
    f["round_1000"] = ((c - near) / (c * vol)).clip(-50, 50)

    # --- time of day / week (crypto vol is strongly seasonal)
    idx = m.index + pd.Timedelta(minutes=1)  # decision time = end of bar
    hour = idx.hour + idx.minute / 60.0
    f["hour_sin"] = np.sin(2 * np.pi * hour / 24)
    f["hour_cos"] = np.cos(2 * np.pi * hour / 24)
    f["weekend"] = (idx.dayofweek >= 5).astype(float)

    out = pd.DataFrame(f, index=m.index)
    out = out.replace([np.inf, -np.inf], np.nan)
    return out.astype(np.float32)


FEATURE_GROUPS = {
    "base": ["base_logit", "z", "z_avg", "k"],
    "momentum": ["mom_1", "mom_3", "mom_5", "mom_15", "mom_30", "mom_60", "mom_240", "mom_1440",
                 "ema_gap", "prev_int_1", "prev_int_4"],
    "volatility": ["log_vol", "rv_15", "rv_60", "rv_240", "park_15", "rv_ratio",
                   "hour_sin", "hour_cos", "weekend"],
    "flow": ["vz_1", "vz_15", "flow_5", "flow_15", "flow_60", "stale_60"],
    "levels": ["upper_wick", "lower_wick", "body", "wick_bias_5"]
              + [f"{a}_{n}" for n in (15, 60, 240, 1440) for a in ("to_res", "to_sup", "range_pos")]
              + [f"{a}_{n}" for n in (60, 240) for a in ("res_touch", "sup_touch", "rej_res", "rej_sup",
                                                         "fail_bo_up", "fail_bo_dn", "bo_up", "bo_dn")]
              + ["round_1000"],
    "interval": ["int_hi", "int_lo", "int_frac_above", "dist_raw"],
}

FEATURE_SETS = {
    "base": FEATURE_GROUPS["base"],
    "momentum": FEATURE_GROUPS["base"] + FEATURE_GROUPS["momentum"] + FEATURE_GROUPS["interval"],
    "volatility": FEATURE_GROUPS["base"] + FEATURE_GROUPS["volatility"],
    "levels": FEATURE_GROUPS["base"] + FEATURE_GROUPS["levels"] + FEATURE_GROUPS["interval"],
    "flow": FEATURE_GROUPS["base"] + FEATURE_GROUPS["flow"],
    "all": sum(FEATURE_GROUPS.values(), []),
}


def build_rows(m: pd.DataFrame, mf: pd.DataFrame, ks=(0, 5, 10), strike_override=None,
               require_label=True) -> pd.DataFrame:
    """One row per (window T, decision k). Columns: features, `y` (Kalshi-rule
    label from the proxy), `window`, `k_int`, `day`, `strike`, `p_base`.

    strike_override: optional Series indexed by T giving the actual Kalshi
    target price (live use). Otherwise the OHLC4 proxy of bar T-1 is used.
    """
    idx = m.index
    pos = pd.Series(np.arange(len(idx)), index=idx)
    avg = bar_average(m["open"], m["high"], m["low"], m["close"])  # float64: settlement rounds to cents
    close = m["close"].to_numpy(np.float64)
    high = m["high"].to_numpy(np.float64)
    low = m["low"].to_numpy(np.float64)
    stale = m["stale"].to_numpy(bool) if "stale" in m else np.zeros(len(m), bool)
    vol = mf["vol"].to_numpy(np.float64)

    starts = idx[(idx.minute % 15 == 0)]
    p0 = pos.reindex(starts).to_numpy()
    nxt = idx[-1] + pd.Timedelta(minutes=1)
    if not require_label and nxt.minute % 15 == 0:
        # live k=0: the window opens now; its first bar does not exist yet
        starts = starts.append(pd.DatetimeIndex([nxt]))
        p0 = np.r_[p0, len(idx)]
    ok = (p0 - 61 >= WARMUP)
    if require_label:
        ok &= (p0 + 14 < len(idx))
    starts, p0 = starts[ok], p0[ok].astype(int)

    strike = avg[p0 - 1].copy()
    if strike_override is not None:
        so = strike_override.reindex(starts).to_numpy(np.float64)
        strike = np.where(np.isfinite(so), so, strike)
    prev1 = np.log(avg[p0 - 1] / avg[p0 - 16])
    prev4 = np.log(avg[p0 - 1] / avg[p0 - 61])
    if require_label:
        final = avg[p0 + 14]
        y = settle(final, strike)
        # label quality: the strike and final bars must contain real trades
        good = (~stale[p0 - 1]) & (~stale[p0 + 14])
        win_stale = np.array([stale[p - 1:p + 15].sum() for p in p0])
        good &= win_stale <= 3
    else:
        y = np.full(len(p0), np.nan)
        good = np.ones(len(p0), bool)

    # Interval path state for each k: running hi/lo and count of closes above strike.
    frames = []
    mfv = mf.to_numpy(np.float32)
    cols = list(mf.columns)
    for k in ks:
        a = p0 + k - 1  # as-of bar position
        if not require_label:
            keep = a < len(idx)
        else:
            keep = np.ones(len(a), bool)
        a_ = a[keep]
        X = pd.DataFrame(mfv[a_], columns=cols)
        sig = vol[a_]
        K = strike[keep]
        rv = remaining_variance_minutes(k)
        X["dist_raw"] = np.log(close[a_] / K) / sig
        X["z"] = X["dist_raw"] / np.sqrt(rv)
        zz = X["z"].to_numpy(np.float64)
        X["base_logit"] = np.clip(log_ndtr(zz) - log_ndtr(-zz), -30, 30)  # logit(Phi(z)), exact
        X["z_avg"] = np.log(avg[a_] / K) / sig / np.sqrt(rv)  # de-noised price (bar average) vs strike
        X["k"] = float(k)
        if k == 0:
            X["int_hi"] = 0.0
            X["int_lo"] = 0.0
            X["int_frac_above"] = 0.5
        else:
            P = p0[keep]
            hi = np.max(np.stack([high[P + j] for j in range(k)]), axis=0)
            lo = np.min(np.stack([low[P + j] for j in range(k)]), axis=0)
            above = np.mean(np.stack([close[P + j] >= K for j in range(k)]), axis=0)
            X["int_hi"] = np.log(hi / K) / sig
            X["int_lo"] = np.log(lo / K) / sig
            X["int_frac_above"] = above
        X["prev_int_1"] = prev1[keep] / (sig * np.sqrt(15))
        X["prev_int_4"] = prev4[keep] / (sig * np.sqrt(60))
        X["p_base"] = ndtr(X["z"].to_numpy(np.float64))
        X["window"] = starts[keep]
        X["k_int"] = k
        X["strike"] = K
        X["y"] = y[keep]
        X["label_ok"] = good[keep]
        frames.append(X)
    rows = pd.concat(frames, ignore_index=True)
    rows["day"] = rows["window"].dt.floor("D")
    rows = rows.replace([np.inf, -np.inf], np.nan)
    feat_cols = sorted(set(FEATURE_SETS["all"]))
    rows[feat_cols] = rows[feat_cols].fillna(0.0).astype(np.float32)
    return rows.sort_values(["window", "k_int"]).reset_index(drop=True)
