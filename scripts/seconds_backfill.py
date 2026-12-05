"""Backfill a 1-second record of past windows: every Kalshi trade and every Kraken BTC trade.

Per window (T-300s .. T+900s), one row per second:
  k_ask / k_bid   last price a YES taker paid (the ask) / a NO taker sold YES at (the bid)
  k_vy / k_vn     contracts bought by YES / NO takers in that second
  btc             last Kraken BTC/USD trade price (Kraken is one of the exchanges in Kalshi's CF BRTI index)
  btc_bv / btc_sv BTC bought / sold by takers in that second
Same layout as the monitor's monitor/seconds files (plus aggressor volume). Runs on GitHub Actions
(workflow `seconds-backfill`), sharded.
"""
import argparse, sys, time
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m.live import KalshiPublic  # noqa: E402


def kraken_trades(t0, t1, s):
    """All Kraken XBT/USD trades in [t0, t1) (seconds)."""
    out, since = [], int(t0 * 1e9)
    for _ in range(40):
        for attempt in range(5):
            r = s.get("https://api.kraken.com/0/public/Trades", params={"pair": "XBTUSD", "since": since, "count": 1000}, timeout=15)
            js = r.json()
            if not js.get("error"):
                break
            time.sleep(2 + 3 * attempt)          # EAPI:Too many requests
        else:
            raise RuntimeError(js.get("error"))
        rows = next(v for k, v in js["result"].items() if k != "last")
        if not rows:
            break
        out += [(float(x[2]), float(x[0]), float(x[1]), x[3]) for x in rows]
        last_t = float(rows[-1][2])
        since = int(js["result"]["last"])
        time.sleep(1.1)
        if last_t >= t1 or len(rows) < 2:
            break
    return [x for x in out if t0 <= x[0] < t1]


def one_window(k, s, T, ticker):
    sec = np.arange(-300, 900)
    df = pd.DataFrame(index=sec)
    tr = k.trades(ticker, min_ts=T.timestamp() - 60, max_ts=T.timestamp() + 900, max_pages=150)
    if tr:
        d = pd.DataFrame(tr)
        d["s"] = ((d.ts - T).dt.total_seconds() // 1).astype(int)
        y, n = d[d.taker == "yes"], d[d.taker == "no"]
        df["k_ask"] = y.groupby("s").yes_price.last().reindex(sec)
        df["k_bid"] = n.groupby("s").yes_price.last().reindex(sec)
        df["k_vy"] = y.groupby("s")["count"].sum().reindex(sec).fillna(0)
        df["k_vn"] = n.groupby("s")["count"].sum().reindex(sec).fillna(0)
    b = kraken_trades(T.timestamp() - 300, T.timestamp() + 900, s)
    if b:
        d = pd.DataFrame(b, columns=["t", "p", "v", "side"])
        d["s"] = (d.t - T.timestamp()).astype(int)
        df["btc"] = d.groupby("s").p.last().reindex(sec)
        df["btc_bv"] = d[d.side == "b"].groupby("s").v.sum().reindex(sec).fillna(0)
        df["btc_sv"] = d[d.side == "s"].groupby("s").v.sum().reindex(sec).fillna(0)
    return df.reset_index(names="sec")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=10)
    ap.add_argument("--shard", type=int, default=0); ap.add_argument("--nshards", type=int, default=1)
    ap.add_argument("--out", default="out/seconds")
    a = ap.parse_args()
    L = pd.read_csv(ROOT / "monitor" / "ledger.csv", parse_dates=["window"]).dropna(subset=["ticker"]).drop_duplicates("window")
    L = L[L.window >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=a.days)].sort_values("window").iloc[a.shard::a.nshards]
    k, s, t0 = KalshiPublic(), requests.Session(), time.time()
    for i, (T, tic) in enumerate(L[["window", "ticker"]].itertuples(index=False)):
        p = Path(a.out) / T.strftime("%Y-%m-%d") / (T.strftime("%H%M") + ".csv.gz")
        if p.exists():
            continue
        try:
            df = one_window(k, s, T, tic)
        except Exception as e:
            print("fail", tic, repr(e)[:160], flush=True); continue
        p.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(p, index=False, float_format="%.6g")
        if i % 20 == 0:
            print(f"{i}/{len(L)} {tic} {time.time()-t0:.0f}s", flush=True)
    print("done", len(L))


if __name__ == "__main__":
    main()
