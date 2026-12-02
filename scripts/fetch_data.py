"""Download real one-minute BTC/USD candles.

  python scripts/fetch_data.py --source github --since 2022-01-01 --out data/btcusd_1m.csv.gz
      Bitstamp history via the public GitHub mirror (needs git + github.com).
  python scripts/fetch_data.py --source coinbase --minutes 4320 --out data/coinbase_recent.csv.gz
      Recent bars from a public exchange REST API (coinbase | kraken | bitstamp).
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from btc15m import data  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default="github", choices=["github", *data.SOURCES])
    ap.add_argument("--since", default="2022-01-01")
    ap.add_argument("--minutes", type=int, default=3000)
    ap.add_argument("--mirror-dir", default="data/mirror")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.source == "github":
        m = data.fetch_github_mirror(a.mirror_dir, a.since)
    else:
        m = data.SOURCES[a.source]().recent(a.minutes)
    out = m.drop(columns="stale").reset_index(names="timestamp")
    out.to_csv(a.out, index=False)
    print(f"{len(out)} minutes {out.timestamp.min()} -> {out.timestamp.max()}, stale={m.stale.mean():.2%} -> {a.out}")


if __name__ == "__main__":
    main()
