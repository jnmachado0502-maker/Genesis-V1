"""Backfill Kalshi 1-minute candlesticks (yes bid / yes ask / last trade OHLC) for every ledger window.

One request per window. Output: long CSV, one row per (window, minute). Runs on GitHub Actions (workflow
`scalp-data`), because Kalshi isn't reachable from everywhere.
"""
import argparse, sys, time
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m.live import KalshiPublic, _f  # noqa: E402


def px(c, side, which):
    d = c.get(side) or {}
    v = d.get(f"{which}_dollars")
    if v is None and d.get(which) is not None:
        v = d[which] / 100.0
    return _f(v)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=str(ROOT / "monitor" / "ledger.csv"))
    ap.add_argument("--out", default="kalshi_candles.csv.gz")
    ap.add_argument("--shard", type=int, default=0); ap.add_argument("--nshards", type=int, default=1)
    a = ap.parse_args()
    L = pd.read_csv(a.ledger, parse_dates=["window"])
    W = L.dropna(subset=["ticker"]).drop_duplicates("window")[["window", "ticker"]].iloc[a.shard::a.nshards]
    k, rows, t0 = KalshiPublic(), [], time.time()
    for i, (T, tic) in enumerate(W.itertuples(index=False)):
        cs = None
        for hist in (False, True):
            try:
                cs = k.candles(tic, T - pd.Timedelta(minutes=1), T + pd.Timedelta(minutes=15), historical=hist)
                if cs:
                    break
            except Exception as e:
                cs = None
        if not cs:
            print("no candles", tic, flush=True); continue
        for c in cs:
            r = dict(window=T, ticker=tic, end=pd.Timestamp(int(c["end_period_ts"]), unit="s", tz="UTC"),
                     volume=_f(c.get("volume_fp")) if c.get("volume_fp") is not None else _f(c.get("volume")),
                     oi=_f(c.get("open_interest_fp")) if c.get("open_interest_fp") is not None else _f(c.get("open_interest")))
            for side, tag in (("yes_bid", "b"), ("yes_ask", "a"), ("price", "p")):
                for w in ("open", "high", "low", "close"):
                    r[f"{tag}_{w[0]}"] = px(c, side, w)
            rows.append(r)
        if i % 200 == 0:
            print(f"{i}/{len(W)} {tic} candles={len(cs)} {time.time()-t0:.0f}s", flush=True)
        time.sleep(0.05)
    pd.DataFrame(rows).to_csv(a.out, index=False)
    print("done", len(rows))


if __name__ == "__main__":
    main()
