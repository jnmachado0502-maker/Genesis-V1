"""Speed scalps: does Kalshi's price lag BTC by seconds, and can that be traded after fees?

Data: 1-second windows from scripts/seconds_backfill.py (Kalshi trades + Kraken BTC trades) and/or the
monitor's monitor/seconds files. Kalshi's ask/bid at each second = the last price a YES taker paid / a NO
taker sold at, forward-filled for at most STALE seconds.

1. LAG: when BTC's implied fair value moves, how fast does Kalshi's mid follow? (gap closing by horizon)
2. SCALPS: buy the side whose fair value (from live BTC) exceeds its ask by >= d, `lat` seconds later at that
   second's ask + taker fee; sell when the bid reaches entry + g (minus fee) or after h seconds at the bid
   (minus fee); hold to settlement if the window ends first. One position at a time, many per window.
   Also: BTC burst (>= x sigma in the last 5 s) -> buy that side. Settings chosen on earlier days only.

  python scripts/speed_study.py --dirs DIR [DIR ...]
"""
from __future__ import annotations

import argparse, itertools, json, sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
import market_study as MS  # noqa: E402

STALE = 20
N = 1200            # seconds -300 .. 899
OFF = 300


def fee(p):
    return 0.07 * p * (1 - p)


def ffill_limit(x, lim):
    out = x.copy(); last = np.nan; age = lim + 1
    for i in range(len(x)):
        if np.isfinite(x[i]):
            last, age = x[i], 0
        else:
            age += 1
            out[i] = last if age <= lim else np.nan
    return out


def load(dirs):
    L = pd.read_csv(ROOT / "monitor" / "ledger.csv", parse_dates=["window"]).drop_duplicates("window").set_index("window")
    W = []
    for d in dirs:
        for f in sorted(Path(d).rglob("*.csv.gz")):
            hhmm = f.name.split(".")[0]
            T = pd.Timestamp(f"{f.parent.name} {hhmm[:2]}:{hhmm[2:]}", tz="UTC")
            if T not in L.index or pd.isna(L.loc[T, "result"]):
                continue
            x = pd.read_csv(f)
            if "btc" not in x or "k_ask" not in x or x.btc.notna().sum() < 300 or x.k_ask.notna().sum() < 300:
                continue
            x = x.set_index("sec").reindex(range(-OFF, 900))
            btc = x.btc.ffill().to_numpy(float)
            ask = ffill_limit(x.k_ask.to_numpy(float), STALE); bid = ffill_limit(x.k_bid.to_numpy(float), STALE)
            bad = ~(np.isfinite(ask) & np.isfinite(bid)) | (ask < bid) | (ask - bid > 0.10)
            ask[bad] = np.nan; bid[bad] = np.nan
            W.append(dict(T=T, btc=btc, ask=ask, bid=bid, strike=float(L.loc[T, "strike_kalshi"]), res=int(L.loc[T, "result"]),
                          bv=x.get("btc_bv", pd.Series(0, index=x.index)).fillna(0).to_numpy(float),
                          sv=x.get("btc_sv", pd.Series(0, index=x.index)).fillna(0).to_numpy(float)))
    # dedupe (backfill + monitor may both have a window)
    seen, out = set(), []
    for w in W:
        if w["T"] not in seen:
            seen.add(w["T"]); out.append(w)
    return out


def add_fair(w):
    """Fair UP value from live BTC: per-second vol from the 5 minutes before each second."""
    p = w["btc"]; lr = np.diff(np.log(p), prepend=np.nan)
    s = pd.Series(lr).rolling(300, min_periods=120).std().to_numpy()
    s = np.where(s > 0, s, np.nan)
    secs = np.arange(-OFF, 900)
    rem = np.maximum(900 - secs, 0) + 20         # + ~20 s for the final-minute averaging
    z = np.log(p / w["strike"]) / (s * np.sqrt(rem))
    w["fair"] = norm.cdf(z)
    w["z5"] = np.concatenate([[np.nan] * 5, np.log(p[5:] / p[:-5])]) / (s * np.sqrt(5))
    w["mid"] = (w["ask"] + w["bid"]) / 2
    return w


def lag_table(W):
    rows = []
    for h in (1, 2, 5, 10, 30, 60):
        g, dm = [], []
        for w in W:
            i = np.arange(OFF + 60, OFF + 840 - h)
            gap = w["fair"][i] - w["mid"][i]; d = w["mid"][i + h] - w["mid"][i]
            ok = np.isfinite(gap) & np.isfinite(d)
            g.append(gap[ok]); dm.append(d[ok])
        g, dm = np.concatenate(g), np.concatenate(dm)
        beta = float(np.sum(g * dm) / np.sum(g * g)) if len(g) else np.nan
        big = np.abs(g) >= 0.05
        rows.append(dict(h=h, n=int(len(g)), closes=round(beta, 3), big_gap_n=int(big.sum()),
                         big_gap_move_c=round(float(np.mean(np.sign(g[big]) * dm[big]) * 100), 2) if big.any() else None))
    return pd.DataFrame(rows)


def run(W, kind, d, h, g, lat):
    """Returns list of (window index, pnl)."""
    out = []
    for wi, w in enumerate(W):
        t = OFF + 30
        while t < OFF + 840 - lat:
            sig = 0
            if kind == "lag":
                fu, fd = w["fair"][t] - w["ask"][t], (1 - w["fair"][t]) - (1 - w["bid"][t])
                sig = 1 if fu >= d else -1 if fd >= d else 0
            else:  # burst
                z = w["z5"][t]
                sig = 1 if z >= d else -1 if z <= -d else 0
            if not sig:
                t += 1; continue
            e = t + lat
            a = w["ask"][e] if sig == 1 else 1 - w["bid"][e]
            if not (np.isfinite(a) and 0.05 <= a <= 0.95):
                t += 1; continue
            cost = a + fee(a); pnl = None
            for u in range(e + 1, min(e + h, OFF + 899) + 1):
                b = w["bid"][u] if sig == 1 else 1 - w["ask"][u]
                if not np.isfinite(b):
                    continue
                if g is not None and b >= a + g:
                    pnl = b - fee(b) - cost; break
                if u == e + h:
                    pnl = b - fee(b) - cost; break
            if pnl is None:
                if e + h >= OFF + 899:
                    pnl = float((w["res"] == 1) == (sig == 1)) - cost
                else:
                    t += 1; continue
            out.append((wi, pnl, sig, a))
            t = e + (h if pnl is not None else 1) + 1
    return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--dirs", nargs="+", required=True); a = ap.parse_args()
    W = [add_fair(w) for w in load(a.dirs)]
    if not W:
        print("no usable windows"); return
    days = np.array([w["T"].tz_convert("America/New_York").date() for w in W]); ud = sorted(set(days))
    print(f"windows {len(W)}  days {len(ud)} ({ud[0]}..{ud[-1]})")
    lt = lag_table(W)
    print("\nLAG: fraction of the fair-vs-Kalshi gap that closes within h seconds, and the move after big (>=5c) gaps:")
    print(lt.to_string(index=False))
    grid = [("lag", d, h, g, lat) for d, h, g, lat in itertools.product([0.03, 0.05, 0.08, 0.12], [5, 10, 30, 60, 120], [None, 0.03, 0.05, 0.10], [1, 2])]
    grid += [("burst", x, h, g, lat) for x, h, g, lat in itertools.product([1.5, 2.0, 3.0], [5, 10, 30, 60], [None, 0.03, 0.05], [1, 2])]
    res = {}
    for cfg in grid:
        tr = run(W, *cfg)
        res[cfg] = tr
    # in-sample overview
    summ = []
    for cfg, tr in res.items():
        if not tr:
            continue
        p = np.array([x[1] for x in tr])
        summ.append(dict(cfg=f"{cfg[0]} d={cfg[1]} h={cfg[2]}s g={cfg[3]} lat={cfg[4]}s", n=len(p), win=round(float((p > 0).mean()), 3), per_c=round(float(p.mean() * 100), 2)))
    S = pd.DataFrame(summ).sort_values("per_c", ascending=False)
    print(f"\n{len(S)} configs; best 10 in-sample (orientation only):"); print(S.head(10).to_string(index=False))
    print("share of configs with positive average:", round(float((S.per_c > 0).mean()), 3))
    # walk-forward by day: pick the best config (>= 30 trades) on earlier days, trade the next day
    test_days = ud[max(3, len(ud) // 3):]
    wf = []
    for dday in test_days:
        best, bv = None, -1e9
        for cfg, tr in res.items():
            p = [x[1] for x in tr if days[x[0]] < dday]
            if len(p) >= 30 and np.mean(p) > bv:
                best, bv = cfg, np.mean(p)
        if best:
            wf += [(days[x[0]], x[1]) for x in res[best] if days[x[0]] == dday]
    out = dict(windows=len(W), days=[str(ud[0]), str(ud[-1])], lag=lt.to_dict("records"), top=S.head(15).to_dict("records"),
               share_positive=float((S.per_c > 0).mean()))
    if wf:
        d_, p_ = zip(*wf); p_ = np.array(p_)
        lo, hi = MS.day_boot(np.array(d_), p_)
        print(f"\nWALK-FORWARD over {len(test_days)} days: {len(p_)} scalps, win {np.mean(p_ > 0):.0%}, {p_.mean()*100:+.2f}c per scalp, total ${p_.sum():+.2f} (95% CI ${lo:+.2f}..${hi:+.2f})")
        out["walkforward"] = dict(n=int(len(p_)), win=float(np.mean(p_ > 0)), per_c=float(p_.mean() * 100), total=float(p_.sum()), ci=[lo, hi])
    (ROOT / "docs" / "speed_study.json").write_text(json.dumps(out, indent=1, default=str))


if __name__ == "__main__":
    main()
