"""Continuous PAPER testing. No orders are ever sent: the only side effect is
appending rows to CSV ledgers.

Each completed minute:
  1. update the candle buffer (live REST source, or replay of a CSV);
  2. at decision minutes k in `ks`, build the causal feature row for the open
     window, predict P(YES), read Kalshi's public quote (or a proxy quote in
     replay), and record a hypothetical 1-contract taker trade if expected
     value after the Kalshi fee exceeds `min_edge`;
  3. settle closed windows from Kalshi's published result (live) or the
     settlement proxy (replay);
  4. optionally log order-book / derivatives snapshots for future features;
  5. weekly: champion/challenger retrain and kill-switch check.
"""
from __future__ import annotations

import csv
import datetime as dt
import pathlib
import time

import numpy as np
import pandas as pd

from . import backtest, data, features, retrain
from .settlement import bar_average, settle, taker_fee

BUFFER_MINUTES = features.WARMUP + 120


class ReplaySource:
    """Serves historical bars as if live: at clock time `now`, only bars whose
    minute has fully completed (open time <= now - 1 min) are visible."""
    name = "replay"

    def __init__(self, minutes: pd.DataFrame):
        self.m = minutes

    def upto(self, now):
        return self.m[self.m.index < pd.Timestamp(now).floor("min")].tail(BUFFER_MINUTES)


class Ledger:
    def __init__(self, folder):
        self.dir = pathlib.Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)

    def append(self, name, row: dict):
        f = self.dir / f"{name}.csv"
        new = not f.exists()
        with f.open("a", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(row))
            if new:
                w.writeheader()
            w.writerow(row)

    def read(self, name):
        f = self.dir / f"{name}.csv"
        return pd.read_csv(f) if f.exists() else pd.DataFrame()


class PaperTrader:
    def __init__(self, artifact, source, ledger_dir, kalshi=None, micro=None, min_edge=0.02,
                 proxy_half_spread=0.005, fee_round_up=True, exit_rule=None):
        self.art, self.src, self.kalshi, self.micro = artifact, source, kalshi, micro
        self.ks = tuple(artifact["ks"])
        self.min_edge, self.hs, self.fee_round_up = min_edge, proxy_half_spread, fee_round_up
        self.ledger = Ledger(ledger_dir)
        self.pending = {}  # window -> list of predictions (and the paper entry, if any)
        self.positions = {}  # window -> open paper position
        self.exit_rule = dict(exit_rule or {})  # e.g. {"tp": 0.8}, {"sl": 0.3}, {"model": True}; {} = hold
        self.buffer = None
        self.trading_enabled = True

    # ---------------------------------------------------------------- core
    def _buffer(self, now):
        if isinstance(self.src, ReplaySource):
            return self.src.upto(now)
        fresh = self.src.recent(minutes=30 if self.buffer is not None else BUFFER_MINUTES)
        b = fresh if self.buffer is None else pd.concat([self.buffer, fresh])
        b = b[~b.index.duplicated(keep="last")].sort_index().tail(BUFFER_MINUTES)
        self.buffer = data.normalize(b.reset_index(names="timestamp").drop(columns="stale"))
        return self.buffer

    def decision_row(self, m: pd.DataFrame, now, strike=None, any_k=False):
        now = pd.Timestamp(now).floor("min")
        T = now.floor("15min")
        k = int((now - T) / pd.Timedelta(minutes=1))
        if (k not in self.ks and not any_k) or k > 13 or len(m) < features.WARMUP + 80 or m.index[-1] != now - pd.Timedelta(minutes=1):
            return None, k
        mf = features.minute_features(m)
        so = pd.Series([strike], index=[T]) if strike else None
        rows = features.build_rows(m, mf, ks=(k,), strike_override=so, require_label=False)
        rows = rows[rows["window"] == T].reset_index(drop=True)
        return (rows if len(rows) else None), k

    def step(self, now):
        now = pd.Timestamp(now).floor("min")
        m = self._buffer(now)
        self._settle(now, m)
        mkt = None
        T = now.floor("15min")
        k = int((now - T) / pd.Timedelta(minutes=1))
        if k in self.ks and self.kalshi is not None:
            try:
                mkt = self.kalshi.current_market(now)
            except Exception as e:
                self.ledger.append("errors", dict(time=str(now), where="kalshi", error=repr(e)))
        if T in self.positions and 1 <= k <= 13:
            self._check_exit(m, now, T, k, mkt)  # take-profit / stop-loss every minute
        row, k = self.decision_row(m, now, strike=(mkt or {}).get("strike"))
        if self.micro is not None:
            snap = self.micro.snapshot()
            self.ledger.append("microstructure", {k_: (str(v) if k_ == "ts" else v) for k_, v in snap.items()})
        if row is None:
            return None
        p = float(self.art["model"].predict(row)[0])
        p_mkt_proxy = float(self.art["baseline"].predict(row)[0])
        if mkt and mkt.get("yes_ask") and mkt.get("no_ask"):
            ya, na, src = mkt["yes_ask"], mkt["no_ask"], "kalshi"
        else:
            ya, na = (float(x[0]) for x in backtest.quote([p_mkt_proxy], self.hs))
            src = "proxy"
        fy, fn = taker_fee(ya, round_up_cent=self.fee_round_up), taker_fee(na, round_up_cent=self.fee_round_up)
        ev_y, ev_n = p - ya - fy, (1 - p) - na - fn
        side = "YES" if (ev_y > self.min_edge and ev_y >= ev_n) else ("NO" if ev_n > self.min_edge else "")
        already = any(x.get("side") for x in self.pending.get(T, []))
        if not self.trading_enabled or already or k == 0:  # no fair price at the open (empty book)
            side = ""
        rec = dict(time=str(now), window=str(T), k=k, ticker=(mkt or {}).get("ticker", ""), quote_source=src,
                   strike=float(row["strike"].iloc[0]), p_model=round(p, 5), p_baseline=round(p_mkt_proxy, 5),
                   yes_ask=ya, no_ask=na, ev_yes=round(ev_y, 5), ev_no=round(ev_n, 5), side=side,
                   price=(ya if side == "YES" else na if side == "NO" else ""),
                   fee=(fy if side == "YES" else fn if side == "NO" else ""),
                   model=self.art["name"], trading_enabled=self.trading_enabled)
        self.ledger.append("predictions", rec)
        self.pending.setdefault(T, []).append(rec)
        if side:
            plan = self._plan_text()
            rec["signal"] = f"ENTER {'UP' if side == 'YES' else 'DOWN'} @ {rec['price']:.2f} (model {p if side == 'YES' else 1 - p:.2f}); exit plan: {plan}"
            self.positions[T] = dict(side=side, price=float(rec["price"]), fee=float(rec["fee"]), k=k, ticker=rec["ticker"],
                                     strike=rec["strike"], exit_price=None, exit_fee=0.0, exit_k=None, exit_how="")
            self.ledger.append("signals", dict(time=str(now), window=str(T), signal=rec["signal"], quote_source=src))
        elif T in self.positions and k in self.ks:
            # model exit only at minutes with a FRESH model prediction (as in the exit study)
            self._check_exit(m, now, T, k, mkt, fresh_p=p)
        return rec

    def _plan_text(self):
        r = self.exit_rule
        parts = []
        if r.get("tp") is not None:
            parts.append(f"sell when bid >= {r['tp']:.2f}")
        if r.get("sl") is not None:
            parts.append(f"stop when bid <= {r['sl']:.2f}")
        if r.get("model"):
            parts.append("sell if bid beats model value")
        return ", ".join(parts + ["else hold to settlement"])

    def _check_exit(self, m, now, T, k, mkt, fresh_p=None):
        pos = self.positions[T]
        if pos["exit_price"] is not None:
            return
        side_yes = pos["side"] == "YES"
        if mkt and mkt.get("yes_bid") is not None and mkt.get("no_bid") is not None:
            bid, src = (mkt["yes_bid"] if side_yes else mkt["no_bid"]), "kalshi"
        else:
            row, _ = self.decision_row(m, now, strike=pos["strike"], any_k=True)
            if row is None:
                return
            mid = float(self.art["baseline"].predict(row)[0])
            smid = mid if side_yes else 1 - mid
            bid, src = float(np.clip(np.floor((smid - self.hs) / 0.01 + 1e-9) * 0.01, 0.01, 0.99)), "proxy"
        fee = taker_fee(bid, round_up_cent=self.fee_round_up)
        r, how = self.exit_rule, ""
        if r.get("tp") is not None and bid >= r["tp"]:
            how = "take_profit"
        elif r.get("sl") is not None and bid <= r["sl"]:
            how = "stop_loss"
        elif r.get("model") and fresh_p is not None:
            pm = fresh_p if side_yes else 1 - fresh_p
            if bid - fee > pm:
                how = "model_exit"
        if how:
            pos.update(exit_price=bid, exit_fee=fee, exit_k=k, exit_how=how)
            msg = f"SELL {'UP' if side_yes else 'DOWN'} @ {bid:.2f} ({how}, bought @ {pos['price']:.2f})"
            self.ledger.append("signals", dict(time=str(now), window=str(T), signal=msg, quote_source=src))
            print(f"{now} {msg}", flush=True)

    def _settle(self, now, m):
        for T in [t for t in self.pending if t + pd.Timedelta(minutes=17) <= now]:
            recs = self.pending.pop(T)
            outcome, how = None, "proxy"
            tick = next((r["ticker"] for r in recs if r["ticker"]), "")
            if self.kalshi is not None and tick:
                try:
                    res = self.kalshi.market(tick).get("result")
                    if res in ("yes", "no"):
                        outcome, how = int(res == "yes"), "kalshi"
                except Exception as e:
                    self.ledger.append("errors", dict(time=str(now), where="settle", error=repr(e)))
            if outcome is None:
                kb, fb = T - pd.Timedelta(minutes=1), T + pd.Timedelta(minutes=14)
                if kb in m.index and fb in m.index:
                    K = recs[0]["strike"]
                    F = bar_average(*(m.loc[fb, c] for c in ("open", "high", "low", "close")))
                    outcome = int(settle(np.array([F]), np.array([K]))[0])
            pos = self.positions.pop(T, None)
            for r in recs:
                pnl, exit_how = "", ""
                if r["side"] and outcome is not None:
                    win = (r["side"] == "YES") == (outcome == 1)
                    if pos is not None and pos["exit_price"] is not None:
                        pnl = round(pos["exit_price"] - pos["exit_fee"] - float(r["price"]) - float(r["fee"]), 4)
                        exit_how = pos["exit_how"]
                    else:
                        pnl = round(float(win) - float(r["price"]) - float(r["fee"]), 4)
                        exit_how = "settle"
                self.ledger.append("settlements", dict(window=r["window"], k=r["k"], side=r["side"], p_model=r["p_model"],
                                                       p_baseline=r["p_baseline"], outcome=outcome, settled_by=how,
                                                       exit=exit_how, pnl=pnl))

    # ---------------------------------------------------------------- loops
    def run_live(self, retrain_fn=None, retrain_every=pd.Timedelta(days=7)):
        last_retrain = pd.Timestamp.now(tz="UTC")
        while True:
            now = pd.Timestamp.now(tz="UTC")
            nxt = now.floor("min") + pd.Timedelta(minutes=1, seconds=4)  # let exchanges publish the bar
            time.sleep(max(0.0, (nxt - now).total_seconds()))
            try:
                rec = self.step(pd.Timestamp.now(tz="UTC"))
                if rec:
                    print(f"{rec['time']} k={rec['k']} p={rec['p_model']:.3f} ask Y/N={rec['yes_ask']}/{rec['no_ask']} {rec['side'] or '-'}", flush=True)
            except Exception as e:
                self.ledger.append("errors", dict(time=str(pd.Timestamp.now(tz="UTC")), where="step", error=repr(e)))
            if retrain_fn and pd.Timestamp.now(tz="UTC") - last_retrain >= retrain_every:
                try:
                    retrain_fn(self)
                finally:
                    last_retrain = pd.Timestamp.now(tz="UTC")

    def run_replay(self, start, end):
        for now in pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="min"):
            self.step(now)


def summarize(ledger_dir) -> dict:
    s = Ledger(ledger_dir).read("settlements")
    if s.empty:
        return dict(settled=0)
    s = s[s.outcome.notna()]
    y = s.outcome.to_numpy(float)
    from .validation import metrics
    out = dict(settled_predictions=int(len(s)), model=metrics(y, s.p_model.to_numpy(float)),
               baseline=metrics(y, s.p_baseline.to_numpy(float)))
    t = s[s.side.fillna("").astype(str).isin(["YES", "NO"])]
    out.update(paper_trades=int(len(t)), paper_pnl=float(pd.to_numeric(t.pnl).sum()) if len(t) else 0.0,
               paper_pnl_per_trade=float(pd.to_numeric(t.pnl).mean()) if len(t) else float("nan"))
    return out
