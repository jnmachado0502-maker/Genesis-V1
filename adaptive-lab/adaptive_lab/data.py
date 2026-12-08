"""Data sources (with their licences), loading, and validation of 1-minute BTC/USD bars.

Only sources whose terms permit reuse for this purpose are enabled by default:

* ``bitstamp_mirror`` - github.com/ff137/bitstamp-btcusd-minute-data
    - 2012-01-01 .. 2025-01-07: derived from the Kaggle dataset "Bitcoin Historical Data" (Zielak), CC BY-SA 4.0
    - 2025-01-07 onward: daily updates from Bitstamp's public API, published by the repo under CC BY 4.0
  Creative Commons BY / BY-SA allow use for any purpose (including machine learning) with attribution;
  BY-SA additionally requires derived *datasets* to be shared alike. This app redistributes no data.
  Updates daily, so "live" mode on this source is delayed by up to a day.

* ``coinbase_public`` - Coinbase Exchange public REST candles. DISABLED by default: Coinbase's API terms do
  not explicitly address machine-learning use, so you must review them yourself and pass
  ``accept_terms=True`` (CLI: ``--accept-source-terms coinbase_public``). Real-time, read-only.

No source is scraped from web pages, and nothing here can place orders.
"""
from __future__ import annotations

import dataclasses
import io
import subprocess
import time
from pathlib import Path

import numpy as np
import pandas as pd

COLUMNS = ["open", "high", "low", "close", "volume"]


@dataclasses.dataclass(frozen=True)
class SourceInfo:
    name: str
    url: str
    licence: str
    ml_use: str          # what the licence says about ML / any-purpose use
    realtime: bool
    enabled_by_default: bool


SOURCES = {
    "bitstamp_mirror": SourceInfo(
        "bitstamp_mirror", "https://github.com/ff137/bitstamp-btcusd-minute-data",
        "CC BY-SA 4.0 (history to 2025-01-07, from Kaggle 'Bitcoin Historical Data' by Zielak); CC BY 4.0 (daily updates)",
        "Creative Commons BY/BY-SA permit use for any purpose with attribution", realtime=False, enabled_by_default=True),
    "coinbase_public": SourceInfo(
        "coinbase_public", "https://api.exchange.coinbase.com/products/BTC-USD/candles",
        "Coinbase API terms (review required)", "not explicit; user must review and accept", realtime=True, enabled_by_default=False),
    "csv": SourceInfo("csv", "local file", "whatever licence your file has", "your responsibility", realtime=False, enabled_by_default=True),
}

MIRROR_URL = "https://github.com/ff137/bitstamp-btcusd-minute-data.git"


class DataError(RuntimeError):
    pass


# ---------------------------------------------------------------- validation
def validate(df: pd.DataFrame, fill_gaps: bool = True) -> pd.DataFrame:
    """Return a clean, regular 1-minute frame indexed by UTC timestamps.

    Checks: required columns, numeric values, positive prices, high >= max(open, close), low <= min(open, close),
    unique sorted timestamps. Missing minutes are forward-filled as flat zero-volume bars and flagged ``stale``
    (so no information from the future is used to fill a gap)."""
    if df is None or len(df) == 0:
        raise DataError("empty data")
    missing = [c for c in COLUMNS if c not in df.columns]
    if missing:
        raise DataError(f"missing columns: {missing}")
    d = df.copy()
    if not isinstance(d.index, pd.DatetimeIndex):
        if "timestamp" not in d.columns:
            raise DataError("need a DatetimeIndex or a 'timestamp' column")
        ts = d["timestamp"]
        if pd.api.types.is_numeric_dtype(ts):
            ts = pd.to_datetime(ts.astype("int64"), unit="s", utc=True)
        else:
            ts = pd.to_datetime(ts, utc=True)
        d.index = ts
    if d.index.tz is None:
        d.index = d.index.tz_localize("UTC")
    prior_stale = d["stale"].astype(bool) if "stale" in d.columns else None   # keep flags from an earlier validation
    d = d[COLUMNS].apply(pd.to_numeric, errors="coerce")
    d = d[~d.index.duplicated(keep="last")].sort_index()
    bad = d[COLUMNS[:4]].isna().any(axis=1) | (d[COLUMNS[:4]] <= 0).any(axis=1)
    bad |= d.high < d[["open", "close"]].max(axis=1) - 1e-9
    bad |= d.low > d[["open", "close"]].min(axis=1) + 1e-9
    d = d[~bad]
    if len(d) == 0:
        raise DataError("no valid rows after validation")
    d.index = d.index.floor("min")
    d = d[~d.index.duplicated(keep="last")]
    d["volume"] = d["volume"].fillna(0).clip(lower=0)
    def merge_prior(flags):
        if prior_stale is None:
            return flags
        p = prior_stale.copy(); p.index = p.index.floor("min"); p = p[~p.index.duplicated(keep="last")]
        return flags | p.reindex(d.index).fillna(False).astype(bool).to_numpy()
    if not fill_gaps:
        d["stale"] = merge_prior(np.zeros(len(d), bool))
        return d
    full = pd.date_range(d.index[0], d.index[-1], freq="1min", tz="UTC")
    stale = ~full.isin(d.index)
    d = d.reindex(full)
    close = d["close"].ffill()
    for c in ("open", "high", "low"):
        d[c] = d[c].fillna(close)
    d["close"] = close
    d["volume"] = d["volume"].fillna(0)
    d["stale"] = merge_prior(np.asarray(stale, bool))
    return d


def quality_report(d: pd.DataFrame) -> dict:
    return dict(rows=int(len(d)), start=str(d.index[0]), end=str(d.index[-1]),
                stale_share=round(float(d["stale"].mean()), 5) if "stale" in d else None,
                max_gap_minutes=int(_max_run(d["stale"].to_numpy())) if "stale" in d else None)


def _max_run(x: np.ndarray) -> int:
    best = cur = 0
    for v in x:
        cur = cur + 1 if v else 0
        best = max(best, cur)
    return best


# ---------------------------------------------------------------- loaders
def load_csv(path, **kw) -> pd.DataFrame:
    p = Path(path)
    if not p.exists():
        raise DataError(f"file not found: {p}")
    if p.suffix == ".pkl":
        return validate(pd.read_pickle(p), **kw)
    return validate(pd.read_csv(p), **kw)


def load_bitstamp_mirror(dest="data/mirror", since="2022-01-01", update=True) -> pd.DataFrame:
    """Clone/update the CC-licensed mirror (needs git + network) and return validated bars since `since`."""
    dest = Path(dest)
    try:
        if (dest / ".git").exists():
            if update:
                subprocess.run(["git", "-C", str(dest), "pull", "--ff-only", "-q"], check=True, timeout=600)
        else:
            subprocess.run(["git", "clone", "-q", "--depth", "1", MIRROR_URL, str(dest)], check=True, timeout=1800)
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        raise DataError(f"could not fetch the mirror: {e}") from e
    hist = dest / "data/historical/btcusd_bitstamp_1min_2012-2025.csv.gz"
    upd = dest / "data/updates/btcusd_bitstamp_1min_latest.csv"
    if not hist.exists():
        raise DataError(f"mirror layout changed: {hist} missing")
    t0 = pd.Timestamp(since, tz="UTC").timestamp()
    parts = [pd.read_csv(hist)]
    if upd.exists():
        parts.append(pd.read_csv(upd))
    df = pd.concat(parts)
    df = df[df.timestamp >= t0].drop_duplicates("timestamp", keep="last")
    return validate(df)


def load_coinbase_recent(minutes=300, accept_terms=False, session=None) -> pd.DataFrame:
    """Most recent completed 1-minute candles from Coinbase's public REST API (read-only)."""
    if not accept_terms:
        raise DataError("coinbase_public is disabled: review Coinbase's API terms, then pass accept_terms=True")
    import requests
    s = session or requests.Session()
    end = pd.Timestamp.now(tz="UTC").floor("min")
    rows = []
    while minutes > 0:
        n = min(300, minutes)
        start = end - pd.Timedelta(minutes=n)
        for attempt in range(4):
            try:
                r = s.get("https://api.exchange.coinbase.com/products/BTC-USD/candles",
                          params={"granularity": 60, "start": start.isoformat(), "end": end.isoformat()}, timeout=15)
                r.raise_for_status()
                rows += r.json()
                break
            except Exception as e:  # noqa: BLE001 - network errors are retried, then raised
                if attempt == 3:
                    raise DataError(f"coinbase request failed: {e}") from e
                time.sleep(1.5 * 2 ** attempt)
        end, minutes = start, minutes - n
    df = pd.DataFrame(rows, columns=["timestamp", "low", "high", "open", "close", "volume"])
    out = validate(df)
    return out[out.index < pd.Timestamp.now(tz="UTC").floor("min")]   # completed bars only


def synthetic(n_minutes=60 * 24 * 60, seed=0, regime_switch=True) -> pd.DataFrame:
    """Synthetic random-walk bars FOR TESTS ONLY (never used for reported results)."""
    rng = np.random.default_rng(seed)
    vol = np.full(n_minutes, 0.0008)
    if regime_switch:
        vol[n_minutes // 2:] = 0.002
    r = rng.normal(0, vol)
    close = 30000 * np.exp(np.cumsum(r))
    open_ = np.concatenate([[close[0]], close[:-1]])
    hi = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.0002, n_minutes)))
    lo = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.0002, n_minutes)))
    idx = pd.date_range("2024-01-01", periods=n_minutes, freq="1min", tz="UTC")
    df = pd.DataFrame(dict(open=open_, high=hi, low=lo, close=close, volume=rng.gamma(2, 1, n_minutes)), index=idx)
    return validate(df)
