"""Scalp lab: rule specs, shared features, and the execution simulator.

A scalp rule ("spec") says when to buy a side and when to sell it back:
  lo, hi      the side's ask must be in [lo, hi]
  mom_k, mom  BTC momentum over k in {1, 3, 5} minutes, toward the side, at least `mom` sigmas (mom_k feature)
  ema         0 ignore | 1 EMA 15/60 gap agrees with the side | -1 disagrees
  trend15     0 ignore | 1 15-minute move agrees (> 0.5 sigma) | -1 against (< -0.5 sigma)
  pattern     "" | "rej_behind" (price was rejected at the level behind the side, e.g. floor for UP)
              | "fb_behind" (failed break of the level behind) | "room" (>= 0.5 sigma to the level ahead)
              | "no_rej_ahead" (no rejection at the level ahead)
  kmom        0 ignore | 1 the side's Kalshi price rose >= 2c over the last 2 minutes | -1 fell >= 2c
  mom1        optional: BTC 1-minute move toward the side at least this many sigmas
  vol         0 ignore | 1 fast market (volatility >= 1.5x its usual) | -1 calm (<= 0.8x)
  jmin, jmax  entry minutes allowed (1..12)
  tp_abs      sell at this price, or tp_plus: sell at entry + tp_plus
  hold        optional time stop: sell at the bid after this many minutes if the target hasn't filled
  sl          optional stop: sell if the bid touches entry - sl
Every chart reading used here is a column of btc15m.features.minute_features, which the website's engine.js
reproduces exactly, so a rule found here runs identically in the browser.

Execution (per 1 contract): buy at the minute-close ask + taker fee 0.07 p (1-p); a resting target fills only if
the side's bid trades 1c through it; a stop sells 1c under the stop; a minute touching both counts the stop
first; otherwise hold to settlement ($1 / $0).
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np
import pandas as pd

NM = 16
LAST_EXIT = 14
KEYS = ["mom_1", "mom_3", "mom_5", "mom_15", "ema_gap", "rej_res_60", "rej_sup_60", "fail_bo_up_60", "fail_bo_dn_60",
        "to_res_60", "to_sup_60", "rv_ratio"]
FLIPS = ["mom_1", "mom_3", "mom_5", "mom_15", "ema_gap", "kd2"]
SWAPS = [("rej_res_60", "rej_sup_60"), ("fail_bo_up_60", "fail_bo_dn_60"), ("to_res_60", "to_sup_60")]

BASE = dict(lo=0.25, hi=0.40, mom_k=3, mom=0.5, ema=0, trend15=0, pattern="", jmin=1, jmax=12, tp_abs=0.70, tp_plus=None, sl=None)
# "Active" mode (user's request: 2-5 calls a window). Any side at 30-70c while BTC's last minute moves toward it;
# sell at 70c, or at the bid after 2 minutes; up to 5 calls a window. Tested: about 2.5 calls a window, loses ~5c a scalp.
ACTIVE = dict(lo=0.30, hi=0.70, mom_k=3, mom=-9.0, mom1=0.0, ema=0, trend15=0, pattern="", jmin=1, jmax=12, tp_abs=0.70, tp_plus=None,
              sl=None, hold=2)
ACTIVE_MAX = 5


def fee(p):
    return 0.07 * np.clip(p, 0, 1) * (1 - np.clip(p, 0, 1))


def spec_id(spec) -> str:
    return hashlib.sha1(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:10]


def describe(spec) -> str:
    s = f"{int(round(spec['lo']*100))}-{int(round(spec['hi']*100))}c side, BTC {spec['mom_k']}-min move >= {spec['mom']:.1f} sigma toward it"
    if spec["ema"]:
        s += ", EMA trend " + ("agrees" if spec["ema"] > 0 else "against")
    if spec["trend15"]:
        s += ", 15-min trend " + ("agrees" if spec["trend15"] > 0 else "against")
    if spec.get("kmom"):
        s += ", Kalshi price " + ("rising" if spec["kmom"] > 0 else "falling") + " (2 min)"
    if spec.get("vol"):
        s += ", " + ("fast market" if spec["vol"] > 0 else "calm market")
    s += {"": "", "rej_behind": ", rejected at the level behind", "fb_behind": ", failed break of the level behind",
          "room": ", room to the level ahead", "no_rej_ahead": ", no rejection ahead"}[spec["pattern"]]
    s += f", minutes {spec['jmin']}-{spec['jmax']}"
    s += f"; sell at {int(round(spec['tp_abs']*100))}c" if spec["tp_abs"] else f"; sell at entry +{int(round(spec['tp_plus']*100))}c"
    s += f", stop -{int(round(spec['sl']*100))}c" if spec["sl"] else ", no stop"
    return s


# ---------------------------------------------------------------- data
def candle_rows(candles, T, ticker):
    """Kalshi candlesticks -> long rows (same columns as scripts/kalshi_candles.py)."""
    def px(c, side, which):
        d = c.get(side) or {}
        v = d.get(f"{which}_dollars")
        if v is None and d.get(which) is not None:
            v = d[which] / 100.0
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    out = []
    for c in candles:
        r = dict(window=str(pd.Timestamp(T)), ticker=ticker, end=str(pd.Timestamp(int(c["end_period_ts"]), unit="s", tz="UTC")))
        for side, tag in (("yes_bid", "b"), ("yes_ask", "a"), ("price", "p")):
            for w in ("open", "high", "low", "close"):
                r[f"{tag}_{w[0]}"] = px(c, side, w)
        out.append(r)
    return out


def grid(K: pd.DataFrame, wins):
    """Long candle rows -> arrays (W, 16) of yes bid/ask close/high/low by minutes since the open."""
    widx = {w: i for i, w in enumerate(wins)}
    W = len(wins)
    arr = {c: np.full((W, NM), np.nan) for c in ["bc", "bh", "bl", "ac", "ah", "al"]}
    K = K[K.window.isin(widx)]
    j = ((K.end - K.window).dt.total_seconds() // 60).astype(int).to_numpy()
    wi = K.window.map(widx).to_numpy()
    ok = (j >= 0) & (j < NM)
    for c, src in [("bc", "b_c"), ("bh", "b_h"), ("bl", "b_l"), ("ac", "a_c"), ("ah", "a_h"), ("al", "a_l")]:
        arr[c][wi[ok], j[ok]] = K[src].to_numpy(float)[ok]
    for t in range(1, NM):
        for c, h, l in (("bc", "bh", "bl"), ("ac", "ah", "al")):
            miss = np.isnan(arr[c][:, t])
            arr[c][miss, t] = arr[c][miss, t - 1]
            arr[h][miss, t] = arr[c][miss, t]; arr[l][miss, t] = arr[c][miss, t]
    bad = (arr["ac"] - arr["bc"] > 0.20) | (arr["ac"] <= 0) | (arr["bc"] >= 1)
    for c in arr:
        arr[c][bad] = np.nan
    return arr


def window_features(mf: pd.DataFrame, wins) -> dict:
    """Chart readings at each minute close T+j (the bar that started at T+j-1), arrays (W, 16)."""
    out = {}
    W = len(wins)
    idx = mf.index
    for k in KEYS:
        out[k] = np.full((W, NM), np.nan)
    for t in range(NM):
        ts = pd.DatetimeIndex(wins) + pd.Timedelta(minutes=t - 1)
        pos = idx.get_indexer(ts)
        okk = pos >= 0
        for k in KEYS:
            col = mf[k].to_numpy(np.float64)
            out[k][:, t] = np.where(okk, col[np.maximum(pos, 0)], np.nan)
    return out


def oriented(F, up: bool) -> dict:
    if up:
        return F
    G = dict(F)
    for k in FLIPS:
        G[k] = -F[k]
    for a, b in SWAPS:
        G[a], G[b] = F[b], F[a]
    return G


def side_quotes(arr, up):
    if up:
        return arr["bc"], arr["bh"], arr["bl"], arr["ac"]
    return 1 - arr["ac"], 1 - arr["al"], 1 - arr["ah"], 1 - arr["bc"]


def entry_mask(spec, G, ask):
    """Bool array (same shape as ask) of minutes where the rule says buy this side."""
    with np.errstate(invalid="ignore"):
        m = (ask >= spec["lo"]) & (ask <= spec["hi"]) & (G[f"mom_{spec['mom_k']}"] >= spec["mom"])
        if spec["ema"] == 1:
            m &= G["ema_gap"] > 0
        elif spec["ema"] == -1:
            m &= G["ema_gap"] < 0
        if spec["trend15"] == 1:
            m &= G["mom_15"] > 0.5
        elif spec["trend15"] == -1:
            m &= G["mom_15"] < -0.5
        if spec.get("mom1") is not None:
            m &= G["mom_1"] >= spec["mom1"]
        if spec.get("kmom", 0) == 1:
            m &= G["kd2"] >= 0.02
        elif spec.get("kmom", 0) == -1:
            m &= G["kd2"] <= -0.02
        if spec.get("vol", 0) == 1:
            m &= G["rv_ratio"] >= 1.5
        elif spec.get("vol", 0) == -1:
            m &= G["rv_ratio"] <= 0.8
        p = spec["pattern"]
        if p == "rej_behind":
            m &= G["rej_sup_60"] >= 1
        elif p == "fb_behind":
            m &= G["fail_bo_dn_60"] >= 1
        elif p == "room":
            m &= G["to_res_60"] >= 0.5
        elif p == "no_rej_ahead":
            m &= G["rej_res_60"] < 1
    j = np.arange(ask.shape[-1])
    m &= (j >= spec["jmin"]) & (j <= spec["jmax"])
    return m & np.isfinite(ask)


def kalshi_mid_change(arr, back=2):
    """Yes mid at each minute close minus the mid `back` minutes earlier (UP orientation)."""
    mid = (arr["bc"] + arr["ac"]) / 2
    out = np.full_like(mid, np.nan)
    out[..., back:] = mid[..., back:] - mid[..., :-back]
    return out


def simulate(spec, arr, F, res):
    """Run one rule on every window. Returns pnl (W,) NaN = no trade, plus side (+1/-1), entry minute, exit kind."""
    W = res.shape[0]
    q = {up: side_quotes(arr, up) for up in (True, False)}
    F = dict(F, kd2=kalshi_mid_change(arr))
    sig = {up: entry_mask(spec, oriented(F, up), q[up][3]) for up in (True, False)}
    pnl = np.full(W, np.nan); side = np.zeros(W, int); ej = np.full(W, -1); kind = np.full(W, "", object)
    done = np.zeros(W, bool)
    for j in range(1, 13):
        for up in (True, False):
            m = ~done & sig[up][:, j]
            done |= m; side[m] = 1 if up else -1; ej[m] = j
    for w in np.where(side != 0)[0]:
        up = side[w] == 1
        bc, bh, bl, ac = q[up]
        j = ej[w]; a = ac[w, j]
        T = spec["tp_abs"] if spec["tp_abs"] else min(0.97, a + spec["tp_plus"])
        S = (a - spec["sl"]) if spec["sl"] else None
        out = None
        for t in range(j + 1, LAST_EXIT + 1):
            hi, lo, cl = bh[w, t], bl[w, t], bc[w, t]
            if not np.isfinite(cl):
                continue
            if S is not None and S > 0 and lo <= S:
                px = max(min(S - 0.01, cl if cl < S else S - 0.01), lo, 0.01)
                out = (px - fee(px), "stop"); break
            if T < 1 and hi >= T + 0.01:
                out = (T - fee(T), "tp"); break
        if out is None:
            out = (1.0 if res[w] == (1 if up else 0) else 0.0, "settle")
        pnl[w] = out[0] - a - fee(a); kind[w] = out[1]
    return pnl, side, ej, kind


def simulate_multi(spec, arr, F, res, max_trades=3):
    """Like simulate, but after a position cashes out at its target the rule may enter again (up to max_trades
    per window, one position at a time). Returns a list of (window index, pnl, side, entry minute, exit kind)."""
    F = dict(F, kd2=kalshi_mid_change(arr))
    q = {up: side_quotes(arr, up) for up in (True, False)}
    sig = {up: entry_mask(spec, oriented(F, up), q[up][3]) for up in (True, False)}
    out = []
    for w in range(res.shape[0]):
        j, n = 1, 0
        while j <= 12 and n < max_trades:
            up = True if sig[True][w, j] else False if sig[False][w, j] else None
            if up is None:
                j += 1; continue
            bc, bh, bl, ac = q[up]; a = ac[w, j]
            T = spec["tp_abs"] if spec["tp_abs"] else min(0.97, a + spec["tp_plus"])
            S = (a - spec["sl"]) if spec["sl"] else None
            done = None
            H = spec.get("hold")
            for t in range(j + 1, LAST_EXIT + 1):
                hi, lo, cl = bh[w, t], bl[w, t], bc[w, t]
                if not np.isfinite(cl):
                    continue
                if S is not None and S > 0 and lo <= S:
                    px = max(min(S - 0.01, cl if cl < S else S - 0.01), lo, 0.01); done = (t, px - fee(px), "stop"); break
                if T < 1 and hi >= T + 0.01:
                    done = (t, T - fee(T), "tp"); break
                if H and t >= j + H:
                    done = (t, cl - fee(cl), "time"); break
            n += 1
            if done is None:
                out.append((w, float(res[w] == (1 if up else 0)) - a - fee(a), 1 if up else -1, j, "settle")); break
            out.append((w, done[1] - a - fee(a), 1 if up else -1, j, done[2])); j = done[0] + 1
    return out


# ---------------------------------------------------------------- random rules and mutations
def random_spec(rng) -> dict:
    lo = float(rng.choice([0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55]))
    hi = round(min(0.80, lo + float(rng.choice([0.05, 0.10, 0.15, 0.20]))), 2)
    use_abs = rng.random() < 0.6
    tp_abs = round(float(rng.choice([0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90])), 2) if use_abs else None
    if tp_abs is not None and tp_abs < hi + 0.05:
        tp_abs = round(min(0.95, hi + 0.10), 2)
    jmin = int(rng.choice([1, 1, 2, 3, 5]))
    return dict(lo=lo, hi=hi, mom_k=int(rng.choice([1, 3, 5])), mom=round(float(rng.choice([0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0])), 2),
                ema=int(rng.choice([0, 0, 1, -1])), trend15=int(rng.choice([0, 0, 1, -1])),
                kmom=int(rng.choice([0, 0, 0, 1, -1])), vol=int(rng.choice([0, 0, 0, 1, -1])),
                pattern=str(rng.choice(["", "", "rej_behind", "fb_behind", "room", "no_rej_ahead"])),
                jmin=jmin, jmax=int(rng.choice([j for j in (4, 6, 8, 10, 12) if j >= jmin])),
                tp_abs=tp_abs, tp_plus=None if use_abs else round(float(rng.choice([0.05, 0.08, 0.10, 0.15, 0.20, 0.30])), 2),
                sl=None if rng.random() < 0.6 else round(float(rng.choice([0.05, 0.10, 0.15, 0.20])), 2))


def random_hit_spec(rng) -> dict:
    """Biased toward high hit-rate scalps: small targets, often on the favoured (expensive) side."""
    s = random_spec(rng)
    s["tp_abs"] = None
    s["tp_plus"] = round(float(rng.choice([0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10])), 2)
    if rng.random() < 0.6:
        s["lo"] = round(float(rng.choice([0.50, 0.55, 0.60, 0.65, 0.70, 0.75])), 2); s["hi"] = round(min(0.90, s["lo"] + float(rng.choice([0.05, 0.10]))), 2)
    return s


def mutate(spec, rng) -> dict:
    s = dict(spec)
    for _ in range(int(rng.integers(1, 3))):
        f = str(rng.choice(["band", "mom", "mom_k", "ema", "trend15", "pattern", "minutes", "target", "sl", "kmom", "vol"]))
        if f == "band":
            d = float(rng.choice([-0.05, 0.05]))
            s["lo"] = round(min(0.75, max(0.10, s["lo"] + d)), 2); s["hi"] = round(min(0.85, max(s["lo"] + 0.05, s["hi"] + d)), 2)
        elif f == "mom":
            s["mom"] = round(max(0.0, s["mom"] + float(rng.choice([-0.25, 0.25]))), 2)
        elif f == "mom_k":
            s["mom_k"] = int(rng.choice([1, 3, 5]))
        elif f == "ema":
            s["ema"] = int(rng.choice([0, 1, -1]))
        elif f == "trend15":
            s["trend15"] = int(rng.choice([0, 1, -1]))
        elif f == "kmom":
            s["kmom"] = int(rng.choice([0, 1, -1]))
        elif f == "vol":
            s["vol"] = int(rng.choice([0, 1, -1]))
        elif f == "pattern":
            s["pattern"] = str(rng.choice(["", "rej_behind", "fb_behind", "room", "no_rej_ahead"]))
        elif f == "minutes":
            s["jmin"] = int(rng.choice([1, 2, 3, 5])); s["jmax"] = int(rng.choice([j for j in (4, 6, 8, 10, 12) if j >= s["jmin"]]))
        elif f == "target":
            if s["tp_abs"]:
                s["tp_abs"] = round(min(0.95, max(s["hi"] + 0.05, s["tp_abs"] + float(rng.choice([-0.05, 0.05])))), 2)
            else:
                s["tp_plus"] = round(max(0.03, s["tp_plus"] + float(rng.choice([-0.03, 0.03]))), 2)
        elif f == "sl":
            s["sl"] = None if s["sl"] else round(float(rng.choice([0.05, 0.10, 0.15])), 2)
    if s["tp_abs"] is not None and s["tp_abs"] < s["hi"] + 0.05:
        s["tp_abs"] = round(min(0.95, s["hi"] + 0.05), 2)
    return s


def day_boot_lower(days, x, alpha, n=3000, seed=11):
    """One-sided lower confidence bound of the MEAN per trade, resampling whole days."""
    s = pd.DataFrame({"d": np.asarray(days), "x": np.asarray(x)}).groupby("d").x.agg(["sum", "count"])
    if len(s) < 3:
        return -math.inf
    rng = np.random.default_rng(seed)
    v, c = s["sum"].to_numpy(), s["count"].to_numpy()
    idx = rng.integers(0, len(s), size=(n, len(s)))
    means = v[idx].sum(1) / np.maximum(c[idx].sum(1), 1)
    return float(np.quantile(means, alpha))
