"""Historical and live one-minute BTC/USD candles (read-only, public endpoints).

Canonical frame: DatetimeIndex (UTC, minute OPEN time, regular 1-min grid),
float columns open, high, low, close, volume and bool column `stale`.
`stale` marks minutes with no real trade information: zero volume (the
Bitstamp mirror fills missing minutes with flat zero-volume candles), gaps
we forward-filled, or OHLC rows that fail sanity checks.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import subprocess
import time

import numpy as np
import pandas as pd

COLS = ["open", "high", "low", "close", "volume"]

# Public mirror of Bitstamp BTC/USD 1-minute candles, updated daily.
# Bitstamp is one of the constituent exchanges of the CF Bitcoin Real-Time Index.
GITHUB_MIRROR = "https://github.com/ff137/bitstamp-btcusd-minute-data"


def _to_utc_index(ts: pd.Series) -> pd.DatetimeIndex:
    if not pd.api.types.is_datetime64_any_dtype(ts) and not pd.api.types.is_numeric_dtype(ts):
        num = pd.to_numeric(ts, errors="coerce")
        if num.notna().all():  # unix seconds/ms sent as strings (Bitstamp does)
            ts = num
    if pd.api.types.is_numeric_dtype(ts):
        unit = "ms" if ts.max() > 1e11 else "s"
        return pd.DatetimeIndex(pd.to_datetime(ts, unit=unit, utc=True))
    return pd.DatetimeIndex(pd.to_datetime(ts, utc=True))


def normalize(raw: pd.DataFrame) -> pd.DataFrame:
    """Validate and regularize a candle table. Never invents prices silently:
    filled minutes are flat at the previous close and flagged stale=True."""
    d = raw.copy()
    if "timestamp" in d.columns:
        d.index = _to_utc_index(d.pop("timestamp"))
    elif not isinstance(d.index, pd.DatetimeIndex):
        raise ValueError("need a 'timestamp' column or DatetimeIndex")
    d = d[COLS].apply(pd.to_numeric, errors="coerce")
    d = d[~d.index.duplicated(keep="last")].sort_index()
    if (d.index.second != 0).any():
        raise ValueError("timestamps must be whole minutes (bar open time)")
    o, h, l, c, v = (d[k] for k in COLS)
    bad = ~((l > 0) & (l <= np.minimum(o, c)) & (h >= np.maximum(o, c)) & (v >= 0))
    d.loc[bad, COLS] = np.nan
    d = d.asfreq("min")
    missing = d["close"].isna()
    prev_close = d["close"].ffill()
    for k in ["open", "high", "low", "close"]:
        d[k] = d[k].fillna(prev_close)
    d["volume"] = d["volume"].fillna(0.0)
    d["stale"] = missing | (d["volume"] <= 0)
    return d.dropna(subset=["close"]).astype({k: "float64" for k in COLS})


def composite(frames) -> pd.DataFrame:
    """Average several exchanges' candles minute by minute (OHLC mean over the sources that traded
    in that minute, volume summed), then regularize. Kalshi settles on CF Benchmarks' multi-exchange
    BRTI index, and on Nov 2026 - Dec 2026 live windows a Bitstamp+Coinbase composite tracked it
    better than Bitstamp alone (scripts/composite_study.py). One frame: returned as is."""
    frames = [f for f in frames if f is not None and len(f)]
    if not frames:
        raise ValueError("no frames")
    if len(frames) == 1:
        return frames[0]
    idx = frames[0].index
    for f in frames[1:]:
        idx = idx.union(f.index)
    num = {k: pd.Series(0.0, index=idx) for k in ["open", "high", "low", "close"]}
    cnt = pd.Series(0.0, index=idx)
    vol = pd.Series(0.0, index=idx)
    for f in frames:
        f = f.reindex(idx)
        ok = f["close"].notna() & ~f.get("stale", pd.Series(False, index=idx)).fillna(True).astype(bool)
        for k in num:
            num[k] = num[k] + f[k].where(ok, 0.0)
        cnt = cnt + ok.astype(float)
        vol = vol + f["volume"].where(ok, 0.0)
    out = pd.DataFrame({k: (num[k] / cnt).where(cnt > 0) for k in num})
    out["volume"] = vol
    out = out.dropna(subset=["close"])
    return normalize(out.reset_index(names="timestamp"))


def load_csv(path) -> pd.DataFrame:
    return normalize(pd.read_csv(path))


def fetch_github_mirror(dest="data/mirror", since="2022-01-01") -> pd.DataFrame:
    """Clone (or update) the Bitstamp minute-data mirror and return candles
    since `since`. Requires git and network access to github.com."""
    dest = pathlib.Path(dest)
    if (dest / ".git").exists():
        subprocess.run(["git", "-C", str(dest), "pull", "--ff-only"], check=True)
    else:
        subprocess.run(["git", "clone", "--depth", "1", GITHUB_MIRROR, str(dest)], check=True)
    hist = pd.read_csv(dest / "data/historical/btcusd_bitstamp_1min_2012-2025.csv.gz")
    upd = pd.read_csv(dest / "data/updates/btcusd_bitstamp_1min_latest.csv")
    t0 = pd.Timestamp(since, tz="UTC").timestamp()
    both = pd.concat([hist[hist.timestamp >= t0], upd[upd.timestamp >= t0]])
    return normalize(both.drop_duplicates("timestamp", keep="last"))


# ---------------------------------------------------------------- live REST
class CandleSource:
    """Read-only REST candle source. Returns completed 1-min bars only."""

    name = "base"

    def __init__(self, session=None):
        import requests  # imported lazily so offline research needs no network libs

        self.s = session or requests.Session()

    def _get(self, url, params=None, tries=4):
        last = None
        for i in range(tries):
            try:
                r = self.s.get(url, params=params, timeout=15)
                r.raise_for_status()
                return r.json()
            except Exception as e:  # network errors are retried, then raised
                last = e
                time.sleep(1.5 * 2 ** i)
        raise RuntimeError(f"{self.name}: request failed: {last}")

    def recent(self, minutes: int = 300) -> pd.DataFrame:
        raise NotImplementedError

    @staticmethod
    def _completed(d: pd.DataFrame, now=None) -> pd.DataFrame:
        now = now or dt.datetime.now(dt.timezone.utc)
        cutoff = pd.Timestamp(now).floor("min")  # bar opening at cutoff is still forming
        return d[d.index < cutoff]


class CoinbaseSource(CandleSource):
    name = "coinbase"
    URL = "https://api.exchange.coinbase.com/products/BTC-USD/candles"

    def recent(self, minutes=300):
        end = dt.datetime.now(dt.timezone.utc).replace(second=0, microsecond=0)
        frames = []
        start = end - dt.timedelta(minutes=minutes)
        while start < end:
            stop = min(start + dt.timedelta(minutes=300), end)
            rows = self._get(self.URL, {"start": start.isoformat(), "end": stop.isoformat(), "granularity": 60})
            frames.append(pd.DataFrame(rows, columns=["timestamp", "low", "high", "open", "close", "volume"]))
            start = stop
            time.sleep(0.25)
        d = pd.concat(frames)
        return self._completed(normalize(d))


class KrakenSource(CandleSource):
    name = "kraken"
    URL = "https://api.kraken.com/0/public/OHLC"

    def recent(self, minutes=300):
        js = self._get(self.URL, {"pair": "XBTUSD", "interval": 1})
        if js.get("error"):
            raise RuntimeError(js["error"])
        rows = next(v for k, v in js["result"].items() if k != "last")
        d = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "vwap", "volume", "count"])
        return self._completed(normalize(d.drop(columns=["vwap", "count"]))).tail(minutes)


class BitstampSource(CandleSource):
    name = "bitstamp"
    URL = "https://www.bitstamp.net/api/v2/ohlc/btcusd/"

    def recent(self, minutes=300):
        end = int(dt.datetime.now(dt.timezone.utc).timestamp()) // 60 * 60
        frames, left = [], int(minutes)
        while left > 0:
            n = min(left, 1000)
            js = self._get(self.URL, {"step": 60, "limit": n, "end": end})
            d = pd.DataFrame(js["data"]["ohlc"])
            if d.empty:
                break
            frames.append(d)
            end = int(pd.to_numeric(d["timestamp"]).min()) - 60
            left -= n
            time.sleep(0.25)
        return self._completed(normalize(pd.concat(frames)))


SOURCES = {"coinbase": CoinbaseSource, "kraken": KrakenSource, "bitstamp": BitstampSource}
