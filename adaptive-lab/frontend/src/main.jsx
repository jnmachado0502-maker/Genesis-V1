import { useEffect, useMemo, useState } from "react";
import { createRoot } from "react-dom/client";
import { CIDots, DriftStrip, Heat, LineChart, Reliability, fmt } from "./charts.jsx";

const API = (window.AL_API || "") + "/api";
const STATIC = window.AL_STATIC || null;      // read-only snapshot mode (no server), e.g. on GitHub Pages

function staticFile(path) {
  const u = new URL(path, "http://x"), q = u.searchParams, parts = u.pathname.slice(1).split("/");
  if (parts[0] === "runs" && parts.length === 1) return "runs.json";
  if (parts[0] === "live") return "live.json";
  const id = parts[1], ep = parts[2], m = q.get("model") || "", ph = q.get("phase") || "";
  if (!ep) return `runs/${id}/run.json`;
  if (ep === "metrics" || ep === "drift") return `runs/${id}/${ep}.json`;
  if (ep === "calibration" || ep === "regimes") return `runs/${id}/${ep}/${m}__${ph}.json`;
  if (ep === "equity") return `runs/${id}/equity/${m}__${ph}__${q.get("threshold") || "0"}.json`;
  if (ep === "rolling") return `runs/${id}/rolling/${m}.json`;
  if (ep === "predictions") return `runs/${id}/predictions/${m || "all"}__${ph || "all"}__${q.get("correct") || "any"}__${q.get("offset") || 0}.json`;
  return "missing.json";
}

async function get(path) {
  if (STATIC) {
    const r = await fetch(STATIC + staticFile(path));
    if (!r.ok) throw new Error("Not included in this read-only snapshot (run the app locally to see everything).");
    return r.json();
  }
  const r = await fetch(API + path);
  let body;
  try { body = await r.json(); } catch { body = { error: `HTTP ${r.status}` }; }
  if (!r.ok) throw new Error(body.error || `HTTP ${r.status}`);
  return body;
}

function useApi(path, deps) {
  const [st, setSt] = useState({ data: null, error: null, loading: true });
  useEffect(() => {
    if (!path) { setSt({ data: null, error: null, loading: false }); return; }
    let live = true;
    setSt((s) => ({ ...s, loading: true }));
    get(path).then((d) => live && setSt({ data: d, error: null, loading: false }))
      .catch((e) => live && setSt({ data: null, error: e.message, loading: false }));
    return () => { live = false; };
  }, deps);
  return st;
}

const pct = (v, d = 1) => (v === null || v === undefined ? "–" : (100 * v).toFixed(d) + "%");
const bps = (total, n) => (total === null || total === undefined || !n ? "–" : ((total / n) * 1e4).toFixed(2) + " bps");
const ci = (c, f = (v) => fmt(v, 4)) => (c ? `[${f(c[0])}, ${f(c[1])}]` : "");
const Err = ({ e }) => (e ? <div className="err">⚠ {e}</div> : null);

function Verdict({ sel }) {
  if (!sel) return <div className="verdict">No validation result yet.</div>;
  const d = sel.holdout_logloss_vs_base, c = sel.holdout_logloss_vs_base_ci;
  let cls = "verdict", text;
  if (sel.model === "base_rate") {
    text = <>The model chosen on validation is the <b>base rate</b> – no learned model beat "always predict the historical up-share" on the validation folds, so there is nothing to carry to the hold-out.</>;
  } else if (!c) {
    text = <>Selected <b>{sel.model}</b>; no base-rate comparison available on the hold-out.</>;
  } else if (c[1] < 0) {
    cls += " pos";
    text = <>Selected <b>{sel.model}</b> (on validation). On the untouched hold-out its log loss is <b>lower</b> than the base rate by {fmt(-d, 5)} (95% day-bootstrap CI {ci(c, (v) => fmt(v, 5))}) – a statistically detectable but small edge in probability quality.</>;
  } else if (c[0] > 0) {
    cls += " neg";
    text = <>Selected <b>{sel.model}</b> (on validation), but on the hold-out it is <b>worse</b> than the base rate (Δ log loss {fmt(d, 5)}, CI {ci(c, (v) => fmt(v, 5))}). The validation edge did not survive.</>;
  } else {
    cls += " neg";
    text = <>Selected <b>{sel.model}</b> (on validation). On the hold-out it is <b>not distinguishable</b> from the base rate (Δ log loss {fmt(d, 5)}, CI {ci(c, (v) => fmt(v, 5))} includes 0).</>;
  }
  const s = sel.holdout_strategy;
  return (
    <>
      <div className={cls}>{text}</div>
      <div className="kpis">
        <div className="kpi"><div className="v">{fmt(sel.validation_logloss, 4)}</div><div className="l">validation log loss</div></div>
        <div className="kpi"><div className="v">{fmt(sel.holdout_logloss, 4)}</div><div className="l">hold-out log loss (ln 2 = 0.6931)</div></div>
        {s && <div className="kpi"><div className="v">{bps(s.gross_return, s.trades)}</div><div className="l">hold-out gross per trade (before costs) · {s.trades} trades</div></div>}
        {s && <div className="kpi"><div className="v">{bps(s.total_return, s.trades)}</div><div className="l">per trade after {s.cost_bps} bps costs · summed log return {fmt(s.total_return, 3)} (CI {ci(s.total_return_ci, (v) => fmt(v, 2))})</div></div>}
      </div>
    </>
  );
}

function ModelTable({ rows, phase, selected, onPick, pick }) {
  const r = rows.filter((x) => x.phase === phase);
  const bestStrat = (s) => Object.values(s || {}).sort((a, b) => b.total_return - a.total_return)[0];
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr><th>model</th><th>n</th><th>accuracy</th><th>95% CI</th><th>log loss</th><th>Δ vs base</th><th>Δ 95% CI</th>
            <th>Brier</th><th>ECE</th><th>AUC</th><th>gross / trade</th><th>net / trade after costs</th></tr>
        </thead>
        <tbody>
          {r.map((x) => {
            const s0 = (x.strategies || {})["0.0"] || bestStrat(x.strategies) || {};
            const sig = x.logloss_vs_base_ci ? (x.logloss_vs_base_ci[1] < 0 ? "ok" : x.logloss_vs_base_ci[0] > 0 ? "bad" : "") : "";
            return (
              <tr key={x.model} className={x.model === pick ? "sel" : ""} onClick={() => onPick(x.model)} style={{ cursor: "pointer" }}>
                <td>{x.model}{x.model === selected ? " ★" : ""}</td>
                <td>{x.n}</td><td>{pct(x.accuracy, 2)}</td><td className="muted">{ci(x.accuracy_ci, (v) => pct(v, 1))}</td>
                <td>{fmt(x.logloss, 5)}</td>
                <td className={sig}>{x.model === "base_rate" ? "—" : fmt(x.logloss_vs_base, 5)}</td>
                <td className="muted">{ci(x.logloss_vs_base_ci, (v) => fmt(v, 5))}</td>
                <td>{fmt(x.brier, 4)}</td><td>{fmt(x.ece, 4)}</td><td>{fmt(x.auc, 3)}</td>
                <td>{bps(s0.gross_return, s0.trades)}</td><td className={s0.total_return > 0 ? "ok" : "bad"}>{bps(s0.total_return, s0.trades)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="sub">★ = chosen on validation folds only. Δ vs base &lt; 0 means better probabilities than the base rate; green only when the whole 95% interval is below 0. Click a row to inspect that model below. Trade columns: long if P &gt; 0.5 else short, one 15-minute trade per decision.</p>
    </div>
  );
}

function Predictions({ runId, models }) {
  const [f, setF] = useState({ model: "ensemble", phase: "", correct: "", offset: 0 });
  const q = `/runs/${runId}/predictions?limit=50&offset=${f.offset}` + (f.model ? `&model=${f.model}` : "") + (f.phase ? `&phase=${f.phase}` : "") + (f.correct ? `&correct=${f.correct}` : "");
  const { data, error } = useApi(runId && q, [q]);
  const set = (k, v) => setF({ ...f, [k]: v, offset: k === "offset" ? v : 0 });
  return (
    <>
      <div className="row">
        <select value={f.model} onChange={(e) => set("model", e.target.value)} aria-label="model">
          <option value="">all models</option>{models.map((m) => <option key={m}>{m}</option>)}
        </select>
        <select value={f.phase} onChange={(e) => set("phase", e.target.value)} aria-label="phase">
          <option value="">all phases</option><option>validation</option><option>holdout</option><option>paper</option>
        </select>
        <select value={f.correct} onChange={(e) => set("correct", e.target.value)} aria-label="outcome">
          <option value="">right and wrong</option><option value="false">incorrect only</option><option value="true">correct only</option>
        </select>
        <button onClick={() => set("offset", Math.max(0, f.offset - 50))} disabled={!f.offset}>◀ newer</button>
        <button onClick={() => set("offset", f.offset + 50)} disabled={!data || data.length < 50}>older ▶</button>
        <span className="muted">rows {f.offset + 1}–{f.offset + (data ? data.length : 0)}</span>
      </div>
      <Err e={error} />
      <div className="scroll">
        <table>
          <thead><tr><th>decision time (UTC)</th><th>model</th><th>phase</th><th>fold</th><th>regime</th><th>P(up)</th><th>call</th><th>outcome</th><th>result</th><th>15-min return</th></tr></thead>
          <tbody>
            {(data || []).map((p, i) => (
              <tr key={i}>
                <td className="mono">{p.time.slice(0, 16)}</td><td>{p.model}</td><td>{p.phase}</td><td>{p.fold}</td><td>{p.regime}</td>
                <td>{fmt(p.p_up, 4)}</td><td>{p.p_up >= 0.5 ? "up" : "down"}</td>
                <td>{p.y === null ? <span className="muted">pending</span> : p.y === 1 ? "up" : "down"}</td>
                <td>{p.correct === null ? "–" : p.correct ? <span className="ok">✓ correct</span> : <span className="bad">✗ wrong</span>}</td>
                <td>{p.ret === null ? "–" : (p.ret * 1e4).toFixed(1) + " bps"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

function Paper() {
  const { data, error } = useApi("/live/status", []);
  const st = data && data.status && data.status.value;
  if (error) return <Err e={error} />;
  if (!st) return <p className="sub">No paper loop has run yet. Start one with <code>python -m adaptive_lab.live --run &lt;run_id&gt; …</code></p>;
  return (
    <div className="kpis">
      <div className="kpi"><div className="v">{st.mode}</div><div className="l">mode</div></div>
      <div className="kpi"><div className="v mono">{st.data_end.slice(0, 16)}</div><div className="l">latest bar · lag {Math.round(st.data_lag_minutes)} min</div></div>
      <div className="kpi"><div className="v">{st.predictions_made}</div><div className="l">paper decisions · {st.outcomes_resolved} resolved · {st.pending} pending</div></div>
      {st.latest && <div className="kpi"><div className="v">{fmt(st.latest.p_up, 3)}</div><div className="l">latest ensemble P(up) ± {fmt(st.latest.uncertainty, 3)} · {st.latest.regime}</div></div>}
      <div className="kpi"><div className="v mono">{st.paper_run}</div><div className="l">open this run in the selector to see its ledger</div></div>
    </div>
  );
}

function App() {
  const runs = useApi("/runs", []);
  const [runId, setRunId] = useState(null);
  const [phase, setPhase] = useState("holdout");
  const [pick, setPick] = useState("ensemble");
  const [thr, setThr] = useState("0");
  const [cost, setCost] = useState("");
  useEffect(() => {
    if (runs.data && runs.data.length && !runId) setRunId((runs.data.find((r) => r.status === "done" && !r.run_id.startsWith("paper-")) || runs.data[0]).run_id);
  }, [runs.data]);
  const run = useApi(runId && `/runs/${runId}`, [runId]);
  const metrics = useApi(runId && `/runs/${runId}/metrics`, [runId]);
  const isPaper = runId && runId.startsWith("paper-");
  const ph = isPaper ? "paper" : phase;
  const cal = useApi(runId && `/runs/${runId}/calibration?model=${pick}&phase=${ph}`, [runId, pick, ph]);
  const eq = useApi(runId && `/runs/${runId}/equity?model=${pick}&phase=${ph}&threshold=${thr}` + (cost !== "" ? `&cost_bps=${cost}` : ""), [runId, pick, ph, thr, cost]);
  const roll = useApi(runId && `/runs/${runId}/rolling?model=${pick}&window=500`, [runId, pick]);
  const rollBase = useApi(runId && `/runs/${runId}/rolling?model=base_rate&window=500`, [runId]);
  const rollEns = useApi(runId && pick !== "ensemble" && `/runs/${runId}/rolling?model=ensemble&window=500`, [runId, pick]);
  const reg = useApi(runId && `/runs/${runId}/regimes?model=${pick}&phase=${ph}`, [runId, pick, ph]);
  const drift = useApi(runId && `/runs/${runId}/drift`, [runId]);

  const R = run.data;
  const models = useMemo(() => (R && R.config && R.config.models ? [...R.config.models, "ensemble"] : ["ensemble"]), [R]);
  const mrows = metrics.data || [];
  const thresholds = (R && R.config && R.config.thresholds) || [0];
  const sel = R && R.selected;
  const pts = (d, k) => (d ? d.points.map((p) => ({ x: Date.parse(p.time), y: p[k] })) : []);
  const ciRows = mrows.filter((x) => x.phase === ph && x.model !== "base_rate")
    .map((x) => ({ label: x.model, v: x.logloss_vs_base, lo: x.logloss_vs_base_ci && x.logloss_vs_base_ci[0], hi: x.logloss_vs_base_ci && x.logloss_vs_base_ci[1] }));
  const folds = (R && R.folds) || [];
  const met = mrows.find((x) => x.model === pick && x.phase === ph);

  return (
    <>
      <header className="top">
        <h1>Adaptive BTC Research Lab</h1>
        <span className="badge sim">SIMULATION ONLY · no real-money execution</span>
        {STATIC && <span className="badge">read-only snapshot</span>}
        <select value={runId || ""} onChange={(e) => setRunId(e.target.value)} aria-label="run">
          {(runs.data || []).map((r) => <option key={r.run_id} value={r.run_id}>{r.run_id} · {r.status}</option>)}
        </select>
        {!isPaper && ["validation", "holdout"].map((p) => (
          <button key={p} aria-pressed={phase === p} onClick={() => setPhase(p)}>{p}</button>
        ))}
        {R && R.data && <span className="badge">{(R.data.start || "").slice(0, 10)} → {(R.data.end || "").slice(0, 10)} · {R.samples || "–"} decisions</span>}
      </header>
      <main>
        {runs.error && <section className="card"><Err e={runs.error} /></section>}
        {runs.data && !runs.data.length && <section className="card"><p>No runs yet. Run <code>python -m adaptive_lab.run --config configs/quick.yaml --source bitstamp_mirror</code>, then reload.</p></section>}
        {R && (R.status === "failed" || R.status === "invalid") && <section className="card"><h2>{R.status === "failed" ? "Run failed" : "Run marked invalid – do not use these numbers"}</h2><pre className="mono" style={{ whiteSpace: "pre-wrap" }}>{R.error}</pre></section>}

        {!isPaper && (
          <section className="card">
            <h2>Out-of-sample verdict</h2>
            <p className="sub">Model and trading threshold are chosen on validation folds only; the last {R && R.config ? R.config.holdout_days : "–"} days are a locked hold-out that nothing is tuned on.</p>
            <Verdict sel={sel} />
          </section>
        )}

        <section className="card">
          <h2>Model comparison · {ph}</h2>
          <p className="sub">Every model sees the same decisions (every {R && R.config ? R.config.horizon : 15} min) and the same features at time t only. CIs are day-block bootstraps.</p>
          <Err e={metrics.error} />
          <ModelTable rows={mrows} phase={ph} selected={sel && sel.model} onPick={setPick} pick={pick} />
        </section>

        <section className="card half">
          <h2>Log loss vs base rate · {ph}</h2>
          <p className="sub">Left of 0 = better probability forecasts than the base rate. Bars are 95% intervals.</p>
          <CIDots rows={ciRows} fmtV={(v) => fmt(v, 4)} zeroLabel="base rate" />
        </section>

        <section className="card half">
          <h2>Calibration · {pick}</h2>
          <p className="sub">When the model says 55%, does "up" happen 55% of the time? Dashed = perfect. ECE {fmt(met && met.ece, 4)}.</p>
          <Err e={cal.error} />
          {cal.data && <Reliability table={cal.data.table} />}
        </section>

        <section className="card">
          <h2>Simulated equity after costs · {pick}</h2>
          <div className="row">
            <label className="muted">trade when |P−0.5| &gt;
              <select value={thr} onChange={(e) => setThr(e.target.value)} style={{ marginLeft: 6 }}>
                {thresholds.map((t) => <option key={t} value={String(t)}>{t}</option>)}
              </select>
            </label>
            <label className="muted">cost per trade (bps)
              <input type="number" min="0" step="1" value={cost} disabled={!!STATIC} title={STATIC ? "fixed in the read-only snapshot" : ""} placeholder={R && R.config ? String(R.config.cost_bps) : "10"} onChange={(e) => setCost(e.target.value)} style={{ width: 70, marginLeft: 6 }} />
            </label>
            <span className="muted">long if P&gt;0.5+thr, short if P&lt;0.5−thr, flat otherwise; each 15-min trade pays the cost.</span>
          </div>
          <Err e={eq.error} />
          <p className="sub">Summed log return of all simulated trades (−1.0 ≈ −63%, −2.0 ≈ −86%).</p>
          <LineChart series={[{ name: "summed log return", color: "var(--series-1)", points: pts(eq.data, "equity") }]} refY={0} yFmt={(v) => fmt(v, 2)} height={220} />
          <h2 style={{ marginTop: 8 }}>Drawdown</h2>
          <LineChart series={[{ name: "drawdown", color: "var(--series-2)", fill: true, points: pts(eq.data, "drawdown") }]} yFmt={(v) => fmt(v, 2)} height={140} />
        </section>

        <section className="card">
          <h2>Rolling log loss (500 decisions) · all phases</h2>
          <p className="sub">Lower is better. A model that stays above the base-rate line is adding noise, not information.</p>
          <LineChart series={[
            { name: pick, color: "var(--series-1)", points: pts(roll.data, "logloss") },
            { name: "base_rate", color: "var(--series-2)", points: pts(rollBase.data, "logloss") },
            ...(pick !== "ensemble" ? [{ name: "ensemble", color: "var(--series-3)", points: pts(rollEns.data, "logloss") }] : []),
          ]} yFmt={(v) => fmt(v, 3)} refY={Math.log(2)} refLabel="ln 2 (coin flip)" />
        </section>

        <section className="card half">
          <h2>Market regimes · {pick} · {ph}</h2>
          <p className="sub">Volatile = 60-min vol above the training 80th pct; trending = efficiency ratio above the training 60th pct; else sideways. Thresholds fit on training data only.</p>
          <Err e={reg.error} />
          <table>
            <thead><tr><th>regime</th><th>share</th><th>up rate</th><th>accuracy</th><th>log loss</th><th>mean |15-min move|</th></tr></thead>
            <tbody>
              {(reg.data || []).map((g) => (
                <tr key={g.regime}><td>{g.regime}</td><td>{pct(g.share)}</td><td>{pct(g.up_rate)}</td><td>{pct(g.accuracy, 2)}</td>
                  <td>{fmt(met && met.by_regime && met.by_regime[g.regime] && met.by_regime[g.regime].logloss, 4)}</td>
                  <td>{fmt(g.mean_abs_ret_bps, 1)} bps</td></tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="card half">
          <h2>Ensemble reliability weights by fold</h2>
          <p className="sub">Hedge weights from each member's discounted log loss on already-resolved labels (darker = more weight).</p>
          {folds.length ? <Heat label="model" rows={Object.keys(folds[0].weights || {})} cols={folds.map((f) => f.fold)} value={(r, c) => (folds.find((f) => f.fold === c) || {}).weights?.[r]} />
            : <p className="muted">–</p>}
        </section>

        <section className="card">
          <h2>Drift and degradation events</h2>
          <p className="sub">Page-Hinkley (log loss rising), windowed Hoeffding test (mean loss shift), PSI &gt; 0.25 (feature distribution shift vs training), degradation (model significantly worse than base rate over the last 1000 decisions).</p>
          <Err e={drift.error} />
          {drift.data && <DriftStrip events={drift.data} start={R && R.data && R.data.start} end={R && R.data && R.data.end} />}
          {drift.data && drift.data.length > 0 && (
            <details><summary>{drift.data.length} events – table</summary>
              <table><thead><tr><th>time</th><th>detector</th><th>model</th><th>stat</th></tr></thead>
                <tbody>{drift.data.slice(-300).reverse().map((e, i) => <tr key={i}><td className="mono">{e.time.slice(0, 16)}</td><td>{e.detector}</td><td>{e.model || "—"}</td><td>{fmt(e.stat, 3)}</td></tr>)}</tbody></table>
            </details>
          )}
        </section>

        <section className="card">
          <h2>Prediction ledger – every simulated prediction, right or wrong</h2>
          {runId && <Predictions runId={runId} models={models} />}
        </section>

        <section className="card">
          <h2>Paper (forward) loop</h2>
          <Paper />
        </section>

        <section className="card">
          <h2>Validation protocol</h2>
          <details open={false}><summary>folds ({folds.length})</summary>
            <table><thead><tr><th>fold</th><th>phase</th><th>test window</th><th>train rows</th><th>test rows</th><th>drift events</th><th>volatile thr</th><th>trend thr</th></tr></thead>
              <tbody>{folds.map((f) => <tr key={f.fold}><td>{f.fold}</td><td>{f.phase}</td><td className="mono">{f.start.slice(0, 10)} → {f.end.slice(0, 10)}</td><td>{f.n_train}</td><td>{f.n_test}</td><td>{f.drift_events}</td><td>{fmt(f.regime_thresholds?.vol_thr, 5)}</td><td>{fmt(f.regime_thresholds?.er_thr, 3)}</td></tr>)}</tbody></table>
          </details>
          {R && <details><summary>config and data fingerprint</summary><pre className="mono">{JSON.stringify({ config: R.config, data: R.data }, null, 1)}</pre></details>}
        </section>
        <footer>Research tool. Results are simulated, after the stated transaction costs, and say nothing about future performance. No order routing exists in this code base.</footer>
      </main>
    </>
  );
}

createRoot(document.getElementById("root")).render(<App />);
