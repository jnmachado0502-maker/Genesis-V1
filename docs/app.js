const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const pct = (x, d = 1) => x == null ? "–" : (x * 100).toFixed(d) + "%";
const usd = (x, d = 0) => x == null ? "–" : (x < 0 ? "−$" : "+$") + Math.abs(x).toFixed(d);
const cents = x => x == null || isNaN(x) ? "–" : (x < 0 ? "−" : "+") + Math.abs(x * 100).toFixed(1) + "¢";
const RULE = {hold: "Hold to settlement", model_exit: "Model exit (chosen)", model_exit_tp80: "Model exit + sell 80¢", sl30: "Stop-loss at 30¢"};
const ruleName = r => RULE[r] || r.replace(/^tp(\d+)_sl30$/, "Sell $1¢ + stop 30¢").replace(/^tp(\d+)$/, "Sell at $1¢");
const $ = id => document.getElementById(id);

function table(el, head, rows) {
  el.innerHTML = "<thead><tr>" + head.map(h => `<th>${h}</th>`).join("") + "</tr></thead><tbody>" +
    rows.map(r => "<tr>" + r.map(c => `<td>${c}</td>`).join("") + "</tr>").join("") + "</tbody>";
}

function renderTables(d) {
  const k = d.kpi;
  $("bannerText").textContent = ` The model beat the baseline in ${k.months_better} of ${k.n_months} months of 2026, but hypothetical profit was about zero in ${k.last3_months[0]} to ${k.last3_months[2]} (${usd(k.pnl_last3)} total). Paper-test it live before trusting it.`;
  const tiles = [
    ["Accuracy at window open", pct(k.acc_k0_model), `baseline ${pct(k.acc_k0_ref)}`, true],
    ["Months better than baseline", `${k.months_better} / ${k.n_months}`, "2026 test year", true],
    ["Hypothetical profit, 2026", usd(k.pnl_total), `${k.trades.toLocaleString()} trades · ${cents(k.pnl_per_trade)} each`, k.pnl_total > 0],
    ["Last 3 months", usd(k.pnl_last3), k.last3_months.join(", "), k.pnl_last3 > 0],
  ];
  $("kpis").innerHTML = tiles.map(([l, v, s, good]) =>
    `<div class="tile"><div class="label">${l}</div><div class="value ${good ? "" : "down"}">${v}</div><div class="sub">${s}</div></div>`).join("");

  if (d.signals && d.signals.length) {
    const ps = d.paper_summary || {};
    $("sigDesc").innerHTML = `Source: <b>${d.signals_source}</b>. ${ps.trades ?? 0} paper trades, ${usd(ps.pnl, 2)} total (${cents(ps.per_trade)} per trade), ${(ps.first || "").slice(0, 16)} to ${(ps.last || "").slice(0, 16)} UTC.`;
    table($("sigTable"), ["Time (UTC)", "Signal", "Paid", "Model", "Exit", "Result", "P&L"],
      d.signals.slice(0, 25).map(s => {
        const up = s.side === "YES";
        const res = s.outcome == null ? "open" : (s.outcome == 1 ? "went UP" : "went DOWN");
        const p = s.pnl == null || s.pnl === "" ? null : +s.pnl;
        const pnl = p == null ? "–" : `<span class="pill ${p > 0 ? "up" : "down"}">${cents(p)}</span>`;
        return [s.time.slice(5, 16), `<b>${up ? "BUY UP" : "BUY DOWN"}</b> · min ${s.k}`, (s.price * 100).toFixed(0) + "¢",
                pct(up ? s.p_model : 1 - s.p_model, 0), s.exit === "model_exit" ? "sold early" : (s.exit === "settle" ? "held" : "–"), res, pnl];
      }));
  } else {
    $("sigDesc").textContent = "No paper-trading data yet. Run scripts/paper_trade.py, then scripts/build_site.py and push.";
  }

  const mo = d.monthly;
  table($("monthlyTable"), ["Month", "Profit", "Trades", "Per trade", "Acc. at open (model / base)"],
    mo.map(m => [m.month, usd(m.hyp_pnl_usd, 2), m.paper_trades, cents(m.hyp_pnl_per_trade), `${pct(m.acc_k0_model)} / ${pct(m.acc_k0_ref)}`]));
  const ex = d.exits.filter(e => e.min_edge === 0).sort((a, b) => b.pnl_2026 - a.pnl_2026);
  table($("exitTable"), ["Exit rule", "2026 profit", "2026 win rate", "Jul–Dec 2025 profit"],
    ex.map(e => [ruleName(e.rule), usd(e.pnl_2026), pct(e.win_2026), usd(e.pnl_dev)]));
  const nm = n => n === d.model ? "<b>Genesis model</b>" : ({baseline_rw: "Raw random walk", baseline_cal: "Calibrated baseline", baseline_cal2: "Reference baseline"}[n] || n);
  table($("holdoutTable"), ["Model", "Log loss", "Brier", "Acc min 0", "min 5", "min 10"],
    d.holdout_table.map(r => [nm(r.model), r.log_loss.toFixed(4), r.brier.toFixed(4), pct(r.acc_k0), pct(r.acc_k5), pct(r.acc_k10)]));
  $("lbDesc").textContent = `${k.n_configs} configurations tested (logistic regression, gradient-boosted trees, ensembles). ${k.configs_beating_ref} beat the reference baseline with 95% confidence. Top 12 shown, plus baselines.`;
  table($("lbTable"), ["Configuration", "Type", "Log loss", "Gain ×1000", "Folds won"],
    d.leaderboard.map(r => [r.name === d.model ? `<b>${r.name}</b> (selected)` : r.name, r.family, r.log_loss.toFixed(5),
      r.gain == null ? "–" : (r.gain * 1000).toFixed(2), `${r.folds}/6`]));
  $("gen").textContent = `Data built ${d.generated} · test year ${d.holdout_period[0]} to ${d.holdout_period[1]}`;
}

function renderCharts(d) {
  const C = window.MiniCharts, mo = d.monthly;
  C.bars($("monthly"), {labels: mo.map(m => m.month.slice(2)), values: mo.map(m => m.hyp_pnl_usd), title: "Profit per month ($)",
    fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(v).toFixed(0),
    tip: i => `<b>20${mo[i].month.slice(2)}</b><br>${usd(mo[i].hyp_pnl_usd, 2)}<br>${mo[i].paper_trades} trades · ${cents(mo[i].hyp_pnl_per_trade)} each`});
  C.lines($("cumulative"), {labels: d.cumulative.dates, series: [{name: "Cumulative", values: d.cumulative.pnl, color: css("--pos")}],
    title: "Cumulative profit ($)", fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(Math.round(v)), xfmt: l => l.slice(0, 7), maxXTicks: 5, legend: false});
  C.lines($("acc"), {labels: mo.map(m => m.month), series: [
      {name: "Model", values: mo.map(m => m.acc_k0_model * 100), color: css("--s1"), markers: true},
      {name: "Baseline", values: mo.map(m => m.acc_k0_ref * 100), color: css("--s2"), markers: true, marker: "diamond"}],
    fmt: v => v.toFixed(1) + "%", xfmt: l => l.slice(2), maxXTicks: 12});
  const ex = d.exits.filter(e => e.min_edge === 0).sort((a, b) => b.pnl_2026 - a.pnl_2026);
  C.hbars($("exits"), {labels: ex.map(e => ruleName(e.rule)), values: ex.map(e => e.pnl_2026), title: "2026 profit by exit rule ($)",
    fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(Math.round(v)),
    tip: i => `<b>${ruleName(ex[i].rule)}</b><br>2026: ${usd(ex[i].pnl_2026)} · win rate ${pct(ex[i].win_2026)}<br>Jul–Dec 2025: ${usd(ex[i].pnl_dev)}`});
  const rm = d.reliability[d.model], rb = d.reliability[d.reference];
  C.calibration($("calib"), {xLabel: "predicted chance of UP", yLabel: "actually went UP", series: [
    {name: "Model", color: css("--s1"), pts: rm.pred.map((p, i) => [p * 100, rm.obs[i] * 100])},
    {name: "Baseline", color: css("--s2"), marker: "diamond", pts: rb.pred.map((p, i) => [p * 100, rb.obs[i] * 100])}]});
}

let DATA;
fetch("data.json", {cache: "no-store"}).then(r => r.json()).then(d => { DATA = d; renderTables(d); renderCharts(d); })
  .catch(e => { $("bannerText").textContent = " Could not load data.json: " + e; });
let rt;
window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => DATA && renderCharts(DATA), 150); });
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => DATA && renderCharts(DATA));
