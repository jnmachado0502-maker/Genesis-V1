"""Read-only live market data: Kalshi public markets + optional microstructure.

There are deliberately NO authenticated endpoints, NO API keys and NO order
endpoints anywhere in this package. Everything here is an unauthenticated GET.

Untested against the live endpoints in the build environment (its network
blocked these hosts); parsing is covered by fixture tests. Field names follow
the Kalshi v2 public API as observed on 2026-12-02 (`*_dollars` price strings).
"""
from __future__ import annotations

import datetime as dt
import re
import time

import pandas as pd

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
SERIES = "KXBTC15M"


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def parse_market(m: dict) -> dict:
    """Normalize one Kalshi market object (prices in dollars, 0-1)."""
    def price(name):
        v = _f(m.get(f"{name}_dollars"))
        if v is None and m.get(name) is not None:  # older cent-denominated fields
            v = _f(m.get(name)) / 100.0
        return v

    strike = _f(m.get("floor_strike"))
    if strike is None:
        mt = re.search(r"\$([\d,]+(?:\.\d+)?)", str(m.get("yes_sub_title", "")))
        strike = float(mt.group(1).replace(",", "")) if mt else None
    return dict(
        ticker=m.get("ticker"), status=m.get("status"),
        open_time=pd.Timestamp(m["open_time"]) if m.get("open_time") else None,
        close_time=pd.Timestamp(m["close_time"]) if m.get("close_time") else None,
        yes_bid=price("yes_bid"), yes_ask=price("yes_ask"), no_bid=price("no_bid"), no_ask=price("no_ask"),
        last=price("last_price"), strike=strike, result=(m.get("result") or None),
        expiration_value=_f(m.get("expiration_value")),
    )


class KalshiPublic:
    def __init__(self, session=None, base=KALSHI):
        import requests
        self.s, self.base = session or requests.Session(), base

    def _get(self, path, params=None):
        for i in range(4):
            try:
                r = self.s.get(f"{self.base}{path}", params=params, timeout=10)
                r.raise_for_status()
                return r.json()
            except Exception:
                if i == 3:
                    raise
                time.sleep(1.5 * 2 ** i)

    def open_markets(self) -> list[dict]:
        js = self._get("/markets", {"series_ticker": SERIES, "status": "open", "limit": 50})
        return [parse_market(m) for m in js.get("markets", [])]

    def current_market(self, now=None):
        now = pd.Timestamp(now or dt.datetime.now(dt.timezone.utc))
        live = [m for m in self.open_markets() if m["open_time"] is not None and m["open_time"] <= now < m["close_time"]]
        return min(live, key=lambda m: m["close_time"]) if live else None

    def market(self, ticker) -> dict:
        return parse_market(self._get(f"/markets/{ticker}")["market"])

    # ---- history (read-only) ------------------------------------------------
    def cutoff(self):
        """Markets settled before this are only served by /historical endpoints."""
        try:
            js = self._get("/historical/cutoff")
            v = js.get("market_settled_ts")
            return pd.Timestamp(v) if isinstance(v, str) else pd.Timestamp(int(v), unit="s", tz="UTC")
        except Exception:
            return None

    def markets_closing(self, start, end, historical=False) -> list[dict]:
        """All KXBTC15M markets closing in [start, end) (raw objects, paginated)."""
        path = "/historical/markets" if historical else "/markets"
        params = {"series_ticker": SERIES, "min_close_ts": int(pd.Timestamp(start).timestamp()),
                  "max_close_ts": int(pd.Timestamp(end).timestamp()), "limit": 1000}
        out, cursor = [], None
        for _ in range(100):
            if cursor:
                params["cursor"] = cursor
            js = self._get(path, params)
            out += js.get("markets", [])
            cursor = js.get("cursor")
            if not cursor:
                break
            time.sleep(0.1)
        return out

    def trades(self, ticker, min_ts=None, max_ts=None, max_pages=60) -> list[dict]:
        """All public trades of one market (oldest first). Unauthenticated GET /markets/trades."""
        out, cursor = [], None
        for _ in range(max_pages):
            params = {"ticker": ticker, "limit": 1000}
            if min_ts is not None: params["min_ts"] = int(min_ts)
            if max_ts is not None: params["max_ts"] = int(max_ts)
            if cursor: params["cursor"] = cursor
            js = self._get("/markets/trades", params)
            out += [parse_trade(t) for t in js.get("trades", [])]
            cursor = js.get("cursor")
            if not cursor or not js.get("trades"):
                break
        return sorted(out, key=lambda x: x["ts"])

    def candles(self, ticker, start, end, historical=False) -> list[dict]:
        """1-minute yes bid/ask candlesticks for one market."""
        path = f"/historical/markets/{ticker}/candlesticks" if historical else f"/series/{SERIES}/markets/{ticker}/candlesticks"
        js = self._get(path, {"start_ts": int(pd.Timestamp(start).timestamp()), "end_ts": int(pd.Timestamp(end).timestamp()),
                              "period_interval": 1})
        return js.get("candlesticks", [])


def parse_trade(t: dict) -> dict:
    """One Kalshi trade -> {ts, yes_price (0-1), count, taker ('yes'/'no')}. Handles *_dollars/_fp and legacy cent fields."""
    px = _f(t.get("yes_price_dollars"))
    if px is None and t.get("yes_price") is not None:
        px = _f(t.get("yes_price")) / 100.0
    n = _f(t.get("count_fp"))
    if n is None:
        n = _f(t.get("count"))
    side = t.get("taker_outcome_side") or t.get("taker_side")
    return dict(ts=pd.Timestamp(t["created_time"]), yes_price=px, count=n or 0.0, taker=side)


def flow_features(trades: list[dict], t_cut, windows=(60, 180)) -> dict:
    """Order-flow summary of Kalshi trades strictly before t_cut (a decision time).
    imb = (taker-YES contracts - taker-NO contracts) / total; positive = buyers chasing UP."""
    out = {}
    tr = [x for x in trades if x["ts"] < t_cut and x["yes_price"] is not None]
    def summ(sub, tag):
        y = sum(x["count"] for x in sub if x["taker"] == "yes")
        n = sum(x["count"] for x in sub if x["taker"] == "no")
        tot = y + n
        out[f"vol_{tag}"] = tot
        out[f"imb_{tag}"] = (y - n) / tot if tot > 0 else 0.0
        out[f"ntr_{tag}"] = len(sub)
        out[f"vwap_{tag}"] = (sum(x["yes_price"] * x["count"] for x in sub) / sum(x["count"] for x in sub)) if sub and sum(x["count"] for x in sub) > 0 else None
    summ(tr, "all")
    for w in windows:
        summ([x for x in tr if x["ts"] >= t_cut - pd.Timedelta(seconds=w)], f"{w}s")
    out["last_trade"] = tr[-1]["yes_price"] if tr else None
    return out


def quote_at(candles: list[dict], ts, use_open=False) -> dict:
    """Best yes bid/ask as of time `ts` from 1-minute candlesticks: the close of the
    last candle ending at or before ts. With use_open (decision at the very open,
    no candle ended yet) the OPEN of the first candle is used, i.e. the first quote."""
    ts = int(pd.Timestamp(ts).timestamp())
    def px(c, side, which):
        v = (c.get(side) or {}).get(f"{which}_dollars")
        if v is None and (c.get(side) or {}).get(which) is not None:
            v = c[side][which] / 100.0
        return _f(v)
    cs = sorted(candles, key=lambda c: c["end_period_ts"])
    if use_open:
        c = next((c for c in cs if c["end_period_ts"] > ts), None)
        if c is None:
            return {}
        bid, ask = px(c, "yes_bid", "open"), px(c, "yes_ask", "open")
    else:
        prior = [c for c in cs if c["end_period_ts"] <= ts]
        if not prior:
            return {}
        c = prior[-1]
        bid, ask = px(c, "yes_bid", "close"), px(c, "yes_ask", "close")
    if bid is None or ask is None or not (0 < ask <= 1) or not (0 <= bid < 1) or ask - bid > 0.20:
        return {}  # empty or very wide book (e.g. the first seconds after open): no usable price
    return dict(yes_bid=bid, yes_ask=ask, no_bid=round(1 - ask, 4), no_ask=round(1 - bid, 4))


class Microstructure:
    """Optional order-book imbalance, funding, open interest and liquidations.
    Each probe fails soft (returns None) so the paper loop never stops on it.
    These are logged for FUTURE training; the shipped models do not use them,
    because no historical source for them was available."""

    def __init__(self, session=None):
        import requests
        self.s = session or requests.Session()

    def _get(self, url, params=None):
        try:
            r = self.s.get(url, params=params, timeout=8)
            r.raise_for_status()
            return r.json()
        except Exception:
            return None

    def coinbase_book_imbalance(self, depth_bps=10.0):
        js = self._get("https://api.exchange.coinbase.com/products/BTC-USD/book", {"level": 2})
        if not js or not js.get("bids") or not js.get("asks"):
            return None
        bids = [(float(p), float(q)) for p, q, *_ in js["bids"]]
        asks = [(float(p), float(q)) for p, q, *_ in js["asks"]]
        mid = (bids[0][0] + asks[0][0]) / 2
        lo, hi = mid * (1 - depth_bps / 1e4), mid * (1 + depth_bps / 1e4)
        b = sum(q for p, q in bids if p >= lo)
        a = sum(q for p, q in asks if p <= hi)
        return dict(cb_mid=mid, cb_spread_bps=(asks[0][0] - bids[0][0]) / mid * 1e4,
                    cb_imbalance=(b - a) / (b + a) if b + a > 0 else 0.0, cb_depth_btc=b + a)

    def okx_derivatives(self):
        out = {}
        fr = self._get("https://www.okx.com/api/v5/public/funding-rate", {"instId": "BTC-USDT-SWAP"})
        if fr and fr.get("data"):
            out["okx_funding"] = _f(fr["data"][0].get("fundingRate"))
        oi = self._get("https://www.okx.com/api/v5/public/open-interest", {"instType": "SWAP", "instId": "BTC-USDT-SWAP"})
        if oi and oi.get("data"):
            out["okx_oi_btc"] = _f(oi["data"][0].get("oiCcy"))
        liq = self._get("https://www.okx.com/api/v5/public/liquidation-orders",
                        {"instType": "SWAP", "uly": "BTC-USDT", "state": "filled", "limit": 100})
        if liq and liq.get("data"):
            cutoff = (time.time() - 300) * 1000
            longs = shorts = 0.0
            for blk in liq["data"]:
                for d in blk.get("details", []):
                    if _f(d.get("ts")) and float(d["ts"]) >= cutoff:
                        sz = _f(d.get("sz")) or 0.0
                        if d.get("posSide") == "long" or d.get("side") == "sell":
                            longs += sz
                        else:
                            shorts += sz
            out.update(okx_liq_long_5m=longs, okx_liq_short_5m=shorts)
        return out or None

    def snapshot(self) -> dict:
        snap = {"ts": pd.Timestamp.now(tz="UTC")}
        for part in (self.coinbase_book_imbalance(), self.okx_derivatives()):
            if part:
                snap.update(part)
        return snap
