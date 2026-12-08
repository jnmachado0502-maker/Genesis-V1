/* Genesis live terminal: streams BTC trades every second, runs the model at minutes
 * 0/5/10 of each Kalshi 15-minute window, and turns it into plain entry/exit
 * guidance. Read-only: no orders, no keys. */
(function () {
  "use strict";
  const E = window.GenesisEngine, MIN = 60000, KS = [0, 5, 8, 10], ENTRY_KS = [5, 8, 10], EDGE = 0.02;
  const $ = id => document.getElementById(id);
  const REPO_RAW = "https://raw.githubusercontent.com/jnmachado0502-maker/Genesis-V1/main/docs/";
  const KALSHI = "https://api.elections.kalshi.com/trade-api/v2";
  const PRO = "https://pro.kalshi.com/fifteen/KXBTC15M";
  const S = {
    model: null, B: null, forming: null, source: null, lastMsg: 0, ws: null, wsTries: 0,
    price: null, prevPrice: null, mix: false, offset: 0, kalshi: null, kalshiOK: null, kalshiErr: 0,
    decisions: {}, strikes: {}, finalSamples: [], session: loadSession(), news: [], liveCal: null, prob: {}, lastProbSample: 0, sec: [], checks: loadChecks(), myPos: loadMyPos(), posState: null, manualQ: null,
    relay: loadRelay(), scEvery: (() => { try { return localStorage.getItem("genesis-scevery") === "minute" ? "minute" : "second"; } catch (e) { return "second"; } })(), scTP: loadTP(), scMode: (() => { try { const v = localStorage.getItem("genesis-scmode"); return ["hit", "active"].includes(v) ? v : "best"; } catch (e) { return "best"; } })(), journal: (() => { try { return JSON.parse(localStorage.getItem("genesis-journal") || "[]"); } catch (e) { return []; } })(), scalpPos: loadScalpPos(), scSig: null, kbook: null, ktape: [], ktapeTicker: null, kflowOK: null, btcBook: null, btcTape: [], obView: null,
  };
  const fmt = v => v == null || isNaN(v) ? "—" : v.toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const cents = p => p == null ? "—" : Math.round(p * 100) + "¢";
  const pct = (p, d = 0) => p == null ? "—" : (p * 100).toFixed(d) + "%";
  const winStart = t => Math.floor(t / (15 * MIN)) * 15 * MIN;
  const tLocal = t => new Date(t).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"});
  const logit = p => Math.log(p / (1 - p)), sig = x => 1 / (1 + Math.exp(-x));

  function loadTP() { try { const v = +localStorage.getItem("genesis-tp"); return [0.65, 0.7, 0.75, 0.8].includes(v) ? v : 0.7; } catch (e) { return 0.7; } }
  function loadScalpPos() { try { return JSON.parse(localStorage.getItem("genesis-scalp") || "null"); } catch (e) { return null; } }
  function saveScalpPos() { try { S.scalpPos ? localStorage.setItem("genesis-scalp", JSON.stringify(S.scalpPos)) : localStorage.removeItem("genesis-scalp"); } catch (e) {} }
  function loadRelay() { try { return localStorage.getItem("genesis-relay") || ""; } catch (e) { return ""; } }
  const kbase = () => S.relay ? S.relay.replace(/\/+$/, "") : KALSHI;  // relay (CORS proxy) if set, else Kalshi directly
  function loadSession() { try { return JSON.parse(localStorage.getItem("genesis-session") || "[]"); } catch (e) { return []; } }
  function loadMyPos() { try { return JSON.parse(localStorage.getItem("genesis-mypos") || "null"); } catch (e) { return null; } }
  function saveMyPos() { try { localStorage.setItem("genesis-mypos", JSON.stringify(S.myPos)); } catch (e) { /* storage unavailable */ } }
  function loadChecks() { try { return JSON.parse(localStorage.getItem("genesis-checks") || "[]"); } catch (e) { return []; } }
  function saveChecks() { try { localStorage.setItem("genesis-checks", JSON.stringify(S.checks.slice(-300))); } catch (e) { /* storage unavailable */ } }
  function saveSession() { try { localStorage.setItem("genesis-session", JSON.stringify(S.session.slice(-200))); } catch (e) { /* storage unavailable */ } }

  // ---------------------------------------------------------------- data feeds
  async function getJSON(url, ms = 9000) {
    const ctl = new AbortController(), to = setTimeout(() => ctl.abort(), ms);
    try { const r = await fetch(url, {signal: ctl.signal, cache: "no-store"}); if (!r.ok) throw new Error(r.status); return await r.json(); }
    finally { clearTimeout(to); }
  }
  async function historyBitstamp(minutes) {
    let end = Math.floor(Date.now() / 60000) * 60, rows = [];
    for (let left = minutes; left > 0; left -= 1000) {
      const js = await getJSON(`https://www.bitstamp.net/api/v2/ohlc/btcusd/?step=60&limit=${Math.min(left, 1000)}&end=${end}`);
      const d = js.data.ohlc.map(r => ({t: +r.timestamp * 1000, open: +r.open, high: +r.high, low: +r.low, close: +r.close, volume: +r.volume}));
      rows = d.concat(rows); end = Math.min(...d.map(r => r.t / 1000)) - 60;
    }
    return rows;
  }
  async function historyCoinbase(minutes) {
    let end = Math.floor(Date.now() / 60000) * 60000, rows = [];
    for (let left = minutes; left > 0; left -= 300) {
      const start = end - Math.min(left, 300) * 60000;
      const js = await getJSON(`https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60&start=${new Date(start).toISOString()}&end=${new Date(end).toISOString()}`);
      rows = js.map(r => ({t: r[0] * 1000, low: r[1], high: r[2], open: r[3], close: r[4], volume: r[5]})).concat(rows);
      end = start;
    }
    return rows;
  }
  // Bars = Bitstamp + Coinbase averaged per minute (closer to Kalshi's multi-exchange BRTI index;
  // tested on Nov-Dec 2026 live windows, see scripts/composite_study.py). Either one alone if the other fails.
  async function fetchBoth(minutes) {
    const [bs, cb] = await Promise.allSettled([historyBitstamp(minutes), historyCoinbase(minutes)]);
    const cur = Math.floor(Date.now() / MIN) * MIN, done = r => r.status === "fulfilled" ? r.value.filter(x => x.t < cur) : null;
    return {bs: done(bs), cb: done(cb)};
  }
  function setOffset(feedRows, barsB) { // live trades come from one exchange; shift them onto the composite level
    if (!S.mix || !feedRows || !feedRows.length) { S.offset = 0; return; }
    const byT = new Map(feedRows.map(r => [r.t, +r.close])), d = [];
    for (let i = barsB.t.length - 1; i >= 0 && d.length < 5; i--) if (byT.has(barsB.t[i]) && !barsB.stale[i]) d.push(barsB.c[i] - byT.get(barsB.t[i]));
    d.sort((a, b) => a - b); S.offset = d.length ? d[Math.floor(d.length / 2)] : 0;
  }
  function setGap(bs, cb) { // Coinbase minus Bitstamp, so the fast second feed lands on the primary feed's level
    if (!bs || !cb || !bs.length || !cb.length) return;
    const m = new Map(bs.map(r => [r.t, +r.close])), d = [];
    for (let i = cb.length - 1; i >= 0 && d.length < 5; i--) if (m.has(cb[i].t)) d.push(+cb[i].close - m.get(cb[i].t));
    if (d.length) { d.sort((a, b) => a - b); S.cbGap = d[Math.floor(d.length / 2)]; }
  }
  async function loadHistory() {
    const need = E.WARMUP + 61 + 15 + 60;
    const {bs, cb} = await fetchBoth(need + 30);
    const okB = bs && bs.length >= need, okC = cb && cb.length >= need;
    if (!okB && !okC) { console.warn("history: no exchange reachable"); return false; }
    S.source = okB ? "Bitstamp" : "Coinbase";                      // live trade feed
    S.mix = okB && okC;
    S.B = E.normalizeBars(S.mix ? E.compositeRows([bs, cb]) : (okB ? bs : cb));
    setOffset(okB ? bs : cb, S.B); setGap(bs, cb);
    $("exch").textContent = S.mix ? "Bitstamp + Coinbase" : S.source;
    return true;
  }
  async function resync() { // replace the last few completed bars with the exchanges' official candles
    try {
      const {bs, cb} = await fetchBoth(20);
      const feed = S.source === "Bitstamp" ? bs : cb;
      const rows = S.mix && bs && bs.length && cb && cb.length ? E.compositeRows([bs, cb]) : (feed && feed.length ? feed : (bs && bs.length ? bs : cb));
      if (!rows || !rows.length) throw new Error("no candles");
      const done = rows;
      const keep = S.B.t.findIndex(t => t >= done[0].t);
      const base = keep < 0 ? S.B : E.sliceBars(S.B, keep - 1);
      const raw = [];
      for (let i = 0; i < base.t.length; i++) raw.push({t: base.t[i], open: base.o[i], high: base.h[i], low: base.l[i], close: base.c[i], volume: base.v[i]});
      S.B = E.normalizeBars(raw.concat(done));
      setOffset(feed, S.B); setGap(bs, cb);
    } catch (e) { appendForming(); }
  }
  function appendForming() { // fallback when REST is unavailable: use the trade-built bar
    const f = S.forming, last = S.B.t[S.B.t.length - 1];
    if (!f || f.t <= last) return;
    for (let t = last + MIN; t < f.t; t += MIN) pushBar(t, S.B.c[S.B.c.length - 1], 0);
    S.B.t.push(f.t); S.B.o.push(f.o); S.B.h.push(f.h); S.B.l.push(f.l); S.B.c.push(f.c); S.B.v.push(f.v); S.B.stale.push(f.v <= 0);
  }
  function pushBar(t, c, v) { S.B.t.push(t); S.B.o.push(c); S.B.h.push(c); S.B.l.push(c); S.B.c.push(c); S.B.v.push(v); S.B.stale.push(true); }

  function onTrade(price, size, tMs, side, anchor = true) {
    S.prevPrice = S.price; S.price = price; S.lastMsg = Date.now(); S.lastTradeT = Math.max(S.lastTradeT || 0, tMs);
    if (anchor) { S.anchorPx = price; S.anchorT = Date.now(); }
    const lh = S.leadHist || (S.leadHist = []); lh.push([tMs, price]); if (lh.length > 4000) lh.splice(0, lh.length - 4000);
    scheduleFast();
    if (side && size > 0) { S.btcTape.push({t: tMs, p: price, v: size, side}); if (S.btcTape.length > 400) S.btcTape.splice(0, S.btcTape.length - 400); }
    const m = Math.floor(tMs / MIN) * MIN;
    if (!S.forming || S.forming.t !== m) S.forming = {t: m, o: price, h: price, l: price, c: price, v: 0};
    const f = S.forming; f.h = Math.max(f.h, price); f.l = Math.min(f.l, price); f.c = price; f.v += size;
    addSecTrade(price, size, tMs);
    const el = $("px"); el.textContent = fmt(price);
    if (S.prevPrice != null && price !== S.prevPrice) { el.classList.toggle("tickup", price > S.prevPrice); el.classList.toggle("tickdown", price < S.prevPrice); }
  }
  function addSecTrade(price, size, tMs) {
    const sT = Math.floor(tMs / 1000) * 1000, sb = S.sec[S.sec.length - 1];
    if (!sb || sb.t < sT) {
      if (sb) for (let t = sb.t + 1000; t < sT; t += 1000) S.sec.push({t, o: sb.c, h: sb.c, l: sb.c, c: sb.c, v: 0});
      const o = sb ? sb.c : price;  // open at the previous close so a 1-trade second still shows its move
      S.sec.push({t: sT, o, h: Math.max(o, price), l: Math.min(o, price), c: price, v: size});
      if (S.sec.length > 3700) S.sec.splice(0, S.sec.length - 3700);
    } else if (sb.t === sT) { sb.h = Math.max(sb.h, price); sb.l = Math.min(sb.l, price); sb.c = price; sb.v += size; }
  }
  async function seedSeconds() {  // last hour of trades -> 1-second candles right away
    let trades = [];
    try {
      const js = await getJSON("https://www.bitstamp.net/api/v2/transactions/btcusd/?time=hour", 10000);
      trades = js.map(x => ({t: +x.date * 1000, p: +x.price, v: +x.amount}));
    } catch (e) {
      try {
        const js = await getJSON("https://api.exchange.coinbase.com/products/BTC-USD/trades?limit=1000", 10000);
        trades = js.map(x => ({t: Date.parse(x.time), p: +x.price, v: +x.size}));
      } catch (e2) { /* live trades will fill it */ }
    }
    trades.sort((a, b) => a.t - b.t);
    const old = S.sec; S.sec = [];
    for (const x of trades) addSecTrade(x.p, x.v, x.t);
    for (const b of old) if (!S.sec.length || b.t > S.sec[S.sec.length - 1].t) S.sec.push(b);
  }
  function connectWS() {
    const bitstamp = S.source === "Bitstamp";
    try {
      const ws = new WebSocket(bitstamp ? "wss://ws.bitstamp.net" : "wss://ws-feed.exchange.coinbase.com");
      S.ws = ws;
      ws.onopen = () => {
        S.wsTries = 0;
        ws.send(JSON.stringify(bitstamp ? {event: "bts:subscribe", data: {channel: "live_trades_btcusd"}}
                                         : {type: "subscribe", product_ids: ["BTC-USD"], channels: ["matches"]}));
        if (bitstamp) ws.send(JSON.stringify({event: "bts:subscribe", data: {channel: "order_book_btcusd"}}));
      };
      ws.onmessage = ev => {
        const m = JSON.parse(ev.data);
        if (bitstamp && m.event === "trade") onTrade(+m.data.price, +m.data.amount, +m.data.microtimestamp / 1000, m.data.type === 0 ? "buy" : "sell");
        else if (bitstamp && m.event === "data" && m.channel === "order_book_btcusd") S.btcBook = {bids: m.data.bids.map(x => [+x[0], +x[1]]), asks: m.data.asks.map(x => [+x[0], +x[1]]), t: Date.now()};
        else if (!bitstamp && (m.type === "match" || m.type === "last_match")) onTrade(+m.price, +m.size, Date.parse(m.time), m.type === "match" ? (m.side === "sell" ? "buy" : "sell") : null);
        else if (bitstamp && m.event === "bts:request_reconnect") ws.close();
      };
      ws.onclose = () => { S.ws = null; setTimeout(connectWS, Math.min(30000, 1000 * 2 ** S.wsTries++)); };
      ws.onerror = () => ws.close();
    } catch (e) { console.warn("ws", e); }
  }
  // Second, faster feed: Coinbase (the most-traded BTC/USD book) next to Bitstamp. Every trade from either
  // exchange updates the live price, so the price, 1-second candles and every-second checks move sooner.
  function connectFast() {
    if (S.source !== "Bitstamp") return;            // already on Coinbase
    try {
      const ws = new WebSocket("wss://ws-feed.exchange.coinbase.com");
      S.wsFast = ws;
      ws.onopen = () => { S.fastTries = 0; ws.send(JSON.stringify({type: "subscribe", product_ids: ["BTC-USD"], channels: ["matches"]})); };
      ws.onmessage = ev => {
        const m = JSON.parse(ev.data);
        if (m.type !== "match" || S.cbGap == null) return;
        const t = Date.parse(m.time); if (!(t > (S.lastTradeT || 0) - 1500)) return;   // ignore stale/out-of-order prints
        onTrade(+m.price - S.cbGap, +m.size, t, null); S.fastN = (S.fastN || 0) + 1;
        S.cbTape = (S.cbTape || []); S.cbTape.push({t, v: +m.size, p: +m.price, side: m.side === "sell" ? "buy" : "sell"});   // Coinbase "side" = maker side
        if (S.cbTape.length > 3000) S.cbTape.splice(0, S.cbTape.length - 3000);
      };
      ws.onclose = () => { S.wsFast = null; setTimeout(connectFast, Math.min(30000, 1000 * 2 ** (S.fastTries = (S.fastTries || 0) + 1))); };
      ws.onerror = () => ws.close();
    } catch (e) { console.warn("fast ws", e); }
  }
  // Even more venues: Kraken, Gemini, Binance.US and Binance (where reachable). Each one's price gap to the
  // Bitstamp/Coinbase level is learned online (slow average), then every trade from any venue moves the price.
  const VENUES = [
    {id: "kraken", url: "wss://ws.kraken.com/v2", sub: {method: "subscribe", params: {channel: "trade", symbol: ["BTC/USD"]}},
     parse: m => m.channel === "trade" && Array.isArray(m.data) ? m.data.map(d => ({p: +d.price, v: +d.qty, t: Date.parse(d.timestamp), side: d.side === "buy" ? "buy" : "sell"})) : []},
    {id: "gemini", url: "wss://api.gemini.com/v1/marketdata/BTCUSD?trades=true&bids=false&offers=false&heartbeat=false",
     parse: m => m.type === "update" && Array.isArray(m.events) ? m.events.filter(e => e.type === "trade").map(e => ({p: +e.price, v: +e.amount, t: m.timestampms || Date.now(), side: e.makerSide === "ask" ? "buy" : "sell"})) : []},
    {id: "binanceus", url: "wss://stream.binance.us:9443/ws/btcusd@trade",
     parse: m => m.e === "trade" ? [{p: +m.p, v: +m.q, t: m.T, side: m.m ? "sell" : "buy"}] : []},
    {id: "binance", url: "wss://stream.binance.com:9443/ws/btcusdt@trade",
     parse: m => m.e === "trade" ? [{p: +m.p, v: +m.q, t: m.T, side: m.m ? "sell" : "buy"}] : []},
  ];
  function connectVenue(V) {
    try {
      const ws = new WebSocket(V.url);
      ws.onopen = () => { V.tries = 0; if (V.sub) ws.send(JSON.stringify(V.sub)); };
      ws.onmessage = ev => {
        let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
        for (const x of V.parse(m)) {
          if (!(x.p > 0) || !(x.t > 0)) continue;
          if (S.anchorPx != null && Date.now() - S.anchorT < 3000) {      // learn this venue's gap to the reference level
            const g = x.p - S.anchorPx; V.gap = V.n ? V.gap * 0.98 + g * 0.02 : g; V.n = (V.n || 0) + 1;
          }
          if ((V.n || 0) < 30) continue;                                 // not calibrated yet
          (S.xTape || (S.xTape = [])).push({t: x.t, v: x.v, p: x.p, side: x.side}); if (S.xTape.length > 6000) S.xTape.splice(0, S.xTape.length - 6000);
          if (x.t <= (S.lastTradeT || 0) - 1500) continue;               // stale print
          S.venueTicks = S.venueTicks || {}; S.venueTicks[V.id] = (S.venueTicks[V.id] || 0) + 1;
          onTrade(x.p - V.gap, x.v, Math.min(x.t, Date.now()), null, false);
        }
      };
      ws.onclose = () => { if ((V.tries = (V.tries || 0) + 1) < 8) setTimeout(() => connectVenue(V), Math.min(60000, 2000 * 2 ** V.tries)); };
      ws.onerror = () => ws.close();
    } catch (e) { /* venue not reachable from here */ }
  }
  function connectVenues() { VENUES.forEach(connectVenue); }
  // ---------------------------------------------------------------- fast path (~8x a second): price, gauge, lead
  function scheduleFast() {
    if (S._fastPending) return;
    const wait = Math.max(0, 120 - (Date.now() - (S._fastAt || 0)));
    S._fastPending = setTimeout(() => { S._fastPending = null; S._fastAt = Date.now(); try { fastRender(); } catch (e) { /* tick covers it */ } }, wait);
  }
  function sigma1s() {   // per-second log-return volatility over the last 5 minutes of 1-second candles
    const now = Date.now();
    if (S._s1 && now - S._s1.at < 5000) return S._s1.v;
    const c = S.sec.filter(b => b.t >= now - 300000).map(b => b.c), r = [];
    for (let i = 1; i < c.length; i++) r.push(Math.log(c[i] / c[i - 1]));
    const m = r.reduce((a, b) => a + b, 0) / Math.max(1, r.length), v = Math.sqrt(r.reduce((a, b) => a + (b - m) ** 2, 0) / Math.max(1, r.length - 1));
    S._s1 = {at: now, v: v > 0 ? v : null}; return S._s1.v;
  }
  function fastRender() {
    const c = S._ctx; if (!c || !c.strike || !c.vol || S.price == null) return;
    const now = Date.now(), tMin = (now - c.T) / MIN; if (tMin < 0 || tMin >= 14) return;   // final minute: tick handles the averaging
    const price = S.price + (S.offset || 0), fair = E.liveFair(price, c.strike, c.vol, tMin, null);
    S._fair = fair;
    $("live").textContent = "$" + fmt(price);
    const d = price - c.strike, sd = Math.log(price / c.strike) / c.vol, dEl = $("dist");
    dEl.textContent = `${d >= 0 ? "+" : "−"}$${fmt(Math.abs(d))} (${sd >= 0 ? "+" : ""}${sd.toFixed(1)}σ)`; dEl.style.color = d >= 0 ? "var(--up)" : "var(--down)";
    $("gUp").textContent = `UP ${pct(fair)}`; $("gDn").textContent = `${pct(1 - fair)} DOWN`;
    $("gBarU").style.width = (fair * 100) + "%"; $("gBarD").style.width = ((1 - fair) * 100) + "%";
    const rd = $("rdDist");
    if (rd) rd.innerHTML = `<span class="${d >= 0 ? "up" : "down"}">${d >= 0 ? "+" : "−"}$${fmt(Math.abs(d))}</span><span class="tag ${d >= 0 ? "up" : "down"}">${d >= 0 ? "ABOVE" : "BELOW"} TARGET</span>`;
    renderLead(now, price, fair);
  }
  // Lead banner: BTC just moved hard; where Kalshi's price is heading (its market makers reprice within seconds;
  // measured on 47k bursts: +5.4c in the same 5 s). Shows the move before a phone app redraws it.
  function renderLead(now, price, fair) {
    const el = $("leadBar"); if (!el) return;
    const lh = S.leadHist || [], s1 = sigma1s();
    let p5 = null; for (let i = lh.length - 1; i >= 0; i--) if (lh[i][0] <= now - 5000) { p5 = lh[i][1]; break; }
    const fh = S.fairHist || (S.fairHist = []); fh.push([now, fair]); while (fh.length && fh[0][0] < now - 15000) fh.shift();
    const f5 = (fh.find(x => x[0] >= now - 5200) || [now, fair])[1];
    const z = p5 && s1 ? Math.log(price / p5) / (s1 * Math.sqrt(5)) : 0;
    const k = S.kalshi && S._ctx && S.kalshi.open === S._ctx.T ? S.kalshi : null, kmid = k && k.yes_bid != null && k.yes_ask != null ? (k.yes_bid + k.yes_ask) / 2 : null;
    if (Math.abs(z) >= 1.5 && p5) { S._lead = {at: now, z, dUsd: price - p5, f5, fair}; }
    const L = S._lead && now - S._lead.at < 10000 ? S._lead : null;
    if (!L) { el.style.display = "none"; return; }
    el.style.display = "";
    el.className = "leadbar " + (L.z > 0 ? "up" : "down");
    let h = `⚡ <b>BTC ${L.dUsd >= 0 ? "+" : "−"}$${fmt(Math.abs(L.dUsd))} in 5 s</b> (${L.z >= 0 ? "+" : ""}${L.z.toFixed(1)}σ): UP's fair value moved ${pct(L.f5)} → <b>${pct(fair)}</b>.`;
    if (kmid != null) h += ` Kalshi now: UP ${pct(kmid)}.`;
    h += ` <span class="fine">Kalshi usually reprices within the same seconds (measured on 47k bursts), so this shows where your Kalshi screen is heading, not a free edge. ${Object.keys(S.venueTicks || {}).length + (S.mix ? 2 : 1)} live feeds.</span>`;
    el.innerHTML = h;
  }
  async function pollTicker() { // fallback when the websocket is quiet
    if (Date.now() - S.lastMsg < 8000) return;
    try {
      if (S.source === "Bitstamp") { const t = await getJSON("https://www.bitstamp.net/api/v2/ticker/btcusd/"); onTrade(+t.last, 0, Date.now()); S.lastMsg = Date.now() - 6000; }
      else { const t = await getJSON("https://api.exchange.coinbase.com/products/BTC-USD/ticker"); onTrade(+t.price, 0, Date.now()); S.lastMsg = Date.now() - 6000; }
    } catch (e) { /* offline */ }
  }

  // ---------------------------------------------------------------- Kalshi (public, may be blocked by CORS)
  function parseMarket(m) {
    const f = x => x == null || x === "" ? null : +x;
    let strike = f(m.floor_strike);
    if (strike == null) { const mt = /\$([\d,]+(?:\.\d+)?)/.exec(m.yes_sub_title || ""); strike = mt ? +mt[1].replace(/,/g, "") : null; }
    return {ticker: m.ticker, open: Date.parse(m.open_time), close: Date.parse(m.close_time), strike,
            yes_bid: f(m.yes_bid_dollars), yes_ask: f(m.yes_ask_dollars), no_bid: f(m.no_bid_dollars), no_ask: f(m.no_ask_dollars), result: m.result || null};
  }
  async function pollKalshi() {
    if (S.kalshiOK === false && Date.now() - S.kalshiErr < 60000) return;
    try {
      const js = await getJSON(`${kbase()}/markets?series_ticker=KXBTC15M&status=open&limit=20`, 6000);
      const now = Date.now(), mk = (js.markets || []).map(parseMarket).filter(m => m.open <= now && now < m.close).sort((a, b) => a.close - b.close)[0];
      if (mk && S.kbook && S.kbook.ticker === mk.ticker && Date.now() - S.kbook.at < 5000 && S.kalshi) {  // keep the fresher order-book prices
        for (const f of ["yes_bid", "yes_ask", "no_bid", "no_ask"]) mk[f] = S.kalshi[f];
      }
      S.kalshi = mk || null; S.kalshiOK = true;
      if (mk && mk.strike) S.strikes[mk.open] = mk.strike;
    } catch (e) { S.kalshiOK = false; S.kalshiErr = Date.now(); S.kalshi = null; }
  }
  async function kalshiResult(ticker) {
    try { const js = await getJSON(`${kbase()}/markets/${ticker}`, 6000); return js.market && js.market.result; } catch (e) { return null; }
  }

  // ---------------------------------------------------------------- Kalshi order book + tape (needs CORS: direct or via relay)
  const num = x => x == null || x === "" ? null : +x;
  function parseBook(js) {
    const fp = js.orderbook_fp, ob = js.orderbook || {};
    const side = (d, c) => (d || []).map(x => [+x[0], +x[1]]).concat((c || []).map(x => [+x[0] / 100, +x[1]]));
    const yes = fp ? side(fp.yes_dollars) : side(ob.yes_dollars, ob.yes), no = fp ? side(fp.no_dollars) : side(ob.no_dollars, ob.no);
    return {yes: yes.filter(x => x[1] > 0).sort((a, b) => b[0] - a[0]), no: no.filter(x => x[1] > 0).sort((a, b) => b[0] - a[0])};
  }
  function parseKTrade(t) {
    let p = num(t.yes_price_dollars); if (p == null && t.yes_price != null) p = +t.yes_price / 100;
    let n = num(t.count_fp); if (n == null) n = num(t.count);
    return {id: t.trade_id, t: Date.parse(t.created_time), p, v: n || 0, side: t.taker_outcome_side || t.taker_side};
  }
  async function pollKalshiFlow() {
    const k = S.kalshi; if (!k || !S.kalshiOK) return;
    try {
      const [b, tr] = await Promise.all([
        getJSON(`${kbase()}/markets/${k.ticker}/orderbook?depth=12`, 4000),
        getJSON(`${kbase()}/markets/trades?ticker=${k.ticker}&limit=100` + (S.ktapeTicker === k.ticker && S.ktape.length ? `&min_ts=${Math.floor(S.ktape[S.ktape.length - 1].t / 1000) - 2}` : ""), 4000)]);
      S.kbook = {...parseBook(b), ticker: k.ticker, at: Date.now()}; k.at = Date.now();
      const yb = S.kbook.yes[0], nb = S.kbook.no[0];      // best bids; Yes ask = 1 - best No bid
      if (yb) { k.yes_bid = yb[0]; k.no_ask = +(1 - yb[0]).toFixed(4); }
      if (nb) { k.no_bid = nb[0]; k.yes_ask = +(1 - nb[0]).toFixed(4); }
      if (S.ktapeTicker !== k.ticker) { S.ktape = []; S.ktapeTicker = k.ticker; }
      const seen = new Set(S.ktape.map(x => x.id));
      const add = (tr.trades || []).map(parseKTrade).filter(x => !seen.has(x.id) && x.p != null).sort((a, b) => a.t - b.t);
      add.forEach(x => { x.fresh = Date.now(); }); S.ktape.push(...add);
      if (S.ktape.length > 600) S.ktape.splice(0, S.ktape.length - 600);
      S.kflowOK = true;
    } catch (e) { S.kflowOK = false; }
  }
  function flowOf(list, sinceMs, isUp, usdOf) {   // usdOf(x): dollars that trade cost the aggressor
    let u = 0, d = 0, uu = 0, du = 0;
    for (const x of list) if (x.t >= sinceMs) { const usd = usdOf ? usdOf(x) : 0; if (isUp(x)) { u += x.v; uu += usd; } else { d += x.v; du += usd; } }
    return {u, d, tot: u + d, imb: u + d ? (u - d) / (u + d) : 0, uUsd: uu, dUsd: du};
  }
  const usdShort = v => v >= 1e6 ? "$" + (v / 1e6).toFixed(2) + "M" : v >= 1e3 ? "$" + (v / 1e3).toFixed(1) + "K" : "$" + v.toFixed(0);
  const probit = p => { // inverse normal CDF (Acklam), for "flip needs" in sigma
    p = Math.min(1 - 1e-9, Math.max(1e-9, p));
    const a = [-39.6968302866538, 220.946098424521, -275.928510446969, 138.357751867269, -30.6647980661472, 2.50662827745924],
          b = [-54.4760987982241, 161.585836858041, -155.698979859887, 66.8013118877197, -13.2806815528857],
          c = [-0.00778489400243029, -0.322396458041136, -2.40075827716184, -2.54973253934373, 4.37466414146497, 2.93816398269878],
          d = [0.00778469570904146, 0.32246712907004, 2.445134137143, 3.75440866190742];
    const q0 = Math.min(p, 1 - p);
    let x;
    if (q0 < 0.02425) { const q = Math.sqrt(-2 * Math.log(q0)); x = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1); }
    else { const q = q0 - 0.5, r = q * q; x = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1); }
    return p < 0.5 ? x : -x;
  };
  function momentum() { // EMA 9/21 and RSI 14 on the 1-minute index bars
    const c = S.B.c.slice(-240); if (c.length < 30) return null;
    const ema = L => { const k = 2 / (L + 1); let v = c[0]; for (const x of c) v = x * k + v * (1 - k); return v; };
    let ag = 0, al = 0;
    for (let i = 1; i < c.length; i++) { const d = c[i] - c[i - 1], g = Math.max(d, 0), l = Math.max(-d, 0);
      if (i <= 14) { ag += g / 14; al += l / 14; } else { ag = (ag * 13 + g) / 14; al = (al * 13 + l) / 14; } }
    return {e9: ema(9), e21: ema(21), rsi: al ? 100 - 100 / (1 + ag / al) : 100};
  }
  function renderReading(T, tMin, price, strike, vol, now) {
    const left = T + 15 * MIN - now, mm = Math.floor(left / MIN), ss = Math.floor(left % MIN / 1000);
    $("rdClose").textContent = `${mm}:${String(ss).padStart(2, "0")}`;
    $("rdWin").textContent = `${tLocal(T)} – ${tLocal(T + 15 * MIN)}`;
    $("rdProg").style.width = (tMin / 15 * 100).toFixed(2) + "%";
    const sgn = v => (v >= 0 ? "+" : "−") + "$" + fmt(Math.abs(v));
    if (strike) {
      const d = price - strike, el = $("rdDist");
      el.innerHTML = `<span class="${d >= 0 ? "up" : "down"}">${sgn(d)}</span><span class="tag ${d >= 0 ? "up" : "down"}">${d >= 0 ? "ABOVE" : "BELOW"} TARGET</span>`;
      $("rdSpot").innerHTML = `spot <b>$${fmt(price)}</b> · target <b>$${fmt(strike)}</b>${S.kalshi && S.kalshi.open === T && S.kalshi.strike ? "" : " (est.)"}`;
      const cut = now - 60000, sec = S.sec.filter(b => b.t >= cut);
      if (sec.length >= 20) { const a = sec.reduce((x, b) => x + b.c, 0) / sec.length + (S.offset || 0) - strike, e = $("rdAvg"); e.textContent = sgn(a); e.className = "mid " + (a >= 0 ? "up" : "down"); }
      const fair = S._fair;
      if (fair != null) {
        const z = probit(fair), az = Math.abs(z), dir = z >= 0 ? "UP" : "DOWN", col = z >= 0 ? "up" : "down";
        const [lab, cls] = az < 0.5 ? ["CONTESTED", "warn"] : az < 1.5 ? ["LEANING " + dir, col] : az < 2.5 ? ["STRONG " + dir, col] : ["LOCKED " + dir, col];
        $("rdFlip").innerHTML = `<span class="${cls}">${lab}</span>`;
        const remMin = Math.max(1 / 3, 14 - tMin + 1 / 3), sigUsd = vol * price * Math.sqrt(remMin);
        $("rdFlipSub").textContent = `${az.toFixed(1)}σ · ` + (az < 0.05 ? "a coin flip right now" : `${dir === "UP" ? "DOWN" : "UP"} needs ${sgn(-(price - strike)).replace(/^[+−]/, "")} · swing ±$${Math.round(sigUsd)}`);
        $("rdFlipSub").title = `To flip, price must move ${az.toFixed(2)} standard deviations; a typical move over the time left is ±$${Math.round(sigUsd)}.`;
      }
    }
    $("rdVol").textContent = `±$${fmt(vol * price)}/min`;
    const i24 = S.B.t.length - 1440;
    if (i24 > 0) { const ch = price - S.B.c[i24]; $("rdChg").innerHTML = `24h <span class="${ch >= 0 ? "up" : "down"}">${sgn(ch)} (${(ch / S.B.c[i24] * 100).toFixed(2)}%)</span>`; }
    const m = momentum();
    if (m) {
      const upm = m.e9 >= m.e21;
      $("rdMom").innerHTML = `<span class="${upm ? "up" : "down"}">EMA 9 ${upm ? ">" : "<"} 21 ${upm ? "↗" : "↘"}</span>`;
      $("rdRsi").innerHTML = `RSI 14 <b class="${m.rsi > 70 ? "down" : m.rsi < 30 ? "up" : ""}">${m.rsi.toFixed(0)}</b>${m.rsi > 70 ? " overbought" : m.rsi < 30 ? " oversold" : " neutral"}`;
    }
    // UP / DOWN prices: Kalshi (relay or typed) else the model's fair price
    const k = S.kalshi && S.kalshi.open === T ? S.kalshi : null, typed = S.manualQ && S.manualQ.T === T;
    if (k && k.yes_ask && k.no_ask) { $("rdUp").textContent = cents(k.yes_ask); $("rdDn").textContent = cents(k.no_ask); $("rdPxSrc").textContent = "Kalshi asks (live)"; $("rdPxLab").textContent = "UP / DOWN"; }
    else if (typed) { const q = quotesFor(T, S._fair || 0.5); $("rdUp").textContent = cents(q.yes_ask); $("rdDn").textContent = cents(q.no_ask); $("rdPxSrc").textContent = "Kalshi (you typed)"; $("rdPxLab").textContent = "UP / DOWN"; }
    else if (S._fair != null) { $("rdUp").textContent = cents(S._fair); $("rdDn").textContent = cents(1 - S._fair); $("rdPxSrc").textContent = "fair value, no Kalshi feed"; $("rdPxLab").textContent = "UP / DOWN (fair)"; }
    // flow: Kalshi taker flow if available, else BTC spot taker flow. Measured in DOLLARS (what the aggressors
    // paid), so one big sell counts more than many tiny buys. Lopsided flow (>= 2x one way) is flagged.
    const kUsd = x => x.side === "yes" ? x.v * x.p : x.v * (1 - x.p);
    const kf = S.kflowOK && S.ktapeTicker === (k && k.ticker) ? flowOf(S.ktape, now - 60000, x => x.side === "yes", kUsd) : null;
    const btcAll = S.btcTape.concat(S.cbTape || [], S.xTape || []), bUsd = x => x.v * (x.p || price);
    const f = kf && kf.tot > 0 ? kf : flowOf(btcAll, now - 10000, x => x.side === "buy", bUsd);
    const isK = f === kf;
    $("rdFlowLab").textContent = isK ? "Kalshi flow 60s ($)" : "BTC flow 10s ($)";
    const tile = $("rdFlow").closest(".tile");
    if (f.uUsd + f.dUsd > 0) {
      const pu = f.uUsd / (f.uUsd + f.dUsd), big = Math.max(f.uUsd, f.dUsd), small = Math.min(f.uUsd, f.dUsd), ratio = small > 0 ? big / small : Infinity;
      const buyers = pu >= 0.5, who = buyers ? (isK ? "UP" : "BUYERS") : (isK ? "DOWN" : "SELLERS");
      const strong = ratio >= 2 && big >= (isK ? 200 : 50000);       // ignore tiny samples
      const rTxt = ratio === Infinity ? "all" : ratio.toFixed(1) + "×";
      $("rdFlow").innerHTML = strong ? `<span class="${buyers ? "up" : "down"}">${buyers ? "⬆" : "⬇"} ${who} ${rTxt}</span>` : `<span class="${buyers ? "up" : "down"}">${who} ${Math.round(Math.max(pu, 1 - pu) * 100)}%</span>`;
      $("rdFlowU").style.width = (pu * 100) + "%"; $("rdFlowD").style.width = ((1 - pu) * 100) + "%";
      $("rdFlowSub").textContent = isK ? `${usdShort(f.uUsd)} into UP vs ${usdShort(f.dUsd)} into DOWN` : `${usdShort(f.uUsd)} bought vs ${usdShort(f.dUsd)} sold`;
      $("rdFlowSub").title = isK ? `${Math.round(f.u).toLocaleString()} UP vs ${Math.round(f.d).toLocaleString()} DOWN contracts` : `${f.u.toFixed(3)} BTC bought vs ${f.d.toFixed(3)} sold by aggressors`;
      if (tile) { tile.style.boxShadow = strong ? `inset 0 0 0 2px var(${buyers ? "--up" : "--down"})` : ""; }
      const dir = (isK ? "k" : "b") + (buyers ? "U" : "D");
      if (strong) {   // one toast per burst of one-sided flow
        if (S._flowDir !== dir) toast(`${buyers ? "⬆ Buying" : "⬇ Selling"} pressure: ${usdShort(big)} ${buyers ? "bought" : "sold"} vs ${usdShort(small)} the other way (${rTxt}, ${isK ? "Kalshi, 60 s" : "BTC, 10 s"})`);
        S._flowDir = dir; S._flowAt = now;
      } else if (S._flowDir && now - S._flowAt > 5000) S._flowDir = null;
    } else {
      $("rdFlow").textContent = "quiet"; $("rdFlowSub").textContent = isK ? "no trades in the last minute" : "no trades in the last 10 seconds";
      $("rdFlowU").style.width = "50%"; $("rdFlowD").style.width = "50%"; if (tile) tile.style.boxShadow = "";
      if (S._flowDir && now - S._flowAt > 5000) S._flowDir = null;
    }
  }
  function renderBook(now) {
    const host = $("obBody"); if (!host) return;
    const kOK = S.kflowOK && S.kbook && S.kalshi && S.kbook.ticker === S.kalshi.ticker;
    const view = S.obView || (kOK ? "kalshi" : "btc");
    document.querySelectorAll("#obSeg button").forEach(b => b.setAttribute("aria-pressed", b.dataset.ob === view));
    if (S._obAt && now - S._obAt < 900 && S._obView === view) return;
    S._obAt = now; S._obView = view;
    const up = "var(--up)", dn = "var(--down)";
    const ladder = (asks, bids, fp, fq, unit) => {
      const all = asks.concat(bids), mx = Math.max(1, ...all.map(x => x[1]));
      let cumA = 0; const aRows = asks.map(x => { cumA += x[1]; return [x[0], x[1], cumA]; }).reverse();
      let cumB = 0; const bRows = bids.map(x => { cumB += x[1]; return [x[0], x[1], cumB]; });
      const row = (r, col) => `<tr><td style="color:${col}"><span>${fp(r[0])}</span></td><td class="r"><i class="bar" style="width:${(r[1] / mx * 100).toFixed(1)}%;background:${col}"></i><span>${fq(r[1])}</span></td><td class="r" style="color:var(--ink3)"><span>${fq(r[2])}</span></td></tr>`;
      const ba = asks[0], bb = bids[0], spread = ba && bb ? ba[0] - bb[0] : null;
      return `<div class="obhead"><span>Price</span><span>Size ${unit}</span><span>Total</span></div>
        <table class="ob num"><tbody>${aRows.map(r => row(r, dn)).join("")}
        <tr class="mid"><td>${ba && bb ? fp((ba[0] + bb[0]) / 2) : "—"}</td><td class="r" colspan="2" style="color:var(--ink2);font-weight:600">spread ${spread != null ? fp(spread).replace("$", "$") : "—"}</td></tr>
        ${bRows.map(r => row(r, up)).join("")}</tbody></table>
        <div class="obhead"><span>Bid depth ${fq(cumB)}</span><span>${cumA + cumB ? `${Math.round(cumB / (cumA + cumB) * 100)}% buyers` : ""}</span><span>Ask depth ${fq(cumA)}</span></div>
        <div class="flowbar"><i style="width:${cumA + cumB ? cumB / (cumA + cumB) * 100 : 50}%;background:${up}"></i><i style="width:${cumA + cumB ? cumA / (cumA + cumB) * 100 : 50}%;background:${dn}"></i></div>`;
    };
    const tape = (rows, fmtRow) => `<div class="obhead" style="margin-top:12px"><span>Tape · latest trades</span><span></span></div>
      <table class="tape num"><tbody>${rows.map(fmtRow).join("") || `<tr><td style="color:var(--ink3)">No trades yet.</td></tr>`}</tbody></table>`;
    const ts = t => new Date(t).toLocaleTimeString([], {hour12: false});
    if (view === "kalshi") {
      if (!kOK) {
        $("obSub").textContent = "";
        host.innerHTML = `<div class="fine" style="margin-top:0">Kalshi doesn't let web pages read its order book directly. A small free relay fixes that (one-time setup, about 5 minutes): <a href="https://github.com/jnmachado0502-maker/Genesis-V1/blob/main/relay/README.md" target="_blank" rel="noopener noreferrer">setup steps</a>. Then paste its address here:</div>
          <div class="kinrow" style="margin-top:8px"><input id="relayIn" class="cin" style="width:100%;flex:1" type="url" placeholder="https://genesis-relay.yourname.workers.dev" value="${S.relay || ""}"><button class="posbtn" id="relaySave" type="button">Save</button></div>
          <div class="fine">${S.relay ? (S.kalshiOK === false ? "That relay isn't answering yet. Check the address." : "Connecting…") : "Until then, BTC spot shows the exchange order book and trades."}</div>`;
        $("relaySave").onclick = () => { const v = $("relayIn").value.trim(); S.relay = v; try { v ? localStorage.setItem("genesis-relay", v) : localStorage.removeItem("genesis-relay"); } catch (e) {} S.kalshiOK = null; S.kalshiErr = 0; pollKalshi().then(pollKalshiFlow); toast(v ? "Relay saved. Connecting to Kalshi…" : "Relay removed"); S._obAt = 0; };
        return;
      }
      const B = S.kbook, asks = B.no.slice(0, 8).map(x => [+(1 - x[0]).toFixed(4), x[1]]), bids = B.yes.slice(0, 8);
      $("obSub").textContent = `UP (Yes) · ${S.kalshi.ticker}`;
      const cf = x => (x * 100).toFixed(x * 100 % 1 ? 1 : 0) + "¢", cq = x => Math.round(x).toLocaleString();
      host.innerHTML = ladder(asks, bids, cf, cq, "(contracts)") +
        tape(S.ktape.slice(-14).reverse(), x => `<tr class="${now - x.fresh < 1200 ? "new" : ""}"><td style="color:var(--ink3)">${ts(x.t)}</td><td style="color:${x.side === "yes" ? up : dn};font-weight:700">${x.side === "yes" ? "UP" : "DOWN"}</td><td class="r">${cf(x.side === "yes" ? x.p : 1 - x.p)}</td><td class="r">${cq(x.v)}</td></tr>`) +
        `<div class="fine">Red = people selling UP (asks), green = people buying UP (bids). Tape: UP = someone paid the ask for Yes, DOWN = for No. Big one-sided bursts show who is in a hurry. Tested on 3,061 past windows: this flow did <b>not</b> predict results beyond Kalshi's own price, so read it as context.</div>`;
    } else {
      const bk = S.btcBook;
      $("obSub").textContent = S.source === "Bitstamp" ? "Bitstamp BTC/USD" : S.source + " trades";
      const pf = x => "$" + fmt(x), qf = x => x >= 10 ? x.toFixed(1) : x.toFixed(3);
      host.innerHTML = (bk && now - bk.t < 15000 ? ladder(bk.asks.slice(0, 8), bk.bids.slice(0, 8), pf, qf, "(BTC)") : `<div class="fine" style="margin-top:0">${S.source === "Bitstamp" ? "Waiting for the order book…" : "Order book needs the Bitstamp feed."}</div>`) +
        tape(S.btcTape.slice(-14).reverse(), x => `<tr><td style="color:var(--ink3)">${ts(x.t)}</td><td style="color:${x.side === "buy" ? up : dn};font-weight:700">${x.side === "buy" ? "BUY" : "SELL"}</td><td class="r">${pf(x.p)}</td><td class="r">${qf(x.v)}</td></tr>`) +
        `<div class="fine">The spot market that drives Kalshi's index. BUY = a buyer paid the ask (pushes price up), SELL = a seller hit the bid.</div>`;
    }
  }

  // ---------------------------------------------------------------- scalp lab (rules from btc15m/scalplab.py)
  // The site runs the lab's CHAMPION rule (proven on forward windows), or the baseline rule while there is none.
  // docs/scalp_lab.json is rewritten daily by the scalp-learn workflow.
  const BASE_SPEC = {lo: 0.25, hi: 0.40, mom_k: 3, mom: 0.5, ema: 0, trend15: 0, pattern: "", jmin: 1, jmax: 12, tp_abs: 0.70, tp_plus: null, sl: null};
  const scFee = p => 0.07 * p * (1 - p);
  async function loadLab() {
    for (const u of [REPO_RAW + "scalp_lab.json?" + Date.now(), "scalp_lab.json"]) {
      try { const js = await getJSON(u); if (js && js.base && js.base.spec) { S.lab = js; return; } } catch (e) { /* next */ }
    }
  }
  function saveJournal() { try { localStorage.setItem("genesis-journal", JSON.stringify(S.journal.slice(-300))); } catch (e) {} }
  function scalpSpec() {
    if (S.scMode === "active" && S.lab && S.lab.active_mode && S.lab.active_mode.spec) return {spec: S.lab.active_mode.spec, champion: null, hit: null, active: S.lab.active_mode};
    if (S.scMode === "hit" && S.lab && S.lab.hit_mode && S.lab.hit_mode.spec) return {spec: S.lab.hit_mode.spec, champion: null, hit: S.lab.hit_mode};
    const ch = S.lab && S.lab.champion;
    if (ch && ch.spec) return {spec: ch.spec, champion: ch};
    const base = (S.lab && S.lab.base && S.lab.base.spec) || BASE_SPEC;
    return {spec: {...base, tp_abs: S.scTP, tp_plus: null}, champion: null};
  }
  // minute bars plus the minute that is forming right now (from 1-second trades), so rules can be checked every second
  function barsWithForming(now) {
    const m0 = Math.floor(now / MIN) * MIN, n = S.B.t.length;
    if (S.B.t[n - 1] >= m0) return S.B;
    const secs = S.sec.filter(b => b.t >= m0); if (!secs.length) return S.B;
    const off = S.offset || 0, B = {};
    for (const k in S.B) B[k] = Array.isArray(S.B[k]) ? S.B[k].slice() : S.B[k];
    const push = (k, v) => { if (Array.isArray(B[k])) B[k].push(v); };
    push("t", Math.floor(now / 1000) * 1000);           // unique per second so cached features refresh
    push("o", secs[0].o + off); push("h", Math.max(...secs.map(b => b.h)) + off); push("l", Math.min(...secs.map(b => b.l)) + off);
    push("c", secs[secs.length - 1].c + off); push("v", secs.reduce((a, b) => a + b.v, 0) || 1e-9);
    for (const k in B) if (Array.isArray(B[k]) && B[k].length === n) B[k].push(k === "stale" ? false : B[k][n - 1]);
    return B;
  }
  const targetFor = (spec, entry) => spec.tp_abs ? spec.tp_abs : Math.min(0.97, entry + spec.tp_plus);
  // every scalp you track is recorded here (this browser) and scored when it cashes out, stops or settles
  function journalAdd(P, how, exitPx) {
    if (S.journal.some(j => j.at === P.at)) return;
    const pnl = (how === "settle" ? exitPx : exitPx - scFee(exitPx)) - P.entry - scFee(P.entry);
    S.journal.push({at: P.at, T: P.T, side: P.side, entry: P.entry, tp: P.tp, how, exit: exitPx, pnl: +pnl.toFixed(4), mode: P.mode || "best"});
    saveJournal();
  }
  function settleJournalPos(now) {
    const P = S.scalpPos;
    if (!P || now < P.T + 15 * MIN + 20000 || S.journal.some(j => j.at === P.at)) return;
    const i = S.B.t.indexOf(P.T + 14 * MIN);
    if (i < 0 || !P.strike) { if (now > P.T + 15 * MIN + 600000) { S.scalpPos = null; saveScalpPos(); } return; }
    const up = Math.round(E.avgPx(S.B, i) * 100) / 100 >= Math.round(P.strike * 100) / 100;
    journalAdd(P, "settle", (P.side === "UP") === up ? 1 : 0);
    S.scalpPos = null; saveScalpPos();
  }
  function renderJournal() {
    const J = S.journal, el = $("scJournal"); if (!el) return;
    if (!J.length) { el.innerHTML = `<div class="fine">Your scalps: none tracked yet. Tap <b>Track my scalp</b> after you buy and every result is scored here against the 80–85% goal.</div>`; return; }
    const won = J.filter(j => j.pnl > 0).length, rate = won / J.length, pnl = J.reduce((a, j) => a + j.pnl, 0);
    const col = rate >= 0.8 ? "var(--up)" : rate >= 0.6 ? "var(--warn)" : "var(--down)";
    const last = J.slice(-6).reverse().map(j => `<span style="color:${j.pnl > 0 ? "var(--up)" : "var(--down)"}">${j.side} ${Math.round(j.entry * 100)}→${j.how === "settle" ? (j.exit ? "$1" : "$0") : Math.round(j.exit * 100) + "¢"}</span>`).join(" · ");
    el.innerHTML = `<div class="kv" style="margin-top:8px;display:flex;gap:14px;flex-wrap:wrap;align-items:baseline"><span><b style="font-size:17px;color:${col}">${Math.round(rate * 100)}%</b> won <span class="fine">(goal 80–85%)</span></span>` +
      `<span><b>${J.length}</b> scalps</span><span><b style="color:${pnl >= 0 ? "var(--up)" : "var(--down)"}">${pnl >= 0 ? "+" : "−"}$${Math.abs(pnl).toFixed(2)}</b> per contract after fees</span>` +
      `<a href="#" id="jClear" class="fine">reset</a></div><div class="fine">Latest: ${last}</div>`;
    $("jClear").onclick = e => { e.preventDefault(); if (confirm2()) { S.journal = []; saveJournal(); } };
  }
  const confirm2 = () => { S._jc = (S._jc || 0) + 1; if (S._jc >= 2) { S._jc = 0; return true; } toast("Tap reset again to clear your scalp record"); setTimeout(() => { S._jc = 0; }, 4000); return false; };
  function renderScalp(T, tMin, now, strike) {
    const {spec, champion, hit, active} = scalpSpec();
    document.querySelectorAll("#modeSeg button").forEach(b => b.setAttribute("aria-pressed", b.dataset.mode === S.scMode));
    document.querySelectorAll("#everySeg button").forEach(b => b.setAttribute("aria-pressed", b.dataset.every === S.scEvery));
    settleJournalPos(now); renderJournal(); renderCalls();
    $("tpSeg").style.display = champion || hit || active ? "none" : "";
    document.querySelectorAll("#tpSeg button").forEach(b => b.setAttribute("aria-pressed", +b.dataset.tp === S.scTP));
    const q = quotesFor(T, S._fair ?? 0.5), real = q.src === "Kalshi";
    const lastBarT = S.B.t[S.B.t.length - 1], barMin = Math.round((lastBarT + MIN - T) / MIN);
    const lastT = S.B.t[S.B.t.length - 1];
    if (!S._scF || S._scF.t !== lastT) { try { S._scF = {t: lastT, F: E.featuresNow(S.B).F, m: momentum()}; } catch (e) { S._scF = {t: lastT, F: null, m: null}; } }
    const Fm = S._scF.F, au = q.yes_ask, ad = q.no_ask;
    // Kalshi price momentum: Yes mid now vs 2 minutes ago (kept per second while the page is open)
    const midNow = (q.yes_bid + q.yes_ask) / 2;
    if (Number.isFinite(midNow)) { S.kq = (S.kq || []).filter(x => x.T === T && now - x.t < 300000); S.kq.push({t: now, T, mid: midNow}); }
    const ago = (S.kq || []).find(x => now - x.t >= 120000 && now - x.t < 130000) || (S.kq || []).filter(x => now - x.t >= 120000).pop();
    const kd2 = ago ? midNow - ago.mid : NaN;
    const box = $("scBox"), act = $("scAct"), why = $("scWhy"), plan = $("scPlan");
    const pct = x => Math.round(x * 100) + "¢", srcTxt = real ? (q.manual ? "Kalshi (typed)" : "Kalshi live") : "estimated (connect the relay for real prices)";
    $("scStats").innerHTML = labText(spec, champion, hit, active);
    // an open scalp: manage the exit
    if (S.scalpPos && S.journal.some(j => j.at === S.scalpPos.at) && now - (S.scalpPos.doneAt || (S.scalpPos.doneAt = now)) > 20000) { S.scalpPos = null; saveScalpPos(); }
    const P = S.scalpPos && S.scalpPos.T === T ? S.scalpPos : null;
    if (S.scalpPos && S.scalpPos.T !== T && now > S.scalpPos.T + 15 * MIN + 90000) { S.scalpPos = null; saveScalpPos(); }
    $("scChecks").innerHTML = chartChecks(P ? P.side : (S.scSig && S.scSig.T === T && S.scSig.side) || "");
    if (P) {
      const up = P.side === "UP", bid = up ? q.yes_bid : q.no_bid, net = bid - scFee(bid) - P.entry - scFee(P.entry);
      const prog = Math.max(0, Math.min(1, (bid - P.entry) / (P.tp - P.entry)));
      box.className = "signal " + (up ? "up" : "down");
      if (bid >= P.tp) {
        act.textContent = `💰 CASH OUT ${P.side} NOW · bid ${pct(bid)}`;
        why.textContent = `Your target ${pct(P.tp)} is reached. Sell on Kalshi (or your limit order has filled). Locks in about ${net >= 0 ? "+" : ""}${(net * 100).toFixed(1)}¢ per contract.`;
        if (!P.alerted) { P.alerted = true; saveScalpPos(); box.classList.add("flash"); alertUser(`Cash out ${P.side}: bid ${pct(bid)} hit your ${pct(P.tp)} target`); journalAdd(P, "tp", P.tp); }
      } else if (P.until && now >= P.until) {
        act.textContent = `⏱ TIME'S UP · sell ${P.side} now · bid ${pct(bid)}`;
        why.textContent = `The rule's ${P.hold}-minute limit is up and ${pct(P.tp)} didn't come. Sell at the bid now (about ${net >= 0 ? "+" : ""}${(net * 100).toFixed(1)}¢ per contract); the next call can come right after.`;
        if (!P.timeAlerted) { P.timeAlerted = true; saveScalpPos(); alertUser(`Time's up: sell ${P.side} at the bid (${pct(bid)})`); journalAdd(P, "time", Math.max(0.01, bid)); }
      } else if (P.sl && bid <= P.sl) {
        act.textContent = `✂️ CUT ${P.side} · bid ${pct(bid)} hit the stop`;
        why.textContent = `The rule's stop is ${pct(P.sl)}. Sell now to limit the loss (about ${(net * 100).toFixed(1)}¢ per contract).`;
        if (!P.stopAlerted) { P.stopAlerted = true; saveScalpPos(); alertUser(`Stop: sell ${P.side}, bid ${pct(bid)}`); journalAdd(P, "stop", Math.max(0.01, bid)); }
      } else {
        act.textContent = `⏳ HOLDING ${P.side} · bid ${pct(bid)} → target ${pct(P.tp)}`;
        why.textContent = tMin < 14.9 ? `Bought at ${pct(P.entry)}. Keep a limit sell at ${pct(P.tp)} on Kalshi.${P.sl ? ` Stop: sell if the bid falls to ${pct(P.sl)}.` : ""}${P.until ? ` If it hasn't filled by ${new Date(P.until).toLocaleTimeString([], {hour: "numeric", minute: "2-digit", second: "2-digit"})}, sell at the bid.` : ""} If neither happens, it settles at the close: ${up ? "UP" : "DOWN"} pays $1, otherwise $0. Selling now would be ${net >= 0 ? "+" : ""}${(net * 100).toFixed(1)}¢.` : "Settling now.";
      }
      plan.innerHTML = "";
      $("scPos").innerHTML = `<div class="scbar"><i style="width:${(prog * 100).toFixed(0)}%"></i></div><div class="fine" style="margin-top:2px">${pct(P.entry)} entry → ${pct(P.tp)} target${P.sl ? " · stop " + pct(P.sl) : ""} · ${srcTxt} · <a href="#" id="scClear">clear</a></div>`;
      $("scClear").onclick = e => { e.preventDefault(); S.scalpPos = null; saveScalpPos(); };
      $("scAge").textContent = `minute ${Math.max(0, Math.min(15, barMin))}`;
      return;
    }
    box.classList.remove("flash");
    $("scPos").innerHTML = "";
    // a new signal is decided at each minute close (as in the lab) and stays valid while the price stays in the band
    const key = JSON.stringify(spec), perSec = S.scEvery === "second";
    const jNow = perSec ? Math.floor(tMin) : barMin, stamp = perSec ? Math.floor(now / 1000) : barMin;
    if (!S.scSig || S.scSig.T !== T || S.scSig.stamp !== stamp || S.scSig.key !== key) {
      let Fx = Fm;
      if (perSec) { try { Fx = E.featuresNow(barsWithForming(now)).F; } catch (e) { Fx = Fm; } S._scFx = Fx; }
      let side = jNow >= 1 && jNow <= 12 && Fx ? E.scalpEntry(spec, Fx, au, ad, jNow, kd2) : "";
      const prev = S.scSig && S.scSig.T === T ? S.scSig : null;
      // every-second mode: a signal stays up for 30 s (time to place the order) unless the price leaves the band
      if (perSec && !side && prev && prev.side && now - prev.at < 30000 && (prev.side === "UP" ? au : ad) <= spec.hi + 0.02) {
        S.scSig = {...prev, stamp}; Fx = null;
      } else {
        const fresh = side && !(prev && prev.side === side);
        S.scSig = {T, min: jNow, stamp, side, key, at: fresh ? now : (prev && prev.at) || now, mom: Fx ? Fx["mom_" + spec.mom_k] : NaN,
                   price: side === "UP" ? au : side === "DOWN" ? ad : null};
        if (fresh && (!S._scAlert || S._scAlert !== T + side + jNow)) {
          S._scAlert = T + side + jNow;
          const tp = targetFor(spec, S.scSig.price); alertUser(`SCALP ${side}: buy ${side === "UP" ? "Yes" : "No"} at ≤ ${pct(Math.min(spec.hi, S.scSig.price + 0.02))}, sell at ${pct(tp)}`);
        }
      }
    }
    const sig = S.scSig, Fd = perSec && S._scFx ? S._scFx : Fm, mNow = Fd ? Fd["mom_" + spec.mom_k] : NaN;
    const momTxt = Number.isFinite(mNow) ? `${mNow >= 0 ? "+" : ""}${mNow.toFixed(1)}σ ${mNow >= 0 ? "↗" : "↘"}` : "—";
    const live = sig.side === "UP" ? au : sig.side === "DOWN" ? ad : null;
    if (sig.side && live <= spec.hi + 0.02) {
      const maxPay = Math.min(spec.hi, sig.price + 0.02), up = sig.side === "UP", tp = targetFor(spec, live), sl = spec.sl ? live - spec.sl : null, sm = up ? sig.mom : -sig.mom;
      box.className = "signal " + (up ? "up" : "down");
      act.textContent = `⚡ SCALP ${sig.side} · buy ${up ? "Yes" : "No"} at ≤ ${pct(maxPay)}`;
      why.textContent = `${active ? "Active rule" : hit ? "80%+ wins rule" : champion ? "Champion rule" : "Baseline rule"}: ${up ? "UP" : "DOWN"} is at ${pct(live)} and BTC moved toward it (${sm >= 0 ? "+" : ""}${sm.toFixed(1)}σ ${perSec ? ` over the last ${spec.mom_k} min, checked at ${new Date(sig.at).toLocaleTimeString([], {hour: "numeric", minute: "2-digit", second: "2-digit"})}). Act within ~30 s.` : ` over ${spec.mom_k} min to ${tLocal(T + sig.min * MIN)}). Valid until the next minute close.`}`;
      plan.innerHTML = [`<b>Buy ${up ? "Yes (UP)" : "No (DOWN)"}</b> on Kalshi at <b>${pct(maxPay)} or less</b> (ask now ${pct(live)}, ${srcTxt}).`,
        `Right after it fills, place a <b>limit sell at ${pct(tp)}</b>. That's your cash-out, even if the window ends the other way.`,
        spec.hold ? `If ${pct(tp)} hasn't filled within <b>${spec.hold} minutes</b>, sell at the bid. Then wait for the next call.` : sl ? `<b>Stop:</b> if the bid drops to ${pct(sl)}, sell.` : `If ${pct(tp)} never comes, it settles at the close ($1 or $0). No stop: this rule tested better without one.`,
        `<span class="kinrow" style="margin:0">Bought? at <input id="scIn" class="cin" type="number" min="1" max="99" value="${Math.round(live * 100)}">¢ <button class="posbtn" id="scGo" type="button">Track my scalp</button></span>`]
        .map((x, i) => `<li><span class="n">${i + 1}</span><span>${x}</span></li>`).join("");
      $("scGo").onclick = () => { const c = Math.round(+$("scIn").value); if (!(c >= 1 && c <= 99)) { toast("Type your fill price in cents"); return; }
        const e = c / 100; S.scalpPos = {T, side: sig.side, entry: e, tp: +targetFor(spec, e).toFixed(2), sl: spec.sl ? +(e - spec.sl).toFixed(2) : null, at: Date.now(), strike, mode: S.scMode,
          hold: spec.hold || null, until: spec.hold ? Date.now() + spec.hold * MIN : null}; saveScalpPos(); toast(`Tracking ${sig.side} from ${c}¢ to ${pct(S.scalpPos.tp)}`); };
    } else {
      box.className = "signal";
      const why2 = barMin < 1 ? "Kalshi's book opens empty; first look at minute 1." : barMin > Math.min(12, spec.jmax) ? "Too late for a new scalp in this window." :
        `Waiting for: a side priced ${pct(spec.lo)}–${pct(spec.hi)} and BTC's ${spec.mom_k}-min move toward it ≥ ${spec.mom}σ${spec.ema ? ", EMA trend " + (spec.ema > 0 ? "agreeing" : "against") : ""}${spec.trend15 ? ", 15-min trend " + (spec.trend15 > 0 ? "agreeing" : "against") : ""}${spec.pattern ? ", " + ({rej_behind: "a rejection at the level behind", fb_behind: "a failed break of the level behind", room: "room to the next level", no_rej_ahead: "no rejection ahead"})[spec.pattern] : ""} (minutes ${spec.jmin}–${spec.jmax}).`;
      act.textContent = barMin > Math.min(12, spec.jmax) ? "⏸ NO NEW SCALPS · next window" : "👀 NO SCALP YET · watching";
      why.textContent = why2;
      plan.innerHTML = `<li><span class="n">·</span><span>Now: UP ${pct(au)} · DOWN ${pct(ad)} (${srcTxt}) · BTC ${spec.mom_k}-min ${momTxt}</span></li><li><span class="n">·</span><span>Checked ${perSec ? "every second (live forming minute)" : "at every minute close"}. You'll get an alert when it triggers.</span></li>`;
    }
    $("scAge").textContent = `minute ${Math.max(0, Math.min(15, barMin))}`;
  }
  function renderCalls() {
    const el = $("scCalls"); if (!el) return;
    const C = S.monitor && S.monitor.calls;
    if (!C || !C.recent || !C.recent.length) { el.innerHTML = `<div class="fine">Recent calls: none recorded yet. The monitor scores every call on Kalshi's real prices every 15 minutes.</div>`; return; }
    const cur = S.scMode === "hit" ? "hit80" : S.scMode === "active" ? "active" : "best", lab = r => r === "hit80" ? "80%+" : r === "active" ? "Active" : "Best";
    const st = C.last24 || {}, line = r => { const x = st[r]; return x && x.n ? `${lab(r)}: <b>${x.n}</b> calls, <b>${Math.round(x.win * 100)}%</b> won, <b style="color:${x.pnl >= 0 ? "var(--up)" : "var(--down)"}">${x.pnl >= 0 ? "+" : "−"}$${Math.abs(x.pnl).toFixed(2)}</b>` : `${lab(r)}: no calls`; };
    const rows = C.recent.slice().reverse().slice(0, 10).map(c => {
      const t = new Date(c.window).getTime() + c.minute * MIN, out = c.exit === "tp" ? "cashed out ✓" : c.exit === "stop" ? "stopped" : c.exit === "time" ? "time's up, sold" : c.pnl > 0 ? "settled $1 ✓" : "settled $0 ✗";
      return `<tr style="${c.rule === cur ? "" : "opacity:.55"}"><td>${new Date(t).toLocaleTimeString([], {hour: "numeric", minute: "2-digit"})}</td><td>${lab(c.rule)}</td><td style="color:${c.side === "UP" ? "var(--up)" : "var(--down)"};font-weight:700">${c.side}</td><td class="r">${Math.round(c.entry * 100)}¢</td><td>${out}</td><td class="r" style="color:${c.pnl > 0 ? "var(--up)" : "var(--down)"}">${c.pnl >= 0 ? "+" : "−"}${Math.abs(c.pnl * 100).toFixed(0)}¢</td></tr>`;
    }).join("");
    el.innerHTML = `<div class="obhead" style="margin-top:12px"><span>Recent scalp calls (scored on Kalshi's real prices)</span><span></span></div>
      <div class="fine" style="margin:0 0 4px">Last 24 h — ${line("best")} · ${line("hit80")}${st.active ? " · " + line("active") : ""}</div>
      <table class="tape num"><tbody>${rows}</tbody></table>`;
  }
  function labText(spec, champion, hit, active) {
    const L = S.lab, f = (x, d = 2) => (x >= 0 ? "+" : "") + x.toFixed(d);
    if (!L || !L.base) return "Scalp lab loading…";
    let h = "";
    if (active) {
      const a = active.history;
      h += `<b>Active mode</b> (2–5 calls a window): ${active.desc}. On ${a.n.toLocaleString()} past scalps it called <b>${a.per_window} times a window</b> (at least once in ${Math.round(a.windows_with_call * 100)}% of windows), ` +
        `won ${Math.round(a.win * 100)}%, and averaged <b style="color:var(--down)">${f(a.per_c)}¢ per scalp after fees</b> (95% range ${f(a.lower_c, 1)} to ${f(a.upper_c, 1)}¢). ` +
        `That's about <b>${f(a.per_c * a.per_window, 0)}¢ per window per contract</b>: frequent calls, but a steady loss. Use small size, or switch to <b>Best rule</b> for fewer, break-even calls.`;
    } else if (hit) {
      const hh = hit.history, fw = hit.forward || {};
      h += `<b>80%+ wins mode:</b> ${hit.desc}. On ${hh.n} past scalps it <b>won ${Math.round(hh.win * 100)}%</b> of the time, but averaged <b>${f(hh.per_c)}¢ per scalp after fees</b>: the few losses cost more than the many small wins. ` +
        (fw.n ? `Live since ${new Date(hit.chosen).toLocaleDateString()}: ${fw.n} scalps, ${Math.round(fw.win * 100)}% won, ${f(fw.per_c)}¢ per scalp.` : `Live tracking started ${new Date(hit.chosen).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})}; results appear after the next daily lab run.`) +
        ` Switch to <b>Best rule</b> for the rule with the best profit.`;
    } else if (champion) {
      const fw = champion.forward;
      h += `<b>Champion rule</b> (proven on ${fw.n} forward scalps it was never chosen on): ${champion.desc}. Forward: <b>${f(fw.per_c)}¢ per scalp after fees, ${Math.round(fw.win * 100)}% won</b>.`;
    } else {
      const bt = (L.base.by_target || {})[String(S.scTP)] || L.base.history;
      h += `<b>No rule has proven itself yet</b>, so this runs the baseline: ${L.base.desc.replace(/sell at \d+c/, "sell at " + Math.round(S.scTP * 100) + "c")}. ` +
        `On ${bt.n} past scalps: ${Math.round(bt.win * 100)}% won, <b>${f(bt.per_c)}¢ per scalp after fees</b> (95% range ${f(bt.lower_c, 1)} to ${f(bt.upper_c, 1)}¢) — break-even, not an edge.`;
    }
    if (S.scEvery === "second") h += `<br><b>Every-second checks</b> use the minute that is still forming. The lab's results above are for minute-close checks; second-level data is being collected from Dec 5 so every-second rules can be tested too (see "Second-level data").`;
    if (L.seconds) h += ` Second-level data: ${L.seconds.windows.toLocaleString()} windows saved.`;
    const hs = L.hit_search || {}, top = (L.leaderboard || []).filter(r => (r.forward || {}).n >= 1).slice(0, 3);
    h += `<br><b>Lab:</b> ${L.tried_total.toLocaleString()} rules tried, ${L.active} in forward testing, ${L.retired} retired. A rule is promoted after ≥ ${L.min_forward} forward scalps with profit proven after fees (corrected for every rule tested). ` +
      `80%+ win-rate track: ${(hs.tried || 0).toLocaleString()} rules checked, ${(hs.win80 || 0).toLocaleString()} won ≥ 80% of the time; ${L.champion_hit ? "one is proven profitable on new data" : "none is proven profitable on new data yet"}. Updated ${new Date(L.updated).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})}.`;
    if (top.length) h += "<br>Leading forward tests: " + top.map(r => `${r.forward.n} scalps, ${f(r.forward.per_c)}¢ (${r.track === "hit" ? "80% track" : "profit track"})`).join(" · ") + ".";
    return h;
  }
  function chartChecks(side) { // every candle reading, marked for or against the side (context, not the trigger)
    const lastT = S.B.t[S.B.t.length - 1];
    if (!S._scF || S._scF.t !== lastT) { try { S._scF = {t: lastT, F: E.featuresNow(S.B).F, m: momentum()}; } catch (e) { S._scF = {t: lastT, F: null, m: null}; } }
    const {F, m} = S._scF; if (!F) return "";
    const up = side !== "DOWN", items = [];
    const add = (label, dir) => items.push({label, dir});           // dir: +1 favours UP, -1 favours DOWN
    if (m) { add(`EMA 9 ${m.e9 >= m.e21 ? ">" : "<"} 21`, m.e9 >= m.e21 ? 1 : -1); if (m.rsi > 70) add(`RSI ${m.rsi.toFixed(0)} stretched up`, -1); else if (m.rsi < 30) add(`RSI ${m.rsi.toFixed(0)} stretched down`, 1); }
    if (Math.abs(F.mom_15) >= 0.5) add(F.mom_15 > 0 ? "15-min climb" : "15-min drop", F.mom_15 > 0 ? 1 : -1);
    if (Math.abs(F.mom_60) >= 1) add(F.mom_60 > 0 ? "1-hour climb" : "1-hour drop", F.mom_60 > 0 ? 1 : -1);
    if (F.rej_res_60 >= 1) add(`rejected at ceiling${F.rej_res_60 >= 2 ? " ×" + F.rej_res_60 : ""}`, -1);
    if (F.rej_sup_60 >= 1) add(`rejected at floor${F.rej_sup_60 >= 2 ? " ×" + F.rej_sup_60 : ""}`, 1);
    if (F.fail_bo_up_60 === 1) add("failed breakout up", -1);
    if (F.fail_bo_dn_60 === 1) add("failed breakdown", 1);
    if (F.bo_up_60 === 1) add("broke above ceiling", 1);
    if (F.bo_dn_60 === 1) add("broke below floor", -1);
    if (F.to_res_60 < 0.3 && F.bo_up_60 !== 1) add("pressing the ceiling", -1);
    if (F.to_sup_60 < 0.3 && F.bo_dn_60 !== 1) add("pressing the floor", 1);
    if (F.rv_ratio > 2) add("fast market", 0);
    if (!items.length) return `Chart: nothing notable.`;
    const fav = items.filter(x => x.dir === (up ? 1 : -1)).length, against = items.filter(x => x.dir === (up ? -1 : 1)).length;
    const chip = x => { const ok = x.dir === 0 ? "" : x.dir === (up ? 1 : -1) ? "✓" : "✗"; const col = x.dir === 0 ? "var(--ink2)" : ok === "✓" ? "var(--up)" : "var(--down)";
      return `<span style="color:${col};white-space:nowrap">${ok} ${x.label}</span>`; };
    return `<b>Chart check${side ? " for " + side : " (for UP)"}:</b> ${items.map(chip).join(" · ")} — ${fav} for, ${against} against. ` +
      `<span title="A model using all 69 readings (rejections, failed breakouts, ceilings/floors, EMA, RSI, momentum, volume, time) was tested on 33,228 past scalps: it lost 6.2c per scalp out of sample, worse than the simple trigger.">Shown for context: using every reading as the trigger was tested and lost more (−6.2¢ per scalp).</span>`;
  }


  // ---------------------------------------------------------------- model + guidance
  function quotesFor(T, pFair) {
    const k = S.kalshi;
    if (k && k.open === T && k.yes_ask && k.no_ask && k.yes_ask > 0 && k.no_ask > 0) return {...k, src: "Kalshi"};
    const m = S.manualQ && S.manualQ.T === T ? S.manualQ : null;
    if (m) {  // prices the user typed from Kalshi Pro. On Kalshi, Yes bid = 1 - No ask and No bid = 1 - Yes ask (one order book)
      const est = quotesFor(-1, pFair);
      return {yes_ask: m.yes ?? est.yes_ask, no_ask: m.no ?? est.no_ask, yes_bid: m.no != null ? +(1 - m.no).toFixed(2) : est.yes_bid,
              no_bid: m.yes != null ? +(1 - m.yes).toFixed(2) : est.no_bid, src: "Kalshi", manual: true, at: m.at};
    }
    const up = x => Math.min(0.99, Math.max(0.01, Math.ceil((x + 0.005) * 100 - 1e-9) / 100));
    const dn = x => Math.min(0.99, Math.max(0.01, Math.floor((x - 0.005) * 100 + 1e-9) / 100));
    return {yes_ask: up(pFair), no_ask: up(1 - pFair), yes_bid: dn(pFair), no_bid: dn(1 - pFair), src: "stand-in"};
  }
  const maxPay = q => { let best = null; for (let c = 1; c <= 99; c++) { const x = c / 100; if (q - x - E.takerFee(x) > EDGE) best = x; } return best; };
  const sellAt = q => { for (let c = 1; c <= 99; c++) { const x = c / 100; if (x - E.takerFee(x) > q) return x; } return null; };

  function decide(T) {
    const B = S.B;
    for (const k of KS) {
      const key = `${T}|${k}`;
      if (S.decisions[key] || Date.now() < T + k * MIN + 3000) continue;
      const asof = T + (k - 1) * MIN, idx = B.t.indexOf(asof);
      if (idx < 0) continue;
      const view = idx === B.t.length - 1 ? B : E.sliceBars(B, idx);
      const r = E.decisionRow(view, T, k, S.strikes[T]);
      if (r.error) continue;
      let p = E.predict(S.model, r.row);
      if (S.liveCal) p = sig(S.liveCal.a * logit(Math.min(Math.max(p, 1e-6), 1 - 1e-6)) + S.liveCal.b);
      const pb = E.baseline(S.model, r.row, k);
      const late = Date.now() - (T + k * MIN) > 90000;
      S.decisions[key] = {T, k, p, pb, strike: r.strike, at: Date.now(), late};
      if (!S.strikes[T]) S.strikes[T] = r.strike;
      act(T, k, late);
      logCheck(S.decisions[key]);
    }
  }
  function logCheck(d) {
    if (S.checks.some(c => c.T === d.T && c.k === d.k)) return;
    const q = quotesFor(d.T, d.pb);
    const evU = d.p - q.yes_ask - E.takerFee(q.yes_ask), evD = (1 - d.p) - q.no_ask - E.takerFee(q.no_ask);
    const pos = S.session.find(s => s.T === d.T && s.side && s.k === d.k);
    const call = d.late ? "late (page opened after)" : d.k === 0 ? "WAIT (open)" : pos ? `BUY ${pos.side}` : (evU > EDGE || evD > EDGE) ? "already in" : "DON'T ENTER";
    S.checks.push({T: d.T, k: d.k, p: d.p, ask: q.yes_ask, src: q.src, call, strike: d.strike, at: Date.now()});
    saveChecks(); renderSession();
  }
  function act(T, k, late) {
    const d = S.decisions[`${T}|${k}`], q = quotesFor(T, d.pb);
    const pos = S.session.find(s => s.T === T && s.side);
    if (!pos && !late && ENTRY_KS.includes(k)) {
      const evU = d.p - q.yes_ask - E.takerFee(q.yes_ask), evD = (1 - d.p) - q.no_ask - E.takerFee(q.no_ask);
      let side = null;
      if (evU > EDGE && evU >= evD) side = "UP"; else if (evD > EDGE) side = "DOWN";
      if (side) {
        const price = side === "UP" ? q.yes_ask : q.no_ask;
        S.session.push({T, k, side, price, fee: E.takerFee(price), p: d.p, src: q.src, strike: d.strike, at: Date.now(), ticker: q.src === "Kalshi" ? q.ticker : null});
        saveSession();
      }
    } else if (pos && !pos.exit && k > pos.k) {
      const mine = pos.side === "UP" ? d.p : 1 - d.p, bid = pos.side === "UP" ? q.yes_bid : q.no_bid;
      if (bid && bid - E.takerFee(bid) > mine) { pos.exit = bid; pos.exitFee = E.takerFee(bid); pos.exitK = k; saveSession(); }
    }
  }
  function settleChecks() {
    let changed = false;
    for (const c of S.checks) {
      if (c.outcome != null || Date.now() < c.T + 15 * MIN + 20000) continue;
      const sig = S.session.find(s => s.T === c.T && s.outcome != null);
      if (sig) { c.outcome = sig.outcome; changed = true; continue; }
      const i = S.B.t.indexOf(c.T + 14 * MIN);
      if (i < 0) continue;
      c.outcome = Math.round(E.avgPx(S.B, i) * 100) / 100 >= Math.round(c.strike * 100) / 100 ? 1 : 0; changed = true;
    }
    if (changed) { saveChecks(); renderSession(); }
  }
  async function settle() {
    for (const s of S.session) {
      if (s.outcome != null || Date.now() < s.T + 15 * MIN + 20000) continue;
      let outcome = null, how = "proxy";
      if (s.ticker) {
        const r = await kalshiResult(s.ticker);
        if (r === "yes" || r === "no") { outcome = r === "yes" ? 1 : 0; how = "Kalshi"; }
      }
      if (outcome == null) {
        const i = S.B.t.indexOf(s.T + 14 * MIN);
        if (i < 0) continue;
        outcome = Math.round(E.avgPx(S.B, i) * 100) / 100 >= Math.round(s.strike * 100) / 100 ? 1 : 0;
      }
      s.outcome = outcome; s.settledBy = how;
      const win = (s.side === "UP") === (outcome === 1);
      s.pnl = s.exit != null ? s.exit - s.exitFee - s.price - s.fee : (win ? 1 : 0) - s.price - s.fee;
      saveSession();
    }
  }

  // ---------------------------------------------------------------- UI (every second)
  let chart;
  function tick() {
    if (!S.B) return;
    const now = Date.now(), T = winStart(now), tMin = (now - T) / MIN;
    const curMin = Math.floor(now / MIN) * MIN;
    // minute rollover: finalize bars, then resync from the exchange a few seconds later
    if (S.B.t[S.B.t.length - 1] < curMin - MIN && (now - curMin) > 2500 && !S.syncing) {
      S.syncing = true; resync().finally(() => { S.syncing = false; decide(T); settle(); });
    }
    decide(T);
    const price = S.price != null ? S.price + (S.offset || 0) : S.B.c[S.B.c.length - 1];  // live trade, shifted to the bar index level
    if (tMin >= 14) S.finalSamples.push(price); else S.finalSamples = [];
    const strike = S.strikes[T] || (S.B.t.includes(T - MIN) ? E.avgPx(S.B, S.B.t.indexOf(T - MIN)) : null);
    const vol = S.volCache && S.volCache.n === S.B.t.length ? S.volCache.v : (S.volCache = {n: S.B.t.length, v: E.volNow(S.B), r: E.volRatio(S.B)}).v;
    S._ctx = {T, strike, vol};
    // header change vs 24h
    const i24 = S.B.t.length - 1440;
    if (i24 > 0) { const ch = price / S.B.c[i24] - 1; const c = $("chg"); c.textContent = (ch >= 0 ? "+" : "") + (ch * 100).toFixed(2) + "% 24h"; c.className = "chg num " + (ch >= 0 ? "up" : "down"); }
    // connection
    const fresh = now - S.lastMsg < 10000;
    $("dot").className = "dot " + (fresh ? "live" : "warn");
    const nv = Object.keys(S.venueTicks || {}).length;
    $("connText").textContent = (fresh ? "Live · " : "Polling · ") + (S.mix ? "Bitstamp + Coinbase" : S.source) + (nv ? ` +${nv} more` : "");
    // window card
    const left = T + 15 * MIN - now, mm = Math.floor(left / MIN), ss = Math.floor(left % MIN / 1000);
    $("count").textContent = `${mm}:${String(ss).padStart(2, "0")}`;
    $("progBar").style.width = (tMin / 15 * 100).toFixed(2) + "%";
    $("winTime").textContent = `${tLocal(T)} – ${tLocal(T + 15 * MIN)}`;
    $("winId").textContent = S.kalshi && S.kalshi.open === T ? S.kalshi.ticker : "";
    $("strike").textContent = strike ? "$" + fmt(strike) + (S.kalshi && S.kalshi.open === T && S.kalshi.strike ? "" : " (est.)") : "—";
    $("live").textContent = "$" + fmt(price);
    if (strike) {
      const d = price - strike, sd = Math.log(price / strike) / vol;
      const dEl = $("dist"); dEl.textContent = `${d >= 0 ? "+" : "−"}$${fmt(Math.abs(d))} (${sd >= 0 ? "+" : ""}${sd.toFixed(1)}σ)`;
      dEl.style.color = d >= 0 ? "var(--up)" : "var(--down)";
      const fa = S.finalSamples.length ? S.finalSamples.reduce((a, b) => a + b, 0) / S.finalSamples.length : null;
      const fair = E.liveFair(price, strike, vol, tMin, fa);
      S._fair = fair;
      $("gUp").textContent = `UP ${pct(fair)}`; $("gDn").textContent = `${pct(1 - fair)} DOWN`;
      $("gBarU").style.width = (fair * 100) + "%"; $("gBarD").style.width = ((1 - fair) * 100) + "%";
      const P = S.prob[T] || (S.prob = {[T]: {live: [], kalshi: []}})[T];
      if (now - S.lastProbSample >= 2000) {
        S.lastProbSample = now; P.live.push([tMin, fair]);
        const k = S.kalshi;
        if (k && k.open === T && k.yes_bid != null && k.yes_ask != null && k.yes_ask - k.yes_bid <= 0.2) P.kalshi.push([tMin, (k.yes_bid + k.yes_ask) / 2]);
      }
      const model = KS.map(x => S.decisions[`${T}|${x}`]).filter(Boolean).map(d => ({k: d.k, p: d.p}));
      window.probChart($("probChart"), {live: P.live, kalshi: P.kalshi, model, nowMin: tMin});
      $("probSub").textContent = `now ${pct(fair)} · target $${fmt(strike)}`;
    }
    renderSignal(T, tMin);
    renderKalshi(T);
    renderPosition(T, tMin, S._fair);
    try { renderReading(T, tMin, price, strike, vol, now); renderBook(now); } catch (e) { console.warn("reading", e); }
    try { renderScalp(T, tMin, now, strike); } catch (e) { console.warn("scalp", e); }
    if (!S._mrAt || now - S._mrAt > 5000 || S._mrN !== S.B.c.length) { S._mrAt = now; S._mrN = S.B.c.length; try { renderMarketRead(T, tMin, price, vol); } catch (e) { console.warn("market read", e); } }
    // chart
    checkCrossings(price);
    if (chart.tf < 1) {
      const sec = S.sec.slice(), last = sec[sec.length - 1], nowS = Math.floor(now / 1000) * 1000;
      if (last) for (let t = last.t + 1000; t <= nowS; t += 1000) sec.push({t, o: last.c, h: last.c, l: last.c, c: last.c, v: 0});
      chart.setStrike(strike, T, T + 15 * MIN);
      chart.setMarkers([]);
      $("secNote") && ($("secNote").hidden = sec.length > 30);
      chart.setBars(sec.length ? sec : [{t: nowS, o: price, h: price, l: price, c: price, v: 0}]);
      return;
    }
    const raw = [];
    const n0 = Math.max(0, S.B.t.length - 700);
    for (let i = n0; i < S.B.t.length; i++) raw.push({t: S.B.t[i], o: S.B.o[i], h: S.B.h[i], l: S.B.l[i], c: S.B.c[i], v: S.B.v[i]});
    if (S.forming && S.forming.t > S.B.t[S.B.t.length - 1]) raw.push({...S.forming});
    else if (S.price != null) raw.push({t: curMin, o: price, h: price, l: price, c: price, v: 0});
    chart.setStrike(strike, T, T + 15 * MIN);
    chart.setMarkers(S.session.filter(s => s.T > now - 12 * 3600e3).map(s => ({t: s.T + s.k * MIN - MIN, side: s.side, label: s.side === "UP" ? "UP" : "DN"})));
    chart.setBars(raw);
  }

  function renderSignal(T, tMin) {
    const chips = document.querySelectorAll("#chips .chip");
    chips.forEach(c => { const k = +c.dataset.k, d = S.decisions[`${T}|${k}`]; c.className = "chip" + (d ? " done" : "") + (!d && tMin < k + 0.05 && KS.find(x => tMin < x + 0.05) === k ? " on" : "");
      c.textContent = d ? `min ${k}: ${pct(d.p)} UP` : `min ${k}`; });
    const ks = KS.filter(k => S.decisions[`${T}|${k}`]);
    const box = $("sigBox"), act = $("sigAct"), why = $("sigWhy"), plan = $("plan");
    const nextK = KS.find(k => tMin < k + 0.05);
    const nextTxt = nextK != null ? `Next model check: minute ${nextK}, at ${tLocal(T + nextK * MIN)} (in ${fmtLeft(T + nextK * MIN - Date.now())}).` : `No more checks this window. Next window opens at ${tLocal(T + 15 * MIN)} (in ${fmtLeft(T + 15 * MIN - Date.now())}).`;
    if (!ks.length) {
      box.className = "signal"; act.textContent = `⏳ WAIT · decide at ${tLocal(T + 5 * MIN)}`; why.textContent = "Entries are decided at minute 5 and 10 of each window.";
      plan.innerHTML = li(1, nextTxt); $("sigAge").textContent = ""; return;
    }
    const d = S.decisions[`${T}|${ks[ks.length - 1]}`], pos = S.session.find(s => s.T === T && s.side);
    const q = quotesFor(T, d.pb), src = q.src === "Kalshi" ? "Kalshi ask" : "stand-in quote";
    $("sigAge").textContent = `minute ${d.k} · ${S.liveCal ? "live-calibrated" : "model"} ${pct(d.p, 1)} UP`;
    const items = [];
    const closeAt = tLocal(T + 15 * MIN), leftTxt = fmtLeft(T + 15 * MIN - Date.now());
    const yesNo = up => up ? "<b>Yes</b> (UP)" : "<b>No</b> (DOWN)";
    if (pos && pos.k === d.k && pos.exit == null) {  // fresh entry: keep showing the BUY instruction until the next check
      const up = pos.side === "UP", win = up ? d.p : 1 - d.p, lim = maxPay(win) || pos.price;
      box.className = "signal " + (up ? "up" : "down");
      act.textContent = up ? "▲ ENTER UP (buy Yes)" : "▼ ENTER DOWN (buy No)";
      why.textContent = `Model gives ${up ? "UP" : "DOWN"} ${pct(win)} vs ${pos.src === "Kalshi" ? "Kalshi" : "estimated"} price ${cents(pos.price)}: about +${cents(win - pos.price - pos.fee)} expected per contract after fees.`;
      items.push(`In <a href="${PRO}" target="_blank" rel="noopener noreferrer">Kalshi Pro</a>, buy ${yesNo(up)} with a <b>limit price of ${cents(lim)} or less</b>. Above ${cents(lim)}, skip it.`);
      items.push(`If BTC ${up ? "finishes at or above" : "finishes below"} the $${fmt(pos.strike)} target at ${closeAt}: <b>+${cents(1 - pos.price - pos.fee)}</b> per contract. If not: <b>−${cents(pos.price + pos.fee)}</b>.`);
      items.push(`<b>Hold until ${closeAt}</b> (${leftTxt} left). Sell early only if the ${up ? "Yes" : "No"} bid reaches ${cents(sellAt(win) || 0.99)}. Fixed targets like "sell at 70¢" lost money in testing.`);
    } else if (pos) {
      const up = pos.side === "UP", mine = up ? d.p : 1 - d.p, sa = sellAt(mine);
      const bidNow = up ? q.yes_bid : q.no_bid, ifSold = bidNow != null ? bidNow - E.takerFee(bidNow) - pos.price - pos.fee : null;
      box.className = "signal " + (up ? "up" : "down");
      act.innerHTML = pos.exit != null ? `✓ SOLD ${up ? "UP" : "DOWN"}` : (up ? "▲ HOLD UP" : "▼ HOLD DOWN");
      why.textContent = `You bought ${up ? "Yes (UP)" : "No (DOWN)"} at ${cents(pos.price)} at minute ${pos.k}. Model now gives it ${pct(mine)}.`;
      if (pos.exit != null) items.push(`Sold at ${cents(pos.exit)} at minute ${pos.exitK}. Done for this window.`);
      else {
        items.push(`<b>Hold until ${closeAt}</b> (${leftTxt} left). Kalshi settles it automatically: $1 if right, $0 if wrong.`);
        items.push(sa && sa < 0.99 ? `<b>Sell early only if the ${up ? "Yes" : "No"} bid reaches ${cents(sa)}.</b> At that price, selling beats holding.` : "No early exit: holding is worth more than any bid right now.");
        if (ifSold != null) items.push(`If you sold right now at the ${q.src === "Kalshi" ? "Kalshi" : "estimated"} bid ${cents(bidNow)}: ${ifSold >= 0 ? "+" : "−"}${cents(Math.abs(ifSold))} per contract after fees. Holding to the end: +${cents(1 - pos.price - pos.fee)} if right, −${cents(pos.price + pos.fee)} if wrong.`);
      }
    } else {
      const evU = d.p - q.yes_ask - E.takerFee(q.yes_ask), evD = (1 - d.p) - q.no_ask - E.takerFee(q.no_ask);
      const mU = maxPay(d.p), mD = maxPay(1 - d.p), src = q.manual ? "Kalshi Pro (typed)" : q.src === "Kalshi" ? "Kalshi" : "estimated";
      if (d.k === 0) {
        box.className = "signal"; act.textContent = `⏳ WAIT · decide at ${tLocal(T + 5 * MIN)}`;
        why.textContent = "Don't enter UP or DOWN yet. At the open Kalshi has no fair price, so entries are decided at minute 5 (and 10).";
        items.push(`Come back at <b>${tLocal(T + 5 * MIN)}</b>: this box will say ENTER UP, ENTER DOWN or DON'T ENTER.`);
      } else if (d.late) {
        box.className = "signal"; const nk = ENTRY_KS.find(x => x > d.k);
        act.textContent = nk ? `⏳ WAIT · decide at ${tLocal(T + nk * MIN)}` : `⏸ DON'T ENTER · next window ${tLocal(T + 15 * MIN)}`;
        why.textContent = "You opened the page after this check, so its price is stale. Wait for the next decision.";
      } else if (evU > EDGE || evD > EDGE) {
        const up = evU >= evD, price = up ? q.yes_ask : q.no_ask, win = up ? d.p : 1 - d.p, fee = E.takerFee(price), lim = up ? mU : mD;
        box.className = "signal " + (up ? "up" : "down");
        act.textContent = up ? "▲ ENTER UP (buy Yes)" : "▼ ENTER DOWN (buy No)";
        why.textContent = `Model gives ${up ? "UP" : "DOWN"} ${pct(win)} vs ${src} price ${cents(price)}: about +${cents(win - price - fee)} expected per contract after fees.`;
        items.push(`In <a href="${PRO}" target="_blank" rel="noopener noreferrer">Kalshi Pro</a>, buy ${yesNo(up)} with a <b>limit price of ${cents(lim)} or less</b>. Above ${cents(lim)}, skip it.`);
        items.push(`If BTC ${up ? "finishes at or above" : "finishes below"} the $${fmt(d.strike)} target at ${closeAt}: <b>+${cents(1 - price - fee)}</b> per contract. If not: <b>−${cents(price + fee)}</b>.`);
        items.push(`<b>Hold until ${closeAt}</b>. Sell early only if the ${up ? "Yes" : "No"} bid reaches ${cents(sellAt(win) || 0.99)}. Fixed targets like "sell at 70¢" lost money in testing.`);
      } else {
        box.className = "signal"; const nk = ENTRY_KS.find(x => x > d.k);
        act.textContent = nk ? `⏸ DON'T ENTER yet · re-check ${tLocal(T + nk * MIN)}` : "⏸ DON'T ENTER this window";
        why.textContent = `Neither side is cheap enough. Model: UP ${pct(d.p)} / DOWN ${pct(1 - d.p)} vs ${src} Yes ${cents(q.yes_ask)} / No ${cents(q.no_ask)}. The difference is smaller than Kalshi's fee + 2¢ safety margin.`;
        items.push(mU ? `Yes (UP) would be worth buying only at <b>${cents(mU)} or less</b>.` : "Yes (UP) isn't worth buying at any price right now.");
        items.push(mD ? `No (DOWN) would be worth buying only at <b>${cents(mD)} or less</b>.` : "No (DOWN) isn't worth buying at any price right now.");
        if (q.src !== "Kalshi") items.push(`These are estimated prices. Type Kalshi Pro's real Yes/No prices in the Kalshi panel for an exact call.`);
      }
    }
    items.unshift(`<b>Best estimate now (minute ${d.k}${d.k === 8 ? ", the main check" : ""}):</b> UP ${pct(d.p)} · DOWN ${pct(1 - d.p)}`);
    items.push(nextTxt);
    if (S.monitor && S.monitor.n) items.push(`Real-price record: ${S.monitor.pnl >= 0 ? "+" : "−"}$${Math.abs(S.monitor.pnl).toFixed(2)} over ${S.monitor.n} paper trades at Kalshi's actual prices${S.monitor.edgeOK ? "." : ". No proven edge yet, so don't risk real money on this signal."}`);
    plan.innerHTML = items.map((t, i) => li(i + 1, t)).join("");
    // fast-market alert (volatility spike, often news-driven)
    const vr = S.volCache && S.volCache.r;
    $("condAlert").innerHTML = vr > 2.2 ? `<div class="alert hot">⚡ <span><b>Fast market:</b> 15-minute volatility is ${vr.toFixed(1)}× its daily level, often news-driven. Signals are less reliable; consider skipping.</span></div>`
      : vr < 0.45 ? `<div class="alert">🌙 <span><b>Quiet market:</b> volatility is ${vr.toFixed(1)}× normal. Small edges get eaten by fees.</span></div>` : "";
  }
  const li = (n, t) => `<li><span class="n">${n}</span><span>${t}</span></li>`;
  const fmtLeft = ms => { ms = Math.max(0, ms); return `${Math.floor(ms / MIN)}:${String(Math.floor(ms % MIN / 1000)).padStart(2, "0")}`; };

  function renderKalshi(T) {
    const k = S.kalshi;
    if (k && k.open === T) {
      $("kYes").textContent = `${cents(k.yes_bid)} / ${cents(k.yes_ask)}`;
      $("kNo").textContent = `${cents(k.no_bid)} / ${cents(k.no_ask)}`;
      $("kTicker").textContent = k.ticker; $("kNote").textContent = "Live public quotes, refreshed every few seconds.";
    } else if (S.manualQ && S.manualQ.T === T) {
      const dl = KS.map(x => S.decisions[`${T}|${x}`]).filter(Boolean).pop(), q = quotesFor(T, dl ? dl.pb : (S._fair || 0.5)), age = Date.now() - S.manualQ.at;
      $("kYes").textContent = `${cents(q.yes_bid)} / ${cents(q.yes_ask)}`;
      $("kNo").textContent = `${cents(q.no_bid)} / ${cents(q.no_ask)}`;
      $("kTicker").textContent = "typed from Kalshi Pro";
      $("kNote").innerHTML = `Typed ${fmtLeft(age)} ago.${age > 60000 ? " <b>Prices move fast. Re-type them if Kalshi changed.</b>" : ""} Bids are worked out from the asks (Yes bid = 100¢ − No ask).`;
    } else {
      if (S.manualQ && S.manualQ.T !== T) { S.manualQ = null; ["kInYes", "kInNo"].forEach(id => { $(id).value = ""; }); }
      const d = KS.map(x => S.decisions[`${T}|${x}`]).filter(Boolean).pop();
      $("kYes").textContent = "—"; $("kNo").textContent = "—"; $("kTicker").textContent = "";
      $("kNote").innerHTML = S.kalshiOK === false
        ? "Kalshi doesn't let this page read its prices directly. Type them in below for an exact call, or compare with the \"worth buying at\" prices above." + (d ? ` Stand-in fair price: UP ${cents(d.pb)}.` : "")
        : "Looking for the open market…";
    }
  }

  function renderSession() {
    const rows = S.checks.slice().reverse().slice(0, 60);
    if (!rows.length) return;
    const done = S.checks.filter(c => c.outcome != null && c.call !== "late (page opened after)");
    const right = done.filter(c => (c.p >= 0.5) === (c.outcome === 1)).length;
    const trades = S.session.filter(s => s.pnl != null), tot = trades.reduce((a, s) => a + s.pnl, 0);
    $("sessSub").textContent = `${S.checks.length} checks · last ${tLocal(S.checks[S.checks.length - 1].at)}`;
    $("sessTable").innerHTML = `<thead><tr><th>Window</th><th>Check</th><th>Model</th><th>Yes price</th><th>Call</th><th>Result</th><th>Lean right?</th><th>P&amp;L</th></tr></thead><tbody>` +
      rows.map(c => {
        const sig = S.session.find(s => s.T === c.T && s.k === c.k && s.side);
        const buy = /^BUY/.test(c.call), up = /UP/.test(c.call);
        const callTxt = buy ? `<b style="color:var(--${up ? "up" : "down"})">${up ? "▲ ENTER UP" : "▼ ENTER DOWN"}</b>` : `<span style="color:var(--ink2)">${c.call}</span>`;
        const ok = c.outcome == null ? "–" : ((c.p >= 0.5) === (c.outcome === 1) ? '<span class="pill up">yes</span>' : '<span class="pill down">no</span>');
        const pnl = sig && sig.pnl != null ? `<span class="pill ${sig.pnl > 0 ? "up" : "down"}">${sig.pnl > 0 ? "+" : "−"}${Math.abs(sig.pnl * 100).toFixed(0)}¢</span>` : "–";
        return `<tr><td>${tLocal(c.T)}</td><td>m${c.k}</td><td>${pct(c.p)} UP</td><td>${cents(c.ask)}${c.src === "Kalshi" ? "" : "*"}</td><td>${callTxt}</td>
          <td>${c.outcome == null ? "open" : c.outcome ? "went UP" : "went DOWN"}</td><td>${ok}</td><td>${pnl}</td></tr>`;
      }).join("") +
      `</tbody><tfoot><tr><td colspan="5">${done.length ? `Lean right ${right}/${done.length} (${pct(right / done.length)})` : "No settled checks yet"} · ${trades.length} settled paper trades · * = estimated price</td><td colspan="3" style="text-align:right"><b>${tot >= 0 ? "+" : "−"}$${Math.abs(tot).toFixed(2)}</b></td></tr></tfoot>`;
  }

  // ---------------------------------------------------------------- market read: trend, ceilings, floors, rejections
  let mrCache = {n: -1};
  function renderMarketRead(T, tMin, price, vol) {
    const P = S.patterns && S.patterns.patterns, B = S.B, n = B.c.length;
    if (!P || n < E.WARMUP) return;
    if (mrCache.n !== n || mrCache.last !== B.t[n - 1]) {
      const {F} = E.featuresNow(B);
      let hi = -Infinity, lo = Infinity;
      for (let i = n - 60; i < n; i++) { hi = Math.max(hi, B.h[i]); lo = Math.min(lo, B.l[i]); }
      mrCache = {n, last: B.t[n - 1], F, hi, lo, c15: B.c[n - 16], c60: B.c[n - 61]};
    }
    const {F, hi, lo, c15, c60} = mrCache;
    const act = [];  // active patterns, strongest first
    const on = (key, cond) => { if (cond && P[key]) act.push({key, ...P[key]}); };
    on("rej_ceiling2", F.rej_res_60 >= 2); on("rej_ceiling", F.rej_res_60 === 1);
    on("rej_floor2", F.rej_sup_60 >= 2); on("rej_floor", F.rej_sup_60 === 1);
    on("fb_up", F.fail_bo_up_60 === 1); on("fb_dn", F.fail_bo_dn_60 === 1);
    on("bo_up", F.bo_up_60 === 1); on("bo_dn", F.bo_dn_60 === 1);
    on("climb60", F.mom_60 > 1.5); on("drop60", F.mom_60 < -1.5);
    on("climb15", F.mom_15 > 1.5); on("drop15", F.mom_15 < -1.5);
    on("near_ceiling", F.to_res_60 < 0.3 && !(F.bo_up_60 === 1)); on("near_floor", F.to_sup_60 < 0.3 && !(F.bo_dn_60 === 1));
    on("fast", F.rv_ratio > 2);
    const base = P.all, d15 = price - c15, d60 = price - c60;
    const trend = Math.abs(F.mom_15) < 0.5 ? ["Flat", "var(--ink2)"] : F.mom_15 > 0 ? (F.mom_15 > 1.5 ? ["Climbing fast", "var(--up)"] : ["Climbing", "var(--up)"]) : (F.mom_15 < -1.5 ? ["Falling fast", "var(--down)"] : ["Falling", "var(--down)"]);
    const rem = Math.max(15 - tMin, 0) + 1 / 3, band = price * (Math.exp(vol * Math.sqrt(rem)) - 1), big = price * (Math.exp(1.5 * vol * Math.sqrt(15)) - 1);
    const sd = (x, b) => { const v = (x - b) * 100; return Math.abs(v) < 0.5 ? "same as usual" : `${v > 0 ? "+" : "−"}${Math.abs(v).toFixed(1)} pts vs usual`; };
    const strongest = act.filter(a => a.key !== "fast").sort((a, b) => Math.abs(b.up - 0.5) - Math.abs(a.up - 0.5))[0];
    const tilt = strongest ? (strongest.up < 0.485 ? "slightly DOWN (a small pullback is a bit more common)" : strongest.up > 0.515 ? "slightly UP (a small bounce is a bit more common)" : "neither way") : "neither way";
    const bigDn = Math.max(...act.map(a => a.big_dn), base.big_dn), bigUp = Math.max(...act.map(a => a.big_up), base.big_up);
    const fmt0 = v => "$" + Math.round(Math.abs(v)).toLocaleString();
    const dl = KS.map(k => S.decisions[`${T}|${k}`]).filter(Boolean).pop(), K = S.strikes[T];
    const tiltSide = strongest ? (strongest.up < 0.485 ? "DOWN" : strongest.up > 0.515 ? "UP" : null) : null;
    const modelSide = dl ? (dl.p >= 0.5 ? "UP" : "DOWN") : null;
    const conflict = tiltSide && modelSide && tiltSide !== modelSide && K
      ? `<div style="margin-top:6px"><b>Why the model says ${modelSide} anyway:</b> BTC is ${fmt0(price - K)} ${price >= K ? "above" : "below"} the $${fmt(K)} target with ${fmtLeft(T + 15 * MIN - Date.now())} left. Where price sits against the target matters more than a small ${tiltSide === "UP" ? "bounce" : "pullback"}.</div>` : "";
    $("mrSub").textContent = `as of ${tLocal(B.t[n - 1] + MIN)}`;
    $("mrBody").innerHTML = `
      <div class="mr-trend"><span class="big" style="color:${trend[1]}">${trend[0]}</span>
        <span class="fine num" style="margin:0">${d15 >= 0 ? "+" : "−"}${fmt0(d15)} in 15 min · ${d60 >= 0 ? "+" : "−"}${fmt0(d60)} in 1 h</span></div>
      <div class="kv num" style="margin-top:8px">
        <span class="k">Ceiling (1 h high)</span><span class="v" style="color:var(--down)">$${fmt(hi)} <span class="fine" style="display:inline">(${fmt0(hi - price)} above)</span></span>
        <span class="k">Floor (1 h low)</span><span class="v" style="color:var(--up)">$${fmt(lo)} <span class="fine" style="display:inline">(${fmt0(price - lo)} below)</span></span>
        <span class="k">Likely range at ${tLocal(T + 15 * MIN)}</span><span class="v">$${fmt(price - band)} – $${fmt(price + band)}</span>
      </div>
      ${act.length ? act.slice(0, 4).map(a => `<div class="pat"><div class="t">${{rej_ceiling: "🔻", rej_ceiling2: "🔻", rej_floor: "🔺", rej_floor2: "🔺", fb_up: "↩️", fb_dn: "↪️", bo_up: "⬆️", bo_dn: "⬇️", climb60: "📈", climb15: "📈", drop60: "📉", drop15: "📉", near_ceiling: "🧱", near_floor: "🧱", fast: "⚡"}[a.key] || "•"} ${a.label}</div>
        <div class="s">Next 15 min historically: higher ${pct(a.up)} (${sd(a.up, base.up)}) · big drop ${pct(a.big_dn, 1)} · big rise ${pct(a.big_up, 1)}</div></div>`).join("")
        : `<div class="pat"><div class="t">No strong pattern right now</div><div class="s">Usual odds: higher ${pct(base.up)} · big drop ${pct(base.big_dn, 1)} · big rise ${pct(base.big_up, 1)}</div></div>`}
      <div class="tilt"><b>Rise or plummet?</b> The chart tilts ${tilt}. Chance of a big drop (more than ${fmt0(big)}) in the next 15 min: <b>${pct(bigDn, 0)}</b>; big rise: <b>${pct(bigUp, 0)}</b>${bigDn > base.big_dn + 0.01 || bigUp > base.big_up + 0.01 ? " (higher than usual: expect a bigger swing either way)" : ""}.
        ${conflict}
        <div class="fine">These patterns shift the odds only a few points, so whether it's profitable depends on Kalshi's price. The ENTER UP / ENTER DOWN box weighs all of them against that price.</div></div>`;
  }

  // ---------------------------------------------------------------- cash-out monitor (every second)
  function currentPosition(T) {
    if (S.myPos && S.myPos.T === T) return {...S.myPos, mine: true};
    const p = S.session.find(s => s.T === T && s.side && s.exit == null);
    return p ? {T, side: p.side, price: p.price, mine: false} : null;
  }
  function renderPosition(T, tMin, fair) {
    const body = $("posBody"), pos = currentPosition(T);
    if (S.myPos && S.myPos.T !== T && Date.now() > S.myPos.T + 15 * MIN) { S.myPos = null; saveMyPos(); }
    if (!pos || fair == null) {
      if (body.dataset.mode !== "form") { body.dataset.mode = "form"; body.innerHTML = body.dataset.form; bindPosForm(); }
      $("posSub").textContent = "updates every second"; S.posState = null; return;
    }
    body.dataset.mode = "pos";
    const up = pos.side === "UP", chance = up ? fair : 1 - fair;                 // chance your side wins, right now
    const d = KS.map(k => S.decisions[`${T}|${k}`]).filter(Boolean).pop();
    const modelChance = d ? (up ? d.p : 1 - d.p) : null;
    const k = S.kalshi && S.kalshi.open === T ? S.kalshi : null;
    const bidRaw = k ? (up ? k.yes_bid : k.no_bid) : null;
    const bid = bidRaw != null && bidRaw > 0 ? bidRaw : Math.max(0.01, Math.floor((chance - 0.005) * 100) / 100);
    const bidSrc = bidRaw != null && bidRaw > 0 ? "Kalshi bid" : "estimated bid";
    const fee = E.takerFee(bid), sellNet = bid - fee, entryFee = E.takerFee(pos.price);
    const pnlSell = sellNet - pos.price - entryFee, pnlWin = 1 - pos.price - entryFee, pnlLose = -(pos.price + entryFee);
    const left = fmtLeft(T + 15 * MIN - Date.now()), side = up ? "UP" : "DOWN", yn = up ? "Yes" : "No";
    let state = chance >= 0.6 ? "favor" : chance >= 0.5 ? "slight" : chance >= 0.4 ? "turning" : "against";
    const label = {favor: "In your favor", slight: "Slightly in your favor", turning: "Turning against you", against: "Against you"}[state];
    const col = chance >= 0.5 ? "var(--up)" : "var(--down)";
    let cls, head, text;
    if (sellNet > chance + 0.005) {
      cls = "sell"; head = `💰 CASH OUT NOW: sell ${yn} at ${cents(bid)}`;
      text = `The ${bidSrc} (${cents(bid)}, ${cents(sellNet)} after fee) is worth more than your ${pct(chance)} chance of $1. Selling locks ${pnlSell >= 0 ? "+" : "−"}${cents(Math.abs(pnlSell))}.`;
    } else if (chance < 0.5) {
      cls = "risk"; head = `⚠️ ${side} is no longer favored (${pct(chance)})`;
      text = `<b>Cash out:</b> sell ${yn} at ~${cents(bid)} → ${pnlSell >= 0 ? "+" : "−"}${cents(Math.abs(pnlSell))} total (caps your loss).<br><b>Hold:</b> ${pct(chance)} chance of ${pnlWin >= 0 ? "+" : ""}${cents(pnlWin)}, otherwise −${cents(-pnlLose)}.<br>` +
        (chance > sellNet ? "On average holding is still worth slightly more (selling pays the fee and spread). Cash out if you'd rather cap the loss." : "Selling is worth about the same as holding now.");
    } else if (chance >= 0.9) {
      cls = "hold"; head = `✅ Very likely winning (${pct(chance)})`;
      text = `<b>Hold:</b> ${pct(chance)} chance of +${cents(pnlWin)}.<br><b>Lock it in:</b> sell ${yn} at ~${cents(bid)} → ${pnlSell >= 0 ? "+" : "−"}${cents(Math.abs(pnlSell))} now, no risk.`;
    } else {
      const sa = sellAt(chance);
      cls = "hold"; head = `✅ Hold ${side}`;
      text = `Your side is favored. Cash out only if the ${yn} bid reaches <b>${sa ? cents(sa) : "—"}</b>${sa ? "" : ""} or ${side} stops being favored. Right now selling would give ${pnlSell >= 0 ? "+" : "−"}${cents(Math.abs(pnlSell))}.`;
    }
    body.innerHTML = `
      <div class="posstatus"><span><b style="color:${col}">${label}</b> · ${pos.mine ? "your" : "model's paper"} ${side} @ ${cents(pos.price)}</span><span class="num">${left} left</span></div>
      <div class="posstatus"><span class="big num" style="color:${col}">${pct(chance)}</span><span class="fine" style="margin:0">chance ${side} wins now${modelChance != null ? ` · model at m${d.k}: ${pct(modelChance)}` : ""}</span></div>
      <div class="posbar"><i style="width:${(chance * 100).toFixed(1)}%;background:${col}"></i></div>
      <div class="kv num"><span class="k">Cash out now (${bidSrc})</span><span class="v">${cents(bid)} → ${pnlSell >= 0 ? "+" : "−"}${cents(Math.abs(pnlSell))}</span>
        <span class="k">If ${side} wins / loses</span><span class="v"><span style="color:var(--up)">+${cents(pnlWin)}</span> / <span style="color:var(--down)">−${cents(-pnlLose)}</span></span></div>
      <div class="cash ${cls}"><b class="head">${head}</b>${text}</div>
      ${pos.mine ? '<button class="linkbtn" id="posClear">I sold / remove my position</button>' : ""}`;
    if (pos.mine) $("posClear").onclick = () => { S.myPos = null; saveMyPos(); body.dataset.mode = ""; };
    $("posSub").textContent = cls === "sell" ? "CASH OUT signal" : label;
    // alerts when the situation changes
    const key = cls === "sell" ? "sell" : chance < 0.5 ? "against" : "favor", prev = S.posState;
    if (prev && prev.T === T && prev.key !== key) {
      if (key === "sell") alertUser(`Cash out signal: sell ${yn} at ${cents(bid)} (${pnlSell >= 0 ? "+" : "−"}${cents(Math.abs(pnlSell))})`);
      else if (key === "against" && chance < 0.47) alertUser(`${side} is no longer favored (${pct(chance)}). Consider cashing out at ~${cents(bid)}.`);
      else if (key === "favor" && prev.key === "against" && chance > 0.53) alertUser(`${side} is back in your favor (${pct(chance)}).`);
      else { S.posState = prev; return; }
    }
    if (!prev || prev.T !== T || prev.key !== key) S.posState = {T, key};
  }
  function alertUser(msg) {
    toast(msg);
    try { if (navigator.vibrate) navigator.vibrate([180, 90, 180]); } catch (e) { /* not supported */ }
    const old = document.title; document.title = "⚠ " + msg.slice(0, 40); setTimeout(() => { document.title = old; }, 8000);
  }
  function bindPosForm() {
    const body = $("posBody");
    body.querySelectorAll(".posbtn").forEach(b => b.onclick = () => {
      const side = b.dataset.side, T = winStart(Date.now());
      let c = +$("posPrice").value;
      if (!c) { const k = S.kalshi && S.kalshi.open === T ? S.kalshi : null; c = k ? Math.round((side === "UP" ? k.yes_ask : k.no_ask) * 100) : Math.round(((side === "UP" ? S._fair : 1 - S._fair) || 0.5) * 100); }
      S.myPos = {T, side, price: Math.min(99, Math.max(1, c)) / 100, at: Date.now()}; saveMyPos();
      toast(`Tracking your ${side} at ${c}¢. Hold until ${tLocal(T + 15 * MIN)} unless it tells you to cash out.`);
    });
  }

  function bindKalshiInput() {
    const read = id => { const v = $(id).value.trim(); if (!v) return null; const c = Math.round(+v); return c >= 1 && c <= 99 ? c / 100 : NaN; };
    const use = () => {
      const yes = read("kInYes"), no = read("kInNo");
      if (Number.isNaN(yes) || Number.isNaN(no)) { toast("Prices must be whole cents from 1 to 99"); return; }
      if (yes == null && no == null) { toast("Type at least one price (Yes or No) from Kalshi Pro"); return; }
      if (yes != null && no != null && yes + no < 1) { toast("Yes + No asks add up to under 100¢. Check you typed the asks, not the bids"); return; }
      S.manualQ = {T: winStart(Date.now()), yes, no, at: Date.now()};
      toast(`Using Kalshi Pro prices: Yes ${yes != null ? Math.round(yes * 100) + "¢" : "est."} / No ${no != null ? Math.round(no * 100) + "¢" : "est."}`);
      tick();
    };
    $("kInUse").onclick = use;
    ["kInYes", "kInNo"].forEach(id => $(id).addEventListener("keydown", e => { if (e.key === "Enter") use(); }));
    $("kInClear").onclick = () => { S.manualQ = null; $("kInYes").value = ""; $("kInNo").value = ""; tick(); };
  }

  // crossing alerts for the user's own horizontal lines
  let lastPx = null;
  function checkCrossings(px) {
    if (lastPx != null && chart && chart.drawings) for (const d of chart.drawings) {
      if (d.type !== "h") continue;
      if ((lastPx < d.p && px >= d.p) || (lastPx > d.p && px <= d.p)) toast(`BTC ${px >= d.p ? "crossed above" : "crossed below"} your line at $${fmt(d.p)}`);
    }
    lastPx = px;
  }
  let toastT;
  function toast(msg) { const t = $("toast"); t.textContent = "🔔 " + msg; t.style.display = "block"; clearTimeout(toastT); toastT = setTimeout(() => { t.style.display = "none"; }, 7000); }

  // ---------------------------------------------------------------- news & sentiment (context only)
  const POS = /\b(surge|surges|soar|soars|rall(y|ies)|jump|jumps|gain|gains|bull|bullish|record high|all-time high|ath|approv|inflow|inflows|adopt|breakout|rebound|rebounds|rise|rises|climb|climbs|buy(ing)? spree|upgrade|accumulat)/i;
  const NEG = /\b(slip|slips|slide|slides|dip|dips|retreat|retreats|plunge|plunges|crash|crashes|drop|drops|fall|falls|slump|bear|bearish|sell-off|selloff|hack|hacked|ban|bans|outflow|outflows|liquidat|lawsuit|sues|fear|decline|declines|dump|dumps|tumble|tumbles|sink|sinks|probe|fraud|exploit|downgrade|warning)/i;
  const scoreTitle = t => { const p = POS.test(t), n = NEG.test(t); return p && !n ? 1 : n && !p ? -1 : 0; };
  async function loadNews() {
    S.news = null;
    try {
      const js = await getJSON("https://min-api.cryptocompare.com/data/v2/news/?lang=EN&categories=BTC", 9000);
      const items = (js.Data || []).slice(0, 25).map(n => ({title: n.title, url: n.url, src: (n.source_info && n.source_info.name) || n.source, t: n.published_on * 1000, s: scoreTitle(n.title)}));
      if (items.length) S.news = items;
    } catch (e) { /* try the next source */ }
    if (!S.news) try {
      const js = await getJSON("https://api.gdeltproject.org/api/v2/doc/doc?query=" + encodeURIComponent("(bitcoin OR btc) sourcelang:english") + "&mode=ArtList&format=json&maxrecords=50&sort=DateDesc&timespan=6h", 12000);
      const iso = d => `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}T${d.slice(9, 11)}:${d.slice(11, 13)}:${d.slice(13, 15)}Z`;
      const items = (js.articles || []).map(a => ({title: a.title, url: a.url, src: a.domain, t: Date.parse(iso(a.seendate)), s: scoreTitle(a.title)}));
      if (items.length) S.news = items;
    } catch (e) { /* no news source reachable */ }
    if (!S.news && S.monitorNews && S.monitorNews.length)  // headlines collected server-side by the monitor
      S.news = S.monitorNews.map(h => ({title: h.title, url: h.url, src: h.source, t: h.t * 1000, s: h.score}));
    try {
      const f = await getJSON("https://api.alternative.me/fng/?limit=1", 9000);
      const d = f.data[0]; $("fngVal").textContent = d.value; $("fngVal").title = d.value_classification;
      $("fngVal").style.color = +d.value >= 55 ? "var(--up)" : +d.value <= 45 ? "var(--down)" : "var(--ink)";
    } catch (e) { $("fngVal").textContent = "n/a"; }
    renderNews();
  }
  function renderNews() {
    const box = $("news");
    if (!S.news) { box.innerHTML = '<span class="fine">News feed unavailable right now.</span>'; return; }
    const now = Date.now(), recent = S.news.filter(n => now - n.t < 6 * 3600e3);
    const w = recent.map(n => Math.exp(-(now - n.t) / (2 * 3600e3)));
    const mood = recent.length ? recent.reduce((a, n, i) => a + n.s * w[i], 0) / w.reduce((a, b) => a + b, 0) : 0;
    $("moodVal").textContent = (mood >= 0 ? "+" : "") + mood.toFixed(2);
    $("moodVal").style.color = mood > 0.15 ? "var(--up)" : mood < -0.15 ? "var(--down)" : "var(--ink)";
    $("moodPin").style.left = ((mood + 1) / 2 * 100) + "%";
    $("newsUpd").textContent = `${recent.length} headlines, last 6h`;
    box.innerHTML = S.news.slice(0, 15).map(n => {
      const ago = Math.round((now - n.t) / 60000), agoTxt = ago < 60 ? `${ago}m ago` : `${Math.round(ago / 60)}h ago`;
      const tag = n.s > 0 ? '<span class="pill up">bullish</span>' : n.s < 0 ? '<span class="pill down">bearish</span>' : '<span class="pill flat">neutral</span>';
      return `<a href="${n.url}" target="_blank" rel="noopener noreferrer">${escapeHtml(n.title)}<div class="meta">${tag}<span>${escapeHtml(n.src || "")}</span><span>${agoTxt}</span></div></a>`;
    }).join("");
  }
  const escapeHtml = s => String(s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

  // ---------------------------------------------------------------- monitor feed (GitHub Actions, real Kalshi prices)
  async function loadMonitor() {
    let js = null;
    for (const u of [REPO_RAW + "live.json?" + Date.now(), "live.json"]) { try { js = await getJSON(u); break; } catch (e) { /* next */ } }
    window.GenesisApp && window.GenesisApp.liveDaily(js);
    if (js && js.news && js.news.headlines) { const had = !!S.monitorNews; S.monitorNews = js.news.headlines; if (!had && !S.news) loadNews(); }
    if (js && js.news && js.news.fng != null && $("fngVal").textContent === "n/a") $("fngVal").textContent = js.news.fng;
    const box = $("monBox");
    if (!js || !js.windows) { box.innerHTML = '<span class="fine">The monitor hasn\'t posted results yet. It runs every 15 minutes on GitHub.</span>'; return; }
    const s = js.scores || {}, tr = (js.trades || {}).edge2 || {}, d = s.model_minus_kalshi_logloss;
    $("monUpd").textContent = "updated " + new Date(js.updated).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
    const better = d && d.mean < 0;
    const edgeOK = better && d.hi < 0 && (tr.pnl || 0) > 0;
    S.monitor = {edgeOK, pnl: tr.pnl || 0, n: tr.n || 0, trades: js.trades || {}, calls: js.scalp_calls || null};
    box.innerHTML = `<div class="alert ${edgeOK ? "" : "hot"}" style="margin:0 0 10px">${edgeOK ? "✅" : "⚠️"} <span><b>Verdict so far:</b> ${edgeOK
        ? "the model has beaten Kalshi's prices after fees."
        : "no reliable edge over Kalshi's real prices yet. Kalshi's traders already price most of what the model sees, so treat signals as experimental."}</span></div>
      <div class="stat num">
      <div><div class="lab">Windows scored</div><div class="val">${js.windows}</div></div>
      <div><div class="lab">Paper P&amp;L (real asks)</div><div class="val" style="color:var(--${(tr.pnl || 0) >= 0 ? "up" : "down"})">${(tr.pnl || 0) >= 0 ? "+" : "−"}$${Math.abs(tr.pnl || 0).toFixed(2)}</div></div>
      <div><div class="lab">Trades / win rate</div><div class="val">${tr.n || 0} · ${tr.win_rate != null ? pct(tr.win_rate) : "—"}</div></div></div>
      <div class="scroll"><table><thead><tr><th>Probability quality (log loss, lower = better)</th><th>All</th><th>min 0*</th><th>min 5</th><th>min 10</th></tr></thead><tbody>
      ${["model", "kalshi", "baseline"].map(n => `<tr><td>${{model: "Genesis model", kalshi: "Kalshi market price", baseline: "Random-walk baseline"}[n]}</td><td>${s[n] ? s[n].log_loss.toFixed(4) : "—"}</td>${[0, 5, 10].map(k => `<td>${s["k" + k] ? s["k" + k][n].toFixed(4) : "—"}</td>`).join("")}</tr>`).join("")}
      </tbody></table></div>
      <div class="fine">${d ? (better ? `The model's probabilities beat Kalshi's prices by ${(-d.mean * 1000).toFixed(1)}×10⁻³ (95% CI ${(-d.hi * 1000).toFixed(1)} to ${(-d.lo * 1000).toFixed(1)}).` : `Kalshi's prices beat the model by ${(d.mean * 1000).toFixed(1)}×10⁻³ (95% CI ${(d.lo * 1000).toFixed(1)} to ${(d.hi * 1000).toFixed(1)}). The market already knows what the model knows.`) : ""}
      Period ${String(js.first).slice(0, 10)} → ${String(js.last).slice(0, 16)} UTC. Each window is scored only by a model trained before it. *Kalshi's book is empty at the open, so minute 0 uses Kalshi's quote one minute later (this favours Kalshi).</div>`;
  }

  // ---------------------------------------------------------------- boot
  let booted = false;
  async function boot() {
    if (!$("kInUse").dataset.bound) { $("kInUse").dataset.bound = "1"; bindKalshiInput(); }
    if (!$("posBody").dataset.form) { $("posBody").dataset.form = $("posBody").innerHTML; $("posBody").dataset.mode = "form"; bindPosForm(); }
    if (booted) { if (await loadHistory()) { connectWS(); connectFast(); connectVenues(); setInterval(tick, 1000); tick(); setInterval(pollKalshi, 4000); setInterval(pollTicker, 5000); setInterval(() => { settle().then(settleChecks); renderSession(); }, 5000); } else setTimeout(boot, 30000); return; }
    booted = true;
    chart = new window.CandleChart($("chart"), {onHover: (b, fp, fv) => {
      const ch = b.c - b.o, col = ch >= 0 ? "var(--up)" : "var(--down)";
      $("ohlc").innerHTML = `${new Date(b.t).toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})} &nbsp; O <b>${fp(b.o)}</b> H <b>${fp(b.h)}</b> L <b>${fp(b.l)}</b> C <b style="color:${col}">${fp(b.c)}</b> <span style="color:${col}">${ch >= 0 ? "+" : ""}${fp(ch)}</span> &nbsp; Vol <b>${fv(b.v)}</b>`;
    }});
    document.querySelectorAll("#tfSeg button").forEach(b => b.onclick = () => { document.querySelectorAll("#tfSeg button").forEach(x => x.setAttribute("aria-pressed", x === b)); chart.setTf(b.dataset.tf === "1s" ? 1 / 60 : +b.dataset.tf); tick();
      if (b.dataset.tf === "1s") toast("1-second candles: the last hour of trades plus live trades as they happen"); });
    chart.onMode = m => document.querySelectorAll("#drawSeg button").forEach(x => x.setAttribute("aria-pressed", x.dataset.draw === m));
    document.querySelectorAll("#drawSeg button").forEach(b => b.onclick = () => {
      const a = b.dataset.draw;
      if (a === "h" || a === "t") chart.setMode(chart.mode === a ? null : a);
      else if (a === "del") { if (chart.sel) chart.remove(chart.sel); else toast("Click one of your lines first, then Delete"); }
      else if (a === "clear") { if (chart.drawings.length && confirm("Remove all your lines?")) chart.clearDrawings(); }
    });
    document.querySelectorAll("#ovSeg button").forEach(b => b.onclick = () => { const on = b.getAttribute("aria-pressed") !== "true"; b.setAttribute("aria-pressed", on); chart.toggle(b.dataset.ov, on); });
    document.querySelectorAll("#rangeSeg button").forEach(b => b.onclick = () => { document.querySelectorAll("#rangeSeg button").forEach(x => x.setAttribute("aria-pressed", x === b)); chart.setCount(+b.dataset.bars); });
    chart.count = 120;
    getJSON("patterns.json").then(js => { S.patterns = js; }).catch(() => {});
    try { S.model = await getJSON("model.json"); } catch (e) { $("sigAct").textContent = "Model file failed to load."; return; }
    if (S.model.live_calibration && S.model.live_calibration.adopted) S.liveCal = S.model.live_calibration;
    window.GenesisApp && window.GenesisApp.modelInfo(S.model);
    document.querySelectorAll("#everySeg button").forEach(b => b.onclick = () => { S.scEvery = b.dataset.every; S.scSig = null; try { localStorage.setItem("genesis-scevery", S.scEvery); } catch (e) {} });
    document.querySelectorAll("#modeSeg button").forEach(b => b.onclick = () => { S.scMode = b.dataset.mode; S.scSig = null; try { localStorage.setItem("genesis-scmode", S.scMode); } catch (e) {} });
    document.querySelectorAll("#tpSeg button").forEach(b => b.onclick = () => { S.scTP = +b.dataset.tp; try { localStorage.setItem("genesis-tp", S.scTP); } catch (e) {} });
    document.querySelectorAll("#obSeg button").forEach(b => b.onclick = () => { S.obView = b.dataset.ob; S._obAt = 0; renderBook(Date.now()); });
    if (!S.relay) { try { const cfg = await getJSON("config.json"); if (cfg && cfg.kalshi_relay) S.relay = cfg.kalshi_relay; } catch (e) { /* optional */ } }
    loadNews(); loadMonitor(); loadLab(); setInterval(loadLab, 30 * 60000); pollKalshi().then(pollKalshiFlow);   // independent of the price feed
    setInterval(pollKalshiFlow, 1000);
    setInterval(loadNews, 5 * 60000);
    setInterval(loadMonitor, 5 * 60000);
    if (!(await loadHistory())) {
      $("connText").textContent = "Can't reach Bitstamp or Coinbase"; $("sigAct").textContent = "No market data";
      $("sigWhy").textContent = "Your network or browser blocked the exchange feeds. Try refreshing, another network, or turning off content blockers.";
      setTimeout(boot, 30000); return;
    }
    seedSeconds();
    connectWS(); connectFast(); connectVenues();
    setInterval(tick, 1000); tick();
    setInterval(pollKalshi, 4000);
    setInterval(pollTicker, 5000);
    setInterval(() => { settle().then(settleChecks); renderSession(); }, 5000); renderSession();
  }
  window.GenesisTerminal = {state: S, get chart() { return chart; }, _inject: p => onTrade(p, 0.01, Date.now(), "buy")};
  boot();
})();
