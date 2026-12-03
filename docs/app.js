(function () {
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const pct = (x, d = 1) => x == null ? "–" : (x * 100).toFixed(d) + "%";
  const usd = (x, d = 0) => x == null ? "–" : (x < 0 ? "−$" : "+$") + Math.abs(x).toFixed(d);
  const cents = x => x == null || isNaN(x) ? "–" : (x < 0 ? "−" : "+") + Math.abs(x * 100).toFixed(1) + "¢";
  const RULE = {hold: "Hold to settlement", model_exit: "Model exit (chosen)", model_exit_tp80: "Model exit + sell 80¢", sl30: "Stop-loss at 30¢"};
  const ruleName = r => RULE[r] || r.replace(/^tp(\d+)_sl30$/, "Sell $1¢ + stop 30¢").replace(/^tp(\d+)$/, "Sell at $1¢");
  const $ = id => document.getElementById(id);
  const table = (el, head, rows) => { el.innerHTML = "<thead><tr>" + head.map(h => `<th>${h}</th>`).join("") + "</tr></thead><tbody>" + rows.map(r => "<tr>" + r.map(c => `<td>${c}</td>`).join("") + "</tr>").join("") + "</tbody>"; };
  let DATA = null, LIVE = null, current = "live";

  document.querySelectorAll(".tab").forEach(b => b.addEventListener("click", () => {
    current = b.dataset.view;
    document.querySelectorAll(".tab").forEach(x => x.setAttribute("aria-selected", x === b));
    document.querySelectorAll(".view").forEach(v => v.hidden = v.id !== "view-" + current);
    drawCharts();
    try { history.replaceState(null, "", "#" + current); } catch (e) { /* ignore */ }
  }));
  const h = location.hash.slice(1);
  if (h) { const b = document.querySelector(`.tab[data-view="${h}"]`); if (b) setTimeout(() => b.click(), 0); }

  $("themeBtn").addEventListener("click", () => {
    const t = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    document.documentElement.dataset.theme = t;
    try { localStorage.setItem("genesis-theme", t); } catch (e) { /* ignore */ }
    document.querySelector('meta[name="theme-color"]').content = t === "light" ? "#ffffff" : "#0e1117";
    drawCharts();
  });

  function renderStatic(d) {
    const k = d.kpi;
    $("bannerText").textContent = ` The model beat the baseline in ${k.months_better} of ${k.n_months} months of 2026, but hypothetical profit was about zero in ${k.last3_months[0]} to ${k.last3_months[2]} (${usd(k.pnl_last3)}). The real-price monitor below is the test that matters now.`;
    $("kpis").innerHTML = [
      ["Accuracy at window open", pct(k.acc_k0_model), `baseline ${pct(k.acc_k0_ref)} · 2026`, true],
      ["Months better than baseline", `${k.months_better} / ${k.n_months}`, "2026 test year", true],
      ["Hypothetical profit, 2026", usd(k.pnl_total), `${k.trades.toLocaleString()} trades · ${cents(k.pnl_per_trade)} each`, k.pnl_total > 0],
      ["Last 3 months", usd(k.pnl_last3), k.last3_months.join(", "), k.pnl_last3 > 0],
    ].map(([l, v, s, good]) => `<div class="panel tile"><div class="label">${l}</div><div class="value num ${good ? "" : "down-t"}">${v}</div><div class="sub">${s}</div></div>`).join("");
    const mo = d.monthly;
    table($("monthlyTable"), ["Month", "Profit", "Trades", "Per trade", "Acc. at open (model / base)"],
      mo.map(m => [m.month, usd(m.hyp_pnl_usd, 2), m.paper_trades, cents(m.hyp_pnl_per_trade), `${pct(m.acc_k0_model)} / ${pct(m.acc_k0_ref)}`]));
    const ex = d.exits.filter(e => e.min_edge === 0).sort((a, b) => b.pnl_2026 - a.pnl_2026);
    table($("exitTable"), ["Exit rule", "2026 profit", "2026 win rate", "Jul–Dec 2025 profit"], ex.map(e => [ruleName(e.rule), usd(e.pnl_2026), pct(e.win_2026), usd(e.pnl_dev)]));
    const nm = n => n === d.model ? "<b>Genesis model</b>" : ({baseline_rw: "Raw random walk", baseline_cal: "Calibrated baseline", baseline_cal2: "Reference baseline"}[n] || n);
    table($("holdoutTable"), ["Model", "Log loss", "Brier", "Acc min 0", "min 5", "min 10"],
      d.holdout_table.map(r => [nm(r.model), r.log_loss.toFixed(4), r.brier.toFixed(4), pct(r.acc_k0), pct(r.acc_k5), pct(r.acc_k10)]));
    $("lbDesc").textContent = `${k.n_configs} configurations tested (logistic regression, gradient-boosted trees, ensembles). ${k.configs_beating_ref} beat the reference baseline with 95% confidence.`;
    table($("lbTable"), ["Configuration", "Type", "Log loss", "Gain ×1000", "Folds won"],
      d.leaderboard.map(r => [r.name === d.model ? `<b>${r.name}</b> (selected)` : r.name, r.family, r.log_loss.toFixed(5), r.gain == null ? "–" : (r.gain * 1000).toFixed(2), `${r.folds}/6`]));
    const fu = d.followups || [];
    $("learnInfo").innerHTML = `<p><b>1. Score every window on real prices.</b> Every 15 minutes a GitHub job compares the model's probability with Kalshi's actual bid/ask and the official result, and logs the news mood at the time.</p>
      <p><b>2. Retrain weekly, mistakes included.</b> A refit model replaces the current one only if it isn't worse on recent windows neither model has seen.</p>
      <p><b>3. Fix over- or under-confidence.</b> If live calls run too hot or too cold, a two-number correction is learned from older live windows and kept only if it improves newer ones.</p>
      <p><b>4. Kill switch.</b> If the model falls behind the simple baseline on recent unseen windows, signals switch off.</p>
      ${fu.length ? `<p style="margin:0"><b>Experiments that didn't help:</b> ${fu.map(f => `${f.label} (log-loss gain ${(f.gain * 1000).toFixed(2)} vs ${(f.base_gain * 1000).toFixed(2)} for the current model)`).join("; ")}.</p>` : ""}`;
    $("foot").textContent = `Data built ${d.generated} · research and paper testing only · not financial advice`;
  }

  function drawCharts() {
    const C = window.MiniCharts;
    if (!C) return;
    if (current === "track" && DATA) {
      const mo = DATA.monthly;
      C.bars($("monthly"), {labels: mo.map(m => m.month.slice(2)), values: mo.map(m => m.hyp_pnl_usd), title: "Profit per month ($)", fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(v).toFixed(0),
        tip: i => `<b>20${mo[i].month.slice(2)}</b><br>${usd(mo[i].hyp_pnl_usd, 2)}<br>${mo[i].paper_trades} trades · ${cents(mo[i].hyp_pnl_per_trade)} each`});
      C.lines($("cumulative"), {labels: DATA.cumulative.dates, series: [{name: "Cumulative", values: DATA.cumulative.pnl, color: css("--pos")}],
        title: "Cumulative profit ($)", fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(Math.round(v)), xfmt: l => l.slice(0, 7), maxXTicks: 5, legend: false});
      C.lines($("acc"), {labels: mo.map(m => m.month), series: [
        {name: "Model", values: mo.map(m => m.acc_k0_model * 100), color: css("--s1"), markers: true},
        {name: "Baseline", values: mo.map(m => m.acc_k0_ref * 100), color: css("--s2"), markers: true, marker: "diamond"}], fmt: v => v.toFixed(1) + "%", xfmt: l => l.slice(2), maxXTicks: 12});
      const ex = DATA.exits.filter(e => e.min_edge === 0).sort((a, b) => b.pnl_2026 - a.pnl_2026);
      C.hbars($("exits"), {labels: ex.map(e => ruleName(e.rule)), values: ex.map(e => e.pnl_2026), title: "2026 profit by exit rule ($)", fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(Math.round(v)),
        tip: i => `<b>${ruleName(ex[i].rule)}</b><br>2026: ${usd(ex[i].pnl_2026)} · win rate ${pct(ex[i].win_2026)}<br>Jul–Dec 2025: ${usd(ex[i].pnl_dev)}`});
      drawLiveDaily();
    }
    if (current === "model" && DATA) {
      const rm = DATA.reliability[DATA.model], rb = DATA.reliability[DATA.reference];
      C.calibration($("calib"), {xLabel: "predicted chance of UP", yLabel: "actually went UP", series: [
        {name: "Model", color: css("--s1"), pts: rm.pred.map((p, i) => [p * 100, rm.obs[i] * 100])},
        {name: "Baseline", color: css("--s2"), marker: "diamond", pts: rb.pred.map((p, i) => [p * 100, rb.obs[i] * 100])}]});
    }
  }
  function drawLiveDaily() {
    const host = $("liveDaily");
    if (!LIVE || !LIVE.daily || !LIVE.daily.length) { $("liveCum").innerHTML = ""; host.innerHTML = '<p class="desc" style="padding:10px">The monitor hasn\'t posted real-price results yet. It runs every 15 minutes on GitHub.</p>'; return; }
    const d = LIVE.daily;
    let run = 0; const cum = d.map(x => (run += (x.edge2 || 0)));
    window.MiniCharts.lines($("liveCum"), {labels: d.map(x => x.date), series: [{name: "Cumulative", values: cum, color: css("--pos")}],
      title: "Cumulative paper P&L on real Kalshi prices ($)", fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(v).toFixed(0), xfmt: l => l.slice(5), maxXTicks: 6, legend: false});
    window.MiniCharts.bars(host, {labels: d.map(x => x.date.slice(5)), values: d.map(x => x.edge2 || 0), title: "Paper P&L per day on real Kalshi asks ($, 1 contract per trade)",
      fmt: v => (v < 0 ? "−" : "") + "$" + Math.abs(v).toFixed(2), tip: i => `<b>${d[i].date}</b><br>${usd(d[i].edge2 || 0, 2)} · ${d[i].windows} windows scored`});
  }

  fetch("data.json", {cache: "no-store"}).then(r => r.json()).then(d => { DATA = d; renderStatic(d); drawCharts(); }).catch(e => console.warn("data.json", e));
  let rt; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(drawCharts, 150); });

  window.GenesisApp = {
    liveDaily(js) { LIVE = js; if (current === "track") drawLiveDaily(); },
    modelInfo(m) {
      const cal = m.live_calibration;
      $("modelInfo").innerHTML = `<p><b>${m.name}</b>: ${m.kind === "hgb" ? `${m.trees.length} gradient-boosted trees` : "logistic regression"}, ${m.features.length} inputs, trained on Bitstamp candles from ${m.train_start.slice(0, 10)} to ${m.train_end.slice(0, 10)}.</p>
        <p>It runs entirely in your browser and gives the same answer as the Python research code (checked by an automated test).</p>
        <p style="margin:0">Live confidence correction: ${cal ? (cal.adopted ? `<b>active</b> (learned from ${cal.n_fit} live windows; improved later windows by ${(cal.gain * 1000).toFixed(2)}×10⁻³)` : "tested, <b>not adopted</b> (it didn't improve later windows)") : "waiting for enough live history"}.</p>`;
    },
  };
})();
