// Genesis day-trading desk: watchlist, live chart, paper trading and an out-of-sample rule scanner.
// PAPER ONLY - this file contains no order routing of any kind. Data: Coinbase public market data (crypto) and,
// with the user's own key, Alpaca's free IEX feed (stocks).
(function () {
  "use strict";
  const $ = id => document.getElementById(id);
  const MIN = 60000, DAY = 86400000;
  const store = {
    get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
    set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* storage unavailable */ } },
    del(k) { try { localStorage.removeItem(k); } catch (e) { /* ignore */ } },
  };
  const DEFAULTS = {
    crypto: ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "DOGE-USD", "ADA-USD", "AVAX-USD", "LINK-USD", "LTC-USD", "BCH-USD", "DOT-USD", "SUI-USD"],
    stocks: ["SPY", "QQQ", "AAPL", "MSFT", "NVDA", "TSLA", "AMD", "META", "AMZN", "GOOGL", "PLTR", "COIN"],
  };
  const COST_DEFAULT = {crypto: 10, stocks: 2};   // bps per side
  // crypto: Coinbase serves 1m/5m/15m/1h/6h/1d candles; other timeframes are built by aggregating a finer one
  const CB_BASE = {1: 1, 3: 1, 5: 5, 15: 15, 30: 15, 60: 60, 240: 60, 1440: 1440};
  const CHART_DEFAULT = {tf: 1, style: "candles", count: 120, log: false,
    show: {ema: true, vwap: false, bb: false, ma: false, levels: false, rejections: false, rsi: true, vol: true, book: false}};
  const S = {
    asset: store.get("trade-asset", "crypto"), lists: store.get("trade-lists", DEFAULTS), sel: null, tf: 1,
    px: {}, chg: {}, raw: [], live: false, cs: Object.assign({}, CHART_DEFAULT, store.get("trade-chart", {})), ws: null, poll: null, scan: [], sortK: "oosBps", sortDir: -1, dirty: false,
    acct: store.get("trade-paper", null) || freshAcct(),
  };
  function freshAcct() { return {cash: 100000, start: 100000, pos: {}, journal: []}; }

  // ------------------------------------------------------------------ helpers
  const dp = v => (v >= 1000 ? 2 : v >= 10 ? 2 : v >= 1 ? 3 : v >= 0.01 ? 5 : 7);
  const fmtP = v => (v == null || !isFinite(v) ? "—" : v.toLocaleString("en-US", {minimumFractionDigits: dp(v), maximumFractionDigits: dp(v)}));
  const fmtPct = (v, d = 2) => (v == null || !isFinite(v) ? "—" : (v >= 0 ? "+" : "") + (100 * v).toFixed(d) + "%");
  const fmtUsd = v => (v == null || !isFinite(v) ? "—" : (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2}));
  const cls = v => (v > 0 ? "pos" : v < 0 ? "neg" : "mut");
  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  function toast(msg, ms = 4000) { const t = $("toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => (t.hidden = true), ms); }
  async function getJSON(url, opt = {}, timeout = 12000) {
    const ac = new AbortController(), h = setTimeout(() => ac.abort(), timeout);
    try {
      const r = await fetch(url, {...opt, signal: ac.signal});
      if (!r.ok) throw new Error(`HTTP ${r.status}${r.status === 403 || r.status === 401 ? " (check the API key)" : r.status === 429 ? " (rate limited)" : ""}`);
      return await r.json();
    } finally { clearTimeout(h); }
  }
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  async function pool(items, n, fn) {
    const out = new Array(items.length); let i = 0;
    await Promise.all(Array.from({length: Math.min(n, items.length)}, async () => { while (i < items.length) { const k = i++; out[k] = await fn(items[k], k); } }));
    return out;
  }

  // ------------------------------------------------------------------ data providers
  const CB = "https://api.exchange.coinbase.com";
  const crypto = {
    label: "Coinbase public market data",
    async bars(sym, gMin, n) {             // newest n bars of gMin minutes, oldest first
      const g = gMin * 60, out = new Map();
      let end = Math.floor(Date.now() / (g * 1000)) * g * 1000 + g * 1000;
      while (out.size < n) {
        const k = Math.min(300, n - out.size), start = end - k * g * 1000;
        const js = await getJSON(`${CB}/products/${sym}/candles?granularity=${g}&start=${new Date(start).toISOString()}&end=${new Date(end).toISOString()}`);
        if (!Array.isArray(js) || !js.length) break;
        for (const [t, l, h, o, c, v] of js) out.set(t * 1000, {t: t * 1000, o, h, l, c, v});
        end = start;
        if (out.size < n) await sleep(120);   // stay well under the public rate limit
      }
      return [...out.values()].sort((a, b) => a.t - b.t);
    },
    async quotes(list) {
      await pool(list, 3, async s => {
        try { const st = await getJSON(`${CB}/products/${s}/stats`); S.px[s] = S.px[s] || +st.last; S.chg[s] = +st.last / +st.open - 1; }
        catch (e) { /* one symbol failing must not stop the rest */ }
      });
    },
    live(list) {
      stopLive();
      let ws;
      try { ws = new WebSocket("wss://ws-feed.exchange.coinbase.com"); } catch (e) { setFeed(false, "websocket blocked"); return; }
      S.ws = ws;
      ws.onopen = () => ws.send(JSON.stringify({type: "subscribe", product_ids: list, channels: ["ticker"]}));
      ws.onmessage = e => {
        const m = JSON.parse(e.data);
        if (S.ws !== ws || m.type !== "ticker") return;
        const p = +m.price;
        S.px[m.product_id] = p;
        if (m.open_24h) S.chg[m.product_id] = p / +m.open_24h - 1;
        setFeed(true, "Coinbase live");
        if (m.product_id === S.sel) onTick(p, Date.parse(m.time) || Date.now(), +m.last_size || 0);
        S.dirty = true;
      };
      ws.onclose = () => { if (S.ws !== ws) return; setFeed(false, "reconnecting…"); setTimeout(() => S.ws === ws && S.asset === "crypto" && crypto.live(curList()), 3000); };
      ws.onerror = () => ws.close();
    },
    tfMap: {1: 1, 5: 5, 15: 15, 60: 60},
  };

  const AL = "https://data.alpaca.markets";
  const keyHdr = () => { const k = store.get("alpaca-key", null); return k ? {"APCA-API-KEY-ID": k.id, "APCA-API-SECRET-KEY": k.secret} : null; };
  const alpTf = g => (g >= 1440 ? "1Day" : g >= 60 ? `${g / 60}Hour` : `${g}Min`);
  const stocks = {
    label: "Alpaca IEX feed (your key)",
    async barsMulti(list, gMin, startMs) {
      const h = keyHdr(); if (!h) throw new Error("no Alpaca key");
      const out = {}; let tok = null, guard = 0;
      do {
        const q = new URLSearchParams({symbols: list.join(","), timeframe: alpTf(gMin), start: new Date(startMs).toISOString(), limit: "10000", feed: "iex", adjustment: "split"});
        if (tok) q.set("page_token", tok);
        const js = await getJSON(`${AL}/v2/stocks/bars?${q}`, {headers: h});
        for (const [s, arr] of Object.entries(js.bars || {})) (out[s] = out[s] || []).push(...arr.map(b => ({t: Date.parse(b.t), o: b.o, h: b.h, l: b.l, c: b.c, v: b.v})));
        tok = js.next_page_token;
      } while (tok && ++guard < 50);
      return out;
    },
    async bars(sym, gMin, n) {
      const span = n * gMin * MIN * (gMin >= 1440 ? 1.6 : gMin >= 60 ? 4 : 5);   // markets are closed much of the time: ask for extra calendar time
      const r = await stocks.barsMulti([sym], gMin, Date.now() - span);
      return (r[sym] || []).slice(-n);
    },
    async quotes(list) {
      const h = keyHdr(); if (!h) return;
      const js = await getJSON(`${AL}/v2/stocks/snapshots?symbols=${list.join(",")}&feed=iex`, {headers: h});
      for (const [s, v] of Object.entries(js || {})) {
        if (!v) continue;
        const p = v.latestTrade ? v.latestTrade.p : v.dailyBar ? v.dailyBar.c : null;
        if (p) S.px[s] = p;
        if (p && v.prevDailyBar) S.chg[s] = p / v.prevDailyBar.c - 1;
        if (s === S.sel && v.latestTrade) onTick(v.latestTrade.p, Date.parse(v.latestTrade.t), 0);
        if (s === S.sel && v.latestQuote && window.GenesisBook) window.GenesisBook.quote(s, v.latestQuote);
      }
    },
    live(list) {
      stopLive();
      if (!keyHdr()) { setFeed(false, "add an Alpaca key"); return; }
      const run = async () => {
        try { await stocks.quotes(list); setFeed(true, "Alpaca IEX · 5 s poll"); S.dirty = true; }
        catch (e) { setFeed(false, e.message); }
      };
      run(); S.poll = setInterval(run, 5000);
    },
  };
  const P = () => (S.asset === "crypto" ? crypto : stocks);
  const curList = () => S.lists[S.asset] || DEFAULTS[S.asset];
  function stopLive() { if (S.ws) { const w = S.ws; S.ws = null; try { w.close(); } catch (e) { /* closed */ } } if (S.poll) clearInterval(S.poll); S.poll = null; }
  function setFeed(ok, txt) { S.live = ok; $("feed").innerHTML = `<span class="dot ${ok ? "live" : ""}"></span>${esc(txt)}`; }

  // ------------------------------------------------------------------ indicators (causal: value at i uses bars <= i)
  function ema(x, n) { const k = 2 / (n + 1), out = new Array(x.length); let e = x[0]; for (let i = 0; i < x.length; i++) { e = i ? x[i] * k + e * (1 - k) : x[0]; out[i] = e; } return out; }
  function rsi(c, n = 14) {
    const out = new Array(c.length).fill(null); let g = 0, l = 0;
    for (let i = 1; i < c.length; i++) {
      const d = c[i] - c[i - 1], up = Math.max(d, 0), dn = Math.max(-d, 0);
      if (i <= n) { g += up / n; l += dn / n; if (i === n) out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l); continue; }
      g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n; out[i] = l === 0 ? 100 : 100 - 100 / (1 + g / l);
    }
    return out;
  }
  function atr(B, n = 14) {
    const out = new Array(B.length).fill(null); let a = null;
    for (let i = 1; i < B.length; i++) {
      const tr = Math.max(B[i].h - B[i].l, Math.abs(B[i].h - B[i - 1].c), Math.abs(B[i].l - B[i - 1].c));
      a = a === null ? tr : (a * (n - 1) + tr) / n; if (i >= n) out[i] = a;
    }
    return out;
  }
  function vwap(B) {   // session VWAP, reset each UTC day
    const out = new Array(B.length); let pv = 0, vv = 0, day = null;
    for (let i = 0; i < B.length; i++) {
      const d = Math.floor(B[i].t / DAY); if (d !== day) { pv = 0; vv = 0; day = d; }
      const tp = (B[i].h + B[i].l + B[i].c) / 3; pv += tp * B[i].v; vv += B[i].v; out[i] = vv > 0 ? pv / vv : B[i].c;
    }
    return out;
  }

  // ------------------------------------------------------------------ rule replay (scanner)
  const RULES = {
    "EMA 9/21 cross": (i, X) => (X.e9[i] > X.e21[i] && X.e9[i - 1] <= X.e21[i - 1] ? 1 : X.e9[i] < X.e21[i] && X.e9[i - 1] >= X.e21[i - 1] ? -1 : 0),
    "VWAP cross": (i, X) => (X.c[i] > X.vw[i] && X.c[i - 1] <= X.vw[i - 1] ? 1 : X.c[i] < X.vw[i] && X.c[i - 1] >= X.vw[i - 1] ? -1 : 0),
    "RSI 30/70 reversion": (i, X) => (X.r[i] != null && X.r[i - 1] != null ? (X.r[i] < 30 && X.r[i - 1] >= 30 ? 1 : X.r[i] > 70 && X.r[i - 1] <= 70 ? -1 : 0) : 0),
    "1-hour breakout": (i, X) => {
      if (i < 13) return 0; let hh = -Infinity, ll = Infinity;
      for (let j = i - 12; j < i; j++) { hh = Math.max(hh, X.B[j].h); ll = Math.min(ll, X.B[j].l); }
      return X.c[i] > hh ? 1 : X.c[i] < ll ? -1 : 0;
    },
  };
  function replay(B, rule, hold, costBps, longOnly, gMin) {
    const X = {B, c: B.map(b => b.c), vw: vwap(B)}; X.e9 = ema(X.c, 9); X.e21 = ema(X.c, 21); X.r = rsi(X.c, 14);
    const trades = [], maxSpan = (hold + 1) * gMin * MIN * 1.5;
    for (let i = 30; i + hold < B.length; i++) {
      const s = RULES[rule](i, X);
      if (!s || (longOnly && s < 0)) continue;
      const en = B[i + 1], ex = B[i + hold];
      if (ex.t - en.t > maxSpan) continue;                       // never hold across a market close / data gap
      trades.push({i: i + 1, net: s * Math.log(ex.c / en.o) - 2 * costBps / 1e4});   // enter next bar's open, exit after `hold` bars
      i += hold;                                                  // one position at a time
    }
    return trades;
  }
  function summary(tr) {
    const n = tr.length; if (!n) return {n: 0, mean: null, win: null, t: null, sum: 0};
    const x = tr.map(t => t.net), mean = x.reduce((a, b) => a + b, 0) / n;
    const sd = n > 1 ? Math.sqrt(x.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1)) : 0;
    return {n, mean, win: x.filter(v => v > 0).length / n, t: sd > 0 ? mean / (sd / Math.sqrt(n)) : null, sum: x.reduce((a, b) => a + b, 0)};
  }
  function analyse(sym, B, opt) {
    const g = 5, perDay = S.asset === "crypto" ? 288 : 78, c = B.map(b => b.c), last = c[c.length - 1];
    const cut = Math.floor(B.length * 2 / 3);
    const res = {};
    for (const r of Object.keys(RULES)) {
      const tr = replay(B, r, opt.hold, opt.cost, opt.longOnly, g);
      res[r] = {is: summary(tr.filter(t => t.i < cut)), oos: summary(tr.filter(t => t.i >= cut))};
    }
    const ranked = Object.entries(res).filter(([, v]) => v.is.n >= 10).sort((a, b) => b[1].is.mean - a[1].is.mean);
    const [pick, pr] = ranked[0] || Object.entries(res).sort((a, b) => (b[1].is.mean ?? -1) - (a[1].is.mean ?? -1))[0];
    const a = atr(B), e72 = ema(c, 72);
    const volDay = B.slice(-perDay).reduce((s, b) => s + b.v, 0);
    const prevDays = Math.max(1, Math.floor((B.length - perDay) / perDay));
    const volPrev = B.slice(0, B.length - perDay).reduce((s, b) => s + b.v, 0) / prevDays;
    return {
      sym, bars: B.length, last, chg1: B.length > perDay ? last / c[c.length - 1 - perDay] - 1 : null, chgN: last / c[0] - 1,
      atr: a[a.length - 1] / last, rvol: volPrev > 0 ? volDay / volPrev : null, trend: a[a.length - 1] ? (last - e72[e72.length - 1]) / a[a.length - 1] : null,
      pick, isBps: pr.is.mean == null ? null : pr.is.mean * 1e4, isN: pr.is.n, oosBps: pr.oos.mean == null ? null : pr.oos.mean * 1e4,
      oosN: pr.oos.n, oosWin: pr.oos.win, oosT: pr.oos.t, all: res,
    };
  }
  function verdict(r) {
    if (r.isBps == null || r.isBps <= 0) return `<span class="mut">no rule made money even in-sample</span>`;
    if (r.oosN < 30) return `<span class="mut">too few trades (${r.oosN})</span>`;
    if (r.oosBps > 0 && r.oosT > 2) return `<span class="pos">held up on unseen data (t = ${r.oosT.toFixed(1)})</span>`;
    if (r.oosBps > 0) return `<span class="mut">positive, not significant (t = ${r.oosT == null ? "–" : r.oosT.toFixed(1)})</span>`;
    return `<span class="neg">did not hold up</span>`;
  }
  async function runScan() {
    const list = curList(), days = +$("scanDays").value, hold = +$("scanHold").value;
    const opt = {hold, cost: +$("costBps").value || 0, longOnly: $("longOnly").checked};
    $("scanBtn").disabled = true; S.scan = []; renderScan();
    try {
      let barsBy = {};
      if (S.asset === "crypto") {
        let done = 0;
        await pool(list, 2, async s => {
          try { barsBy[s] = await crypto.bars(s, 5, days * 288); } catch (e) { barsBy[s] = null; }
          $("scanStatus").textContent = `downloading ${++done}/${list.length}…`;
        });
      } else {
        if (!keyHdr()) throw new Error("add your Alpaca key first");
        $("scanStatus").textContent = "downloading…";
        barsBy = await stocks.barsMulti(list, 5, Date.now() - days * 1.45 * DAY - 2 * DAY);
      }
      for (const s of list) {
        const B = barsBy[s];
        if (!B || B.length < 200) { S.scan.push({sym: s, error: B ? "not enough history" : "download failed"}); continue; }
        S.scan.push(analyse(s, B, opt));
      }
      const ok = S.scan.filter(r => !r.error && r.oosN > 0 && r.isBps > 0);
      const posN = ok.filter(r => r.oosBps > 0).length, avg = ok.length ? ok.reduce((a, r) => a + r.oosBps * r.oosN, 0) / ok.reduce((a, r) => a + r.oosN, 0) : null;
      const sig = ok.filter(r => r.oosN >= 30 && r.oosBps > 0 && r.oosT > 2).length;
      $("scanFoot").innerHTML = `${S.scan.filter(r => !r.error && !(r.isBps > 0)).length} symbols had no rule that was profitable even on the first two thirds. Of the ${ok.length} where one was, the favourite was positive on unseen data for <b>${posN}</b> and significant (t &gt; 2, ≥ 30 trades) for <b>${sig}</b>. ` +
        `The trade-weighted unseen result is <b class="${cls(avg)}">${avg == null ? "–" : avg.toFixed(1)} bps per trade</b> after ${opt.cost} bps per side. ` +
        `With ${ok.length} symbols × 4 rules, about one symbol in twenty clears t &gt; 2 by luck alone.`;
      $("scanStatus").textContent = `done · ${new Date().toLocaleTimeString()} · ${P().label}`;
    } catch (e) {
      $("scanStatus").textContent = "scan failed: " + e.message;
    } finally { $("scanBtn").disabled = false; renderScan(); }
  }
  function renderScan() {
    const rows = [...S.scan].sort((a, b) => {
      if (a.error || b.error) return a.error ? 1 : -1;
      const x = a[S.sortK], y = b[S.sortK];
      if (S.sortK === "sym") return S.sortDir * String(x).localeCompare(String(y));
      return S.sortDir * ((x ?? -Infinity) - (y ?? -Infinity));
    });
    $("scanB").innerHTML = rows.map(r => r.error ? `<tr><td>${esc(r.sym)}</td><td colspan="11" class="mut">${esc(r.error)}</td></tr>` : `
      <tr data-s="${esc(r.sym)}" style="cursor:pointer">
        <td>${esc(r.sym)}</td><td class="num ${cls(r.chg1)}">${fmtPct(r.chg1)}</td><td class="num ${cls(r.chgN)}">${fmtPct(r.chgN, 1)}</td>
        <td class="num">${(100 * r.atr).toFixed(2)}%</td><td class="num">${r.rvol == null ? "—" : r.rvol.toFixed(2) + "×"}</td>
        <td class="num ${cls(r.trend)}">${r.trend == null ? "—" : (r.trend > 0 ? "+" : "") + r.trend.toFixed(1) + " ATR"}</td>
        <td>${esc(r.pick)}</td><td class="num ${cls(r.isBps)}">${r.isBps == null ? "—" : r.isBps.toFixed(1) + " bps"} <span class="mut">(${r.isN})</span></td>
        <td class="num ${cls(r.oosBps)}"><b>${r.oosBps == null ? "—" : r.oosBps.toFixed(1) + " bps"}</b></td><td class="num">${r.oosN}</td>
        <td class="num">${r.oosWin == null ? "—" : (100 * r.oosWin).toFixed(0) + "%"}</td><td>${verdict(r)}</td></tr>
      <tr class="detail" data-d="${esc(r.sym)}" hidden><td colspan="12"><table><thead><tr><th>rule</th><th>first ⅔ trades</th><th>first ⅔ net/trade</th><th>last ⅓ trades</th><th>last ⅓ net/trade</th><th>last ⅓ win %</th></tr></thead><tbody>
        ${Object.entries(r.all).map(([k, v]) => `<tr><td>${esc(k)}${k === r.pick ? " ★" : ""}</td><td>${v.is.n}</td><td class="${cls(v.is.mean)}">${v.is.mean == null ? "—" : (v.is.mean * 1e4).toFixed(1) + " bps"}</td><td>${v.oos.n}</td><td class="${cls(v.oos.mean)}">${v.oos.mean == null ? "—" : (v.oos.mean * 1e4).toFixed(1) + " bps"}</td><td>${v.oos.win == null ? "—" : (100 * v.oos.win).toFixed(0) + "%"}</td></tr>`).join("")}
      </tbody></table></td></tr>`).join("") || `<tr><td colspan="12" class="mut">Press “Run scan”. Crypto takes about a minute (public rate limits).</td></tr>`;
    $("scanB").querySelectorAll("tr[data-s]").forEach(tr => tr.onclick = () => { const d = $("scanB").querySelector(`tr[data-d="${tr.dataset.s}"]`); d.hidden = !d.hidden; select(tr.dataset.s); });
  }

  // ------------------------------------------------------------------ chart + readout
  let chart = null;
  async function loadChart() {
    const sym = S.sel, g = S.tf, n = g === 1 ? 600 : 400;
    $("symName").textContent = sym; $("symPx").textContent = fmtP(S.px[sym]);
    chart.setDrawKey(`trade-draw-${S.asset}-${sym}`);
    try {
      const base = S.asset === "crypto" ? CB_BASE[g] || g : g;
      const B = await P().bars(sym, base, Math.min(1800, Math.ceil(n * g / base)));
      if (sym !== S.sel || g !== S.tf) return;                  // the user switched while loading
      if (!B.length) throw new Error("no bars returned");
      S.raw = B; S.baseG = base;
      chart.setTf(g); chart.setBars(B);
      readout();
    } catch (e) { toast(`${sym}: ${e.message}`); }
  }
  function onTick(p, t, size) {
    const g = (S.baseG || S.tf) * MIN, B = S.raw; if (!B.length) return;   // ticks go into the fetched (base) bars
    const bt = Math.floor(t / g) * g, last = B[B.length - 1];
    if (bt > last.t) B.push({t: bt, o: p, h: p, l: p, c: p, v: size});
    else if (bt === last.t) { last.c = p; last.h = Math.max(last.h, p); last.l = Math.min(last.l, p); last.v += size; }
  }
  function readout() {
    const B = chart.bars || []; if (B.length < 30) return;          // the bars actually displayed
    const tfl = S.tf >= 1440 ? "1D" : S.tf >= 60 ? S.tf / 60 + "h" : S.tf + "m";
    const c = B.map(b => b.c), last = S.px[S.sel] || c[c.length - 1];
    const e9 = ema(c, 9), e21 = ema(c, 21), r = rsi(c), a = atr(B), vw = vwap(B);
    const k = B.length - 1;
    const prev = B.slice(-21, -1), vAvg = prev.length ? prev.reduce((s, b) => s + b.v, 0) / prev.length : null, vLast = B[k].v;
    const items = [
      ["trend (EMA 9 vs 21)", e9[k] > e21[k] ? `<span class="pos">up</span>` : `<span class="neg">down</span>`],
      ["vs session VWAP", `<span class="${cls(last - vw[k])}">${fmtPct(last / vw[k] - 1)}</span>`],
      [`RSI 14 (${tfl})`, r[k] == null ? "—" : r[k].toFixed(0) + (r[k] > 70 ? " · stretched" : r[k] < 30 ? " · washed out" : "")],
      [`ATR 14 (${tfl})`, a[k] ? fmtPct(a[k] / last).replace("+", "") : "—"],
      ["volume, this bar", vAvg ? (vLast / vAvg).toFixed(2) + "× last 20 avg" : "—"],
      ["range shown", `${fmtP(Math.min(...B.slice(-chart.count).map(b => b.l)))} – ${fmtP(Math.max(...B.slice(-chart.count).map(b => b.h)))}`],
    ];
    $("readout").innerHTML = items.map(([l, v]) => `<div class="stat"><div class="l">${l}</div><div class="v num">${v}</div></div>`).join("");
  }

  // ------------------------------------------------------------------ paper account
  const saveAcct = () => store.set("trade-paper", S.acct);
  function trade(side) {
    const sym = S.sel, p = S.px[sym];
    if (!p) return toast("No live price yet.");
    if (S.asset === "stocks" && !S.live) return toast("Stock feed not live: paper fills need a live price.");
    const usd = +$("qtyUsd").value, cost = (+$("costBps").value || 0) / 1e4;
    if (!(usd > 0)) return toast("Enter an order size.");
    const fill = side > 0 ? p * (1 + cost) : p * (1 - cost);
    fillOrder(sym, side * usd / fill, fill, side > 0 ? "BUY" : "SELL");
  }
  function fillOrder(sym, dq, fill, label) {
    const A = S.acct, pos = A.pos[sym] || {q: 0, avg: 0};
    let realised = 0;
    if (pos.q && Math.sign(pos.q) !== Math.sign(dq)) {
      const close = Math.min(Math.abs(dq), Math.abs(pos.q));
      realised = close * (fill - pos.avg) * Math.sign(pos.q);
    }
    const q2 = pos.q + dq;
    if (Math.abs(q2) < 1e-12) delete A.pos[sym];
    else if (!pos.q || Math.sign(pos.q) === Math.sign(dq)) A.pos[sym] = {q: q2, avg: (pos.q * pos.avg + dq * fill) / q2, asset: S.asset};
    else if (Math.sign(q2) === Math.sign(pos.q)) A.pos[sym] = {q: q2, avg: pos.avg, asset: S.asset};
    else A.pos[sym] = {q: q2, avg: fill, asset: S.asset};       // flipped through zero
    A.cash -= dq * fill;
    A.journal.unshift({t: Date.now(), side: label, sym, q: dq, px: fill, realised});
    A.journal = A.journal.slice(0, 500);
    saveAcct(); renderAcct();
    toast(`${label} ${Math.abs(dq).toPrecision(4)} ${sym} @ ${fmtP(fill)} (paper)`);
  }
  function flatten() {
    const sym = S.sel, pos = S.acct.pos[sym], p = S.px[sym];
    if (!pos) return toast("No position in " + sym);
    if (!p) return toast("No live price yet.");
    const cost = (+$("costBps").value || 0) / 1e4;
    fillOrder(sym, -pos.q, pos.q > 0 ? p * (1 - cost) : p * (1 + cost), "CLOSE");
  }
  function renderAcct() {
    const A = S.acct;
    let mv = 0;
    const rows = Object.entries(A.pos).map(([s, v]) => {
      const p = S.px[s] ?? v.avg, u = v.q * (p - v.avg); mv += v.q * p;
      return `<tr data-s="${esc(s)}"><td>${esc(s)}</td><td class="num">${v.q.toPrecision(4)}</td><td class="num">${fmtP(v.avg)}</td><td class="num ${cls(u)}">${fmtUsd(u)}</td></tr>`;
    });
    $("posT").innerHTML = rows.join("") || `<tr><td colspan="4" class="mut">flat</td></tr>`;
    const eq = A.cash + mv, real = A.journal.reduce((a, j) => a + j.realised, 0);
    $("acct").innerHTML = `Equity <b class="num">${fmtUsd(eq)}</b> · <span class="${cls(eq - A.start)}">${fmtPct(eq / A.start - 1)}</span> since reset<br>Realised ${fmtUsd(real)} · ${A.journal.length} fills`;
    $("jT").innerHTML = A.journal.slice(0, 100).map(j => `<tr><td class="num">${new Date(j.t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"})}</td><td>${j.side}</td><td>${esc(j.sym)}</td><td class="num">${fmtP(j.px)}</td><td class="num ${cls(j.realised)}">${j.realised ? fmtUsd(j.realised) : ""}</td></tr>`).join("");
  }

  // ------------------------------------------------------------------ watchlist + wiring
  function renderWl() {
    $("wl").innerHTML = curList().map(s => `<tr data-s="${esc(s)}" class="${s === S.sel ? "sel" : ""}"><td>${esc(s)}</td><td class="num">${fmtP(S.px[s])}</td><td class="num ${cls(S.chg[s])}">${fmtPct(S.chg[s])}</td></tr>`).join("");
    $("wl").querySelectorAll("tr").forEach(tr => tr.onclick = () => select(tr.dataset.s));
  }
  function select(sym) {
    if (!curList().includes(sym)) return;
    S.sel = sym; store.set("trade-sel-" + S.asset, sym); S.raw = []; renderWl(); loadChart(); bookConnect();
  }
  function setAsset(a) {
    S.asset = a; store.set("trade-asset", a);
    document.querySelectorAll("#assetSeg button").forEach(b => b.setAttribute("aria-pressed", b.dataset.a === a));
    $("keyBox").hidden = a !== "stocks";
    $("costBps").value = store.get("trade-cost-" + a, COST_DEFAULT[a]);
    $("wlEdit").value = curList().join(", ");
    $("wlHint").textContent = a === "crypto" ? "Coinbase product ids, e.g. ETH-USD" : "US tickers, e.g. AAPL";
    S.scan = []; renderScan(); $("scanFoot").textContent = ""; $("scanStatus").textContent = "";
    const list = curList();
    S.sel = list.includes(store.get("trade-sel-" + a, null)) ? store.get("trade-sel-" + a, null) : list[0];
    renderWl();
    bookConnect();
    if (a === "stocks" && !keyHdr()) { stopLive(); setFeed(false, "add an Alpaca key"); $("symName").textContent = S.sel; return; }
    P().quotes(list).then(renderWl).catch(e => toast(e.message));
    P().live(list);
    loadChart();
  }
  function init() {
    chart = new window.CandleChart($("chart"), {drawKey: "trade-draw-tmp", onHover: (b, fp, fv) => {
      const ch = b.c / b.o - 1;
      $("ohlc").innerHTML = `<span class="mut">${new Date(b.t).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"})}</span> &nbsp;` +
        `O <b>${fmtP(b.o)}</b>H <b>${fmtP(b.h)}</b>L <b>${fmtP(b.l)}</b>C <b>${fmtP(b.c)}</b><span class="${cls(ch)}">${fmtPct(ch)}</span> &nbsp; Vol <b>${fv(b.v)}</b>`;
    }});
    chart.show.slope = false; chart.show.trend = false;
    applyChartSettings();
    document.querySelectorAll("#ovSeg button").forEach(b => b.onclick = () => { S.cs.show[b.dataset.ov] = !S.cs.show[b.dataset.ov]; saveCs(); applyChartSettings(); });
    $("styleSel").onchange = () => { S.cs.style = $("styleSel").value; saveCs(); applyChartSettings(); };
    $("countSel").onchange = () => { S.cs.count = +$("countSel").value; saveCs(); chart.setCount(S.cs.count); };
    $("zoomIn").onclick = () => chart.zoom(1 / 1.4); $("zoomOut").onclick = () => chart.zoom(1.4);
    $("logBtn").onclick = () => { S.cs.log = !S.cs.log; saveCs(); applyChartSettings(); };
    $("resetView").onclick = () => { chart.offset = 0; chart.render(); };
    $("fsBtn").onclick = () => { const c = $("chartCard"); if (document.fullscreenElement) document.exitFullscreen(); else if (c.requestFullscreen) c.requestFullscreen().catch(() => toast("Full screen is not available here.")); };
    document.addEventListener("fullscreenchange", () => setTimeout(() => chart.render(), 50));
    chart.onMode = m => document.querySelectorAll("#drawSeg button").forEach(x => x.setAttribute("aria-pressed", x.dataset.draw === m));
    document.querySelectorAll("#drawSeg button").forEach(b => b.onclick = () => {
      const a = b.dataset.draw;
      if (a === "h" || a === "t") chart.setMode(chart.mode === a ? null : a);
      else if (a === "del") { if (chart.sel) chart.remove(chart.sel); else toast("Click a drawing first, then Delete."); }
      else if (a === "clear") { if (!chart.drawings.length) return; if (clearArmed.t && Date.now() - clearArmed.t < 4000) { clearArmed.t = 0; chart.clearDrawings(); } else { clearArmed.t = Date.now(); toast("Click Clear again to remove all drawings on " + S.sel); } }
    });
    document.querySelectorAll("#assetSeg button").forEach(b => b.onclick = () => setAsset(b.dataset.a));
    document.querySelectorAll("#tfSeg button").forEach(b => b.onclick = () => {
      S.tf = S.cs.tf = +b.dataset.tf; saveCs(); markTf(); S.raw = []; loadChart();
    });
    $("buyBtn").onclick = () => trade(1); $("sellBtn").onclick = () => trade(-1); $("flatBtn").onclick = flatten;
    $("resetBtn").onclick = () => { if (confirmReset()) { S.acct = freshAcct(); saveAcct(); renderAcct(); } };
    $("costBps").onchange = () => store.set("trade-cost-" + S.asset, +$("costBps").value);
    $("scanBtn").onclick = runScan;
    document.querySelectorAll("#scanT th.sort").forEach(th => th.onclick = () => { if (S.sortK === th.dataset.k) S.sortDir *= -1; else { S.sortK = th.dataset.k; S.sortDir = th.dataset.k === "sym" ? 1 : -1; } renderScan(); });
    $("wlSave").onclick = () => {
      const list = $("wlEdit").value.split(/[\s,]+/).map(s => s.trim().toUpperCase()).filter(Boolean).slice(0, 40);
      if (!list.length) return;
      S.lists = {...S.lists, [S.asset]: [...new Set(list)]}; store.set("trade-lists", S.lists); setAsset(S.asset);
    };
    $("keySave").onclick = () => {
      const id = $("akey").value.trim(), secret = $("asec").value.trim();
      if (!id || !secret) return toast("Enter both the key ID and the secret.");
      store.set("alpaca-key", {id, secret}); $("asec").value = ""; setAsset("stocks");
    };
    $("keyClear").onclick = () => { store.del("alpaca-key"); $("akey").value = ""; $("asec").value = ""; setAsset("stocks"); };
    $("themeBtn").onclick = () => { const t = document.documentElement.dataset.theme === "light" ? "dark" : "light"; document.documentElement.dataset.theme = t; store.set("genesis-theme", t); chart.render(); };
    const k = store.get("alpaca-key", null); if (k) $("akey").value = k.id;
    S.tf = S.cs.tf || 1; markTf(); wireBook();
    setAsset(S.asset); renderAcct(); renderScan();
    setInterval(() => { if (!S.dirty) return; S.dirty = false; $("symPx").textContent = fmtP(S.px[S.sel]); const c = S.chg[S.sel]; $("symChg").innerHTML = `<span class="${cls(c)}">${fmtPct(c)}</span> <span class="mut">24h</span>`; renderWl(); renderAcct(); if (S.raw.length) { chart.setBars(S.raw); } }, 300);
    setInterval(readout, 5000);
    window.addEventListener("resize", () => chart.render());
  }
  const clearArmed = {t: 0};
  function bookConnect() { if (window.GenesisBook && S.sel) window.GenesisBook.connect(S.sel, S.asset); }
  let wallKey = "";
  function wireBook() {
    const GB = window.GenesisBook; if (!GB) return;
    $("bookGroup").onchange = () => GB.setGroup(+$("bookGroup").value);
    $("bookRows").onchange = () => GB.setRows(+$("bookRows").value);
    GB.B.group = +$("bookGroup").value; GB.B.rows = +$("bookRows").value;
    GB.B.onWalls = walls => {
      chart.extLevels = walls.map(w => ({p: w.p, side: w.side, label: `${w.side === "bid" ? "bid" : "ask"} wall ${fmtUsdShort(w.usd)}`}));
      const k = walls.map(w => w.p + ":" + Math.round(w.usd / 1000)).join("|");
      if (chart.show.book && k !== wallKey) { wallKey = k; chart.render(); }
    };
  }
  const fmtUsdShort = v => (v >= 1e6 ? "$" + (v / 1e6).toFixed(1) + "M" : "$" + (v / 1e3).toFixed(0) + "k");
  const saveCs = () => store.set("trade-chart", S.cs);
  function markTf() { document.querySelectorAll("#tfSeg button").forEach(x => x.setAttribute("aria-pressed", +x.dataset.tf === S.tf)); }
  function applyChartSettings() {
    const cs = S.cs;
    for (const [k, v] of Object.entries(cs.show)) chart.show[k] = !!v;
    chart.style = cs.style; chart.log = !!cs.log; chart.count = cs.count;
    document.querySelectorAll("#ovSeg button").forEach(b => b.setAttribute("aria-pressed", !!cs.show[b.dataset.ov]));
    $("styleSel").value = cs.style; $("countSel").value = String(cs.count); $("logBtn").setAttribute("aria-pressed", !!cs.log);
    chart.render();
  }
  // a two-click reset avoids blocking browser dialogs
  function confirmReset() { if (confirmReset.armed && Date.now() - confirmReset.armed < 4000) { confirmReset.armed = 0; return true; } confirmReset.armed = Date.now(); toast("Click reset again within 4 s to wipe the paper account."); return false; }
  window.GenesisTrade = {S, analyse, replay, summary, ema, rsi, vwap, atr, fillOrder, _onTick: onTick};
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
