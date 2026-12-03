"""The browser engine (docs/engine.js) must reproduce the Python features and
predictions. Runs node on the same candle buffers; skipped if node is absent."""
import json
import pathlib
import shutil
import subprocess

import numpy as np
import pandas as pd
import pytest

from btc15m import data, features, paper, retrain
from tests.conftest import synthetic_minutes

ROOT = pathlib.Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


def cases_from(m, art, picks):
    out = []
    for T, k in picks:
        asof = T + pd.Timedelta(minutes=k - 1)
        buf = m[m.index <= asof].tail(paper.BUFFER_MINUTES)
        rows = features.build_rows(buf, features.minute_features(buf), ks=(k,), require_label=False)
        rows = rows[rows["window"] == T].reset_index(drop=True)
        if not len(rows):
            continue
        out.append(dict(
            T=int(T.value // 10**6), k=k,
            bars=[dict(t=int(t.value // 10**6), open=r.open, high=r.high, low=r.low, close=r.close, volume=r.volume)
                  for t, r in buf.iterrows()],
            expect={c: float(rows[c].iloc[0]) for c in art["model"].m.cols},
            p=float(art["model"].predict(rows)[0]), pb=float(art["baseline"].predict(rows)[0])))
    return out


def run_node(model, cases):
    js = f"""
const E = require({json.dumps(str(ROOT / 'docs' / 'engine.js'))});
const fs = require('fs');
const inp = JSON.parse(fs.readFileSync(0, 'utf8'));
const res = inp.cases.map(cs => {{
  const B = E.normalizeBars(cs.bars);
  const r = E.decisionRow(B, cs.T, cs.k);
  if (r.error) return {{error: r.error}};
  return {{row: r.row, p: E.predict(inp.model, r.row), pb: E.baseline(inp.model, r.row, cs.k)}};
}});
process.stdout.write(JSON.stringify(res));
"""
    out = subprocess.run([NODE, "-e", js], input=json.dumps(dict(model=model, cases=cases)),
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def compare(cases, res, tol_p=1e-6):
    worst = 0.0
    for cs, r in zip(cases, res):
        assert "error" not in r, r
        for f, v in cs["expect"].items():
            assert abs(r["row"][f] - v) <= 1e-5 * max(1, abs(v)), (f, r["row"][f], v, cs["T"], cs["k"])
        worst = max(worst, abs(r["p"] - cs["p"]), abs(r["pb"] - cs["pb"]))
    assert worst < tol_p, worst
    return worst


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_engine_matches_python_hgb():
    import sys
    sys.path.insert(0, str(ROOT / "scripts"))
    from export_model_js import export
    m = data.normalize(synthetic_minutes(n=9000, seed=11))
    rows = features.build_rows(m, features.minute_features(m), ks=(0, 5, 10))
    end = m.index[7500]
    art = retrain.train_artifact("hgb_all_h4_perk" if False else "hgb_all_h1", rows, end, ks=(0, 5, 10))
    model = export(art)
    rng = np.random.default_rng(0)
    starts = [t for t in m.index[7600:8900] if t.minute % 15 == 0]
    picks = [(starts[i], int(k)) for i, k in zip(rng.choice(len(starts), 12, replace=False), rng.choice([0, 5, 10], 12))]
    cases = cases_from(m, art, picks)
    assert len(cases) >= 10
    compare(cases, run_node(model, cases))


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_composite_matches_python():
    """Bitstamp+Coinbase averaging must be identical in Python (monitor) and JS (site)."""
    a = data.normalize(synthetic_minutes(600, seed=3))
    b = synthetic_minutes(600, seed=4)
    b = data.normalize(b.drop(b.index[[5, 50, 51]]))   # minutes missing on one exchange (filled + flagged stale)
    b.loc[b.index[100], ["volume", "stale"]] = [0.0, True]  # a minute with no trades
    comp = data.composite([a, b])
    rows = lambda m: [dict(t=int(t.value // 10**6), open=r.open, high=r.high, low=r.low, close=r.close, volume=r.volume)
                      for t, r in m.iterrows()]
    js = f"""
const E = require({json.dumps(str(ROOT / 'docs' / 'engine.js'))});
const inp = JSON.parse(require('fs').readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(E.compositeRows([inp.a, inp.b])));
"""
    out = json.loads(subprocess.run([NODE, "-e", js], input=json.dumps(dict(a=rows(a), b=[r for r in rows(b) if r['volume'] > 0])),
                                    capture_output=True, text=True, check=True).stdout)
    got = pd.DataFrame(out).set_index("t")
    want = comp[~comp.stale]
    assert len(got) == len(want)
    for c in ["open", "high", "low", "close", "volume"]:
        assert np.allclose(got[c].to_numpy(), want[c].to_numpy(), rtol=0, atol=1e-9), c
    # a minute only one exchange traded uses that exchange alone
    t5 = a.index[5]
    assert comp.loc[t5, "close"] == a.loc[t5, "close"]
