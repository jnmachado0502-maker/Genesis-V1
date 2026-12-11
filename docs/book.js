// Genesis trading desk - live order book with indicators.
// Crypto depth: Kraken public WebSocket v2 "book" channel (up to 1000 levels, no key); fallback: Coinbase public
// REST level-2 snapshot every 2 s. Stocks: top of book only (Alpaca's free IEX feed has no depth).
// Read-only market data - nothing here places orders.
(function () {
  "use strict";
  const $ = id => document.getElementById(id);
  const DEPTH = 1000, HIST_MS = 2 * 3600 * 1000, CHECK_H = 30000;
  const B = {sym: null, asset: null, venue: "", bids: new Map(), asks: new Map(), ws: null, poll: null, last: 0, status: "idle",
    hist: [], dirty: false, group: 1, rows: 14, walls: [], topOnly: false, onWalls: null};

  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const dp = v => (v >= 10 ? 2 : v >= 1 ? 3 : v >= 0.01 ? 5 : 7);
  const fmtP = v => (v == null || !isFinite(v) ? "—" : v.toLocaleString("en-US", {minimumFractionDigits: dp(v), maximumFractionDigits: dp(v)}));
  const fmtUsd = v => (v == null || !isFinite(v) ? "—" : v >= 1e6 ? "$" + (v / 1e6).toFixed(2) + "M" : v >= 1e3 ? "$" + (v / 1e3).toFixed(1) + "k" : "$" + v.toFixed(0));
  const fmtQ = v => (v >= 1000 ? v.toLocaleString("en-US", {maximumFractionDigits: 0}) : v >= 1 ? v.toFixed(3) : v.toPrecision(3));
  const cls = v => (v > 0 ? "pos" : v < 0 ? "neg" : "mut");

  // ------------------------------------------------------------------ feeds
  function stop() {
    if (B.ws) { const w = B.ws; B.ws = null; try { w.close(); } catch (e) { /* closed */ } }
    if (B.poll) clearInterval(B.poll); B.poll = null;
    clearTimeout(B.resync);
  }
  function setStatus(s) { B.status = s; const el = $("bookStatus"); if (el) el.textContent = s; }
  function reset(sym, asset) { B.sym = sym; B.asset = asset; B.bids = new Map(); B.asks = new Map(); B.hist = []; B.walls = []; B.last = 0; B.topOnly = asset === "stocks"; }

  function connect(sym, asset) {
    stop(); reset(sym, asset);
    if (asset === "stocks") { B.venue = "IEX top of book (Alpaca)"; setStatus("waiting for quote…"); render(true); return; }
    kraken(sym);
  }
  function kraken(sym) {
    B.venue = "Kraken"; setStatus("connecting to Kraken…");
    let ws;
    try { ws = new WebSocket("wss://ws.kraken.com/v2"); } catch (e) { return coinbase(sym, "websocket blocked"); }
    B.ws = ws;
    const ksym = sym.replace("-", "/");
    let gotData = false;
    const fail = setTimeout(() => { if (!gotData && B.ws === ws) { ws.close(); coinbase(sym, "Kraken did not answer"); } }, 8000);
    ws.onopen = () => ws.send(JSON.stringify({method: "subscribe", params: {channel: "book", symbol: [ksym], depth: DEPTH}}));
    ws.onmessage = e => {
      if (B.ws !== ws) return;
      const m = JSON.parse(e.data);
      if (m.method === "subscribe" && m.success === false) { clearTimeout(fail); ws.close(); coinbase(sym, `Kraken: ${m.error || "symbol not listed"}`); return; }
      if (m.channel !== "book" || !m.data) return;
      gotData = true; clearTimeout(fail);
      for (const d of m.data) {
        if (m.type === "snapshot") { B.bids = new Map(); B.asks = new Map(); }
        for (const l of d.bids || []) l.qty > 0 ? B.bids.set(+l.price, +l.qty) : B.bids.delete(+l.price);
        for (const l of d.asks || []) l.qty > 0 ? B.asks.set(+l.price, +l.qty) : B.asks.delete(+l.price);
      }
      trim(); B.last = Date.now(); B.dirty = true;
      setStatus(`live · ${B.venue}`);
    };
    ws.onclose = () => { if (B.ws !== ws) return; B.ws = null; setStatus("reconnecting…"); setTimeout(() => B.sym === sym && !B.ws && !B.poll && kraken(sym), 3000); };
    ws.onerror = () => ws.close();
    // the maintained book can drift from the exchange if a message is missed: resubscribe every 5 minutes
    B.resync = setTimeout(() => { if (B.ws === ws) { ws.close(); } }, 5 * 60 * 1000);
  }
  function coinbase(sym, why) {
    stop(); B.venue = "Coinbase (REST, every 2 s)";
    setStatus(`${why} → using Coinbase`);
    const run = async () => {
      try {
        const r = await fetch(`https://api.exchange.coinbase.com/products/${sym}/book?level=2`);
        if (!r.ok) throw new Error("HTTP " + r.status);
        const js = await r.json();
        B.bids = new Map(js.bids.map(([p, q]) => [+p, +q])); B.asks = new Map(js.asks.map(([p, q]) => [+p, +q]));
        B.last = Date.now(); B.dirty = true; setStatus(`live · ${B.venue} · top 50 levels`);
      } catch (e) { setStatus("order book unavailable: " + e.message); }
    };
    run(); B.poll = setInterval(run, 2000);
  }
  function trim() {   // keep at most DEPTH levels per side (Kraken's documented way to maintain a depth-limited book)
    for (const [side, desc] of [[B.bids, true], [B.asks, false]]) {
      if (side.size <= DEPTH) continue;
      const keys = [...side.keys()].sort((a, b) => (desc ? b - a : a - b));
      for (const k of keys.slice(DEPTH)) side.delete(k);
    }
  }
  // stocks: called by trade.js with Alpaca's latestQuote
  function quote(sym, q) {
    if (B.sym !== sym || !q || !(q.bp > 0) || !(q.ap > 0)) return;
    B.bids = new Map([[q.bp, q.bs || 0]]); B.asks = new Map([[q.ap, q.as || 0]]);
    B.last = Date.now(); B.dirty = true; setStatus(`top of book · ${B.venue}`);
  }

  // ------------------------------------------------------------------ indicators
  function sides() {
    const bids = [...B.bids].sort((a, b) => b[0] - a[0]), asks = [...B.asks].sort((a, b) => a[0] - b[0]);
    return {bids, asks};
  }
  function compute() {
    const {bids, asks} = sides();
    if (!bids.length || !asks.length) return null;
    let [bb, bq] = bids[0], [ba, aq] = asks[0];
    if (bb >= ba) return null;                       // crossed while updating
    const mid = (bb + ba) / 2, spread = ba - bb;
    const micro = (ba * bq + bb * aq) / (bq + aq);  // leans toward the side with LESS size (more likely to be taken next)
    const covB = (mid - bids[bids.length - 1][0]) / mid, covA = (asks[asks.length - 1][0] - mid) / mid, cover = Math.min(covB, covA);
    const band = pct => {
      if (B.topOnly || cover < pct * 0.98) return null;
      let b = 0, a = 0;
      for (const [p, q] of bids) { if (p < mid * (1 - pct)) break; b += p * q; }
      for (const [p, q] of asks) { if (p > mid * (1 + pct)) break; a += p * q; }
      return {b, a, imb: (b - a) / (b + a || 1)};
    };
    const bands = [0.001, 0.005, 0.01].map(p => ({pct: p, ...(band(p) || {})}));
    // walls: single price levels holding >= 5x the median level's dollar size, within the covered range (max 2%)
    let walls = [];
    if (!B.topOnly) {
      const lim = Math.min(0.02, cover);
      const lv = [...bids.filter(([p]) => p >= mid * (1 - lim)).map(([p, q]) => ({side: "bid", p, usd: p * q})),
        ...asks.filter(([p]) => p <= mid * (1 + lim)).map(([p, q]) => ({side: "ask", p, usd: p * q}))];
      const med = lv.map(l => l.usd).sort((x, y) => x - y)[Math.floor(lv.length / 2)] || 0;
      walls = lv.filter(l => med > 0 && l.usd >= 5 * med).map(l => ({...l, x: l.usd / med, dist: (l.p - mid) / mid}))
        .sort((x, y) => y.usd - x.usd);
      walls = [...walls.filter(w => w.side === "bid").slice(0, 3), ...walls.filter(w => w.side === "ask").slice(0, 3)];
    }
    return {bids, asks, bb, ba, bq, aq, mid, spread, spreadBps: spread / mid * 1e4, micro, microBps: (micro - mid) / mid * 1e4,
      l1: (bq - aq) / (bq + aq), bands, cover, walls};
  }
  function sample(X) {   // 1-second history for the pressure chart and the live predictive check
    const now = Date.now(), h = B.hist;
    if (h.length && now - h[h.length - 1].t < 1000) return;
    const k = X.bands[1].imb != null ? X.bands[1].imb : X.bands[0].imb != null ? X.bands[0].imb : X.l1;
    h.push({t: now, mid: X.mid, imb: k, l1: X.l1});
    while (h.length && now - h[0].t > HIST_MS) h.shift();
  }
  function liveCheck() {
    // non-overlapping 30-second samples: imbalance at t vs the mid-price move over the next 30 s
    const h = B.hist, pts = [];
    let next = h.length ? h[0].t : 0, j = 0;
    for (let i = 0; i < h.length; i++) {
      if (h[i].t < next) continue;
      while (j < h.length && h[j].t < h[i].t + CHECK_H) j++;
      if (j >= h.length) break;
      pts.push([h[i].imb, Math.log(h[j].mid / h[i].mid)]);
      next = h[i].t + CHECK_H;
    }
    const n = pts.length;
    if (n < 10) return {n};
    const mx = pts.reduce((a, p) => a + p[0], 0) / n, my = pts.reduce((a, p) => a + p[1], 0) / n;
    let sxy = 0, sxx = 0, syy = 0;
    for (const [x, y] of pts) { sxy += (x - mx) * (y - my); sxx += (x - mx) ** 2; syy += (y - my) ** 2; }
    const r = sxx && syy ? sxy / Math.sqrt(sxx * syy) : 0;
    const dir = pts.filter(([x, y]) => Math.abs(x) > 0.1 && y !== 0);
    const hit = dir.length ? dir.filter(([x, y]) => Math.sign(x) === Math.sign(y)).length / dir.length : null;
    const absMove = pts.reduce((a, p) => a + Math.abs(p[1]), 0) / n * 1e4;
    return {n, r, se: 1 / Math.sqrt(n), hit, nDir: dir.length, absMove};
  }

  // ------------------------------------------------------------------ rendering
  function groupStep(mid) {
    const raw = mid * 1e-4 * B.group, p = Math.pow(10, Math.floor(Math.log10(raw)));
    return [1, 2, 2.5, 5, 10].map(m => m * p).find(s => s >= raw * 0.999) || raw;
  }
  function grouped(levels, step, side) {
    const out = new Map();
    for (const [p, q] of levels) {
      const k = side === "bid" ? Math.floor(p / step + 1e-9) * step : Math.ceil(p / step - 1e-9) * step;
      out.set(k, (out.get(k) || 0) + q);
    }
    return [...out];
  }
  function ladder(X) {
    const step = B.topOnly ? 0 : groupStep(X.mid);
    const g = (lv, side) => (B.topOnly ? lv : grouped(lv, step, side)).slice(0, B.rows);
    const bids = g(X.bids, "bid"), asks = g(X.asks, "ask");
    const maxUsd = Math.max(...bids.map(([p, q]) => p * q), ...asks.map(([p, q]) => p * q), 1);
    const wallSet = new Set(X.walls.map(w => w.side + Math.round((B.topOnly ? w.p : (w.side === "bid" ? Math.floor(w.p / step + 1e-9) : Math.ceil(w.p / step - 1e-9)) * step) * 1e8)));
    let cum = 0;
    const row = (p, q, side) => {
      cum += p * q;
      const w = Math.min(100, p * q / maxUsd * 100), isWall = wallSet.has(side + Math.round(p * 1e8));
      return `<tr class="${side}${isWall ? " wall" : ""}"><td class="num px">${fmtP(p)}</td><td class="num">${fmtQ(q)}</td><td class="num">${fmtUsd(p * q)}</td><td class="num mut">${fmtUsd(cum)}</td>` +
        `<td class="barc"><i style="width:${w.toFixed(1)}%"></i></td></tr>`;
    };
    cum = 0; const askRows = asks.map(([p, q]) => row(p, q, "ask")).reverse().join("");
    cum = 0; const bidRows = bids.map(([p, q]) => row(p, q, "bid")).join("");
    $("bookLadder").innerHTML = `<thead><tr><th>price</th><th>size</th><th>$ at level</th><th>cumulative</th><th></th></tr></thead><tbody>${askRows}` +
      `<tr class="spread"><td colspan="5">mid ${fmtP(X.mid)} · spread ${X.spread.toFixed(dp(X.mid))} (${X.spreadBps.toFixed(2)} bps)${B.topOnly ? "" : ` · grouped by ${fmtP(step)}`}</td></tr>${bidRows}</tbody>`;
  }
  function meter(imb) {
    if (imb == null) return `<span class="mut">beyond the visible book</span>`;
    const w = Math.abs(imb) * 50;
    return `<span class="meter"><i class="${imb >= 0 ? "b" : "a"}" style="${imb >= 0 ? "left:50%" : `left:${50 - w}%`};width:${w}%"></i></span> <span class="num ${cls(imb)}">${imb >= 0 ? "+" : ""}${(imb * 100).toFixed(0)}%</span>`;
  }
  function indicators(X) {
    const lc = liveCheck();
    const st = (l, v, t) => `<div class="stat" title="${esc(t || "")}"><div class="l">${l}</div><div class="v num">${v}</div></div>`;
    let html = `<div class="stats">` +
      st("mid", fmtP(X.mid)) +
      st("spread", `${X.spread.toFixed(dp(X.mid))} · ${X.spreadBps.toFixed(2)} bps`) +
      st("microprice", `${fmtP(X.micro)} <span class="${cls(X.microBps)}">${X.microBps >= 0 ? "+" : ""}${X.microBps.toFixed(2)} bps</span>`, "Mid weighted toward the thinner side of the best bid/ask") +
      st("best bid / ask size", `${fmtQ(X.bq)} / ${fmtQ(X.aq)}`) + `</div>`;
    html += `<table class="imb"><tbody>` +
      `<tr><td>top of book</td><td>${meter(X.l1)}</td></tr>` +
      (B.topOnly ? [] : X.bands).map(b => `<tr><td>within ±${(b.pct * 100).toFixed(1)}%</td><td>${meter(b.imb)}</td><td class="num mut">${b.b != null ? fmtUsd(b.b) + " bid · " + fmtUsd(b.a) + " ask" : ""}</td></tr>`).join("") +
      `</tbody></table><p class="note">Imbalance = (bid $ − ask $) / total, + means more resting bids. ${B.topOnly ? "Depth is not available on the free IEX feed." : `Visible book covers ±${(X.cover * 100).toFixed(2)}% around the mid.`}</p>`;
    if (!B.topOnly) {
      html += `<h3>Walls <span class="mut">(single levels ≥ 5× the median level, within 2%)</span></h3>` +
        (X.walls.length ? `<table><tbody>${X.walls.map(w => `<tr><td class="${w.side === "bid" ? "pos" : "neg"}">${w.side === "bid" ? "bid wall" : "ask wall"}</td><td class="num">${fmtP(w.p)}</td><td class="num">${(w.dist * 100).toFixed(2)}%</td><td class="num">${fmtUsd(w.usd)}</td><td class="num mut">${w.x.toFixed(0)}×</td></tr>`).join("")}</tbody></table>` : `<p class="mut">none right now</p>`) +
        `<p class="note">Walls can be cancelled in milliseconds (spoofing), so treat them as information, not support.</p>`;
      html += `<h3>Depth (cumulative $, ±${(Math.min(X.cover, 0.01) * 100).toFixed(2)}%)</h3>${depthSvg(X)}`;
    }
    html += `<h3>Book pressure, last 15 min</h3>${sparkSvg()}`;
    html += `<div class="check"><b>Does imbalance predict the next 30 s here?</b> `;
    if (lc.n < 10) html += `<span class="mut">collecting… ${lc.n}/10 non-overlapping 30-s samples (keep this tab open; up to 2 h are kept).</span>`;
    else {
      const sig = Math.abs(lc.r) > 2 * lc.se;
      html += `correlation <b class="num">${lc.r.toFixed(2)}</b> (±${(2 * lc.se).toFixed(2)} noise band, n = ${lc.n})` +
        (lc.hit != null ? ` · when |imbalance| &gt; 10%, the next move went that way <b class="num">${(lc.hit * 100).toFixed(0)}%</b> of ${lc.nDir}` : "") +
        ` · typical 30-s move ${lc.absMove.toFixed(1)} bps. ` +
        (sig ? `<span class="${lc.r > 0 ? "pos" : "neg"}">Outside the noise band in this session${lc.r < 0 ? " (opposite direction)" : ""}.</span> Even so, a move this size is usually smaller than a round-trip cost.`
          : `<span class="mut">Not distinguishable from noise in this session.</span>`);
    }
    html += `</div>`;
    $("bookInd").innerHTML = html;
  }
  function depthSvg(X) {
    const W = boxW(), H = 150, lim = Math.min(X.cover, 0.01), lo = X.mid * (1 - lim), hi = X.mid * (1 + lim);
    const cb = [], ca = []; let s = 0;
    for (const [p, q] of X.bids) { if (p < lo) break; s += p * q; cb.push([p, s]); }
    s = 0; for (const [p, q] of X.asks) { if (p > hi) break; s += p * q; ca.push([p, s]); }
    const ymax = Math.max(1, cb.length ? cb[cb.length - 1][1] : 0, ca.length ? ca[ca.length - 1][1] : 0);
    const xs = p => 4 + (p - lo) / (hi - lo) * (W - 8), ys = v => H - 18 - v / ymax * (H - 30);
    const step = (pts, fromX) => { let d = `M${fromX},${ys(0)}`, py = ys(0); for (const [p, v] of pts) { d += `L${xs(p)},${py}L${xs(p)},${ys(v)}`; py = ys(v); } return d; };
    const db = step(cb, xs(X.mid)), da = step(ca, xs(X.mid));
    const lastB = cb.length ? xs(cb[cb.length - 1][0]) : xs(X.mid), lastA = ca.length ? xs(ca[ca.length - 1][0]) : xs(X.mid);
    return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" class="depth" role="img" aria-label="depth chart">` +
      `<path d="${db}L${lastB},${ys(0)}Z" fill="var(--up)" opacity=".18"/><path d="${db}" fill="none" stroke="var(--up)" stroke-width="2"/>` +
      `<path d="${da}L${lastA},${ys(0)}Z" fill="var(--down)" opacity=".18"/><path d="${da}" fill="none" stroke="var(--down)" stroke-width="2"/>` +
      `<line x1="${xs(X.mid)}" x2="${xs(X.mid)}" y1="6" y2="${H - 18}" stroke="var(--ink3)" stroke-dasharray="3 3"/>` +
      `<text x="4" y="${H - 4}">${fmtP(lo)}</text><text x="${W / 2}" y="${H - 4}" text-anchor="middle">${fmtP(X.mid)}</text><text x="${W - 4}" y="${H - 4}" text-anchor="end">${fmtP(hi)}</text>` +
      `<text x="4" y="14">${fmtUsd(ymax)}</text></svg>`;
  }
  function boxW() { const el = $("bookInd"); return Math.max(260, Math.round((el && el.clientWidth) || 420)); }
  function sparkSvg() {
    const now = Date.now(), h = B.hist.filter(x => now - x.t <= 15 * 60000);
    const W = boxW(), H = 70;
    if (h.length < 2) return `<p class="mut">collecting…</p>`;
    const t0 = h[0].t, xs = t => 4 + (t - t0) / Math.max(1, now - t0) * (W - 8), ys = v => H / 2 - v * (H / 2 - 6);
    let d = ""; for (const x of h) d += (d ? "L" : "M") + xs(x.t).toFixed(1) + "," + ys(x.imb).toFixed(1);
    const area = d + `L${xs(h[h.length - 1].t)},${H / 2}L${xs(h[0].t)},${H / 2}Z`;
    const id = "bk" + Math.random().toString(36).slice(2, 7);
    return `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" class="depth" role="img" aria-label="book pressure history"><defs>` +
      `<clipPath id="${id}u"><rect x="0" y="0" width="${W}" height="${H / 2}"/></clipPath><clipPath id="${id}d"><rect x="0" y="${H / 2}" width="${W}" height="${H / 2}"/></clipPath></defs>` +
      `<path d="${area}" fill="var(--up)" opacity=".2" clip-path="url(#${id}u)"/><path d="${area}" fill="var(--down)" opacity=".2" clip-path="url(#${id}d)"/>` +
      `<path d="${d}" fill="none" stroke="var(--ink2)" stroke-width="1.4"/><line x1="0" x2="${W}" y1="${H / 2}" y2="${H / 2}" stroke="var(--axis)"/>` +
      `<text x="4" y="11">more bids</text><text x="4" y="${H - 3}">more asks</text></svg>`;
  }
  function render(force) {
    if (!$("bookLadder")) return;
    if (!force && !B.dirty) return;
    B.dirty = false;
    const X = compute();
    if (!X) { $("bookLadder").innerHTML = `<tbody><tr><td class="mut">${esc(B.status)}</td></tr></tbody>`; $("bookInd").innerHTML = ""; return; }
    sample(X); ladder(X); indicators(X);
    if (B.onWalls) B.onWalls(X.walls);
    const age = (Date.now() - B.last) / 1000;
    if (age > 15 && !B.topOnly) setStatus(`stale (${age.toFixed(0)} s) · ${B.venue}`);
  }
  setInterval(() => render(false), 300);
  setInterval(() => { if (B.last) B.dirty = true; }, 1000);   // keep sampling the pressure history even when quiet

  window.GenesisBook = {connect, stop, quote, B, compute, liveCheck, render,
    setGroup(g) { B.group = g; B.dirty = true; render(true); }, setRows(n) { B.rows = n; B.dirty = true; render(true); }};
})();
