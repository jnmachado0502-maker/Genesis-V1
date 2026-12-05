import numpy as np
import pandas as pd

from btc15m import scalp

T = pd.Timestamp("2026-12-05T15:00:00Z")


def candles(path_bid, spread=0.01, spike=None):
    """path_bid: yes bid close per minute 1..15; spike: {minute: bid high}."""
    out = []
    for j, b in enumerate(path_bid, start=1):
        hi = (spike or {}).get(j, b)
        out.append(dict(end_period_ts=int(T.timestamp()) + 60 * j,
                        yes_bid=dict(close_dollars=f"{b:.2f}", high_dollars=f"{hi:.2f}", low_dollars=f"{b:.2f}"),
                        yes_ask=dict(close_dollars=f"{b + spread:.2f}", high_dollars=f"{hi + spread:.2f}", low_dollars=f"{b + spread:.2f}")))
    return out


def test_take_profit_fills_when_bid_trades_through():
    g = scalp.candle_grid(candles([0.29] * 3 + [0.40, 0.55, 0.65, 0.66] + [0.6] * 8, spike={6: 0.72}), T)
    m3 = np.full(16, 0.0); m3[2] = 0.8                     # BTC up-move at minute 2 -> UP, ask 0.30
    r = scalp.paper_trade(g, m3, result=0)
    assert r["scalp_side"] == "UP" and r["scalp_k"] == 2 and r["scalp_exit"] == "tp" and r["scalp_exit_k"] == 6
    assert abs(r["scalp_pnl"] - (0.70 - scalp.fee(0.70) - 0.30 - scalp.fee(0.30))) < 1e-4   # profit even though UP lost


def test_holds_to_settlement_without_target():
    g = scalp.candle_grid(candles([0.62] * 15), T)          # No ask = 1 - 0.62 = 0.38
    m3 = np.full(16, 0.0); m3[4] = -0.9
    r = scalp.paper_trade(g, m3, result=0)
    assert r["scalp_side"] == "DOWN" and r["scalp_exit"] == "settle"
    assert abs(r["scalp_pnl"] - (1 - 0.38 - scalp.fee(0.38))) < 1e-4


def test_no_trade_without_momentum_or_outside_band():
    g = scalp.candle_grid(candles([0.29] * 15), T)
    assert scalp.paper_trade(g, np.full(16, 0.2), 1) == {}
    g2 = scalp.candle_grid(candles([0.50] * 15), T)
    assert scalp.paper_trade(g2, np.full(16, 2.0), 1) == {}


def test_scalplab_entry_matches_js():
    """The website's scalpEntry (docs/engine.js) must agree with btc15m.scalplab on every rule shape."""
    import json, shutil, subprocess
    from pathlib import Path
    from btc15m import scalplab as L
    node = shutil.which("node")
    if node is None:
        import pytest; pytest.skip("node not installed")
    rng = np.random.default_rng(3)
    W = 400
    F = {k: rng.normal(0, 1.2, (W, 16)) for k in L.KEYS}
    for k in ("rej_res_60", "rej_sup_60"):
        F[k] = rng.integers(0, 3, (W, 16)).astype(float)
    for k in ("fail_bo_up_60", "fail_bo_dn_60"):
        F[k] = (rng.random((W, 16)) < 0.2).astype(float)
    bid = np.clip(rng.uniform(0.05, 0.9, (W, 16)), 0.01, 0.98)
    arr = {"bc": bid, "ac": bid + 0.01}
    F["rv_ratio"] = rng.uniform(0.3, 2.5, (W, 16))
    F["kd2"] = L.kalshi_mid_change(arr)
    specs = [L.random_spec(rng) for _ in range(40)] + [L.random_hit_spec(rng) for _ in range(20)] + [dict(L.BASE)]
    want = []
    for s in specs:
        su = L.entry_mask(s, L.oriented(F, True), arr["ac"]); sd = L.entry_mask(s, L.oriented(F, False), 1 - arr["bc"])
        want.append([["UP" if su[w, j] else "DOWN" if sd[w, j] else "" for j in range(16)] for w in range(0, W, 20)])
    root = Path(__file__).resolve().parents[1]
    js = f"""
const E = require({json.dumps(str(root / 'docs' / 'engine.js'))});
const inp = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = inp.specs.map(s => inp.rows.map(r => r.F.map((f, j) => E.scalpEntry(s, f, r.au[j], r.ad[j], j, r.kd[j] == null ? NaN : r.kd[j]))));
process.stdout.write(JSON.stringify(out));
"""
    rows = [dict(F=[{k: float(F[k][w, j]) for k in L.KEYS} for j in range(16)], au=arr["ac"][w].tolist(), ad=(1 - arr["bc"][w]).tolist(),
                 kd=[None if np.isnan(x) else float(x) for x in F["kd2"][w]]) for w in range(0, W, 20)]
    got = json.loads(subprocess.run([node, "-e", js], input=json.dumps(dict(specs=specs, rows=rows)), capture_output=True, text=True, check=True).stdout)
    assert got == want
