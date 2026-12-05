"""Score the model against REAL Kalshi prices and official results.

For every settled KXBTC15M window since the last run:
  * rebuild the model's inputs from Bitstamp one-minute candles, using only bars
    completed by each decision minute (k = 0, 5, 10) and Kalshi's official target price;
  * read Kalshi's actual best bid/ask at those minutes (public 1-minute candlesticks);
  * record the model's probability, the market's mid, the paper decision
    (buy UP/DOWN if the model beats the real ask by more than the fee + edge),
    model-exit at later minutes on the real bid, and P&L on the official result.
Only models whose training ended at least a day before a window are used for it
(out-of-sample by construction).

Writes monitor/ledger.csv (append-only) and docs/live.json (site feed), and logs news mood
(CryptoCompare -> GDELT -> Google News RSS; Fear & Greed) to monitor/news_log.csv.
Read-only: no orders, no credentials. Candles: Bitstamp REST, then Coinbase, then the GitHub mirror.

  python scripts/monitor.py                                   # incremental (cron)
  python scripts/monitor.py --backfill-start 2026-11-02 --mirror data/mirror
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time
import traceback

import numpy as np
import pandas as pd

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m import scalp, scalplab, data, features, live, livecal, retrain, validation as V  # noqa: E402
from btc15m.settlement import taker_fee  # noqa: E402

KS = (0, 5, 8, 10)
ENTRY_KS = (5, 8, 10)  # Kalshi's book is empty at the open: no fair price to enter at minute 0
LEDGER = ROOT / "monitor" / "ledger.csv"
CANDLES = ROOT / "monitor" / "kalshi_candles.csv"   # Kalshi 1-min bid/ask per window, for the scalp lab
BTC1M = ROOT / "monitor" / "btc_1m.csv"             # BTC index minutes (Bitstamp+Coinbase), for the scalp lab
CANDLE_ROWS = []
CALLS = ROOT / "monitor" / "scalp_calls.csv"       # every call the site's scalp rules made, scored on Kalshi prices
CALL_ROWS = []
SECONDS_DIR = ROOT / "monitor" / "seconds"         # 1-second Kalshi + BTC per window, for every-second scalp rules
_BTC_TRADES = {}
EMBARGO = pd.Timedelta("1D")


def load_models(paths):
    arts = []
    for p in paths:
        p = ROOT / p
        if p.exists():
            a = retrain.load(p)
            a["_path"] = str(p.relative_to(ROOT))
            arts.append(a)
    arts.sort(key=lambda a: pd.Timestamp(a["train_end"]), reverse=True)
    return arts


def pick_model(arts, T):
    for a in arts:  # newest first; only out-of-sample for this window
        if T >= pd.Timestamp(a["train_end"]) + EMBARGO:
            return a
    return None


SOURCE_LOG = []


def get_minutes(start, end, mirror):
    """Bitstamp + Coinbase REST averaged minute by minute (closer to Kalshi's multi-exchange index,
    see scripts/composite_study.py); either one alone if the other fails; the Bitstamp GitHub mirror
    (daily) for backfills or when both REST sources fail."""
    need = int((end - start) / pd.Timedelta(minutes=1)) + features.WARMUP + 200
    frames, rest = [], []
    if mirror:
        frames.append(data.fetch_github_mirror(mirror, since=str((start - pd.Timedelta(days=3)).date())))
    for name in ("bitstamp", "coinbase"):
        try:
            rest.append(data.SOURCES[name]().recent(minutes=1600 if mirror else min(need, 12000)))
            SOURCE_LOG.append(name)
        except Exception as e:
            SOURCE_LOG.append(f"{name} failed: {e!r}"[:200])
            print(SOURCE_LOG[-1], flush=True)
    if rest:
        frames.append(data.composite(rest))
        if len(rest) > 1:
            SOURCE_LOG.append("composite")
    if not mirror and not rest:
        frames.append(data.fetch_github_mirror(str(ROOT / "data" / "mirror"), since=str((start - pd.Timedelta(days=3)).date())))
        SOURCE_LOG.append("github mirror (updates daily)")
    if not frames:
        raise RuntimeError("no candle source available: " + "; ".join(SOURCE_LOG))
    m = pd.concat(frames)
    m = m[~m.index.duplicated(keep="last")].sort_index()
    return data.normalize(m.drop(columns="stale").reset_index(names="timestamp"))


def decide(p, q, min_edge):
    if not q:
        return "", None, None
    ya, na = q["yes_ask"], q["no_ask"]
    fy, fn = taker_fee(ya), taker_fee(na)
    ev_y, ev_n = p - ya - fy, (1 - p) - na - fn
    if ev_y > min_edge and ev_y >= ev_n:
        return "UP", ya, fy
    if ev_n > min_edge:
        return "DOWN", na, fn
    return "", None, None


def process(markets, m, arts, kalshi, cal=None):
    recs = []
    by_T = {}
    for mk in markets:
        pm = live.parse_market(mk)
        if pm["result"] not in ("yes", "no") or pm["close_time"] is None:
            continue
        T = pm["close_time"] - pd.Timedelta(minutes=15)
        by_T[T] = (mk, pm)
    if not by_T:
        return recs
    strikes = pd.Series({T: pm["strike"] for T, (_, pm) in by_T.items() if pm["strike"]}, dtype=float)
    rows = features.build_rows(m, features.minute_features(m), ks=KS, strike_override=strikes)
    rows = rows[rows["window"].isin(list(by_T))].reset_index(drop=True)
    try:
        mf_all = features.minute_features(m)
        lab_rules = _lab_rules()
    except Exception as e:
        print("scalp calls setup failed", repr(e)[:120], flush=True)
        mf_all, lab_rules = None, []
    for T, g in rows.groupby("window"):
        mk, pm = by_T[T]
        art = pick_model(arts, T)
        if art is None:
            continue
        g = g.sort_values("k_int").reset_index(drop=True)
        p_raw = art["model"].predict(g)
        p = livecal.apply(cal, p_raw)  # learned correction, only if it was adopted
        pb = art["baseline"].predict(g)
        try:
            cs = kalshi.candles(pm["ticker"], T - pd.Timedelta(minutes=1), T + pd.Timedelta(minutes=15), historical=mk.get("_historical", False))
        except Exception as e:
            print("candles failed", pm["ticker"], e, flush=True)
            cs = []
        time.sleep(0.06)
        try:  # order flow (public trades) up to minute 10, logged for the flow study (scripts/flow_study.py)
            trades = kalshi.trades(pm["ticker"], min_ts=T.timestamp() - 60, max_ts=T.timestamp() + 601)
        except Exception as e:
            print("trades failed", pm["ticker"], repr(e)[:120], flush=True)
            trades = None
        outcome = 1 if pm["result"] == "yes" else 0
        if cs:
            CANDLE_ROWS.extend(scalplab.candle_rows(cs, T, pm["ticker"]))
        save_seconds(kalshi, pm["ticker"], T)
        if cs and mf_all is not None:
            _scalp_calls(cs, T, pm["ticker"], 1 if pm["result"] == "yes" else 0, mf_all, lab_rules)
        try:  # live paper test of the momentum scalp (btc15m/scalp.py), on Kalshi's real 1-minute bid/ask
            sc = scalp.paper_trade(scalp.candle_grid(cs, T), scalp.momentum3(m.loc[T - pd.Timedelta(hours=6): T + pd.Timedelta(minutes=16)], T), outcome) if cs else {}
        except Exception as e:
            print("scalp failed", pm["ticker"], repr(e)[:120], flush=True)
            sc = {}
        # Kalshi's book is empty at the very open, so for k=0 use the quote at the end of the
        # first minute. That quote has 1 more minute of information than the model: it favours Kalshi.
        quotes = {int(k): live.quote_at(cs, T + pd.Timedelta(minutes=max(int(k), 1))) for k in g["k_int"]}
        for policy, edge in (("edge2", 0.02), ("edge0", 0.0)):
            pos = None
            for i, r in g.iterrows():
                k, q = int(r["k_int"]), quotes[int(r["k_int"])]
                pi = float(p[i])
                if pos is None and k in ENTRY_KS:
                    side, price, fee = decide(pi, q, edge)
                    if side:
                        pos = dict(side=side, price=price, fee=fee, k=k, exit_px=None, exit_fee=0.0, exit_k=None)
                elif pos is not None and pos["exit_px"] is None and q:
                    bid = q["yes_bid"] if pos["side"] == "UP" else q["no_bid"]
                    sf = taker_fee(bid) if bid else 0.0
                    mine = pi if pos["side"] == "UP" else 1 - pi
                    if bid and bid - sf > mine:
                        pos.update(exit_px=bid, exit_fee=sf, exit_k=k)
            if pos:
                win = (pos["side"] == "UP") == (outcome == 1)
                pay = pos["exit_px"] if pos["exit_px"] is not None else float(win)
                pos["pnl"] = round(pay - pos["exit_fee"] - pos["price"] - pos["fee"], 4)
            for i, r in g.iterrows():
                k = int(r["k_int"])
                q = quotes[k]
                if policy == "edge2":
                    recs.append(dict(
                        window=str(T), k=k, ticker=pm["ticker"], model=art["name"], model_file=art["_path"],
                        strike_kalshi=pm["strike"], final_kalshi=pm["expiration_value"], result=outcome,
                        proxy_label=int(r["y"]) if pd.notna(r["y"]) else "", p_model=round(float(p_raw[i]), 6),
                        p_live=round(float(p[i]), 6),
                        p_baseline=round(float(pb[i]), 6), yes_bid=q.get("yes_bid"), yes_ask=q.get("yes_ask"),
                        kalshi_mid=round((q["yes_bid"] + q["yes_ask"]) / 2, 4) if q else None,
                        **_flow_cols(trades, T, k), **(sc if k == min(KS) else {})))
            if pos:
                tag = "" if policy == "edge2" else "0"
                for rec in recs[-len(g):]:
                    if rec["k"] == pos["k"]:
                        rec.update({f"side{tag}": pos["side"], f"price{tag}": pos["price"], f"fee{tag}": pos["fee"],
                                    f"exit_k{tag}": pos["exit_k"], f"exit_px{tag}": pos["exit_px"], f"pnl{tag}": pos["pnl"]})
    return recs


def _flow_cols(trades, T, k):
    if trades is None:
        return {}
    f = live.flow_features(trades, T + pd.Timedelta(minutes=k))
    return {c: (round(f[c], 4) if isinstance(f[c], float) else f[c]) for c in ("imb_60s", "imb_180s", "imb_all", "vol_60s", "vol_all", "last_trade")}


def summarize(led: pd.DataFrame) -> dict:
    if led.empty:
        return dict(windows=0)
    led = led.copy()
    led["window"] = pd.to_datetime(led["window"], utc=True)
    y = led["result"].to_numpy(float)
    q = led[led["kalshi_mid"].notna()]
    sc = {}
    if len(q):
        yq = q["result"].to_numpy(float)
        for name, col in (("model", "p_model"), ("kalshi", "kalshi_mid"), ("baseline", "p_baseline")):
            sc[name] = V.metrics(yq, q[col].to_numpy(float).clip(0.005, 0.995))
        for k in KS:
            s = q[q.k == k]
            if len(s):
                ys = s["result"].to_numpy(float)
                sc[f"k{k}"] = {n: V.metrics(ys, s[c].to_numpy(float).clip(0.005, 0.995))["log_loss"]
                               for n, c in (("model", "p_model"), ("kalshi", "kalshi_mid"), ("baseline", "p_baseline"))}
        d = V.block_bootstrap_diff(V.log_loss_vec(yq, q.p_model.to_numpy(float).clip(.005, .995)),
                                   V.log_loss_vec(yq, q.kalshi_mid.to_numpy(float).clip(.005, .995)),
                                   q["window"].dt.floor("D").to_numpy(), reps=1000)
        sc["model_minus_kalshi_logloss"] = d
    trades = {}
    for tag, nm in (("", "edge2"), ("0", "edge0")):
        col = f"pnl{tag}"
        if col in led:
            t = led[led[col].notna()]
            trades[nm] = dict(n=int(len(t)), pnl=float(t[col].sum()), per_trade=float(t[col].mean()) if len(t) else None,
                              win_rate=float((t[col] > 0).mean()) if len(t) else None,
                              early_exits=int(t[f"exit_k{tag}"].notna().sum()) if f"exit_k{tag}" in t else 0)
    if "scalp_pnl" in led:  # live paper test of the momentum scalp (starts 2026-12-05)
        t = led[led["scalp_pnl"].notna()]
        if len(t):
            trades["scalp"] = dict(n=int(len(t)), pnl=float(t.scalp_pnl.sum()), per_trade=float(t.scalp_pnl.mean()),
                                   win_rate=float((t.scalp_pnl > 0).mean()), tp_rate=float((t.scalp_exit == "tp").mean()),
                                   since=str(t.window.min()), recent=t.sort_values("window").tail(12)[["window", "scalp_side", "scalp_k", "scalp_entry", "scalp_exit", "scalp_exit_k", "scalp_pnl"]]
                                   .assign(window=lambda x: x.window.astype(str)).to_dict("records"))
    calls = None
    if CALLS.exists():
        c = pd.read_csv(CALLS)
        if len(c):
            c["window"] = pd.to_datetime(c.window, utc=True)
            today = c[c.window >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=24)]
            def st(x):
                return dict(n=int(len(x)), win=float((x.pnl > 0).mean()) if len(x) else None, pnl=float(x.pnl.sum()), tp=int((x.exit == "tp").sum()))
            calls = dict(last24={r: st(today[today.rule == r]) for r in sorted(c.rule.unique())},
                         all={r: st(c[c.rule == r]) for r in sorted(c.rule.unique())},
                         recent=c.sort_values("window").tail(30).assign(window=lambda x: x.window.astype(str)).to_dict("records"))
    day = led.assign(d=led["window"].dt.strftime("%Y-%m-%d")).groupby("d")
    daily = []
    for d_, g in day:
        row = dict(date=d_, windows=int(g.window.nunique()))
        for tag, nm in (("", "edge2"), ("0", "edge0")):
            if f"pnl{tag}" in g:
                row[nm] = float(g[f"pnl{tag}"].sum())
        daily.append(row)
    lab = led[led.proxy_label != ""] if led.proxy_label.dtype == object else led[led.proxy_label.notna()]
    agree = float((lab.proxy_label.astype(float) == lab.result.astype(float)).mean()) if len(lab) else None
    last = led.sort_values(["window", "k"], ascending=[False, True]).head(60)
    last = last.assign(window=last.window.astype(str)).replace({np.nan: None}).to_dict("records")
    return dict(updated=str(pd.Timestamp.now(tz="UTC").floor("s")), windows=int(led.window.nunique()), rows=int(len(led)),
                first=str(led.window.min()), last=str(led.window.max()), scores=sc, trades=trades, daily=daily,
                proxy_label_agreement=agree, models=sorted(led.model_file.dropna().unique().tolist()), recent=last, scalp_calls=calls)


def _lab_rules():
    """The rules the website runs: the lab's champion (or the baseline) and the 80%+ wins rule."""
    lab = json.loads((ROOT / "docs" / "scalp_lab.json").read_text()) if (ROOT / "docs" / "scalp_lab.json").exists() else {}
    out = [("best", (lab.get("champion") or {}).get("spec") or (lab.get("base") or {}).get("spec") or dict(scalplab.BASE))]
    if (lab.get("hit_mode") or {}).get("spec"):
        out.append(("hit80", lab["hit_mode"]["spec"]))
    out.append(("active", (lab.get("active_mode") or {}).get("spec") or dict(scalplab.ACTIVE)))
    return out


def _scalp_calls(cs, T, ticker, outcome, mf_all, rules):
    try:
        K = pd.DataFrame(scalplab.candle_rows(cs, T, ticker))
        K["window"] = pd.to_datetime(K.window, utc=True); K["end"] = pd.to_datetime(K.end, utc=True)
        arr = scalplab.grid(K, [T]); F = scalplab.window_features(mf_all, [T]); res = np.array([outcome])
        for name, spec in rules:
            for (_, pnl, side, j, kind) in scalplab.simulate_multi(spec, arr, F, res, max_trades=scalplab.ACTIVE_MAX if name == "active" else 1):
                up = side == 1
                entry = arr["ac"][0, j] if up else 1 - arr["bc"][0, j]
                CALL_ROWS.append(dict(window=str(T), rule=name, spec_id=scalplab.spec_id(spec), side="UP" if up else "DOWN", minute=int(j),
                                      entry=round(float(entry), 4), exit=kind, pnl=round(float(pnl), 4), result=outcome))
    except Exception as e:
        print("scalp calls failed", ticker, repr(e)[:160], flush=True)


def _btc_trades_last_hour():
    """Bitstamp's public trades for the last hour (one request), cached per run."""
    if "t" not in _BTC_TRADES:
        try:
            import requests
            js = requests.get("https://www.bitstamp.net/api/v2/transactions/btcusd/", params={"time": "hour"}, timeout=15).json()
            _BTC_TRADES["t"] = pd.DataFrame({"ts": pd.to_datetime([int(x["date"]) for x in js], unit="s", utc=True),
                                             "p": [float(x["price"]) for x in js], "v": [float(x["amount"]) for x in js]}).sort_values("ts")
        except Exception as e:
            print("bitstamp trades failed", repr(e)[:120], flush=True)
            _BTC_TRADES["t"] = None
    return _BTC_TRADES["t"]


def save_seconds(kalshi, ticker, T):
    """1-second record of one window: Kalshi ask/bid (from who paid what), Kalshi taker volume by side, and the
    BTC last trade. Only for windows that closed within the last ~45 minutes (Bitstamp keeps one hour)."""
    if pd.Timestamp.now(tz="UTC") - (T + pd.Timedelta(minutes=15)) > pd.Timedelta(minutes=45):
        return
    out = SECONDS_DIR / T.strftime("%Y-%m-%d") / (T.strftime("%H%M") + ".csv.gz")
    if out.exists():
        return
    try:
        tr = kalshi.trades(ticker, min_ts=T.timestamp() - 60, max_ts=T.timestamp() + 900, max_pages=80)
    except Exception as e:
        print("seconds: kalshi trades failed", ticker, repr(e)[:120], flush=True)
        return
    sec = np.arange(-300, 900)
    df = pd.DataFrame(index=sec)
    if tr:
        k = pd.DataFrame(tr)
        k["s"] = ((k.ts - T).dt.total_seconds() // 1).astype(int)
        y, n = k[k.taker == "yes"], k[k.taker == "no"]
        df["k_ask"] = y.groupby("s").yes_price.last().reindex(sec)     # a YES taker paid the ask
        df["k_bid"] = n.groupby("s").yes_price.last().reindex(sec)     # a NO taker sold YES at the bid
        df["k_vy"] = y.groupby("s")["count"].sum().reindex(sec).fillna(0)
        df["k_vn"] = n.groupby("s")["count"].sum().reindex(sec).fillna(0)
    b = _btc_trades_last_hour()
    if b is not None and len(b):
        bb = b[(b.ts >= T - pd.Timedelta(seconds=300)) & (b.ts < T + pd.Timedelta(seconds=900))].copy()
        bb["s"] = ((bb.ts - T).dt.total_seconds() // 1).astype(int)
        df["btc"] = bb.groupby("s").p.last().reindex(sec)
        df["btc_v"] = bb.groupby("s").v.sum().reindex(sec).fillna(0)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.reset_index(names="sec").to_csv(out, index=False, float_format="%.6g")


def save_lab_data(m):
    """Append this run's Kalshi candles and completed BTC minutes for the scalp lab (scripts/scalp_search.py)."""
    try:
        if CANDLE_ROWS:
            new = pd.DataFrame(CANDLE_ROWS)
            if CANDLES.exists():
                seen = set(pd.read_csv(CANDLES, usecols=["window"]).window)
                new = new[~new.window.isin(seen)]
            if len(new):
                new.to_csv(CANDLES, mode="a", header=not CANDLES.exists(), index=False)
        if CALL_ROWS:
            new = pd.DataFrame(CALL_ROWS)
            if CALLS.exists():
                old_c = pd.read_csv(CALLS)
                new = new[~(new.window + new.rule + new.minute.astype(str)).isin(old_c.window + old_c.rule + old_c.minute.astype(str))]
            if len(new):
                new.to_csv(CALLS, mode="a", header=not CALLS.exists(), index=False)
        last = None
        if BTC1M.exists():
            tail = pd.read_csv(BTC1M, usecols=["timestamp"]).timestamp
            last = pd.Timestamp(tail.iloc[-1]) if len(tail) else None
        b = m[["open", "high", "low", "close", "volume"]]
        b = b[b.index <= pd.Timestamp.now(tz="UTC").floor("min") - pd.Timedelta(minutes=1)]
        if last is not None:
            b = b[b.index > last]
        if len(b):
            b.reset_index(names="timestamp").to_csv(BTC1M, mode="a", header=not BTC1M.exists(), index=False)
    except Exception as e:
        print("lab data save failed", repr(e)[:200], flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=["models/champion.joblib", "models/backfill_2026-11.joblib"])
    ap.add_argument("--backfill-start", help="score settled windows from this date (first run)")
    ap.add_argument("--mirror", help="clone/update the Bitstamp GitHub mirror here (needed for long backfills)")
    ap.add_argument("--max-hours", type=float, default=36.0, help="cap per incremental run")
    ap.add_argument("--rescore", action="store_true", help="discard the existing ledger and re-score from --backfill-start")
    a = ap.parse_args()
    LEDGER.parent.mkdir(exist_ok=True)
    old = pd.read_csv(LEDGER) if LEDGER.exists() and not a.rescore else pd.DataFrame()
    now = pd.Timestamp.now(tz="UTC")
    end = now - pd.Timedelta(minutes=2)
    if a.backfill_start:
        start = pd.Timestamp(a.backfill_start, tz="UTC")
    elif len(old):
        start = pd.to_datetime(old["window"], utc=True).max() + pd.Timedelta(minutes=15)
    else:
        start = now - pd.Timedelta(hours=6)
    start = max(start, end - pd.Timedelta(hours=a.max_hours)) if not a.backfill_start else start
    kalshi = live.KalshiPublic()
    arts = load_models(a.models)
    print(f"window closes {start} -> {end}; models: {[x['_path'] for x in arts]}", flush=True)

    cutoff = kalshi.cutoff()
    markets = []
    if cutoff is not None and start < cutoff:
        hist = kalshi.markets_closing(start, min(cutoff, end), historical=True)
        for mk in hist:
            mk["_historical"] = True
        markets += hist
    markets += kalshi.markets_closing(max(start, cutoff) if cutoff is not None and start < cutoff else start, end)
    seen = set(old["ticker"]) if len(old) else set()
    markets = [mk for mk in {mk["ticker"]: mk for mk in markets}.values() if mk["ticker"] not in seen]
    print(f"{len(markets)} new markets (cutoff {cutoff})", flush=True)
    if markets:
        first = min(pd.Timestamp(mk["close_time"]) for mk in markets) - pd.Timedelta(minutes=15)
        m = get_minutes(first, end, a.mirror)
        cal_path = ROOT / "models" / "live_calibration.json"
        cal = json.loads(cal_path.read_text()) if cal_path.exists() else None
        recs = process(markets, m, arts, kalshi, cal)
        if recs:
            new = pd.DataFrame(recs)
            led = pd.concat([old, new], ignore_index=True) if len(old) else new
            led = led.drop_duplicates(["window", "k"], keep="last").sort_values(["window", "k"])
            led.to_csv(LEDGER, index=False)
            old = led
            print(f"scored {new.window.nunique()} windows", flush=True)
        save_lab_data(m)
    snap = livecal.news_snapshot()
    nl = ROOT / "monitor" / "news_log.csv"
    cols = ["ts", "news_n", "news_mood", "news_source", "news_error", "fng", "fng_label"]
    pd.DataFrame([{c: snap.get(c) for c in cols}])[cols].to_csv(nl, mode="a", header=not nl.exists(), index=False)
    s = summarize(old)
    s["news"] = snap
    s["candle_sources"] = SOURCE_LOG
    (ROOT / "docs" / "live.json").write_text(json.dumps(s, indent=1, default=str))
    print(json.dumps({k: v for k, v in s.items() if k not in ("recent", "daily")}, indent=1, default=str))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        (ROOT / "monitor").mkdir(exist_ok=True)
        with open(ROOT / "monitor" / "errors.log", "a") as fh:
            fh.write(f"--- {pd.Timestamp.now(tz='UTC')}\n{traceback.format_exc()}\n")
        raise
