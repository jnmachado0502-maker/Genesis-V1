"""Backfill Kalshi order flow (public trades) for every window in monitor/ledger.csv.

For each window and decision minute k (5, 8, 10) it records taker-YES vs taker-NO volume, trade counts,
VWAP and last trade, using only trades before T+k. Output: CSV, one row per (window, k).
Runs on GitHub Actions (Kalshi is reachable there): workflow `kalshi-flow`.
"""
import argparse, sys, time
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m.live import KalshiPublic, flow_features  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=str(ROOT / "monitor" / "ledger.csv"))
    ap.add_argument("--out", default="kalshi_flow.csv.gz")
    ap.add_argument("--ks", default="5,8,10")
    ap.add_argument("--since", default=None)
    a = ap.parse_args()
    ks = [int(x) for x in a.ks.split(",")]
    L = pd.read_csv(a.ledger, parse_dates=["window"])
    W = L.dropna(subset=["ticker"]).drop_duplicates("window")[["window", "ticker"]]
    if a.since:
        W = W[W.window >= pd.Timestamp(a.since, tz="UTC")]
    done = set()
    if Path(a.out).exists():
        old = pd.read_csv(a.out, parse_dates=["window"]); done = set(old.window)
        rows = old.to_dict("records")
    else:
        rows = []
    k = KalshiPublic()
    t0 = time.time()
    for i, (T, tic) in enumerate(W.itertuples(index=False)):
        if T in done:
            continue
        try:
            tr = k.trades(tic, min_ts=T.timestamp() - 60, max_ts=T.timestamp() + max(ks) * 60 + 1)
        except Exception as e:
            print("fail", tic, repr(e)[:120], flush=True); continue
        for kk in ks:
            rows.append(dict(window=T, k=kk, ticker=tic, **flow_features(tr, T + pd.Timedelta(minutes=kk))))
        if i % 100 == 0:
            print(f"{i}/{len(W)} {tic} trades={len(tr)} {time.time()-t0:.0f}s", flush=True)
            pd.DataFrame(rows).to_csv(a.out, index=False)
        time.sleep(0.05)
    pd.DataFrame(rows).to_csv(a.out, index=False)
    print("done", len(rows))


if __name__ == "__main__":
    main()
