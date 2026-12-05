"""Scalping study: buy UP or DOWN mid-window, sell back to Kalshi before the close.

Real data only: Kalshi 1-minute yes-bid / yes-ask candles for every live-ledger window (backfilled by
the `scalp-data` workflow), Kalshi's official strike and result, and Bitstamp+Coinbase BTC minutes.

Execution model (per 1 contract):
  * entry at minute j (1..12) at the CLOSE ask of that minute's candle + taker fee 0.07*p*(1-p)
  * take-profit: a resting limit sell at TP fills if the side's bid HIGH in a later minute reaches TP
  * stop: if the side's bid LOW in a later minute touches SL, sell at SL - 1c (slippage) + taker fee
  * same minute touches both: assume the stop happened first (conservative)
  * time stop after H minutes: sell at that minute's closing bid + taker fee
  * otherwise hold to settlement (1 or 0, no fee)
Fees use the un-rounded per-contract rate (what a 10+ contract order pays); `--maker-exit` makes the TP
sale free to show sensitivity. Rule settings are chosen on earlier days only (walk-forward by day).
"""
from __future__ import annotations

import argparse, glob, itertools, json, math, sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
from btc15m import data  # noqa: E402
from btc15m.settlement import bar_average  # noqa: E402
import market_study as MS  # noqa: E402

NM = 16            # quotes at T+0 .. T+15 (index j = minutes since the open)
ENTRY = range(1, 13)
LAST_EXIT = 14     # last candle we trade in; then settlement
MIN_TRAIN_DAYS = 10


def fee(p):
    p = np.clip(p, 0, 1)
    return 0.07 * p * (1 - p)


# ---------------------------------------------------------------- data
def load(dirs):
    files = sorted(glob.glob(f"{dirs}/kalshi_candles_*.csv.gz"))
    K = pd.concat([pd.read_csv(f, parse_dates=["window", "end"]) for f in files], ignore_index=True)
    L = pd.read_csv(ROOT / "monitor" / "ledger.csv", parse_dates=["window"]).drop_duplicates("window").set_index("window")
    L = L[L.result.notna()]
    wins = sorted(set(K.window) & set(L.index))
    widx = {w: i for i, w in enumerate(wins)}
    W = len(wins)
    arr = {c: np.full((W, NM), np.nan) for c in ["bc", "bh", "bl", "ac", "ah", "al"]}
    K = K[K.window.isin(widx)]
    j = ((K.end - K.window).dt.total_seconds() // 60).astype(int).to_numpy()
    wi = K.window.map(widx).to_numpy()
    ok = (j >= 0) & (j < NM)
    for c, src in [("bc", "b_c"), ("bh", "b_h"), ("bl", "b_l"), ("ac", "a_c"), ("ah", "a_h"), ("al", "a_l")]:
        arr[c][wi[ok], j[ok]] = K[src].to_numpy()[ok]
    # forward-fill quotes through minutes with no candle (book unchanged); high/low = close there
    for t in range(1, NM):
        for c, h, l in (("bc", "bh", "bl"), ("ac", "ah", "al")):
            miss = np.isnan(arr[c][:, t])
            arr[c][miss, t] = arr[c][miss, t - 1]
            arr[h][miss, t] = arr[c][miss, t]; arr[l][miss, t] = arr[c][miss, t]
    # unusable quotes (empty / very wide book): NaN
    bad = (arr["ac"] - arr["bc"] > 0.20) | (arr["ac"] <= 0) | (arr["bc"] >= 1)
    for c in arr:
        arr[c][bad] = np.nan
    meta = L.loc[wins, ["strike_kalshi", "result"]].copy()
    meta["day"] = pd.DatetimeIndex(wins).tz_convert("America/New_York").date
    return wins, arr, meta


def btc_paths(dirs, wins, strike):
    bs = data.load_csv(f"{dirs}/bitstamp.csv.gz"); cb = data.load_csv(f"{dirs}/coinbase.csv.gz")
    m = data.composite([bs, cb])
    lr = np.log(m.close).diff()
    vol = lr.ewm(halflife=30, min_periods=30).std()             # per-minute log vol, causal
    W = len(wins)
    px = np.full((W, NM), np.nan); vv = np.full((W, NM), np.nan); r1 = np.full((W, NM), np.nan); r3 = np.full((W, NM), np.nan)
    e9 = m.close.ewm(span=9, adjust=False).mean(); e21 = m.close.ewm(span=21, adjust=False).mean()
    ed = np.full((W, NM), np.nan)
    idx = m.index
    for t in range(NM):
        # bar ending at T+t is the bar that STARTS at T+t-1
        ts = pd.DatetimeIndex(wins) + pd.Timedelta(minutes=t - 1)
        pos = idx.get_indexer(ts)
        okk = pos >= 3
        p = np.where(okk, m.close.to_numpy()[pos], np.nan)
        px[:, t] = p
        vv[:, t] = np.where(okk, vol.to_numpy()[pos], np.nan)
        r1[:, t] = np.where(okk, lr.to_numpy()[pos], np.nan)
        r3[:, t] = np.where(okk, np.log(m.close.to_numpy()[pos] / m.close.to_numpy()[np.maximum(pos - 3, 0)]), np.nan)
        ed[:, t] = np.where(okk, (e9.to_numpy()[pos] - e21.to_numpy()[pos]) / m.close.to_numpy()[pos], np.nan)
    rem = np.maximum(14 - np.arange(NM), 0) + 1 / 3
    from scipy.stats import norm
    z = np.log(px / strike[:, None]) / (vv * np.sqrt(rem)[None, :])
    fair = norm.cdf(z)
    return dict(px=px, vol=vv, z=z, fair=fair, m1=r1 / vv, m3=r3 / (vv * np.sqrt(3)), ema=ed / vv)


# ---------------------------------------------------------------- simulator
def side_quotes(arr, up):
    """Per-side (bid close/high/low, ask close) arrays: UP = Yes, DOWN = No (No bid = 1 - Yes ask)."""
    if up:
        return arr["bc"], arr["bh"], arr["bl"], arr["ac"]
    return 1 - arr["ac"], 1 - arr["al"], 1 - arr["ah"], 1 - arr["bc"]


def simulate(arr, res, sig_up, sig_dn, tp, sl, hold, tp_abs=False, maker_exit=False, max_ask=0.85, min_ask=0.10):
    """sig_up/sig_dn: bool (W, NM) entry signals at minute j. tp/sl: absolute prices if tp_abs else offsets
    from entry (cents/100). hold: max minutes (None = to close). Returns per-window pnl (NaN = no trade)
    plus entry minute, side, entry price, exit kind."""
    W = res.shape[0]
    pnl = np.full(W, np.nan); ej = np.full(W, -1); eside = np.zeros(W, int); epx = np.full(W, np.nan); kind = np.full(W, "", object)
    q = {True: side_quotes(arr, True), False: side_quotes(arr, False)}
    done = np.zeros(W, bool)
    for j in ENTRY:
        for up, sig in ((True, sig_up), (False, sig_dn)):
            bc, bh, bl, ac = q[up]
            a = ac[:, j]
            m = ~done & sig[:, j] & np.isfinite(a) & (a >= min_ask) & (a <= max_ask)
            if not m.any():
                continue
            done |= m
            ej[m] = j; eside[m] = 1 if up else -1; epx[m] = a[m]
    for up in (True, False):
        bc, bh, bl, ac = q[up]
        rows = np.where(eside == (1 if up else -1))[0]
        for w in rows:
            j, a = ej[w], epx[w]
            cost = a + fee(a)
            T = tp if tp_abs else a + tp
            S = (sl if tp_abs else a - sl) if sl is not None else None
            last = LAST_EXIT if hold is None else min(LAST_EXIT, j + hold)
            out = None
            for t in range(j + 1, last + 1):
                hi, lo, cl = bh[w, t], bl[w, t], bc[w, t]
                if not np.isfinite(cl):
                    continue
                hit_tp = T is not None and T < 1 and hi >= T + 0.01   # bid must trade THROUGH our resting sell (queue, flickers)
                hit_sl = S is not None and S > 0 and lo <= S
                if hit_sl:
                    px = max(min(S - 0.01, cl if cl < S else S - 0.01), lo, 0.01)
                    out = (px - fee(px), "stop"); break
                if hit_tp:
                    out = (T - (0 if maker_exit else fee(T)), "tp"); break
                if hold is not None and t == last:
                    out = (cl - fee(cl), "time"); break
            if out is None:
                win = res[w] == (1 if up else 0)
                out = (1.0 if win else 0.0, "settle")
            pnl[w] = out[0] - cost; kind[w] = out[1]
    return pnl, ej, eside, epx, kind


# ---------------------------------------------------------------- rules
def rule_grid(arr, F):
    mid = (arr["bc"] + arr["ac"]) / 2
    rules = []
    # R0: the user's band rule - buy a side when its ask is in a band, sell at a fixed target price
    for lo_, hi_, tp, sl, dirn in itertools.product([0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60], [None], [0.50, 0.60, 0.65, 0.70, 0.75, 0.80], [None, 0.15, 0.20, 0.30, 0.40], ["any", "momentum"]):
        hi_ = lo_ + 0.07
        if tp < hi_ + 0.03:
            continue
        if dirn == "any":
            su = (arr["ac"] >= lo_) & (arr["ac"] <= hi_); sd = ((1 - arr["bc"]) >= lo_) & ((1 - arr["bc"]) <= hi_)
        else:
            su = (arr["ac"] >= lo_) & (arr["ac"] <= hi_) & (F["m3"] > 0.5); sd = ((1 - arr["bc"]) >= lo_) & ((1 - arr["bc"]) <= hi_) & (F["m3"] < -0.5)
        if sl is not None and sl >= lo_:
            continue
        rules.append((f"band {int(lo_*100)}-{int(hi_*100)}c->{int(tp*100)}c sl{'none' if sl is None else int(sl*100)} {dirn}", su, sd, dict(tp=tp, sl=sl, hold=None, tp_abs=True)))
    # R1: Kalshi lags BTC - buy when fair value (from live BTC) is above the ask by d
    for d, g, s, h in itertools.product([0.04, 0.07, 0.10, 0.15], [0.05, 0.10, 0.20], [None, 0.10], [2, 5, None]):
        su = F["fair"] - arr["ac"] > d; sd = (1 - F["fair"]) - (1 - arr["bc"]) > d
        rules.append((f"lag d{int(d*100)} +{int(g*100)} sl{'-' if s is None else int(s*100)} h{h}", su, sd, dict(tp=g, sl=s, hold=h)))
    # R2: BTC momentum burst - ride it
    for th, g, s, h in itertools.product([1.0, 1.5, 2.0], [0.05, 0.10, 0.20], [None, 0.10], [1, 2, 5]):
        su = F["m1"] > th; sd = F["m1"] < -th
        rules.append((f"mom1 {th} +{int(g*100)} sl{'-' if s is None else int(s*100)} h{h}", su, sd, dict(tp=g, sl=s, hold=h)))
    for th, g, s, h in itertools.product([1.0, 1.5, 2.0], [0.05, 0.10, 0.20], [None, 0.10], [2, 5]):
        su = F["m3"] > th; sd = F["m3"] < -th
        rules.append((f"mom3 {th} +{int(g*100)} sl{'-' if s is None else int(s*100)} h{h}", su, sd, dict(tp=g, sl=s, hold=h)))
    # R3: fade a big Kalshi swing over the last 2 minutes
    dm = np.full_like(mid, np.nan); dm[:, 2:] = mid[:, 2:] - mid[:, :-2]
    for mv, g, s, h in itertools.product([0.10, 0.15, 0.20], [0.05, 0.10], [None, 0.10], [1, 2, 5]):
        su = dm < -mv; sd = dm > mv      # price dumped -> buy UP; spiked -> buy DOWN
        rules.append((f"fade {int(mv*100)} +{int(g*100)} sl{'-' if s is None else int(s*100)} h{h}", su, sd, dict(tp=g, sl=s, hold=h)))
    # R4: EMA 9/21 trend + price in the middle band
    for th, g, s, h in itertools.product([0.5, 1.0, 2.0], [0.10, 0.20], [None, 0.10], [3, None]):
        su = (F["ema"] > th) & (arr["ac"] < 0.65); sd = (F["ema"] < -th) & ((1 - arr["bc"]) < 0.65)
        rules.append((f"ema {th} +{int(g*100)} sl{'-' if s is None else int(s*100)} h{h}", su, sd, dict(tp=g, sl=s, hold=h)))
    return rules


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--maker-exit", action="store_true")
    a = ap.parse_args()
    wins, arr, meta = load(a.data)
    res = meta.result.astype(int).to_numpy()
    F = btc_paths(a.data, wins, meta.strike_kalshi.to_numpy(float))
    days = meta.day.to_numpy(); ud = sorted(set(days)); test_days = ud[MIN_TRAIN_DAYS:]
    print(f"windows {len(wins)}  days {len(ud)}  test days {len(test_days)} ({test_days[0]}..{test_days[-1]})")
    # sanity: does the BTC fair value track Kalshi's mid?
    mid = (arr["bc"] + arr["ac"]) / 2
    okm = np.isfinite(mid) & np.isfinite(F["fair"])
    print(f"fair vs Kalshi mid: corr {np.corrcoef(mid[okm], F['fair'][okm])[0,1]:.3f}, mean |diff| {np.mean(np.abs(mid[okm]-F['fair'][okm]))*100:.1f}c")
    rules = rule_grid(arr, F)
    print("rules", len(rules))
    P = np.full((len(rules), len(wins)), np.nan); info = []
    for i, (name, su, sd, kw) in enumerate(rules):
        pnl, ej, es, ep, kind = simulate(arr, res, np.nan_to_num(su, nan=0).astype(bool), np.nan_to_num(sd, nan=0).astype(bool), maker_exit=a.maker_exit, **kw)
        P[i] = pnl
        n = np.isfinite(pnl).sum()
        info.append(dict(rule=name, family=name.split()[0], n=int(n), pnl=float(np.nansum(pnl)), per_trade=float(np.nanmean(pnl)) if n else None,
                         win=float(np.mean(pnl[np.isfinite(pnl)] > 0)) if n else None, tp_rate=float(np.mean(kind[np.isfinite(pnl)] == "tp")) if n else None))
    I = pd.DataFrame(info)
    # the user's exact rule (pre-specified, so the full sample is out of sample for it)
    user = I[I.rule.str.startswith("band 30-37c->70c") | I.rule.str.contains(r"band (?:50|55)-\d+c->(?:65|70)c", regex=True)]
    print("\nYOUR RULES (pre-specified: 30c->70c, and cash out at 65-70c), all windows:")
    print(user.sort_values("rule").to_string(index=False))
    hw = I[I.n >= 200].sort_values("win", ascending=False).head(8)
    print("\nHIGHEST WIN RATES (>=200 trades): a high win rate is not a profit")
    print(hw.to_string(index=False))
    print("\nTop 12 by total P&L over ALL days (in-sample, for orientation only):")
    print(I.sort_values("pnl", ascending=False).head(12).to_string(index=False))
    # walk-forward: each family picks its best rule on earlier days, trades the next day
    out = {"windows": len(wins), "test_days": [str(test_days[0]), str(test_days[-1])], "maker_exit": a.maker_exit, "families": {}, "user_rule": user.to_dict("records")}
    print("\nWALK-FORWARD (rule picked on earlier days only, scored on the next day):")
    for fam in sorted(I.family.unique()):
        ids = np.where(I.family == fam)[0]
        pnl_wf = np.full(len(wins), np.nan); picks = []
        for d in test_days:
            tr = days < d; te = days == d
            tot = np.nansum(P[np.ix_(ids, np.where(tr)[0])], axis=1); cnt = np.isfinite(P[np.ix_(ids, np.where(tr)[0])]).sum(axis=1)
            tot = np.where(cnt >= 30, tot, -np.inf)
            best = ids[int(np.argmax(tot))]; picks.append(I.rule[best])
            pnl_wf[te] = P[best, te]
        m = np.isfinite(pnl_wf); x = pnl_wf[m]
        lo, hi = MS.day_boot(days[m], x) if m.any() else (0, 0)
        out["families"][fam] = dict(trades=int(m.sum()), pnl=round(float(x.sum()), 2), per_trade_c=round(float(x.mean() * 100), 2) if m.any() else None,
                                    win=round(float((x > 0).mean()), 3) if m.any() else None, ci95=[round(lo, 2), round(hi, 2)],
                                    picks=pd.Series(picks).value_counts().head(3).to_dict())
        print(f"  {fam:6s} trades {m.sum():5d}  P&L ${x.sum():+8.2f}  per trade {x.mean()*100 if m.any() else 0:+.2f}c  win {((x>0).mean() if m.any() else 0):.0%}  95% CI ${lo:+.2f}..${hi:+.2f}  most picked: {pd.Series(picks).value_counts().index[0]}")
    I.to_csv(ROOT / "research" / ("scalp_rules_maker.csv" if a.maker_exit else "scalp_rules.csv"), index=False)
    (ROOT / "docs" / ("scalp_study_maker.json" if a.maker_exit else "scalp_study.json")).write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
