"""The scalp lab's daily learning run.

1. Load every window with Kalshi 1-minute bid/ask candles (seed + what the monitor saves every 15 minutes),
   BTC index minutes, and Kalshi's official results.
2. FORWARD-TEST every registered rule on the windows that came AFTER it was registered (data it was never
   chosen on). Promote a rule to champion only when, over >= MIN_FWD forward scalps, the lower confidence bound
   of its profit per scalp after fees is above zero, with the confidence level Bonferroni-corrected for every
   rule that has ever been forward-tested. Retire rules whose forward results are clearly negative.
3. SEARCH: random rules plus mutations of the best forward and historical rules. A new rule is registered only
   if it is profitable after fees on older history AND, separately, on the most recent VAL_DAYS days.
4. Write monitor/scalp_registry.json (the lab's memory) and docs/scalp_lab.json (what the website shows; the
   website runs the champion, or the baseline rule while there is none).

  python scripts/scalp_search.py [--n-random 400] [--fetch-missing]
"""
from __future__ import annotations

import argparse, json, sys, time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from btc15m import data, features, scalplab as L  # noqa: E402

REG = ROOT / "monitor" / "scalp_registry.json"
LAB = ROOT / "docs" / "scalp_lab.json"
SEED = ROOT / "research" / "scalp_seed"
MIN_FWD = 100           # forward scalps before a rule can be promoted
HIT = 0.80              # the "high win-rate" track: rules must also win >= 80% of scalps (the 80-85% goal)
VAL_DAYS = 7
MAX_ACTIVE = 30
NEW_PER_RUN = 5


def load(fetch_missing=False):
    K = pd.read_csv(SEED / "kalshi_candles.csv.gz")
    live_c = ROOT / "monitor" / "kalshi_candles.csv"
    if live_c.exists():
        K = pd.concat([K, pd.read_csv(live_c)], ignore_index=True)
    K["window"] = pd.to_datetime(K.window, utc=True); K["end"] = pd.to_datetime(K.end, utc=True)
    led = pd.read_csv(ROOT / "monitor" / "ledger.csv", parse_dates=["window"]).drop_duplicates("window").set_index("window")
    led = led[led.result.notna()]
    if fetch_missing:  # windows the monitor scored but whose candles weren't saved (e.g. before the lab existed)
        from btc15m.live import KalshiPublic
        have = set(K.window)
        miss = [(w, r.ticker) for w, r in led.iterrows() if w not in have and w >= K.window.min() and isinstance(r.ticker, str)]
        if miss:
            k, rows = KalshiPublic(), []
            for w, tic in miss[-2000:]:
                for hist in (False, True):
                    try:
                        cs = k.candles(tic, w - pd.Timedelta(minutes=1), w + pd.Timedelta(minutes=15), historical=hist)
                    except Exception:
                        cs = []
                    if cs:
                        rows += L.candle_rows(cs, w, tic); break
                time.sleep(0.05)
            if rows:
                add = pd.DataFrame(rows)
                add.to_csv(live_c, mode="a", header=not live_c.exists(), index=False)
                add["window"] = pd.to_datetime(add.window, utc=True); add["end"] = pd.to_datetime(add.end, utc=True)
                K = pd.concat([K, add], ignore_index=True)
            print(f"fetched candles for {len(miss)} missing windows", flush=True)
    K = K.drop_duplicates(["window", "end"], keep="last")
    B = pd.read_csv(SEED / "btc_1m.csv.gz")
    live_b = ROOT / "monitor" / "btc_1m.csv"
    if live_b.exists():
        B = pd.concat([B, pd.read_csv(live_b)], ignore_index=True)
    B["timestamp"] = pd.to_datetime(B.timestamp, utc=True)
    B = B.drop_duplicates("timestamp", keep="last").sort_values("timestamp")
    m = data.normalize(B)
    mf = features.minute_features(m)
    wins = sorted(w for w in set(K.window) & set(led.index) if m.index.min() + pd.Timedelta(hours=26) <= w <= m.index.max() - pd.Timedelta(minutes=15))
    arr = L.grid(K, wins)
    F = L.window_features(mf, wins)
    res = led.loc[wins, "result"].astype(int).to_numpy()
    days = pd.DatetimeIndex(wins).tz_convert("America/New_York").date
    return wins, arr, F, res, np.asarray(days)


def stats(pnl, days, mask, alpha=0.05):
    x = pnl[mask]; ok = np.isfinite(x)
    x, d = x[ok], days[mask][ok]
    n = int(len(x))
    if n == 0:
        return dict(n=0)
    return dict(n=n, per_c=round(float(x.mean() * 100), 3), total=round(float(x.sum()), 3), win=round(float((x > 0).mean()), 3),
                lower_c=round(L.day_boot_lower(d, x, alpha) * 100, 3) if n >= 10 else None,
                upper_c=round(L.day_boot_lower(d, x, 1 - alpha) * 100, 3) if n >= 10 else None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-random", type=int, default=400)
    ap.add_argument("--n-mutate", type=int, default=150)
    ap.add_argument("--n-hit", type=int, default=400, help="random rules biased to small targets (high hit rate)")
    ap.add_argument("--fetch-missing", action="store_true")
    ap.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    t0 = time.time()
    wins, arr, F, res, days = load(a.fetch_missing)
    W = pd.DatetimeIndex(wins)
    now_w = W.max()
    reg = json.loads(REG.read_text()) if REG.exists() else {"tried": 0, "ever_forward": 0, "rules": {}, "champion": None, "runs": []}
    print(f"windows {len(wins)} ({W.min()} .. {now_w}), registry: {len(reg['rules'])} rules, tried so far {reg['tried']}", flush=True)

    # ---- 1. forward test of registered rules
    n_ever = max(1, reg["ever_forward"])
    alpha = 0.05 / n_ever                                      # Bonferroni over every rule ever forward-tested
    for rid, r in reg["rules"].items():
        if r["status"] == "retired":
            continue
        pnl, *_ = L.simulate(r["spec"], arr, F, res)
        fm = W > pd.Timestamp(r["registered"])
        r["forward"] = stats(pnl, days, fm, alpha)
        r["forward_90"] = stats(pnl, days, fm, 0.05)
        f = r["forward"]
        if f.get("n", 0) >= 60 and f["upper_c"] is not None and r["forward_90"]["upper_c"] < 0:
            r["status"] = "retired"; r["retired"] = str(now_w); r["why"] = "forward results clearly negative"
        elif f.get("n", 0) >= MIN_FWD and f["lower_c"] is not None and f["lower_c"] > 0 and (r.get("track") != "hit" or f["win"] >= HIT):
            r["status"] = "proven"
        elif r["status"] == "proven":
            r["status"] = "forward"                            # lost its proof as data came in
    proven = [(rid, r) for rid, r in reg["rules"].items() if r["status"] == "proven"]
    reg["champion"] = max(proven, key=lambda x: x[1]["forward"]["lower_c"])[0] if proven else None
    ph = [(rid, r) for rid, r in proven if r.get("track") == "hit"]
    reg["champion_hit"] = max(ph, key=lambda x: x[1]["forward"]["lower_c"])[0] if ph else None

    # ---- 2. search: random + mutations of the best rules so far
    rng = np.random.default_rng(a.seed if a.seed is not None else int(now_w.timestamp()) % 2**31)
    cutoff = sorted(set(days))[-VAL_DAYS] if len(set(days)) > VAL_DAYS + 5 else None
    sel_m = days < cutoff if cutoff else np.ones(len(days), bool)
    val_m = ~sel_m
    parents = sorted([r for r in reg["rules"].values() if r["status"] != "retired"],
                     key=lambda r: -(r.get("forward", {}).get("per_c") or r["selection"]["per_c"]))[:15]
    specs = [L.random_spec(rng) for _ in range(a.n_random)]
    if parents:
        specs += [L.mutate(parents[int(rng.integers(len(parents)))]["spec"], rng) for _ in range(a.n_mutate)]
    specs.append(dict(L.BASE))
    hits = [L.random_hit_spec(rng) for _ in range(a.n_hit)]
    hp = [r for r in parents if r.get("track") == "hit"]
    if hp:
        hits += [L.mutate(hp[int(rng.integers(len(hp)))]["spec"], rng) for _ in range(a.n_mutate // 2)]
    seen = set(reg["rules"]); found = []; found_hit = []
    uniq = {L.spec_id(s): s for s in specs + hits if L.spec_id(s) not in seen}
    hit_ids = {L.spec_id(s) for s in hits}
    hit_tried = 0; hit_wins = 0; best_hit = None
    allm = np.ones(len(days), bool)
    for sid, s in uniq.items():
        pnl, *_ = L.simulate(s, arr, F, res)
        st_s = stats(pnl, days, sel_m, 0.10)
        if st_s.get("n", 0) < 80:
            continue
        if sid in hit_ids:
            hit_tried += 1; hit_wins += st_s["win"] >= HIT
            st_all = stats(pnl, days, allm, 0.05)
            if st_all["n"] >= 200 and st_all["win"] >= HIT and (best_hit is None or st_all["per_c"] > best_hit[2]["per_c"]):
                best_hit = (sid, s, st_all)
        st_v = stats(pnl, days, val_m, 0.10)
        if st_v.get("n", 0) < 15 or st_v["per_c"] <= 0 or st_s["per_c"] <= 0:
            continue
        if st_s["win"] >= HIT and st_v["win"] >= HIT:
            found_hit.append((sid, s, st_s, st_v))
        elif st_s["per_c"] > 0.5:
            found.append((sid, s, st_s, st_v))
    reg["tried"] += len(uniq)
    found.sort(key=lambda x: -(x[2]["lower_c"] if x[2]["lower_c"] is not None else -1e9))
    added = []
    found_hit.sort(key=lambda x: -x[2]["per_c"])
    for track, lst in (("profit", found[:NEW_PER_RUN]), ("hit", found_hit[:NEW_PER_RUN])):
        for sid, s, st_s, st_v in lst:
            reg["rules"][sid] = dict(spec=s, desc=L.describe(s), status="forward", track=track, registered=str(now_w), selection=st_s, validation=st_v)
            reg["ever_forward"] += 1; added.append(sid)
    hs = dict(reg.get("hit_search", {}))
    hs["tried"] = hs.get("tried", 0) + hit_tried; hs["win80"] = hs.get("win80", 0) + int(hit_wins)
    reg["hit_search"] = hs
    # "80%+ wins" mode: the least-losing rule that wins >= 80% of scalps over all history. Chosen once, then
    # forward-tracked on every later window (re-chosen only after 300 forward scalps, so its record is honest).
    hm = reg.get("hit_mode")
    if best_hit and (hm is None or hm.get("forward", {}).get("n", 0) >= 300 and best_hit[2]["per_c"] > (hm["forward"].get("per_c") or -1e9)):
        sid, sp, st_all = best_hit
        if hm:
            reg.setdefault("hit_mode_history", []).append(hm)
        reg["hit_mode"] = hm = dict(id=sid, spec=sp, desc=L.describe(sp), chosen=str(now_w), history=st_all)
    if hm:
        ph, *_ = L.simulate(hm["spec"], arr, F, res)
        hm["forward"] = stats(ph, days, W > pd.Timestamp(hm["chosen"]), 0.05)
    # keep the forward pool small: retire the weakest beyond MAX_ACTIVE
    active = [(rid, r) for rid, r in reg["rules"].items() if r["status"] == "forward"]
    if len(active) > MAX_ACTIVE:
        def score(r):
            f = r.get("forward", {})
            return f["per_c"] if f.get("n", 0) >= 20 else r["selection"]["lower_c"] or -1e9
        for rid, r in sorted(active, key=lambda x: score(x[1]))[: len(active) - MAX_ACTIVE]:
            r["status"] = "retired"; r["retired"] = str(now_w); r["why"] = "pool full, weakest"

    # baseline (the rule the site runs while there is no champion), for reference
    pb, *_ = L.simulate(L.BASE, arr, F, res)
    act = L.simulate_multi(L.ACTIVE, arr, F, res, max_trades=L.ACTIVE_MAX)
    ax = np.array([x[1] for x in act]); ad = days[[x[0] for x in act]]
    active = dict(spec=L.ACTIVE, max_trades=L.ACTIVE_MAX, desc="any side at 30-70c while BTC's last minute moves toward it; sell at 70c or after 2 minutes; up to 5 calls a window",
                  history=dict(n=int(len(ax)), per_window=round(len(ax) / len(days), 2), windows_with_call=round(len({x[0] for x in act}) / len(days), 3),
                               win=round(float((ax > 0).mean()), 3), per_c=round(float(ax.mean() * 100), 3),
                               lower_c=round(L.day_boot_lower(ad, ax, 0.025) * 100, 3), upper_c=round(L.day_boot_lower(ad, ax, 0.975) * 100, 3)))
    base_tp = {}
    for tp in (0.65, 0.70, 0.75, 0.80):
        pt, *_ = L.simulate(dict(L.BASE, tp_abs=tp), arr, F, res)
        base_tp[str(tp)] = stats(pt, days, np.ones(len(days), bool), 0.05)
    run = dict(at=str(pd.Timestamp.now(tz="UTC").floor("s")), windows=len(wins), last_window=str(now_w), tried=len(uniq),
               passed_history=len(found) + len(found_hit), passed_hit=len(found_hit), registered=added, champion=reg["champion"],
               champion_hit=reg.get("champion_hit"), seconds=round(time.time() - t0))
    reg["runs"] = (reg.get("runs", []) + [run])[-60:]
    REG.write_text(json.dumps(reg, indent=1, default=str))

    board = sorted([dict(id=rid, desc=r["desc"], status=r["status"], track=r.get("track", "profit"), registered=r["registered"], spec=r["spec"],
                         forward=r.get("forward", {}), selection=r["selection"], validation=r["validation"])
                    for rid, r in reg["rules"].items() if r["status"] != "retired"],
                   key=lambda x: (x["status"] != "proven", -(x["forward"].get("per_c") or -1e9) if x["forward"].get("n", 0) >= 10 else 1e9))
    champ = reg["rules"].get(reg["champion"]) if reg["champion"] else None
    lab = dict(updated=run["at"], windows=len(wins), data_from=str(W.min()), data_to=str(now_w), tried_total=reg["tried"],
               ever_forward=reg["ever_forward"], active=sum(1 for r in reg["rules"].values() if r["status"] in ("forward", "proven")),
               retired=sum(1 for r in reg["rules"].values() if r["status"] == "retired"), min_forward=MIN_FWD,
               alpha=0.05 / max(1, reg["ever_forward"]),
               champion=dict(id=reg["champion"], spec=champ["spec"], desc=champ["desc"], forward=champ["forward"], track=champ.get("track")) if champ else None,
               champion_hit=reg.get("champion_hit"), hit_target=HIT, hit_search=reg.get("hit_search"), hit_mode=reg.get("hit_mode"), active_mode=active,
               base=dict(spec=L.BASE, desc=L.describe(L.BASE), history=stats(pb, days, np.ones(len(days), bool), 0.05),
                         since_dec5=stats(pb, days, W >= pd.Timestamp("2026-12-05T16:15Z"), 0.05), by_target=base_tp),
               leaderboard=board[:12], last_run=run,
               seconds=dict(windows=sum(1 for _ in (ROOT / "monitor" / "seconds").rglob("*.csv.gz")) if (ROOT / "monitor" / "seconds").exists() else 0,
                            since="2026-12-05", note="1-second Kalshi + BTC per window; every-second rules get tested once ~1,000 windows exist"))
    LAB.write_text(json.dumps(lab, indent=1, default=str))
    print(json.dumps(run, indent=1, default=str))
    for b in board[:8]:
        print(f"  {b['status']:8s} fwd {b['forward'].get('n',0):4d} {b['forward'].get('per_c')}c | sel {b['selection']['per_c']}c val {b['validation']['per_c']}c | {b['desc']}")


if __name__ == "__main__":
    main()
