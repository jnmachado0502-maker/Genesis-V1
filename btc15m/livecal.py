"""Learning from live mistakes, safely.

1. `fit_live_calibration`: a 2-parameter Platt correction of the model's live
   probabilities, fitted on OLDER monitored windows (real Kalshi outcomes) and
   adopted only if it lowers log loss on NEWER windows it never saw
   (day-block bootstrap, P(better) >= 0.8). Otherwise the raw model is kept.
2. `news_snapshot`: headline mood + Fear & Greed, logged by the monitor so news
   can be tested as a feature later. It does not affect signals.
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

from . import validation as V

EPS = 1e-6


def _logit(p):
    p = np.clip(np.asarray(p, float), EPS, 1 - EPS)
    return np.log(p / (1 - p))


def apply(cal: dict | None, p):
    if not cal or not cal.get("adopted"):
        return np.asarray(p, float)
    return 1 / (1 + np.exp(-(cal["a"] * _logit(p) + cal["b"])))


def fit_live_calibration(ledger: pd.DataFrame, now, eval_days=7, min_fit=300, min_eval=150) -> dict:
    d = ledger.dropna(subset=["p_model", "result"]).copy()
    d["window"] = pd.to_datetime(d["window"], utc=True)
    split = pd.Timestamp(now) - pd.Timedelta(days=eval_days)
    fit, ev = d[d.window < split], d[d.window >= split]
    out = dict(adopted=False, n_fit=int(len(fit)), n_eval=int(len(ev)), fit_through=str(split))
    if len(fit) < min_fit or len(ev) < min_eval:
        out["reason"] = "not enough live windows yet"
        return out
    lr = LogisticRegression(C=100.0).fit(_logit(fit.p_model).reshape(-1, 1), fit.result.astype(int))
    a, b = float(lr.coef_[0][0]), float(lr.intercept_[0])
    y = ev.result.to_numpy(float)
    raw = V.log_loss_vec(y, ev.p_model.to_numpy(float))
    cal = V.log_loss_vec(y, apply(dict(adopted=True, a=a, b=b), ev.p_model))
    bt = V.block_bootstrap_diff(cal, raw, ev.window.dt.floor("D").to_numpy(), reps=1000)
    out.update(a=a, b=b, gain=float(raw.mean() - cal.mean()), p_better=bt["p_better"],
               adopted=bool(raw.mean() > cal.mean() and bt["p_better"] >= 0.8))
    if not out["adopted"]:
        out["reason"] = "did not improve newer windows"
    return out


POS = re.compile(r"\b(surge|soar|rall(y|ies)|jumps?|gains?|bull|bullish|record high|all-time high|approv|inflows?|adopt|breakout|rebounds?|rises?|climbs?|upgrade|accumulat)", re.I)
NEG = re.compile(r"\b(slips?|slides?|dips?|retreats?|plunges?|crash(es)?|drops?|falls?|slump|bear|bearish|sell-?off|hack(ed)?|bans?|outflows?|liquidat|lawsuit|sues|fear|declines?|dumps?|tumbles?|sinks?|probe|fraud|exploit|downgrade|warning)", re.I)


def headline_score(t: str) -> int:
    p, n = bool(POS.search(t)), bool(NEG.search(t))
    return 1 if p and not n else -1 if n and not p else 0


def parse_rss(xml_text: str) -> list[dict]:
    """Google News RSS -> [{title, url, source, t (unix s)}], newest first."""
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    out = []
    for it in ET.fromstring(xml_text).iter("item"):
        title = (it.findtext("title") or "").strip()
        src = (it.findtext("source") or "").strip()
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            t = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
        except Exception:
            continue
        out.append(dict(title=title, url=it.findtext("link"), source=src, t=t, score=headline_score(title)))
    return sorted(out, key=lambda h: -h["t"])


def news_snapshot(session=None) -> dict:
    """Public CryptoCompare headlines + alternative.me Fear & Greed. Fails soft."""
    import time
    import requests
    s = session or requests.Session()
    snap = {"ts": str(pd.Timestamp.now(tz="UTC").floor("s"))}
    items, src, errs = [], None, []
    now = time.time()
    try:
        js = s.get("https://min-api.cryptocompare.com/data/v2/news/?lang=EN&categories=BTC", timeout=10).json()
        items = [(n["title"], n["published_on"]) for n in js.get("Data", []) or []]
        src = "cryptocompare" if items else None
        if not items:
            errs.append("cryptocompare: " + str(js.get("Message", "empty"))[:80])
    except Exception as e:
        errs.append("cryptocompare: " + repr(e)[:80])
    if not items:
        try:
            js = s.get("https://api.gdeltproject.org/api/v2/doc/doc", timeout=15, params=dict(
                query="(bitcoin OR btc) sourcelang:english", mode="ArtList", format="json", maxrecords=75, sort="DateDesc", timespan="6h")).json()
            items = [(a["title"], pd.Timestamp(a["seendate"]).timestamp()) for a in js.get("articles", [])]
            src = "gdelt" if items else None
        except Exception as e:
            errs.append("gdelt: " + repr(e)[:80])
    if not items:
        try:
            r = s.get("https://news.google.com/rss/search", timeout=15,
                      params={"q": "bitcoin OR btc when:1d", "hl": "en-US", "gl": "US", "ceid": "US:en"})
            heads = parse_rss(r.text)
            items = [(h["title"], h["t"]) for h in heads]
            snap["headlines"] = heads[:20]
            src = "google_news" if items else None
        except Exception as e:
            errs.append("google_news: " + repr(e)[:80])
    items = [(t, ts) for t, ts in items if now - ts < 6 * 3600]
    w = np.array([np.exp(-(now - ts) / 7200) for _, ts in items])
    sc = np.array([headline_score(t) for t, _ in items])
    snap.update(news_n=len(items), news_mood=float((w * sc).sum() / w.sum()) if len(items) else 0.0, news_source=src)
    if errs:
        snap["news_error"] = " | ".join(errs)[:200]
    try:
        f = s.get("https://api.alternative.me/fng/?limit=1", timeout=10).json()["data"][0]
        snap.update(fng=int(f["value"]), fng_label=f["value_classification"])
    except Exception as e:
        snap["fng_error"] = repr(e)[:120]
    return snap
